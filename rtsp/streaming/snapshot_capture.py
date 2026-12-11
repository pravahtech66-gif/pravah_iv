import dataclasses
import uuid

import cv2
import numpy as np

from streaming.config import (
    PREVIEW_PATH,
    SNAPSHOT_DIR,
    SNAPSHOT_KEEP_COUNT,
    SNAPSHOT_SENT_JPEG_QUALITY,
    _log,
)


class SnapshotUnavailableError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class GcpSnapshot:
    snapshot_id: str
    source_width_px: int
    source_height_px: int
    image_width_px: int
    image_height_px: int
    sent_jpeg: bytes


def capture_gcp_snapshot(max_width_px: int) -> GcpSnapshot:
    try:
        full_jpeg = PREVIEW_PATH.read_bytes()
    except OSError as failure:
        raise SnapshotUnavailableError(f"could not read preview: {failure}") from failure
    full_image = cv2.imdecode(np.frombuffer(full_jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if full_image is None:
        raise SnapshotUnavailableError("preview is not a readable JPEG")
    source_height_px, source_width_px = full_image.shape[:2]

    snapshot_id = uuid.uuid4().hex
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    (SNAPSHOT_DIR / f"{snapshot_id}.jpg").write_bytes(full_jpeg)
    prune_old_snapshots()

    if source_width_px <= max_width_px:
        return GcpSnapshot(
            snapshot_id, source_width_px, source_height_px,
            source_width_px, source_height_px, full_jpeg,
        )
    image_width_px = max_width_px
    image_height_px = round(source_height_px * max_width_px / source_width_px)
    scaled_image = cv2.resize(
        full_image, (image_width_px, image_height_px), interpolation=cv2.INTER_AREA
    )
    encoded_ok, sent_jpeg = cv2.imencode(
        ".jpg", scaled_image, [cv2.IMWRITE_JPEG_QUALITY, SNAPSHOT_SENT_JPEG_QUALITY]
    )
    if not encoded_ok:
        raise SnapshotUnavailableError("could not encode the scaled snapshot")
    return GcpSnapshot(
        snapshot_id, source_width_px, source_height_px,
        image_width_px, image_height_px, sent_jpeg.tobytes(),
    )


def prune_old_snapshots() -> None:
    stored_snapshots = sorted(
        SNAPSHOT_DIR.glob("*.jpg"), key=lambda path: path.stat().st_mtime, reverse=True
    )
    for stale_snapshot in stored_snapshots[SNAPSHOT_KEEP_COUNT:]:
        try:
            stale_snapshot.unlink()
        except OSError as failure:
            _log.warning(f"[snapshot] could not delete {stale_snapshot.name}: {failure}")
