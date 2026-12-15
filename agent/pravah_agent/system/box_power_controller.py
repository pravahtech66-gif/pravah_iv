import logging
import pathlib
import subprocess
from typing import Callable, Optional

REBOOT_PERMISSION_COMMAND = [
    "busctl", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
    "org.freedesktop.login1.Manager", "CanReboot",
]
REBOOT_PERMITTED_ANSWER = 's "yes"'
REBOOT_COMMAND = ["systemctl", "--no-ask-password", "reboot"]
SYSTEM_COMMAND_TIMEOUT_SECONDS = 10
BOOT_ID_PATH = pathlib.Path("/proc/sys/kernel/random/boot_id")
UPTIME_PATH = pathlib.Path("/proc/uptime")

log = logging.getLogger(__name__)


class BoxPowerController:
    def __init__(self, run_command: Callable = subprocess.run):
        self._run_command = run_command

    def can_reboot_box(self) -> bool:
        completed = self._run_system_command(REBOOT_PERMISSION_COMMAND)
        return completed is not None and completed.stdout.strip() == REBOOT_PERMITTED_ANSWER

    def reboot_box(self) -> bool:
        return self._run_system_command(REBOOT_COMMAND) is not None

    def _run_system_command(self, command: list) -> Optional[subprocess.CompletedProcess]:
        try:
            completed = self._run_command(
                command, capture_output=True, text=True, timeout=SYSTEM_COMMAND_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError) as failure:
            log.warning("%s could not be run: %s", command[0], failure)
            return None
        if completed.returncode != 0:
            log.warning("%s failed with exit code %d: %s",
                        command[0], completed.returncode, completed.stderr.strip())
            return None
        return completed


def read_box_boot_id(boot_id_path: pathlib.Path = BOOT_ID_PATH) -> Optional[str]:
    try:
        boot_id = boot_id_path.read_text().strip()
    except (OSError, ValueError):
        return None
    return boot_id or None


def read_box_uptime_seconds(uptime_path: pathlib.Path = UPTIME_PATH) -> Optional[float]:
    try:
        return float(uptime_path.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None
