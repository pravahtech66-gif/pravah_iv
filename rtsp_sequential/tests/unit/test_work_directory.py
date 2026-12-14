import os
import pathlib
import subprocess
import sys

import streaming.config as config

RTSP_SEQUENTIAL_DIR = pathlib.Path(__file__).resolve().parents[2]


def _paths_in_fresh_interpreter(environment_changes):
    environment = {key: value for key, value in os.environ.items() if key != "PRAVAH_WORK_DIR"}
    environment.update(environment_changes)
    code = (
        "import streaming.config as c;"
        "print(c.WORK_DIR);print(c.RESULTS_ROOT);print(c.STREAM_TMP);print(c.QUEUE_DIR);"
        "print(c.BUFFER_DIR);print(c.PREVIEW_PATH)"
    )
    output = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                            cwd=RTSP_SEQUENTIAL_DIR, env={**environment, "PYTHONPATH": str(RTSP_SEQUENTIAL_DIR)}).stdout
    return [pathlib.Path(line) for line in output.splitlines()]


def test_every_temporary_location_lives_under_the_configured_work_directory(tmp_path):
    work_dir = tmp_path / "work"
    paths = _paths_in_fresh_interpreter({"PRAVAH_WORK_DIR": str(work_dir)})
    assert paths[0] == work_dir
    assert all(path == work_dir or work_dir in path.parents for path in paths)


def test_calibration_state_lives_under_the_persistent_state_directory_not_the_work_directory(tmp_path):
    code = (
        "import streaming.config as c;"
        "print(c.STATE_DIR);print(c.STATION_STATE_PATH);print(c.GCP_REFERENCE_PATH);"
        "print(c.GCP_REFERENCE_PREVIOUS_PATH);print(c.RESULTS_OUTBOX_DIR)"
    )
    environment = {**os.environ, "PRAVAH_WORK_DIR": str(tmp_path / "work"), "PRAVAH_STATE_DIR": str(tmp_path / "state"),
                   "PYTHONPATH": str(RTSP_SEQUENTIAL_DIR)}
    output = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                            cwd=RTSP_SEQUENTIAL_DIR, env=environment).stdout
    paths = [pathlib.Path(line) for line in output.splitlines()]
    state_dir = tmp_path / "state"
    assert paths[0] == state_dir
    assert all(state_dir in path.parents for path in paths[1:])
    assert not any((tmp_path / "work") in path.parents for path in paths)


def test_without_a_setting_the_work_directory_is_memory_backed_or_the_system_temp_directory():
    work_dir = _paths_in_fresh_interpreter({})[0]
    shared_memory = pathlib.Path("/dev/shm")
    expected_root = shared_memory if shared_memory.is_dir() else pathlib.Path(os.environ.get("TMPDIR", "/tmp"))
    assert work_dir.name == "pravah_work"
    assert work_dir.parent.resolve() == expected_root.resolve() or work_dir.parent.name in ("T", "tmp")


def test_nothing_is_placed_inside_the_application_folder(tmp_path):
    paths = _paths_in_fresh_interpreter({"PRAVAH_WORK_DIR": str(tmp_path / "work")})
    assert all(RTSP_SEQUENTIAL_DIR not in path.parents for path in paths)


def test_clearing_session_files_keeps_the_calibration_reference_photo(tmp_path, monkeypatch):
    results = tmp_path / "results"
    stream_tmp = tmp_path / "stream_tmp"
    queue = tmp_path / "recordings" / "queue"
    buffer = tmp_path / "recordings" / "buffer"
    reference = tmp_path / "recordings" / "gcp_reference.jpg"
    for directory in (results, stream_tmp, queue, buffer):
        directory.mkdir(parents=True)
        (directory / "leftover.bin").write_bytes(b"x")
    reference.write_bytes(b"jpg")
    monkeypatch.setattr(config, "RESULTS_ROOT", results)
    monkeypatch.setattr(config, "STREAM_TMP", stream_tmp)
    monkeypatch.setattr(config, "QUEUE_DIR", queue)
    monkeypatch.setattr(config, "BUFFER_DIR", buffer)
    config.clear_session_files()
    assert not any(directory.exists() for directory in (results, stream_tmp, queue, buffer))
    assert reference.read_bytes() == b"jpg"


def test_clearing_the_work_directory_removes_everything(tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    (work_dir / "recordings").mkdir(parents=True)
    (work_dir / "recordings" / "gcp_reference.jpg").write_bytes(b"jpg")
    monkeypatch.setattr(config, "WORK_DIR", work_dir)
    config.clear_work_directory()
    assert not work_dir.exists()


def test_writes_cut_short_by_a_power_cut_are_removed_without_touching_saved_state(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    (state_dir / "result_photos").mkdir(parents=True)
    (state_dir / "station_state.json").write_text("{}")
    (state_dir / "cut_short.tmp").write_text("x")
    (state_dir / "result_photos" / "cut_short.tmp").write_text("x")
    monkeypatch.setattr(config, "STATE_DIR", state_dir)

    config.discard_unfinished_state_writes()

    assert sorted(path.name for path in state_dir.rglob("*")) == ["result_photos", "station_state.json"]
