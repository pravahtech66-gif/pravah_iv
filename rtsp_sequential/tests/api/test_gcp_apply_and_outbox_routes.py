import cv2
import numpy as np
import pytest

import app_stream
from streaming import config as streaming_config
from streaming import results_outbox
from streaming.session import session, session_lock
from streaming.station_state import load_station_state, save_station_state

SNAPSHOT_ID = "ab" * 16
STORED_CONFIG = {"h_a": 0.5}


@pytest.fixture()
def environment(monkeypatch, tmp_path):
    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    frame = np.zeros((1000, 2000, 3), dtype=np.uint8)
    encoded_ok, jpeg = cv2.imencode(".jpg", frame)
    assert encoded_ok
    (snapshot_dir / f"{SNAPSHOT_ID}.jpg").write_bytes(jpeg.tobytes())
    monkeypatch.setattr(streaming_config, "SNAPSHOT_DIR", snapshot_dir)
    monkeypatch.setattr(app_stream, "SNAPSHOT_DIR", snapshot_dir)
    monkeypatch.setattr(app_stream, "GCP_REFERENCE_PATH", tmp_path / "gcp_reference.jpg")
    monkeypatch.setattr(app_stream, "_check_ffmpeg", lambda: True)
    launches = []

    def record_launch(rtsp_url, batch_duration_s, config, *rest, gcp_candidate=None):
        launches.append((rtsp_url, batch_duration_s, config))
        return "abcd1234"

    monkeypatch.setattr(app_stream, "_launch_session", record_launch)
    return {"launches": launches, "reference": tmp_path / "gcp_reference.jpg", "jpeg": jpeg.tobytes()}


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


def set_session(status, rtsp_url="rtsp://running", batch_duration_s=45):
    with session_lock:
        session.update({"status": status, "rtsp_url": rtsp_url, "batch_duration_s": batch_duration_s})


def test_a_running_session_gets_the_new_config_and_state_is_saved(client, clean_state, environment):
    set_session("running")

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 200
    with session_lock:
        applied = session["_pipeline_config"]
    assert applied["gcps"]["src"][0] == [200.0, 200.0]
    assert environment["launches"] == []
    state = load_station_state()
    assert state["running"] is True
    assert state["rtsp_url"] == "rtsp://running"
    assert state["batch_duration_s"] == 45
    assert state["pipeline_config"] == applied


def test_the_stored_snapshot_becomes_the_gcp_reference(client, clean_state, environment):
    set_session("running")

    client.post("/api/stream/gcps/apply", json=apply_body())

    assert environment["reference"].read_bytes() == environment["jpeg"]


def test_an_idle_box_with_saved_settings_starts_processing(client, clean_state, environment):
    save_station_state("rtsp://saved", 60, STORED_CONFIG, running=False)

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 200
    rtsp_url, batch_duration_s, config = environment["launches"][0]
    assert (rtsp_url, batch_duration_s) == ("rtsp://saved", 60)
    assert config["h_a"] == 1.25
    assert environment["reference"].exists()


def test_an_idle_box_with_no_saved_camera_address_is_503_and_changes_nothing(client, clean_state, environment):
    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 503
    assert "camera address" in response.get_json()["error"]
    assert environment["launches"] == []
    assert not environment["reference"].exists()


def test_a_session_that_is_stopping_is_503(client, clean_state, environment):
    set_session("stopping")

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 503
    assert not environment["reference"].exists()


def test_a_box_without_ffmpeg_cannot_start_and_changes_nothing(client, clean_state, environment, monkeypatch):
    save_station_state("rtsp://saved", 60, STORED_CONFIG, running=False)
    monkeypatch.setattr(app_stream, "_check_ffmpeg", lambda: False)

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 503
    assert not environment["reference"].exists()


def test_a_snapshot_the_box_does_not_hold_is_404_and_changes_nothing(client, clean_state, environment):
    set_session("running")

    response = client.post("/api/stream/gcps/apply", json=apply_body(snapshot_id="cd" * 16))

    assert response.status_code == 404
    assert not environment["reference"].exists()
    assert load_station_state() is None


def test_an_invalid_body_is_400_and_changes_nothing(client, clean_state, environment):
    set_session("running")

    response = client.post("/api/stream/gcps/apply", json=apply_body(gcp_pixels=[[1, 1]]))

    assert response.status_code == 400
    assert not environment["reference"].exists()
    assert load_station_state() is None


def test_a_body_that_is_not_an_object_is_400(client, clean_state, environment):
    assert client.post("/api/stream/gcps/apply", json=[1, 2]).status_code == 400


def test_the_outbox_lists_queued_results(client, clean_state):
    result_id = results_outbox.queue_result_for_report(
        {"batch": 1, "ts": 1796669777.0, "mean_speed": 0.4, "median_speed": 0.4, "max_speed": 0.5}, 1.0
    )

    response = client.get("/api/results/outbox")

    assert response.status_code == 200
    assert [report["resultId"] for report in response.get_json()["results"]] == [result_id]


def test_the_outbox_limit_is_applied(client, clean_state):
    for batch in range(4):
        results_outbox.queue_result_for_report(
            {"batch": batch, "ts": 1796669777.0 + batch, "mean_speed": 0.4, "median_speed": 0.4, "max_speed": 0.5}, 1.0
        )

    assert len(client.get("/api/results/outbox?limit=2").get_json()["results"]) == 2


def test_deleting_a_result_acknowledges_it_once(client, clean_state):
    result_id = results_outbox.queue_result_for_report(
        {"batch": 1, "ts": 1796669777.0, "mean_speed": 0.4, "median_speed": 0.4, "max_speed": 0.5}, 1.0
    )

    assert client.delete(f"/api/results/outbox/{result_id}").status_code == 200
    assert client.delete(f"/api/results/outbox/{result_id}").status_code == 404
    assert client.get("/api/results/outbox").get_json()["results"] == []


def test_applying_to_a_running_session_keeps_the_old_config_as_a_fallback(client, clean_state, environment):
    set_session("running")
    with session_lock:
        session["_pipeline_config"] = STORED_CONFIG

    client.post("/api/stream/gcps/apply", json=apply_body())

    with session_lock:
        candidate = session["_gcp_candidate"]
    assert candidate["previous_pipeline_config"] == STORED_CONFIG
    assert load_station_state()["gcp_candidate"] == candidate


def test_applying_again_before_proof_keeps_the_last_proven_config_as_the_fallback(client, clean_state, environment):
    set_session("running")
    with session_lock:
        session["_pipeline_config"] = STORED_CONFIG

    client.post("/api/stream/gcps/apply", json=apply_body(water_surface_elevation=1.0))
    client.post("/api/stream/gcps/apply", json=apply_body(water_surface_elevation=2.0))

    with session_lock:
        assert session["_gcp_candidate"]["previous_pipeline_config"] == STORED_CONFIG
        assert session["_pipeline_config"]["h_a"] == 2.0


def test_a_first_ever_config_has_nothing_to_fall_back_to(client, clean_state, environment):
    set_session("running")

    client.post("/api/stream/gcps/apply", json=apply_body())

    with session_lock:
        assert session["_gcp_candidate"] is None


def test_the_outbox_lists_newest_first_when_asked(client, clean_state):
    import os
    from streaming import config as streaming_config
    for batch in range(3):
        result_id = results_outbox.queue_result_for_report(
            {"batch": batch, "ts": 1796669777.5, "mean_speed": 0.5, "median_speed": 0.5, "max_speed": 0.9}, 1.0)
        os.utime(streaming_config.RESULTS_OUTBOX_DIR / f"{result_id}.json", (1000 + batch, 1000 + batch))
    batches = [report["batch"] for report in client.get("/api/results/outbox?order=newest").get_json()["results"]]
    assert batches == [2, 1, 0]


def test_a_photo_discard_with_the_content_hash_is_refused_with_409_when_the_photo_was_replaced(client, clean_state, tmp_path):
    import hashlib
    source = tmp_path / "overlay.png"
    source.write_bytes(b"first")
    result = {"batch": 1, "ts": 1796669777.5, "mean_speed": 0.5, "median_speed": 0.5, "max_speed": 0.9}
    results_outbox.queue_result_for_report(result, 1.0, source)
    photo_name = results_outbox.list_unreported_results(1)[0]["arrowPhotoName"]
    sha256_of_what_was_read = hashlib.sha256(client.get(f"/api/results/photos/{photo_name}").data).hexdigest()
    source.write_bytes(b"late")
    results_outbox.queue_result_for_report(result, 1.0, source)

    response = client.delete(f"/api/results/photos/{photo_name}?sha256={sha256_of_what_was_read}")

    assert response.status_code == 409
    assert client.get(f"/api/results/photos/{photo_name}").data == b"late"
    sha256_of_late = hashlib.sha256(b"late").hexdigest()
    assert client.delete(f"/api/results/photos/{photo_name}?sha256={sha256_of_late}").status_code == 200


def test_a_queued_photo_can_be_listed_read_and_discarded(client, clean_state, tmp_path):
    source = tmp_path / "overlay.png"
    source.write_bytes(b"png-bytes")
    results_outbox.queue_result_for_report(
        {"batch": 1, "ts": 1796669777.5, "mean_speed": 0.5, "median_speed": 0.5, "max_speed": 0.9}, 1.0, source)
    photo_name = results_outbox.list_unreported_results(1)[0]["arrowPhotoName"]

    assert client.get("/api/results/photos").get_json() == {"photos": [photo_name]}
    response = client.get(f"/api/results/photos/{photo_name}")
    assert response.status_code == 200
    assert response.content_type == "image/png"
    assert response.data == b"png-bytes"
    assert client.delete(f"/api/results/photos/{photo_name}").status_code == 200
    assert client.delete(f"/api/results/photos/{photo_name}").status_code == 404
    assert client.get(f"/api/results/photos/{photo_name}").status_code == 404


def test_a_changed_clip_length_is_saved_for_the_next_restart(client, clean_state):
    set_session("running")
    with session_lock:
        session["_pipeline_config"] = {"h_a": 1.0}

    client.patch("/api/stream/config", json={"batch_duration_s": 90})

    saved_state = load_station_state()
    assert saved_state["batch_duration_s"] == 90
    assert saved_state["pipeline_config"] == {"h_a": 1.0}
    assert saved_state["running"] is True


def snapshot_environment(tmp_path, monkeypatch):
    import app_stream
    from streaming import snapshot_capture

    preview_path = tmp_path / "preview.jpg"
    grabbed_addresses = []

    def fake_grab(rtsp_url, destination):
        grabbed_addresses.append(rtsp_url)
        destination.write_bytes(cv2.imencode(".jpg", np.zeros((500, 1000, 3), np.uint8))[1].tobytes())
        return True

    monkeypatch.setattr(app_stream, "PREVIEW_PATH", preview_path)
    monkeypatch.setattr(snapshot_capture, "PREVIEW_PATH", preview_path)
    monkeypatch.setattr(snapshot_capture, "SNAPSHOT_DIR", tmp_path / "snapshots")
    monkeypatch.setattr(app_stream, "grab_single_frame", fake_grab)
    return grabbed_addresses


def test_a_snapshot_during_a_running_session_grabs_one_frame_from_its_camera(client, clean_state, tmp_path, monkeypatch):
    grabbed_addresses = snapshot_environment(tmp_path, monkeypatch)
    set_session("running", rtsp_url="rtsp://running")

    response = client.post("/api/stream/snapshot/capture", json={"max_width_px": 640})

    assert response.status_code == 200
    assert response.headers["X-Source-Width"] == "1000"
    assert grabbed_addresses == ["rtsp://running"]


def test_a_snapshot_after_a_stop_uses_the_saved_camera_address(client, clean_state, tmp_path, monkeypatch):
    from streaming.station_state import save_station_state

    grabbed_addresses = snapshot_environment(tmp_path, monkeypatch)
    save_station_state("rtsp://saved", 60, {"h_a": 1.0}, running=False)

    response = client.post("/api/stream/snapshot/capture", json={"max_width_px": 640})

    assert response.status_code == 200
    assert grabbed_addresses == ["rtsp://saved"]


def test_a_snapshot_with_no_known_camera_is_refused_without_grabbing(client, clean_state, tmp_path, monkeypatch):
    grabbed_addresses = snapshot_environment(tmp_path, monkeypatch)

    response = client.post("/api/stream/snapshot/capture", json={"max_width_px": 640})

    assert response.status_code == 503
    assert grabbed_addresses == []


def test_first_gcps_from_the_platform_start_the_camera_from_the_address_setting(
        client, clean_state, environment, monkeypatch):
    monkeypatch.setattr(streaming_config, "DEFAULT_CAMERA_ADDRESS", "rtsp://installed")

    response = client.post("/api/stream/gcps/apply", json=apply_body())

    assert response.status_code == 200
    assert [launch[:2] for launch in environment["launches"]] == [("rtsp://installed", 60)]


def test_the_arrow_photo_interval_reads_six_hours_until_it_is_set(client, clean_state):
    assert client.get("/api/arrow-photo/interval").get_json() == {"interval_minutes": 360}


def test_an_arrow_photo_interval_of_thirty_minutes_or_more_is_saved(client, clean_state):
    response = client.put("/api/arrow-photo/interval", json={"interval_minutes": 30})

    assert response.status_code == 200
    assert client.get("/api/arrow-photo/interval").get_json() == {"interval_minutes": 30}


@pytest.mark.parametrize("body", [{"interval_minutes": 29}, {"interval_minutes": "60"}, {"interval_minutes": True}, {}, []])
def test_an_arrow_photo_interval_below_thirty_minutes_or_malformed_is_refused(client, clean_state, body):
    response = client.put("/api/arrow-photo/interval", json=body)

    assert response.status_code == 400
    assert client.get("/api/arrow-photo/interval").get_json() == {"interval_minutes": 360}


def stop_requested_during_the_running_state_write(monkeypatch):
    import threading
    import time

    real_save_station_state = app_stream.save_station_state
    stop_threads = []

    def save_with_a_stop_racing_it(*arguments, **keyword_arguments):
        if keyword_arguments.get("running") and not stop_threads:
            stopper = threading.Thread(target=lambda: app_stream.app.test_client().post("/api/stream/stop"))
            stopper.start()
            stop_threads.append(stopper)
            time.sleep(0.2)
        real_save_station_state(*arguments, **keyword_arguments)

    monkeypatch.setattr(app_stream, "save_station_state", save_with_a_stop_racing_it)
    return stop_threads


def set_running_session_with_config():
    import threading

    set_session("running")
    with session_lock:
        session["_stop_event"] = threading.Event()
        session["_pipeline_config"] = dict(STORED_CONFIG)


def test_a_stop_during_a_clip_length_change_leaves_the_station_stopped(client, clean_state, monkeypatch):
    set_running_session_with_config()
    stop_threads = stop_requested_during_the_running_state_write(monkeypatch)

    client.patch("/api/stream/config", json={"batch_duration_s": 90})
    for stopper in stop_threads:
        stopper.join(timeout=5)

    saved_state = load_station_state()
    assert saved_state["running"] is False
    assert saved_state["batch_duration_s"] == 90


def test_a_stop_during_a_gcp_apply_to_the_running_session_leaves_the_station_stopped(
        client, clean_state, environment, monkeypatch):
    set_running_session_with_config()
    stop_threads = stop_requested_during_the_running_state_write(monkeypatch)

    response = client.post("/api/stream/gcps/apply", json=apply_body())
    for stopper in stop_threads:
        stopper.join(timeout=5)

    assert response.status_code == 200
    saved_state = load_station_state()
    assert saved_state["running"] is False
    with session_lock:
        assert saved_state["pipeline_config"] == session["_pipeline_config"]
        assert saved_state["gcp_candidate"] == session["_gcp_candidate"]


def test_the_fallback_for_a_running_session_is_chosen_under_the_session_lock(
        client, clean_state, environment, monkeypatch):
    set_running_session_with_config()
    lock_held_while_choosing_fallback = []
    monkeypatch.setattr(app_stream, "keep_previous_reference_for_candidate",
                        lambda: lock_held_while_choosing_fallback.append(session_lock.locked()))

    client.post("/api/stream/gcps/apply", json=apply_body())

    assert lock_held_while_choosing_fallback == [True]


def test_a_saved_running_session_is_resumed_on_start_up(clean_state, environment, monkeypatch):
    candidate = {"id": "c" * 32, "previous_pipeline_config": {"h_a": 0.25}}
    save_station_state("rtsp://saved", 75, STORED_CONFIG, running=True, gcp_candidate=candidate)
    launches = []
    monkeypatch.setattr(app_stream, "_launch_session",
                        lambda rtsp_url, batch_duration_s, config, gcp_candidate=None:
                        launches.append((rtsp_url, batch_duration_s, config, gcp_candidate)))

    app_stream._resume_saved_session()

    assert launches == [("rtsp://saved", 75, STORED_CONFIG, candidate)]


def test_a_session_the_operator_stopped_is_not_resumed_on_start_up(clean_state, environment):
    save_station_state("rtsp://saved", 75, STORED_CONFIG, running=False)

    app_stream._resume_saved_session()

    assert environment["launches"] == []
