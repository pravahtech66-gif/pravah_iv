import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from recording_server import RecordingServer
from pravah_agent.services.snapshot_upload_service import SnapshotUploadService
from pravah_agent.web_clients.local_app_client import LocalAppClient
from pravah_agent.web_clients.platform_snapshot_uploader import PlatformSnapshotUploader

BOX_ID = "pravah-test-box-01"
REQUEST_TOPIC = f"pravah/boxes/{BOX_ID}/snapshot/request"
REPLY_TOPIC = f"pravah/boxes/{BOX_ID}/snapshot/reply"
SENT_JPEG = b"\xff\xd8sent-picture\xff\xd9"


def local_app_answers_with_snapshot():
    return 200, {
        "Content-Type": "image/jpeg",
        "X-Snapshot-Id": "abc123",
        "X-Source-Width": "2592",
        "X-Source-Height": "1944",
        "X-Image-Width": "1920",
        "X-Image-Height": "1440",
    }, SENT_JPEG


def answer_with(status):
    return lambda: (status, {}, b"")


@pytest.fixture()
def servers():
    started = []

    def start(handle_request):
        server = RecordingServer(handle_request)
        started.append(server)
        return server

    yield start
    for server in started:
        server.stop()


def deliver_and_wait(local_app, platform, request_payload):
    mqtt_client = FakeIotMqttClient()
    executor = ThreadPoolExecutor(max_workers=2)
    SnapshotUploadService(
        mqtt_client, BOX_ID,
        LocalAppClient(local_app.base_url), PlatformSnapshotUploader(platform.base_url, BOX_ID), executor,
    )
    mqtt_client.deliver_message(REQUEST_TOPIC, json.dumps(request_payload))
    executor.shutdown(wait=True)
    return mqtt_client


def test_it_subscribes_to_its_own_snapshot_request_topic(servers):
    local_app = servers(local_app_answers_with_snapshot)
    platform = servers(answer_with(204))

    mqtt_client = deliver_and_wait(local_app, platform, {})

    assert mqtt_client.subscribed_topic_filters == [REQUEST_TOPIC]


def test_a_request_captures_the_snapshot_and_uploads_it_with_the_token(servers):
    local_app = servers(local_app_answers_with_snapshot)
    platform = servers(answer_with(204))

    mqtt_client = deliver_and_wait(
        local_app, platform, {"requestId": "req 1", "uploadToken": "secret-token", "maxWidth": 1280}
    )

    captured_path, _, captured_body = local_app.recorded_requests[0]
    assert captured_path == "/api/stream/snapshot/capture"
    assert json.loads(captured_body) == {"max_width_px": 1280}
    upload_path, upload_headers, upload_body = platform.recorded_requests[0]
    assert upload_path == f"/api/boxes/{BOX_ID}/snapshots/req%201"
    assert upload_headers["Authorization"] == "Bearer secret-token"
    assert upload_headers["Content-Type"] == "image/jpeg"
    assert upload_headers["X-Snapshot-Id"] == "abc123"
    assert upload_headers["X-Source-Width"] == "2592"
    assert upload_headers["X-Image-Width"] == "1920"
    assert upload_body == SENT_JPEG
    assert mqtt_client.published_messages == []


def test_a_request_without_a_width_asks_for_1920_pixels(servers):
    local_app = servers(local_app_answers_with_snapshot)
    platform = servers(answer_with(204))

    deliver_and_wait(local_app, platform, {"requestId": "r", "uploadToken": "t"})

    assert json.loads(local_app.recorded_requests[0][2]) == {"max_width_px": 1920}


def test_a_camera_without_a_recent_frame_is_reported_over_mqtt_and_nothing_is_uploaded(servers):
    local_app = servers(answer_with(503))
    platform = servers(answer_with(204))

    mqtt_client = deliver_and_wait(local_app, platform, {"requestId": "r", "uploadToken": "t"})

    topic, payload = mqtt_client.published_messages[0]
    assert topic == REPLY_TOPIC
    assert json.loads(payload) == {
        "requestId": "r", "status": 503, "reason": "the camera has no recent frame",
    }
    assert platform.recorded_requests == []


def test_a_platform_that_refuses_the_upload_is_reported_over_mqtt(servers):
    local_app = servers(local_app_answers_with_snapshot)
    platform = servers(answer_with(404))

    mqtt_client = deliver_and_wait(local_app, platform, {"requestId": "r", "uploadToken": "t"})

    topic, payload = mqtt_client.published_messages[0]
    assert topic == REPLY_TOPIC
    assert json.loads(payload)["requestId"] == "r"
    assert json.loads(payload)["status"] == 502


@pytest.mark.parametrize(
    "request_payload",
    [
        {"uploadToken": "t"},
        {"requestId": "  ", "uploadToken": "t"},
        {"requestId": "r"},
        {"requestId": "r", "uploadToken": ""},
        {"requestId": "r", "uploadToken": "t", "maxWidth": "wide"},
        {"requestId": "r", "uploadToken": "t", "maxWidth": True},
    ],
)
def test_an_invalid_request_is_ignored(servers, request_payload):
    local_app = servers(local_app_answers_with_snapshot)
    platform = servers(answer_with(204))

    mqtt_client = deliver_and_wait(local_app, platform, request_payload)

    assert local_app.recorded_requests == []
    assert platform.recorded_requests == []
    assert mqtt_client.published_messages == []


def test_a_message_that_is_not_json_is_ignored(servers):
    local_app = servers(local_app_answers_with_snapshot)
    platform = servers(answer_with(204))
    mqtt_client = FakeIotMqttClient()
    executor = ThreadPoolExecutor(max_workers=1)
    SnapshotUploadService(
        mqtt_client, BOX_ID,
        LocalAppClient(local_app.base_url), PlatformSnapshotUploader(platform.base_url, BOX_ID), executor,
    )

    mqtt_client.deliver_message(REQUEST_TOPIC, "not json")
    executor.shutdown(wait=True)

    assert local_app.recorded_requests == []


def test_a_request_older_than_the_limit_is_ignored(servers):
    import datetime
    local_app = servers(local_app_answers_with_snapshot)
    mqtt_client = FakeIotMqttClient()
    executor = ThreadPoolExecutor(max_workers=1)
    now = datetime.datetime(2026, 12, 11, 10, 16, 30, tzinfo=datetime.timezone.utc)
    SnapshotUploadService(
        mqtt_client, BOX_ID, LocalAppClient(local_app.base_url),
        PlatformSnapshotUploader("http://127.0.0.1:9", BOX_ID), executor, now_provider=lambda: now,
    )

    mqtt_client.deliver_message(REQUEST_TOPIC, json.dumps({
        "requestId": "r1", "uploadToken": "t", "maxWidth": 1280, "sentAt": "2026-12-11T10:15:30.120Z",
    }))
    executor.shutdown(wait=True)

    assert local_app.recorded_requests == []
    assert mqtt_client.published_messages == []
