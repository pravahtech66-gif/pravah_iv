from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class CameraReplaceRequestMessage:
    request_id: str
    camera_url: Optional[str] = field(default=None, repr=False)
    sent_at: Optional[str] = None
