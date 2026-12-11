import re
from typing import Mapping
from urllib.parse import urlsplit

from pravah_agent.config.agent_settings import AgentSettings

THING_NAME_PATTERN = re.compile(r"[a-zA-Z0-9:_-]{1,128}")


class AgentSettingsError(Exception):
    pass


def load_agent_settings(environment: Mapping[str, str]) -> AgentSettings:
    settings = AgentSettings(
        box_id=_require_setting(environment, "PRAVAH_BOX_ID"),
        iot_endpoint=_require_setting(environment, "PRAVAH_IOT_ENDPOINT"),
        certificate_path=_require_setting(environment, "PRAVAH_IOT_CERTIFICATE_PATH"),
        private_key_path=_require_setting(environment, "PRAVAH_IOT_PRIVATE_KEY_PATH"),
        platform_base_url=environment.get("PRAVAH_PLATFORM_BASE_URL", "").strip().rstrip("/"),
    )
    if not THING_NAME_PATTERN.fullmatch(settings.box_id):
        raise AgentSettingsError(
            "PRAVAH_BOX_ID must be the box's IoT thing name: 1 to 128 letters, digits,"
            " colons, underscores or hyphens"
        )
    if settings.platform_base_url:
        address = urlsplit(settings.platform_base_url)
        if address.scheme not in ("http", "https") or not address.hostname:
            raise AgentSettingsError(
                "PRAVAH_PLATFORM_BASE_URL must be a web address starting with https:// or http://"
            )
    return settings


def _require_setting(environment: Mapping[str, str], environment_variable: str) -> str:
    value = environment.get(environment_variable, "").strip()
    if not value:
        raise AgentSettingsError(
            f"Missing setting: environment variable {environment_variable} must be set"
        )
    return value
