import logging
import pathlib
import signal
import sys
import threading

from pravah_onsite_view.onsite_view_controller import OnsiteViewController
from pravah_onsite_view.power_button import open_power_button_devices
from pravah_onsite_view.view_window import ViewWindow
from pravah_onsite_view.wifi_switch import WifiSwitch

UPTIME_PATH = pathlib.Path("/proc/uptime")
JUST_POWERED_UP_SECONDS = 5 * 60

log = logging.getLogger("pravah_onsite_view")


def box_has_just_powered_up(uptime_path: pathlib.Path = UPTIME_PATH) -> bool:
    return float(uptime_path.read_text().split()[0]) < JUST_POWERED_UP_SECONDS


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    button_devices = open_power_button_devices()
    if not button_devices:
        log.error("No power button was found")
        sys.exit(1)
    stop_event = threading.Event()
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        signal.signal(stop_signal, lambda *_: stop_event.set())
    controller = OnsiteViewController(WifiSwitch(), ViewWindow())
    controller.turn_wifi_off_or_remember()
    if box_has_just_powered_up():
        controller.request_viewing_after_power_up()
    controller.watch_power_button_until(stop_event, button_devices)


if __name__ == "__main__":
    main()
