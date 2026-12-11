from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class GcpApplyRequestMessage:
    request_id: str
    local_app_body: dict
    sent_at: Optional[str] = None
