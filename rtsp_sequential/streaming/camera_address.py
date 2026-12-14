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
        if pipeline_config:
            write_file_durably(streaming_config.REPLACED_CAMERA_MARKER_PATH, b"")
        save_station_state(rtsp_url, batch_duration_s, pipeline_config, running=running, gcp_candidate=gcp_candidate)
        if session["status"] == "running":
            session["rtsp_url"] = rtsp_url


def replaced_camera_is_unproven() -> bool:
    return streaming_config.REPLACED_CAMERA_MARKER_PATH.exists()


def mark_camera_proven(measured_camera_address: str) -> None:
    with session_lock:
        if session["rtsp_url"] == measured_camera_address:
            streaming_config.REPLACED_CAMERA_MARKER_PATH.unlink(missing_ok=True)
