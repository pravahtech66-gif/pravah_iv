from types import SimpleNamespace

import paho.mqtt.client as mqtt
import pytest
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from pravah_agent.config.agent_settings import AgentSettings
from pravah_agent.iot.aws_iot_mqtt_client import AwsIotMqttClient, IotCorePublishError

SETTINGS = AgentSettings(
    box_id="pravah-test-box-01",
    iot_endpoint="example-ats.iot.ap-south-1.amazonaws.com",
    certificate_path="certificate.pem.crt",
    private_key_path="private.pem.key",
)
REQUEST_TOPIC = "pravah/boxes/pravah-test-box-01/ping/request"
ACCEPTED = ReasonCode(PacketTypes.PUBACK, "Success")
NOT_AUTHORIZED = ReasonCode(PacketTypes.PUBACK, "Not authorized")


class RecordingPahoClient:
    def __init__(self, paho_client):
        self.connected = True
        self.next_message_id = 1
        self.subscribed_topic_filters = []
        self.published_topics = []
        paho_client.is_connected = lambda: self.connected
        paho_client.publish = self.publish
        paho_client.subscribe = self.subscribe

    def publish(self, topic, payload, qos):
        self.published_topics.append(topic)
        message_id = self.next_message_id
        self.next_message_id += 1
        return SimpleNamespace(rc=mqtt.MQTT_ERR_SUCCESS, mid=message_id)

    def subscribe(self, topic_filter, qos):
        self.subscribed_topic_filters.append(topic_filter)
        return mqtt.MQTT_ERR_SUCCESS, 1


@pytest.fixture()
def iot_client():
    return AwsIotMqttClient(SETTINGS)


@pytest.fixture()
def paho_client(iot_client):
    return RecordingPahoClient(iot_client._mqtt_client)


def acknowledge(iot_client, message_id, reason_code):
    iot_client._handle_publish_result(None, None, message_id, reason_code, None)


def test_publishing_while_disconnected_fails_at_once_and_sends_nothing(iot_client, paho_client):
    paho_client.connected = False

    publish_result = iot_client.publish_message("t", b"{}")

    assert isinstance(publish_result.exception(timeout=0), IotCorePublishError)
    assert paho_client.published_topics == []


def test_a_publish_completes_only_when_iot_core_accepts_it(iot_client, paho_client):
    publish_result = iot_client.publish_message("t", b"{}")
    assert not publish_result.done()

    acknowledge(iot_client, 1, ACCEPTED)

    assert publish_result.result(timeout=0) is None


def test_a_publish_iot_core_refuses_fails_with_its_reason(iot_client, paho_client):
    publish_result = iot_client.publish_message("t", b"{}")

    acknowledge(iot_client, 1, NOT_AUTHORIZED)

    with pytest.raises(IotCorePublishError, match="Not authorized"):
        publish_result.result(timeout=0)


def test_an_acknowledgement_that_arrives_before_publish_returns_still_settles_it(iot_client, paho_client):
    acknowledge(iot_client, 1, ACCEPTED)

    publish_result = iot_client.publish_message("t", b"{}")

    assert publish_result.result(timeout=0) is None


def test_a_disconnect_fails_unacknowledged_publishes_and_ignores_their_late_acknowledgement(
    iot_client, paho_client
):
    abandoned_result = iot_client.publish_message("t", b"{}")

    iot_client._handle_disconnect(None, None, None, ReasonCode(PacketTypes.DISCONNECT, "Unspecified error"), None)
    acknowledge(iot_client, 1, NOT_AUTHORIZED)
    paho_client.next_message_id = 1
    next_result = iot_client.publish_message("t", b"{}")

    assert isinstance(abandoned_result.exception(timeout=0), IotCorePublishError)
    assert not next_result.done()


def test_subscriptions_are_sent_again_on_every_connection(iot_client, paho_client):
    paho_client.connected = False
    iot_client.subscribe_to_topic(REQUEST_TOPIC, lambda topic, payload: None)
    assert paho_client.subscribed_topic_filters == []

    connected = ReasonCode(PacketTypes.CONNACK, "Success")
    iot_client._handle_connect(None, None, None, connected, None)
    iot_client._handle_connect(None, None, None, connected, None)

    assert paho_client.subscribed_topic_filters == [REQUEST_TOPIC, REQUEST_TOPIC]


def test_a_refused_connection_sends_no_subscription(iot_client, paho_client):
    iot_client.subscribe_to_topic(REQUEST_TOPIC, lambda topic, payload: None)
    paho_client.subscribed_topic_filters.clear()

    refused = ReasonCode(PacketTypes.CONNACK, "Not authorized")
    iot_client._handle_connect(None, None, None, refused, None)

    assert paho_client.subscribed_topic_filters == []


def test_a_received_message_reaches_the_handler_for_its_topic_only(iot_client, paho_client):
    received_messages = []
    iot_client.subscribe_to_topic(
        "pravah/boxes/+/ping/request",
        lambda topic, payload: received_messages.append((topic, payload)),
    )

    for topic in (REQUEST_TOPIC, "pravah/boxes/pravah-test-box-01/other"):
        message = mqtt.MQTTMessage(topic=topic.encode("utf-8"))
        message.payload = b'{"requestId":"r-1"}'
        iot_client._mqtt_client._handle_on_message(message)

    assert received_messages == [(REQUEST_TOPIC, b'{"requestId":"r-1"}')]
