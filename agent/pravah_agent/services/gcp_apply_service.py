import datetime
import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, Optional

from pravah_agent.datamodels.gcp_apply_request_message import GcpApplyRequestMessage
from pravah_agent.iot.iot_mqtt_client import IotMqttClient
from pravah_agent.services.request_freshness import describe_request_timing_problem
from pravah_agent.web_clients.local_app_client import LocalAppClient

log = logging.getLogger(__name__)


class GcpApplyService:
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
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="gcp-apply")
        topic_prefix = f"pravah/boxes/{box_id}/gcp/"
        self._reply_topic = topic_prefix + "reply"
        mqtt_client.subscribe_to_topic(topic_prefix + "apply", self._accept_gcp_apply_request)

    def _accept_gcp_apply_request(self, topic: str, payload: bytes) -> None:
        request = _read_gcp_apply_request(topic, payload)
        if request is None:
            return
        timing_problem = describe_request_timing_problem(request.sent_at, self._now_provider)
        if timing_problem is not None:
            log.warning("Ignoring GCP apply %s: %s", request.request_id, timing_problem)
            return
        self._executor.submit(self._apply_gcps, request)

    def _apply_gcps(self, request: GcpApplyRequestMessage) -> None:
        outcome = self._local_app_client.apply_gcps(request.local_app_body)
        if outcome.status == 200:
            log.info("Applied GCPs for request %s", request.request_id)
        else:
            log.warning("GCPs for request %s were not applied: %s %s", request.request_id, outcome.status, outcome.reason)
        reply_body = {"requestId": request.request_id, "status": outcome.status, "reason": outcome.reason}
        if outcome.rejection_code is not None:
            reply_body["code"] = outcome.rejection_code
        reply_payload = json.dumps(reply_body).encode("utf-8")
        self._mqtt_client.publish_message(self._reply_topic, reply_payload).add_done_callback(
            lambda publish_result: _log_reply_outcome(request.request_id, publish_result)
        )


def _read_gcp_apply_request(topic: str, payload: bytes) -> Optional[GcpApplyRequestMessage]:
    try:
        request_body = json.loads(payload)
    except ValueError:
        log.warning("Ignoring GCP apply request on %s: not valid JSON", topic)
        return None
    if not isinstance(request_body, dict):
        log.warning("Ignoring GCP apply request on %s: not a JSON object", topic)
        return None
    request_id = request_body.get("requestId")
    if not isinstance(request_id, str) or not request_id.strip():
        log.warning("Ignoring GCP apply request on %s: no requestId", topic)
        return None
    gcps = request_body.get("gcps")
    if not isinstance(gcps, dict):
        gcps = {}
    return GcpApplyRequestMessage(
        request_id=request_id,
        local_app_body={
            "snapshot_id": request_body.get("snapshotId"),
            "image_width_px": request_body.get("imageWidth"),
            "image_height_px": request_body.get("imageHeight"),
            "gcp_pixels": gcps.get("pixels"),
            "gcp_world": gcps.get("world"),
            "lens_position": request_body.get("lensPosition"),
            "water_surface_elevation": request_body.get("waterSurfaceElevation"),
            "aoi_corners": request_body.get("aoiCorners"),
        },
        sent_at=request_body.get("sentAt") if isinstance(request_body.get("sentAt"), str) else None,
    )


def _log_reply_outcome(request_id: str, publish_result: Future) -> None:
    failure = publish_result.exception()
    if failure is not None:
        log.warning("Reply to GCP apply %s was not accepted by AWS IoT Core: %s", request_id, failure)
