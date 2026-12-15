import datetime

import pytest

from pravah_agent.services.request_freshness import MAX_REQUEST_AGE_SECONDS, request_is_stale

NOW = datetime.datetime(2026, 12, 11, 10, 15, 30, tzinfo=datetime.timezone.utc)


def stale(sent_at_text):
    return request_is_stale(sent_at_text, lambda: NOW)


def test_a_request_just_sent_is_fresh():
    assert stale("2026-12-11T10:15:29.500Z") is False


def test_a_request_at_the_age_limit_is_fresh():
    limit = NOW - datetime.timedelta(seconds=MAX_REQUEST_AGE_SECONDS)

    assert stale(limit.isoformat()) is False


def test_a_request_older_than_the_limit_is_stale():
    too_old = NOW - datetime.timedelta(seconds=MAX_REQUEST_AGE_SECONDS + 1)

    assert stale(too_old.isoformat().replace("+00:00", "Z")) is True


def test_a_request_from_the_future_is_fresh():
    assert stale("2026-12-11T10:20:00Z") is False


@pytest.mark.parametrize("sent_at_text", [None, "", "yesterday", 5, "2026-12-11T10:00:00"])
def test_a_missing_or_unreadable_time_is_not_treated_as_stale(sent_at_text):
    assert stale(sent_at_text) is False
