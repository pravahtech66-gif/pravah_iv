import json
from typing import Optional

from streaming import config as streaming_config
from streaming.durable_write import write_file_durably


def save_station_state(
    rtsp_url: str, batch_duration_s: int, pipeline_config: dict, running: bool, gcp_candidate: Optional[dict] = None
) -> None:
    state = {
        "rtsp_url": rtsp_url,
        "batch_duration_s": batch_duration_s,
        "pipeline_config": pipeline_config,
        "running": running,
        "gcp_candidate": gcp_candidate,
    }
    write_file_durably(streaming_config.STATION_STATE_PATH, json.dumps(state, default=str).encode("utf-8"))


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
