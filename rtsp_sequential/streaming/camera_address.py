import threading
from typing import Optional

from streaming import config as streaming_config
from streaming.durable_write import write_file_durably
from streaming.session import session, session_lock
from streaming.station_state import load_station_state, save_station_state

CAMERA_ADDRESS_SCHEMES = ("rtsp://", "rtsps://")
station_change_lock = threading.Lock()


def is_camera_address(value) -> bool:
    return isinstance(value, str) and any(
        value.startswith(scheme) and len(value) > len(scheme) for scheme in CAMERA_ADDRESS_SCHEMES
    )


def load_station_state_or_default() -> Optional[dict]:
    saved_state = load_station_state()
    if saved_state is not None or not streaming_config.DEFAULT_CAMERA_ADDRESS:
        return saved_state
    return {
        "rtsp_url": streaming_config.DEFAULT_CAMERA_ADDRESS,
        "batch_duration_s": streaming_config.DEFAULT_BATCH_DURATION_S,
        "pipeline_config": {},
        "running": False,
        "gcp_candidate": None,
    }


def known_camera_address() -> Optional[str]:
    with session_lock:
        if session["status"] == "running":
            return session["rtsp_url"]
    state = load_station_state_or_default()
    return state["rtsp_url"] if state else None


def replace_camera_address(rtsp_url: str) -> None:
    with station_change_lock, session_lock:
        if session["status"] == "running":
            batch_duration_s = session["batch_duration_s"]
            pipeline_config = session["_pipeline_config"]
            gcp_candidate = session["_gcp_candidate"]
            running = True
        else:
            state = load_station_state_or_default() or {}
            batch_duration_s = state.get("batch_duration_s", streaming_config.DEFAULT_BATCH_DURATION_S)
            pipeline_config = state.get("pipeline_config") or {}
            gcp_candidate = state.get("gcp_candidate")
            running = state.get("running", False)
        marker_path = streaming_config.REPLACED_CAMERA_MARKER_PATH
        marker_was_written = bool(pipeline_config) and not marker_path.exists()
        if pipeline_config:
            write_file_durably(marker_path, b"")
        try:
            save_station_state(rtsp_url, batch_duration_s, pipeline_config, running=running, gcp_candidate=gcp_candidate)
        except Exception:
            if marker_was_written:
                marker_path.unlink(missing_ok=True)
            raise
        session["rtsp_url"] = rtsp_url
        session["_camera_replacement_count"] += 1


def replaced_camera_is_unproven() -> bool:
    return streaming_config.REPLACED_CAMERA_MARKER_PATH.exists()


def clip_is_from_current_camera(clip_camera_replacement_count: int) -> bool:
    with session_lock:
        return session["_camera_replacement_count"] == clip_camera_replacement_count


def mark_camera_proven(clip_camera_replacement_count: int) -> None:
    with session_lock:
        if session["_camera_replacement_count"] == clip_camera_replacement_count:
            streaming_config.REPLACED_CAMERA_MARKER_PATH.unlink(missing_ok=True)
