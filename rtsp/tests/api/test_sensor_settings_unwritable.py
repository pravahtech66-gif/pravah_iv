import json

import pytest

import app_stream
from streaming import config as streaming_config
from streaming import water_level_sensor
from streaming.session import session, session_lock

SENSOR_SETTINGS = {"protocol": "modbus_tcp", "tcp_host": "10.0.0.5", "address": 100, "scale_factor": 0.01}


@pytest.fixture()
def unwritable_sensor_settings_path(tmp_path, monkeypatch):
    blocking_file = tmp_path / "not_a_directory"
    blocking_file.write_text("")
    unwritable_path = blocking_file / "sensor_config.json"
    monkeypatch.setattr(streaming_config, "SENSOR_CONFIG_PATH", unwritable_path)
    monkeypatch.setattr(app_stream, "SENSOR_CONFIG_PATH", unwritable_path)
    return unwritable_path


@pytest.fixture()
def fake_hw(monkeypatch, tmp_path):
    monkeypatch.setattr(app_stream, "_recorder_thread", lambda *arguments: None)
    monkeypatch.setattr(app_stream, "_processor_thread", lambda *arguments: None)
    monkeypatch.setattr(app_stream, "_check_ffmpeg", lambda: True)
    monkeypatch.setattr(app_stream, "RESULTS_ROOT", tmp_path / "results")
    monkeypatch.setattr(app_stream, "DESKTOP", tmp_path / "Desktop")


def test_a_start_still_begins_when_the_sensor_setting_cannot_be_saved(
    client, clean_state, fake_hw, unwritable_sensor_settings_path, monkeypatch
):
    monkeypatch.setattr(water_level_sensor, "read_sensor_once", lambda settings: (2.0, 200))
    form = {
        "rtsp_url": "rtsp://cam",
        "batch_duration_s": "60",
        "config": json.dumps({"lens_position": [3.0, -4.0, 5.5], "h_a": 1.25}),
        "sensor_enabled": "true",
        "sensor_config": json.dumps(SENSOR_SETTINGS),
    }

    response = client.post("/api/stream/start", data=form, content_type="multipart/form-data")

    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    with session_lock:
        assert session["status"] == "running"


def test_posting_sensor_settings_that_cannot_be_saved_answers_a_json_error(client, unwritable_sensor_settings_path):
    response = client.post("/api/sensor/config", json=SENSOR_SETTINGS)

    assert response.status_code == 500
    assert response.is_json
    assert "could not be saved" in response.get_json()["error"]
