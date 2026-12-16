import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pravah_onsite_view.page_server import LONGEST_IDLE_SECONDS, PageRequestHandler, PageServer

PICTURE_BYTES = b"--ffmpeg\r\nContent-Type: image/jpeg\r\n\r\nJPEG\r\n"


class Clock:
    def __init__(self):
        self.seconds = 1000.0

    def __call__(self):
        return self.seconds


class LiveViewHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=ffmpeg")
        self.end_headers()
        self.wfile.write(PICTURE_BYTES)

    def log_message(self, *message):
        pass


class EndlessLiveViewHandler(LiveViewHandler):
    def do_GET(self):
        super().do_GET()
        while not self.server.stop_streaming.wait(0.05):
            self.wfile.write(PICTURE_BYTES)


def serve_in_background(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


def post_to_page(page_url, path):
    return urllib.request.urlopen(urllib.request.Request(page_url + path, method="POST")).read()


@pytest.fixture()
def page():
    app_server = ThreadingHTTPServer(("127.0.0.1", 0), LiveViewHandler)
    live_view_url = serve_in_background(app_server)
    clock = Clock()
    page_server = PageServer(("127.0.0.1", 0), live_view_url, clock)
    yield serve_in_background(page_server), page_server, clock
    for server in (page_server, app_server):
        server.shutdown()
        server.server_close()


@pytest.fixture()
def endless_page():
    app_server = ThreadingHTTPServer(("127.0.0.1", 0), EndlessLiveViewHandler)
    app_server.stop_streaming = threading.Event()
    live_view_url = serve_in_background(app_server)
    clock = Clock()
    page_server = PageServer(("127.0.0.1", 0), live_view_url, clock)
    yield serve_in_background(page_server), page_server, clock
    app_server.stop_streaming.set()
    for server in (page_server, app_server):
        server.shutdown()
        server.server_close()


def test_the_page_and_the_live_picture_are_served(page):
    page_url, _, _ = page

    assert b"Done" in urllib.request.urlopen(page_url + "/").read()
    with urllib.request.urlopen(page_url + "/live") as live_picture:
        assert live_picture.headers["Content-Type"].startswith("multipart/x-mixed-replace")
        assert live_picture.read() == PICTURE_BYTES


def test_the_page_is_served_at_the_address_on_the_cabinet_label(page):
    page_url, _, _ = page

    assert b"Done" in urllib.request.urlopen(page_url + "/camera/calibrate").read()


def test_the_page_is_served_however_long_ago_the_last_touch_was(page):
    page_url, _, clock = page
    clock.seconds += 10 * LONGEST_IDLE_SECONDS

    assert b"Done" in urllib.request.urlopen(page_url + "/camera/calibrate").read()


def test_an_address_that_is_not_the_page_is_not_found(page):
    page_url, _, _ = page

    with pytest.raises(urllib.error.HTTPError) as refusal:
        urllib.request.urlopen(page_url + "/elsewhere")

    assert refusal.value.code == 404


def test_a_post_that_is_not_done_or_touch_is_not_found(page):
    page_url, _, _ = page

    with pytest.raises(urllib.error.HTTPError) as refusal:
        post_to_page(page_url, "/elsewhere")

    assert refusal.value.code == 404


def test_a_page_is_idle_after_ten_minutes_without_a_touch(page):
    _, page_server, clock = page

    assert LONGEST_IDLE_SECONDS == 600
    clock.seconds += LONGEST_IDLE_SECONDS - 1
    assert page_server.page_is_idle() is False
    clock.seconds += 1
    assert page_server.page_is_idle() is True


def test_a_touch_starts_the_ten_minutes_again(page):
    page_url, page_server, clock = page
    clock.seconds += LONGEST_IDLE_SECONDS - 1

    post_to_page(page_url, "/touch")
    clock.seconds += LONGEST_IDLE_SECONDS - 1

    assert page_server.page_is_idle() is False


def test_loading_the_page_or_asking_the_status_is_not_a_touch(page):
    page_url, page_server, clock = page
    clock.seconds += LONGEST_IDLE_SECONDS

    urllib.request.urlopen(page_url + "/camera/calibrate").read()
    urllib.request.urlopen(page_url + "/status?viewer=first").read()

    assert page_server.page_is_idle() is True


def test_starting_the_picture_is_a_touch(page):
    page_url, page_server, clock = page
    clock.seconds += LONGEST_IDLE_SECONDS

    urllib.request.urlopen(page_url + "/live?viewer=first").read()

    assert page_server.page_is_idle() is False


def watch_picture_in_background(page_url):
    finished_reading = threading.Event()

    def read_picture():
        try:
            urllib.request.urlopen(page_url + "/live?viewer=first").read()
        except OSError:
            pass
        finished_reading.set()

    threading.Thread(target=read_picture, daemon=True).start()
    return finished_reading


def test_the_picture_stops_once_the_page_is_idle(endless_page):
    page_url, _, clock = endless_page
    finished_reading = watch_picture_in_background(page_url)
    assert not finished_reading.wait(0.5)

    clock.seconds += LONGEST_IDLE_SECONDS

    assert finished_reading.wait(5)


def test_the_picture_goes_on_while_the_viewer_keeps_touching(endless_page):
    page_url, _, clock = endless_page
    finished_reading = watch_picture_in_background(page_url)
    assert not finished_reading.wait(0.5)

    clock.seconds += LONGEST_IDLE_SECONDS - 1
    post_to_page(page_url, "/touch")
    clock.seconds += LONGEST_IDLE_SECONDS - 1

    assert not finished_reading.wait(0.5)


def test_done_stops_the_picture_that_is_showing(endless_page):
    page_url, _, _ = endless_page
    finished_reading = watch_picture_in_background(page_url)
    assert not finished_reading.wait(0.5)

    post_to_page(page_url, "/done")

    assert finished_reading.wait(5)


def test_done_ends_the_picture_and_the_status_stops_showing_it(page):
    page_url, _, _ = page
    urllib.request.urlopen(page_url + "/live?viewer=first").read()

    post_to_page(page_url, "/done")

    assert b"false" in urllib.request.urlopen(page_url + "/status?viewer=first").read()


def test_a_phone_that_stops_reading_is_given_up_on():
    assert PageRequestHandler.timeout == 10


def test_the_status_says_whether_this_viewer_has_the_picture(page):
    page_url, _, _ = page

    urllib.request.urlopen(page_url + "/live?viewer=first").read()

    assert b"true" in urllib.request.urlopen(page_url + "/status?viewer=first").read()
    assert b"false" in urllib.request.urlopen(page_url + "/status?viewer=second").read()
