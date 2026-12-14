import datetime
import json
import logging
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from pravah_agent.services.restart_service import RestartService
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


def deliver_and_wait(request_payload, now=JUST_AFTER_SENT, publish_failure=None, **command_answers):
    mqtt_client = FakeIotMqttClient()
    mqtt_client.publish_failure = publish_failure
    system_commands = RecordingSystemCommands(mqtt_client, **command_answers)
    executor = ThreadPoolExecutor(max_workers=1)
    RestartService(mqtt_client, BOX_ID, BoxPowerController(system_commands), executor, lambda: now)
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

    assert mqtt_client.published_messages == []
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
