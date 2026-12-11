import datetime
from typing import Callable, Optional

MAX_REQUEST_AGE_SECONDS = 15


def request_is_stale(
    sent_at_text: Optional[str],
    now_provider: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.timezone.utc),
) -> bool:
    if not isinstance(sent_at_text, str):
        return False
    try:
        sent_at = datetime.datetime.fromisoformat(sent_at_text.replace("Z", "+00:00"))
    except ValueError:
        return False
    if sent_at.tzinfo is None:
        return False
    return (now_provider() - sent_at).total_seconds() > MAX_REQUEST_AGE_SECONDS
