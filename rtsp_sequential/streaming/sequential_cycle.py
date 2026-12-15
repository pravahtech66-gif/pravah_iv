import pathlib
import subprocess
import threading
import time
from typing import Optional

from streaming.clip_integrity import check_clip_integrity
from streaming.clip_manifest import mask_url_password
from streaming.clip_queue import enqueue_clip
from streaming.config import STREAM_TMP
from streaming.live_view import count_started_live_views, live_view_is_open
from streaming.session import batch_finished_event, session, session_lock, session_was_replaced, _slog
from streaming.video_files import _cleanup_file

CAPTURE_MARGIN_S = 5
CAPTURE_POLL_S = 0.25
CAPTURE_GRACE_S = 40
TRIM_TIMEOUT_S = 120
FAILED_CAPTURE_BACKOFF_S = 5
PROCESSING_POLL_S = 0.5
PROCESSING_WAIT_LIMIT_S = 1800
LIVE_VIEW_POLL_S = 0.5


def build_capture_command(rtsp_url: str, duration_s: float, raw_path: pathlib.Path) -> list:
    return [
        "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp", "-timeout", "10000000",
        "-i", rtsp_url,
        "-map", "0:v:0", "-c:v", "copy",
        "-t", str(duration_s + CAPTURE_MARGIN_S),
        "-f", "matroska", str(raw_path),
    ]


def build_trim_command(raw_path: pathlib.Path, duration_s: float, dest: pathlib.Path) -> list:
    return [
        "ffmpeg", "-y", "-nostdin", "-v", "error",
        "-i", str(raw_path), "-c", "copy", "-t", str(duration_s), str(dest),
    ]


def _stop_process(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _wait_for_capture(process: subprocess.Popen, deadline: float, stop_event: threading.Event) -> bool:
    while process.poll() is None:
        if stop_event.is_set() or live_view_is_open() or time.time() > deadline:
            _stop_process(process)
            return False
        time.sleep(CAPTURE_POLL_S)
    return process.returncode == 0


def _capture_clip(rtsp_url: str, duration_s: float, dest: pathlib.Path,
                  stop_event: threading.Event) -> bool:
    STREAM_TMP.mkdir(parents=True, exist_ok=True)
    raw_path = dest.with_suffix(".raw.mkv")
    deadline = time.time() + duration_s + CAPTURE_MARGIN_S + CAPTURE_GRACE_S
    try:
        process = subprocess.Popen(build_capture_command(rtsp_url, duration_s, raw_path),
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not _wait_for_capture(process, deadline, stop_event):
            return False
        result = subprocess.run(build_trim_command(raw_path, duration_s, dest),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=TRIM_TIMEOUT_S)
        return result.returncode == 0 and dest.exists() and dest.stat().st_size > 0
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        _cleanup_file(raw_path)


def _wait_for_processing(stop_event: threading.Event) -> None:
    deadline = time.time() + PROCESSING_WAIT_LIMIT_S
    while not batch_finished_event.is_set() and time.time() < deadline:
        if stop_event.wait(PROCESSING_POLL_S):
            return


def _rejection_reason(captured: bool, verdict) -> Optional[str]:
    if not captured:
        return "no video from camera"
    if not verdict.passed:
        return "; ".join(verdict.reasons)
    return None


def _record_and_hand_over_clip(rtsp_url: str, stop_event: threading.Event) -> bool:
    while live_view_is_open():
        if stop_event.wait(LIVE_VIEW_POLL_S):
            return False
    live_views_before_capture = count_started_live_views()
    with session_lock:
        if session["status"] not in ("running", "stopping"):
            return False
        duration_s = session["batch_duration_s"]
        batch_idx = session["batch_index_recording"]
        rtsp_url = session["rtsp_url"] or rtsp_url
        clip_camera_replacement_count = session["_camera_replacement_count"]

    clip = STREAM_TMP / f"batch_{batch_idx}.mp4"
    capture_started_at = time.time()
    with session_lock:
        session["recording_started_at"] = capture_started_at
    _slog(f"Batch {batch_idx}: recording {duration_s}s")
    captured = _capture_clip(rtsp_url, duration_s, clip, stop_event)
    capture_finished_at = time.time()
    if stop_event.is_set():
        _cleanup_file(clip)
        return False
    if count_started_live_views() != live_views_before_capture:
        _slog(f"Batch {batch_idx}: the live view was opened while recording — clip discarded")
        _cleanup_file(clip)
        return True
    with session_lock:
        camera_was_replaced = session["_camera_replacement_count"] != clip_camera_replacement_count
    if camera_was_replaced:
        _slog(f"Batch {batch_idx}: the camera address changed while recording — clip discarded")
        _cleanup_file(clip)
        return True

    verdict = check_clip_integrity(clip, duration_s, run_decode_check=False) if captured else None
    reason = _rejection_reason(captured, verdict)
    if reason is not None:
        _slog(f"Batch {batch_idx}: REJECTED — {reason}")
        _cleanup_file(clip)
        if not captured:
            stop_event.wait(FAILED_CAPTURE_BACKOFF_S)
        return True

    _slog(f"Batch {batch_idx}: done — {verdict.metrics['frames']} frames")
    with session_lock:
        session["_capture_times"][batch_idx] = (capture_started_at, capture_finished_at)
        session["_clip_camera_replacement_counts"][batch_idx] = clip_camera_replacement_count
        batch_ready_event = session["_batch_ready_event"]
    batch_finished_event.clear()
    enqueue_clip(clip, batch_idx)
    with session_lock:
        session["batch_index_recording"] += 1
    if batch_ready_event is not None:
        batch_ready_event.set()
    _wait_for_processing(stop_event)
    return True


def _sequential_cycle_thread(rtsp_url: str, stop_event: threading.Event) -> None:
    _slog(f"Sequential cycle starting: {mask_url_password(rtsp_url)}")
    while not stop_event.is_set():
        try:
            if not _record_and_hand_over_clip(rtsp_url, stop_event):
                break
        except Exception as failure:
            _slog(f"Capture cycle failed ({type(failure).__name__}) — trying again")
            stop_event.wait(FAILED_CAPTURE_BACKOFF_S)

    if session_was_replaced(stop_event):
        return
    with session_lock:
        if session["status"] not in ("error",):
            session["status"] = "stopped"
