from concurrent.futures import Future
from typing import Optional

from pravah_agent.iot.iot_mqtt_client import MessageHandler


class FakeIotMqttClient:
    def __init__(self):
        self.subscribed_topic_filters: list[str] = []
        self.published_messages: list[tuple[str, bytes]] = []
        self.publish_failure: Optional[Exception] = None
        self._message_handler: Optional[MessageHandler] = None

    def publish_message(self, topic: str, payload: bytes) -> Future:
        self.published_messages.append((topic, payload))
        publish_result: Future = Future()
        if self.publish_failure is None:
            publish_result.set_result(None)
        else:
            publish_result.set_exception(self.publish_failure)
        return publish_result

    def subscribe_to_topic(self, topic_filter: str, message_handler: MessageHandler) -> None:
        self.subscribed_topic_filters.append(topic_filter)
        self._message_handler = message_handler

    def deliver_message(self, topic: str, payload: str) -> None:
        self._message_handler(topic, payload.encode("utf-8"))
