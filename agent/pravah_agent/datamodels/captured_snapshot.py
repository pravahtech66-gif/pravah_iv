from dataclasses import dataclass


@dataclass(frozen=True)
class CapturedSnapshot:
    snapshot_id: str
    source_width_px: int
    source_height_px: int
    image_width_px: int
    image_height_px: int
    jpeg: bytes
