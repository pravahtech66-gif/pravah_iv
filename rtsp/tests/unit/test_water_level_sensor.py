import json
import threading

import pytest

import app_stream
from streaming import config as streaming_config
from streaming import water_level_sensor

SENSOR_SETTINGS = {"protocol": "modbus_tcp", "tcp_host": "10.0.0.5", "address": 100, "scale_factor": 0.01}


@pytest.fixture()
def sensor_settings_path(tmp_path, monkeypatch):
    settings_path = tmp_path / "sensor_config.json"
    monkeypatch.setattr(streaming_config, "SENSOR_CONFIG_PATH", settings_path)
    monkeypatch.setattr(water_level_sensor, "_latest_reading", None)
    return settings_path


def enable_sensor(settings_path, sensor_enabled=True):
    settings_path.write_text(json.dumps({**SENSOR_SETTINGS, "_enabled": sensor_enabled}))


def test_a_reading_is_taken_from_the_saved_settings_and_kept_with_its_time(
    clean_state, sensor_settings_path, monkeypatch
):
    enable_sensor(sensor_settings_path)
    used_settings = []
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: used_settings.append(settings) or (2.5, 250))
    monkeypatch.setattr(water_level_sensor, "read_clock_epoch_seconds", lambda: 1796669777.0)

    reading = water_level_sensor.read_water_level_sensor_now()

    assert used_settings == [SENSOR_SETTINGS]
    assert reading == water_level_sensor.WaterLevelReading(2.5, 1796669777.0)
    assert water_level_sensor.latest_water_level_reading() == reading


def test_a_change_to_the_saved_settings_is_used_on_the_next_pass(clean_state, sensor_settings_path, monkeypatch):
    enable_sensor(sensor_settings_path)
    used_hosts = []
    monkeypatch.setattr(
        water_level_sensor, "read_sensor_once", lambda settings: used_hosts.append(settings["tcp_host"]) or (1.0, 100)
    )
    water_level_sensor.read_water_level_sensor_now()
    sensor_settings_path.write_text(json.dumps({**SENSOR_SETTINGS, "tcp_host": "10.0.0.6", "_enabled": True}))

    water_level_sensor.read_water_level_sensor_now()

    assert used_hosts == ["10.0.0.5", "10.0.0.6"]


def test_a_disabled_sensor_is_not_read_and_clears_the_latest_reading(clean_state, sensor_settings_path, monkeypatch):
    enable_sensor(sensor_settings_path)
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: (1.0, 100))
    water_level_sensor.read_water_level_sensor_now()
    enable_sensor(sensor_settings_path, sensor_enabled=False)
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: pytest.fail("read while disabled"))

    assert water_level_sensor.read_water_level_sensor_now() is None
    assert water_level_sensor.latest_water_level_reading() is None


def test_a_failed_read_is_logged_and_keeps_the_last_good_reading(clean_state, sensor_settings_path, monkeypatch):
    enable_sensor(sensor_settings_path)
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: (1.0, 100))
    good_reading = water_level_sensor.read_water_level_sensor_now()

    def fail_to_read(settings):
        raise RuntimeError("Could not connect (modbus_tcp)")

    monkeypatch.setattr(water_level_sensor, "read_sensor_once", fail_to_read)

    with pytest.raises(RuntimeError):
        water_level_sensor.read_water_level_sensor_now()

    assert water_level_sensor.latest_water_level_reading() == good_reading
    assert any("Sensor read failed" in entry and "Could not connect" in entry for entry in app_stream.session["log"])


def test_every_reading_is_logged_with_its_distance_and_water_level(clean_state, sensor_settings_path, monkeypatch):
    enable_sensor(sensor_settings_path)
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: (2.0, 200))
    with app_stream.session_lock:
        app_stream.session["_pipeline_config"] = {"lens_position": [0, 0, 5.5]}

    water_level_sensor.read_water_level_sensor_now()

    assert any("distance=2.0000 m" in entry and "h_a=3.5000 m" in entry for entry in app_stream.session["log"])


def test_the_reader_runs_on_its_schedule_with_no_session_running(clean_state, sensor_settings_path, monkeypatch):
    enable_sensor(sensor_settings_path)
    read_count_reached = threading.Event()
    read_times = []

    def count_reads(settings):
        read_times.append(len(read_times))
        if len(read_times) >= 3:
            read_count_reached.set()
        return 1.0, 100

    monkeypatch.setattr(water_level_sensor, "read_sensor_once", count_reads)
    monkeypatch.setattr(water_level_sensor, "SENSOR_READ_INTERVAL_SECONDS", 0.01)

    stop_event = water_level_sensor.start_water_level_sensor_reader()
    try:
        assert read_count_reached.wait(timeout=5)
    finally:
        stop_event.set()
    assert app_stream.session["status"] == "idle"


def test_the_reader_keeps_running_after_a_failed_read(clean_state, sensor_settings_path, monkeypatch):
    enable_sensor(sensor_settings_path)
    read_attempts = []
    second_attempt_made = threading.Event()

    def fail_then_count(settings):
        read_attempts.append(settings)
        if len(read_attempts) >= 2:
            second_attempt_made.set()
        raise RuntimeError("timeout")

    monkeypatch.setattr(water_level_sensor, "read_sensor_once", fail_then_count)
    monkeypatch.setattr(water_level_sensor, "SENSOR_READ_INTERVAL_SECONDS", 0.01)

    stop_event = water_level_sensor.start_water_level_sensor_reader()
    try:
        assert second_attempt_made.wait(timeout=5)
    finally:
        stop_event.set()


def test_the_default_period_is_thirty_minutes():
    assert water_level_sensor.SENSOR_READ_INTERVAL_SECONDS == 30 * 60


def test_saving_the_enabled_setting_keeps_the_sensor_settings(sensor_settings_path):
    water_level_sensor.save_sensor_enabled_setting(True, SENSOR_SETTINGS)
    water_level_sensor.save_sensor_enabled_setting(False, None)

    assert json.loads(sensor_settings_path.read_text()) == {**SENSOR_SETTINGS, "_enabled": False}


def test_apply_latest_water_level_changes_only_h_a(clean_state, sensor_settings_path, monkeypatch):
    monkeypatch.setattr(water_level_sensor, "_latest_reading", water_level_sensor.WaterLevelReading(2.0, 0.0))
    config = {"lens_position": [1.0, 2.0, 5.5], "h_a": 1.25, "gcps": {"z_0": 1.25, "h_ref": 1.25}}

    water_level_sensor.apply_latest_water_level(config, 7)

    assert config == {"lens_position": [1.0, 2.0, 5.5], "h_a": 3.5, "gcps": {"z_0": 1.25, "h_ref": 1.25}}


def test_without_a_reading_the_given_h_a_is_kept(clean_state, sensor_settings_path):
    config = {"lens_position": [1.0, 2.0, 5.5], "h_a": 1.25}

    water_level_sensor.apply_latest_water_level(config, 7)

    assert config["h_a"] == 1.25
