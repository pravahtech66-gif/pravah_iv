import json
import threading
from datetime import datetime, timezone

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from pravah_agent.services.clock_sync_monitor import ClockSyncMonitor
from pravah_agent.services.ping_reply_service import PingReplyService
from pravah_agent.services.results_report_service import ResultsReportService

BOX_ID = "6f1c2b1e-3a4d-4f7e-9b2a-1c0d5e6f7a8b"
REQUEST_TOPIC = f"pravah/boxes/{BOX_ID}/ping/request"
REPORT_TOPIC = f"pravah/boxes/{BOX_ID}/results/report"
FIXED_TIME = datetime(2026, 12, 4, 10, 15, 30, 410000, tzinfo=timezone.utc)
CHRONY_TEXT = "System time     : 0.250000000 seconds fast of NTP time\nLeap status     : Normal\n"


class StubLocalAppClient:
    def __init__(self, box_state=None, pending_reports=()):
        self.box_state = box_state
        self.pending_reports = list(pending_reports)

    def read_box_state(self):
        return self.box_state

    def list_unreported_results(self, limit):
        return self.pending_reports


def chrony_monitor():
    runs = []

    def run_command(command):
        runs.append(command)
        return CHRONY_TEXT if command[0] == "chronyc" else None

    monitor = ClockSyncMonitor(run_command)
    monitor.refresh_clock_status()
    runs.clear()
    return monitor, runs


def ping_reply(local_app_client, clock_sync_monitor):
    mqtt_client = FakeIotMqttClient()
    PingReplyService(
        mqtt_client, BOX_ID, current_time=lambda: FIXED_TIME,
        local_app_client=local_app_client, clock_sync_monitor=clock_sync_monitor,
    )
    mqtt_client.deliver_message(REQUEST_TOPIC, '{"requestId":"r-1"}')
    return json.loads(mqtt_client.published_messages[0][1])


def test_the_reply_carries_camera_sensor_and_clock_state():
    box_state = {
        "cameraLive": True, "previewAgeSeconds": 1.2, "sensorFault": True, "sensorFaultSinceEpochSeconds": 1796669777.0,
    }
    monitor, _ = chrony_monitor()

    reply = ping_reply(StubLocalAppClient(box_state), monitor)

    assert reply == {
        "requestId": "r-1", "status": 200, "boxTime": "2026-12-04T10:15:30.410Z",
        **box_state, "clockSynced": True, "clockOffsetSeconds": 0.25,
    }


def test_an_unreachable_local_app_gives_null_state_not_a_missing_reply():
    reply = ping_reply(StubLocalAppClient(None), None)

    assert reply["status"] == 200
    assert reply["cameraLive"] is None
    assert reply["previewAgeSeconds"] is None
    assert reply["sensorFault"] is None
    assert reply["sensorFaultSinceEpochSeconds"] is None
    assert "clockSynced" not in reply


def test_a_box_whose_clock_cannot_be_checked_reports_null_clock_fields():
    monitor = ClockSyncMonitor(lambda command: None)

    reply = ping_reply(None, monitor)

    assert reply["clockSynced"] is None
    assert reply["clockOffsetSeconds"] is None
    assert "cameraLive" not in reply


def test_reporting_the_clock_never_runs_a_command():
    monitor, runs = chrony_monitor()

    monitor.current_clock_report_fields()
    monitor.current_clock_report_fields()

    assert runs == []


def test_before_the_first_check_the_clock_fields_are_null():
    monitor = ClockSyncMonitor(lambda command: CHRONY_TEXT)

    assert monitor.current_clock_report_fields() == {"clockSynced": None, "clockOffsetSeconds": None}


def test_a_hanging_clock_check_does_not_block_reporting_the_clock():
    release_check = threading.Event()
    check_started = threading.Event()

    def hanging_command(command):
        check_started.set()
        release_check.wait(timeout=10)
        return CHRONY_TEXT

    monitor = ClockSyncMonitor(hanging_command)
    refresher = threading.Thread(target=monitor.refresh_clock_status, daemon=True)
    refresher.start()
    assert check_started.wait(timeout=5)

    reported = []
    reporter = threading.Thread(target=lambda: reported.append(monitor.current_clock_report_fields()), daemon=True)
    reporter.start()
    reporter.join(timeout=2)

    release_check.set()
    refresher.join(timeout=5)
    assert reported == [{"clockSynced": None, "clockOffsetSeconds": None}]
    assert monitor.current_clock_report_fields() == {"clockSynced": True, "clockOffsetSeconds": 0.25}


def test_each_reported_result_carries_the_clock_fields():
    mqtt_client = FakeIotMqttClient()
    reports = [{"resultId": "a" * 32, "status": "ok"}, {"resultId": "b" * 32, "status": "timed_out"}]
    monitor, _ = chrony_monitor()
    service = ResultsReportService(
        mqtt_client, BOX_ID, StubLocalAppClient(pending_reports=reports), clock_sync_monitor=monitor
    )

    service.publish_pending_results()

    published = [json.loads(payload) for topic, payload in mqtt_client.published_messages if topic == REPORT_TOPIC]
    assert len(published) == 2
    for report in published:
        assert report["clockSynced"] is True
        assert report["clockOffsetSeconds"] == 0.25
    assert published[0]["resultId"] == "a" * 32


def test_a_result_keeps_the_sensor_fault_flag_the_app_set():
    mqtt_client = FakeIotMqttClient()
    reports = [{"resultId": "a" * 32, "status": "ok", "waterLevelSensorFault": True}]
    monitor, _ = chrony_monitor()
    ResultsReportService(
        mqtt_client, BOX_ID, StubLocalAppClient(pending_reports=reports), clock_sync_monitor=monitor
    ).publish_pending_results()

    assert json.loads(mqtt_client.published_messages[0][1])["waterLevelSensorFault"] is True


def test_results_without_a_clock_monitor_are_published_unchanged():
    mqtt_client = FakeIotMqttClient()
    reports = [{"resultId": "a" * 32, "status": "ok"}]

    ResultsReportService(mqtt_client, BOX_ID, StubLocalAppClient(pending_reports=reports)).publish_pending_results()

    assert json.loads(mqtt_client.published_messages[0][1]) == reports[0]
