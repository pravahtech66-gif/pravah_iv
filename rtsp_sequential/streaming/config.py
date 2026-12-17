import logging
import os
import pathlib
import shutil
import subprocess
import tempfile

os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
    "rtsp_transport;tcp"
    "|timeout;5000000"
    "|stimeout;5000000"
    "|listen_timeout;5000000"
    "|max_delay;60000000"
)

import cv2

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent


def _default_work_directory() -> pathlib.Path:
    shared_memory = pathlib.Path("/dev/shm")
    root = shared_memory if shared_memory.is_dir() else pathlib.Path(tempfile.gettempdir())
    return root / "pravah_work"


WORK_DIR = pathlib.Path(os.environ.get("PRAVAH_WORK_DIR") or _default_work_directory())
os.environ.setdefault("MPLCONFIGDIR", str(WORK_DIR / "matplotlib"))
STATE_DIR = pathlib.Path(os.environ.get("PRAVAH_STATE_DIR") or pathlib.Path.home() / ".pravah")
RESULTS_ROOT = WORK_DIR / "results"
STREAM_TMP = WORK_DIR / "stream_tmp"
RECORDINGS_DIR = WORK_DIR / "recordings"
BUFFER_DIR = RECORDINGS_DIR / "buffer"
PREVIEW_PATH = BUFFER_DIR / "preview.jpg"
QUEUE_DIR = RECORDINGS_DIR / "queue"
GCP_REFERENCE_PATH = STATE_DIR / "gcp_reference.jpg"
SNAPSHOT_DIR = RECORDINGS_DIR / "snapshots"
SNAPSHOT_KEEP_COUNT = 5
SNAPSHOT_MIN_WIDTH_PX = 320
SNAPSHOT_MAX_WIDTH_PX = 8192
SNAPSHOT_SENT_JPEG_QUALITY = 75
GCP_REFERENCE_PREVIOUS_PATH = STATE_DIR / "gcp_reference_previous.jpg"
STATION_STATE_PATH = STATE_DIR / "station_state.json"
RESULTS_OUTBOX_DIR = STATE_DIR / "results_outbox"
RESULTS_OUTBOX_MAX_COUNT = 10000
RESULT_PHOTOS_DIR = STATE_DIR / "result_photos"
RESULT_PHOTOS_MAX_COUNT = 500
DEFAULT_CAMERA_ADDRESS = os.environ.get("PRAVAH_CAMERA_ADDRESS", "").strip()
DEFAULT_BATCH_DURATION_S = 60
REPLACED_CAMERA_MARKER_PATH = STATE_DIR / "replaced_camera_unproven"
ARROW_PHOTO_INTERVAL_PATH = STATE_DIR / "arrow_photo_interval.json"
ARROW_PHOTO_SCHEDULE_PATH = STATE_DIR / "arrow_photo_schedule.json"
SENSOR_CONFIG_PATH = BASE_DIR / "sensor_config.json"
DESKTOP = pathlib.Path.home() / "Desktop"
BATCH_COOLDOWN_S = 300

logging.basicConfig(level=logging.INFO)
_log = logging.getLogger("app_stream")

def _patch_ffmpeg_path() -> None:
    try:
        subprocess.run(["ffmpeg", "-version"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True)
        return
    except (FileNotFoundError, subprocess.CalledProcessError):
        pass
    _roots = [
        pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages",
        pathlib.Path(os.environ.get("PROGRAMFILES", "C:/Program Files")),
    ]
    for root in _roots:
        if not root.exists():
            continue
        for exe in root.rglob("ffmpeg.exe"):
            os.environ["PATH"] = str(exe.parent) + os.pathsep + os.environ.get("PATH", "")
            logging.getLogger("app_stream").info(f"ffmpeg found at {exe} — added to PATH")
            return

_patch_ffmpeg_path()


def ensure_dirs() -> None:
    RESULTS_ROOT.mkdir(parents=True, exist_ok=True)
    STREAM_TMP.mkdir(parents=True, exist_ok=True)
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def clear_session_files() -> None:
    for directory in (RESULTS_ROOT, STREAM_TMP, QUEUE_DIR, BUFFER_DIR):
        shutil.rmtree(directory, ignore_errors=True)


def clear_work_directory() -> None:
    shutil.rmtree(WORK_DIR, ignore_errors=True)


def discard_unfinished_state_writes() -> None:
    for unfinished_write in STATE_DIR.rglob("*.tmp"):
        unfinished_write.unlink(missing_ok=True)


def _check_ffmpeg() -> bool:
    try:
        result = subprocess.run(
            ["ffmpeg", "-version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _check_desktop_writable() -> tuple[bool, str]:
    try:
        DESKTOP.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return False, f"cannot create Desktop folder: {e}"
    if not os.access(str(DESKTOP), os.W_OK):
        return False, f"no write permission for {DESKTOP}"
    probe = DESKTOP / f".pravah_write_test_{os.getpid()}.tmp"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except Exception as e:
        return False, f"write test failed: {e}"
    return True, ""


SNAPSHOT_CLIP_COUNT = 1
