import json
import os
import pathlib
import threading
from typing import Optional

from streaming import config as streaming_config
from streaming.arrow_photo_interval import load_arrow_photo_interval_minutes
from streaming.durable_write import sync_directory, write_file_durably

ARROW_PHOTO_EARLY_START_MARGIN_SECONDS = 300
CANDIDATE_SUFFIX = ".candidate"

photo_files_lock = threading.Lock()


def _read_schedule() -> dict:
    try:
        stored = json.loads(streaming_config.ARROW_PHOTO_SCHEDULE_PATH.read_text())
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _is_epoch_seconds(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _target_epoch_seconds(schedule: dict, run_started_epoch_seconds: float) -> float:
    interval_seconds = load_arrow_photo_interval_minutes() * 60
    if _is_epoch_seconds(schedule.get("last_photo_finished_epoch_seconds")):
        return schedule["last_photo_finished_epoch_seconds"] + interval_seconds
    if _is_epoch_seconds(schedule.get("first_target_epoch_seconds")):
        return schedule["first_target_epoch_seconds"]
    return (int(run_started_epoch_seconds // interval_seconds) + 1) * interval_seconds


def arrow_photo_is_wanted(run_started_epoch_seconds: float) -> bool:
    with photo_files_lock:
        schedule = _read_schedule()
        target_epoch_seconds = _target_epoch_seconds(schedule, run_started_epoch_seconds)
        if not _is_epoch_seconds(schedule.get("last_photo_finished_epoch_seconds")) and not _is_epoch_seconds(
            schedule.get("first_target_epoch_seconds")
        ):
            schedule["first_target_epoch_seconds"] = target_epoch_seconds
            write_file_durably(streaming_config.ARROW_PHOTO_SCHEDULE_PATH, json.dumps(schedule).encode("utf-8"))
    return run_started_epoch_seconds >= target_epoch_seconds - ARROW_PHOTO_EARLY_START_MARGIN_SECONDS


def run_photo_name(run_started_epoch_seconds: float) -> str:
    return f"run-{int(run_started_epoch_seconds)}.png"


def _held_candidate(schedule: dict) -> Optional[dict]:
    candidate = schedule.get("candidate")
    if (
        isinstance(candidate, dict)
        and isinstance(candidate.get("name"), str)
        and _is_epoch_seconds(candidate.get("finished_epoch_seconds"))
        and (streaming_config.RESULT_PHOTOS_DIR / (candidate["name"] + CANDIDATE_SUFFIX)).exists()
    ):
        return candidate
    return None


def offer_arrow_photo(
    run_started_epoch_seconds: float, run_finished_epoch_seconds: float, source_path: pathlib.Path
) -> Optional[str]:
    photos_dir = streaming_config.RESULT_PHOTOS_DIR
    name = run_photo_name(run_started_epoch_seconds)
    with photo_files_lock:
        schedule = _read_schedule()
        target_epoch_seconds = _target_epoch_seconds(schedule, run_started_epoch_seconds)
        if not _is_epoch_seconds(schedule.get("last_photo_finished_epoch_seconds")):
            schedule["first_target_epoch_seconds"] = target_epoch_seconds
        held = _held_candidate(schedule)
        new_is_closer = held is None or abs(run_finished_epoch_seconds - target_epoch_seconds) < abs(
            held["finished_epoch_seconds"] - target_epoch_seconds
        )
        if new_is_closer:
            photos_dir.mkdir(parents=True, exist_ok=True)
            write_file_durably(photos_dir / (name + CANDIDATE_SUFFIX), source_path.read_bytes())
            best = {"name": name, "finished_epoch_seconds": run_finished_epoch_seconds}
        else:
            best = held
        photo_is_settled = run_finished_epoch_seconds >= target_epoch_seconds
        if photo_is_settled:
            schedule["last_photo_finished_epoch_seconds"] = best["finished_epoch_seconds"]
            schedule.pop("first_target_epoch_seconds", None)
            schedule.pop("candidate", None)
        else:
            schedule["candidate"] = best
        write_file_durably(streaming_config.ARROW_PHOTO_SCHEDULE_PATH, json.dumps(schedule).encode("utf-8"))
        if photo_is_settled:
            os.replace(photos_dir / (best["name"] + CANDIDATE_SUFFIX), photos_dir / best["name"])
            sync_directory(photos_dir)
        kept_candidate_name = schedule.get("candidate", {}).get("name")
        for stale_candidate in photos_dir.glob("*" + CANDIDATE_SUFFIX):
            if stale_candidate.name != (kept_candidate_name or "") + CANDIDATE_SUFFIX:
                stale_candidate.unlink(missing_ok=True)
    return name if new_is_closer else None
