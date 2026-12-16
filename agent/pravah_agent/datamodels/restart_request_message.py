from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class RestartRequestMessage:
    request_id: str
    sent_at: Optional[str] = None
