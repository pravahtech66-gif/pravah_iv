import datetime
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from pravah_agent.datamodels.restart_request_message import RestartRequestMessage
from pravah_agent.iot.iot_mqtt_client import IotMqttClient
from pravah_agent.services.request_freshness import (
    MAX_REQUEST_AGE_SECONDS,
    read_send_time,
)
from pravah_agent.system.box_power_controller import BoxPowerController, read_box_uptime_seconds
from pravah_agent.system.package_manager_activity import package_manager_is_running

RESTART_REPLY_TIMEOUT_SECONDS = 5
MINIMUM_UPTIME_BEFORE_RESTART_SECONDS = 30 * 60

log = logging.getLogger(__name__)


class RestartService:
    def __init__(
        self,
        mqtt_client: IotMqttClient,
        box_id: str,
        power_controller: BoxPowerController,
        executor: Optional[ThreadPoolExecutor] = None,
        now_provider: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.timezone.utc),
        uptime_seconds_provider: Callable[[], Optional[float]] = read_box_uptime_seconds,
        package_manager_running_check: Callable[[], bool] = package_manager_is_running,
    ):
        self._uptime_seconds_provider = uptime_seconds_provider
        self._package_manager_running_check = package_manager_running_check
        self._now_provider = now_provider
        self._mqtt_client = mqtt_client
        self._power_controller = power_controller
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="restart")
        topic_prefix = f"pravah/boxes/{box_id}/restart/"
        self._reply_topic = topic_prefix + "reply"
        mqtt_client.subscribe_to_topic(topic_prefix + "request", self._accept_restart_request)

    def _accept_restart_request(self, topic: str, payload: bytes) -> None:
        request = _read_restart_request(topic, payload)
        if request is None:
            return
        sent_at = read_send_time(request.sent_at)
        if sent_at is None:
            log.warning("Ignoring restart %s: it has no readable sentAt", request.request_id)
            return
        seconds_sent_after_box_time = (sent_at - self._now_provider()).total_seconds()
        if seconds_sent_after_box_time > MAX_REQUEST_AGE_SECONDS:
            log.warning("Restart %s refused: its sentAt is %d seconds ahead of the box's time, so the box clock is behind",
                        request.request_id, seconds_sent_after_box_time)
            self._executor.submit(self._refuse_restart_for_clock_skew, request, seconds_sent_after_box_time)
            return
        if -seconds_sent_after_box_time > MAX_REQUEST_AGE_SECONDS:
            log.warning("Ignoring restart %s: its sentAt is more than %d seconds before the box's time",
                        request.request_id, MAX_REQUEST_AGE_SECONDS)
            return
        self._executor.submit(self._restart_box, request)

    def _refuse_restart_for_clock_skew(self, request: RestartRequestMessage, clock_skew_seconds: float) -> None:
        self._send_reply(request.request_id, 425, "clock_skew", clockSkewSeconds=round(clock_skew_seconds))

    def _restart_box(self, request: RestartRequestMessage) -> None:
        if not self._power_controller.can_reboot_box():
            log.error("Restart %s refused: the agent is not permitted to reboot this box", request.request_id)
            self._send_reply(request.request_id, 503, "reboot_not_permitted")
            return
        uptime_seconds = self._uptime_seconds_provider()
        if uptime_seconds is not None and uptime_seconds < MINIMUM_UPTIME_BEFORE_RESTART_SECONDS:
            log.warning("Restart %s refused: the box booted only %d seconds ago", request.request_id, uptime_seconds)
            self._send_reply(request.request_id, 429, "restart_too_soon")
            return
        if self._package_manager_running_check():
            log.warning("Restart %s refused: the package manager is running", request.request_id)
            self._send_reply(request.request_id, 409, "package_upgrade_running")
            return
        self._send_reply(request.request_id, 200, "restarting")
        log.info("Restarting the box for request %s", request.request_id)
        if not self._power_controller.reboot_box():
            log.error("Restart %s failed: the box did not accept the reboot command", request.request_id)

    def _send_reply(self, request_id: str, status: int, reason: str, **extra_fields: int) -> None:
        reply_payload = json.dumps(
            {"requestId": request_id, "status": status, "reason": reason, **extra_fields}
        ).encode("utf-8")
        publish_result = self._mqtt_client.publish_message(self._reply_topic, reply_payload)
        try:
            publish_result.result(timeout=RESTART_REPLY_TIMEOUT_SECONDS)
        except Exception as failure:
            log.warning("Reply to restart %s was not accepted by AWS IoT Core: %s", request_id, failure)


def _read_restart_request(topic: str, payload: bytes) -> Optional[RestartRequestMessage]:
    try:
        request_body = json.loads(payload)
    except ValueError:
        log.warning("Ignoring restart request on %s: not valid JSON", topic)
        return None
    if not isinstance(request_body, dict):
        log.warning("Ignoring restart request on %s: not a JSON object", topic)
        return None
    request_id = request_body.get("requestId")
    if not isinstance(request_id, str) or not request_id.strip():
        log.warning("Ignoring restart request on %s: no requestId", topic)
        return None
    return RestartRequestMessage(
        request_id=request_id,
        sent_at=request_body.get("sentAt") if isinstance(request_body.get("sentAt"), str) else None,
    )
