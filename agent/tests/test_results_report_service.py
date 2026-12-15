import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from recording_server import RecordingServer
from pravah_agent.services import results_report_service
from pravah_agent.services.results_report_service import ResultsReportService
from pravah_agent.web_clients.local_app_client import LocalAppClient, LocalAppError

BOX_ID = "pravah-test-box-01"
REPORT_TOPIC = f"pravah/boxes/{BOX_ID}/results/report"
ACK_TOPIC = f"pravah/boxes/{BOX_ID}/results/ack"

FIRST_REPORT = {"resultId": "a" * 32, "batch": 1, "status": "ok", "meanSpeed": 0.5}
SECOND_REPORT = {"resultId": "b" * 32, "batch": 2, "status": "camera_moved", "meanSpeed": None}


class Clock:
    def __init__(self):
        self.seconds = 1000.0

    def __call__(self):
        return self.seconds


@pytest.fixture()
def local_app():
    servers = []

    def start(status=200, results=()):
        server = RecordingServer(
            lambda: (status, {"Content-Type": "application/json"}, json.dumps({"results": list(results)}).encode())
        )
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.stop()


def make_service(app, clock=None, executor=None):
    mqtt_client = FakeIotMqttClient()
    service = ResultsReportService(
        mqtt_client, BOX_ID, LocalAppClient(app.base_url), clock or Clock(), executor or ThreadPoolExecutor(max_workers=1)
    )
    return mqtt_client, service


def published_result_ids(mqtt_client):
    return [json.loads(payload)["resultId"] for topic, payload in mqtt_client.published_messages if topic == REPORT_TOPIC]


def test_it_subscribes_to_its_own_acknowledgement_topic(local_app):
    mqtt_client, _ = make_service(local_app())

    assert mqtt_client.subscribed_topic_filters == [ACK_TOPIC]


def test_each_pending_result_is_published_as_stored(local_app):
    app = local_app(results=[FIRST_REPORT, SECOND_REPORT])
    mqtt_client, service = make_service(app)

    service.publish_pending_results()

    assert [json.loads(payload) for _, payload in mqtt_client.published_messages] == [FIRST_REPORT, SECOND_REPORT]
    assert {topic for topic, _ in mqtt_client.published_messages} == {REPORT_TOPIC}
    assert app.recorded_requests[0][0] == "/api/results/outbox?limit=10&order=newest"


def test_nothing_pending_publishes_nothing(local_app):
    mqtt_client, service = make_service(local_app())

    service.publish_pending_results()

    assert mqtt_client.published_messages == []


def test_an_unacknowledged_result_is_not_published_again_within_the_resend_interval(local_app):
    clock = Clock()
    mqtt_client, service = make_service(local_app(results=[FIRST_REPORT]), clock)

    service.publish_pending_results()
    clock.seconds += results_report_service.RESEND_INTERVAL_SECONDS - 1
    service.publish_pending_results()

    assert published_result_ids(mqtt_client) == ["a" * 32]


def test_an_unacknowledged_result_is_published_again_after_the_resend_interval(local_app):
    clock = Clock()
    mqtt_client, service = make_service(local_app(results=[FIRST_REPORT]), clock)

    service.publish_pending_results()
    clock.seconds += results_report_service.RESEND_INTERVAL_SECONDS
    service.publish_pending_results()

    assert published_result_ids(mqtt_client) == ["a" * 32, "a" * 32]


def test_a_publish_that_was_refused_is_tried_again_on_the_next_pass(local_app):
    mqtt_client, service = make_service(local_app(results=[FIRST_REPORT]))
    mqtt_client.publish_failure = RuntimeError("not connected")

    service.publish_pending_results()
    mqtt_client.publish_failure = None
    service.publish_pending_results()

    assert published_result_ids(mqtt_client) == ["a" * 32, "a" * 32]


def test_an_acknowledgement_deletes_the_result_in_the_local_app(local_app):
    app = local_app()
    executor = ThreadPoolExecutor(max_workers=1)
    mqtt_client, _ = make_service(app, executor=executor)

    mqtt_client.deliver_message(ACK_TOPIC, json.dumps({"resultId": "a" * 32}))
    executor.shutdown(wait=True)

    assert app.recorded_methods == ["DELETE"]
    assert app.recorded_requests[0][0] == f"/api/results/outbox/{'a' * 32}"


def test_an_acknowledged_result_that_is_listed_again_is_published_again(local_app):
    app = local_app(results=[FIRST_REPORT])
    executor = ThreadPoolExecutor(max_workers=1)
    mqtt_client, service = make_service(app, executor=executor)
    service.publish_pending_results()

    mqtt_client.deliver_message(ACK_TOPIC, json.dumps({"resultId": "a" * 32}))
    executor.shutdown(wait=True)
    service.publish_pending_results()

    assert published_result_ids(mqtt_client) == ["a" * 32, "a" * 32]


@pytest.mark.parametrize("payload", ["not json", "[1]", "{}", '{"resultId": "  "}', '{"resultId": 5}'])
def test_an_invalid_acknowledgement_is_ignored(local_app, payload):
    app = local_app()
    executor = ThreadPoolExecutor(max_workers=1)
    mqtt_client, _ = make_service(app, executor=executor)

    mqtt_client.deliver_message(ACK_TOPIC, payload)
    executor.shutdown(wait=True)

    assert app.recorded_requests == []


def test_a_local_app_that_cannot_be_read_raises_so_the_loop_can_note_it():
    mqtt_client = FakeIotMqttClient()
    service = ResultsReportService(mqtt_client, BOX_ID, LocalAppClient("http://127.0.0.1:9"))

    with pytest.raises(LocalAppError):
        service.publish_pending_results()

    assert mqtt_client.published_messages == []


def test_a_local_app_error_status_raises(local_app):
    mqtt_client, service = make_service(local_app(status=500))

    with pytest.raises(LocalAppError):
        service.publish_pending_results()


def test_results_that_are_no_longer_pending_are_forgotten(local_app):
    app = local_app(results=[FIRST_REPORT])
    mqtt_client, service = make_service(app)
    service.publish_pending_results()
    app_without_results = local_app(results=[])
    service._local_app_client = LocalAppClient(app_without_results.base_url)

    service.publish_pending_results()

    assert service._last_published_at == {}


PHOTO_REPORT = {**FIRST_REPORT, "arrowPhotoName": "a" * 32 + ".png"}


def test_a_report_with_a_photo_is_published_with_the_photo_key_when_photo_keys_are_on(local_app):
    app = local_app(results=[PHOTO_REPORT])
    mqtt_client = FakeIotMqttClient()
    service = ResultsReportService(
        mqtt_client, BOX_ID, LocalAppClient(app.base_url), Clock(), ThreadPoolExecutor(max_workers=1),
        report_photo_keys=True,
    )

    service.publish_pending_results()

    published = json.loads(mqtt_client.published_messages[0][1])
    assert published["arrowPhotoKey"] == f"{BOX_ID}/{'a' * 32}.png"
    assert "arrowPhotoName" not in published


def test_the_photo_key_is_the_full_object_path_including_the_photo_store_folder(local_app):
    app = local_app(results=[PHOTO_REPORT])
    mqtt_client = FakeIotMqttClient()
    service = ResultsReportService(
        mqtt_client, BOX_ID, LocalAppClient(app.base_url), Clock(), ThreadPoolExecutor(max_workers=1),
        report_photo_keys=True, photo_store_folder="/arrow-photos/",
    )

    service.publish_pending_results()

    published = json.loads(mqtt_client.published_messages[0][1])
    assert published["arrowPhotoKey"] == f"arrow-photos/{BOX_ID}/{'a' * 32}.png"


def test_a_report_with_a_photo_is_published_without_it_when_photo_keys_are_off(local_app):
    mqtt_client, service = make_service(local_app(results=[PHOTO_REPORT]))

    service.publish_pending_results()

    published = json.loads(mqtt_client.published_messages[0][1])
    assert "arrowPhotoKey" not in published
    assert "arrowPhotoName" not in published
