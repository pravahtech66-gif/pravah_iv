from dataclasses import dataclass

DEFAULT_LOCAL_APP_BASE_URL = "http://127.0.0.1:5002"


@dataclass(frozen=True)
class AgentSettings:
    box_id: str
    iot_endpoint: str
    certificate_path: str
    private_key_path: str
    platform_base_url: str = ""
    photo_upload_base_url: str = ""
    local_app_base_url: str = DEFAULT_LOCAL_APP_BASE_URL
