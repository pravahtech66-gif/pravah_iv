import datetime
import json
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from recording_server import RecordingServer
from pravah_agent.services.camera_replace_service import CameraReplaceService
from pravah_agent.web_clients.local_app_client import LocalAppClient

BOX_ID = "pravah-test-box-01"
REQUEST_TOPIC = f"pravah/boxes/{BOX_ID}/camera/replace"
REPLY_TOPIC = f"pravah/boxes/{BOX_ID}/camera/reply"
JUST_AFTER_SENT = datetime.datetime(2026, 12, 14, 10, 15, 31, tzinfo=datetime.timezone.utc)
REPLACE_REQUEST = {
    "requestId": "8b0e1d52",
    "cameraUrl": "rtsp://admin:secretword@192.168.1.64:554/s1",
    "sentAt": "2026-12-14T10:15:30.120Z",
}


@pytest.fixture()
def local_app():
    servers = []

    def start(status, body=b"{}"):
        server = RecordingServer(lambda: (status, {"Content-Type": "application/json"}, body))
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.stop()


def deliver_and_wait(local_app_base_url, request_payload, now=JUST_AFTER_SENT):
    mqtt_client = FakeIotMqttClient()
    executor = ThreadPoolExecutor(max_workers=1)
    CameraReplaceService(mqtt_client, BOX_ID, LocalAppClient(local_app_base_url), executor, lambda: now)
    mqtt_client.deliver_message(REQUEST_TOPIC, json.dumps(request_payload))
    executor.shutdown(wait=True)
    return mqtt_client


def only_reply(mqtt_client):
    assert len(mqtt_client.published_messages) == 1
    topic, payload = mqtt_client.published_messages[0]
    assert topic == REPLY_TOPIC
    return json.loads(payload)


@pytest.mark.parametrize("status, body, reason", [
    (200, b'{"ok": true}', "replaced"),
    (400, b'{"error": "bad address"}', "bad address"),
    (503, b'{"error": "no picture"}', "no picture"),
    (418, b"{}", "the local app answered 418"),
])
def test_the_local_app_answer_is_passed_back_to_the_platform(local_app, status, body, reason):
    mqtt_client = deliver_and_wait(local_app(status, body).base_url, REPLACE_REQUEST)

    assert only_reply(mqtt_client) == {
        "requestId": "8b0e1d52", "status": 500 if status == 418 else status, "reason": reason}


def test_the_camera_password_is_not_logged_or_sent_back(local_app, caplog):
    caplog.set_level(logging.DEBUG)

    mqtt_client = deliver_and_wait(local_app(503, b'{"error": "no picture"}').base_url, REPLACE_REQUEST)

    assert "secretword" not in caplog.text
    assert b"secretword" not in mqtt_client.published_messages[0][1]


def test_an_old_request_is_ignored(local_app):
    much_later = JUST_AFTER_SENT + datetime.timedelta(minutes=5)

    mqtt_client = deliver_and_wait(local_app(200).base_url, REPLACE_REQUEST, now=much_later)

    assert mqtt_client.published_messages == []
