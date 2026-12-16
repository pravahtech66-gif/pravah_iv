import select
import subprocess
import threading
import time

LIVE_VIEW_FRAMES_PER_SECOND = 5
LIVE_VIEW_WIDTH_PX = 960
LIVE_VIEW_JPEG_QUALITY_SCALE = 7
LIVE_VIEW_LONGEST_S = 30 * 60
CAMERA_RELEASE_WAIT_S = 1.0
LIVE_VIEW_CHUNK_BYTES = 65536
LIVE_VIEW_LONGEST_SILENCE_S = 10
LIVE_VIEW_MIMETYPE = "multipart/x-mixed-replace; boundary=ffmpeg"

_viewer_lock = threading.Lock()
_open_viewer_count = 0
_started_viewer_count = 0


def live_view_is_open() -> bool:
    with _viewer_lock:
        return _open_viewer_count > 0


def count_started_live_views() -> int:
    with _viewer_lock:
        return _started_viewer_count


def open_live_view() -> None:
    global _open_viewer_count, _started_viewer_count
    with _viewer_lock:
        _open_viewer_count += 1
        _started_viewer_count += 1


def close_live_view() -> None:
    global _open_viewer_count
    with _viewer_lock:
        _open_viewer_count -= 1


def build_live_view_command(rtsp_url: str) -> list:
    return [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp", "-timeout", "10000000",
        "-i", rtsp_url,
        "-map", "0:v:0", "-vf", f"fps={LIVE_VIEW_FRAMES_PER_SECOND},scale={LIVE_VIEW_WIDTH_PX}:-2",
        "-q:v", str(LIVE_VIEW_JPEG_QUALITY_SCALE),
        "-f", "mpjpeg", "pipe:1",
    ]


def stream_live_view(rtsp_url: str):
    open_live_view()
    process = None
    try:
        time.sleep(CAMERA_RELEASE_WAIT_S)
        process = subprocess.Popen(build_live_view_command(rtsp_url),
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        deadline = time.time() + LIVE_VIEW_LONGEST_S
        while time.time() < deadline:
            readable, _, _ = select.select([process.stdout], [], [], LIVE_VIEW_LONGEST_SILENCE_S)
            if not readable:
                return
            chunk = process.stdout.read(LIVE_VIEW_CHUNK_BYTES)
            if not chunk:
                return
            yield chunk
    finally:
        if process is not None:
            process.kill()
            process.wait()
        close_live_view()
