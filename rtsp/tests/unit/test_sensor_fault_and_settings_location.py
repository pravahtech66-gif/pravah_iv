import json

import pytest

import app_stream
from streaming import config as streaming_config
from streaming import results_outbox
from streaming import water_level_sensor

SENSOR_SETTINGS = {"protocol": "modbus_tcp", "tcp_host": "10.0.0.5", "address": 100, "scale_factor": 0.01}
RESULT = {"batch": 1, "ts": 1796669777.0, "mean_speed": 0.4, "median_speed": 0.4, "max_speed": 0.5}


@pytest.fixture()
def sensor_enabled(tmp_path):
    streaming_config.SENSOR_CONFIG_PATH.write_text(json.dumps({**SENSOR_SETTINGS, "_enabled": True}))


def fail_reads(monkeypatch):
    def fail_to_read(settings):
        raise RuntimeError("Could not connect")

    monkeypatch.setattr(water_level_sensor, "read_sensor_once", fail_to_read)


def read_ignoring_failure():
    try:
        water_level_sensor.read_water_level_sensor_now()
    except RuntimeError:
        pass


def fault_log_entries():
    return [entry for entry in app_stream.session["log"] if "sensor fault" in entry.lower()]


def test_a_failed_read_starts_a_fault_with_the_time_it_began(clean_state, sensor_enabled, monkeypatch):
    fail_reads(monkeypatch)
    monkeypatch.setattr(water_level_sensor, "read_clock_epoch_seconds", lambda: 1796669777.0)

    read_ignoring_failure()

    assert water_level_sensor.sensor_fault_since_epoch_seconds() == 1796669777.0


def test_a_second_failure_keeps_the_first_time_and_logs_the_fault_once(clean_state, sensor_enabled, monkeypatch):
    fail_reads(monkeypatch)
    clock_readings = iter([1000.0, 1000.0, 1000.0, 2000.0, 2000.0, 2000.0])
    monkeypatch.setattr(water_level_sensor, "read_clock_epoch_seconds", lambda: next(clock_readings))

    read_ignoring_failure()
    read_ignoring_failure()

    assert water_level_sensor.sensor_fault_since_epoch_seconds() == 1000.0
    assert len([entry for entry in fault_log_entries() if "began" in entry]) == 1


def test_a_failed_read_keeps_using_the_last_good_reading(clean_state, sensor_enabled, monkeypatch):
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: (2.0, 200))
    good_reading = water_level_sensor.read_water_level_sensor_now()
    fail_reads(monkeypatch)

    read_ignoring_failure()

    assert water_level_sensor.latest_water_level_reading() == good_reading
    assert water_level_sensor.sensor_fault_since_epoch_seconds() is not None


def test_the_next_good_read_clears_the_fault(clean_state, sensor_enabled, monkeypatch):
    fail_reads(monkeypatch)
    read_ignoring_failure()
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: (2.0, 200))

    water_level_sensor.read_water_level_sensor_now()

    assert water_level_sensor.sensor_fault_since_epoch_seconds() is None
    assert any("cleared" in entry for entry in fault_log_entries())


def test_turning_the_sensor_off_clears_the_fault(clean_state, sensor_enabled, monkeypatch):
    fail_reads(monkeypatch)
    read_ignoring_failure()
    streaming_config.SENSOR_CONFIG_PATH.write_text(json.dumps({**SENSOR_SETTINGS, "_enabled": False}))

    water_level_sensor.read_water_level_sensor_now()

    assert water_level_sensor.sensor_fault_since_epoch_seconds() is None


def test_results_queued_during_a_fault_say_so(clean_state, sensor_enabled, monkeypatch):
    fail_reads(monkeypatch)
    read_ignoring_failure()

    results_outbox.queue_result_for_report(RESULT, 1.0)

    assert results_outbox.list_unreported_results(10)[0]["waterLevelSensorFault"] is True


def test_results_queued_without_a_fault_have_no_fault_field(clean_state):
    results_outbox.queue_result_for_report(RESULT, 1.0)

    assert "waterLevelSensorFault" not in results_outbox.list_unreported_results(10)[0]


def test_the_box_state_route_reports_the_fault(client, clean_state, sensor_enabled, monkeypatch):
    assert client.get("/api/box/state").get_json()["sensorFault"] is False
    fail_reads(monkeypatch)
    monkeypatch.setattr(water_level_sensor, "read_clock_epoch_seconds", lambda: 1796669777.0)
    read_ignoring_failure()

    body = client.get("/api/box/state").get_json()

    assert body["sensorFault"] is True
    assert body["sensorFaultSinceEpochSeconds"] == 1796669777.0


def test_the_box_state_route_reports_camera_freshness(client, clean_state, monkeypatch, tmp_path):
    preview_path = tmp_path / "preview.jpg"
    monkeypatch.setattr(app_stream, "PREVIEW_PATH", preview_path)

    body = client.get("/api/box/state").get_json()
    assert body["cameraLive"] is False
    assert body["previewAgeSeconds"] is None

    preview_path.write_bytes(b"jpeg")
    body = client.get("/api/box/state").get_json()
    assert body["cameraLive"] is True
    assert 0 <= body["previewAgeSeconds"] < app_stream.PREVIEW_FRESH_S

    monkeypatch.setattr(app_stream.time, "time", lambda: preview_path.stat().st_mtime + 30)
    body = client.get("/api/box/state").get_json()
    assert body["cameraLive"] is False
    assert body["previewAgeSeconds"] == 30.0


def test_the_old_settings_file_is_the_one_beside_the_app():
    assert streaming_config.LEGACY_SENSOR_CONFIG_PATH == streaming_config.BASE_DIR / "sensor_config.json"


def test_the_first_start_migrates_the_old_settings_once(clean_state, tmp_path):
    legacy_path = tmp_path / "legacy" / "sensor_config.json"
    legacy_path.parent.mkdir()
    legacy_path.write_text(json.dumps({**SENSOR_SETTINGS, "_enabled": True}))
    new_path = tmp_path / "state" / "sensor_config.json"

    assert water_level_sensor.migrate_legacy_sensor_settings(new_path, legacy_path) is True
    assert json.loads(new_path.read_text()) == {**SENSOR_SETTINGS, "_enabled": True}
    legacy_path.write_text(json.dumps({"_enabled": False}))

    assert water_level_sensor.migrate_legacy_sensor_settings(new_path, legacy_path) is False
    assert json.loads(new_path.read_text())["_enabled"] is True


def test_an_existing_new_file_is_never_overwritten_by_the_old_one(clean_state, tmp_path):
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(json.dumps({"_enabled": True}))
    new_path = tmp_path / "sensor_config.json"
    new_path.write_text(json.dumps({"_enabled": False}))

    assert water_level_sensor.migrate_legacy_sensor_settings(new_path, legacy_path) is False
    assert json.loads(new_path.read_text()) == {"_enabled": False}


def test_nothing_is_migrated_when_there_is_no_old_file(clean_state, tmp_path):
    new_path = tmp_path / "sensor_config.json"

    assert water_level_sensor.migrate_legacy_sensor_settings(new_path, tmp_path / "missing.json") is False
    assert not new_path.exists()


def test_saving_settings_creates_the_state_directory(clean_state, monkeypatch, tmp_path):
    new_path = tmp_path / "not_yet" / "pravah" / "sensor_config.json"
    monkeypatch.setattr(streaming_config, "SENSOR_CONFIG_PATH", new_path)

    water_level_sensor.save_sensor_enabled_setting(True, SENSOR_SETTINGS)

    assert json.loads(new_path.read_text())["_enabled"] is True
