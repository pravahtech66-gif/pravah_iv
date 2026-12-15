import hashlib
import logging
import threading
import time
from typing import Callable

from pravah_agent.web_clients.local_app_client import LocalAppClient, LocalAppError, ResultPhotoChangedError
from pravah_agent.web_clients.result_photo_uploader import ResultPhotoUploadError, ResultPhotoUploader

PHOTO_POLL_INTERVAL_SECONDS = 5
PHOTOS_PER_POLL = 2
PHOTO_RETRY_INTERVAL_SECONDS = 60
FAILURE_BACKOFF_INITIAL_SECONDS = 60
FAILURE_BACKOFF_MAX_SECONDS = 30 * 60
FORGET_PHOTO_FAILURE_AFTER_SECONDS = 2 * FAILURE_BACKOFF_MAX_SECONDS

log = logging.getLogger(__name__)


class ResultPhotoUploadService:
    def __init__(
        self,
        local_app_client: LocalAppClient,
        uploader: ResultPhotoUploader,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ):
        self._local_app_client = local_app_client
        self._uploader = uploader
        self._monotonic_clock = monotonic_clock
        self._photo_failed_at: dict = {}
        self._photo_hold_seconds: dict = {}
        self._uploaded_photo_total = 0
        self._failing = False
        self._failure_backoff_seconds = FAILURE_BACKOFF_INITIAL_SECONDS

    def start(self) -> None:
        threading.Thread(target=self._upload_pending_photos_forever, name="result-photos", daemon=True).start()

    def upload_pending_photos(self) -> int:
        now = self._monotonic_clock()
        for photo_name in [
            photo_name
            for photo_name, failed_at in self._photo_failed_at.items()
            if now - failed_at >= FORGET_PHOTO_FAILURE_AFTER_SECONDS
        ]:
            self._forget_photo_failure(photo_name)
        listed_names = self._local_app_client.list_result_photos(PHOTOS_PER_POLL + len(self._photo_failed_at))
        never_failed_names = [photo_name for photo_name in listed_names if photo_name not in self._photo_failed_at]
        released_failed_names = sorted(
            (
                photo_name
                for photo_name in listed_names
                if photo_name in self._photo_failed_at
                and now - self._photo_failed_at[photo_name] >= self._photo_hold_seconds[photo_name]
            ),
            key=self._photo_failed_at.get,
        )
        uploaded_photo_count = 0
        for photo_name in (never_failed_names + released_failed_names)[:PHOTOS_PER_POLL]:
            try:
                photo_bytes = self._local_app_client.read_result_photo(photo_name)
                self._uploader.upload_photo(photo_name, photo_bytes)
                self._local_app_client.discard_result_photo(photo_name, hashlib.sha256(photo_bytes).hexdigest())
            except ResultPhotoChangedError:
                log.info("Result photo %s was replaced after it was read; it is uploaded again next round", photo_name)
            except Exception:
                self._hold_failed_photo(photo_name, now)
                raise
            self._forget_photo_failure(photo_name)
            uploaded_photo_count += 1
            self._uploaded_photo_total += 1
            log.info("Uploaded result photo %s", photo_name)
        return uploaded_photo_count

    def _hold_failed_photo(self, photo_name: str, now: float) -> None:
        previous_hold_seconds = self._photo_hold_seconds.get(photo_name)
        self._photo_hold_seconds[photo_name] = (
            PHOTO_RETRY_INTERVAL_SECONDS
            if previous_hold_seconds is None
            else min(2 * previous_hold_seconds, FAILURE_BACKOFF_MAX_SECONDS)
        )
        self._photo_failed_at[photo_name] = now

    def _forget_photo_failure(self, photo_name: str) -> None:
        self._photo_failed_at.pop(photo_name, None)
        self._photo_hold_seconds.pop(photo_name, None)

    def _upload_pending_photos_forever(self) -> None:
        while True:
            time.sleep(self._run_photo_upload_round())

    def _run_photo_upload_round(self) -> float:
        uploaded_photo_total_before_round = self._uploaded_photo_total
        round_failed = True
        try:
            self.upload_pending_photos()
            round_failed = False
        except (LocalAppError, ResultPhotoUploadError) as failure:
            self._note_outcome(failure)
        except Exception:
            log.exception("Unexpected failure while uploading result photos")
            self._failing = True
        if self._uploaded_photo_total > uploaded_photo_total_before_round:
            if not round_failed:
                self._note_outcome(None)
            self._failure_backoff_seconds = FAILURE_BACKOFF_INITIAL_SECONDS
            return PHOTO_POLL_INTERVAL_SECONDS
        if not round_failed:
            return PHOTO_POLL_INTERVAL_SECONDS
        seconds_until_next_round = self._failure_backoff_seconds
        self._failure_backoff_seconds = min(2 * self._failure_backoff_seconds, FAILURE_BACKOFF_MAX_SECONDS)
        return seconds_until_next_round

    def _note_outcome(self, failure) -> None:
        if failure is None and self._failing:
            log.info("Result photo uploads are working again")
        if failure is not None and not self._failing:
            log.warning("Cannot upload result photos: %s", failure)
        self._failing = failure is not None
