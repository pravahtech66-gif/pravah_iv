from streaming.config import (
    RESULTS_ROOT,
    STREAM_TMP,
    DESKTOP,
    SENSOR_CONFIG_PATH,
    BUFFER_DIR,
    PREVIEW_PATH,
    GCP_REFERENCE_PATH,
    SNAPSHOT_CLIP_COUNT,
    SNAPSHOT_MIN_WIDTH_PX,
    SNAPSHOT_MAX_WIDTH_PX,
    SNAPSHOT_DIR,
    ensure_dirs,
    _check_ffmpeg,
    _check_desktop_writable,
)

import contextlib
import dataclasses
import json
import os
import shutil
import threading
import time
import uuid
from fractions import Fraction
from typing import Optional

from flask import Flask, Response, jsonify, render_template, request, stream_with_context

from sensor_reader import list_com_ports, read_sensor_once
from streaming.water_level_sensor import (
    clear_latest_water_level_reading,
    migrate_legacy_sensor_settings,
    read_water_level_sensor_now,
    save_sensor_enabled_setting,
    save_sensor_settings_keeping_enabled,
    sensor_fault_since_epoch_seconds,
    sensor_read_lock,
    start_water_level_sensor_reader,
    water_level_from_reading,
)
from streaming.session import (
    session,
    session_lock,
    _snapshot_rec,
    _snapshot_rec_lock,
    _reset_session,
    _slog,
    _session_snapshot,
)
from streaming.recorder import get_camera_recorder
from streaming.clip_manifest import mask_url_password, read_video_stream_info
from streaming.snapshot_recorder import _run_snapshot_recording
from streaming.snapshot_capture import SnapshotUnavailableError, capture_gcp_snapshot
from streaming.station_state import load_station_state, save_station_state
from streaming.gcp_apply import GcpApplyError, build_pipeline_config
from streaming.rejection_codes import CAMERA_NOT_LIVE, FRAME_UNREADABLE, NO_STATION_SETUP, SNAPSHOT_EXPIRED
from streaming import config as streaming_config
from streaming.gcp_candidate import keep_previous_reference_for_candidate, new_gcp_candidate
from streaming.results_outbox import acknowledge_result, list_unreported_results
from streaming.batch_recorder import _recorder_thread
from streaming.processor import _processor_thread
from streaming.clip_queue import discard_queued_clips
from streaming.manual_recorder import _start_manual_recording, _stop_manual_recording

PREVIEW_FRESH_S = 5
PROBE_WAIT_S = 20

_session_launch_lock = threading.Lock()
_gcp_apply_lock = threading.Lock()


class SessionAlreadyRunningError(Exception):
    pass


class SessionStateNotSavedError(OSError):
    pass

app = Flask(__name__, static_folder="static", template_folder="templates")

from static_mode import static_bp
app.register_blueprint(static_bp)

from camera_routes import camera_bp
app.register_blueprint(camera_bp)


@app.after_request
def add_cors_headers(resp):
    origin = request.headers.get("Origin", "")
    allowed = {
        "http://localhost:5001", "http://127.0.0.1:5001",
        "http://localhost:5002", "http://127.0.0.1:5002",
    }
    if origin in allowed:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return resp


@app.route("/")
def index():
    try:
        return render_template("index_stream.html")
    except Exception:
        return "<h1>Pravah Stream</h1><p>templates/index_stream.html not found.</p>", 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@app.route("/api/stream/start", methods=["POST"])
def api_stream_start():
    if request.content_type and "multipart" in request.content_type:
        rtsp_url = request.form.get("rtsp_url", "").strip()
        batch_duration_s = int(request.form.get("batch_duration_s", 60))
        try:
            config = json.loads(request.form.get("config", "{}"))
        except json.JSONDecodeError:
            return jsonify({"error": "Malformed config JSON"}), 400
        sensor_enabled = (None if "sensor_enabled" not in request.form
                          else request.form.get("sensor_enabled") == "true")
        try:
            sensor_config = json.loads(request.form.get("sensor_config", "null"))
        except json.JSONDecodeError:
            sensor_config = None
    else:
        body = request.get_json(force=True) or {}
        rtsp_url = body.get("rtsp_url", "").strip()
        batch_duration_s = int(body.get("batch_duration_s", 60))
        config = body.get("config", {})
        sensor_enabled = None if "sensor_enabled" not in body else body.get("sensor_enabled") is True
        sensor_config = body.get("sensor_config")

    with session_lock:
        current_status = session["status"]

    if current_status in ("running", "stopping"):
        return jsonify({"error": "Session already running"}), 409

    if not rtsp_url:
        return jsonify({"error": "rtsp_url is required"}), 400

    batch_duration_s = max(30, min(batch_duration_s, 600))

    if not isinstance(config, dict):
        return jsonify({"error": "config must be a JSON object"}), 400

    if not _check_ffmpeg():
        return jsonify({"error": "ffmpeg not found. Install ffmpeg and add it to PATH."}), 500

    try:
        with _claimed_session_launch():
            if sensor_enabled is not None:
                try:
                    save_sensor_enabled_setting(
                        sensor_enabled and isinstance(sensor_config, dict) and bool(sensor_config), sensor_config
                    )
                except OSError as failure:
                    _slog(f"Sensor enabled setting not saved, starting anyway: {failure}")
            sensor_fallback = False
            sensor_fallback_reason = None
            try:
                sensor_reading = read_water_level_sensor_now()
            except RuntimeError as e:
                sensor_reading = None
                clear_latest_water_level_reading()
                sensor_fallback = True
                sensor_fallback_reason = str(e)
                _slog(f"Sensor fallback ({e}), using manual h_a={config.get('h_a')}")
            if sensor_reading is not None:
                config["h_a"] = water_level_from_reading(
                    {"lens_position": config.get("lens_position", [0, 0, 0])}, sensor_reading
                )
            session_id = _start_claimed_session(
                rtsp_url, batch_duration_s, config, sensor_fallback, sensor_fallback_reason, None
            )
    except SessionAlreadyRunningError:
        return jsonify({"error": "Session already running"}), 409
    except SessionStateNotSavedError as failure:
        return jsonify({"error": str(failure)}), 500
    return jsonify({"ok": True, "session_id": session_id})


@contextlib.contextmanager
def _claimed_session_launch():
    if not _session_launch_lock.acquire(blocking=False):
        raise SessionAlreadyRunningError()
    try:
        with session_lock:
            if session["status"] in ("running", "stopping"):
                raise SessionAlreadyRunningError()
        yield
    finally:
        _session_launch_lock.release()


def _launch_session(
    rtsp_url, batch_duration_s, config, sensor_fallback=False, sensor_fallback_reason=None, gcp_candidate=None
):
    with _claimed_session_launch():
        return _start_claimed_session(
            rtsp_url, batch_duration_s, config, sensor_fallback, sensor_fallback_reason, gcp_candidate
        )


def _start_claimed_session(
    rtsp_url, batch_duration_s, config, sensor_fallback, sensor_fallback_reason, gcp_candidate
):
    config.setdefault("use_stabilization", False)

    session_id = uuid.uuid4().hex[:8]
    output_dir = RESULTS_ROOT / f"stream_{session_id}"
    output_dir.mkdir(parents=True, exist_ok=True)

    audit_name = time.strftime("%Y-%m-%d_%H-%M-%S") + "_processed_video"
    audit_dir = DESKTOP / audit_name
    try:
        audit_dir.mkdir(parents=True, exist_ok=True)
        _slog(f"Audit folder created: Desktop/{audit_name}/")
    except Exception as e:
        _slog(f"⚠ Could not create audit folder: {e} — continuing without audit saves")
        audit_dir = None

    stale = discard_queued_clips()
    if stale:
        _slog(f"Discarded {stale} queued clip(s) left from an earlier session")

    stop_event = threading.Event()
    batch_ready_event = threading.Event()

    with session_lock:
        _reset_session()
        session.update({
            "status": "running",
            "rtsp_url": rtsp_url,
            "batch_duration_s": batch_duration_s,
            "sensor_fallback": sensor_fallback,
            "sensor_fallback_reason": sensor_fallback_reason,
            "_stop_event": stop_event,
            "_batch_ready_event": batch_ready_event,
            "_output_dir": output_dir,
            "_audit_dir": audit_dir,
            "_pipeline_config": config,
            "_gcp_candidate": gcp_candidate,
        })

    recorder = threading.Thread(
        target=_recorder_thread, args=(rtsp_url, stop_event), daemon=True
    )
    processor = threading.Thread(
        target=_processor_thread, args=(stop_event, batch_ready_event), daemon=True
    )
    recorder.start()
    processor.start()

    try:
        save_station_state(rtsp_url, batch_duration_s, config, running=True, gcp_candidate=gcp_candidate)
    except OSError as failure:
        raise SessionStateNotSavedError(f"processing started but its settings were not saved: {failure}") from failure
    _slog(f"Session {session_id} started — batch_duration={batch_duration_s}s")
    return session_id


@app.route("/api/stream/stop", methods=["POST"])
def api_stream_stop():
    with session_lock:
        if session["status"] not in ("running",):
            return jsonify({"error": "No active session"}), 400
        session["status"] = "stopping"
        stop_event = session["_stop_event"]
        is_rec = session.get("is_recording", False)
        if stop_event is not None:
            stop_event.set()
        try:
            save_station_state(
                session["rtsp_url"], session["batch_duration_s"], session["_pipeline_config"], running=False,
                gcp_candidate=session["_gcp_candidate"],
            )
            state_save_failure = None
        except OSError as failure:
            state_save_failure = failure

    if is_rec:
        _stop_manual_recording()

    if state_save_failure is not None:
        _slog(f"Stop requested by client, but the stop was not saved on the box: {state_save_failure}")
        return jsonify({"ok": False, "error": f"stopped, but not saved on the box: {state_save_failure}"}), 500
    _slog("Stop requested by client")
    return jsonify({"ok": True})


@app.route("/api/stream/record_snapshot", methods=["POST"])
def api_record_snapshot():
    body = request.get_json(force=True) or {}
    rtsp_url = body.get("rtsp_url", "").strip()
    if not rtsp_url:
        return jsonify({"error": "rtsp_url required"}), 400
    snapshot_duration = int(body.get("duration_s", 60))
    if not _check_ffmpeg():
        return jsonify({"error": "ffmpeg not found"}), 500

    ok, derr = _check_desktop_writable()
    if not ok:
        return jsonify({"error": f"Desktop not writable: {derr}"}), 500

    with _snapshot_rec_lock:
        if _snapshot_rec["status"] in ("recording", "saving"):
            return jsonify({"error": "Snapshot recording already in progress"}), 409
        _snapshot_rec.update({"status": "recording", "path": None, "error": None,
                              "clip_index": 0, "total_clips": SNAPSHOT_CLIP_COUNT,
                              "saved_paths": [], "folder": None, "attempt": None})

    STREAM_TMP.mkdir(parents=True, exist_ok=True)
    t = threading.Thread(target=_run_snapshot_recording, args=(rtsp_url, snapshot_duration), daemon=True)
    t.start()
    return jsonify({"ok": True})


@app.route("/api/stream/snapshot_status", methods=["GET"])
def api_snapshot_status():
    with _snapshot_rec_lock:
        return jsonify(dict(_snapshot_rec))


@app.route("/api/stream/save_batch", methods=["POST"])
def api_stream_save_batch():
    with session_lock:
        if session["status"] != "running":
            return jsonify({"error": "No active session"}), 400
        if session["_save_next_batch"]:
            return jsonify({"error": "A save is already queued"}), 409
        if session["extra_save_status"] in ("recording", "saving"):
            return jsonify({"error": "A save is already in progress"}), 409
        session["_save_next_batch"] = True
    _slog("[save] Extra batch save queued by user")
    return jsonify({"ok": True})


@app.route("/api/stream/status", methods=["GET"])
def api_stream_status():
    snap = _session_snapshot()
    return jsonify(snap)


@app.route("/api/stream/config", methods=["PATCH"])
def api_stream_config():
    body = request.get_json(force=True) or {}
    new_duration = body.get("batch_duration_s")
    if new_duration is None:
        return jsonify({"error": "batch_duration_s required"}), 400

    new_duration = int(new_duration)
    new_duration = max(30, min(new_duration, 600))

    with session_lock:
        session["batch_duration_s"] = new_duration
        session["_drop_current_batch"] = True

    _slog(f"Batch duration changed to {new_duration}s")
    return jsonify({"ok": True})


@app.route("/api/stream/results", methods=["GET"])
def api_stream_results():
    with session_lock:
        results = list(session["results"])
    return jsonify({"results": results})


def _preview_age_seconds() -> Optional[float]:
    try:
        return time.time() - PREVIEW_PATH.stat().st_mtime
    except OSError:
        return None


def _preview_is_fresh() -> bool:
    preview_age_seconds = _preview_age_seconds()
    return preview_age_seconds is not None and preview_age_seconds < PREVIEW_FRESH_S


@app.route("/api/box/state", methods=["GET"])
def api_box_state():
    preview_age_seconds = _preview_age_seconds()
    fault_since_epoch_seconds = sensor_fault_since_epoch_seconds()
    return jsonify({
        "cameraLive": preview_age_seconds is not None and preview_age_seconds < PREVIEW_FRESH_S,
        "previewAgeSeconds": None if preview_age_seconds is None else round(max(preview_age_seconds, 0.0), 1),
        "sensorFault": fault_since_epoch_seconds is not None,
        "sensorFaultSinceEpochSeconds": fault_since_epoch_seconds,
    })


@app.route("/api/stream/probe", methods=["GET"])
def api_stream_probe():
    rtsp_url = request.args.get("rtsp_url", "").strip()
    if not rtsp_url:
        return jsonify({"ok": False, "error": "rtsp_url query param required"})

    recorder = get_camera_recorder()
    recorder.start_recording(rtsp_url)
    deadline = time.time() + PROBE_WAIT_S
    while not _preview_is_fresh():
        if time.time() > deadline:
            return jsonify({"ok": False, "error": recorder.describe_recorder_status().last_error
                            or "no video from camera"})
        time.sleep(0.5)

    pieces = sorted(BUFFER_DIR.glob("*.mkv"), key=lambda p: p.stat().st_mtime)
    info = read_video_stream_info(pieces[-1]) if pieces else None
    if info is None:
        return jsonify({"ok": False, "error": "no video from camera"})
    rate = info["avg_frame_rate"] or "0/1"
    fps = float(Fraction(rate)) if not rate.endswith("/0") else 0.0
    return jsonify({"ok": True, "fps": fps, "width": info["width"], "height": info["height"],
                    "codec": info["codec"]})


@app.route("/api/stream/recorder_status", methods=["GET"])
def api_stream_recorder_status():
    status = dataclasses.asdict(get_camera_recorder().describe_recorder_status())
    status["rtsp_url"] = mask_url_password(status["rtsp_url"])
    return jsonify(status)


@app.route("/api/stream/record/start", methods=["POST"])
def api_stream_record_start():
    body = request.get_json(silent=True) or {}
    with session_lock:
        if session.get("is_recording"):
            return jsonify({"ok": False, "error": "Manual recording already running"}), 409
        session_url = session["rtsp_url"]
    rtsp_url = ((body.get("rtsp_url") or "").strip() or session_url
                or get_camera_recorder().recording_url())
    if not rtsp_url:
        return jsonify({"ok": False, "error": "rtsp_url required"}), 400
    filename = _start_manual_recording(rtsp_url)
    return jsonify({"ok": True, "file": filename})


@app.route("/api/stream/record/stop", methods=["POST"])
def api_stream_record_stop():
    with session_lock:
        is_rec = session.get("is_recording")
    if not is_rec:
        return jsonify({"ok": False, "error": "No manual recording running"}), 400
    saved = _stop_manual_recording()
    if not saved:
        return jsonify({"ok": False, "error": "nothing was recorded"}), 500
    return jsonify({"ok": True, "file": ", ".join(p.name for p in saved)})


@app.route("/api/stream/snapshot", methods=["GET"])
def api_stream_snapshot():
    rtsp_url = request.args.get("rtsp_url", "").strip()
    if not rtsp_url:
        return jsonify({"ok": False, "error": "rtsp_url query param required"}), 400

    get_camera_recorder().start_recording(rtsp_url)
    if not _preview_is_fresh():
        return jsonify({"ok": False, "error": "no recent frame from camera"}), 502
    try:
        jpeg = PREVIEW_PATH.read_bytes()
    except OSError as e:
        return jsonify({"ok": False, "error": f"could not read preview: {e}"}), 502
    GCP_REFERENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    GCP_REFERENCE_PATH.write_bytes(jpeg)
    return Response(jpeg, mimetype="image/jpeg")


@app.route("/api/stream/snapshot/capture", methods=["POST"])
def api_stream_snapshot_capture():
    body = request.get_json(silent=True) or {}
    max_width_px = body.get("max_width_px")
    if (not isinstance(max_width_px, int) or isinstance(max_width_px, bool)
            or not SNAPSHOT_MIN_WIDTH_PX <= max_width_px <= SNAPSHOT_MAX_WIDTH_PX):
        return jsonify({"ok": False, "error": (
            f"max_width_px must be an integer from {SNAPSHOT_MIN_WIDTH_PX} to {SNAPSHOT_MAX_WIDTH_PX}")}), 400
    if not _preview_is_fresh():
        return jsonify({"ok": False, "error": "no recent frame from camera", "code": CAMERA_NOT_LIVE}), 503
    try:
        snapshot = capture_gcp_snapshot(max_width_px)
    except SnapshotUnavailableError as failure:
        return jsonify({"ok": False, "error": str(failure), "code": FRAME_UNREADABLE}), 503
    response = Response(snapshot.sent_jpeg, mimetype="image/jpeg")
    response.headers["X-Snapshot-Id"] = snapshot.snapshot_id
    response.headers["X-Source-Width"] = str(snapshot.source_width_px)
    response.headers["X-Source-Height"] = str(snapshot.source_height_px)
    response.headers["X-Image-Width"] = str(snapshot.image_width_px)
    response.headers["X-Image-Height"] = str(snapshot.image_height_px)
    return response


@app.route("/api/stream/gcps/apply", methods=["POST"])
def api_stream_gcps_apply():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "request body must be a JSON object"}), 400
    try:
        pipeline_config = build_pipeline_config(body)
        if not _preview_is_fresh():
            raise GcpApplyError(503, "the camera is not live", CAMERA_NOT_LIVE)
        with _gcp_apply_lock:
            _apply_pipeline_config(pipeline_config, body["snapshot_id"])
    except GcpApplyError as failure:
        rejection_body = {"ok": False, "error": failure.reason}
        if failure.rejection_code is not None:
            rejection_body["code"] = failure.rejection_code
        return jsonify(rejection_body), failure.status
    return jsonify({"ok": True})


def _apply_pipeline_config(pipeline_config, snapshot_id):
    with session_lock:
        session_status = session["status"]
        running_rtsp_url = session["rtsp_url"]
        running_batch_duration_s = session["batch_duration_s"]
        running_pipeline_config = session["_pipeline_config"]
        running_candidate = session["_gcp_candidate"]
        running_stop_event = session["_stop_event"]
    if session_status == "stopping":
        raise GcpApplyError(503, "the session is stopping; try again shortly")
    saved_state = load_station_state()
    if session_status != "running":
        if saved_state is None:
            raise GcpApplyError(503, "no camera address is saved on the box", NO_STATION_SETUP)
        if not _check_ffmpeg():
            raise GcpApplyError(503, "ffmpeg not found on the box")

    reference_files_before_apply = _read_gcp_reference_files()
    reference_paths_changed_by_apply = set()
    session_switched_to_new_config = False
    try:
        if session_status != "running":
            with session_lock:
                if session["status"] in ("running", "stopping"):
                    raise GcpApplyError(503, "the session started or is stopping; try again")
                session["_gcp_candidate"] = None
        if session_status == "running":
            previous_pipeline_config, unproven_candidate = running_pipeline_config, running_candidate
        else:
            previous_pipeline_config = saved_state["pipeline_config"]
            unproven_candidate = saved_state.get("gcp_candidate")
        if unproven_candidate:
            gcp_candidate = {
                "id": new_gcp_candidate({})["id"],
                "previous_pipeline_config": unproven_candidate["previous_pipeline_config"],
            }
        elif previous_pipeline_config:
            gcp_candidate = new_gcp_candidate(previous_pipeline_config)
            reference_paths_changed_by_apply.add(streaming_config.GCP_REFERENCE_PREVIOUS_PATH)
            keep_previous_reference_for_candidate()
        else:
            gcp_candidate = None

        if session_status == "running":
            with session_lock:
                if session["status"] != "running" or session["_stop_event"] is not running_stop_event:
                    raise GcpApplyError(503, "the session stopped; try again")
                reference_paths_changed_by_apply.add(GCP_REFERENCE_PATH)
                _install_gcp_reference(snapshot_id)
                session["_pipeline_config"] = pipeline_config
                session["_gcp_candidate"] = gcp_candidate
                session_switched_to_new_config = True
                try:
                    save_station_state(
                        running_rtsp_url, running_batch_duration_s, pipeline_config, running=True,
                        gcp_candidate=gcp_candidate,
                    )
                except OSError as failure:
                    raise GcpApplyError(
                        500, f"the new settings are in use but were not saved on the box: {failure}"
                    ) from failure
        else:
            reference_paths_changed_by_apply.add(GCP_REFERENCE_PATH)
            _install_gcp_reference(snapshot_id)
            try:
                _launch_session(
                    saved_state["rtsp_url"], saved_state["batch_duration_s"], pipeline_config,
                    gcp_candidate=gcp_candidate,
                )
            except SessionAlreadyRunningError as failure:
                raise GcpApplyError(503, "the session is already starting; try again") from failure
            except SessionStateNotSavedError as failure:
                session_switched_to_new_config = True
                raise GcpApplyError(500, str(failure)) from failure
            except OSError as failure:
                raise GcpApplyError(503, f"could not start processing: {failure}") from failure
    except BaseException:
        if not session_switched_to_new_config:
            _restore_gcp_reference_files_or_log({
                reference_path: reference_jpeg
                for reference_path, reference_jpeg in reference_files_before_apply.items()
                if reference_path in reference_paths_changed_by_apply
            })
        raise
    if session_status == "running":
        _slog(f"GCPs from snapshot {snapshot_id} applied to the running session")


def _read_gcp_reference_files():
    reference_files = {}
    for reference_path in (GCP_REFERENCE_PATH, streaming_config.GCP_REFERENCE_PREVIOUS_PATH):
        try:
            reference_files[reference_path] = reference_path.read_bytes()
        except FileNotFoundError:
            reference_files[reference_path] = None
    return reference_files


def _restore_gcp_reference_files_or_log(reference_files):
    for reference_path, reference_jpeg in reference_files.items():
        try:
            if reference_jpeg is None:
                reference_path.unlink(missing_ok=True)
                continue
            temporary_reference = reference_path.with_suffix(".restore.tmp")
            temporary_reference.write_bytes(reference_jpeg)
            os.replace(temporary_reference, reference_path)
        except OSError as failure:
            _slog(f"Could not put {reference_path.name} back after a failed GCP apply: {failure}")


def _install_gcp_reference(snapshot_id):
    stored_snapshot = SNAPSHOT_DIR / f"{snapshot_id}.jpg"
    GCP_REFERENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary_reference = GCP_REFERENCE_PATH.with_suffix(".install.tmp")
    try:
        shutil.copyfile(stored_snapshot, temporary_reference)
        os.replace(temporary_reference, GCP_REFERENCE_PATH)
    except OSError as failure:
        raise GcpApplyError(404, "the box no longer holds that snapshot", SNAPSHOT_EXPIRED) from failure


@app.route("/api/results/outbox", methods=["GET"])
def api_results_outbox_list():
    limit = request.args.get("limit", default=20, type=int)
    return jsonify({"results": list_unreported_results(max(1, min(limit, 100)))})


@app.route("/api/results/outbox/<result_id>", methods=["DELETE"])
def api_results_outbox_acknowledge(result_id):
    if not acknowledge_result(result_id):
        return jsonify({"ok": False, "error": "unknown result"}), 404
    return jsonify({"ok": True})


@app.route("/api/stream/live", methods=["GET"])
def api_stream_live():
    rtsp_url = request.args.get("rtsp_url", "").strip()
    if not rtsp_url:
        return jsonify({"error": "rtsp_url required"}), 400

    get_camera_recorder().start_recording(rtsp_url)

    def generate():
        last_mtime = None
        while True:
            try:
                mtime = PREVIEW_PATH.stat().st_mtime
                jpeg = PREVIEW_PATH.read_bytes() if mtime != last_mtime else None
            except OSError:
                jpeg = None
            if jpeg:
                last_mtime = mtime
                yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                       + jpeg + b"\r\n")
            time.sleep(0.25)

    resp = Response(
        stream_with_context(generate()),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@app.route("/api/sensor/config", methods=["GET"])
def api_sensor_config_get():
    if SENSOR_CONFIG_PATH.exists():
        return jsonify(json.loads(SENSOR_CONFIG_PATH.read_text()))
    return jsonify({})


@app.route("/api/sensor/config", methods=["POST"])
def api_sensor_config_save():
    data = request.get_json(force=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected JSON object"}), 400
    try:
        save_sensor_settings_keeping_enabled(SENSOR_CONFIG_PATH, data)
    except OSError as failure:
        _slog(f"Sensor settings not saved: {failure}")
        return jsonify({"error": f"Sensor settings could not be saved: {failure}"}), 500
    return jsonify({"ok": True})


@app.route("/api/sensor/test", methods=["POST"])
def api_sensor_test():
    sensor_cfg = request.get_json(force=True)
    try:
        with sensor_read_lock:
            distance_m, raw = read_sensor_once(sensor_cfg)
        return jsonify({"ok": True, "value_m": distance_m, "value_raw": raw, "unit": sensor_cfg.get("unit", "m")})
    except RuntimeError as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/api/sensor/ports", methods=["GET"])
def api_sensor_ports():
    return jsonify({"ports": list_com_ports()})


def _resume_saved_session():
    saved_state = load_station_state()
    if saved_state is None or not saved_state.get("running"):
        return
    if not _check_ffmpeg():
        _slog("Saved session not resumed: ffmpeg not found")
        return
    try:
        _launch_session(
            saved_state["rtsp_url"], saved_state["batch_duration_s"], saved_state["pipeline_config"],
            gcp_candidate=saved_state.get("gcp_candidate"),
        )
        _slog("Saved session resumed after restart")
    except OSError as failure:
        _slog(f"Saved session not resumed: {failure}")


if __name__ == "__main__":
    ensure_dirs()
    migrate_legacy_sensor_settings()
    start_water_level_sensor_reader()
    _resume_saved_session()
    banner = "\n".join([
        "",
        "================================================",
        "  Pravah Stream Mode — Local Server",
        "================================================",
        "  http://localhost:5002",
        "  Press Ctrl+C to stop.",
        "================================================",
    ])
    print(banner)
    app.run(host="127.0.0.1", port=5002, debug=False, threaded=True)
