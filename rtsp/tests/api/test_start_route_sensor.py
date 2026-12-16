import json
import threading

import pytest

import app_stream
from streaming import config as streaming_config
from streaming import water_level_sensor
from streaming.session import session, session_lock

SENSOR_SETTINGS = {"protocol": "modbus_tcp", "tcp_host": "10.0.0.5", "address": 100, "scale_factor": 0.01}
LENS_POSITION = [3.0, -4.0, 5.5]


@pytest.fixture()
def fake_hw(monkeypatch, tmp_path):
    monkeypatch.setattr(app_stream, "_recorder_thread", lambda *arguments: None)
    monkeypatch.setattr(app_stream, "_processor_thread", lambda *arguments: None)
    monkeypatch.setattr(app_stream, "_check_ffmpeg", lambda: True)
    monkeypatch.setattr(app_stream, "RESULTS_ROOT", tmp_path / "results")
    monkeypatch.setattr(app_stream, "DESKTOP", tmp_path / "Desktop")


def start_from_local_ui(client, sensor_enabled, sensor_settings=None):
    form = {
        "rtsp_url": "rtsp://cam",
        "batch_duration_s": "60",
        "config": json.dumps({"lens_position": LENS_POSITION, "h_a": 1.25}),
        "sensor_enabled": "true" if sensor_enabled else "false",
    }
    if sensor_settings is not None:
        form["sensor_config"] = json.dumps(sensor_settings)
    return client.post("/api/stream/start", data=form, content_type="multipart/form-data")


def saved_sensor_settings():
    return json.loads(streaming_config.SENSOR_CONFIG_PATH.read_text())


def session_water_level():
    with session_lock:
        return session["_pipeline_config"]["h_a"]


def test_starting_with_the_sensor_on_saves_it_and_reads_it_at_once(client, clean_state, fake_hw, monkeypatch):
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: (2.0, 200))

    response = start_from_local_ui(client, True, SENSOR_SETTINGS)

    assert response.status_code == 200
    assert saved_sensor_settings() == {**SENSOR_SETTINGS, "_enabled": True}
    assert water_level_sensor.latest_water_level_reading().distance_m == 2.0
    assert session_water_level() == pytest.approx(3.5)
    with session_lock:
        assert session["sensor_fallback"] is False


def test_starting_with_the_sensor_off_saves_off_and_keeps_its_settings(client, clean_state, fake_hw, monkeypatch):
    streaming_config.SENSOR_CONFIG_PATH.write_text(json.dumps({**SENSOR_SETTINGS, "_enabled": True}))
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: pytest.fail("read while off"))

    response = start_from_local_ui(client, False)

    assert response.status_code == 200
    assert saved_sensor_settings() == {**SENSOR_SETTINGS, "_enabled": False}
    assert session_water_level() == 1.25


def test_a_start_without_a_sensor_field_leaves_the_saved_setting_alone(client, clean_state, fake_hw):
    response = client.post("/api/stream/start", json={"rtsp_url": "rtsp://cam"})

    assert response.status_code == 200
    assert not streaming_config.SENSOR_CONFIG_PATH.exists()


def test_a_failed_read_at_start_clears_the_old_reading_so_clips_use_the_manual_level(
    client, clean_state, fake_hw, monkeypatch
):
    monkeypatch.setattr(water_level_sensor, "_latest_reading", water_level_sensor.WaterLevelReading(0.5, 0.0))

    def fail_to_read(settings):
        raise RuntimeError("Could not connect (modbus_tcp)")

    monkeypatch.setattr(water_level_sensor, "read_sensor_once", fail_to_read)

    response = start_from_local_ui(client, True, SENSOR_SETTINGS)

    assert response.status_code == 200
    assert water_level_sensor.latest_water_level_reading() is None
    assert session_water_level() == 1.25
    with session_lock:
        assert session["sensor_fallback"] is True
        assert "Could not connect" in session["sensor_fallback_reason"]


def test_saving_sensor_settings_keeps_the_saved_enabled_flag(client):
    streaming_config.SENSOR_CONFIG_PATH.write_text(json.dumps({**SENSOR_SETTINGS, "_enabled": True}))

    response = client.post("/api/sensor/config", json={**SENSOR_SETTINGS, "tcp_host": "10.0.0.6"})

    assert response.status_code == 200
    assert saved_sensor_settings() == {**SENSOR_SETTINGS, "tcp_host": "10.0.0.6", "_enabled": True}


def test_a_sensor_test_waits_for_a_read_already_using_the_port(client, monkeypatch):
    test_reads = []
    monkeypatch.setattr(app_stream, "read_sensor_once", lambda settings: test_reads.append(settings) or (1.0, 100))
    test_statuses = []

    def run_sensor_test():
        with app_stream.app.test_client() as test_client:
            test_statuses.append(test_client.post("/api/sensor/test", json=SENSOR_SETTINGS).status_code)

    with water_level_sensor.sensor_read_lock:
        test_thread = threading.Thread(target=run_sensor_test)
        test_thread.start()
        test_thread.join(timeout=0.3)
        assert test_thread.is_alive()
        assert test_reads == []
    test_thread.join(timeout=5)

    assert test_statuses == [200]
    assert len(test_reads) == 1


def test_a_refused_start_changes_no_sensor_setting_or_reading(client, clean_state, fake_hw, monkeypatch):
    streaming_config.SENSOR_CONFIG_PATH.write_text(json.dumps({**SENSOR_SETTINGS, "_enabled": True}))
    kept_reading = water_level_sensor.WaterLevelReading(0.5, 0.0)
    monkeypatch.setattr(water_level_sensor, "_latest_reading", kept_reading)
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: pytest.fail("read on a refused start"))
    app_stream._session_launch_lock.acquire()
    try:
        response = start_from_local_ui(client, False)
    finally:
        app_stream._session_launch_lock.release()

    assert response.status_code == 409
    assert saved_sensor_settings() == {**SENSOR_SETTINGS, "_enabled": True}
    assert water_level_sensor.latest_water_level_reading() == kept_reading


def test_saving_sensor_settings_leaves_no_temporary_file(client):
    client.post("/api/sensor/config", json=SENSOR_SETTINGS)
    water_level_sensor.save_sensor_enabled_setting(True, SENSOR_SETTINGS)

    assert saved_sensor_settings() == {**SENSOR_SETTINGS, "_enabled": True}
    assert list(streaming_config.SENSOR_CONFIG_PATH.parent.glob("*.tmp")) == []
