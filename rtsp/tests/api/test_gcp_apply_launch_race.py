import threading

import cv2
import numpy as np
import pytest

import app_stream
from streaming import config as streaming_config
from streaming.session import session, session_lock
from streaming.station_state import save_station_state

SNAPSHOT_ID = "ab" * 16
SAVED_CONFIG = {"h_a": 0.5}
APPLY_BODY = {
    "snapshot_id": SNAPSHOT_ID,
    "image_width_px": 1000,
    "image_height_px": 500,
    "gcp_pixels": [[100, 100], [900, 100], [900, 400], [100, 400]],
    "gcp_world": [[0, 0, 0], [8, 0, 0.1], [8, 6, 0.2], [0, 6, 0]],
    "lens_position": [3.0, -4.0, 5.5],
    "water_surface_elevation": 1.25,
    "aoi_corners": [[200, 150], [800, 150], [800, 350], [200, 350]],
}


@pytest.fixture()
def stopped_box(monkeypatch, tmp_path):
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
    monkeypatch.setattr(app_stream, "RESULTS_ROOT", tmp_path / "results")
    monkeypatch.setattr(app_stream, "DESKTOP", tmp_path / "Desktop")
    recorder_starts = []
    monkeypatch.setattr(app_stream, "_recorder_thread", lambda *arguments: recorder_starts.append(arguments))
    monkeypatch.setattr(app_stream, "_processor_thread", lambda *arguments: None)
    save_station_state("rtsp://saved", 60, SAVED_CONFIG, running=False)
    return {"recorder_starts": recorder_starts, "reference": tmp_path / "gcp_reference.jpg"}


def hold_the_first_launch(monkeypatch):
    launch_entered = threading.Event()
    launch_may_finish = threading.Event()

    def wait_inside_the_launch():
        launch_entered.set()
        assert launch_may_finish.wait(timeout=5)
        return 0

    monkeypatch.setattr(app_stream, "discard_queued_clips", wait_inside_the_launch)
    return launch_entered, launch_may_finish


def post_apply_on_its_own_thread(statuses):
    with app_stream.app.test_client() as apply_client:
        statuses.append(apply_client.post("/api/stream/gcps/apply", json=APPLY_BODY).status_code)


def test_two_applies_at_once_on_a_stopped_box_launch_exactly_one_session(clean_state, stopped_box, monkeypatch):
    launch_entered, launch_may_finish = hold_the_first_launch(monkeypatch)
    statuses = []
    first_apply = threading.Thread(target=post_apply_on_its_own_thread, args=(statuses,))
    second_apply = threading.Thread(target=post_apply_on_its_own_thread, args=(statuses,))

    first_apply.start()
    assert launch_entered.wait(timeout=5)
    second_apply.start()
    second_apply.join(timeout=0.3)
    launch_may_finish.set()
    first_apply.join(timeout=5)
    second_apply.join(timeout=5)

    assert len(stopped_box["recorder_starts"]) == 1
    assert sorted(statuses) == [200, 200]
    with session_lock:
        assert session["status"] == "running"


def test_a_local_start_during_a_launch_is_refused(client, clean_state, stopped_box, monkeypatch):
    launch_entered, launch_may_finish = hold_the_first_launch(monkeypatch)
    statuses = []
    apply_thread = threading.Thread(target=post_apply_on_its_own_thread, args=(statuses,))
    apply_thread.start()
    assert launch_entered.wait(timeout=5)

    response = client.post("/api/stream/start", json={"rtsp_url": "rtsp://cam"})

    launch_may_finish.set()
    apply_thread.join(timeout=5)
    assert response.status_code == 409
    assert response.get_json()["error"] == "Session already running"
    assert statuses == [200]
    assert len(stopped_box["recorder_starts"]) == 1


def test_an_apply_during_a_local_start_is_refused_and_changes_nothing(client, clean_state, stopped_box, monkeypatch):
    launch_entered, launch_may_finish = hold_the_first_launch(monkeypatch)
    stopped_box["reference"].write_bytes(b"reference-in-use")
    start_statuses = []

    def press_start():
        with app_stream.app.test_client() as start_client:
            start_statuses.append(start_client.post("/api/stream/start", json={"rtsp_url": "rtsp://cam"}).status_code)

    start_thread = threading.Thread(target=press_start)
    start_thread.start()
    assert launch_entered.wait(timeout=5)

    response = client.post("/api/stream/gcps/apply", json=APPLY_BODY)

    launch_may_finish.set()
    start_thread.join(timeout=5)
    assert response.status_code == 503
    assert response.get_json()["error"] == "the session is already starting; try again"
    assert stopped_box["reference"].read_bytes() == b"reference-in-use"
    assert start_statuses == [200]
    assert len(stopped_box["recorder_starts"]) == 1


def test_an_unexpected_failure_before_the_switch_puts_the_pictures_back_and_keeps_its_error(
    client, clean_state, stopped_box, monkeypatch
):
    stopped_box["reference"].write_bytes(b"reference-in-use")

    def fail_unexpectedly(*arguments, **keyword_arguments):
        raise ValueError("unexpected")

    monkeypatch.setattr(app_stream, "_launch_session", fail_unexpectedly)

    response = client.post("/api/stream/gcps/apply", json=APPLY_BODY)

    assert response.status_code == 500
    assert stopped_box["reference"].read_bytes() == b"reference-in-use"


def test_a_failing_restore_is_logged_and_does_not_hide_the_original_error(
    client, clean_state, stopped_box, monkeypatch
):
    def fail_to_launch(*arguments, **keyword_arguments):
        raise app_stream.SessionAlreadyRunningError()

    replace_file = app_stream.os.replace

    def fail_to_restore(source_path, target_path):
        if str(source_path).endswith(".restore.tmp"):
            raise OSError("disk full")
        replace_file(source_path, target_path)

    stopped_box["reference"].write_bytes(b"reference-in-use")
    monkeypatch.setattr(app_stream, "_launch_session", fail_to_launch)
    monkeypatch.setattr(app_stream.os, "replace", fail_to_restore)

    response = client.post("/api/stream/gcps/apply", json=APPLY_BODY)

    assert response.status_code == 503
    assert response.get_json()["error"] == "the session is already starting; try again"
    with session_lock:
        assert any("Could not put" in entry and "disk full" in entry for entry in session["log"])


def test_a_session_that_started_but_could_not_save_keeps_the_new_picture_and_answers_500(
    client, clean_state, stopped_box, monkeypatch
):
    stopped_box["reference"].write_bytes(b"reference-in-use")
    save_state = app_stream.save_station_state

    def fail_when_saving_running(*arguments, running, **keyword_arguments):
        if running:
            raise OSError("disk full")
        return save_state(*arguments, running=running, **keyword_arguments)

    monkeypatch.setattr(app_stream, "save_station_state", fail_when_saving_running)

    response = client.post("/api/stream/gcps/apply", json=APPLY_BODY)

    assert response.status_code == 500
    assert "not saved" in response.get_json()["error"]
    assert stopped_box["reference"].read_bytes() != b"reference-in-use"
    assert len(stopped_box["recorder_starts"]) == 1
    with session_lock:
        assert session["status"] == "running"
        assert session["_pipeline_config"]["h_a"] == 1.25
