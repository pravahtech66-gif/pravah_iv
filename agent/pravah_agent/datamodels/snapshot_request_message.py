from dataclasses import dataclass


@dataclass(frozen=True)
class SnapshotRequestMessage:
    request_id: str
    upload_token: str
    max_width_px: int
