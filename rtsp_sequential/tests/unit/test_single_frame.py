import subprocess

from streaming import single_frame

CAMERA_ADDRESS = "rtsp://admin:secret@camera/s1"


def run_that_writes(content, return_code=0):
    def fake_run(command, **options):
        with open(command[-1], "wb") as frame_file:
            frame_file.write(content)
        return subprocess.CompletedProcess(command, return_code)

    return fake_run


def test_a_grabbed_frame_replaces_the_preview_picture(tmp_path, monkeypatch):
    destination = tmp_path / "buffer" / "preview.jpg"
    monkeypatch.setattr(single_frame.subprocess, "run", run_that_writes(b"jpeg"))

    assert single_frame.grab_single_frame(CAMERA_ADDRESS, destination) is True
    assert destination.read_bytes() == b"jpeg"
    assert list(destination.parent.iterdir()) == [destination]


def test_a_failed_or_empty_grab_leaves_the_old_picture_and_no_temporary_file(tmp_path, monkeypatch):
    destination = tmp_path / "preview.jpg"
    destination.write_bytes(b"old")
    for fake_run in (run_that_writes(b"partial", return_code=1), run_that_writes(b"")):
        monkeypatch.setattr(single_frame.subprocess, "run", fake_run)

        assert single_frame.grab_single_frame(CAMERA_ADDRESS, destination) is False

    assert destination.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [destination]


def test_a_camera_that_does_not_answer_in_time_is_a_failed_grab(tmp_path, monkeypatch):
    def timing_out_run(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(single_frame.subprocess, "run", timing_out_run)

    assert single_frame.grab_single_frame(CAMERA_ADDRESS, tmp_path / "preview.jpg") is False
    assert list(tmp_path.iterdir()) == []
