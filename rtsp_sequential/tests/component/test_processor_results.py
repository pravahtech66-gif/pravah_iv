import copy
import importlib.util
import pathlib
import sys
import threading
import time
import types

import cv2
import numpy as np
import pytest

import streaming.clip_queue as clip_queue
from streaming import config as streaming_config
from streaming.models.fitness_verdict import FitnessVerdict
from streaming.models.integrity_verdict import IntegrityVerdict
from streaming.station_state import load_station_state, save_station_state
from streaming.session import _SESSION_DEFAULTS, batch_finished_event, session, session_lock

PROCESSOR_PATH = pathlib.Path(__file__).resolve().parents[2] / "streaming" / "processor.py"
WAIT_LIMIT_SECONDS = 10
CONFIG = {"gcps": {"src": [], "dst": []}, "aoi_corners": [[0, 0], [1, 0], [1, 1], [0, 1]], "h_a": 0}


@pytest.fixture()
def processor_environment(tmp_path, monkeypatch):
    fake_piv = types.ModuleType("piv")
    fake_piv.run_pipeline = lambda *arguments: {}
    monkeypatch.setitem(sys.modules, "piv", fake_piv)
    specification = importlib.util.spec_from_file_location("processor_under_test", PROCESSOR_PATH)
    processor = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(processor)

    queue_dir = tmp_path / "queue"
    output_dir = tmp_path / "results" / "stream_test"
    queue_dir.mkdir(parents=True)
    output_dir.mkdir(parents=True)
    monkeypatch.setattr(clip_queue, "QUEUE_DIR", queue_dir)
    monkeypatch.setattr(processor, "GCP_REFERENCE_PATH", tmp_path / "missing_reference.jpg")
    cleared = []
    monkeypatch.setattr(processor, "clear_session_files", lambda: cleared.append(True))
    monkeypatch.setattr(processor, "check_clip_integrity",
                        lambda path, duration: IntegrityVerdict(passed=True, metrics={"frames": 1500}))
    monkeypatch.setattr(processor, "assess_clip_fitness",
                        lambda path, config, reference: FitnessVerdict(score=10.0, status="ok"))

    pipeline_calls = []

    def fake_pipeline(config, video_path, job_state, job_id, out):
        pipeline_calls.append(video_path)
        (pathlib.Path(out) / "result.png").write_bytes(b"png")
        (pathlib.Path(out) / "debug.json").write_text("{}")
        return {"mean_speed": 0.4, "median_speed": 0.41, "max_speed": 0.7}

    monkeypatch.setattr(processor, "run_pipeline", fake_pipeline)

    clip = queue_dir / "batch_00000.mp4"
    clip.write_bytes(b"clip")
    with session_lock:
        session.clear()
        session.update(copy.deepcopy(_SESSION_DEFAULTS))
        session.update({"status": "running", "batch_duration_s": 60, "_output_dir": output_dir,
                        "_pipeline_config": copy.deepcopy(CONFIG), "rtsp_url": "rtsp://camera/test"})
        session["_capture_times"][0] = (1000.0, 1065.0)
    batch_finished_event.clear()
    stop_event = threading.Event()
    ready_event = threading.Event()
    thread = threading.Thread(target=processor._processor_thread, args=(stop_event, ready_event), daemon=True)

    def run_until_result():
        thread.start()
        deadline = time.time() + WAIT_LIMIT_SECONDS
        while time.time() < deadline and not batch_finished_event.is_set():
            time.sleep(0.02)
        stop_event.set()
        thread.join(timeout=WAIT_LIMIT_SECONDS)
        assert not thread.is_alive()

    yield types.SimpleNamespace(processor=processor, clip=clip, output_dir=output_dir, cleared=cleared,
                                pipeline_calls=pipeline_calls, run=run_until_result, monkeypatch=monkeypatch,
                                stop_event=stop_event)


def _single_result():
    with session_lock:
        assert len(session["results"]) == 1
        return copy.deepcopy(session["results"][0])


def test_processed_clip_reports_raw_phase_times_and_leaves_no_files(processor_environment):
    environment = processor_environment
    environment.run()
    result = _single_result()
    assert result["mean_speed"] == 0.4
    assert result["rejected_reason"] is None
    assert result["capture_started_at"] == 1000.0
    assert result["capture_finished_at"] == 1065.0
    assert (result["integrity_started_at"] <= result["integrity_finished_at"]
            <= result["fitness_finished_at"] <= result["algorithm_finished_at"])
    assert not environment.clip.exists()
    assert list(environment.output_dir.iterdir()) == []
    assert environment.cleared == [True]
    assert batch_finished_event.is_set()
    with session_lock:
        assert session["batch_index_processing"] is None
        assert session["_capture_times"] == {}


def test_clip_rejected_by_the_integrity_check_is_reported_without_running_the_algorithm(processor_environment):
    environment = processor_environment
    environment.monkeypatch.setattr(environment.processor, "check_clip_integrity",
                                    lambda path, duration: IntegrityVerdict(passed=False, reasons=["stalled for 3 s"]))
    environment.run()
    result = _single_result()
    assert "stalled for 3 s" in result["rejected_reason"]
    assert result["mean_speed"] is None
    assert result["integrity_finished_at"] is not None
    assert result["fitness_finished_at"] is None
    assert result["algorithm_finished_at"] is None
    assert environment.pipeline_calls == []
    assert not environment.clip.exists()


def test_clip_where_the_camera_moved_is_reported_without_running_the_algorithm(processor_environment):
    environment = processor_environment
    environment.monkeypatch.setattr(
        environment.processor, "assess_clip_fitness",
        lambda path, config, reference: FitnessVerdict(score=10.0, status="invalid",
                                                       reasons=["camera has moved by 12.0 px"]))
    environment.run()
    result = _single_result()
    assert "camera has moved" in result["rejected_reason"]
    assert result["fitness_finished_at"] is not None
    assert result["algorithm_finished_at"] is None
    assert environment.pipeline_calls == []
    assert not environment.clip.exists()
    assert list(environment.output_dir.iterdir()) == []


def test_algorithm_failure_is_reported_and_files_are_still_removed(processor_environment):
    environment = processor_environment

    def failing_pipeline(config, video_path, job_state, job_id, out):
        (pathlib.Path(out) / "partial.png").write_bytes(b"png")
        raise RuntimeError("bad geometry")

    environment.monkeypatch.setattr(environment.processor, "run_pipeline", failing_pipeline)
    environment.run()
    result = _single_result()
    assert "pipeline error: bad geometry" in result["rejected_reason"]
    assert result["algorithm_finished_at"] is None
    assert not environment.clip.exists()
    assert list(environment.output_dir.iterdir()) == []
    assert batch_finished_event.is_set()


def test_the_overlay_picture_of_a_measured_clip_is_kept_for_upload_while_the_output_folder_is_emptied(processor_environment):
    import streaming.results_outbox as results_outbox
    environment = processor_environment

    def pipeline_with_overlay(config, video_path, job_state, job_id, out):
        (pathlib.Path(out) / "batch_00000_camera_overlay_quasi.png").write_bytes(b"overlay-png")
        (pathlib.Path(out) / "batch_00000_piv_quasi_auto_x.png").write_bytes(b"other-png")
        return {"mean_speed": 0.4, "median_speed": 0.41, "max_speed": 0.7}

    environment.monkeypatch.setattr(environment.processor, "run_pipeline", pipeline_with_overlay)
    environment.run()

    report = results_outbox.list_unreported_results(1)[0]
    assert results_outbox.read_result_photo(report["arrowPhotoName"]) == b"overlay-png"
    environment.monkeypatch.setattr(results_outbox.time, "time", lambda: 4102444800.0)
    assert results_outbox.list_result_photos(10) == [report["arrowPhotoName"]]
    assert list(environment.output_dir.iterdir()) == []


def test_the_overlay_picture_is_not_asked_for_when_no_photo_is_wanted_yet(processor_environment):
    environment = processor_environment
    asked_to_skip = []

    def pipeline_recording_the_switch(config, video_path, job_state, job_id, out):
        asked_to_skip.append(job_state.get("skip_camera_overlay"))
        return {"mean_speed": 0.4, "median_speed": 0.41, "max_speed": 0.7}

    environment.monkeypatch.setattr(environment.processor, "run_pipeline", pipeline_recording_the_switch)
    environment.run()

    assert asked_to_skip == [True]


def test_the_overlay_picture_is_asked_for_when_the_run_starts_within_five_minutes_of_the_target(processor_environment):
    environment = processor_environment
    asked_to_skip = []
    first_target = 21600 * 1000
    with session_lock:
        session["_capture_times"][0] = (first_target - 240.0, first_target - 180.0)

    def pipeline_recording_the_switch(config, video_path, job_state, job_id, out):
        asked_to_skip.append(job_state.get("skip_camera_overlay"))
        return {"mean_speed": 0.4, "median_speed": 0.41, "max_speed": 0.7}

    environment.monkeypatch.setattr(environment.processor, "run_pipeline", pipeline_recording_the_switch)
    environment.run()

    assert asked_to_skip == [False]


def test_a_clip_where_the_camera_moved_queues_no_photo(processor_environment):
    import streaming.results_outbox as results_outbox
    environment = processor_environment
    environment.monkeypatch.setattr(
        environment.processor, "assess_clip_fitness",
        lambda path, config, reference: FitnessVerdict(score=10.0, status="invalid", reasons=["camera has moved"]))
    environment.run()

    assert "arrowPhotoName" not in results_outbox.list_unreported_results(1)[0]
    assert results_outbox.list_result_photos(10) == []


def test_a_processor_left_over_from_a_stopped_session_leaves_the_new_session_alone(processor_environment):
    environment = processor_environment

    def pipeline_during_which_a_new_session_starts(config, video_path, job_state, job_id, out):
        environment.stop_event.set()
        with session_lock:
            session["_stop_event"] = threading.Event()
        environment.clip.write_bytes(b"clip of the new session")
        return {"mean_speed": 0.4, "median_speed": 0.41, "max_speed": 0.7}

    with session_lock:
        session["_stop_event"] = environment.stop_event
    environment.monkeypatch.setattr(environment.processor, "run_pipeline", pipeline_during_which_a_new_session_starts)
    environment.run()

    with session_lock:
        assert session["results"] == []
    assert environment.clip.read_bytes() == b"clip of the new session"
    assert environment.cleared == []
    assert not batch_finished_event.is_set()


@pytest.mark.parametrize("pipeline_fails", [False, True])
def test_settling_new_gcps_after_stop_leaves_the_station_stopped(processor_environment, pipeline_fails):
    environment = processor_environment
    candidate = {"id": "c" * 32, "previous_pipeline_config": copy.deepcopy(CONFIG)}
    with session_lock:
        session["_gcp_candidate"] = candidate

    def pipeline_during_which_stop_is_requested(config, video_path, job_state, job_id, out):
        environment.stop_event.set()
        with session_lock:
            session["status"] = "stopping"
        save_station_state("rtsp://camera/test", 60, config, running=False, gcp_candidate=candidate)
        if pipeline_fails:
            raise RuntimeError("bad geometry")
        return {"mean_speed": 0.4, "median_speed": 0.41, "max_speed": 0.7}

    environment.monkeypatch.setattr(environment.processor, "run_pipeline", pipeline_during_which_stop_is_requested)
    environment.run()

    saved_state = load_station_state()
    assert saved_state["running"] is False
    assert saved_state["gcp_candidate"] is None


def test_the_picture_of_another_clip_is_not_attached_to_a_result(processor_environment):
    import streaming.results_outbox as results_outbox
    environment = processor_environment

    def pipeline_next_to_a_late_picture(config, video_path, job_state, job_id, out):
        (pathlib.Path(out) / "batch_00009_camera_overlay_quasi.png").write_bytes(b"late-png")
        return {"mean_speed": 0.4, "median_speed": 0.41, "max_speed": 0.7}

    environment.monkeypatch.setattr(environment.processor, "run_pipeline", pipeline_next_to_a_late_picture)
    environment.run()

    assert "arrowPhotoName" not in results_outbox.list_unreported_results(1)[0]


def _replaced_camera_marker(environment, tmp_path):
    marker_path = tmp_path / "replaced_camera_unproven"
    marker_path.write_bytes(b"")
    environment.monkeypatch.setattr(streaming_config, "REPLACED_CAMERA_MARKER_PATH", marker_path)
    return marker_path


def test_a_clip_of_another_resolution_than_the_gcp_picture_is_not_measured(processor_environment, tmp_path):
    import streaming.results_outbox as results_outbox
    environment = processor_environment
    reference_path = tmp_path / "reference.jpg"
    cv2.imwrite(str(reference_path), np.zeros((100, 200), np.uint8))
    environment.monkeypatch.setattr(environment.processor, "GCP_REFERENCE_PATH", reference_path)
    environment.monkeypatch.setattr(environment.processor, "read_video_stream_info",
                                    lambda path: {"width": 400, "height": 200})

    environment.run()

    assert environment.pipeline_calls == []
    report = results_outbox.list_unreported_results(1)[0]
    assert report["status"] == "camera_moved"
    assert "resolution differs" in report["fitnessReasons"][0]


def test_a_measurement_that_works_on_a_replaced_camera_settles_it(processor_environment, tmp_path):
    environment = processor_environment
    marker_path = _replaced_camera_marker(environment, tmp_path)

    environment.run()

    assert not marker_path.exists()


def test_a_measurement_that_fails_on_a_replaced_camera_reports_it_as_unproven(processor_environment, tmp_path):
    import streaming.results_outbox as results_outbox
    environment = processor_environment
    marker_path = _replaced_camera_marker(environment, tmp_path)

    def failing_pipeline(config, video_path, job_state, job_id, out):
        raise RuntimeError("bad geometry")

    environment.monkeypatch.setattr(environment.processor, "run_pipeline", failing_pipeline)
    environment.run()

    report = results_outbox.list_unreported_results(1)[0]
    assert report["status"] == "camera_replaced_unproven"
    assert "the measurement failed on the replaced camera: bad geometry" in report["fitnessReasons"][0]
    assert marker_path.exists()


def test_a_moved_view_on_a_replaced_camera_is_still_reported_as_camera_moved(processor_environment, tmp_path):
    import streaming.results_outbox as results_outbox
    environment = processor_environment
    marker_path = _replaced_camera_marker(environment, tmp_path)
    environment.monkeypatch.setattr(
        environment.processor, "assess_clip_fitness",
        lambda path, config, reference: FitnessVerdict(score=10.0, status="invalid",
                                                       reasons=["camera has moved by 12.0 px"]))

    environment.run()

    report = results_outbox.list_unreported_results(1)[0]
    assert report["status"] == "camera_moved"
    assert "camera has moved" in report["fitnessReasons"][0]
    assert marker_path.exists()


def test_a_replacement_while_a_clip_is_measured_stays_unsettled(processor_environment, tmp_path):
    environment = processor_environment
    marker_path = tmp_path / "replaced_camera_unproven"
    environment.monkeypatch.setattr(streaming_config, "REPLACED_CAMERA_MARKER_PATH", marker_path)

    def pipeline_during_which_the_camera_is_replaced(config, video_path, job_state, job_id, out):
        marker_path.write_bytes(b"")
        with session_lock:
            session["rtsp_url"] = "rtsp://replacement"
            session["_camera_replacement_count"] += 1
        return {"mean_speed": 0.4, "median_speed": 0.41, "max_speed": 0.7}

    environment.monkeypatch.setattr(environment.processor, "run_pipeline",
                                    pipeline_during_which_the_camera_is_replaced)
    environment.run()

    assert marker_path.exists()


def test_a_clip_from_the_old_camera_does_not_settle_the_replaced_one(processor_environment, tmp_path):
    environment = processor_environment
    marker_path = _replaced_camera_marker(environment, tmp_path)
    with session_lock:
        session["_camera_replacement_count"] = 1
        session["_clip_camera_replacement_counts"][0] = 0

    environment.run()

    assert marker_path.exists()


def test_a_measurement_that_times_out_on_a_replaced_camera_reports_it_as_unproven(processor_environment, tmp_path):
    import streaming.results_outbox as results_outbox
    environment = processor_environment
    _replaced_camera_marker(environment, tmp_path)

    class WorkerThatNeverFinishes:
        def __init__(self, target, daemon):
            pass

        def start(self):
            pass

        def join(self, timeout):
            pass

        def is_alive(self):
            return True

    environment.monkeypatch.setattr(environment.processor, "threading",
                                    types.SimpleNamespace(Thread=WorkerThatNeverFinishes, Event=threading.Event))
    environment.run()

    report = results_outbox.list_unreported_results(1)[0]
    assert report["status"] == "camera_replaced_unproven"
    assert "pipeline timed out" in report["fitnessReasons"][0]


def test_a_replacement_with_the_same_address_while_a_clip_is_measured_does_not_settle_it(
        processor_environment, tmp_path):
    from streaming import camera_address
    environment = processor_environment
    marker_path = tmp_path / "replaced_camera_unproven"
    environment.monkeypatch.setattr(streaming_config, "REPLACED_CAMERA_MARKER_PATH", marker_path)

    def pipeline_during_which_the_same_address_is_sent_again(config, video_path, job_state, job_id, out):
        camera_address.replace_camera_address("rtsp://camera/test")
        return {"mean_speed": 0.4, "median_speed": 0.41, "max_speed": 0.7}

    environment.monkeypatch.setattr(environment.processor, "run_pipeline",
                                    pipeline_during_which_the_same_address_is_sent_again)
    environment.run()

    assert marker_path.exists()


def test_a_failure_of_a_clip_from_before_a_same_address_replacement_is_not_blamed_on_the_new_camera(
        processor_environment, tmp_path):
    import streaming.results_outbox as results_outbox
    from streaming import camera_address
    environment = processor_environment
    marker_path = tmp_path / "replaced_camera_unproven"
    environment.monkeypatch.setattr(streaming_config, "REPLACED_CAMERA_MARKER_PATH", marker_path)

    def pipeline_that_fails_after_the_same_address_is_sent_again(config, video_path, job_state, job_id, out):
        camera_address.replace_camera_address("rtsp://camera/test")
        raise RuntimeError("bad geometry")

    environment.monkeypatch.setattr(environment.processor, "run_pipeline",
                                    pipeline_that_fails_after_the_same_address_is_sent_again)
    environment.run()

    assert results_outbox.list_unreported_results(1) == []
    assert marker_path.exists()


def test_a_clip_recorded_after_a_same_address_replacement_settles_it(processor_environment, tmp_path):
    from streaming import camera_address
    environment = processor_environment
    marker_path = tmp_path / "replaced_camera_unproven"
    environment.monkeypatch.setattr(streaming_config, "REPLACED_CAMERA_MARKER_PATH", marker_path)
    camera_address.replace_camera_address("rtsp://camera/test")
    with session_lock:
        session["_clip_camera_replacement_counts"][0] = session["_camera_replacement_count"]
    assert marker_path.exists()

    environment.run()

    assert not marker_path.exists()


def test_session_results_keep_only_the_most_recent_ones(processor_environment):
    processor = processor_environment.processor
    with session_lock:
        session["results"] = [{"batch": batch} for batch in range(processor.SESSION_RESULTS_MAX_COUNT)]

    processor._record_session_result({"batch": processor.SESSION_RESULTS_MAX_COUNT}, processor_environment.stop_event)

    with session_lock:
        batches = [result["batch"] for result in session["results"]]
    assert len(batches) == processor.SESSION_RESULTS_MAX_COUNT
    assert batches[0] == 1
    assert batches[-1] == processor.SESSION_RESULTS_MAX_COUNT


def test_session_files_are_cleared_under_the_session_lock(processor_environment):
    environment = processor_environment
    lock_held_while_clearing = []
    environment.monkeypatch.setattr(environment.processor, "clear_session_files",
                                    lambda: lock_held_while_clearing.append(session_lock.locked()))
    environment.run()
    assert lock_held_while_clearing == [True]
