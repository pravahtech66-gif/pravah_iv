import logging
import threading
from concurrent.futures import Future

import paho.mqtt.client as mqtt
from paho.mqtt.reasoncodes import ReasonCode

from pravah_agent.config.agent_settings import AgentSettings
from pravah_agent.iot.iot_mqtt_client import MessageHandler

IOT_CORE_PORT = 8883
KEEPALIVE_SECONDS = 60
RECONNECT_MIN_DELAY_SECONDS = 1
RECONNECT_MAX_DELAY_SECONDS = 120

log = logging.getLogger(__name__)


class IotCorePublishError(Exception):
    pass


class AwsIotMqttClient:
    def __init__(self, settings: AgentSettings):
        self._settings = settings
        self._subscribed_topic_filters: set[str] = set()
        self._publish_lock = threading.Lock()
        self._pending_publishes: dict[int, Future] = {}
        self._early_publish_results: dict[int, ReasonCode] = {}
        self._abandoned_publish_ids: set[int] = set()
        self._mqtt_client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=settings.box_id,
            protocol=mqtt.MQTTv5,
        )
        self._mqtt_client.enable_logger(log)
        self._mqtt_client.suppress_exceptions = True
        self._mqtt_client.reconnect_delay_set(
            min_delay=RECONNECT_MIN_DELAY_SECONDS,
            max_delay=RECONNECT_MAX_DELAY_SECONDS,
        )
        self._mqtt_client.on_connect = self._handle_connect
        self._mqtt_client.on_connect_fail = self._handle_connect_failure
        self._mqtt_client.on_disconnect = self._handle_disconnect
        self._mqtt_client.on_subscribe = self._handle_subscribe_result
        self._mqtt_client.on_publish = self._handle_publish_result

    def run_forever(self) -> None:
        self._mqtt_client.tls_set(
            certfile=self._settings.certificate_path,
            keyfile=self._settings.private_key_path,
        )
        log.info(
            "Connecting to AWS IoT Core at %s as %s",
            self._settings.iot_endpoint,
            self._settings.box_id,
        )
        self._mqtt_client.connect_async(
            self._settings.iot_endpoint,
            IOT_CORE_PORT,
            keepalive=KEEPALIVE_SECONDS,
            clean_start=True,
        )
        self._mqtt_client.loop_forever(retry_first_connection=True)

    def publish_message(self, topic: str, payload: bytes) -> Future:
        publish_result: Future = Future()
        if not self._mqtt_client.is_connected():
            publish_result.set_exception(IotCorePublishError("Not connected to AWS IoT Core"))
            return publish_result
        message_info = self._mqtt_client.publish(topic, payload, qos=1)
        if message_info.rc != mqtt.MQTT_ERR_SUCCESS:
            publish_result.set_exception(
                IotCorePublishError(f"Publishing failed: {mqtt.error_string(message_info.rc)}")
            )
            return publish_result
        with self._publish_lock:
            early_reason_code = self._early_publish_results.pop(message_info.mid, None)
            if early_reason_code is None:
                self._pending_publishes[message_info.mid] = publish_result
        if early_reason_code is not None:
            _settle_publish_result(publish_result, early_reason_code)
        return publish_result

    def subscribe_to_topic(self, topic_filter: str, message_handler: MessageHandler) -> None:
        self._subscribed_topic_filters.add(topic_filter)
        self._mqtt_client.message_callback_add(
            topic_filter,
            lambda client, userdata, message: message_handler(message.topic, message.payload),
        )
        if self._mqtt_client.is_connected():
            self._send_subscription(topic_filter)

    def _send_subscription(self, topic_filter: str) -> None:
        result, _ = self._mqtt_client.subscribe(topic_filter, qos=1)
        if result != mqtt.MQTT_ERR_SUCCESS:
            log.error("Subscribing to %s failed: %s", topic_filter, mqtt.error_string(result))

    def _handle_connect(self, client, userdata, connect_flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            log.warning("AWS IoT Core refused the connection (%s); retrying", reason_code)
            return
        log.info("Connected to AWS IoT Core")
        for topic_filter in sorted(self._subscribed_topic_filters):
            self._send_subscription(topic_filter)

    def _handle_connect_failure(self, client, userdata) -> None:
        log.warning("Connecting to AWS IoT Core failed; retrying")

    def _handle_disconnect(self, client, userdata, disconnect_flags, reason_code, properties) -> None:
        log.warning("Disconnected from AWS IoT Core (%s); reconnecting", reason_code)
        with self._publish_lock:
            abandoned_publishes = self._pending_publishes
            self._pending_publishes = {}
            self._abandoned_publish_ids.update(abandoned_publishes)
        for publish_result in abandoned_publishes.values():
            publish_result.set_exception(
                IotCorePublishError("Disconnected from AWS IoT Core before it accepted the message")
            )

    def _handle_subscribe_result(self, client, userdata, mid, reason_code_list, properties) -> None:
        refusals = [reason_code for reason_code in reason_code_list if reason_code.is_failure]
        if refusals:
            log.error("AWS IoT Core refused a subscription: %s", ", ".join(map(str, refusals)))

    def _handle_publish_result(self, client, userdata, mid, reason_code, properties) -> None:
        with self._publish_lock:
            if mid in self._abandoned_publish_ids:
                self._abandoned_publish_ids.discard(mid)
                return
            publish_result = self._pending_publishes.pop(mid, None)
            if publish_result is None:
                self._early_publish_results[mid] = reason_code
                return
        _settle_publish_result(publish_result, reason_code)


def _settle_publish_result(publish_result: Future, reason_code: ReasonCode) -> None:
    if reason_code.is_failure:
        publish_result.set_exception(
            IotCorePublishError(f"AWS IoT Core refused the message: {reason_code}")
        )
    else:
        publish_result.set_result(None)
