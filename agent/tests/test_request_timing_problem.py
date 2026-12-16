import datetime
import json
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from recording_server import RecordingServer
from pravah_agent.services.gcp_apply_service import GcpApplyService
from pravah_agent.services.request_freshness import (
    MAX_REQUEST_AHEAD_SECONDS,
    describe_request_timing_problem,
)
from pravah_agent.web_clients.local_app_client import LocalAppClient

NOW = datetime.datetime(2026, 12, 11, 10, 15, 30, tzinfo=datetime.timezone.utc)
BOX_ID = "pravah-test-box-01"


def timing_problem(sent_at):
    return describe_request_timing_problem(sent_at.isoformat().replace("+00:00", "Z"), lambda: NOW)


def test_a_request_within_the_limits_has_no_problem():
    assert timing_problem(NOW - datetime.timedelta(seconds=3)) is None
    assert timing_problem(NOW + datetime.timedelta(seconds=MAX_REQUEST_AHEAD_SECONDS)) is None


def test_an_old_request_is_described_with_its_skew():
    problem = timing_problem(NOW - datetime.timedelta(seconds=42.5))

    assert "42.5 s behind the box clock" in problem


def test_a_request_too_far_in_the_future_is_invalid_and_described_with_its_skew():
    problem = timing_problem(NOW + datetime.timedelta(seconds=MAX_REQUEST_AHEAD_SECONDS + 5))

    assert "20.0 s ahead of the box clock" in problem


@pytest.mark.parametrize("sent_at_text", [None, "", "yesterday", "2026-12-11T10:00:00"])
def test_a_missing_or_unreadable_time_has_no_problem(sent_at_text):
    assert describe_request_timing_problem(sent_at_text, lambda: NOW) is None


def test_a_dropped_request_logs_its_skew_and_a_future_one_is_dropped(caplog):
    app = RecordingServer(lambda: (200, {"Content-Type": "application/json"}, b'{"ok": true}'))
    try:
        mqtt_client = FakeIotMqttClient()
        executor = ThreadPoolExecutor(max_workers=1)
        GcpApplyService(mqtt_client, BOX_ID, LocalAppClient(app.base_url), executor, lambda: NOW)
        with caplog.at_level(logging.WARNING):
            mqtt_client.deliver_message(
                f"pravah/boxes/{BOX_ID}/gcp/apply",
                json.dumps({"requestId": "r", "sentAt": "2026-12-11T10:16:30Z"}),
            )
        executor.shutdown(wait=True)
    finally:
        app.stop()

    assert app.recorded_requests == []
    assert mqtt_client.published_messages == []
    assert any("60.0 s ahead of the box clock" in record.getMessage() for record in caplog.records)
