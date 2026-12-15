import datetime
import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, Optional

from pravah_agent.datamodels.camera_replace_request_message import CameraReplaceRequestMessage
from pravah_agent.iot.iot_mqtt_client import IotMqttClient
from pravah_agent.services.request_freshness import MAX_REQUEST_AGE_SECONDS, request_is_stale
from pravah_agent.web_clients.local_app_client import LocalAppClient

log = logging.getLogger(__name__)


class CameraReplaceService:
    def __init__(
        self,
        mqtt_client: IotMqttClient,
        box_id: str,
        local_app_client: LocalAppClient,
        executor: Optional[ThreadPoolExecutor] = None,
        now_provider: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.timezone.utc),
    ):
        self._now_provider = now_provider
        self._mqtt_client = mqtt_client
        self._local_app_client = local_app_client
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="camera-replace")
        topic_prefix = f"pravah/boxes/{box_id}/camera/"
        self._reply_topic = topic_prefix + "reply"
        mqtt_client.subscribe_to_topic(topic_prefix + "replace", self._accept_camera_replace_request)

    def _accept_camera_replace_request(self, topic: str, payload: bytes) -> None:
        request = _read_camera_replace_request(topic, payload)
        if request is None:
            return
        if request_is_stale(request.sent_at, self._now_provider):
            log.warning("Ignoring camera replace %s: it is older than %d seconds",
                        request.request_id, MAX_REQUEST_AGE_SECONDS)
            return
        self._executor.submit(self._replace_camera_address, request)

    def _replace_camera_address(self, request: CameraReplaceRequestMessage) -> None:
        outcome = self._local_app_client.replace_camera_address(request.camera_url)
        if outcome.status == 200:
            log.info("Replaced the camera address for request %s", request.request_id)
        else:
            log.warning("The camera address for request %s was not replaced: %s %s",
                        request.request_id, outcome.status, outcome.reason)
        reply_payload = json.dumps(
            {"requestId": request.request_id, "status": outcome.status, "reason": outcome.reason}
        ).encode("utf-8")
        self._mqtt_client.publish_message(self._reply_topic, reply_payload).add_done_callback(
            lambda publish_result: _log_reply_outcome(request.request_id, publish_result)
        )


def _read_camera_replace_request(topic: str, payload: bytes) -> Optional[CameraReplaceRequestMessage]:
    try:
        request_body = json.loads(payload)
    except ValueError:
        log.warning("Ignoring camera replace request on %s: not valid JSON", topic)
        return None
    if not isinstance(request_body, dict):
        log.warning("Ignoring camera replace request on %s: not a JSON object", topic)
        return None
    request_id = request_body.get("requestId")
    if not isinstance(request_id, str) or not request_id.strip():
        log.warning("Ignoring camera replace request on %s: no requestId", topic)
        return None
    return CameraReplaceRequestMessage(
        request_id=request_id,
        camera_url=request_body.get("cameraUrl"),
        sent_at=request_body.get("sentAt") if isinstance(request_body.get("sentAt"), str) else None,
    )


def _log_reply_outcome(request_id: str, publish_result: Future) -> None:
    failure = publish_result.exception()
    if failure is not None:
        log.warning("Reply to camera replace %s was not accepted by AWS IoT Core: %s", request_id, failure)
