import time

import pytest

import app_stream
import streaming.manual_recorder as manual_recorder
from streaming.models.piece import Piece
from streaming.models.recorder_status import RecorderStatus
from streaming.session import session, session_lock


class FakeRecorder:
    def __init__(self, url=""):
        self.url = url
        self.started_urls = []
        self.holds = []

    def start_recording(self, rtsp_url):
        self.started_urls.append(rtsp_url)
        self.url = rtsp_url

    def hold_pieces_since(self, wall_ts):
        self.holds.append(wall_ts)

    def recording_url(self):
        return self.url

    def describe_recorder_status(self):
        return RecorderStatus(running=True, rtsp_url=self.url, buffered_s=120.0,
                              newest_piece_age_s=1.5, preview_age_s=0.4, restarts=2,
                              last_error="no new video for 15s — stream stalled")


@pytest.fixture()
def fake_recorder(monkeypatch):
    rec = FakeRecorder()
    monkeypatch.setattr(app_stream, "get_camera_recorder", lambda: rec)
    monkeypatch.setattr(manual_recorder, "get_camera_recorder", lambda: rec)
    return rec


@pytest.fixture()
def fake_cutter(monkeypatch, tmp_path):
    calls = {"cut": [], "saved": [tmp_path / "recording_x.mp4"]}

    def cut_window_clips(start_wall, end_wall, dest):
        calls["cut"].append((start_wall, end_wall, dest))
        return calls["saved"]

    future_piece = Piece(path=tmp_path / "p.mkv", run_id="1", start_s=0.0, end_s=10.0,
                         wall_start=time.time() + 60)
    monkeypatch.setattr(manual_recorder, "cut_window_clips", cut_window_clips)
    monkeypatch.setattr(manual_recorder, "list_finished_pieces", lambda: [future_piece])
    monkeypatch.setattr(manual_recorder, "write_clip_manifest", lambda *a, **k: None)
    return calls


def test_recorder_status_masks_password(client, fake_recorder):
    fake_recorder.url = "rtsp://admin:Admin%40161@192.168.1.126:554/unicaststream/1"
    resp = client.get("/api/stream/recorder_status")
    assert resp.status_code == 200
    assert resp.get_json() == {
        "running": True,
        "rtsp_url": "rtsp://admin:***@192.168.1.126:554/unicaststream/1",
        "buffered_s": 120.0,
        "newest_piece_age_s": 1.5,
        "preview_age_s": 0.4,
        "restarts": 2,
        "last_error": "no new video for 15s — stream stalled",
    }


def test_recorder_status_url_without_password_unchanged(client, fake_recorder):
    fake_recorder.url = "rtsp://localhost:8554/test"
    assert client.get("/api/stream/recorder_status").get_json()["rtsp_url"] == fake_recorder.url


def test_manual_recording_routes_are_disabled_because_nothing_is_stored(client, clean_state, fake_recorder):
    for path in ("/api/stream/record/start", "/api/stream/record/stop"):
        resp = client.post(path, json={"rtsp_url": "rtsp://cam"})
        assert resp.status_code == 403
        assert "nothing is stored" in resp.get_json()["error"]
    assert fake_recorder.holds == []
    with session_lock:
        assert not session.get("is_recording")
