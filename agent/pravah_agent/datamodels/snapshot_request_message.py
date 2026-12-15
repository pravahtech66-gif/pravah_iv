from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SnapshotRequestMessage:
    request_id: str
    upload_token: str
    max_width_px: int
    sent_at: Optional[str] = None
