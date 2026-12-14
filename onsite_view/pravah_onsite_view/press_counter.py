SHUTDOWN_PRESS_COUNT = 3
SHUTDOWN_PRESSES_WITHIN_SECONDS = 3.0
SAME_PRESS_WITHIN_SECONDS = 0.1


class PressCounter:
    def __init__(self):
        self._recent_press_times_seconds = []

    def record_press(self, pressed_at_seconds: float) -> bool:
        if (self._recent_press_times_seconds
                and abs(pressed_at_seconds - self._recent_press_times_seconds[-1]) < SAME_PRESS_WITHIN_SECONDS):
            return False
        self._recent_press_times_seconds = [
            earlier for earlier in self._recent_press_times_seconds
            if 0 <= pressed_at_seconds - earlier <= SHUTDOWN_PRESSES_WITHIN_SECONDS
        ] + [pressed_at_seconds]
        if len(self._recent_press_times_seconds) < SHUTDOWN_PRESS_COUNT:
            return False
        self._recent_press_times_seconds = []
        return True
