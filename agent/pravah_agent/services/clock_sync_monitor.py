import logging
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

CLOCK_OFFSET_WARNING_SECONDS = 5
CLOCK_CHECK_INTERVAL_SECONDS = 60 * 60
CLOCK_COMMAND_TIMEOUT_SECONDS = 5
CLOCK_STATUS_REFRESH_SECONDS = 60
CHRONY_TRACKING_COMMAND = ["chronyc", "tracking"]
TIMEDATECTL_SYNC_COMMAND = ["timedatectl", "show", "-p", "NTPSynchronized"]

CHRONY_SYSTEM_TIME_PATTERN = re.compile(r"^System time\s*:\s*([0-9]+(?:\.[0-9]+)?) seconds (fast|slow) of NTP time", re.MULTILINE)
CHRONY_LEAP_STATUS_PATTERN = re.compile(r"^Leap status\s*:\s*(.+?)\s*$", re.MULTILINE)

log = logging.getLogger(__name__)

CommandRunner = Callable[[list], Optional[str]]


@dataclass(frozen=True)
class ClockSyncStatus:
    synced: bool
    offset_seconds: Optional[float]
    source_command: str


def run_clock_command(command: list) -> Optional[str]:
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=CLOCK_COMMAND_TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


def read_clock_sync_status(run_command: CommandRunner = run_clock_command) -> Optional[ClockSyncStatus]:
    chrony_tracking_text = run_command(CHRONY_TRACKING_COMMAND)
    if chrony_tracking_text is not None:
        return _read_chrony_tracking(chrony_tracking_text)
    timedatectl_text = run_command(TIMEDATECTL_SYNC_COMMAND)
    if timedatectl_text is not None:
        return ClockSyncStatus(
            synced="NTPSynchronized=yes" in timedatectl_text, offset_seconds=None, source_command="timedatectl"
        )
    return None


def _read_chrony_tracking(chrony_tracking_text: str) -> ClockSyncStatus:
    offset_seconds = None
    system_time_match = CHRONY_SYSTEM_TIME_PATTERN.search(chrony_tracking_text)
    if system_time_match is not None:
        offset_magnitude_seconds = float(system_time_match.group(1))
        offset_seconds = offset_magnitude_seconds if system_time_match.group(2) == "fast" else -offset_magnitude_seconds
    leap_status_match = CHRONY_LEAP_STATUS_PATTERN.search(chrony_tracking_text)
    synced = leap_status_match is not None and leap_status_match.group(1) != "Not synchronised"
    return ClockSyncStatus(synced=synced, offset_seconds=offset_seconds, source_command="chronyc")


class ClockSyncMonitor:
    def __init__(self, run_command: CommandRunner = run_clock_command):
        self._run_command = run_command
        self._reported_clock_uncheckable = False
        self._latest_status_lock = threading.Lock()
        self._latest_status: Optional[ClockSyncStatus] = None

    def current_clock_report_fields(self) -> dict:
        with self._latest_status_lock:
            status = self._latest_status
        if status is None:
            return {"clockSynced": None, "clockOffsetSeconds": None}
        return {"clockSynced": status.synced, "clockOffsetSeconds": status.offset_seconds}

    def refresh_clock_status(self) -> Optional[ClockSyncStatus]:
        status = read_clock_sync_status(self._run_command)
        with self._latest_status_lock:
            self._latest_status = status
        return status

    def check_clock_sync(self) -> Optional[ClockSyncStatus]:
        status = self.refresh_clock_status()
        if status is None:
            if not self._reported_clock_uncheckable:
                log.warning("The box clock cannot be checked: neither chronyc nor timedatectl answered")
                self._reported_clock_uncheckable = True
            return None
        offset_text = "unknown" if status.offset_seconds is None else f"{status.offset_seconds:+.3f} s"
        if not status.synced:
            log.warning("The box clock is not synced (%s); offset %s", status.source_command, offset_text)
        elif status.offset_seconds is not None and abs(status.offset_seconds) > CLOCK_OFFSET_WARNING_SECONDS:
            log.warning(
                "The box clock is %s off (%s), over the %d s limit", offset_text, status.source_command,
                CLOCK_OFFSET_WARNING_SECONDS,
            )
        else:
            log.info("The box clock is synced (%s); offset %s", status.source_command, offset_text)
        return status

    def start(self) -> None:
        threading.Thread(target=self._check_clock_sync_forever, daemon=True, name="clock-sync-check").start()

    def _check_clock_sync_forever(self) -> None:
        next_logged_check_at = time.monotonic()
        while True:
            try:
                if time.monotonic() >= next_logged_check_at:
                    next_logged_check_at = time.monotonic() + CLOCK_CHECK_INTERVAL_SECONDS
                    self.check_clock_sync()
                else:
                    self.refresh_clock_status()
            except Exception:
                log.exception("The box clock check failed; trying again in %d s", CLOCK_STATUS_REFRESH_SECONDS)
            time.sleep(CLOCK_STATUS_REFRESH_SECONDS)
