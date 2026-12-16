import sys
import threading

import pytest

import streaming.live_view as live_view
import streaming.sequential_cycle as sequential_cycle


@pytest.fixture()
def quick_fake_camera(monkeypatch):
    monkeypatch.setattr(live_view, "CAMERA_RELEASE_WAIT_S", 0)
    monkeypatch.setattr(live_view, "build_live_view_command",
                        lambda rtsp_url: [sys.executable, "-c", "print('picture', end='')"])


def test_the_live_view_counts_as_open_only_while_it_streams(quick_fake_camera):
    started_before = live_view.count_started_live_views()
    pictures = live_view.stream_live_view("rtsp://camera/test")
    assert not live_view.live_view_is_open()

    assert next(pictures) == b"picture"
    assert live_view.live_view_is_open()
    pictures.close()

    assert not live_view.live_view_is_open()
    assert live_view.count_started_live_views() == started_before + 1


def test_a_camera_that_goes_quiet_ends_the_view(quick_fake_camera, monkeypatch):
    monkeypatch.setattr(live_view, "LIVE_VIEW_LONGEST_SILENCE_S", 0.2)
    monkeypatch.setattr(live_view, "build_live_view_command",
                        lambda rtsp_url: [sys.executable, "-c", "import time; time.sleep(30)"])

    assert list(live_view.stream_live_view("rtsp://camera/test")) == []
    assert not live_view.live_view_is_open()


def test_an_open_live_view_stops_the_capture_in_progress():
    class RunningProcess:
        returncode = None
        stopped = False

        def poll(self):
            return None

        def terminate(self):
            self.stopped = True

        def wait(self, timeout=None):
            return 0

    process = RunningProcess()
    live_view.open_live_view()
    try:
        captured = sequential_cycle._wait_for_capture(process, float("inf"), threading.Event())
    finally:
        live_view.close_live_view()

    assert captured is False
    assert process.stopped


def test_the_route_refuses_without_a_camera_address(client, clean_state):
    response = client.get("/api/camera/live_view")

    assert response.status_code == 503
