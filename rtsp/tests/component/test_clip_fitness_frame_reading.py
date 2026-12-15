import shutil
import subprocess

import numpy as np
import pytest

import streaming.clip_fitness as clip_fitness
from streaming.clip_fitness import assess_clip_fitness, _read_frame_pairs, _regular_clip_keyframes, _seeking_saves_decoding

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg/ffprobe not on PATH")

FRAMES_PER_SECOND = 25
CLIP_SECONDS = 24
CENTRE_AOI = [[30, 20], [130, 20], [130, 100], [30, 100]]

ENCODINGS = {
    "closed_gop": ["-g", "10", "-bf", "0"],
    "b_frames": ["-g", "30", "-bf", "3"],
    "open_gop": ["-g", "20", "-bf", "3", "-x264-params", "open-gop=1"],
    "intra_refresh": ["-x264-params", "intra-refresh=1:keyint=25"],
    "all_intra": ["-g", "1"],
    "long_gop": ["-g", "1000", "-bf", "0"],
}


def _make_clip(path, encoding, video_filter=None):
    command = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
               "-i", f"testsrc2=size=160x120:rate={FRAMES_PER_SECOND}", "-t", str(CLIP_SECONDS)]
    if video_filter:
        command += ["-vf", video_filter, "-fps_mode", "passthrough"]
    command += ["-c:v", "libx264", *ENCODINGS[encoding], "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(command, check=True, timeout=120)
    return path


def _pairs_equal(first, second):
    return len(first) == len(second) and all(
        np.array_equal(a_first, b_first) and np.array_equal(a_second, b_second)
        for (a_first, a_second), (b_first, b_second) in zip(first, second))


def _record_calls(monkeypatch, name):
    results = []
    original = getattr(clip_fitness, name)

    def recording(*arguments, **keywords):
        result = original(*arguments, **keywords)
        results.append(result)
        return result

    monkeypatch.setattr(clip_fitness, name, recording)
    return results


@needs_ffmpeg
@pytest.mark.parametrize("encoding", ["closed_gop", "b_frames", "open_gop", "intra_refresh", "all_intra"])
def test_seeking_returns_exactly_the_frames_read_in_sequence(tmp_path, monkeypatch, encoding):
    clip = _make_clip(tmp_path / f"{encoding}.mp4", encoding)
    seeking_calls = _record_calls(monkeypatch, "_grey_frames_by_seeking")
    sequence_calls = _record_calls(monkeypatch, "_grey_frames_in_sequence")
    chosen = _read_frame_pairs(clip)
    monkeypatch.setattr(clip_fitness, "_regular_clip_keyframes", lambda *arguments: None)
    in_sequence = _read_frame_pairs(clip)
    assert chosen and _pairs_equal(chosen, in_sequence)
    if encoding in ("closed_gop", "b_frames", "open_gop", "all_intra"):
        assert len(seeking_calls) == 1 and seeking_calls[0] is not None
        assert len(sequence_calls) == 1


@needs_ffmpeg
def test_fitness_verdict_is_identical_with_and_without_seeking(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "regular.mp4", "closed_gop")
    seeking_calls = _record_calls(monkeypatch, "_grey_frames_by_seeking")
    with_seeking = assess_clip_fitness(clip, {"aoi_corners": CENTRE_AOI}, None)
    assert len(seeking_calls) == 1 and seeking_calls[0] is not None
    monkeypatch.setattr(clip_fitness, "_regular_clip_keyframes", lambda *arguments: None)
    without_seeking = assess_clip_fitness(clip, {"aoi_corners": CENTRE_AOI}, None)
    assert with_seeking == without_seeking


@needs_ffmpeg
def test_clip_with_missing_frames_is_read_in_sequence(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "gap.mp4", "closed_gop",
                      video_filter="select='not(between(n,300,302))'")
    total = clip_fitness._frame_total(clip)
    assert _regular_clip_keyframes(clip, total) is None
    seeking_calls = _record_calls(monkeypatch, "_grey_frames_by_seeking")
    assert _read_frame_pairs(clip)
    assert seeking_calls == []


@needs_ffmpeg
def test_clip_with_distant_keyframes_is_read_in_sequence(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "long_gop.mp4", "long_gop")
    seeking_calls = _record_calls(monkeypatch, "_grey_frames_by_seeking")
    assert _read_frame_pairs(clip)
    assert seeking_calls == []


def test_seeking_pays_off_only_when_keyframes_are_close_to_the_wanted_frames():
    wanted = {0, 10, 150, 160, 300, 310, 450, 460, 590, 600}
    close_keyframes = list(range(0, 601, 25))
    assert _seeking_saves_decoding(close_keyframes, wanted)
    assert not _seeking_saves_decoding([0], wanted)
    assert not _seeking_saves_decoding(list(range(0, 601, 400)), wanted)
