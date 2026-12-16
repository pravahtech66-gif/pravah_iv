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
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PATH", tmp_path / "gcp_reference.jpg")
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PREVIOUS_PATH", tmp_path / "gcp_reference_previous.jpg")
    monkeypatch.setattr(streaming_config, "RESULTS_OUTBOX_DIR", tmp_path / "results_outbox")
    monkeypatch.setattr(streaming_config, "RESULT_PHOTOS_DIR", tmp_path / "result_photos")
    monkeypatch.setattr(streaming_config, "REPLACED_CAMERA_MARKER_PATH", tmp_path / "replaced_camera_unproven")
    monkeypatch.setattr(streaming_config, "DEFAULT_CAMERA_ADDRESS", "")
    monkeypatch.setattr(streaming_config, "ARROW_PHOTO_INTERVAL_PATH", tmp_path / "arrow_photo_interval.json")
    monkeypatch.setattr(streaming_config, "ARROW_PHOTO_SCHEDULE_PATH", tmp_path / "arrow_photo_schedule.json")
