import logging

import pytest

from streaming.clip_manifest import mask_url_password
from streaming.log_redaction import CameraAddressRedactingFilter


@pytest.mark.parametrize("route", ["/api/stream/probe", "/api/stream/snapshot", "/api/stream/live", "/api/camera/settings"])
def test_a_request_line_with_a_camera_address_is_logged_without_it(route):
    record = logging.LogRecord(
        "werkzeug", logging.INFO, __file__, 1, '%s - - [%s] %s',
        ("127.0.0.1", "14/Dec/2026", f'"GET {route}?rtsp_url=rtsp%3A%2F%2Fadmin%3Asecret%40cam&x=1 HTTP/1.1" 200 -'), None)

    CameraAddressRedactingFilter().filter(record)

    assert "secret" not in record.getMessage()
    assert f"{route}?rtsp_url=***&x=1" in record.getMessage()


def test_a_password_with_a_quote_mark_is_redacted_whole():
    record = logging.LogRecord(
        "werkzeug", logging.INFO, __file__, 1, "%s",
        ('"GET /api/stream/probe?rtsp_url=rtsp%3A//admin%3Asec"retword%40cam/s1 HTTP/1.1" 200 -',), None)

    CameraAddressRedactingFilter().filter(record)

    assert record.getMessage() == '"GET /api/stream/probe?rtsp_url=*** HTTP/1.1" 200 -'


@pytest.mark.parametrize("password", ["pa[ss", "pa]ss", "pa#ss", "pa?ss", "pa/ss", "pa@ss"])
def test_a_password_with_address_punctuation_is_masked_without_failing(password):
    assert mask_url_password(f"rtsp://admin:{password}@192.168.1.4:554/s1") == "rtsp://admin:***@192.168.1.4:554/s1"


@pytest.mark.parametrize("address", ["rtsp://192.168.1.4:554/s1", "rtsp://admin@camera/s1", "", "not an address"])
def test_an_address_without_a_password_is_left_alone(address):
    assert mask_url_password(address) == address


def test_a_request_line_without_a_camera_address_is_left_alone():
    record = logging.LogRecord("werkzeug", logging.INFO, __file__, 1, "%s %s", ("GET", "/api/stream/status"), None)

    CameraAddressRedactingFilter().filter(record)

    assert record.args == ("GET", "/api/stream/status")


def test_the_masked_camera_address_keeps_the_host_and_hides_the_password():
    assert mask_url_password("rtsp://admin:secret@192.168.1.4:554/s1") == "rtsp://admin:***@192.168.1.4:554/s1"
