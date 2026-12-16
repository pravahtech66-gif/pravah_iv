import pytest

import app_stream
from streaming import snapshot_capture


@pytest.fixture()
def preview_path(tmp_path, monkeypatch):
    preview_path = tmp_path / "preview.jpg"
    monkeypatch.setattr(snapshot_capture, "PREVIEW_PATH", preview_path)
    monkeypatch.setattr(snapshot_capture, "SNAPSHOT_DIR", tmp_path / "snapshots")
    return preview_path


def test_a_stale_preview_is_coded_camera_not_live(client, preview_path, monkeypatch):
    monkeypatch.setattr(app_stream, "_preview_is_fresh", lambda: False)

    response = client.post("/api/stream/snapshot/capture", json={"max_width_px": 400})

    assert response.status_code == 503
    assert response.get_json()["code"] == "camera_not_live"


def test_a_fresh_but_unreadable_preview_is_coded_frame_unreadable(client, preview_path, monkeypatch):
    monkeypatch.setattr(app_stream, "_preview_is_fresh", lambda: True)
    preview_path.write_bytes(b"not a jpeg")

    response = client.post("/api/stream/snapshot/capture", json={"max_width_px": 400})

    assert response.status_code == 503
    assert response.get_json()["code"] == "frame_unreadable"
