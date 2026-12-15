import cv2
import numpy as np
import pytest

import app_stream
from streaming import snapshot_capture


def make_jpeg(width_px, height_px):
    noise = np.random.default_rng(0).integers(0, 255, (height_px, width_px, 3), dtype=np.uint8)
    encoded_ok, jpeg = cv2.imencode(".jpg", noise)
    assert encoded_ok
    return jpeg.tobytes()


@pytest.fixture()
def preview(tmp_path, monkeypatch):
    preview_path = tmp_path / "preview.jpg"
    reference_path = tmp_path / "gcp_reference.jpg"
    monkeypatch.setattr(snapshot_capture, "PREVIEW_PATH", preview_path)
    monkeypatch.setattr(snapshot_capture, "SNAPSHOT_DIR", tmp_path / "snapshots")
    monkeypatch.setattr(app_stream, "GCP_REFERENCE_PATH", reference_path)
    monkeypatch.setattr(app_stream, "_preview_is_fresh", lambda: True)
    preview_path.write_bytes(make_jpeg(1000, 500))
    return preview_path


def capture(client, max_width_px):
    return client.post("/api/stream/snapshot/capture", json={"max_width_px": max_width_px})


def test_a_wide_frame_is_scaled_down_and_described_in_headers(client, preview):
    response = capture(client, 400)

    assert response.status_code == 200
    assert response.mimetype == "image/jpeg"
    assert response.headers["X-Source-Width"] == "1000"
    assert response.headers["X-Source-Height"] == "500"
    assert response.headers["X-Image-Width"] == "400"
    assert response.headers["X-Image-Height"] == "200"
    sent_image = cv2.imdecode(np.frombuffer(response.data, np.uint8), cv2.IMREAD_COLOR)
    assert sent_image.shape[:2] == (200, 400)


def test_a_narrow_frame_is_sent_as_it_is(client, preview):
    response = capture(client, 2000)

    assert response.headers["X-Image-Width"] == "1000"
    assert response.data == preview.read_bytes()


def test_the_full_frame_is_kept_under_its_snapshot_id_and_the_gcp_reference_is_untouched(
    client, preview, tmp_path
):
    response = capture(client, 400)

    stored_snapshot = tmp_path / "snapshots" / f"{response.headers['X-Snapshot-Id']}.jpg"
    assert stored_snapshot.read_bytes() == preview.read_bytes()
    assert not (tmp_path / "gcp_reference.jpg").exists()


def test_each_capture_gets_its_own_snapshot_id(client, preview):
    first = capture(client, 400).headers["X-Snapshot-Id"]
    second = capture(client, 400).headers["X-Snapshot-Id"]

    assert first != second


def test_only_the_newest_snapshots_are_kept(client, preview, tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot_capture, "SNAPSHOT_KEEP_COUNT", 2)
    kept_ids = [capture(client, 400).headers["X-Snapshot-Id"] for _ in range(4)]

    stored_names = {path.stem for path in (tmp_path / "snapshots").glob("*.jpg")}
    assert len(stored_names) == 2
    assert kept_ids[-1] in stored_names


def test_a_stale_preview_is_503(client, preview, monkeypatch):
    monkeypatch.setattr(app_stream, "_preview_is_fresh", lambda: False)

    response = capture(client, 400)

    assert response.status_code == 503
    assert response.get_json()["ok"] is False


def test_an_unreadable_preview_is_503(client, preview):
    preview.write_bytes(b"not a jpeg")

    assert capture(client, 400).status_code == 503


@pytest.mark.parametrize("max_width_px", [None, "wide", 10, 99999, True, 1280.5])
def test_a_missing_or_out_of_range_width_is_400(client, preview, max_width_px):
    response = client.post("/api/stream/snapshot/capture", json={"max_width_px": max_width_px})

    assert response.status_code == 400
