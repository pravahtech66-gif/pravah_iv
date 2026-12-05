from dataclasses import dataclass


@dataclass(frozen=True)
class PingRequestMessage:
    request_id: str
