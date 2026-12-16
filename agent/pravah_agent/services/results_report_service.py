import json
import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, Optional

from pravah_agent.iot.iot_mqtt_client import IotMqttClient
from pravah_agent.services.clock_sync_monitor import ClockSyncMonitor
from pravah_agent.web_clients.local_app_client import LocalAppClient, LocalAppError

RESULTS_POLL_INTERVAL_SECONDS = 5
RESEND_INTERVAL_SECONDS = 60
MAX_RESULTS_PER_SECOND = 2
PENDING_RESULTS_PER_POLL = MAX_RESULTS_PER_SECOND * RESULTS_POLL_INTERVAL_SECONDS

log = logging.getLogger(__name__)


class ResultsReportService:
    def __init__(
        self,
        mqtt_client: IotMqttClient,
        box_id: str,
        local_app_client: LocalAppClient,
        monotonic_clock: Callable[[], float] = time.monotonic,
        executor: Optional[ThreadPoolExecutor] = None,
        clock_sync_monitor: Optional[ClockSyncMonitor] = None,
        report_photo_keys: bool = False,
        photo_store_folder: str = "",
    ):
        self._clock_sync_monitor = clock_sync_monitor
        self._mqtt_client = mqtt_client
        self._local_app_client = local_app_client
        self._box_id = box_id
        self._report_photo_keys = report_photo_keys
        self._photo_store_folder = photo_store_folder.strip("/")
        self._monotonic_clock = monotonic_clock
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="results-ack")
        topic_prefix = f"pravah/boxes/{box_id}/results/"
        self._report_topic = topic_prefix + "report"
        self._last_published_at: dict = {}
        self._last_published_at_lock = threading.Lock()
        self._local_app_reachable = True
        mqtt_client.subscribe_to_topic(topic_prefix + "ack", self._accept_acknowledgement)

    def start(self) -> None:
        threading.Thread(target=self._publish_pending_results_forever, name="results-report", daemon=True).start()

    def publish_pending_results(self) -> None:
        pending_reports = self._local_app_client.list_unreported_results(PENDING_RESULTS_PER_POLL)
        now = self._monotonic_clock()
        pending_ids = {report.get("resultId") for report in pending_reports}
        with self._last_published_at_lock:
            self._last_published_at = {
                result_id: published_at
                for result_id, published_at in self._last_published_at.items()
                if result_id in pending_ids
            }
        for report in pending_reports:
            result_id = report.get("resultId")
            if not isinstance(result_id, str):
                continue
            with self._last_published_at_lock:
                published_at = self._last_published_at.get(result_id)
                if published_at is not None and now - published_at < RESEND_INTERVAL_SECONDS:
                    continue
                self._last_published_at[result_id] = now
            if self._clock_sync_monitor is not None:
                report = {**report, **self._clock_sync_monitor.current_clock_report_fields()}
            self._mqtt_client.publish_message(
                self._report_topic, json.dumps(self._as_published(report)).encode("utf-8")
            ).add_done_callback(lambda publish_result, result_id=result_id: self._allow_resend_if_refused(result_id, publish_result))

    def _as_published(self, report: dict) -> dict:
        published = {key: value for key, value in report.items() if key != "arrowPhotoName"}
        photo_name = report.get("arrowPhotoName")
        if self._report_photo_keys and isinstance(photo_name, str):
            published["arrowPhotoKey"] = "/".join(
                part for part in (self._photo_store_folder, self._box_id, photo_name) if part
            )
        return published

    def _publish_pending_results_forever(self) -> None:
        while True:
            try:
                self.publish_pending_results()
                self._note_local_app_reachability(True)
            except LocalAppError as failure:
                self._note_local_app_reachability(False, failure)
            time.sleep(RESULTS_POLL_INTERVAL_SECONDS)

    def _note_local_app_reachability(self, reachable: bool, failure: Optional[Exception] = None) -> None:
        if reachable and not self._local_app_reachable:
            log.info("The local app is answering again; reporting results")
        if not reachable and self._local_app_reachable:
            log.warning("Cannot read results from the local app: %s", failure)
        self._local_app_reachable = reachable

    def _allow_resend_if_refused(self, result_id: str, publish_result: Future) -> None:
        if publish_result.exception() is not None:
            with self._last_published_at_lock:
                self._last_published_at.pop(result_id, None)

    def _accept_acknowledgement(self, topic: str, payload: bytes) -> None:
        try:
            acknowledgement = json.loads(payload)
        except ValueError:
            log.warning("Ignoring result acknowledgement on %s: not valid JSON", topic)
            return
        result_id = acknowledgement.get("resultId") if isinstance(acknowledgement, dict) else None
        if not isinstance(result_id, str) or not result_id.strip():
            log.warning("Ignoring result acknowledgement on %s: no resultId", topic)
            return
        self._executor.submit(self._acknowledge_result, result_id)

    def _acknowledge_result(self, result_id: str) -> None:
        try:
            self._local_app_client.acknowledge_result(result_id)
        except LocalAppError as failure:
            log.warning("Could not delete acknowledged result %s: %s", result_id, failure)
            return
        with self._last_published_at_lock:
            self._last_published_at.pop(result_id, None)
        log.info("Result %s acknowledged by the platform", result_id)
