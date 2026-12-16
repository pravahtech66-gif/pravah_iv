import logging
import subprocess
from typing import Callable

SHUTDOWN_COMMAND = ["systemctl", "--no-ask-password", "poweroff"]
SHUTDOWN_COMMAND_TIMEOUT_SECONDS = 10

log = logging.getLogger(__name__)


def shut_down_box(run_command: Callable = subprocess.run) -> bool:
    try:
        completed = run_command(
            SHUTDOWN_COMMAND, capture_output=True, text=True, timeout=SHUTDOWN_COMMAND_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as failure:
        log.error("The box could not be shut down: %s", failure)
        return False
    if completed.returncode != 0:
        log.error("The box could not be shut down: %s", completed.stderr.strip())
        return False
    return True
