import dataclasses
import json
import os
import pathlib
import tempfile
import threading
import time
from typing import Optional

from sensor_reader import read_sensor_once
from streaming import config as streaming_config
from streaming.session import _slog, session, session_lock

SENSOR_READ_INTERVAL_SECONDS = 30 * 60
SENSOR_ENABLED_KEY = "_enabled"

read_clock_epoch_seconds = time.time


@dataclasses.dataclass(frozen=True)
class WaterLevelReading:
    distance_m: float
    read_at_epoch_seconds: float


sensor_read_lock = threading.Lock()
sensor_settings_lock = threading.Lock()
_latest_reading_lock = threading.Lock()
_latest_reading: Optional[WaterLevelReading] = None
_sensor_fault_lock = threading.Lock()
_sensor_fault_since_epoch_seconds: Optional[float] = None


def load_saved_sensor_settings(settings_path: Optional[pathlib.Path] = None) -> dict:
    try:
        saved_settings = json.loads((settings_path or streaming_config.SENSOR_CONFIG_PATH).read_text())
    except (OSError, ValueError):
        return {}
    return saved_settings if isinstance(saved_settings, dict) else {}


def save_sensor_enabled_setting(sensor_enabled: bool, sensor_settings: Optional[dict]) -> None:
    with sensor_settings_lock:
        saved_settings = load_saved_sensor_settings()
        if sensor_enabled and isinstance(sensor_settings, dict):
            saved_settings = dict(sensor_settings)
        saved_settings[SENSOR_ENABLED_KEY] = sensor_enabled
        _write_sensor_settings_atomically(streaming_config.SENSOR_CONFIG_PATH, saved_settings)


def migrate_legacy_sensor_settings(
    settings_path: Optional[pathlib.Path] = None, legacy_settings_path: Optional[pathlib.Path] = None
) -> bool:
    settings_path = settings_path or streaming_config.SENSOR_CONFIG_PATH
    legacy_settings_path = legacy_settings_path or streaming_config.LEGACY_SENSOR_CONFIG_PATH
    with sensor_settings_lock:
        if settings_path.exists() or not legacy_settings_path.exists():
            return False
        legacy_settings = load_saved_sensor_settings(legacy_settings_path)
        try:
            _write_sensor_settings_atomically(settings_path, legacy_settings)
        except OSError as failure:
            _slog(f"Sensor settings not migrated to {settings_path}: {failure}")
            return False
    _slog(f"Sensor settings migrated from {legacy_settings_path} to {settings_path}")
    return True


def save_sensor_settings_keeping_enabled(settings_path: pathlib.Path, posted_settings: dict) -> None:
    with sensor_settings_lock:
        saved_settings = load_saved_sensor_settings(settings_path)
        new_settings = dict(posted_settings)
        if SENSOR_ENABLED_KEY in saved_settings and SENSOR_ENABLED_KEY not in new_settings:
            new_settings[SENSOR_ENABLED_KEY] = saved_settings[SENSOR_ENABLED_KEY]
        _write_sensor_settings_atomically(settings_path, new_settings)


def _write_sensor_settings_atomically(settings_path: pathlib.Path, settings: dict) -> None:
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_name = tempfile.mkstemp(dir=settings_path.parent, suffix=".tmp")
    try:
        with os.fdopen(file_descriptor, "w") as temporary_file:
            json.dump(settings, temporary_file, indent=2)
        os.replace(temporary_name, settings_path)
    except BaseException:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
        raise


def read_water_level_sensor_now() -> Optional[WaterLevelReading]:
    global _latest_reading
    with sensor_read_lock:
        saved_settings = load_saved_sensor_settings()
        if saved_settings.get(SENSOR_ENABLED_KEY) is not True:
            clear_latest_water_level_reading()
            _clear_sensor_fault()
            return None
        sensor_settings = {key: value for key, value in saved_settings.items() if key != SENSOR_ENABLED_KEY}
        try:
            distance_m, _ = read_sensor_once(sensor_settings)
        except Exception as failure:
            _slog(f"Sensor read failed at {_format_epoch_seconds(read_clock_epoch_seconds())}: {failure}")
            _mark_sensor_fault(read_clock_epoch_seconds())
            raise RuntimeError(str(failure) or type(failure).__name__) from failure
        reading = WaterLevelReading(float(distance_m), read_clock_epoch_seconds())
        with _latest_reading_lock:
            _latest_reading = reading
        _clear_sensor_fault()
    with session_lock:
        running_config = session["_pipeline_config"]
    try:
        water_level_text = f"{water_level_from_reading(running_config, reading):.4f} m"
    except (KeyError, IndexError, TypeError):
        water_level_text = "not known (no camera height in the session config)"
    _slog(f"Sensor read at {_format_epoch_seconds(reading.read_at_epoch_seconds)}: "
          f"distance={reading.distance_m:.4f} m, h_a={water_level_text}")
    return reading


def _mark_sensor_fault(fault_began_epoch_seconds: float) -> None:
    global _sensor_fault_since_epoch_seconds
    with _sensor_fault_lock:
        if _sensor_fault_since_epoch_seconds is not None:
            return
        _sensor_fault_since_epoch_seconds = fault_began_epoch_seconds
    _slog(f"Water level sensor fault began at {_format_epoch_seconds(fault_began_epoch_seconds)}; "
          "the last good reading stays in use")


def _clear_sensor_fault() -> None:
    global _sensor_fault_since_epoch_seconds
    with _sensor_fault_lock:
        fault_began_epoch_seconds = _sensor_fault_since_epoch_seconds
        _sensor_fault_since_epoch_seconds = None
    if fault_began_epoch_seconds is not None:
        _slog("Water level sensor fault cleared; reads are working again")


def sensor_fault_since_epoch_seconds() -> Optional[float]:
    with _sensor_fault_lock:
        return _sensor_fault_since_epoch_seconds


def clear_latest_water_level_reading() -> None:
    global _latest_reading
    with _latest_reading_lock:
        _latest_reading = None


def latest_water_level_reading() -> Optional[WaterLevelReading]:
    with _latest_reading_lock:
        return _latest_reading


def water_level_from_reading(config: dict, reading: WaterLevelReading) -> float:
    return config["lens_position"][2] - reading.distance_m


def apply_latest_water_level(config: dict, batch_index: int) -> None:
    reading = latest_water_level_reading()
    if reading is None:
        return
    try:
        config["h_a"] = water_level_from_reading(config, reading)
    except (KeyError, IndexError, TypeError) as failure:
        _slog(f"Batch {batch_index}: sensor reading not used, the config has no camera height ({failure})")
        return
    _slog(f"Batch {batch_index}: h_a={config['h_a']:.4f} m from the sensor reading taken at "
          f"{_format_epoch_seconds(reading.read_at_epoch_seconds)} (distance={reading.distance_m:.4f} m)")


def start_water_level_sensor_reader() -> threading.Event:
    stop_event = threading.Event()
    threading.Thread(
        target=_run_sensor_reader_loop, args=(stop_event,), daemon=True, name="water-level-sensor"
    ).start()
    return stop_event


def _run_sensor_reader_loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            read_water_level_sensor_now()
        except RuntimeError:
            pass
        stop_event.wait(SENSOR_READ_INTERVAL_SECONDS)


def _format_epoch_seconds(epoch_seconds: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch_seconds))
