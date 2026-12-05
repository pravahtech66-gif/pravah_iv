import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from pravah_agent.services.ping_reply_service import PingReplyService

BOX_ID = "6f1c2b1e-3a4d-4f7e-9b2a-1c0d5e6f7a8b"
REQUEST_TOPIC = f"pravah/boxes/{BOX_ID}/ping/request"
REPLY_TOPIC = f"pravah/boxes/{BOX_ID}/ping/reply"
FIXED_TIME = datetime(2026, 12, 4, 10, 15, 30, 410000, tzinfo=timezone.utc)


@pytest.fixture()
def mqtt_client():
    fake_client = FakeIotMqttClient()
    PingReplyService(fake_client, BOX_ID, current_time=lambda: FIXED_TIME)
    return fake_client


def read_only_reply(mqtt_client):
    assert len(mqtt_client.published_messages) == 1
    topic, payload = mqtt_client.published_messages[0]
    assert topic == REPLY_TOPIC
    return json.loads(payload)


def test_subscribes_to_the_request_topic_for_its_box_id(mqtt_client):
    assert mqtt_client.subscribed_topic_filters == [REQUEST_TOPIC]


def test_a_valid_request_publishes_one_reply_with_box_time(mqtt_client):
    request_id = "11111111-2222-3333-4444-555555555555"

    mqtt_client.deliver_message(
        REQUEST_TOPIC,
        json.dumps({"requestId": request_id, "sentAt": "2026-12-04T10:15:30.120Z"}),
    )

    assert read_only_reply(mqtt_client) == {
        "requestId": request_id,
        "status": 200,
        "boxTime": "2026-12-04T10:15:30.410Z",
    }


def test_box_time_is_sent_in_utc_whatever_the_box_time_zone():
    mqtt_client = FakeIotMqttClient()
    india_time = FIXED_TIME.astimezone(timezone(timedelta(hours=5, minutes=30)))
    PingReplyService(mqtt_client, BOX_ID, current_time=lambda: india_time)

    mqtt_client.deliver_message(REQUEST_TOPIC, '{"requestId":"r-1"}')

    assert read_only_reply(mqtt_client)["boxTime"] == "2026-12-04T10:15:30.410Z"


def test_the_request_id_is_echoed_exactly_as_sent(mqtt_client):
    mqtt_client.deliver_message(REQUEST_TOPIC, '{"requestId":"ABC-Not-A-UUID"}')

    assert read_only_reply(mqtt_client)["requestId"] == "ABC-Not-A-UUID"


def test_a_malformed_sent_at_does_not_stop_the_reply(mqtt_client):
    mqtt_client.deliver_message(REQUEST_TOPIC, '{"requestId":"r-1","sentAt":"yesterday"}')

    assert read_only_reply(mqtt_client)["requestId"] == "r-1"


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[1, 2]",
        "null",
        '{"sentAt":"2026-12-04T10:15:30.120Z"}',
        '{"requestId":"   "}',
        '{"requestId":42}',
    ],
)
def test_a_request_without_a_readable_request_id_publishes_nothing(mqtt_client, payload):
    mqtt_client.deliver_message(REQUEST_TOPIC, payload)

    assert mqtt_client.published_messages == []


def test_answered_ping_is_logged_once_iot_core_accepts_the_reply(mqtt_client, caplog):
    with caplog.at_level(logging.INFO):
        mqtt_client.deliver_message(REQUEST_TOPIC, '{"requestId":"r-1"}')

    assert "Answered ping r-1" in caplog.text


def test_a_refused_reply_is_logged_as_a_warning_not_as_answered(mqtt_client, caplog):
    mqtt_client.publish_failure = RuntimeError("AWS IoT Core refused the message: Not authorized")

    with caplog.at_level(logging.INFO):
        mqtt_client.deliver_message(REQUEST_TOPIC, '{"requestId":"r-1"}')

    assert "Answered ping" not in caplog.text
    assert "Reply to ping r-1 was not accepted by AWS IoT Core" in caplog.text
