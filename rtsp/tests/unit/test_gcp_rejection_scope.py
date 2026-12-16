import pathlib
import re
import threading
import types

import pytest

from streaming import config as streaming_config
from streaming import processor
from streaming import results_outbox
from piv.errors import GcpGeometryError
from streaming.gcp_candidate import is_gcp_geometry_failure, new_gcp_candidate
from streaming.session import session, session_lock
from streaming.station_state import save_station_state

PIPELINE_SOURCE_PATH = pathlib.Path(__file__).resolve().parents[2] / "piv" / "pipeline.py"
OLD_CONFIG = {"h_a": 1.0, "gcps": {"src": [[1, 1]]}}
NEW_CONFIG = {"h_a": 2.0, "gcps": {"src": [[2, 2]]}}


@pytest.mark.parametrize("failure", [
    GcpGeometryError("GCP src/dst length mismatch (5 vs 4)."),
    GcpGeometryError("At least 4 GCP pairs are required."),
    GcpGeometryError("GCP destination points must be 2D or 3D; found 4D."),
    GcpGeometryError("ERROR building CameraConfig: singular matrix"),
    GcpGeometryError("ERROR setting lens position: bad"),
    GcpGeometryError("ERROR setting AOI corners: outside the frame"),
    GcpGeometryError("ERROR in frames.project(): empty"),
])
def test_geometry_failures_reject_the_gcps(failure):
    assert is_gcp_geometry_failure(failure) is True


@pytest.mark.parametrize("failure", [
    RuntimeError("Job cancelled"),
    RuntimeError("Cannot open video: clip.mp4"),
    RuntimeError("Video file not found: clip.mp4"),
    RuntimeError("ERROR opening pyorc Video: broken"),
    RuntimeError("ERROR in video.get_frames(): decode"),
    RuntimeError("ERROR in frames.get_piv(): memory"),
    RuntimeError("No valid velocity vectors survived filtering, so this clip has no measurement."),
    RuntimeError("Not enough valid vectors to estimate flow direction (n=1)"),
    MemoryError("ERROR building CameraConfig"),
    OSError("ERROR building CameraConfig"),
    ValueError("anything"),
])
def test_other_failures_do_not_reject_the_gcps(failure):
    assert is_gcp_geometry_failure(failure) is False


GEOMETRY_FAILURE_MESSAGE_PREFIXES = (
    "GCP src/dst length mismatch",
    "At least 4 GCP pairs are required",
    "GCP destination points must be 2D or 3D",
    "ERROR building CameraConfig",
    "ERROR setting lens position",
    "ERROR setting AOI corners",
    "ERROR in frames.project()",
)


def raise_geometry_error_caused_by(cause):
    try:
        try:
            raise cause
        except Exception:
            raise GcpGeometryError("ERROR in frames.project(): wrapped")
    except GcpGeometryError as failure:
        return failure


@pytest.mark.parametrize("cause", [MemoryError("out of memory"), OSError("disk read failed")])
def test_a_geometry_error_caused_by_memory_or_disk_does_not_reject_the_gcps(cause):
    assert is_gcp_geometry_failure(raise_geometry_error_caused_by(cause)) is False


def test_a_geometry_error_caused_by_a_fit_problem_rejects_the_gcps():
    assert is_gcp_geometry_failure(raise_geometry_error_caused_by(ValueError("singular"))) is True


def test_every_geometry_failure_in_the_pipeline_raises_the_geometry_error():
    pipeline_source = PIPELINE_SOURCE_PATH.read_text()
    for message_prefix in GEOMETRY_FAILURE_MESSAGE_PREFIXES:
        raise_pattern = r"raise GcpGeometryError\(\s*f?\"" + re.escape(message_prefix)
        assert re.search(raise_pattern, pipeline_source), message_prefix


def test_only_geometry_failures_raise_the_geometry_error_in_the_pipeline():
    pipeline_source = PIPELINE_SOURCE_PATH.read_text()

    assert len(re.findall(r"raise GcpGeometryError\(", pipeline_source)) == len(GEOMETRY_FAILURE_MESSAGE_PREFIXES)


@pytest.fixture()
def trial_session(clean_state, monkeypatch, tmp_path):
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PATH", tmp_path / "gcp_reference.jpg")
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PREVIOUS_PATH", tmp_path / "gcp_reference_previous.jpg")
    candidate = new_gcp_candidate(OLD_CONFIG)
    stop_event = threading.Event()
    with session_lock:
        session.update({
            "status": "running", "rtsp_url": "rtsp://cam", "batch_duration_s": 60,
            "_pipeline_config": NEW_CONFIG, "_gcp_candidate": candidate, "_stop_event": stop_event,
            "_output_dir": tmp_path,
        })
    save_station_state("rtsp://cam", 60, NEW_CONFIG, running=True, gcp_candidate=candidate)
    monkeypatch.setattr(processor, "check_clip_integrity", lambda path, duration: types.SimpleNamespace(passed=True))
    monkeypatch.setattr(processor, "_assess_fitness_or_none", lambda path, config: None)
    monkeypatch.setattr(processor, "_cleanup_file", lambda path: None)
    return {"candidate": candidate, "tmp_path": tmp_path}


def run_one_clip_failing_with(monkeypatch, tmp_path, failure):
    def fail_pipeline(config, video_path, job_state, job_id, output_dir):
        raise failure

    monkeypatch.setattr(processor, "run_pipeline", fail_pipeline)
    queued_clips = [(tmp_path / "clip.mp4", 0)]
    with session_lock:
        stop_event = session["_stop_event"]
    batch_ready_event = threading.Event()

    def take_next_clip():
        if queued_clips:
            return queued_clips.pop(0)
        stop_event.set()
        return None

    monkeypatch.setattr(processor, "take_oldest_clip", take_next_clip)
    processor._processor_thread(stop_event, batch_ready_event)


def test_a_geometry_failure_on_the_trial_clip_puts_the_previous_gcps_back(trial_session, monkeypatch):
    run_one_clip_failing_with(monkeypatch, trial_session["tmp_path"], GcpGeometryError("ERROR building CameraConfig: x"))

    with session_lock:
        assert session["_pipeline_config"] == OLD_CONFIG
        assert session["_gcp_candidate"] is None
    assert [report["status"] for report in results_outbox.list_unreported_results(10)] == ["gcp_rejected"]


@pytest.mark.parametrize("failure", [
    RuntimeError("Cannot open video: clip.mp4"),
    RuntimeError("No valid velocity vectors survived filtering, so this clip has no measurement."),
    MemoryError("out of memory"),
])
def test_a_failure_unrelated_to_the_gcps_leaves_the_trial_open(trial_session, monkeypatch, failure):
    run_one_clip_failing_with(monkeypatch, trial_session["tmp_path"], failure)

    with session_lock:
        assert session["_pipeline_config"] == NEW_CONFIG
        assert session["_gcp_candidate"] == trial_session["candidate"]
    assert results_outbox.list_unreported_results(10) == []
