from dataclasses import dataclass


@dataclass(frozen=True)
class GcpApplyRequestMessage:
    request_id: str
    local_app_body: dict
