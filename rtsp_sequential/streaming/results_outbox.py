import datetime
import hashlib
import json
import os
import pathlib
import re
import tempfile
import threading
import time
import uuid
from typing import Optional

from streaming import config as streaming_config
from streaming.arrow_photo_interval import load_arrow_photo_interval_minutes

RESULT_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
SLOT_PHOTO_NAME_PATTERN = re.compile(r"([0-9]{1,12})-([0-9]{1,5})\.png")
RESULT_PHOTO_NAME_PATTERN = re.compile(r"[0-9a-f]{32}\.png|[0-9]{1,12}-[0-9]{1,5}\.png")

_photo_files_lock = threading.Lock()


class ResultPhotoChangedError(Exception):
    pass


def queue_result_for_report(
    result: dict, water_surface_elevation: Optional[float], arrow_photo_path: Optional[pathlib.Path] = None
) -> str:
    result_id = uuid.uuid4().hex
    arrow_photo_name = _store_result_photo(result["ts"], arrow_photo_path) if arrow_photo_path is not None else None
    measured_at = datetime.datetime.fromtimestamp(result["ts"], datetime.timezone.utc)
    report = {
        "resultId": result_id,
        "batch": result["batch"],
        "measuredAt": measured_at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "status": result.get("report_status")
        or ("camera_moved" if result.get("fitness_status") == "invalid" else "ok"),
        "meanSpeed": result.get("mean_speed"),
        "medianSpeed": result.get("median_speed"),
        "maxSpeed": result.get("max_speed"),
        "fitnessScore": result.get("fitness_score"),
        "fitnessStatus": result.get("fitness_status"),
        "fitnessReasons": result.get("fitness_reasons"),
        "waterSurfaceElevation": water_surface_elevation,
    }
    if arrow_photo_name is not None:
        report["arrowPhotoName"] = arrow_photo_name
    outbox_dir = streaming_config.RESULTS_OUTBOX_DIR
    outbox_dir.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_name = tempfile.mkstemp(dir=outbox_dir, suffix=".tmp")
    try:
        with os.fdopen(file_descriptor, "w") as temporary_file:
            json.dump(report, temporary_file)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_name, outbox_dir / f"{result_id}.json")
        _sync_directory(outbox_dir)
    except BaseException:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
        raise
    _prune_oldest_results()
    return result_id


def _store_result_photo(measured_at_epoch_seconds: float, source_path: pathlib.Path) -> Optional[str]:
    photos_dir = streaming_config.RESULT_PHOTOS_DIR
    interval_minutes = load_arrow_photo_interval_minutes()
    interval_seconds = interval_minutes * 60
    slot_start_epoch_seconds = int(measured_at_epoch_seconds // interval_seconds) * interval_seconds
    photo_name = f"{slot_start_epoch_seconds}-{interval_minutes}.png"
    try:
        photos_dir.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(dir=photos_dir, suffix=".tmp")
        try:
            with os.fdopen(file_descriptor, "wb") as temporary_file, open(source_path, "rb") as source_file:
                temporary_file.write(source_file.read())
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            with _photo_files_lock:
                os.replace(temporary_name, photos_dir / photo_name)
            _sync_directory(photos_dir)
        except BaseException:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)
            raise
    except OSError:
        return None
    _prune_oldest_photos()
    return photo_name


def list_result_photos(limit: int) -> list:
    now_epoch_seconds = time.time()
    ended_names = []
    for photo_path in _photos_newest_first():
        slot_end_epoch_seconds = _photo_slot_end_epoch_seconds(photo_path)
        if slot_end_epoch_seconds is not None and slot_end_epoch_seconds <= now_epoch_seconds:
            ended_names.append(photo_path.name)
    return ended_names[:limit]


def read_result_photo(photo_name: str) -> Optional[bytes]:
    if not RESULT_PHOTO_NAME_PATTERN.fullmatch(photo_name):
        return None
    try:
        return (streaming_config.RESULT_PHOTOS_DIR / photo_name).read_bytes()
    except OSError:
        return None


def discard_result_photo(photo_name: str, expected_sha256: Optional[str] = None) -> bool:
    if not RESULT_PHOTO_NAME_PATTERN.fullmatch(photo_name):
        return False
    photo_path = streaming_config.RESULT_PHOTOS_DIR / photo_name
    with _photo_files_lock:
        if expected_sha256 is not None:
            try:
                current_sha256 = hashlib.sha256(photo_path.read_bytes()).hexdigest()
            except FileNotFoundError:
                return False
            if current_sha256 != expected_sha256:
                raise ResultPhotoChangedError(photo_name)
        try:
            photo_path.unlink()
        except FileNotFoundError:
            return False
    return True


def _photo_slot_start_epoch_seconds(photo_path: pathlib.Path) -> Optional[float]:
    slot_match = SLOT_PHOTO_NAME_PATTERN.fullmatch(photo_path.name)
    if slot_match is not None:
        return float(slot_match.group(1))
    try:
        return photo_path.stat().st_mtime
    except OSError:
        return None


def _photo_slot_end_epoch_seconds(photo_path: pathlib.Path) -> Optional[float]:
    slot_match = SLOT_PHOTO_NAME_PATTERN.fullmatch(photo_path.name)
    if slot_match is not None:
        slot_start_epoch_seconds = float(slot_match.group(1))
        interval_seconds = int(slot_match.group(2)) * 60
        if slot_start_epoch_seconds > time.time() + interval_seconds:
            return 0.0
        return slot_start_epoch_seconds + interval_seconds
    try:
        return photo_path.stat().st_mtime
    except OSError:
        return None


def _photos_newest_first() -> list:
    photos_dir = streaming_config.RESULT_PHOTOS_DIR
    if not photos_dir.exists():
        return []
    dated_paths = []
    for photo_path in photos_dir.glob("*.png"):
        if not RESULT_PHOTO_NAME_PATTERN.fullmatch(photo_path.name):
            continue
        slot_start_epoch_seconds = _photo_slot_start_epoch_seconds(photo_path)
        if slot_start_epoch_seconds is not None:
            dated_paths.append((slot_start_epoch_seconds, photo_path.name, photo_path))
    return [path for _, _, path in sorted(dated_paths, reverse=True)]


def _prune_oldest_photos() -> None:
    for stale_photo in _photos_newest_first()[streaming_config.RESULT_PHOTOS_MAX_COUNT:]:
        try:
            stale_photo.unlink()
        except OSError:
            continue


def _sync_directory(directory) -> None:
    directory_descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(directory_descriptor)
    finally:
        os.close(directory_descriptor)


def list_unreported_results(limit: int, newest_first: bool = False) -> list:
    reports = []
    report_paths = _oldest_first()
    if newest_first:
        report_paths.reverse()
    for report_path in report_paths:
        if len(reports) >= limit:
            break
        try:
            reports.append(json.loads(report_path.read_text()))
        except (OSError, ValueError):
            continue
    return reports


def acknowledge_result(result_id: str) -> bool:
    if not RESULT_ID_PATTERN.fullmatch(result_id):
        return False
    try:
        (streaming_config.RESULTS_OUTBOX_DIR / f"{result_id}.json").unlink()
    except FileNotFoundError:
        return False
    return True


def _oldest_first() -> list:
    outbox_dir = streaming_config.RESULTS_OUTBOX_DIR
    if not outbox_dir.exists():
        return []
    dated_paths = []
    for report_path in outbox_dir.glob("*.json"):
        try:
            dated_paths.append((report_path.stat().st_mtime, report_path.name, report_path))
        except OSError:
            continue
    return [path for _, _, path in sorted(dated_paths)]


def _prune_oldest_results() -> None:
    reports = _oldest_first()
    for stale_report in reports[: max(0, len(reports) - streaming_config.RESULTS_OUTBOX_MAX_COUNT)]:
        try:
            stale_report.unlink()
        except OSError:
            continue
