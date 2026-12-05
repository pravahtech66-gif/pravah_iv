from dataclasses import dataclass


@dataclass(frozen=True)
class PingReplyMessage:
    request_id: str
    status: int
    box_time: str
