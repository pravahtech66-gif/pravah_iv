import threading

import cv2
import numpy as np
import pytest

import app_stream
from streaming import config as streaming_config
from streaming.session import session, session_lock
from streaming.station_state import load_station_state, save_station_state

SNAPSHOT_ID = "ab" * 16
RUNNING_CONFIG = {"h_a": 0.5}


@pytest.fixture()
def environment(monkeypatch, tmp_path):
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
    monkeypatch.setattr(app_stream, "_check_ffmpeg", lambda: True)
    monkeypatch.setattr(app_stream, "_preview_is_fresh", lambda: True)
    launches = []

    def record_launch(rtsp_url, batch_duration_s, config, *rest, gcp_candidate=None):
        launches.append((rtsp_url, batch_duration_s, config))
        return "abcd1234"

    monkeypatch.setattr(app_stream, "_launch_session", record_launch)
    return {"launches": launches, "reference": tmp_path / "gcp_reference.jpg"}


def apply_body(**changes):
    body = {
        "snapshot_id": SNAPSHOT_ID,
        "image_width_px": 1000,
        "image_height_px": 500,
        "gcp_pixels": [[100, 100], [900, 100], [900, 400], [100, 400]],
        "gcp_world": [[0, 0, 0], [8, 0, 0.1], [8, 6, 0.2], [0, 6, 0]],
        "lens_position": [3.0, -4.0, 5.5],
        "water_surface_elevation": 1.25,
        "aoi_corners": [[200, 150], [800, 150], [800, 350], [200, 350]],
    }
    body.update(changes)
    return body


def start_running_session():
    with session_lock:
        session.update({
            "status": "running", "rtsp_url": "rtsp://running", "batch_duration_s": 45,
            "_stop_event": threading.Event(), "_pipeline_config": RUNNING_CONFIG,
        })
    save_station_state("rtsp://running", 45, RUNNING_CONFIG, running=True)


def test_a_stop_between_the_status_read_and_the_state_write_keeps_the_box_stopped(
    client, clean_state, environment, monkeypatch
):
    start_running_session()
    keep_previous_reference = app_stream.keep_previous_reference_for_candidate

    stop_statuses = []

    def press_stop():
        with app_stream.app.test_client() as stop_client:
            stop_statuses.append(stop_client.post("/api/stream/stop", json={}).status_code)

    def keep_previous_then_stop():
        keep_previous_reference()
        stop_thread = threading.Thread(target=press_stop)
        stop_thread.start()
        stop_thread.join()

    monkeypatch.setattr(app_stream, "keep_previous_reference_for_candidate", keep_previous_then_stop)

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert stop_statuses == [200]
    assert response.status_code == 503
    assert "stopped" in response.get_json()["error"]
    assert load_station_state()["running"] is False
    with session_lock:
        assert session["_pipeline_config"] == RUNNING_CONFIG
        assert session["_gcp_candidate"] is None


def test_a_new_session_started_between_the_status_read_and_the_state_write_is_not_overwritten(
    client, clean_state, environment, monkeypatch
):
    start_running_session()
    keep_previous_reference = app_stream.keep_previous_reference_for_candidate

    def keep_previous_then_restart():
        keep_previous_reference()
        with session_lock:
            session["_stop_event"] = threading.Event()

    monkeypatch.setattr(app_stream, "keep_previous_reference_for_candidate", keep_previous_then_restart)

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 503
    with session_lock:
        assert session["_pipeline_config"] == RUNNING_CONFIG


def test_an_apply_without_a_stop_still_reaches_the_running_session(client, clean_state, environment):
    start_running_session()

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 200
    assert load_station_state()["running"] is True
    with session_lock:
        assert session["_pipeline_config"]["h_a"] == 1.25


@pytest.mark.parametrize("box_is_running", [True, False])
def test_a_stale_preview_rejects_the_apply_as_camera_not_live_and_changes_nothing(
    client, clean_state, environment, monkeypatch, box_is_running
):
    if box_is_running:
        start_running_session()
    else:
        save_station_state("rtsp://saved", 60, RUNNING_CONFIG, running=False)
    state_before = load_station_state()
    monkeypatch.setattr(app_stream, "_preview_is_fresh", lambda: False)

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 503
    assert response.get_json()["code"] == "camera_not_live"
    assert environment["launches"] == []
    assert not environment["reference"].exists()
    assert load_station_state() == state_before
    with session_lock:
        assert session["_gcp_candidate"] is None
        assert session["_pipeline_config"] == (RUNNING_CONFIG if box_is_running else None)


def test_a_stopped_box_with_a_live_camera_still_starts_processing(client, clean_state, environment):
    save_station_state("rtsp://saved", 60, RUNNING_CONFIG, running=False)

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 200
    assert len(environment["launches"]) == 1


def test_no_saved_camera_address_is_coded_no_station_setup(client, clean_state, environment):
    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 503
    assert response.get_json()["code"] == "no_station_setup"


def test_a_snapshot_the_box_no_longer_holds_is_coded_snapshot_expired(client, clean_state, environment):
    start_running_session()

    response = client.post("/api/stream/gcps/apply", json=apply_body(snapshot_id="cd" * 16))

    assert response.status_code == 404
    assert response.get_json()["code"] == "snapshot_expired"


def test_a_snapshot_removed_after_validation_is_coded_snapshot_expired(client, clean_state, environment, monkeypatch):
    start_running_session()
    monkeypatch.setattr(app_stream, "SNAPSHOT_DIR", streaming_config.SNAPSHOT_DIR / "elsewhere")

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 404
    assert response.get_json()["code"] == "snapshot_expired"


def test_an_invalid_body_has_no_code(client, clean_state, environment):
    start_running_session()

    response = client.post("/api/stream/gcps/apply", json=apply_body(gcp_pixels=[[1, 1]]))

    assert response.status_code == 400
    assert "code" not in response.get_json()


@pytest.mark.parametrize("previous_reference_existed", [True, False])
def test_an_apply_refused_because_the_session_stopped_puts_both_reference_pictures_back(
    client, clean_state, environment, monkeypatch, previous_reference_existed
):
    start_running_session()
    environment["reference"].write_bytes(b"reference-in-use")
    previous_reference_path = streaming_config.GCP_REFERENCE_PREVIOUS_PATH
    if previous_reference_existed:
        previous_reference_path.write_bytes(b"older-reference")
    keep_previous_reference = app_stream.keep_previous_reference_for_candidate

    def keep_previous_then_stop():
        keep_previous_reference()
        with session_lock:
            session["status"] = "stopping"

    monkeypatch.setattr(app_stream, "keep_previous_reference_for_candidate", keep_previous_then_stop)

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 503
    assert environment["reference"].read_bytes() == b"reference-in-use"
    if previous_reference_existed:
        assert previous_reference_path.read_bytes() == b"older-reference"
    else:
        assert not previous_reference_path.exists()
    assert not list(environment["reference"].parent.glob("*.tmp"))
