from dataclasses import dataclass


@dataclass(frozen=True)
class AgentSettings:
    box_id: str
    iot_endpoint: str
    certificate_path: str
    private_key_path: str
