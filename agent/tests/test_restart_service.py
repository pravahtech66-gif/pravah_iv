import datetime
import json
import logging
import subprocess
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from pravah_agent.services.restart_service import MINIMUM_UPTIME_BEFORE_RESTART_SECONDS, RestartService
from pravah_agent.system.box_power_controller import (
    REBOOT_COMMAND,
    REBOOT_PERMISSION_COMMAND,
    BoxPowerController,
)

BOX_ID = "pravah-test-box-01"
REQUEST_TOPIC = f"pravah/boxes/{BOX_ID}/restart/request"
REPLY_TOPIC = f"pravah/boxes/{BOX_ID}/restart/reply"
JUST_AFTER_SENT = datetime.datetime(2026, 12, 14, 10, 15, 31, tzinfo=datetime.timezone.utc)
RESTART_REQUEST = {"requestId": "4c2a9e10", "sentAt": "2026-12-14T10:15:30.120Z"}


class RecordingSystemCommands:
    def __init__(self, mqtt_client, permission_answer='s "yes"\n', reboot_exit_code=0):
        self.mqtt_client = mqtt_client
        self.permission_answer = permission_answer
        self.reboot_exit_code = reboot_exit_code
        self.commands_run = []
        self.replies_published_before_reboot = None

    def __call__(self, command, **options):
        self.commands_run.append(command)
        if command == REBOOT_PERMISSION_COMMAND:
            return subprocess.CompletedProcess(command, 0, stdout=self.permission_answer, stderr="")
        self.replies_published_before_reboot = len(self.mqtt_client.published_messages)
        return subprocess.CompletedProcess(command, self.reboot_exit_code, stdout="", stderr="refused")


LONG_RUNNING_UPTIME_SECONDS = 3 * 60 * 60


def deliver_and_wait(request_payload, now=JUST_AFTER_SENT, publish_failure=None,
                     uptime_seconds=LONG_RUNNING_UPTIME_SECONDS, package_manager_running=False, **command_answers):
    mqtt_client = FakeIotMqttClient()
    mqtt_client.publish_failure = publish_failure
    system_commands = RecordingSystemCommands(mqtt_client, **command_answers)
    executor = ThreadPoolExecutor(max_workers=1)
    RestartService(mqtt_client, BOX_ID, BoxPowerController(system_commands), executor, lambda: now,
                   lambda: uptime_seconds, lambda: package_manager_running)
    payload_text = request_payload if isinstance(request_payload, str) else json.dumps(request_payload)
    mqtt_client.deliver_message(REQUEST_TOPIC, payload_text)
    executor.shutdown(wait=True)
    return mqtt_client, system_commands


def only_reply(mqtt_client):
    assert len(mqtt_client.published_messages) == 1
    topic, payload = mqtt_client.published_messages[0]
    assert topic == REPLY_TOPIC
    return json.loads(payload)


def test_subscribes_to_the_restart_request_topic_for_its_box_id():
    mqtt_client = FakeIotMqttClient()

    RestartService(mqtt_client, BOX_ID, BoxPowerController())

    assert mqtt_client.subscribed_topic_filters == [REQUEST_TOPIC]


def test_the_box_replies_and_then_reboots():
    mqtt_client, system_commands = deliver_and_wait(RESTART_REQUEST)

    assert only_reply(mqtt_client) == {"requestId": "4c2a9e10", "status": 200, "reason": "restarting"}
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND, REBOOT_COMMAND]
    assert system_commands.replies_published_before_reboot == 1


@pytest.mark.parametrize("permission_answer", ['s "challenge"\n', 's "no"\n', ""])
def test_a_box_that_may_not_reboot_says_so_and_stays_up(permission_answer):
    mqtt_client, system_commands = deliver_and_wait(RESTART_REQUEST, permission_answer=permission_answer)

    assert only_reply(mqtt_client) == {
        "requestId": "4c2a9e10", "status": 503, "reason": "reboot_not_permitted"}
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND]


def test_a_reply_that_cannot_be_sent_does_not_stop_the_reboot():
    _, system_commands = deliver_and_wait(RESTART_REQUEST, publish_failure=RuntimeError("disconnected"))

    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND, REBOOT_COMMAND]


def test_a_refused_reboot_command_is_logged(caplog):
    with caplog.at_level(logging.INFO):
        deliver_and_wait(RESTART_REQUEST, reboot_exit_code=1)

    assert "the box did not accept the reboot command" in caplog.text


def test_an_old_request_does_not_reboot():
    much_later = JUST_AFTER_SENT + datetime.timedelta(minutes=5)

    mqtt_client, system_commands = deliver_and_wait(RESTART_REQUEST, now=much_later)

    assert mqtt_client.published_messages == []
    assert system_commands.commands_run == []


def test_a_request_dated_in_the_future_does_not_reboot():
    much_earlier = JUST_AFTER_SENT - datetime.timedelta(minutes=5)

    mqtt_client, system_commands = deliver_and_wait(RESTART_REQUEST, now=much_earlier)

    assert only_reply(mqtt_client) == {
        "requestId": "4c2a9e10", "status": 425, "reason": "clock_skew", "clockSkewSeconds": 299,
    }
    assert system_commands.commands_run == []


@pytest.mark.parametrize("payload", [
    "not json",
    "[1, 2]",
    '{"sentAt":"2026-12-14T10:15:30.120Z"}',
    '{"requestId":"  ","sentAt":"2026-12-14T10:15:30.120Z"}',
    '{"requestId":"r-1"}',
    '{"requestId":"r-1","sentAt":"yesterday"}',
    '{"requestId":"r-1","sentAt":"2026-12-14T10:15:30"}',
])
def test_a_request_that_cannot_be_dated_or_named_does_not_reboot(payload):
    mqtt_client, system_commands = deliver_and_wait(payload)

    assert mqtt_client.published_messages == []
    assert system_commands.commands_run == []


class HeldReplyMqttClient(FakeIotMqttClient):
    def __init__(self, reply_future):
        super().__init__()
        self.reply_future = reply_future
        self.reply_published = threading.Event()

    def publish_message(self, topic, payload):
        self.published_messages.append((topic, payload))
        self.reply_published.set()
        return self.reply_future


class NeverCompletingFuture(Future):
    def __init__(self):
        super().__init__()
        self.result_timeouts_seconds = []

    def result(self, timeout=None):
        self.result_timeouts_seconds.append(timeout)
        raise FutureTimeoutError()


def test_the_reboot_waits_for_the_reply_to_be_acknowledged():
    reply_future = Future()
    mqtt_client = HeldReplyMqttClient(reply_future)
    reply_done_at_reboot = []
    system_commands = RecordingSystemCommands(mqtt_client)

    def recording_commands(command, **options):
        if command == REBOOT_COMMAND:
            reply_done_at_reboot.append(reply_future.done())
        return system_commands(command, **options)

    executor = ThreadPoolExecutor(max_workers=1)
    RestartService(mqtt_client, BOX_ID, BoxPowerController(recording_commands), executor, lambda: JUST_AFTER_SENT,
                   lambda: LONG_RUNNING_UPTIME_SECONDS, lambda: False)
    mqtt_client.deliver_message(REQUEST_TOPIC, json.dumps(RESTART_REQUEST))

    assert mqtt_client.reply_published.wait(timeout=5)
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND]

    reply_future.set_result(None)
    executor.shutdown(wait=True)

    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND, REBOOT_COMMAND]
    assert reply_done_at_reboot == [True]


def test_a_reply_that_is_never_acknowledged_still_reboots_after_five_seconds():
    reply_future = NeverCompletingFuture()
    mqtt_client = HeldReplyMqttClient(reply_future)
    system_commands = RecordingSystemCommands(mqtt_client)
    executor = ThreadPoolExecutor(max_workers=1)
    RestartService(mqtt_client, BOX_ID, BoxPowerController(system_commands), executor, lambda: JUST_AFTER_SENT,
                   lambda: LONG_RUNNING_UPTIME_SECONDS, lambda: False)

    mqtt_client.deliver_message(REQUEST_TOPIC, json.dumps(RESTART_REQUEST))
    executor.shutdown(wait=True)

    assert reply_future.result_timeouts_seconds == [5]
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND, REBOOT_COMMAND]


def test_two_fresh_requests_are_each_handled():
    mqtt_client = FakeIotMqttClient()
    system_commands = RecordingSystemCommands(mqtt_client)
    executor = ThreadPoolExecutor(max_workers=1)
    RestartService(mqtt_client, BOX_ID, BoxPowerController(system_commands), executor, lambda: JUST_AFTER_SENT,
                   lambda: LONG_RUNNING_UPTIME_SECONDS, lambda: False)
    second_request = {"requestId": "9e7d1b22", "sentAt": "2026-12-14T10:15:30.900Z"}

    mqtt_client.deliver_message(REQUEST_TOPIC, json.dumps(RESTART_REQUEST))
    mqtt_client.deliver_message(REQUEST_TOPIC, json.dumps(second_request))
    executor.shutdown(wait=True)

    assert [json.loads(payload) for _, payload in mqtt_client.published_messages] == [
        {"requestId": "4c2a9e10", "status": 200, "reason": "restarting"},
        {"requestId": "9e7d1b22", "status": 200, "reason": "restarting"},
    ]
    assert system_commands.commands_run == [
        REBOOT_PERMISSION_COMMAND, REBOOT_COMMAND, REBOOT_PERMISSION_COMMAND, REBOOT_COMMAND]


def test_a_box_that_booted_less_than_thirty_minutes_ago_refuses_with_429_and_does_not_reboot():
    mqtt_client, system_commands = deliver_and_wait(
        RESTART_REQUEST, uptime_seconds=MINIMUM_UPTIME_BEFORE_RESTART_SECONDS - 1)

    assert only_reply(mqtt_client) == {"requestId": "4c2a9e10", "status": 429, "reason": "restart_too_soon"}
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND]


def test_a_box_that_booted_exactly_thirty_minutes_ago_restarts():
    mqtt_client, system_commands = deliver_and_wait(
        RESTART_REQUEST, uptime_seconds=MINIMUM_UPTIME_BEFORE_RESTART_SECONDS)

    assert only_reply(mqtt_client)["status"] == 200
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND, REBOOT_COMMAND]


def test_a_box_whose_uptime_cannot_be_read_restarts():
    mqtt_client, system_commands = deliver_and_wait(RESTART_REQUEST, uptime_seconds=None)

    assert only_reply(mqtt_client)["status"] == 200
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND, REBOOT_COMMAND]


def test_a_restart_while_the_package_manager_runs_refuses_with_409_and_does_not_reboot():
    mqtt_client, system_commands = deliver_and_wait(RESTART_REQUEST, package_manager_running=True)

    assert only_reply(mqtt_client) == {
        "requestId": "4c2a9e10", "status": 409, "reason": "package_upgrade_running"}
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND]


def test_a_box_that_may_not_reboot_says_503_even_when_it_booted_less_than_thirty_minutes_ago():
    mqtt_client, system_commands = deliver_and_wait(
        RESTART_REQUEST, uptime_seconds=60, permission_answer='s "no"\n')

    assert only_reply(mqtt_client) == {
        "requestId": "4c2a9e10", "status": 503, "reason": "reboot_not_permitted"}
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND]


def test_a_box_that_may_not_reboot_says_503_even_when_the_package_manager_runs():
    mqtt_client, system_commands = deliver_and_wait(
        RESTART_REQUEST, package_manager_running=True, permission_answer='s "no"\n')

    assert only_reply(mqtt_client) == {
        "requestId": "4c2a9e10", "status": 503, "reason": "reboot_not_permitted"}
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND]


def test_a_box_that_booted_recently_and_runs_the_package_manager_says_429_first():
    mqtt_client, system_commands = deliver_and_wait(
        RESTART_REQUEST, uptime_seconds=60, package_manager_running=True)

    assert only_reply(mqtt_client)["status"] == 429
    assert system_commands.commands_run == [REBOOT_PERMISSION_COMMAND]


def test_a_request_dated_sixteen_seconds_ahead_of_the_box_clock_says_425_clock_skew_and_does_not_reboot():
    mqtt_client, system_commands = deliver_and_wait(
        RESTART_REQUEST, now=JUST_AFTER_SENT - datetime.timedelta(seconds=16.88))

    assert only_reply(mqtt_client) == {
        "requestId": "4c2a9e10", "status": 425, "reason": "clock_skew", "clockSkewSeconds": 16}
    assert system_commands.commands_run == []


def test_a_request_dated_fourteen_seconds_ahead_of_the_box_clock_is_accepted():
    mqtt_client, system_commands = deliver_and_wait(
        RESTART_REQUEST, now=JUST_AFTER_SENT - datetime.timedelta(seconds=14.88))

    assert only_reply(mqtt_client)["status"] == 200
    assert REBOOT_PERMISSION_COMMAND in system_commands.commands_run


def test_a_request_dated_sixteen_seconds_before_the_box_clock_still_gets_no_reply():
    mqtt_client, system_commands = deliver_and_wait(
        RESTART_REQUEST, now=JUST_AFTER_SENT + datetime.timedelta(seconds=15.12))

    assert mqtt_client.published_messages == []
    assert system_commands.commands_run == []
