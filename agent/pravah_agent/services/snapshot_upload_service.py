import datetime
import http.client
import json
import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, Optional

from pravah_agent.datamodels.snapshot_request_message import SnapshotRequestMessage
from pravah_agent.iot.iot_mqtt_client import IotMqttClient
from pravah_agent.services.request_freshness import describe_request_timing_problem
from pravah_agent.web_clients.local_app_client import LocalAppClient, SnapshotCaptureError
from pravah_agent.web_clients.platform_snapshot_uploader import (
    PlatformConnection,
    PlatformSnapshotUploader,
    SnapshotUploadError,
)

DEFAULT_MAX_WIDTH_PX = 1920
MAX_CONCURRENT_SNAPSHOTS = 2
UPLOAD_FAILED_STATUS = 502

log = logging.getLogger(__name__)


class SnapshotUploadService:
    def __init__(
        self,
        mqtt_client: IotMqttClient,
        box_id: str,
        local_app_client: LocalAppClient,
        snapshot_uploader: PlatformSnapshotUploader,
        executor: Optional[ThreadPoolExecutor] = None,
        now_provider: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.timezone.utc),
    ):
        self._now_provider = now_provider
        self._mqtt_client = mqtt_client
        self._local_app_client = local_app_client
        self._snapshot_uploader = snapshot_uploader
        self._executor = executor or ThreadPoolExecutor(
            max_workers=MAX_CONCURRENT_SNAPSHOTS, thread_name_prefix="snapshot-upload"
        )
        topic_prefix = f"pravah/boxes/{box_id}/snapshot/"
        self._reply_topic = topic_prefix + "reply"
        mqtt_client.subscribe_to_topic(topic_prefix + "request", self._accept_snapshot_request)

    def _accept_snapshot_request(self, topic: str, payload: bytes) -> None:
        request = _read_snapshot_request(topic, payload)
        if request is None:
            return
        timing_problem = describe_request_timing_problem(request.sent_at, self._now_provider)
        if timing_problem is not None:
            log.warning("Ignoring snapshot request %s: %s", request.request_id, timing_problem)
            return
        self._executor.submit(self._upload_snapshot, request)

    def _upload_snapshot(self, request: SnapshotRequestMessage) -> None:
        pending_connection = _PendingConnection(self._snapshot_uploader.open_connection)
        try:
            snapshot = self._local_app_client.capture_snapshot(request.max_width_px)
        except SnapshotCaptureError as failure:
            log.warning("Snapshot %s failed on the box: %s", request.request_id, failure.reason)
            self._publish_failure(request.request_id, failure.status, failure.reason, failure.rejection_code)
            pending_connection.discard_connection()
            return
        try:
            connection = pending_connection.take_connection()
            self._snapshot_uploader.upload_snapshot(
                connection, request.request_id, request.upload_token, snapshot
            )
        except SnapshotUploadError as failure:
            log.warning("Snapshot %s was not uploaded: %s", request.request_id, failure)
            self._publish_failure(request.request_id, UPLOAD_FAILED_STATUS, "the upload to the platform failed")
            return
        log.info("Uploaded snapshot %s for request %s (%d bytes)", snapshot.snapshot_id, request.request_id, len(snapshot.jpeg))

    def _publish_failure(
        self, request_id: str, status: int, reason: str, rejection_code: Optional[str] = None
    ) -> None:
        failure_body = {"requestId": request_id, "status": status, "reason": reason}
        if rejection_code is not None:
            failure_body["code"] = rejection_code
        failure_payload = json.dumps(failure_body).encode("utf-8")
        self._mqtt_client.publish_message(self._reply_topic, failure_payload).add_done_callback(
            lambda publish_result: _log_failure_reply_outcome(request_id, publish_result)
        )


class _PendingConnection:
    def __init__(self, open_connection: Callable[[], PlatformConnection]):
        self._connection: Optional[PlatformConnection] = None
        self._failure: Optional[Exception] = None
        self._opening_thread = threading.Thread(
            target=self._open, args=(open_connection,), daemon=True
        )
        self._opening_thread.start()

    def _open(self, open_connection: Callable[[], PlatformConnection]) -> None:
        try:
            self._connection = open_connection()
        except (OSError, http.client.HTTPException) as failure:
            self._failure = failure

    def take_connection(self) -> PlatformConnection:
        self._opening_thread.join()
        if self._connection is None:
            raise SnapshotUploadError(f"could not reach the platform: {self._failure}")
        return self._connection

    def discard_connection(self) -> None:
        self._opening_thread.join()
        if self._connection is not None:
            self._connection.close()


def _read_snapshot_request(topic: str, payload: bytes) -> Optional[SnapshotRequestMessage]:
    try:
        request_body = json.loads(payload)
    except ValueError:
        log.warning("Ignoring snapshot request on %s: not valid JSON", topic)
        return None
    if not isinstance(request_body, dict):
        log.warning("Ignoring snapshot request on %s: not a JSON object", topic)
        return None
    request_id = request_body.get("requestId")
    if not isinstance(request_id, str) or not request_id.strip():
        log.warning("Ignoring snapshot request on %s: no requestId", topic)
        return None
    upload_token = request_body.get("uploadToken")
    if not isinstance(upload_token, str) or not upload_token.strip():
        log.warning("Ignoring snapshot request %s: no uploadToken", request_id)
        return None
    max_width_px = request_body.get("maxWidth", DEFAULT_MAX_WIDTH_PX)
    if not isinstance(max_width_px, int) or isinstance(max_width_px, bool):
        log.warning("Ignoring snapshot request %s: maxWidth is not a whole number", request_id)
        return None
    sent_at = request_body.get("sentAt")
    return SnapshotRequestMessage(request_id, upload_token, max_width_px, sent_at if isinstance(sent_at, str) else None)


def _log_failure_reply_outcome(request_id: str, publish_result: Future) -> None:
    failure = publish_result.exception()
    if failure is not None:
        log.warning(
            "Failure reply to snapshot %s was not accepted by AWS IoT Core: %s", request_id, failure
        )
