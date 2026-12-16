import copy
import threading
import time

import pytest

import streaming.clip_queue as clip_queue
import streaming.sequential_cycle as sequential_cycle
from streaming.models.integrity_verdict import IntegrityVerdict
from streaming.session import _SESSION_DEFAULTS, batch_finished_event, session, session_lock

CLIP_SECONDS = 60
PROCESSING_SECONDS = 0.3
WAIT_LIMIT_SECONDS = 10


class Timeline:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def record(self, name):
        with self.lock:
            self.events.append((time.time(), name))

    def names(self):
        with self.lock:
            return [name for _, name in self.events]


@pytest.fixture()
def cycle_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(sequential_cycle, "STREAM_TMP", tmp_path / "stream_tmp")
    monkeypatch.setattr(clip_queue, "QUEUE_DIR", tmp_path / "queue")
    monkeypatch.setattr(sequential_cycle, "FAILED_CAPTURE_BACKOFF_S", 0.05)
    monkeypatch.setattr(sequential_cycle, "PROCESSING_POLL_S", 0.02)
    with session_lock:
        session.clear()
        session.update(copy.deepcopy(_SESSION_DEFAULTS))
        session["status"] = "running"
        session["batch_duration_s"] = CLIP_SECONDS
        session["_batch_ready_event"] = threading.Event()
    batch_finished_event.clear()
    timeline = Timeline()
    stop_event = threading.Event()

    def fake_capture(rtsp_url, duration_s, dest, stop):
        timeline.record("capture_start")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"clip")
        time.sleep(0.05)
        timeline.record("capture_end")
        return True

    monkeypatch.setattr(sequential_cycle, "_capture_clip", fake_capture)
    monkeypatch.setattr(sequential_cycle, "check_clip_integrity",
                        lambda path, duration, run_decode_check=False:
                        IntegrityVerdict(passed=True, metrics={"frames": 1500}))
    yield timeline, stop_event, tmp_path
    stop_event.set()


def _start_cycle(stop_event):
    thread = threading.Thread(target=sequential_cycle._sequential_cycle_thread,
                              args=("rtsp://camera/test", stop_event), daemon=True)
    thread.start()
    return thread


def _start_fake_processor(timeline, stop_event, processing_seconds=PROCESSING_SECONDS):
    def run():
        while not stop_event.is_set():
            queued = clip_queue.take_oldest_clip()
            if queued is None:
                session["_batch_ready_event"].wait(timeout=0.05)
                session["_batch_ready_event"].clear()
                continue
            path, batch_idx = queued
            timeline.record("process_start")
            time.sleep(processing_seconds)
            path.unlink(missing_ok=True)
            timeline.record("process_end")
            batch_finished_event.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def _wait_until(condition, seconds=WAIT_LIMIT_SECONDS):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_nothing_is_captured_while_a_clip_is_being_processed(cycle_environment):
    timeline, stop_event, _ = cycle_environment
    _start_fake_processor(timeline, stop_event)
    cycle = _start_cycle(stop_event)
    assert _wait_until(lambda: timeline.names().count("process_end") >= 3)
    stop_event.set()
    cycle.join(timeout=WAIT_LIMIT_SECONDS)
    names = timeline.names()
    assert names[:6] == ["capture_start", "capture_end", "process_start", "process_end",
                         "capture_start", "capture_end"]
    processing = False
    for name in names:
        if name == "process_start":
            processing = True
        elif name == "process_end":
            processing = False
        elif name == "capture_start":
            assert not processing


def test_next_capture_starts_as_soon_as_processing_ends(cycle_environment):
    timeline, stop_event, _ = cycle_environment
    _start_fake_processor(timeline, stop_event)
    cycle = _start_cycle(stop_event)
    assert _wait_until(lambda: timeline.names().count("capture_start") >= 2)
    stop_event.set()
    cycle.join(timeout=WAIT_LIMIT_SECONDS)
    events = timeline.events
    end_of_processing = next(moment for moment, name in events if name == "process_end")
    second_capture = [moment for moment, name in events if name == "capture_start"][1]
    assert 0 <= second_capture - end_of_processing < 0.5


def test_capture_times_are_handed_to_the_processor(cycle_environment):
    timeline, stop_event, _ = cycle_environment
    cycle = _start_cycle(stop_event)
    assert _wait_until(lambda: clip_queue.take_oldest_clip() is not None)
    stop_event.set()
    cycle.join(timeout=WAIT_LIMIT_SECONDS)
    with session_lock:
        started_at, finished_at = session["_capture_times"][0]
        assert session["batch_index_recording"] == 1
    assert 0 < finished_at - started_at < 5


def test_a_rejected_clip_is_replaced_immediately_without_waiting_for_processing(cycle_environment, monkeypatch):
    timeline, stop_event, _ = cycle_environment
    verdicts = iter([IntegrityVerdict(passed=False, reasons=["stalled"]),
                     IntegrityVerdict(passed=True, metrics={"frames": 1500})])
    monkeypatch.setattr(sequential_cycle, "check_clip_integrity",
                        lambda path, duration, run_decode_check=False: next(verdicts))
    cycle = _start_cycle(stop_event)
    assert _wait_until(lambda: session["batch_index_recording"] == 1)
    stop_event.set()
    cycle.join(timeout=WAIT_LIMIT_SECONDS)
    assert timeline.names()[:4] == ["capture_start", "capture_end", "capture_start", "capture_end"]
    with session_lock:
        assert any("REJECTED" in line for line in session["log"])


def test_a_failed_capture_is_retried_after_a_short_pause(cycle_environment, monkeypatch):
    timeline, stop_event, _ = cycle_environment
    outcomes = iter([False, False, True])

    def flaky_capture(rtsp_url, duration_s, dest, stop):
        timeline.record("capture_start")
        succeeded = next(outcomes)
        if succeeded:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"clip")
        return succeeded

    monkeypatch.setattr(sequential_cycle, "_capture_clip", flaky_capture)
    cycle = _start_cycle(stop_event)
    assert _wait_until(lambda: session["batch_index_recording"] == 1)
    stop_event.set()
    cycle.join(timeout=WAIT_LIMIT_SECONDS)
    assert timeline.names().count("capture_start") == 3
    with session_lock:
        assert session["batch_index_recording"] == 1


def test_stopping_ends_the_cycle_while_a_clip_is_still_processing(cycle_environment):
    timeline, stop_event, _ = cycle_environment
    cycle = _start_cycle(stop_event)
    assert _wait_until(lambda: clip_queue.take_oldest_clip() is not None)
    stop_event.set()
    cycle.join(timeout=WAIT_LIMIT_SECONDS)
    assert not cycle.is_alive()
    with session_lock:
        assert session["status"] == "stopped"


def test_capture_command_records_a_little_longer_than_requested_and_copies_the_stream(tmp_path):
    command = sequential_cycle.build_capture_command("rtsp://camera/test", 60, tmp_path / "raw.mkv")
    assert command[command.index("-t") + 1] == str(60 + sequential_cycle.CAPTURE_MARGIN_S)
    assert command[command.index("-c:v") + 1] == "copy"
    assert "-nostdin" in command
    trim = sequential_cycle.build_trim_command(tmp_path / "raw.mkv", 60, tmp_path / "clip.mp4")
    assert trim[trim.index("-t") + 1] == "60"
    assert trim[trim.index("-c") + 1] == "copy"


def test_an_unexpected_error_does_not_end_the_cycle(cycle_environment, monkeypatch):
    timeline, stop_event, _ = cycle_environment
    failures = [ZeroDivisionError()]

    def integrity_check_failing_once(path, duration, run_decode_check=False):
        if failures:
            raise failures.pop()
        return IntegrityVerdict(passed=True, metrics={"frames": 1500})

    monkeypatch.setattr(sequential_cycle, "check_clip_integrity", integrity_check_failing_once)
    cycle = _start_cycle(stop_event)
    assert _wait_until(lambda: session["batch_index_recording"] == 1)
    assert cycle.is_alive()
    stop_event.set()
    cycle.join(timeout=WAIT_LIMIT_SECONDS)


def test_the_camera_password_is_not_written_to_the_log(cycle_environment):
    _, stop_event, _ = cycle_environment
    stop_event.set()

    sequential_cycle._sequential_cycle_thread("rtsp://operator:secretword@camera/test", stop_event)

    with session_lock:
        assert not any("secretword" in line for line in session["log"])
        assert any("operator:***@camera" in line for line in session["log"])


def test_a_cycle_left_over_from_an_earlier_session_does_not_stop_the_new_one(cycle_environment):
    _, stop_event, _ = cycle_environment
    stop_event.set()
    with session_lock:
        session["_stop_event"] = threading.Event()

    sequential_cycle._sequential_cycle_thread("rtsp://camera/test", stop_event)

    with session_lock:
        assert session["status"] == "running"


def test_a_clip_recorded_while_the_camera_was_replaced_is_dropped_and_the_next_uses_the_new_camera(
        cycle_environment, monkeypatch):
    _, stop_event, _ = cycle_environment
    captured_addresses = []
    with session_lock:
        session["rtsp_url"] = "rtsp://old"

    def capture_during_which_the_camera_is_replaced(rtsp_url, duration_s, dest, stop):
        captured_addresses.append(rtsp_url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"clip")
        with session_lock:
            session["rtsp_url"] = "rtsp://new"
            session["_camera_replacement_count"] += 1
        if len(captured_addresses) == 2:
            stop_event.set()
        return True

    enqueued = []
    monkeypatch.setattr(sequential_cycle, "_capture_clip", capture_during_which_the_camera_is_replaced)
    monkeypatch.setattr(sequential_cycle, "enqueue_clip", lambda clip, batch_idx: enqueued.append(batch_idx))

    sequential_cycle._sequential_cycle_thread("rtsp://old", stop_event)

    assert captured_addresses == ["rtsp://old", "rtsp://new"]
    assert enqueued == []


def test_each_clip_carries_the_camera_replacement_count_it_was_recorded_under(cycle_environment, monkeypatch):
    _, stop_event, _ = cycle_environment
    with session_lock:
        session["rtsp_url"] = "rtsp://old"

    def check_during_which_the_camera_is_replaced(path, duration, run_decode_check=False):
        with session_lock:
            session["rtsp_url"] = "rtsp://new"
            session["_camera_replacement_count"] += 1
        return IntegrityVerdict(passed=True, metrics={"frames": 1500})

    monkeypatch.setattr(sequential_cycle, "check_clip_integrity", check_during_which_the_camera_is_replaced)
    monkeypatch.setattr(sequential_cycle, "enqueue_clip", lambda clip, batch_idx: stop_event.set())

    sequential_cycle._sequential_cycle_thread("rtsp://old", stop_event)

    with session_lock:
        assert session["_clip_camera_replacement_counts"] == {0: 0}


def test_a_clip_spanning_a_replacement_with_the_same_address_is_dropped_and_the_next_is_kept(
        cycle_environment, monkeypatch):
    from streaming import camera_address
    _, stop_event, _ = cycle_environment
    with session_lock:
        session["rtsp_url"] = "rtsp://camera/test"
        session["_pipeline_config"] = {"h_a": 0.5}
    captured_addresses = []

    def capture_during_which_the_same_address_is_sent_again(rtsp_url, duration_s, dest, stop):
        captured_addresses.append(rtsp_url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"clip")
        if len(captured_addresses) == 1:
            camera_address.replace_camera_address("rtsp://camera/test")
        return True

    enqueued = []

    def enqueue_and_stop(clip, batch_idx):
        enqueued.append(batch_idx)
        stop_event.set()

    monkeypatch.setattr(sequential_cycle, "_capture_clip", capture_during_which_the_same_address_is_sent_again)
    monkeypatch.setattr(sequential_cycle, "enqueue_clip", enqueue_and_stop)

    sequential_cycle._sequential_cycle_thread("rtsp://camera/test", stop_event)

    assert captured_addresses == ["rtsp://camera/test", "rtsp://camera/test"]
    assert enqueued == [0]
    with session_lock:
        assert session["_clip_camera_replacement_counts"] == {0: 1}
