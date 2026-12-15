import struct
import subprocess
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pravah_onsite_view.onsite_view_controller import OnsiteViewController
from pravah_onsite_view.page_server import PageRequestHandler, PageServer
from pravah_onsite_view.power_button import (
    INPUT_EVENT_FORMAT,
    find_power_button_event_names,
    read_power_key_press_times,
)
from pravah_onsite_view.press_counter import PressCounter
from pravah_onsite_view.view_window import ViewWindow
from pravah_onsite_view.wifi_switch import WifiSwitch

PICTURE_BYTES = b"--ffmpeg\r\nContent-Type: image/jpeg\r\n\r\nJPEG\r\n"


class Clock:
    def __init__(self):
        self.seconds = 1000.0

    def __call__(self):
        return self.seconds


class RecordingWifi:
    def __init__(self, turns_on=True):
        self.turns_on = turns_on
        self.calls = []

    def turn_wifi_on(self):
        self.calls.append("on")
        return self.turns_on

    def turn_wifi_off(self):
        self.calls.append("off")
        return True


class LiveViewHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=ffmpeg")
        self.end_headers()
        self.wfile.write(PICTURE_BYTES)

    def log_message(self, *message):
        pass


def serve_in_background(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture()
def page():
    app_server = ThreadingHTTPServer(("127.0.0.1", 0), LiveViewHandler)
    live_view_url = serve_in_background(app_server)
    window = ViewWindow()
    window.open_window()
    finished = threading.Event()
    page_server = PageServer(("127.0.0.1", 0), window, finished.set, live_view_url)
    yield serve_in_background(page_server), window, finished
    for server in (page_server, app_server):
        server.shutdown()
        server.server_close()


def test_the_window_closes_after_ten_minutes_without_a_visit():
    clock = Clock()
    window = ViewWindow(clock)
    window.open_window()

    clock.seconds += 9 * 60
    assert window.window_is_open()
    clock.seconds += 60
    assert not window.window_is_open()


def test_the_window_closes_after_thirty_minutes_even_while_visited():
    clock = Clock()
    window = ViewWindow(clock)
    window.open_window()

    for _ in range(29):
        clock.seconds += 60
        window.record_visit()
    assert window.window_is_open()
    clock.seconds += 60
    window.record_visit()
    assert not window.window_is_open()


def test_both_power_button_devices_are_found_and_others_are_not():
    device_list = (
        'N: Name="Power Button"\nH: Handlers=kbd event1 \n\n'
        'N: Name="AT Keyboard"\nH: Handlers=kbd event3 \n\n'
        'N: Name="Power Button"\nH: Handlers=kbd event2 \n'
    )

    assert find_power_button_event_names(device_list) == ["event1", "event2"]


@pytest.mark.parametrize("event_type, code, value, pressed", [
    (1, 116, 1, True),
    (1, 116, 0, False),
    (1, 28, 1, False),
    (0, 116, 1, False),
])
def test_only_a_power_key_press_counts(event_type, code, value, pressed):
    event_bytes = struct.pack(INPUT_EVENT_FORMAT, 7, 500000, event_type, code, value)

    assert read_power_key_press_times(event_bytes) == ([7.5] if pressed else [])


def test_the_page_and_the_live_picture_are_served(page):
    page_url, _, _ = page

    assert b"Done" in urllib.request.urlopen(page_url + "/").read()
    with urllib.request.urlopen(page_url + "/live") as live_picture:
        assert live_picture.headers["Content-Type"].startswith("multipart/x-mixed-replace")
        assert live_picture.read() == PICTURE_BYTES


def test_the_page_is_served_at_the_address_on_the_cabinet_label(page):
    page_url, _, _ = page

    assert b"Done" in urllib.request.urlopen(page_url + "/camera/calibrate").read()


def test_done_finishes_the_viewing(page):
    page_url, _, finished = page

    urllib.request.urlopen(urllib.request.Request(page_url + "/done", method="POST")).read()

    assert finished.wait(2)


def test_a_closed_window_serves_nothing(page):
    page_url, window, _ = page
    window.close_window()

    with pytest.raises(urllib.error.HTTPError) as refusal:
        urllib.request.urlopen(page_url + "/live")

    assert refusal.value.code == 503


def test_viewing_turns_wifi_on_and_done_turns_it_off():
    wifi = RecordingWifi()
    window = ViewWindow()
    controller = OnsiteViewController(wifi, window, listen_address=("127.0.0.1", 0))

    controller.start_viewing()
    controller.stop_viewing_if_window_closed()
    assert wifi.calls == ["on"]
    window.close_window()
    controller.stop_viewing_if_window_closed()

    assert wifi.calls == ["on", "off"]


def test_a_second_press_keeps_wifi_on_without_switching_again():
    wifi = RecordingWifi()
    controller = OnsiteViewController(wifi, ViewWindow(), listen_address=("127.0.0.1", 0))

    controller.start_viewing()
    controller.start_viewing()
    controller.stop_viewing()

    assert wifi.calls == ["on", "off"]


def test_wifi_that_does_not_come_on_leaves_the_window_closed():
    window = ViewWindow()
    controller = OnsiteViewController(RecordingWifi(turns_on=False), window)

    controller.start_viewing()

    assert not window.window_is_open()


def test_a_page_that_cannot_be_served_turns_wifi_off_again():
    wifi = RecordingWifi()

    def refuse_to_serve(*arguments):
        raise OSError("address not available")

    OnsiteViewController(wifi, ViewWindow(), create_page_server=refuse_to_serve).start_viewing()

    assert wifi.calls == ["on", "off"]


def test_wifi_that_does_not_come_on_is_also_turned_off():
    wifi = RecordingWifi(turns_on=False)

    OnsiteViewController(wifi, ViewWindow()).start_viewing()

    assert wifi.calls == ["on", "off"]


def test_wifi_that_stays_on_is_turned_off_again():
    wifi = RecordingWifi()
    controller = OnsiteViewController(wifi, ViewWindow(), listen_address=("127.0.0.1", 0))
    wifi.turn_wifi_off = lambda: wifi.calls.append("off") or len(wifi.calls) > 2

    controller.start_viewing()
    controller.stop_viewing()
    controller.stop_viewing_if_window_closed()
    controller.stop_viewing_if_window_closed()

    assert wifi.calls == ["on", "off", "off"]


def test_wifi_that_keeps_staying_on_is_retried_once_a_minute():
    wifi = RecordingWifi()
    clock = Clock()
    controller = OnsiteViewController(wifi, ViewWindow(), listen_address=("127.0.0.1", 0), seconds_now=clock)
    wifi.turn_wifi_off = lambda: wifi.calls.append("off") and False

    controller.start_viewing()
    controller.stop_viewing()
    for _ in range(60):
        clock.seconds += 1
        controller.stop_viewing_if_window_closed()
    assert wifi.calls == ["on", "off", "off"]
    clock.seconds += 1
    controller.stop_viewing_if_window_closed()

    assert wifi.calls == ["on", "off", "off", "off"]


def test_stopping_the_service_turns_off_wifi_that_stayed_on():
    wifi = RecordingWifi()
    clock = Clock()
    controller = OnsiteViewController(wifi, ViewWindow(), listen_address=("127.0.0.1", 0), seconds_now=clock)
    wifi.turn_wifi_off = lambda: wifi.calls.append("off") and False

    controller.start_viewing()
    controller.stop_viewing()
    controller.stop_viewing_if_window_closed()
    clock.seconds += 1
    controller.stop_viewing_if_window_closed()
    assert wifi.calls == ["on", "off", "off"]
    stop_event = threading.Event()
    stop_event.set()
    controller.watch_power_button_until(stop_event, [])

    assert wifi.calls == ["on", "off", "off", "off"]


def test_stopping_the_service_leaves_wifi_alone_when_it_is_already_off():
    wifi = RecordingWifi()
    controller = OnsiteViewController(wifi, ViewWindow(), listen_address=("127.0.0.1", 0))
    stop_event = threading.Event()
    stop_event.set()

    controller.watch_power_button_until(stop_event, [])

    assert wifi.calls == []


def test_a_phone_that_stops_reading_is_given_up_on():
    assert PageRequestHandler.timeout == 10


def test_the_status_says_whether_this_viewer_has_the_picture(page):
    page_url, _, _ = page

    urllib.request.urlopen(page_url + "/live?viewer=first").read()

    assert b"true" in urllib.request.urlopen(page_url + "/status?viewer=first").read()
    assert b"false" in urllib.request.urlopen(page_url + "/status?viewer=second").read()


@pytest.mark.parametrize("press_times_seconds, shuts_down", [
    ([10.0, 10.5, 11.0], True),
    ([10.0, 11.5, 13.0], True),
    ([10.0, 12.0, 13.5], False),
    ([10.0, 10.5], False),
    ([10.0, 10.01, 10.5, 10.51], False),
    ([20000.0, 20000.5, 200.0], False),
    ([20000.0, 200.0, 200.5], False),
    ([20000.0, 200.0, 4000.0, 4000.5], False),
])
def test_three_quick_presses_ask_for_shutdown(press_times_seconds, shuts_down):
    counter = PressCounter()

    assert any([counter.record_press(pressed_at) for pressed_at in press_times_seconds]) is shuts_down


def test_one_press_opens_the_view_and_three_shut_the_box_down():
    wifi = RecordingWifi()
    shutdowns = []
    controller = OnsiteViewController(wifi, ViewWindow(), listen_address=("127.0.0.1", 0),
                                      turn_box_off=lambda: shutdowns.append("off"))

    controller.answer_power_button_presses([20.0])
    assert wifi.calls == ["on"] and shutdowns == []
    controller.answer_power_button_presses([20.5, 21.0])
    controller.stop_viewing()

    assert shutdowns == ["off"]


def test_wifi_is_tried_again_after_power_up_without_holding_up_the_button():
    wifi = RecordingWifi(turns_on=False)
    controller = OnsiteViewController(wifi, ViewWindow(), listen_address=("127.0.0.1", 0))
    controller.request_viewing_after_power_up()

    controller.attempt_power_up_viewing(100.0)
    controller.attempt_power_up_viewing(105.0)
    assert wifi.calls.count("on") == 1
    wifi.turns_on = True
    controller.attempt_power_up_viewing(110.0)
    controller.attempt_power_up_viewing(130.0)
    controller.stop_viewing()

    assert wifi.calls.count("on") == 2


def test_a_button_press_that_opens_the_view_ends_the_power_up_retries():
    wifi = RecordingWifi(turns_on=False)
    controller = OnsiteViewController(wifi, ViewWindow(), listen_address=("127.0.0.1", 0))
    controller.request_viewing_after_power_up()
    controller.attempt_power_up_viewing(100.0)

    wifi.turns_on = True
    controller.answer_power_button_presses([101.0])
    controller.stop_viewing()
    controller.attempt_power_up_viewing(110.0)

    assert wifi.calls.count("on") == 2


def test_the_wifi_switch_runs_nmcli_and_reports_failure():
    commands = []

    def run(command, **options):
        commands.append(command)
        return subprocess.CompletedProcess(command, 4 if command[4] == "down" else 0, "", "failed")

    switch = WifiSwitch(run)

    assert switch.turn_wifi_on() is True
    assert switch.turn_wifi_off() is False
    assert commands == [["nmcli", "--wait", "20", "connection", "up", "pravah-onsite"],
                        ["nmcli", "--wait", "20", "connection", "down", "pravah-onsite"]]
