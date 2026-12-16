import threading
import time
from typing import Callable

LONGEST_WINDOW_SECONDS = 30 * 60
LONGEST_UNVISITED_SECONDS = 10 * 60


class ViewWindow:
    def __init__(self, seconds_now: Callable[[], float] = time.monotonic):
        self._seconds_now = seconds_now
        self._lock = threading.Lock()
        self._opened_at_seconds = None
        self._last_visit_at_seconds = None

    def open_window(self) -> None:
        with self._lock:
            self._opened_at_seconds = self._seconds_now()
            self._last_visit_at_seconds = self._opened_at_seconds

    def close_window(self) -> None:
        with self._lock:
            self._opened_at_seconds = None

    def record_visit(self) -> None:
        with self._lock:
            self._last_visit_at_seconds = self._seconds_now()

    def window_is_open(self) -> bool:
        with self._lock:
            if self._opened_at_seconds is None:
                return False
            now_seconds = self._seconds_now()
            return (now_seconds - self._opened_at_seconds < LONGEST_WINDOW_SECONDS
                    and now_seconds - self._last_visit_at_seconds < LONGEST_UNVISITED_SECONDS)
