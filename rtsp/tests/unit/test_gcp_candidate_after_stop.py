import threading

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
from streaming.station_state import load_station_state, mark_station_stopped, save_station_state

OLD_CONFIG = {"h_a": 1.0, "gcps": {"src": [[1, 1]]}}
NEW_CONFIG = {"h_a": 2.0, "gcps": {"src": [[2, 2]]}}


@pytest.fixture()
def trial_session(monkeypatch, tmp_path):
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PATH", tmp_path / "gcp_reference.jpg")
    monkeypatch.setattr(streaming_config, "GCP_REFERENCE_PREVIOUS_PATH", tmp_path / "gcp_reference_previous.jpg")
    streaming_config.GCP_REFERENCE_PATH.write_bytes(b"old-reference")
    keep_previous_reference_for_candidate()
    streaming_config.GCP_REFERENCE_PATH.write_bytes(b"new-reference")
    candidate = new_gcp_candidate(OLD_CONFIG)
    stop_event = threading.Event()
    with session_lock:
        session.update({
            "status": "running", "rtsp_url": "rtsp://cam", "batch_duration_s": 60,
            "_pipeline_config": NEW_CONFIG, "_gcp_candidate": candidate, "_stop_event": stop_event,
        })
    save_station_state("rtsp://cam", 60, NEW_CONFIG, running=True, gcp_candidate=candidate)
    return {"candidate_id": candidate["id"], "stop_event": stop_event}


def press_stop_during_the_trial_clip(stop_event):
    with session_lock:
        session["status"] = "stopping"
    stop_event.set()
    mark_station_stopped()


def test_a_confirm_after_stop_keeps_the_box_stopped(clean_state, trial_session):
    press_stop_during_the_trial_clip(trial_session["stop_event"])

    assert confirm_gcp_candidate(trial_session["candidate_id"], trial_session["stop_event"]) is True

    state = load_station_state()
    assert state["running"] is False
    assert state["pipeline_config"] == NEW_CONFIG
    assert state["gcp_candidate"] is None


def test_a_reject_after_stop_keeps_the_box_stopped_and_still_falls_back(clean_state, trial_session):
    press_stop_during_the_trial_clip(trial_session["stop_event"])

    assert reject_gcp_candidate(trial_session["candidate_id"], 4, "no fit", trial_session["stop_event"]) is True

    state = load_station_state()
    assert state["running"] is False
    assert state["pipeline_config"] == OLD_CONFIG
    assert state["gcp_candidate"] is None
    assert streaming_config.GCP_REFERENCE_PATH.read_bytes() == b"old-reference"
    assert [report["status"] for report in results_outbox.list_unreported_results(10)] == ["gcp_rejected"]


def test_a_stop_after_the_confirm_still_ends_stopped(clean_state, trial_session):
    confirm_gcp_candidate(trial_session["candidate_id"], trial_session["stop_event"])

    press_stop_during_the_trial_clip(trial_session["stop_event"])

    assert load_station_state()["running"] is False


def test_a_clip_from_another_session_changes_nothing(clean_state, trial_session):
    other_session_stop_event = threading.Event()

    assert confirm_gcp_candidate(trial_session["candidate_id"], other_session_stop_event) is False
    assert reject_gcp_candidate(trial_session["candidate_id"], 4, "no fit", other_session_stop_event) is False

    with session_lock:
        assert session["_gcp_candidate"]["id"] == trial_session["candidate_id"]
    assert load_station_state()["gcp_candidate"]["id"] == trial_session["candidate_id"]


def test_a_confirm_while_running_still_saves_running(clean_state, trial_session):
    confirm_gcp_candidate(trial_session["candidate_id"], trial_session["stop_event"])

    assert load_station_state()["running"] is True


def test_a_confirm_while_the_recorder_has_given_up_still_saves_running(clean_state, trial_session):
    with session_lock:
        session["status"] = "error"

    confirm_gcp_candidate(trial_session["candidate_id"], trial_session["stop_event"])

    assert load_station_state()["running"] is True


def test_a_reject_while_the_recorder_has_given_up_still_saves_running(clean_state, trial_session):
    with session_lock:
        session["status"] = "error"

    reject_gcp_candidate(trial_session["candidate_id"], 4, "no fit", trial_session["stop_event"])

    state = load_station_state()
    assert state["running"] is True
    assert state["pipeline_config"] == OLD_CONFIG


def test_a_confirm_after_the_session_stopped_saves_stopped(clean_state, trial_session):
    with session_lock:
        session["status"] = "stopped"

    confirm_gcp_candidate(trial_session["candidate_id"], trial_session["stop_event"])

    assert load_station_state()["running"] is False
