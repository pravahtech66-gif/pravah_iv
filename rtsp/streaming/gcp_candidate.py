import copy
import time
import uuid
from typing import Optional

from streaming import config as streaming_config
from streaming.durable_write import write_file_durably
from streaming.results_outbox import queue_result_for_report
from streaming.session import session, session_lock, _slog
from streaming.station_state import save_station_state

REJECTION_REASON_MAX_LENGTH = 200


def new_gcp_candidate(previous_pipeline_config: dict) -> dict:
    return {"id": uuid.uuid4().hex, "previous_pipeline_config": copy.deepcopy(previous_pipeline_config)}


def keep_previous_reference_for_candidate() -> None:
    reference_path = streaming_config.GCP_REFERENCE_PATH
    if not reference_path.exists():
        return
    write_file_durably(streaming_config.GCP_REFERENCE_PREVIOUS_PATH, reference_path.read_bytes())


def confirm_gcp_candidate(candidate_id: Optional[str]) -> bool:
    if candidate_id is None:
        return False
    with session_lock:
        candidate = session.get("_gcp_candidate")
        if not candidate or candidate["id"] != candidate_id:
            return False
        session["_gcp_candidate"] = None
        save_station_state(session["rtsp_url"], session["batch_duration_s"], session["_pipeline_config"],
                           running=_session_stays_running())
    return True


def reject_gcp_candidate(candidate_id: Optional[str], batch_index: int, failure_text: str) -> bool:
    if candidate_id is None:
        return False
    with session_lock:
        candidate = session.get("_gcp_candidate")
        if not candidate or candidate["id"] != candidate_id:
            return False
        previous_pipeline_config = candidate["previous_pipeline_config"]
        session["_pipeline_config"] = previous_pipeline_config
        session["_gcp_candidate"] = None
    try:
        _save_restored_gcps(previous_pipeline_config)
        queue_result_for_report(
            {
                "batch": batch_index,
                "ts": time.time(),
                "report_status": "gcp_rejected",
                "fitness_reasons": [failure_text[:REJECTION_REASON_MAX_LENGTH]],
            },
            previous_pipeline_config.get("h_a"),
        )
    except OSError as failure:
        _slog(f"Batch {batch_index}: could not save or report the GCP rejection ({failure})")
    return True


def _save_restored_gcps(previous_pipeline_config: dict) -> None:
    _restore_previous_reference()
    with session_lock:
        save_station_state(session["rtsp_url"], session["batch_duration_s"], previous_pipeline_config,
                           running=_session_stays_running())


def _session_stays_running() -> bool:
    return session["status"] not in ("stopping", "stopped")


def _restore_previous_reference() -> None:
    previous_reference_path = streaming_config.GCP_REFERENCE_PREVIOUS_PATH
    if not previous_reference_path.exists():
        return
    write_file_durably(streaming_config.GCP_REFERENCE_PATH, previous_reference_path.read_bytes())
