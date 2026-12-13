import datetime
import json
import os
import pathlib
import re
import tempfile
import uuid
from typing import Optional

from streaming import config as streaming_config

RESULT_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
RESULT_PHOTO_NAME_PATTERN = re.compile(r"[0-9a-f]{32}\.png")


def queue_result_for_report(
    result: dict, water_surface_elevation: Optional[float], arrow_photo_path: Optional[pathlib.Path] = None
) -> str:
    result_id = uuid.uuid4().hex
    arrow_photo_name = _store_result_photo(result_id, arrow_photo_path) if arrow_photo_path is not None else None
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


def _store_result_photo(result_id: str, source_path: pathlib.Path) -> Optional[str]:
    photos_dir = streaming_config.RESULT_PHOTOS_DIR
    photo_name = f"{result_id}.png"
    try:
        photos_dir.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(dir=photos_dir, suffix=".tmp")
        try:
            with os.fdopen(file_descriptor, "wb") as temporary_file, open(source_path, "rb") as source_file:
                temporary_file.write(source_file.read())
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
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
    return [photo_path.name for photo_path in _photos_newest_first()[:limit]]


def read_result_photo(photo_name: str) -> Optional[bytes]:
    if not RESULT_PHOTO_NAME_PATTERN.fullmatch(photo_name):
        return None
    try:
        return (streaming_config.RESULT_PHOTOS_DIR / photo_name).read_bytes()
    except OSError:
        return None


def discard_result_photo(photo_name: str) -> bool:
    if not RESULT_PHOTO_NAME_PATTERN.fullmatch(photo_name):
        return False
    try:
        (streaming_config.RESULT_PHOTOS_DIR / photo_name).unlink()
    except FileNotFoundError:
        return False
    return True


def _photos_newest_first() -> list:
    photos_dir = streaming_config.RESULT_PHOTOS_DIR
    if not photos_dir.exists():
        return []
    dated_paths = []
    for photo_path in photos_dir.glob("*.png"):
        try:
            dated_paths.append((photo_path.stat().st_mtime, photo_path.name, photo_path))
        except OSError:
            continue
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
