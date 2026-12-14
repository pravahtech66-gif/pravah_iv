import json

import pytest

from recording_server import RecordingServer
from pravah_agent.services import result_photo_upload_service
from pravah_agent.services.result_photo_upload_service import ResultPhotoUploadService
from pravah_agent.web_clients.local_app_client import LocalAppClient, LocalAppError
from pravah_agent.web_clients.result_photo_uploader import ResultPhotoUploadError, ResultPhotoUploader

BOX_ID = "pravah-test-box-01"
FIRST_PHOTO = "a" * 32 + ".png"
SECOND_PHOTO = "b" * 32 + ".png"


@pytest.fixture()
def server():
    servers = []

    def start(status=200, body=b"{}", headers=None):
        started = RecordingServer(lambda: (status, headers or {"Content-Type": "application/json"}, body))
        servers.append(started)
        return started

    yield start
    for started in servers:
        started.stop()


class FakeLocalApp:
    def __init__(self, photos, unreadable=()):
        self.photos = {name: b"png-" + name.encode() for name in photos}
        self.unreadable = set(unreadable)
        self.discarded = []

    def list_result_photos(self, limit):
        return list(self.photos)[:limit]

    def read_result_photo(self, photo_name):
        if photo_name in self.unreadable:
            raise LocalAppError("cannot read")
        return self.photos[photo_name]

    def discard_result_photo(self, photo_name):
        self.discarded.append(photo_name)
        del self.photos[photo_name]


class FakeUploader:
    def __init__(self, failing_names=()):
        self.failing_names = set(failing_names)
        self.uploaded = []

    def upload_photo(self, photo_name, photo_bytes):
        if photo_name in self.failing_names:
            raise ResultPhotoUploadError("store down")
        self.uploaded.append((photo_name, photo_bytes))


def test_the_uploader_puts_the_picture_under_the_box_id_with_a_png_content_type(server):
    store = server()

    ResultPhotoUploader(store.base_url + "/arrow-photos", BOX_ID).upload_photo(FIRST_PHOTO, b"png-bytes")

    path, headers, body = store.recorded_requests[0]
    assert store.recorded_methods == ["PUT"]
    assert path == f"/arrow-photos/{BOX_ID}/{FIRST_PHOTO}"
    assert headers["Content-Type"] == "image/png"
    assert body == b"png-bytes"


def test_the_uploader_raises_when_the_store_refuses(server):
    store = server(status=403)

    with pytest.raises(ResultPhotoUploadError, match="403"):
        ResultPhotoUploader(store.base_url, BOX_ID).upload_photo(FIRST_PHOTO, b"x")


def test_the_uploader_raises_when_the_store_does_not_answer():
    with pytest.raises(ResultPhotoUploadError):
        ResultPhotoUploader("http://127.0.0.1:1", BOX_ID).upload_photo(FIRST_PHOTO, b"x")


def test_the_client_lists_reads_and_discards_photos(server):
    listing = server(body=json.dumps({"photos": [FIRST_PHOTO]}).encode())
    assert LocalAppClient(listing.base_url).list_result_photos(2) == [FIRST_PHOTO]
    assert listing.recorded_requests[0][0] == "/api/results/photos?limit=2"

    photo = server(body=b"png-bytes", headers={"Content-Type": "image/png"})
    assert LocalAppClient(photo.base_url).read_result_photo(FIRST_PHOTO) == b"png-bytes"
    assert photo.recorded_requests[0][0] == f"/api/results/photos/{FIRST_PHOTO}"

    discard = server()
    LocalAppClient(discard.base_url).discard_result_photo(FIRST_PHOTO)
    assert discard.recorded_methods == ["DELETE"]


def test_the_client_raises_when_the_app_cannot_list_or_read(server):
    broken = server(status=500)

    with pytest.raises(LocalAppError):
        LocalAppClient(broken.base_url).list_result_photos(2)
    with pytest.raises(LocalAppError):
        LocalAppClient(broken.base_url).read_result_photo(FIRST_PHOTO)


def test_an_uploaded_photo_is_discarded_from_the_box():
    app, uploader = FakeLocalApp([FIRST_PHOTO]), FakeUploader()

    ResultPhotoUploadService(app, uploader).upload_pending_photos()

    assert uploader.uploaded == [(FIRST_PHOTO, b"png-" + FIRST_PHOTO.encode())]
    assert app.discarded == [FIRST_PHOTO]


def test_a_photo_that_could_not_be_uploaded_stays_on_the_box():
    app, uploader = FakeLocalApp([FIRST_PHOTO]), FakeUploader(failing_names=[FIRST_PHOTO])

    with pytest.raises(ResultPhotoUploadError):
        ResultPhotoUploadService(app, uploader).upload_pending_photos()

    assert app.discarded == []
    assert list(app.photos) == [FIRST_PHOTO]


def test_at_most_the_per_poll_limit_of_photos_is_uploaded_each_time(monkeypatch):
    monkeypatch.setattr(result_photo_upload_service, "PHOTOS_PER_POLL", 1)
    app, uploader = FakeLocalApp([FIRST_PHOTO, SECOND_PHOTO]), FakeUploader()

    ResultPhotoUploadService(app, uploader).upload_pending_photos()

    assert [name for name, _ in uploader.uploaded] == [FIRST_PHOTO]


def test_no_pending_photos_uploads_nothing():
    app, uploader = FakeLocalApp([]), FakeUploader()

    ResultPhotoUploadService(app, uploader).upload_pending_photos()

    assert uploader.uploaded == []


def test_a_photo_that_keeps_failing_does_not_hold_back_the_others_and_is_tried_again_later():
    app, uploader = FakeLocalApp([FIRST_PHOTO, SECOND_PHOTO]), FakeUploader(failing_names=[FIRST_PHOTO])
    clock_seconds = [1000.0]
    service = ResultPhotoUploadService(app, uploader, lambda: clock_seconds[0])
    with pytest.raises(ResultPhotoUploadError):
        service.upload_pending_photos()

    assert service.upload_pending_photos() == 1
    assert app.discarded == [SECOND_PHOTO]
    assert service.upload_pending_photos() == 0

    uploader.failing_names.clear()
    clock_seconds[0] += result_photo_upload_service.PHOTO_RETRY_INTERVAL_SECONDS
    assert service.upload_pending_photos() == 1
    assert app.discarded == [SECOND_PHOTO, FIRST_PHOTO]


def test_a_photo_the_app_cannot_read_does_not_hold_back_the_others():
    app = FakeLocalApp([FIRST_PHOTO, SECOND_PHOTO], unreadable=[FIRST_PHOTO])
    service = ResultPhotoUploadService(app, FakeUploader())
    with pytest.raises(LocalAppError):
        service.upload_pending_photos()

    service.upload_pending_photos()

    assert app.discarded == [SECOND_PHOTO]
