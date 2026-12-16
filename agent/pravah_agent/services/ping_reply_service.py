import json
import logging
from concurrent.futures import Future
from datetime import datetime, timezone
from typing import Callable, Optional

from pravah_agent.datamodels.ping_reply_message import PingReplyMessage
from pravah_agent.datamodels.ping_request_message import PingRequestMessage
from pravah_agent.iot.iot_mqtt_client import IotMqttClient
from pravah_agent.services.clock_sync_monitor import ClockSyncMonitor
from pravah_agent.web_clients.local_app_client import LocalAppClient

PING_REPLY_STATUS = 200
UNKNOWN_BOX_STATE = {
    "cameraLive": None,
    "previewAgeSeconds": None,
    "sensorFault": None,
    "sensorFaultSinceEpochSeconds": None,
}

log = logging.getLogger(__name__)


def _current_utc_time() -> datetime:
    return datetime.now(timezone.utc)


class PingReplyService:
    def __init__(
        self,
        mqtt_client: IotMqttClient,
        box_id: str,
        current_time: Callable[[], datetime] = _current_utc_time,
        local_app_client: Optional[LocalAppClient] = None,
        clock_sync_monitor: Optional[ClockSyncMonitor] = None,
        boot_id: Optional[str] = None,
    ):
        self._local_app_client = local_app_client
        self._clock_sync_monitor = clock_sync_monitor
        self._mqtt_client = mqtt_client
        self._current_time = current_time
        self._boot_id = boot_id
        topic_prefix = f"pravah/boxes/{box_id}/ping/"
        self._reply_topic = topic_prefix + "reply"
        mqtt_client.subscribe_to_topic(topic_prefix + "request", self._reply_to_ping)

    def _reply_to_ping(self, topic: str, payload: bytes) -> None:
        request = _read_ping_request(topic, payload)
        if request is None:
            return
        reply = PingReplyMessage(
            request_id=request.request_id,
            status=PING_REPLY_STATUS,
            box_time=_format_box_time(self._current_time()),
            boot_id=self._boot_id,
        )
        reply_body = {
            "requestId": reply.request_id,
            "status": reply.status,
            "boxTime": reply.box_time,
        }
        if reply.boot_id is not None:
            reply_body["bootId"] = reply.boot_id
        if self._local_app_client is not None:
            reply_body.update(self._local_app_client.read_box_state() or UNKNOWN_BOX_STATE)
        if self._clock_sync_monitor is not None:
            reply_body.update(self._clock_sync_monitor.current_clock_report_fields())
        reply_payload = json.dumps(reply_body).encode("utf-8")
        self._mqtt_client.publish_message(self._reply_topic, reply_payload).add_done_callback(
            lambda publish_result: _log_reply_outcome(reply.request_id, publish_result)
        )


def _read_ping_request(topic: str, payload: bytes) -> Optional[PingRequestMessage]:
    try:
        request_body = json.loads(payload)
    except ValueError:
        log.warning("Ignoring ping request on %s: not valid JSON", topic)
        return None
    if not isinstance(request_body, dict):
        log.warning("Ignoring ping request on %s: not a JSON object", topic)
        return None
    request_id = request_body.get("requestId")
    if not isinstance(request_id, str) or not request_id.strip():
        log.warning("Ignoring ping request on %s: no requestId", topic)
        return None
    return PingRequestMessage(request_id=request_id)


def _format_box_time(box_time: datetime) -> str:
    return box_time.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _log_reply_outcome(request_id: str, publish_result: Future) -> None:
    failure = publish_result.exception()
    if failure is None:
        log.info("Answered ping %s", request_id)
    else:
        log.warning("Reply to ping %s was not accepted by AWS IoT Core: %s", request_id, failure)
