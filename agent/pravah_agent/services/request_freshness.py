import datetime
from typing import Callable, Optional

MAX_REQUEST_AGE_SECONDS = 15


def read_send_time(sent_at_text: Optional[str]) -> Optional[datetime.datetime]:
    if not isinstance(sent_at_text, str):
        return None
    try:
        sent_at = datetime.datetime.fromisoformat(sent_at_text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return sent_at if sent_at.tzinfo is not None else None


def request_is_stale(
    sent_at_text: Optional[str],
    now_provider: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.timezone.utc),
) -> bool:
    sent_at = read_send_time(sent_at_text)
    if sent_at is None:
        return False
    return (now_provider() - sent_at).total_seconds() > MAX_REQUEST_AGE_SECONDS
