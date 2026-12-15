import json
import threading

import cv2
import numpy as np
import pytest

import app_stream
import static_mode
from streaming import config as streaming_config
from streaming import water_level_sensor
from streaming.gcp_candidate import keep_previous_reference_for_candidate, new_gcp_candidate, reject_gcp_candidate
from streaming.session import session, session_lock
from streaming.station_state import load_station_state, save_station_state

OLD_CONFIG = {"h_a": 1.0, "gcps": {"src": [[1, 1]]}}
NEW_CONFIG = {"h_a": 2.0, "gcps": {"src": [[2, 2]]}}
SNAPSHOT_ID = "ab" * 16


@pytest.fixture()
def trial_session(monkeypatch, tmp_path):
    reference_path = tmp_path / "gcp_reference.jpg"
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PATH", reference_path)
    monkeypatch.setattr(app_stream, "GCP_REFERENCE_PATH", reference_path)
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PREVIOUS_PATH", tmp_path / "gcp_reference_previous.jpg")
    reference_path.write_bytes(b"old-reference")
    keep_previous_reference_for_candidate()
    reference_path.write_bytes(b"new-reference")
    candidate = new_gcp_candidate(OLD_CONFIG)
    stop_event = threading.Event()
    with session_lock:
        session.update({
            "status": "running", "rtsp_url": "rtsp://cam", "batch_duration_s": 60,
            "_pipeline_config": NEW_CONFIG, "_gcp_candidate": candidate, "_stop_event": stop_event,
        })
    save_station_state("rtsp://cam", 60, NEW_CONFIG, running=True, gcp_candidate=candidate)
    return {"candidate_id": candidate["id"], "stop_event": stop_event, "reference": reference_path}


def test_stop_saves_stopped_from_the_session_itself(client, clean_state, trial_session):
    response = client.post("/api/stream/stop", json={})

    assert response.status_code == 200
    state = load_station_state()
    assert state["running"] is False
    assert state["pipeline_config"] == NEW_CONFIG
    assert state["gcp_candidate"]["id"] == trial_session["candidate_id"]
    assert trial_session["stop_event"].is_set()


def test_a_reject_landing_during_stop_is_not_overwritten(client, clean_state, trial_session, monkeypatch):
    save_state = app_stream.save_station_state
    rejections = []
    reject_threads = []
    rejection_blocked_during_stop = []

    def save_while_a_reject_arrives(*args, **kwargs):
        reject_thread = threading.Thread(
            target=lambda: rejections.append(reject_gcp_candidate(trial_session["candidate_id"], 4, "no fit"))
        )
        reject_thread.start()
        reject_thread.join(timeout=0.3)
        rejection_blocked_during_stop.append(reject_thread.is_alive())
        reject_threads.append(reject_thread)
        return save_state(*args, **kwargs)

    monkeypatch.setattr(app_stream, "save_station_state", save_while_a_reject_arrives)

    client.post("/api/stream/stop", json={})
    for reject_thread in reject_threads:
        reject_thread.join(timeout=5)

    assert rejection_blocked_during_stop == [True]
    assert rejections == [True]
    state = load_station_state()
    assert state["running"] is False
    assert state["pipeline_config"] == OLD_CONFIG
    assert state["gcp_candidate"] is None


def test_a_reject_waits_for_an_apply_and_cannot_put_the_old_picture_over_the_new_one(
    client, clean_state, trial_session, monkeypatch, tmp_path
):
    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    encoded_ok, jpeg = cv2.imencode(".jpg", np.zeros((1000, 2000, 3), dtype=np.uint8))
    assert encoded_ok
    (snapshot_dir / f"{SNAPSHOT_ID}.jpg").write_bytes(jpeg.tobytes())
    monkeypatch.setattr(streaming_config, "SNAPSHOT_DIR", snapshot_dir)
    monkeypatch.setattr(app_stream, "SNAPSHOT_DIR", snapshot_dir)
    monkeypatch.setattr(app_stream, "_preview_is_fresh", lambda: True)
    install_reference = app_stream._install_gcp_reference
    rejection_results = []
    rejection_blocked_during_install = []

    def install_while_a_reject_arrives(snapshot_id):
        reject_thread = threading.Thread(
            target=lambda: rejection_results.append(
                reject_gcp_candidate(trial_session["candidate_id"], 4, "no fit", trial_session["stop_event"])
            )
        )
        reject_thread.start()
        reject_thread.join(timeout=0.3)
        rejection_blocked_during_install.append(reject_thread.is_alive())
        install_reference(snapshot_id)
        install_while_a_reject_arrives.reject_thread = reject_thread

    monkeypatch.setattr(app_stream, "_install_gcp_reference", install_while_a_reject_arrives)

    response = client.post("/api/stream/gcps/apply", json={
        "snapshot_id": SNAPSHOT_ID,
        "image_width_px": 1000,
        "image_height_px": 500,
        "gcp_pixels": [[100, 100], [900, 100], [900, 400], [100, 400]],
        "gcp_world": [[0, 0, 0], [8, 0, 0.1], [8, 6, 0.2], [0, 6, 0]],
        "lens_position": [3.0, -4.0, 5.5],
        "water_surface_elevation": 1.25,
        "aoi_corners": [[200, 150], [800, 150], [800, 350], [200, 350]],
    })
    install_while_a_reject_arrives.reject_thread.join(timeout=5)

    assert response.status_code == 200
    assert rejection_blocked_during_install == [True]
    assert rejection_results == [False]
    assert trial_session["reference"].read_bytes() == jpeg.tobytes()
    with session_lock:
        assert session["_pipeline_config"]["h_a"] == 1.25


def test_a_static_mode_sensor_read_holds_the_sensor_port(client, clean_state, monkeypatch, tmp_path):
    import io

    lock_held_during_read = []
    monkeypatch.setattr(static_mode, "RESULTS_ROOT", tmp_path / "results")
    monkeypatch.setattr(
        static_mode, "read_sensor_once",
        lambda settings: lock_held_during_read.append(water_level_sensor.sensor_read_lock.locked()) or (2.0, 200),
    )
    monkeypatch.setattr(static_mode, "run_pipeline", lambda *arguments: {"mean_speed": 1.0})
    config = {"lens_position": [0.0, -3.0, 1.5], "h_a": 0.0, "sensor_enabled": True, "sensor_config": {"port": "COM9"}}

    response = client.post(
        "/api/process", data={"video": (io.BytesIO(b"tiny"), "clip.mp4"), "config": json.dumps(config)},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert lock_held_during_read == [True]
