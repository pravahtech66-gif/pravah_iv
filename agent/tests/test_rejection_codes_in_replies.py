import datetime
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from recording_server import RecordingServer
from pravah_agent.services.gcp_apply_service import GcpApplyService
from pravah_agent.services.snapshot_upload_service import SnapshotUploadService
from pravah_agent.web_clients.local_app_client import LocalAppClient
from pravah_agent.web_clients.platform_snapshot_uploader import PlatformSnapshotUploader

BOX_ID = "pravah-test-box-01"
NOW = datetime.datetime(2026, 12, 11, 10, 15, 31, tzinfo=datetime.timezone.utc)


@pytest.fixture()
def servers():
    started = []

    def start(status, body):
        server = RecordingServer(lambda: (status, {"Content-Type": "application/json"}, body))
        started.append(server)
        return server

    yield start
    for server in started:
        server.stop()


def snapshot_reply(servers, local_app_body):
    local_app = servers(503, local_app_body)
    platform = servers(204, b"")
    mqtt_client = FakeIotMqttClient()
    executor = ThreadPoolExecutor(max_workers=2)
    SnapshotUploadService(
        mqtt_client, BOX_ID, LocalAppClient(local_app.base_url),
        PlatformSnapshotUploader(platform.base_url, BOX_ID), executor, lambda: NOW,
    )
    mqtt_client.deliver_message(f"pravah/boxes/{BOX_ID}/snapshot/request", json.dumps({"requestId": "r", "uploadToken": "t"}))
    executor.shutdown(wait=True)
    topic, payload = mqtt_client.published_messages[0]
    assert topic == f"pravah/boxes/{BOX_ID}/snapshot/reply"
    return json.loads(payload)


def gcp_reply(servers, status, local_app_body):
    local_app = servers(status, local_app_body)
    mqtt_client = FakeIotMqttClient()
    executor = ThreadPoolExecutor(max_workers=1)
    GcpApplyService(mqtt_client, BOX_ID, LocalAppClient(local_app.base_url), executor, lambda: NOW)
    mqtt_client.deliver_message(f"pravah/boxes/{BOX_ID}/gcp/apply", json.dumps({"requestId": "r"}))
    executor.shutdown(wait=True)
    topic, payload = mqtt_client.published_messages[0]
    assert topic == f"pravah/boxes/{BOX_ID}/gcp/reply"
    return json.loads(payload)


@pytest.mark.parametrize(
    "rejection_code,reason",
    [
        ("camera_not_live", "the camera has no recent frame"),
        ("frame_unreadable", "the box could not read the camera's latest frame"),
    ],
)
def test_a_snapshot_failure_carries_the_app_code_and_an_accurate_reason(servers, rejection_code, reason):
    reply = snapshot_reply(servers, json.dumps({"ok": False, "error": "x", "code": rejection_code}).encode())

    assert reply == {"requestId": "r", "status": 503, "reason": reason, "code": rejection_code}


@pytest.mark.parametrize(
    "status,rejection_code",
    [(503, "camera_not_live"), (404, "snapshot_expired"), (503, "no_station_setup")],
)
def test_a_gcp_refusal_carries_the_app_code(servers, status, rejection_code):
    reply = gcp_reply(servers, status, json.dumps({"ok": False, "error": "because", "code": rejection_code}).encode())

    assert reply == {"requestId": "r", "status": status, "reason": "because", "code": rejection_code}


@pytest.mark.parametrize("unknown_code", ["something_else", ["camera_not_live"], 5])
def test_a_code_outside_the_fixed_list_is_not_passed_on(servers, unknown_code):
    reply = gcp_reply(servers, 503, json.dumps({"ok": False, "error": "because", "code": unknown_code}).encode())

    assert "code" not in reply
