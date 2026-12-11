import json
import os
import tempfile
from typing import Optional

from streaming import config as streaming_config


def save_station_state(
    rtsp_url: str, batch_duration_s: int, pipeline_config: dict, running: bool, gcp_candidate: Optional[dict] = None
) -> None:
    state_path = streaming_config.STATION_STATE_PATH
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state = {
        "rtsp_url": rtsp_url,
        "batch_duration_s": batch_duration_s,
        "pipeline_config": pipeline_config,
        "running": running,
        "gcp_candidate": gcp_candidate,
    }
    file_descriptor, temporary_name = tempfile.mkstemp(dir=state_path.parent, suffix=".tmp")
    try:
        with os.fdopen(file_descriptor, "w") as temporary_file:
            json.dump(state, temporary_file, default=str)
        os.replace(temporary_name, state_path)
    except BaseException:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
        raise


def load_station_state() -> Optional[dict]:
    try:
        state = json.loads(streaming_config.STATION_STATE_PATH.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    if not isinstance(state.get("rtsp_url"), str) or not isinstance(state.get("pipeline_config"), dict):
        return None
    if not isinstance(state.get("batch_duration_s"), int):
        return None
    return state


def mark_station_stopped() -> None:
    state = load_station_state()
    if state is None or not state.get("running"):
        return
    save_station_state(
        state["rtsp_url"], state["batch_duration_s"], state["pipeline_config"], running=False,
        gcp_candidate=state.get("gcp_candidate"),
    )
