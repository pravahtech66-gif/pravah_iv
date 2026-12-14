import threading

import pytest

import app_stream
from streaming import station_state
from streaming import camera_address
from streaming import config as streaming_config
from streaming.session import session, session_lock
from streaming.station_state import load_station_state, save_station_state

OLD_ADDRESS = "rtsp://admin:old@camera/s1"
NEW_ADDRESS = "rtsp://admin:new@camera/s1"
SAVED_CONFIG = {"h_a": 0.5}


@pytest.fixture()
def camera(monkeypatch, tmp_path):
    marker_path = tmp_path / "replaced_camera_unproven"
    monkeypatch.setattr(streaming_config, "REPLACED_CAMERA_MARKER_PATH", marker_path)
    monkeypatch.setattr(streaming_config, "DEFAULT_CAMERA_ADDRESS", "")
    answering_addresses = {NEW_ADDRESS, OLD_ADDRESS}
    monkeypatch.setattr(app_stream, "grab_single_frame", lambda rtsp_url, destination: rtsp_url in answering_addresses)
    return {"marker": marker_path, "answering": answering_addresses}


def run_session(pipeline_config):
    with session_lock:
        session.update({"status": "running", "rtsp_url": OLD_ADDRESS, "batch_duration_s": 45,
                        "_pipeline_config": pipeline_config})


def replace_address(client, rtsp_url=NEW_ADDRESS):
    return client.post("/api/camera/address", json={"rtsp_url": rtsp_url})


@pytest.mark.parametrize("rtsp_url", [None, "", "rtsp://", "http://camera/s1", 7])
def test_something_that_is_not_a_camera_address_is_refused(client, clean_state, camera, rtsp_url):
    assert replace_address(client, rtsp_url).status_code == 400
    assert load_station_state() is None


def test_a_running_session_moves_to_the_new_camera_and_keeps_its_gcps(client, clean_state, camera):
    run_session(SAVED_CONFIG)

    assert replace_address(client).status_code == 200

    with session_lock:
        assert session["rtsp_url"] == NEW_ADDRESS
    state = load_station_state()
    assert state["rtsp_url"] == NEW_ADDRESS
    assert state["pipeline_config"] == SAVED_CONFIG
    assert state["batch_duration_s"] == 45
    assert state["running"] is True
    assert camera["marker"].exists()


def test_a_new_address_that_gives_no_picture_keeps_the_old_one(client, clean_state, camera):
    run_session(SAVED_CONFIG)
    camera["answering"].discard(NEW_ADDRESS)

    assert replace_address(client).status_code == 503

    with session_lock:
        assert session["rtsp_url"] == OLD_ADDRESS
    assert not camera["marker"].exists()


def test_the_same_address_again_still_counts_as_a_replaced_camera(client, clean_state, camera):
    run_session(SAVED_CONFIG)

    assert replace_address(client, OLD_ADDRESS).status_code == 200
    assert camera["marker"].exists()


def test_a_stopped_station_saves_the_new_address_and_stays_stopped(client, clean_state, camera):
    save_station_state(OLD_ADDRESS, 90, SAVED_CONFIG, running=False)

    assert replace_address(client).status_code == 200

    state = load_station_state()
    assert (state["rtsp_url"], state["batch_duration_s"], state["running"]) == (NEW_ADDRESS, 90, False)
    assert camera["marker"].exists()


def test_a_box_with_no_saved_state_saves_the_address_without_gcps(client, clean_state, camera):
    assert replace_address(client).status_code == 200

    state = load_station_state()
    assert state["rtsp_url"] == NEW_ADDRESS
    assert state["pipeline_config"] == {}
    assert state["running"] is False
    assert not camera["marker"].exists()


def test_the_address_setting_serves_until_an_address_is_saved(client, clean_state, camera, monkeypatch):
    monkeypatch.setattr(streaming_config, "DEFAULT_CAMERA_ADDRESS", OLD_ADDRESS)

    assert camera_address.known_camera_address() == OLD_ADDRESS
    assert camera_address.load_station_state_or_default()["pipeline_config"] == {}

    replace_address(client)

    assert camera_address.known_camera_address() == NEW_ADDRESS


def replacement_in_another_thread():
    replacement = threading.Thread(target=camera_address.replace_camera_address, args=(NEW_ADDRESS,), daemon=True)
    replacement.start()
    replacement.join(timeout=0.5)
    return replacement


def interrupt_first_call(monkeypatch, module, function_name):
    original = getattr(module, function_name)
    replacements = []

    def interrupted(*arguments, **keyword_arguments):
        if not replacements:
            replacements.append(replacement_in_another_thread())
        return original(*arguments, **keyword_arguments)

    monkeypatch.setattr(module, function_name, interrupted)
    return replacements


def test_a_replacement_during_a_gcp_apply_is_not_undone(client, clean_state, camera, monkeypatch):
    run_session(SAVED_CONFIG)
    monkeypatch.setattr(app_stream, "build_pipeline_config", lambda body: {"h_a": 0.7})
    monkeypatch.setattr(app_stream, "_install_gcp_reference", lambda snapshot_id: None)
    replacements = interrupt_first_call(monkeypatch, app_stream, "_install_gcp_reference")

    assert client.post("/api/stream/gcps/apply", json={"snapshot_id": "a" * 32}).status_code == 200
    replacements[0].join(timeout=5)

    assert load_station_state()["rtsp_url"] == NEW_ADDRESS
    assert load_station_state()["pipeline_config"] == {"h_a": 0.7}


def test_a_replacement_during_a_stop_is_kept_and_the_station_stays_stopped(
        client, clean_state, camera, monkeypatch):
    run_session(SAVED_CONFIG)
    save_station_state(OLD_ADDRESS, 45, SAVED_CONFIG, running=True)
    replacements = interrupt_first_call(monkeypatch, station_state, "save_station_state")

    assert client.post("/api/stream/stop").status_code == 200
    replacements[0].join(timeout=5)

    state = load_station_state()
    assert (state["rtsp_url"], state["running"]) == (NEW_ADDRESS, False)


def test_a_replacement_during_a_clip_length_change_is_not_undone(client, clean_state, camera, monkeypatch):
    run_session(SAVED_CONFIG)
    replacements = interrupt_first_call(monkeypatch, app_stream, "save_station_state")

    assert client.patch("/api/stream/config", json={"batch_duration_s": 90}).status_code == 200
    replacements[0].join(timeout=5)

    state = load_station_state()
    assert (state["rtsp_url"], state["batch_duration_s"]) == (NEW_ADDRESS, 90)


def test_a_password_kept_in_the_camera_path_is_not_logged(client, clean_state, camera, caplog):
    address_with_password_in_path = "rtsp://camera:554/user=admin&password=secretword&channel=1"
    camera["answering"].add(address_with_password_in_path)

    assert replace_address(client, address_with_password_in_path).status_code == 200

    with session_lock:
        assert "secretword" not in "".join(session["log"])
    assert "secretword" not in caplog.text
