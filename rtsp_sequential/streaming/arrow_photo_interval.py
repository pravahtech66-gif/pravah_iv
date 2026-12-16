import json

from streaming import config as streaming_config
from streaming.durable_write import write_file_durably

ARROW_PHOTO_INTERVAL_MINUTES_DEFAULT = 360
ARROW_PHOTO_INTERVAL_MINUTES_MINIMUM = 30
ARROW_PHOTO_INTERVAL_MINUTES_MAXIMUM = 1440


def is_valid_arrow_photo_interval_minutes(interval_minutes) -> bool:
    return (
        isinstance(interval_minutes, int)
        and not isinstance(interval_minutes, bool)
        and ARROW_PHOTO_INTERVAL_MINUTES_MINIMUM <= interval_minutes <= ARROW_PHOTO_INTERVAL_MINUTES_MAXIMUM
    )


def load_arrow_photo_interval_minutes() -> int:
    try:
        stored = json.loads(streaming_config.ARROW_PHOTO_INTERVAL_PATH.read_text())
    except (OSError, ValueError):
        return ARROW_PHOTO_INTERVAL_MINUTES_DEFAULT
    interval_minutes = stored.get("interval_minutes") if isinstance(stored, dict) else None
    if isinstance(interval_minutes, int) and not isinstance(interval_minutes, bool):
        return min(max(interval_minutes, ARROW_PHOTO_INTERVAL_MINUTES_MINIMUM), ARROW_PHOTO_INTERVAL_MINUTES_MAXIMUM)
    return ARROW_PHOTO_INTERVAL_MINUTES_DEFAULT


def save_arrow_photo_interval_minutes(interval_minutes: int) -> None:
    write_file_durably(
        streaming_config.ARROW_PHOTO_INTERVAL_PATH,
        json.dumps({"interval_minutes": interval_minutes}).encode("utf-8"),
    )
