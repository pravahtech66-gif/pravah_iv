import copy
import pathlib
import sys

import pytest

RTSP_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(RTSP_DIR) not in sys.path:
    sys.path.insert(0, str(RTSP_DIR))


@pytest.fixture()
def client():
    import app_stream
    with app_stream.app.test_client() as c:
        yield c


@pytest.fixture()
def clean_state():
    from streaming.session import (session, session_lock, _snapshot_rec,
                                   _snapshot_rec_lock, _SESSION_DEFAULTS)
    import static_mode

    snapshot_defaults = {
        "status": None, "path": None, "error": None, "clip_index": 0,
        "total_clips": 0, "saved_paths": [], "folder": None, "attempt": None,
    }

    def _reset():
        with session_lock:
            session.clear()
            session.update(copy.deepcopy(_SESSION_DEFAULTS))
        with _snapshot_rec_lock:
            _snapshot_rec.clear()
            _snapshot_rec.update(copy.deepcopy(snapshot_defaults))
        with static_mode.jobs_lock:
            static_mode.jobs.clear()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def isolate_station_files(tmp_path, monkeypatch):
    from streaming import config as streaming_config
    monkeypatch.setattr(streaming_config, "STATION_STATE_PATH", tmp_path / "station_state.json")
    monkeypatch.setattr(streaming_config, "RESULTS_OUTBOX_DIR", tmp_path / "results_outbox")


@pytest.fixture(autouse=True)
def isolate_sensor_settings(tmp_path, monkeypatch):
    import app_stream
    from streaming import config as streaming_config
    from streaming import water_level_sensor
    sensor_settings_path = tmp_path / "sensor_config.json"
    monkeypatch.setattr(streaming_config, "SENSOR_CONFIG_PATH", sensor_settings_path)
    monkeypatch.setattr(app_stream, "SENSOR_CONFIG_PATH", sensor_settings_path)
    monkeypatch.setattr(water_level_sensor, "_latest_reading", None)
    monkeypatch.setattr(water_level_sensor, "_sensor_fault_since_epoch_seconds", None)
