import os
import pathlib
import subprocess
import tempfile

SINGLE_FRAME_TIMEOUT_S = 4


def build_single_frame_command(rtsp_url: str, destination: pathlib.Path) -> list:
    return [
        "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp", "-timeout", str(SINGLE_FRAME_TIMEOUT_S * 1_000_000),
        "-skip_frame", "nokey", "-analyzeduration", "500000", "-threads", "1",
        "-i", rtsp_url,
        "-map", "0:v:0", "-frames:v", "1", "-q:v", "3",
        "-update", "1", "-f", "image2", str(destination),
    ]


def grab_single_frame(rtsp_url: str, destination: pathlib.Path) -> bool:
    temporary_path = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(dir=destination.parent, suffix=".jpg")
        os.close(file_descriptor)
        temporary_path = pathlib.Path(temporary_name)
        completed = subprocess.run(build_single_frame_command(rtsp_url, temporary_path),
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=SINGLE_FRAME_TIMEOUT_S)
        if completed.returncode != 0 or temporary_path.stat().st_size == 0:
            return False
        os.replace(temporary_path, destination)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
