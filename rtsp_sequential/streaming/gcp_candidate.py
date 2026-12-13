import copy
import os
import shutil
import time
import uuid
from typing import Optional

from streaming import config as streaming_config
from streaming.results_outbox import queue_result_for_report
from streaming.session import session, session_lock
from streaming.station_state import save_station_state

REJECTION_REASON_MAX_LENGTH = 200


def new_gcp_candidate(previous_pipeline_config: dict) -> dict:
    return {"id": uuid.uuid4().hex, "previous_pipeline_config": copy.deepcopy(previous_pipeline_config)}


def keep_previous_reference_for_candidate() -> None:
    reference_path = streaming_config.GCP_REFERENCE_PATH
    if not reference_path.exists():
        return
    shutil.copyfile(reference_path, streaming_config.GCP_REFERENCE_PREVIOUS_PATH)


def confirm_gcp_candidate(candidate_id: Optional[str]) -> bool:
    if candidate_id is None:
        return False
    with session_lock:
        candidate = session.get("_gcp_candidate")
        if not candidate or candidate["id"] != candidate_id:
            return False
        session["_gcp_candidate"] = None
        rtsp_url = session["rtsp_url"]
        batch_duration_s = session["batch_duration_s"]
        pipeline_config = session["_pipeline_config"]
    save_station_state(rtsp_url, batch_duration_s, pipeline_config, running=True)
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
        rtsp_url = session["rtsp_url"]
        batch_duration_s = session["batch_duration_s"]
    _restore_previous_reference()
    save_station_state(rtsp_url, batch_duration_s, previous_pipeline_config, running=True)
    queue_result_for_report(
        {
            "batch": batch_index,
            "ts": time.time(),
            "report_status": "gcp_rejected",
            "fitness_reasons": [failure_text[:REJECTION_REASON_MAX_LENGTH]],
        },
        previous_pipeline_config.get("h_a"),
    )
    return True


def _restore_previous_reference() -> None:
    previous_reference_path = streaming_config.GCP_REFERENCE_PREVIOUS_PATH
    if not previous_reference_path.exists():
        return
    temporary_reference = streaming_config.GCP_REFERENCE_PATH.with_suffix(".tmp")
    shutil.copyfile(previous_reference_path, temporary_reference)
    os.replace(temporary_reference, streaming_config.GCP_REFERENCE_PATH)
