from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class PingReplyMessage:
    request_id: str
    status: int
    box_time: str
    boot_id: Optional[str] = None
