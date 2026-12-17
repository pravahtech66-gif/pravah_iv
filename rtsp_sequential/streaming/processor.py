import copy
import hashlib
import json
import pathlib
import shutil
import threading
import time

import cv2

from streaming.config import GCP_REFERENCE_PATH, clear_session_files
from streaming.session import batch_finished_event, session, session_lock, session_was_replaced, _slog
from streaming.clip_queue import take_oldest_clip
from streaming.clip_integrity import check_clip_integrity
from streaming.clip_fitness import assess_clip_fitness
from streaming.clip_manifest import read_video_stream_info, write_clip_manifest
from streaming.camera_address import clip_is_from_current_camera, mark_camera_proven, replaced_camera_is_unproven
from streaming.models.fitness_verdict import FitnessVerdict
from streaming.video_files import _cleanup_file
from streaming.arrow_photo_schedule import arrow_photo_is_wanted
from streaming.results_outbox import queue_result_for_report
from streaming.gcp_candidate import confirm_gcp_candidate, reject_gcp_candidate
from piv import run_pipeline

ARROW_PHOTO_SUFFIX = "_camera_overlay_quasi.png"
RESOLUTION_DIFFERS_REASON = "camera resolution differs from the picture the GCPs were marked on — mark them again"
REPLACED_CAMERA_FAILED_REASON = "the measurement failed on the replaced camera"
REPORTED_FAILURE_TEXT_MAX_LENGTH = 200
SESSION_RESULTS_MAX_COUNT = 1000


def _assess_fitness_or_none(clip_path, config):
    reference = GCP_REFERENCE_PATH if GCP_REFERENCE_PATH.exists() else None
    try:
        return assess_clip_fitness(clip_path, config, reference)
    except Exception as e:
        _slog(f"Fitness check unavailable ({type(e).__name__}) — running PIV without it")
        return None


def _clip_resolution_differs_from_reference(clip_path) -> bool:
    if not GCP_REFERENCE_PATH.exists():
        return False
    reference = cv2.imread(str(GCP_REFERENCE_PATH), cv2.IMREAD_GRAYSCALE)
    clip_info = read_video_stream_info(clip_path)
    if reference is None or not clip_info or not clip_info["width"]:
        return False
    return (clip_info["height"], clip_info["width"]) != reference.shape


def _queue_replaced_camera_failure(batch_idx, failure_text, config) -> None:
    reason = f"{REPLACED_CAMERA_FAILED_REASON}: {failure_text[:REPORTED_FAILURE_TEXT_MAX_LENGTH]}"
    _queue_result_for_report_or_log(
        {"batch": batch_idx, "ts": time.time(), "report_status": "camera_replaced_unproven", "fitness_reasons": [reason]}, config)


def _clear_directory(directory) -> None:
    for entry in directory.iterdir() if directory.exists() else []:
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)


def _rejection_result(batch_idx, reason, phase_times, fitness_fields) -> dict:
    return {
        "batch": batch_idx,
        "ts": time.time(),
        "mean_speed": None,
        "median_speed": None,
        "max_speed": None,
        "vector_mean_speed": None,
        "vector_median_speed": None,
        "rejected_reason": reason,
        **phase_times,
        **fitness_fields,
    }

def _record_session_result(result, stop_event: threading.Event) -> None:
    with session_lock:
        if session["_stop_event"] in (None, stop_event):
            results = session["results"]
            results.append(result)
            if len(results) > SESSION_RESULTS_MAX_COUNT:
                del results[: len(results) - SESSION_RESULTS_MAX_COUNT]


def _queue_result_for_report_or_log(result, config, arrow_photo_path=None, run_started_epoch_seconds=None):
    try:
        queue_result_for_report(result, config.get("h_a"), arrow_photo_path, run_started_epoch_seconds)
    except OSError as e:
        _slog(f"Batch {result['batch']}: could not queue the result for the platform ({e})")


def _processor_thread(stop_event: threading.Event, batch_ready_event: threading.Event) -> None:
    while not stop_event.is_set():
        queued = take_oldest_clip()
        if queued is None:
            batch_ready_event.wait(timeout=1.0)
            batch_ready_event.clear()
            continue
        batch_path, batch_idx = queued

        with session_lock:
            output_dir = session["_output_dir"]
            config = copy.deepcopy(session["_pipeline_config"]) if session["_pipeline_config"] else None
            gcp_candidate_id = session["_gcp_candidate"]["id"] if session["_gcp_candidate"] else None
            audit_dir = session["_audit_dir"]
            rtsp_url = session["rtsp_url"]
            duration_s = session["batch_duration_s"]
            session["batch_index_processing"] = batch_idx
            capture_started_at, capture_finished_at = session["_capture_times"].pop(batch_idx, (None, None))
            clip_camera_replacement_count = session["_clip_camera_replacement_counts"].pop(
                batch_idx, session["_camera_replacement_count"])

        run_started_epoch_seconds = capture_started_at if capture_started_at is not None else time.time()
        phase_times = {
            "capture_started_at": capture_started_at,
            "capture_finished_at": capture_finished_at,
            "integrity_started_at": None,
            "integrity_finished_at": None,
            "fitness_finished_at": None,
            "algorithm_finished_at": None,
        }
        fitness_fields = {"fitness_score": None, "fitness_status": None, "fitness_reasons": None}

        _slog(f"Processor woke up — batch={batch_idx}, path={batch_path.name}, config={'present' if config else 'MISSING'}")

        pipeline_failure_text = None
        try:
            if config is None:
                continue

            phase_times["integrity_started_at"] = time.time()
            integrity = check_clip_integrity(batch_path, duration_s)
            phase_times["integrity_finished_at"] = time.time()
            if not integrity.passed:
                reason = "; ".join(integrity.reasons)
                _slog(f"Batch {batch_idx}: REJECTED before PIV — {reason}")
                _record_session_result(
                    _rejection_result(batch_idx, reason, phase_times, fitness_fields), stop_event)
                if audit_dir:
                    nc_dir = audit_dir / "not_considered"
                    nc_dir.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(batch_path), str(nc_dir / batch_path.name))
                    _slog(f"[audit] Rejected batch saved → not_considered/{batch_path.name}")
                continue

            fitness = _assess_fitness_or_none(batch_path, config)
            if _clip_resolution_differs_from_reference(batch_path):
                fitness = FitnessVerdict(score=fitness.score if fitness else 0.0, status="invalid",
                                         reasons=[RESOLUTION_DIFFERS_REASON])
            phase_times["fitness_finished_at"] = time.time()
            _slog(f"Batch {batch_idx}: checks finished — fitness {fitness.status if fitness else 'unavailable'}")
            fitness_fields = {
                "fitness_score": fitness.score if fitness else None,
                "fitness_status": fitness.status if fitness else None,
                "fitness_reasons": fitness.reasons if fitness else None,
            }

            if fitness and fitness.status == "invalid":
                result = _rejection_result(batch_idx, "; ".join(fitness.reasons),
                                           phase_times, fitness_fields)
                _record_session_result(result, stop_event)
                _queue_result_for_report_or_log(result, config)
                _slog(f"Batch {batch_idx}: camera moved — recalibrate GCPs "
                      f"({'; '.join(fitness.reasons)}) — PIV skipped")
            else:
                _slog(f"Batch {batch_idx}: processing {batch_path.name}")
                cfg_sha1 = hashlib.sha1(
                    json.dumps(config, sort_keys=True, default=str).encode()).hexdigest()[:10]
                cfg_keys = {k: config.get(k) for k in (
                    "framestep", "frames", "use_stabilization", "use_fixed_intrinsics",
                    "h_a", "h_ref", "lens_position")}
                _slog(f"Batch {batch_idx}: config sha1={cfg_sha1} {cfg_keys}")
                job_state = {"log": session["log"], "cancel": False,
                             "skip_camera_overlay": not arrow_photo_is_wanted(run_started_epoch_seconds)}
                job_id = f"stream_b{batch_idx}"

                with session_lock:
                    _timeout = max(120, session["batch_duration_s"] * 5)
                _result_box = [None, None]

                def _run_pipeline():
                    try:
                        _result_box[0] = run_pipeline(config, str(batch_path), job_state, job_id, str(output_dir))
                    except Exception as exc:
                        _result_box[1] = exc

                worker = threading.Thread(target=_run_pipeline, daemon=True)
                worker.start()
                worker.join(timeout=_timeout)

                if worker.is_alive():
                    _slog(f"Batch {batch_idx}: pipeline TIMED OUT after {_timeout}s — skipping")
                    job_state["cancel"] = True
                    _record_session_result(_rejection_result(
                        batch_idx, f"pipeline timed out after {_timeout}s",
                        phase_times, fitness_fields), stop_event)
                    if replaced_camera_is_unproven() and clip_is_from_current_camera(clip_camera_replacement_count):
                        _queue_replaced_camera_failure(batch_idx, f"pipeline timed out after {_timeout}s", config)
                elif _result_box[1] is not None:
                    pipeline_failure_text = str(_result_box[1]) or type(_result_box[1]).__name__
                    raise _result_box[1]
                else:
                    summary = _result_box[0]
                    phase_times["algorithm_finished_at"] = time.time()
                    result = {
                        "batch": batch_idx,
                        "ts": time.time(),
                        "mean_speed": summary.get("mean_speed"),
                        "median_speed": summary.get("median_speed"),
                        "max_speed": summary.get("max_speed"),
                        "vector_mean_speed": None,
                        "vector_median_speed": None,
                        "rejected_reason": None,
                        **phase_times,
                        **fitness_fields,
                    }
                    _record_session_result(result, stop_event)
                    arrow_photo_path = pathlib.Path(output_dir) / f"{batch_path.stem}{ARROW_PHOTO_SUFFIX}"
                    _queue_result_for_report_or_log(
                        result, config, arrow_photo_path if arrow_photo_path.exists() else None,
                        run_started_epoch_seconds)
                    confirm_gcp_candidate(gcp_candidate_id)
                    mark_camera_proven(clip_camera_replacement_count)
                    _slog(f"Batch {batch_idx}: done — mean {result['mean_speed']} m/s")

            audit_mp4 = audit_dir / f"vid_{batch_idx + 1}.mp4" if audit_dir else None
            if audit_mp4 is not None and audit_mp4.exists():
                write_clip_manifest(audit_mp4, source="lspiv_batch", rtsp_url=rtsp_url,
                                    requested_duration_s=duration_s, integrity=integrity,
                                    fitness=fitness, water_level_m=config.get("h_a"))

        except Exception as e:
            _slog(f"Batch {batch_idx}: pipeline error — {e}")
            _record_session_result(_rejection_result(
                batch_idx, f"pipeline error: {e}", phase_times, fitness_fields), stop_event)
            if pipeline_failure_text is not None:
                if reject_gcp_candidate(gcp_candidate_id, batch_idx, pipeline_failure_text):
                    _slog(f"Batch {batch_idx}: the new GCPs failed; the previous GCPs are back in use")
                elif replaced_camera_is_unproven() and clip_is_from_current_camera(clip_camera_replacement_count):
                    _queue_replaced_camera_failure(batch_idx, pipeline_failure_text, config)
        finally:
            replaced = session_was_replaced(stop_event)
            if not replaced:
                _cleanup_file(batch_path)
            if output_dir is not None:
                _clear_directory(output_dir)
            if not replaced:
                with session_lock:
                    session["batch_index_processing"] = None
                batch_finished_event.set()

    with session_lock:
        if session["_stop_event"] in (None, stop_event):
            clear_session_files()
    _slog("Processor thread exiting")
