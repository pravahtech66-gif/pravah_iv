import datetime
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from recording_server import RecordingServer
from pravah_agent.services.gcp_apply_service import GcpApplyService
from pravah_agent.web_clients.local_app_client import LocalAppClient

BOX_ID = "pravah-test-box-01"
REQUEST_TOPIC = f"pravah/boxes/{BOX_ID}/gcp/apply"
REPLY_TOPIC = f"pravah/boxes/{BOX_ID}/gcp/reply"

JUST_AFTER_SENT = datetime.datetime(2026, 12, 11, 10, 15, 31, tzinfo=datetime.timezone.utc)

GCP_APPLY_REQUEST = {
    "requestId": "5d1c6c0e",
    "snapshotId": "ab" * 16,
    "imageWidth": 1920,
    "imageHeight": 1440,
    "gcps": {
        "pixels": [[1, 2], [3, 4], [5, 6], [7, 8]],
        "world": [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]],
    },
    "lensPosition": [3.1, -4.2, 5.6],
    "waterSurfaceElevation": 1.234,
    "aoiCorners": [[1, 1], [2, 1], [2, 2], [1, 2]],
    "sentAt": "2026-12-11T10:15:30.120Z",
}


@pytest.fixture()
def local_app():
    servers = []

    def start(status, body=b""):
        server = RecordingServer(lambda: (status, {"Content-Type": "application/json"}, body))
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.stop()


def deliver_and_wait(local_app_base_url, request_payload):
    mqtt_client = FakeIotMqttClient()
    executor = ThreadPoolExecutor(max_workers=1)
    GcpApplyService(mqtt_client, BOX_ID, LocalAppClient(local_app_base_url), executor, lambda: JUST_AFTER_SENT)
    mqtt_client.deliver_message(REQUEST_TOPIC, json.dumps(request_payload))
    executor.shutdown(wait=True)
    return mqtt_client


def only_reply(mqtt_client):
    assert len(mqtt_client.published_messages) == 1
    topic, payload = mqtt_client.published_messages[0]
    assert topic == REPLY_TOPIC
    return json.loads(payload)


def test_it_subscribes_to_its_own_gcp_apply_topic(local_app):
    mqtt_client = deliver_and_wait(local_app(200, b'{"ok": true}').base_url, {})

    assert mqtt_client.subscribed_topic_filters == [REQUEST_TOPIC]


def test_the_request_is_passed_to_the_local_app_in_its_own_field_names(local_app):
    app = local_app(200, b'{"ok": true}')

    deliver_and_wait(app.base_url, GCP_APPLY_REQUEST)

    path, _, body = app.recorded_requests[0]
    assert path == "/api/stream/gcps/apply"
    assert json.loads(body) == {
        "snapshot_id": "ab" * 16,
        "image_width_px": 1920,
        "image_height_px": 1440,
        "gcp_pixels": [[1, 2], [3, 4], [5, 6], [7, 8]],
        "gcp_world": [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]],
        "lens_position": [3.1, -4.2, 5.6],
        "water_surface_elevation": 1.234,
        "aoi_corners": [[1, 1], [2, 1], [2, 2], [1, 2]],
    }


def test_success_is_replied_as_200_applied(local_app):
    mqtt_client = deliver_and_wait(local_app(200, b'{"ok": true}').base_url, GCP_APPLY_REQUEST)

    assert only_reply(mqtt_client) == {"requestId": "5d1c6c0e", "status": 200, "reason": "applied"}


@pytest.mark.parametrize("status", [400, 404, 503])
def test_a_refusal_keeps_its_status_and_reason(local_app, status):
    mqtt_client = deliver_and_wait(
        local_app(status, b'{"ok": false, "error": "because"}').base_url, GCP_APPLY_REQUEST
    )

    assert only_reply(mqtt_client) == {"requestId": "5d1c6c0e", "status": status, "reason": "because"}


def test_any_other_answer_is_replied_as_500(local_app):
    mqtt_client = deliver_and_wait(local_app(418).base_url, GCP_APPLY_REQUEST)

    reply = only_reply(mqtt_client)
    assert reply["status"] == 500
    assert "418" in reply["reason"]


def test_a_local_app_that_is_not_running_is_replied_as_503():
    mqtt_client = deliver_and_wait("http://127.0.0.1:9", GCP_APPLY_REQUEST)

    assert only_reply(mqtt_client)["status"] == 503


def test_a_request_without_gcps_reaches_the_app_to_be_refused_there(local_app):
    app = local_app(400, b'{"error": "gcp_pixels must be a list"}')

    mqtt_client = deliver_and_wait(app.base_url, {"requestId": "r"})

    assert json.loads(app.recorded_requests[0][2])["gcp_pixels"] is None
    assert only_reply(mqtt_client)["status"] == 400


@pytest.mark.parametrize("request_payload", [{"snapshotId": "x"}, {"requestId": "  "}, [1, 2], "text"])
def test_an_invalid_request_is_ignored(local_app, request_payload):
    app = local_app(200, b'{"ok": true}')

    mqtt_client = deliver_and_wait(app.base_url, request_payload)

    assert app.recorded_requests == []
    assert mqtt_client.published_messages == []


def test_a_message_that_is_not_json_is_ignored(local_app):
    app = local_app(200, b'{"ok": true}')
    mqtt_client = FakeIotMqttClient()
    executor = ThreadPoolExecutor(max_workers=1)
    GcpApplyService(mqtt_client, BOX_ID, LocalAppClient(app.base_url), executor)

    mqtt_client.deliver_message(REQUEST_TOPIC, "not json")
    executor.shutdown(wait=True)

    assert app.recorded_requests == []
    assert mqtt_client.published_messages == []


def test_a_request_older_than_the_limit_is_ignored(local_app):
    app = local_app(200, b'{"ok": true}')
    mqtt_client = FakeIotMqttClient()
    executor = ThreadPoolExecutor(max_workers=1)
    now = datetime.datetime(2026, 12, 11, 10, 16, 30, tzinfo=datetime.timezone.utc)
    GcpApplyService(mqtt_client, BOX_ID, LocalAppClient(app.base_url), executor, lambda: now)

    mqtt_client.deliver_message(REQUEST_TOPIC, json.dumps(GCP_APPLY_REQUEST))
    executor.shutdown(wait=True)

    assert app.recorded_requests == []
    assert mqtt_client.published_messages == []
