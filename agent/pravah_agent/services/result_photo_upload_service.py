import logging
import threading
import time
from typing import Callable

from pravah_agent.web_clients.local_app_client import LocalAppClient, LocalAppError
from pravah_agent.web_clients.result_photo_uploader import ResultPhotoUploadError, ResultPhotoUploader

PHOTO_POLL_INTERVAL_SECONDS = 5
PHOTOS_PER_POLL = 2
PHOTO_RETRY_INTERVAL_SECONDS = 60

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
        self._failing = False

    def start(self) -> None:
        threading.Thread(target=self._upload_pending_photos_forever, name="result-photos", daemon=True).start()

    def upload_pending_photos(self) -> int:
        now = self._monotonic_clock()
        self._photo_failed_at = {
            photo_name: failed_at
            for photo_name, failed_at in self._photo_failed_at.items()
            if now - failed_at < PHOTO_RETRY_INTERVAL_SECONDS
        }
        listed_names = self._local_app_client.list_result_photos(PHOTOS_PER_POLL + len(self._photo_failed_at))
        due_names = [photo_name for photo_name in listed_names if photo_name not in self._photo_failed_at]
        uploaded_photo_count = 0
        for photo_name in due_names[:PHOTOS_PER_POLL]:
            try:
                photo_bytes = self._local_app_client.read_result_photo(photo_name)
                self._uploader.upload_photo(photo_name, photo_bytes)
                self._local_app_client.discard_result_photo(photo_name)
            except (LocalAppError, ResultPhotoUploadError):
                self._photo_failed_at[photo_name] = now
                raise
            uploaded_photo_count += 1
            log.info("Uploaded result photo %s", photo_name)
        return uploaded_photo_count

    def _upload_pending_photos_forever(self) -> None:
        while True:
            try:
                if self.upload_pending_photos():
                    self._note_outcome(None)
            except (LocalAppError, ResultPhotoUploadError) as failure:
                self._note_outcome(failure)
            time.sleep(PHOTO_POLL_INTERVAL_SECONDS)

    def _note_outcome(self, failure) -> None:
        if failure is None and self._failing:
            log.info("Result photo uploads are working again")
        if failure is not None and not self._failing:
            log.warning("Cannot upload result photos: %s", failure)
        self._failing = failure is not None
