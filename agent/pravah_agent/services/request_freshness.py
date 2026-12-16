import datetime
from typing import Callable, Optional

MAX_REQUEST_AGE_SECONDS = 15
MAX_REQUEST_AHEAD_SECONDS = 15


def measure_request_age_seconds(
    sent_at_text: Optional[str],
    now_provider: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.timezone.utc),
) -> Optional[float]:
    if not isinstance(sent_at_text, str):
        return None
    try:
        sent_at = datetime.datetime.fromisoformat(sent_at_text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if sent_at.tzinfo is None:
        return None
    return (now_provider() - sent_at).total_seconds()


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
    request_age_seconds = measure_request_age_seconds(sent_at_text, now_provider)
    return request_age_seconds is not None and request_age_seconds > MAX_REQUEST_AGE_SECONDS


def describe_request_timing_problem(
    sent_at_text: Optional[str],
    now_provider: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.timezone.utc),
) -> Optional[str]:
    request_age_seconds = measure_request_age_seconds(sent_at_text, now_provider)
    if request_age_seconds is None:
        return None
    if request_is_stale(sent_at_text, now_provider):
        return (
            f"sentAt is {request_age_seconds:.1f} s behind the box clock, over the {MAX_REQUEST_AGE_SECONDS} s limit; "
            "if fresh requests are dropped too, the box clock is ahead"
        )
    if request_age_seconds < -MAX_REQUEST_AHEAD_SECONDS:
        return (
            f"sentAt is {-request_age_seconds:.1f} s ahead of the box clock, over the {MAX_REQUEST_AHEAD_SECONDS} s "
            "limit; the box clock is behind, or sentAt is wrong"
        )
    return None
