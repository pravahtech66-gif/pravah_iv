import json
import threading
import types

import cv2
import numpy as np
import pytest

import app_stream
from streaming import config as streaming_config
from streaming import processor
from streaming import results_outbox
from streaming import water_level_sensor
from streaming.session import session, session_lock
from streaming.station_state import save_station_state

SENSOR_DISTANCE_M = 2.0
LENS_HEIGHT_M = 5.5
SNAPSHOT_ID = "ab" * 16
SAVED_CONFIG = {
    "lens_position": [3.0, -4.0, LENS_HEIGHT_M],
    "h_a": 1.25,
    "gcps": {"z_0": 1.25, "h_ref": 1.25, "src": [[1, 1]], "dst": [[0, 0, 0]]},
}


@pytest.fixture()
def fake_clip_work(monkeypatch, tmp_path):
    configs_measured = []
    pipeline_behaviours = []

    def fake_run_pipeline(config, video_path, job_state, job_id, output_dir):
        configs_measured.append(config)
        behaviour = pipeline_behaviours.pop(0) if pipeline_behaviours else "measure"
        if behaviour == "hang":
            threading.Event().wait(2)
        return {"mean_speed": 0.5, "median_speed": 0.5, "max_speed": 0.9}

    monkeypatch.setattr(processor, "run_pipeline", fake_run_pipeline)
    monkeypatch.setattr(processor, "check_clip_integrity", lambda path, duration: types.SimpleNamespace(passed=True))
    monkeypatch.setattr(processor, "_assess_fitness_or_none", lambda path, config: None)
    monkeypatch.setattr(processor, "_cleanup_file", lambda path: None)
    monkeypatch.setattr(water_level_sensor, "_latest_reading", None)
    return {"configs_measured": configs_measured, "pipeline_behaviours": pipeline_behaviours, "tmp_path": tmp_path}


def run_processor_on_clips(monkeypatch, tmp_path, clip_count):
    queued_clips = [(tmp_path / f"clip_{index}.mp4", index) for index in range(clip_count)]
    stop_event = threading.Event()
    batch_ready_event = threading.Event()

    def take_next_clip():
        if queued_clips:
            return queued_clips.pop(0)
        stop_event.set()
        batch_ready_event.set()
        return None

    monkeypatch.setattr(processor, "take_oldest_clip", take_next_clip)
    with session_lock:
        session["_output_dir"] = tmp_path
    processor._processor_thread(stop_event, batch_ready_event)


def set_running_session(pipeline_config, batch_duration_s=60):
    with session_lock:
        session.update({
            "status": "running", "rtsp_url": "rtsp://cam", "batch_duration_s": batch_duration_s,
            "_pipeline_config": pipeline_config, "_stop_event": threading.Event(),
        })


def take_sensor_reading(monkeypatch, sensor_settings_path):
    sensor_settings_path.write_text(json.dumps({"protocol": "modbus_tcp", "_enabled": True}))
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: (SENSOR_DISTANCE_M, 200))
    water_level_sensor.read_water_level_sensor_now()


@pytest.fixture()
def sensor_settings_path(tmp_path, monkeypatch):
    settings_path = tmp_path / "sensor_config.json"
    monkeypatch.setattr(streaming_config, "SENSOR_CONFIG_PATH", settings_path)
    return settings_path


def assert_sensor_water_level_with_survey_levels_untouched(measured_config):
    assert measured_config["h_a"] == pytest.approx(LENS_HEIGHT_M - SENSOR_DISTANCE_M)
    assert measured_config["gcps"]["z_0"] == 1.25
    assert measured_config["gcps"]["h_ref"] == 1.25


def test_a_clip_is_measured_with_the_latest_reading(clean_state, fake_clip_work, sensor_settings_path, monkeypatch):
    set_running_session(json.loads(json.dumps(SAVED_CONFIG)))
    take_sensor_reading(monkeypatch, sensor_settings_path)
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: (3.0, 300))
    water_level_sensor.read_water_level_sensor_now()

    run_processor_on_clips(monkeypatch, fake_clip_work["tmp_path"], 1)

    assert fake_clip_work["configs_measured"][0]["h_a"] == pytest.approx(LENS_HEIGHT_M - 3.0)
    with session_lock:
        assert session["_pipeline_config"]["h_a"] == 1.25


def test_a_reading_never_changes_z_0_or_h_ref(clean_state, fake_clip_work, sensor_settings_path, monkeypatch):
    set_running_session(json.loads(json.dumps(SAVED_CONFIG)))
    take_sensor_reading(monkeypatch, sensor_settings_path)

    run_processor_on_clips(monkeypatch, fake_clip_work["tmp_path"], 1)

    assert_sensor_water_level_with_survey_levels_untouched(fake_clip_work["configs_measured"][0])


def test_without_a_reading_the_clip_uses_the_given_water_level(clean_state, fake_clip_work, monkeypatch):
    set_running_session(json.loads(json.dumps(SAVED_CONFIG)))

    run_processor_on_clips(monkeypatch, fake_clip_work["tmp_path"], 1)

    assert fake_clip_work["configs_measured"][0]["h_a"] == 1.25


@pytest.fixture()
def launch_without_threads(monkeypatch, tmp_path):
    monkeypatch.setattr(app_stream, "_recorder_thread", lambda *arguments: None)
    monkeypatch.setattr(app_stream, "_processor_thread", lambda *arguments: None)
    monkeypatch.setattr(app_stream, "_check_ffmpeg", lambda: True)
    monkeypatch.setattr(app_stream, "RESULTS_ROOT", tmp_path / "results")
    monkeypatch.setattr(app_stream, "DESKTOP", tmp_path / "Desktop")


def test_a_restart_after_a_reboot_gets_the_sensor_water_level(
    clean_state, fake_clip_work, sensor_settings_path, launch_without_threads, monkeypatch
):
    save_station_state("rtsp://cam", 60, SAVED_CONFIG, running=True)
    app_stream._resume_saved_session()
    take_sensor_reading(monkeypatch, sensor_settings_path)

    run_processor_on_clips(monkeypatch, fake_clip_work["tmp_path"], 1)

    assert_sensor_water_level_with_survey_levels_untouched(fake_clip_work["configs_measured"][0])


def test_a_remote_apply_gets_the_sensor_water_level(
    client, clean_state, fake_clip_work, sensor_settings_path, launch_without_threads, monkeypatch, tmp_path
):
    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    encoded_ok, jpeg = cv2.imencode(".jpg", np.zeros((1000, 2000, 3), dtype=np.uint8))
    assert encoded_ok
    (snapshot_dir / f"{SNAPSHOT_ID}.jpg").write_bytes(jpeg.tobytes())
    monkeypatch.setattr(streaming_config, "SNAPSHOT_DIR", snapshot_dir)
    monkeypatch.setattr(app_stream, "SNAPSHOT_DIR", snapshot_dir)
    monkeypatch.setattr(app_stream, "GCP_REFERENCE_PATH", tmp_path / "gcp_reference.jpg")
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PATH", tmp_path / "gcp_reference.jpg")
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PREVIOUS_PATH", tmp_path / "gcp_reference_previous.jpg")
    monkeypatch.setattr(app_stream, "_preview_is_fresh", lambda: True)
    save_station_state("rtsp://cam", 60, SAVED_CONFIG, running=False)
    response = client.post("/api/stream/gcps/apply", json={
        "snapshot_id": SNAPSHOT_ID,
        "image_width_px": 1000,
        "image_height_px": 500,
        "gcp_pixels": [[100, 100], [900, 100], [900, 400], [100, 400]],
        "gcp_world": [[0, 0, 0], [8, 0, 0.1], [8, 6, 0.2], [0, 6, 0]],
        "lens_position": [3.0, -4.0, LENS_HEIGHT_M],
        "water_surface_elevation": 1.25,
        "aoi_corners": [[200, 150], [800, 150], [800, 350], [200, 350]],
    })
    assert response.status_code == 200
    take_sensor_reading(monkeypatch, sensor_settings_path)

    run_processor_on_clips(monkeypatch, fake_clip_work["tmp_path"], 1)

    assert_sensor_water_level_with_survey_levels_untouched(fake_clip_work["configs_measured"][0])


def test_a_timed_out_clip_is_reported_once_and_the_session_keeps_running(clean_state, fake_clip_work, monkeypatch):
    monkeypatch.setattr(processor, "PIPELINE_TIMEOUT_MINIMUM_SECONDS", 0)
    set_running_session(json.loads(json.dumps(SAVED_CONFIG)), batch_duration_s=0.02)
    fake_clip_work["pipeline_behaviours"].extend(["hang", "measure"])

    run_processor_on_clips(monkeypatch, fake_clip_work["tmp_path"], 2)

    reports = results_outbox.list_unreported_results(10)
    timed_out_reports = [report for report in reports if report["status"] == "timed_out"]
    assert len(timed_out_reports) == 1
    assert timed_out_reports[0]["batch"] == 0
    assert timed_out_reports[0]["timeoutSeconds"] == pytest.approx(0.1)
    assert timed_out_reports[0]["measuredAt"].endswith("Z")
    assert timed_out_reports[0]["meanSpeed"] is None
    assert [report["status"] for report in reports].count("ok") == 1
    with session_lock:
        assert session["status"] == "running"
        assert [result["batch"] for result in session["results"]] == [1]


def test_the_timeout_minimum_is_unchanged():
    assert processor.PIPELINE_TIMEOUT_MINIMUM_SECONDS == 120


def test_an_ordinary_report_has_no_timeout_field(clean_state):
    results_outbox.queue_result_for_report(
        {"batch": 1, "ts": 1796669777.0, "mean_speed": 0.4, "median_speed": 0.4, "max_speed": 0.5}, 1.0
    )

    assert "timeoutSeconds" not in results_outbox.list_unreported_results(10)[0]
