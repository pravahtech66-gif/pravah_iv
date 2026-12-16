import json
import logging
import pathlib
import threading
import time
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

PAGE_PATH = pathlib.Path(__file__).resolve().parent / "page.html"
LOCAL_APP_LIVE_VIEW_URL = "http://127.0.0.1:5002/api/camera/live_view"
LOCAL_APP_TIMEOUT_SECONDS = 20
PICTURE_CHUNK_BYTES = 65536
PAGE_ADDRESS_PATHS = ("/camera/calibrate", "/camera/calibrate/", "/")
PHONE_SILENCE_TIMEOUT_SECONDS = 10
PICTURE_SHOWING_WITHIN_SECONDS = 5
LONGEST_IDLE_SECONDS = 10 * 60

log = logging.getLogger(__name__)


class PageServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, listen_address: tuple, live_view_url: str = LOCAL_APP_LIVE_VIEW_URL,
                 seconds_now: Callable[[], float] = time.monotonic):
        super().__init__(listen_address, PageRequestHandler)
        self.live_view_url = live_view_url
        self._seconds_now = seconds_now
        self._viewing_state_lock = threading.Lock()
        self._newest_picture_number = 0
        self._newest_viewer_id = ""
        self._picture_sent_at_seconds = None
        self._last_touch_at_seconds = seconds_now()

    def record_touch(self) -> None:
        with self._viewing_state_lock:
            self._last_touch_at_seconds = self._seconds_now()

    def page_is_idle(self) -> bool:
        with self._viewing_state_lock:
            return self._seconds_now() - self._last_touch_at_seconds >= LONGEST_IDLE_SECONDS

    def end_picture_streams(self) -> None:
        with self._viewing_state_lock:
            self._newest_picture_number += 1
            self._newest_viewer_id = ""
            self._picture_sent_at_seconds = None

    def claim_picture_stream(self, viewer_id: str) -> int:
        with self._viewing_state_lock:
            self._newest_picture_number += 1
            self._newest_viewer_id = viewer_id
            self._picture_sent_at_seconds = None
            self._last_touch_at_seconds = self._seconds_now()
            return self._newest_picture_number

    def record_picture_sent(self, picture_number: int) -> None:
        with self._viewing_state_lock:
            if picture_number == self._newest_picture_number:
                self._picture_sent_at_seconds = time.monotonic()

    def picture_is_showing_for(self, viewer_id: str) -> bool:
        with self._viewing_state_lock:
            return (viewer_id == self._newest_viewer_id and self._picture_sent_at_seconds is not None
                    and time.monotonic() - self._picture_sent_at_seconds < PICTURE_SHOWING_WITHIN_SECONDS)

    def picture_stream_is_newest(self, picture_number: int) -> bool:
        with self._viewing_state_lock:
            return picture_number == self._newest_picture_number


class PageRequestHandler(BaseHTTPRequestHandler):
    timeout = PHONE_SILENCE_TIMEOUT_SECONDS

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        viewer_id = urllib.parse.parse_qs(query).get("viewer", [""])[0]
        if path in PAGE_ADDRESS_PATHS:
            self._send_body("text/html; charset=utf-8", PAGE_PATH.read_bytes())
        elif path == "/status":
            showing = self.server.picture_is_showing_for(viewer_id)
            self._send_body("application/json", json.dumps({"showing": showing}).encode("utf-8"))
        elif path == "/live":
            self._relay_live_picture(viewer_id)
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if self.path == "/touch":
            self.server.record_touch()
        elif self.path == "/done":
            self.server.end_picture_streams()
        else:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self._send_body("application/json", json.dumps({"ok": True}).encode("utf-8"))

    def log_message(self, message_format: str, *message_values) -> None:
        log.debug(message_format, *message_values)

    def _send_body(self, content_type: str, body: bytes) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _relay_live_picture(self, viewer_id: str) -> None:
        picture_number = self.server.claim_picture_stream(viewer_id)
        try:
            upstream = urllib.request.urlopen(self.server.live_view_url, timeout=LOCAL_APP_TIMEOUT_SECONDS)
        except OSError as failure:
            log.warning("The app gave no live picture: %s", failure)
            self.send_error(HTTPStatus.BAD_GATEWAY)
            return
        with upstream:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", upstream.headers["Content-Type"])
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while not self.server.page_is_idle() and self.server.picture_stream_is_newest(picture_number):
                    chunk = upstream.read1(PICTURE_CHUNK_BYTES)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.server.record_picture_sent(picture_number)
            except OSError:
                log.info("The live picture stopped")
