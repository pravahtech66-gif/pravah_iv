import fcntl
import os
import pathlib
import struct

INPUT_DEVICE_LIST_PATH = pathlib.Path("/proc/bus/input/devices")
INPUT_EVENT_FORMAT = "llHHi"
INPUT_EVENT_BYTES = struct.calcsize(INPUT_EVENT_FORMAT)
KEY_EVENT_TYPE = 1
POWER_KEY_CODE = 116
KEY_PRESSED_VALUE = 1
SET_EVENT_CLOCK_REQUEST = 0x400445A0
MONOTONIC_CLOCK_ID = 1


def find_power_button_event_names(input_device_list: str) -> list:
    event_names = []
    for device_block in input_device_list.split("\n\n"):
        if 'Name="Power Button"' not in device_block:
            continue
        for line in device_block.splitlines():
            if line.startswith("H: Handlers="):
                event_names += [handler for handler in line.split("=", 1)[1].split()
                                if handler.startswith("event")]
    return event_names


def open_power_button_devices() -> list:
    button_devices = [os.open(f"/dev/input/{event_name}", os.O_RDONLY | os.O_NONBLOCK)
                      for event_name in find_power_button_event_names(INPUT_DEVICE_LIST_PATH.read_text())]
    for button_device in button_devices:
        fcntl.ioctl(button_device, SET_EVENT_CLOCK_REQUEST, struct.pack("i", MONOTONIC_CLOCK_ID))
    return button_devices


def read_power_key_press_times(event_bytes: bytes) -> list:
    whole_bytes = len(event_bytes) - len(event_bytes) % INPUT_EVENT_BYTES
    return [
        seconds + microseconds / 1_000_000
        for seconds, microseconds, event_type, code, value
        in struct.iter_unpack(INPUT_EVENT_FORMAT, event_bytes[:whole_bytes])
        if event_type == KEY_EVENT_TYPE and code == POWER_KEY_CODE and value == KEY_PRESSED_VALUE
    ]
