import json

from pravah_agent.web_clients.local_app_client import LocalAppClient
from recording_server import RecordingServer


def read_state_from_server(status, body):
    server = RecordingServer(lambda: (status, {"Content-Type": "application/json"}, body))
    try:
        return LocalAppClient(server.base_url).read_box_state(), server.recorded_requests
    finally:
        server.stop()


def test_the_box_state_is_read_from_the_local_app():
    body = json.dumps({
        "cameraLive": True, "previewAgeSeconds": 0.8, "sensorFault": False, "sensorFaultSinceEpochSeconds": None,
    }).encode()

    state, requests = read_state_from_server(200, body)

    assert state == {
        "cameraLive": True, "previewAgeSeconds": 0.8, "sensorFault": False, "sensorFaultSinceEpochSeconds": None,
    }
    assert requests[0][0] == "/api/box/state"


def test_fields_of_the_wrong_type_become_null():
    body = json.dumps({"cameraLive": "yes", "previewAgeSeconds": True, "sensorFault": 1}).encode()

    state, _ = read_state_from_server(200, body)

    assert state == {
        "cameraLive": None, "previewAgeSeconds": None, "sensorFault": None, "sensorFaultSinceEpochSeconds": None,
    }


def test_a_failing_local_app_gives_no_state():
    assert read_state_from_server(500, b"{}")[0] is None


def test_a_local_app_that_is_not_running_gives_no_state():
    assert LocalAppClient("http://127.0.0.1:1").read_box_state() is None
