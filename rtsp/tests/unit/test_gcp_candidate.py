import json

import pytest

from streaming import config as streaming_config
from streaming import results_outbox
from streaming.gcp_candidate import (
    confirm_gcp_candidate,
    keep_previous_reference_for_candidate,
    new_gcp_candidate,
    reject_gcp_candidate,
)
from streaming.session import session, session_lock
from streaming.station_state import load_station_state, save_station_state

OLD_CONFIG = {"h_a": 1.0, "gcps": {"src": [[1, 1]]}}
NEW_CONFIG = {"h_a": 2.0, "gcps": {"src": [[2, 2]]}}


@pytest.fixture()
def running_with_candidate(monkeypatch, tmp_path):
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PATH", tmp_path / "gcp_reference.jpg")
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PREVIOUS_PATH", tmp_path / "gcp_reference_previous.jpg")
    streaming_config.GCP_REFERENCE_PATH.write_bytes(b"old-reference")
    keep_previous_reference_for_candidate()
    streaming_config.GCP_REFERENCE_PATH.write_bytes(b"new-reference")
    candidate = new_gcp_candidate(OLD_CONFIG)
    with session_lock:
        session.update({
            "status": "running", "rtsp_url": "rtsp://cam", "batch_duration_s": 60,
            "_pipeline_config": NEW_CONFIG, "_gcp_candidate": candidate,
        })
    save_station_state("rtsp://cam", 60, NEW_CONFIG, running=True, gcp_candidate=candidate)
    return candidate


def test_rejecting_puts_the_previous_config_and_reference_back(clean_state, running_with_candidate):
    assert reject_gcp_candidate(running_with_candidate["id"], 4, "calibration did not converge") is True

    with session_lock:
        assert session["_pipeline_config"] == OLD_CONFIG
        assert session["_gcp_candidate"] is None
    assert streaming_config.GCP_REFERENCE_PATH.read_bytes() == b"old-reference"
    state = load_station_state()
    assert state["pipeline_config"] == OLD_CONFIG
    assert state["gcp_candidate"] is None
    assert state["running"] is True


def test_rejecting_queues_a_gcp_rejected_report_with_the_reason(clean_state, running_with_candidate):
    reject_gcp_candidate(running_with_candidate["id"], 4, "calibration did not converge")

    report = results_outbox.list_unreported_results(10)[0]
    assert report["status"] == "gcp_rejected"
    assert report["batch"] == 4
    assert report["fitnessReasons"] == ["calibration did not converge"]
    assert report["meanSpeed"] is None
    assert report["waterSurfaceElevation"] == 1.0


def test_a_long_reason_is_cut(clean_state, running_with_candidate):
    reject_gcp_candidate(running_with_candidate["id"], 4, "x" * 500)

    assert len(results_outbox.list_unreported_results(10)[0]["fitnessReasons"][0]) == 200


def test_confirming_keeps_the_new_config_and_clears_the_candidate(clean_state, running_with_candidate):
    assert confirm_gcp_candidate(running_with_candidate["id"]) is True

    with session_lock:
        assert session["_pipeline_config"] == NEW_CONFIG
        assert session["_gcp_candidate"] is None
    assert load_station_state()["gcp_candidate"] is None
    assert results_outbox.list_unreported_results(10) == []


def test_a_result_from_an_older_candidate_changes_nothing(clean_state, running_with_candidate):
    assert reject_gcp_candidate("0" * 32, 4, "late") is False
    assert confirm_gcp_candidate("0" * 32) is False

    with session_lock:
        assert session["_pipeline_config"] == NEW_CONFIG
        assert session["_gcp_candidate"] == running_with_candidate


def test_no_candidate_id_changes_nothing(clean_state, running_with_candidate):
    assert reject_gcp_candidate(None, 4, "x") is False
    assert confirm_gcp_candidate(None) is False


def test_rejecting_twice_acts_once(clean_state, running_with_candidate):
    assert reject_gcp_candidate(running_with_candidate["id"], 4, "x") is True
    assert reject_gcp_candidate(running_with_candidate["id"], 5, "x") is False
    assert len(results_outbox.list_unreported_results(10)) == 1


def test_a_missing_previous_reference_leaves_the_current_one(clean_state, running_with_candidate):
    streaming_config.GCP_REFERENCE_PREVIOUS_PATH.unlink()

    reject_gcp_candidate(running_with_candidate["id"], 4, "x")

    assert streaming_config.GCP_REFERENCE_PATH.read_bytes() == b"new-reference"


@pytest.mark.parametrize("settle", [
    lambda candidate_id: confirm_gcp_candidate(candidate_id),
    lambda candidate_id: reject_gcp_candidate(candidate_id, 4, "x"),
])
@pytest.mark.parametrize("status", ["stopping", "stopped"])
def test_settling_after_stop_does_not_mark_the_station_running_again(clean_state, running_with_candidate, settle, status):
    with session_lock:
        session["status"] = status

    assert settle(running_with_candidate["id"]) is True

    state = load_station_state()
    assert state["running"] is False
    assert state["gcp_candidate"] is None


def test_a_disk_failure_while_rejecting_does_not_reach_the_processor(clean_state, running_with_candidate, monkeypatch):
    def failing_save(*arguments, **options):
        raise OSError("disk full")

    monkeypatch.setattr("streaming.gcp_candidate.save_station_state", failing_save)

    assert reject_gcp_candidate(running_with_candidate["id"], 4, "x") is True

    with session_lock:
        assert session["_pipeline_config"] == OLD_CONFIG
