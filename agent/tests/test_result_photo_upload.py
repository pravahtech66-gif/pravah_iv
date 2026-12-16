import hashlib
import http.client
import json

import pytest

from recording_server import RecordingServer
from pravah_agent.services import result_photo_upload_service
from pravah_agent.services.result_photo_upload_service import ResultPhotoUploadService
from pravah_agent.web_clients.local_app_client import LocalAppClient, LocalAppError, ResultPhotoChangedError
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
    def __init__(self, photos, unreadable=(), replaced_after_read=()):
        self.photos = {name: b"png-" + name.encode() for name in photos}
        self.unreadable = set(unreadable)
        self.replaced_after_read = set(replaced_after_read)
        self.discarded = []
        self.discard_hashes = []

    def list_result_photos(self, limit):
        return list(self.photos)[:limit]

    def read_result_photo(self, photo_name):
        if photo_name in self.unreadable:
            raise LocalAppError("cannot read")
        photo_bytes = self.photos[photo_name]
        if photo_name in self.replaced_after_read:
            self.photos[photo_name] = b"late-replacement"
        return photo_bytes

    def discard_result_photo(self, photo_name, photo_sha256):
        self.discard_hashes.append(photo_sha256)
        if hashlib.sha256(self.photos[photo_name]).hexdigest() != photo_sha256:
            raise ResultPhotoChangedError(photo_name)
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
    LocalAppClient(discard.base_url).discard_result_photo(FIRST_PHOTO, "f" * 64)
    assert discard.recorded_methods == ["DELETE"]
    assert discard.recorded_requests[0][0] == f"/api/results/photos/{FIRST_PHOTO}?sha256={'f' * 64}"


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


class RefusingUploader:
    def __init__(self, clock_seconds):
        self.clock_seconds = clock_seconds
        self.attempt_times_seconds = []
        self.refusing = True

    def upload_photo(self, photo_name, photo_bytes):
        self.attempt_times_seconds.append(self.clock_seconds[0])
        if self.refusing:
            raise ResultPhotoUploadError("store refused")


def run_upload_rounds_until(service, clock_seconds, end_seconds):
    while clock_seconds[0] < end_seconds:
        clock_seconds[0] += service._run_photo_upload_round()


def test_a_store_that_refuses_every_upload_is_tried_about_once_per_backoff_period_not_every_poll():
    clock_seconds = [0.0]
    uploader = RefusingUploader(clock_seconds)
    app = FakeLocalApp([f"{index:032x}.png" for index in range(200)])
    service = ResultPhotoUploadService(app, uploader, lambda: clock_seconds[0])

    run_upload_rounds_until(service, clock_seconds, 24 * 60 * 60)

    gaps_seconds = [later - earlier for earlier, later in zip(uploader.attempt_times_seconds, uploader.attempt_times_seconds[1:])]
    assert gaps_seconds[:6] == [60, 120, 240, 480, 960, 1800]
    assert set(gaps_seconds[5:]) == {result_photo_upload_service.FAILURE_BACKOFF_MAX_SECONDS}
    assert len(uploader.attempt_times_seconds) <= 55
    assert app.discarded == []


def test_a_successful_upload_resets_the_backoff_to_the_normal_poll():
    clock_seconds = [0.0]
    uploader = RefusingUploader(clock_seconds)
    app = FakeLocalApp([FIRST_PHOTO, SECOND_PHOTO])
    service = ResultPhotoUploadService(app, uploader, lambda: clock_seconds[0])
    run_upload_rounds_until(service, clock_seconds, 2 * 60 * 60)

    uploader.refusing = False
    assert service._run_photo_upload_round() == result_photo_upload_service.PHOTO_POLL_INTERVAL_SECONDS

    uploader.refusing = True
    app.photos[FIRST_PHOTO] = b"png"
    assert service._run_photo_upload_round() == result_photo_upload_service.FAILURE_BACKOFF_INITIAL_SECONDS


def test_an_empty_poll_waits_the_normal_poll_interval():
    service = ResultPhotoUploadService(FakeLocalApp([]), FakeUploader())

    assert service._run_photo_upload_round() == result_photo_upload_service.PHOTO_POLL_INTERVAL_SECONDS


class StopUploadLoop(BaseException):
    pass


class UnexpectedlyFailingUploader:
    def __init__(self):
        self.attempt_count = 0

    def upload_photo(self, photo_name, photo_bytes):
        self.attempt_count += 1
        raise http.client.InvalidURL("nonnumeric port")


def test_an_unexpected_error_is_logged_with_its_traceback_and_the_loop_keeps_going_under_the_backoff(monkeypatch, caplog):
    uploader = UnexpectedlyFailingUploader()
    clock_seconds = [0.0]
    service = ResultPhotoUploadService(FakeLocalApp([FIRST_PHOTO]), uploader, lambda: clock_seconds[0])
    slept_seconds = []

    def record_sleep(seconds):
        slept_seconds.append(seconds)
        clock_seconds[0] += seconds
        if len(slept_seconds) == 3:
            raise StopUploadLoop()

    monkeypatch.setattr(result_photo_upload_service.time, "sleep", record_sleep)

    with pytest.raises(StopUploadLoop):
        service._upload_pending_photos_forever()

    assert uploader.attempt_count == 3
    assert slept_seconds == [60, 120, 240]
    unexpected_records = [record for record in caplog.records if record.exc_info]
    assert unexpected_records and unexpected_records[0].exc_info[0] is http.client.InvalidURL


def test_one_photo_the_store_always_refuses_does_not_stop_the_photos_behind_it_draining_at_the_normal_poll():
    clock_seconds = [0.0]
    good_photos = [f"{index + 1:032x}.png" for index in range(20)]
    app = FakeLocalApp([FIRST_PHOTO] + good_photos)
    service = ResultPhotoUploadService(app, FakeUploader(failing_names=[FIRST_PHOTO]), lambda: clock_seconds[0])

    while set(good_photos) - set(app.discarded) and clock_seconds[0] < 6 * 60 * 60:
        clock_seconds[0] += service._run_photo_upload_round()

    assert sorted(app.discarded) == sorted(good_photos)
    assert clock_seconds[0] <= 3 * 60
    assert list(app.photos) == [FIRST_PHOTO]


def test_a_photo_that_keeps_failing_is_retried_less_and_less_often():
    clock_seconds = [0.0]
    uploader = RefusingUploader(clock_seconds)
    service = ResultPhotoUploadService(FakeLocalApp([FIRST_PHOTO]), uploader, lambda: clock_seconds[0])

    run_upload_rounds_until(service, clock_seconds, 3 * 60 * 60)

    gaps_seconds = [later - earlier for earlier, later in zip(uploader.attempt_times_seconds, uploader.attempt_times_seconds[1:])]
    assert gaps_seconds[:5] == [60, 120, 240, 480, 960]
    assert all(gap_seconds >= 60 for gap_seconds in gaps_seconds)


def test_a_photo_that_raises_an_unexpected_error_is_held_and_does_not_hold_back_the_others():
    class UnexpectedErrorForFirstPhoto(FakeUploader):
        def upload_photo(self, photo_name, photo_bytes):
            if photo_name == FIRST_PHOTO:
                raise RuntimeError("unexpected")
            super().upload_photo(photo_name, photo_bytes)

    app = FakeLocalApp([FIRST_PHOTO, SECOND_PHOTO])
    service = ResultPhotoUploadService(app, UnexpectedErrorForFirstPhoto(), lambda: 1000.0)
    with pytest.raises(RuntimeError):
        service.upload_pending_photos()

    assert service.upload_pending_photos() == 1
    assert app.discarded == [SECOND_PHOTO]
    assert service.upload_pending_photos() == 0


def test_the_client_raises_a_changed_error_when_the_app_refuses_the_discard_with_409(server):
    conflict = server(status=409, body=json.dumps({"ok": False}).encode())

    with pytest.raises(ResultPhotoChangedError):
        LocalAppClient(conflict.base_url).discard_result_photo(FIRST_PHOTO, "f" * 64)


def test_the_discard_carries_the_hash_of_the_bytes_that_were_uploaded():
    app, uploader = FakeLocalApp([FIRST_PHOTO]), FakeUploader()

    ResultPhotoUploadService(app, uploader).upload_pending_photos()

    assert app.discard_hashes == [hashlib.sha256(uploader.uploaded[0][1]).hexdigest()]


def test_a_photo_replaced_between_the_read_and_the_discard_is_left_and_uploaded_again_without_backoff():
    app = FakeLocalApp([FIRST_PHOTO], replaced_after_read=[FIRST_PHOTO])
    uploader = FakeUploader()
    clock_seconds = [0.0]
    service = ResultPhotoUploadService(app, uploader, lambda: clock_seconds[0])

    assert service._run_photo_upload_round() == result_photo_upload_service.PHOTO_POLL_INTERVAL_SECONDS
    assert app.discarded == []
    assert list(app.photos) == [FIRST_PHOTO]
    assert service._photo_failed_at == {}
    assert service._failing is False

    app.replaced_after_read.clear()
    assert service._run_photo_upload_round() == result_photo_upload_service.PHOTO_POLL_INTERVAL_SECONDS
    assert [photo_bytes for _, photo_bytes in uploader.uploaded] == [b"png-" + FIRST_PHOTO.encode(), b"late-replacement"]
    assert app.discarded == [FIRST_PHOTO]
