import logging
import os
import select
import threading
import time
from typing import Callable, Optional

from pravah_onsite_view.box_shutdown import shut_down_box
from pravah_onsite_view.page_server import PageServer
from pravah_onsite_view.power_button import INPUT_EVENT_BYTES, read_power_key_press_times
from pravah_onsite_view.press_counter import PressCounter
from pravah_onsite_view.view_window import ViewWindow
from pravah_onsite_view.wifi_switch import WifiSwitch

WIFI_LISTEN_ADDRESS = ("10.42.0.1", 80)
BUTTON_WAIT_SECONDS = 1.0
EVENTS_PER_READ = 64
POWER_UP_WIFI_ATTEMPTS = 6
POWER_UP_WIFI_RETRY_SECONDS = 10
WIFI_OFF_RETRY_SECONDS = 60

log = logging.getLogger(__name__)


class OnsiteViewController:
    def __init__(
        self,
        wifi_switch: WifiSwitch,
        view_window: ViewWindow,
        create_page_server: Callable = PageServer,
        listen_address: tuple = WIFI_LISTEN_ADDRESS,
        turn_box_off: Callable[[], bool] = shut_down_box,
        seconds_now: Callable[[], float] = time.monotonic,
    ):
        self._wifi_switch = wifi_switch
        self._view_window = view_window
        self._create_page_server = create_page_server
        self._listen_address = listen_address
        self._page_server: Optional[PageServer] = None
        self._wifi_is_left_on = False
        self._turn_box_off = turn_box_off
        self._press_counter = PressCounter()
        self._power_up_attempts_left = 0
        self._next_power_up_attempt_at_seconds = 0.0
        self._seconds_now = seconds_now
        self._next_wifi_off_retry_at_seconds = 0.0

    def request_viewing_after_power_up(self) -> None:
        self._power_up_attempts_left = POWER_UP_WIFI_ATTEMPTS
        self._next_power_up_attempt_at_seconds = 0.0

    def attempt_power_up_viewing(self, seconds_now: float) -> None:
        if not self._power_up_attempts_left or seconds_now < self._next_power_up_attempt_at_seconds:
            return
        if self.start_viewing():
            self._power_up_attempts_left = 0
            return
        self._power_up_attempts_left -= 1
        self._next_power_up_attempt_at_seconds = seconds_now + POWER_UP_WIFI_RETRY_SECONDS

    def start_viewing(self) -> bool:
        self._view_window.open_window()
        if self._page_server is not None:
            return True
        if not self._wifi_switch.turn_wifi_on():
            log.error("The on-site Wi-Fi could not be turned on")
            self._view_window.close_window()
            self.turn_wifi_off_or_remember()
            return False
        try:
            self._page_server = self._create_page_server(
                self._listen_address, self._view_window, self._view_window.close_window)
        except OSError as failure:
            log.error("The camera page could not be served: %s", failure)
            self._view_window.close_window()
            self.turn_wifi_off_or_remember()
            return False
        self._wifi_is_left_on = False
        threading.Thread(target=self._page_server.serve_forever, daemon=True).start()
        log.info("On-site Wi-Fi is on")
        self._power_up_attempts_left = 0
        return True

    def stop_viewing(self) -> None:
        self._view_window.close_window()
        if self._page_server is not None:
            self._page_server.shutdown()
            self._page_server.server_close()
            self._page_server = None
        elif not self._wifi_is_left_on:
            return
        self.turn_wifi_off_or_remember()

    def stop_viewing_if_window_closed(self) -> None:
        if self._page_server is not None and not self._view_window.window_is_open():
            self.stop_viewing()
        elif self._wifi_is_left_on and self._seconds_now() >= self._next_wifi_off_retry_at_seconds:
            self._next_wifi_off_retry_at_seconds = self._seconds_now() + WIFI_OFF_RETRY_SECONDS
            self.turn_wifi_off_or_remember()

    def turn_wifi_off_or_remember(self) -> None:
        self._wifi_is_left_on = not self._wifi_switch.turn_wifi_off()
        if self._wifi_is_left_on:
            log.error("The on-site Wi-Fi could not be turned off; trying again")
        else:
            self._next_wifi_off_retry_at_seconds = 0.0
            log.info("On-site Wi-Fi is off")

    def answer_power_button_presses(self, press_times_seconds: list) -> None:
        shutdown_requests = [self._press_counter.record_press(pressed_at) for pressed_at in press_times_seconds]
        if any(shutdown_requests):
            log.info("The power button was pressed three times: shutting the box down")
            self._turn_box_off()
            return
        log.info("The power button was pressed")
        self.start_viewing()

    def watch_power_button_until(self, stop_event: threading.Event, button_devices: list) -> None:
        while not stop_event.is_set():
            readable, _, _ = select.select(button_devices, [], [], BUTTON_WAIT_SECONDS)
            press_times_seconds = sorted(
                pressed_at_seconds
                for device in readable
                for pressed_at_seconds in read_power_key_press_times(
                    os.read(device, INPUT_EVENT_BYTES * EVENTS_PER_READ)))
            if press_times_seconds:
                self.answer_power_button_presses(press_times_seconds)
            self.attempt_power_up_viewing(time.monotonic())
            self.stop_viewing_if_window_closed()
        self.stop_viewing()
