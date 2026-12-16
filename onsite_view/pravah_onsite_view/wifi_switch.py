import logging
import subprocess
from typing import Callable

WIFI_CONNECTION_NAME = "pravah-onsite"
WIFI_COMMAND_TIMEOUT_SECONDS = 30
NMCLI_WAIT_SECONDS = 20
NMCLI_NOT_ACTIVE_EXIT_CODE = 10

log = logging.getLogger(__name__)


class WifiSwitch:
    def __init__(self, run_command: Callable = subprocess.run):
        self._run_command = run_command

    def turn_wifi_on(self) -> bool:
        return self._change_wifi_connection("up", accepted_exit_codes=(0,))

    def turn_wifi_off(self) -> bool:
        return self._change_wifi_connection("down", accepted_exit_codes=(0, NMCLI_NOT_ACTIVE_EXIT_CODE))

    def _change_wifi_connection(self, direction: str, accepted_exit_codes: tuple) -> bool:
        command = ["nmcli", "--wait", str(NMCLI_WAIT_SECONDS), "connection", direction, WIFI_CONNECTION_NAME]
        try:
            completed = self._run_command(
                command, capture_output=True, text=True, timeout=WIFI_COMMAND_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError) as failure:
            log.warning("nmcli could not be run: %s", failure)
            return False
        if completed.returncode not in accepted_exit_codes:
            log.info("Wi-Fi %s did not succeed: %s", direction, completed.stderr.strip())
            return False
        return True
