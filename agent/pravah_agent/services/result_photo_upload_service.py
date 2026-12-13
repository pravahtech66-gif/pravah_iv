import logging
import threading
import time

from pravah_agent.web_clients.local_app_client import LocalAppClient, LocalAppError
from pravah_agent.web_clients.result_photo_uploader import ResultPhotoUploadError, ResultPhotoUploader

PHOTO_POLL_INTERVAL_SECONDS = 5
PHOTOS_PER_POLL = 2

log = logging.getLogger(__name__)


class ResultPhotoUploadService:
    def __init__(self, local_app_client: LocalAppClient, uploader: ResultPhotoUploader):
        self._local_app_client = local_app_client
        self._uploader = uploader
        self._failing = False

    def start(self) -> None:
        threading.Thread(target=self._upload_pending_photos_forever, name="result-photos", daemon=True).start()

    def upload_pending_photos(self) -> None:
        for photo_name in self._local_app_client.list_result_photos(PHOTOS_PER_POLL):
            photo_bytes = self._local_app_client.read_result_photo(photo_name)
            self._uploader.upload_photo(photo_name, photo_bytes)
            self._local_app_client.discard_result_photo(photo_name)
            log.info("Uploaded result photo %s", photo_name)

    def _upload_pending_photos_forever(self) -> None:
        while True:
            try:
                self.upload_pending_photos()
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
