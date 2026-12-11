from streaming import config as streaming_config
from streaming.station_state import load_station_state, mark_station_stopped, save_station_state

PIPELINE_CONFIG = {"h_a": 1.2, "gcps": {"src": [[1, 2]]}}


def test_saved_state_is_loaded_back():
    save_station_state("rtsp://camera/stream", 60, PIPELINE_CONFIG, running=True)

    assert load_station_state() == {
        "rtsp_url": "rtsp://camera/stream",
        "batch_duration_s": 60,
        "pipeline_config": PIPELINE_CONFIG,
        "running": True,
        "gcp_candidate": None,
    }


def test_nothing_saved_loads_as_none():
    assert load_station_state() is None


def test_a_corrupt_file_loads_as_none():
    streaming_config.STATION_STATE_PATH.write_text("{not json")

    assert load_station_state() is None


def test_a_file_missing_a_field_loads_as_none():
    streaming_config.STATION_STATE_PATH.write_text('{"rtsp_url": "rtsp://x"}')

    assert load_station_state() is None


def test_saving_again_replaces_the_state():
    save_station_state("rtsp://one", 60, PIPELINE_CONFIG, running=True)
    save_station_state("rtsp://two", 90, {"h_a": 2}, running=True)

    assert load_station_state()["rtsp_url"] == "rtsp://two"
    assert load_station_state()["pipeline_config"] == {"h_a": 2}


def test_marking_stopped_keeps_the_settings_and_clears_running():
    save_station_state("rtsp://camera/stream", 60, PIPELINE_CONFIG, running=True)

    mark_station_stopped()

    state = load_station_state()
    assert state["running"] is False
    assert state["rtsp_url"] == "rtsp://camera/stream"
    assert state["pipeline_config"] == PIPELINE_CONFIG


def test_marking_stopped_with_nothing_saved_does_nothing():
    mark_station_stopped()

    assert load_station_state() is None


def test_no_temporary_file_is_left_behind():
    save_station_state("rtsp://camera/stream", 60, PIPELINE_CONFIG, running=True)

    assert [path.name for path in streaming_config.STATION_STATE_PATH.parent.glob("*.tmp")] == []
