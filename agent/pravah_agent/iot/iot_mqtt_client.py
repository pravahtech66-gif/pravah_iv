from concurrent.futures import Future
from typing import Callable, Protocol

MessageHandler = Callable[[str, bytes], None]


class IotMqttClient(Protocol):
    def publish_message(self, topic: str, payload: bytes) -> Future: ...

    def subscribe_to_topic(self, topic_filter: str, message_handler: MessageHandler) -> None: ...
