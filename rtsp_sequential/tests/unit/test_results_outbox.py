import json

import pytest

from streaming import config as streaming_config
from streaming import results_outbox

OK_RESULT = {
    "batch": 7, "ts": 1796669777.5, "mean_speed": 0.52, "median_speed": 0.5, "max_speed": 0.91,
    "fitness_score": 0.93, "fitness_status": "ok", "fitness_reasons": [],
}
CAMERA_MOVED_RESULT = {
    "batch": 8, "ts": 1796669837.0, "mean_speed": None, "median_speed": None, "max_speed": None,
    "fitness_score": 0.1, "fitness_status": "invalid", "fitness_reasons": ["scene shifted"],
}


def test_a_queued_result_is_reported_in_the_contract_shape():
    result_id = results_outbox.queue_result_for_report(OK_RESULT, 1.234)

    reports = results_outbox.list_unreported_results(10)
    assert reports == [{
        "resultId": result_id,
        "batch": 7,
        "measuredAt": "2026-12-07T18:56:17.500Z",
        "status": "ok",
        "meanSpeed": 0.52,
        "medianSpeed": 0.5,
        "maxSpeed": 0.91,
        "fitnessScore": 0.93,
        "fitnessStatus": "ok",
        "fitnessReasons": [],
        "waterSurfaceElevation": 1.234,
    }]


def test_a_camera_moved_result_has_that_status_and_null_speeds():
    results_outbox.queue_result_for_report(CAMERA_MOVED_RESULT, 1.0)

    report = results_outbox.list_unreported_results(10)[0]
    assert report["status"] == "camera_moved"
    assert report["meanSpeed"] is None
    assert report["fitnessReasons"] == ["scene shifted"]


def test_a_result_without_fitness_fields_reports_them_as_null():
    results_outbox.queue_result_for_report(
        {"batch": 1, "ts": 1796669777.0, "mean_speed": 0.4, "median_speed": 0.4, "max_speed": 0.5}, None
    )

    report = results_outbox.list_unreported_results(10)[0]
    assert report["status"] == "ok"
    assert report["fitnessStatus"] is None
    assert report["waterSurfaceElevation"] is None


def test_every_result_gets_its_own_id():
    first = results_outbox.queue_result_for_report(OK_RESULT, 1.0)
    second = results_outbox.queue_result_for_report(OK_RESULT, 1.0)

    assert first != second


def test_results_are_listed_oldest_first_and_limited(monkeypatch):
    queued_ids = []
    for batch in range(5):
        queued_ids.append(results_outbox.queue_result_for_report({**OK_RESULT, "batch": batch}, 1.0))
        report_path = streaming_config.RESULTS_OUTBOX_DIR / f"{queued_ids[-1]}.json"
        import os
        os.utime(report_path, (1000 + batch, 1000 + batch))

    reports = results_outbox.list_unreported_results(3)

    assert [report["batch"] for report in reports] == [0, 1, 2]


def test_an_acknowledged_result_is_removed():
    result_id = results_outbox.queue_result_for_report(OK_RESULT, 1.0)

    assert results_outbox.acknowledge_result(result_id) is True

    assert results_outbox.list_unreported_results(10) == []


def test_acknowledging_twice_or_an_unknown_id_is_false():
    result_id = results_outbox.queue_result_for_report(OK_RESULT, 1.0)
    results_outbox.acknowledge_result(result_id)

    assert results_outbox.acknowledge_result(result_id) is False
    assert results_outbox.acknowledge_result("0" * 32) is False


@pytest.mark.parametrize("result_id", ["../etc/passwd", "abc", "A" * 32, "", "0" * 31 + "/"])
def test_an_id_that_is_not_a_result_id_never_touches_the_disk(result_id):
    assert results_outbox.acknowledge_result(result_id) is False


def test_only_the_newest_results_are_kept(monkeypatch):
    monkeypatch.setattr(streaming_config, "RESULTS_OUTBOX_MAX_COUNT", 3)
    import os
    for batch in range(5):
        result_id = results_outbox.queue_result_for_report({**OK_RESULT, "batch": batch}, 1.0)
        report_path = streaming_config.RESULTS_OUTBOX_DIR / f"{result_id}.json"
        os.utime(report_path, (1000 + batch, 1000 + batch))

    assert [report["batch"] for report in results_outbox.list_unreported_results(10)] == [2, 3, 4]


def test_an_unreadable_file_is_skipped():
    results_outbox.queue_result_for_report(OK_RESULT, 1.0)
    (streaming_config.RESULTS_OUTBOX_DIR / ("f" * 32 + ".json")).write_text("{broken")

    assert len(results_outbox.list_unreported_results(10)) == 1


def test_nothing_queued_lists_empty():
    assert results_outbox.list_unreported_results(10) == []


def test_a_queued_result_is_flushed_to_disk_before_it_counts_as_queued(monkeypatch):
    synced_descriptors = []
    real_fsync = results_outbox.os.fsync
    monkeypatch.setattr(results_outbox.os, "fsync", lambda descriptor: (synced_descriptors.append(descriptor), real_fsync(descriptor)))
    results_outbox.queue_result_for_report(OK_RESULT, 1.0)
    assert len(synced_descriptors) == 2



def test_results_can_be_listed_newest_first():
    import os
    for batch in range(5):
        result_id = results_outbox.queue_result_for_report({**OK_RESULT, "batch": batch}, 1.0)
        os.utime(streaming_config.RESULTS_OUTBOX_DIR / f"{result_id}.json", (1000 + batch, 1000 + batch))

    reports = results_outbox.list_unreported_results(3, newest_first=True)

    assert [report["batch"] for report in reports] == [4, 3, 2]


def make_photo(tmp_path, content=b"png-bytes"):
    source = tmp_path / "overlay.png"
    source.write_bytes(content)
    return source


SIX_HOUR_SLOT_SECONDS = 21600
INTERVAL_START_SECONDS = SIX_HOUR_SLOT_SECONDS * 100


def result_measured_at(measured_at_epoch_seconds, batch=0):
    return {**OK_RESULT, "ts": measured_at_epoch_seconds, "batch": batch}


def queue_photo_measured_at(tmp_path, measured_at_epoch_seconds, content=b"png-bytes"):
    results_outbox.queue_result_for_report(
        result_measured_at(measured_at_epoch_seconds), 1.0, make_photo(tmp_path, content)
    )
    return f"{int(measured_at_epoch_seconds // SIX_HOUR_SLOT_SECONDS) * SIX_HOUR_SLOT_SECONDS}-360.png"


def set_now(monkeypatch, now_epoch_seconds):
    monkeypatch.setattr(results_outbox.time, "time", lambda: now_epoch_seconds)


def test_a_result_with_a_photo_stores_it_under_its_slot_name_and_names_it_in_the_report(tmp_path):
    results_outbox.queue_result_for_report(OK_RESULT, 1.0, make_photo(tmp_path))

    report = results_outbox.list_unreported_results(1)[0]

    slot_start = int(OK_RESULT["ts"] // SIX_HOUR_SLOT_SECONDS) * SIX_HOUR_SLOT_SECONDS
    assert report["arrowPhotoName"] == f"{slot_start}-360.png"
    assert results_outbox.read_result_photo(report["arrowPhotoName"]) == b"png-bytes"


def test_a_result_without_a_photo_reports_no_photo_name():
    results_outbox.queue_result_for_report(OK_RESULT, 1.0)

    assert "arrowPhotoName" not in results_outbox.list_unreported_results(1)[0]


def test_a_photo_that_cannot_be_stored_does_not_stop_the_result_being_queued(tmp_path):
    results_outbox.queue_result_for_report(OK_RESULT, 1.0, tmp_path / "missing.png")

    report = results_outbox.list_unreported_results(1)[0]

    assert "arrowPhotoName" not in report
    assert results_outbox.list_result_photos(10) == []


def test_two_results_in_the_same_slot_report_the_same_photo_name(tmp_path):
    results_outbox.queue_result_for_report(result_measured_at(INTERVAL_START_SECONDS + 100, 1), 1.0, make_photo(tmp_path))
    results_outbox.queue_result_for_report(result_measured_at(INTERVAL_START_SECONDS + 9000, 2), 1.0, make_photo(tmp_path, b"newer"))

    reports = results_outbox.list_unreported_results(10)

    assert len({report["arrowPhotoName"] for report in reports}) == 1
    assert len(list(streaming_config.RESULT_PHOTOS_DIR.glob("*.png"))) == 1


def test_results_in_different_slots_report_different_photo_names(tmp_path):
    first_name = queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + 100)
    second_name = queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + SIX_HOUR_SLOT_SECONDS + 100)

    assert first_name != second_name


def test_whether_a_slot_has_ended_comes_from_its_name_not_the_file_time(tmp_path, monkeypatch):
    import os
    photo_name = queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + 100)
    far_future_seconds = INTERVAL_START_SECONDS + 50 * SIX_HOUR_SLOT_SECONDS
    os.utime(streaming_config.RESULT_PHOTOS_DIR / photo_name, (far_future_seconds, far_future_seconds))
    set_now(monkeypatch, INTERVAL_START_SECONDS + SIX_HOUR_SLOT_SECONDS + 1)

    assert results_outbox.list_result_photos(10) == [photo_name]


def test_a_late_clip_in_an_ended_slot_replaces_that_slots_photo(tmp_path, monkeypatch):
    photo_name = queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + 100, b"first")
    set_now(monkeypatch, INTERVAL_START_SECONDS + SIX_HOUR_SLOT_SECONDS + 500)

    replaced_name = queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + 200, b"late")

    assert replaced_name == photo_name
    assert results_outbox.read_result_photo(photo_name) == b"late"
    assert results_outbox.list_result_photos(10) == [photo_name]


def test_photos_are_listed_newest_first_and_limited(tmp_path, monkeypatch):
    names = [queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + index * SIX_HOUR_SLOT_SECONDS + 100) for index in range(3)]
    set_now(monkeypatch, INTERVAL_START_SECONDS + 10 * SIX_HOUR_SLOT_SECONDS)

    assert results_outbox.list_result_photos(2) == [names[2], names[1]]


def test_a_discarded_photo_is_gone_and_discarding_twice_is_false(tmp_path):
    results_outbox.queue_result_for_report(OK_RESULT, 1.0, make_photo(tmp_path))
    photo_name = results_outbox.list_unreported_results(1)[0]["arrowPhotoName"]

    assert results_outbox.discard_result_photo(photo_name) is True
    assert results_outbox.discard_result_photo(photo_name) is False
    assert results_outbox.read_result_photo(photo_name) is None


@pytest.mark.parametrize(
    "photo_name",
    ["../etc/passwd", "a.png", "x" * 32 + ".png", ("a" * 32) + ".jpg", "100-360.jpg", "-360.png", "../100-360.png", "1234567890123-360.png"],
)
def test_a_name_that_is_not_a_photo_name_never_touches_the_disk(photo_name):
    assert results_outbox.read_result_photo(photo_name) is None
    assert results_outbox.discard_result_photo(photo_name) is False


def test_only_the_newest_photos_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(streaming_config, "RESULT_PHOTOS_MAX_COUNT", 2)
    names = [queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + index * SIX_HOUR_SLOT_SECONDS + 100) for index in range(3)]
    set_now(monkeypatch, INTERVAL_START_SECONDS + 10 * SIX_HOUR_SLOT_SECONDS)

    assert results_outbox.list_result_photos(10) == [names[2], names[1]]


def test_a_photo_of_the_interval_still_running_is_not_listed_yet(tmp_path, monkeypatch):
    photo_name = queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + 100)
    set_now(monkeypatch, INTERVAL_START_SECONDS + SIX_HOUR_SLOT_SECONDS - 1)

    assert results_outbox.list_result_photos(10) == []
    assert results_outbox.read_result_photo(photo_name) == b"png-bytes"


def test_a_photo_is_listed_from_the_second_its_interval_ends(tmp_path, monkeypatch):
    photo_name = queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + 100)
    set_now(monkeypatch, INTERVAL_START_SECONDS + SIX_HOUR_SLOT_SECONDS)

    assert results_outbox.list_result_photos(10) == [photo_name]


def test_an_interval_without_photos_lists_nothing_and_carries_nothing_over(monkeypatch):
    set_now(monkeypatch, INTERVAL_START_SECONDS + 3 * SIX_HOUR_SLOT_SECONDS)

    assert results_outbox.list_result_photos(10) == []


def test_the_saved_interval_decides_which_photos_share_a_slot(tmp_path, monkeypatch):
    from streaming.arrow_photo_interval import save_arrow_photo_interval_minutes
    save_arrow_photo_interval_minutes(30)
    results_outbox.queue_result_for_report(result_measured_at(INTERVAL_START_SECONDS + 100), 1.0, make_photo(tmp_path))
    results_outbox.queue_result_for_report(result_measured_at(INTERVAL_START_SECONDS + 1800 + 100), 1.0, make_photo(tmp_path))
    set_now(monkeypatch, INTERVAL_START_SECONDS + 2 * 1800 + 5)

    assert results_outbox.list_result_photos(10) == [
        f"{INTERVAL_START_SECONDS + 1800}-30.png",
        f"{INTERVAL_START_SECONDS}-30.png",
    ]


def test_changing_the_interval_leaves_the_existing_photo_files_alone(tmp_path, monkeypatch):
    from streaming.arrow_photo_interval import save_arrow_photo_interval_minutes
    old_name = queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + 100, b"six-hour")
    save_arrow_photo_interval_minutes(30)
    new_name = f"{INTERVAL_START_SECONDS}-30.png"
    results_outbox.queue_result_for_report(result_measured_at(INTERVAL_START_SECONDS + 100), 1.0, make_photo(tmp_path, b"half-hour"))
    set_now(monkeypatch, INTERVAL_START_SECONDS + 2 * SIX_HOUR_SLOT_SECONDS)

    assert results_outbox.read_result_photo(old_name) == b"six-hour"
    assert results_outbox.read_result_photo(new_name) == b"half-hour"
    assert set(results_outbox.list_result_photos(10)) == {old_name, new_name}


def test_a_photo_stored_under_an_old_result_id_name_is_still_listed_read_and_discarded(monkeypatch):
    streaming_config.RESULT_PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
    old_name = "c" * 32 + ".png"
    (streaming_config.RESULT_PHOTOS_DIR / old_name).write_bytes(b"old")

    assert results_outbox.list_result_photos(10) == [old_name]
    assert results_outbox.read_result_photo(old_name) == b"old"
    assert results_outbox.discard_result_photo(old_name) is True
    assert results_outbox.list_result_photos(10) == []


def test_a_discard_with_the_content_that_was_read_removes_the_photo(tmp_path):
    import hashlib
    results_outbox.queue_result_for_report(OK_RESULT, 1.0, make_photo(tmp_path, b"read-this"))
    photo_name = results_outbox.list_unreported_results(1)[0]["arrowPhotoName"]

    assert results_outbox.discard_result_photo(photo_name, hashlib.sha256(b"read-this").hexdigest()) is True
    assert results_outbox.read_result_photo(photo_name) is None


def test_a_discard_is_refused_when_a_late_clip_replaced_the_photo_after_it_was_read(tmp_path):
    import hashlib
    results_outbox.queue_result_for_report(OK_RESULT, 1.0, make_photo(tmp_path, b"read-this"))
    photo_name = results_outbox.list_unreported_results(1)[0]["arrowPhotoName"]
    sha256_of_what_was_read = hashlib.sha256(results_outbox.read_result_photo(photo_name)).hexdigest()
    results_outbox.queue_result_for_report(OK_RESULT, 1.0, make_photo(tmp_path, b"late-replacement"))

    with pytest.raises(results_outbox.ResultPhotoChangedError):
        results_outbox.discard_result_photo(photo_name, sha256_of_what_was_read)

    assert results_outbox.read_result_photo(photo_name) == b"late-replacement"


def test_a_discard_with_content_of_an_unknown_photo_is_false(tmp_path):
    assert results_outbox.discard_result_photo("100-360.png", "0" * 64) is False


def test_a_photo_stamped_more_than_one_interval_ahead_of_the_clock_is_listed_instead_of_hidden(tmp_path, monkeypatch):
    photo_name = queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + 3 * SIX_HOUR_SLOT_SECONDS + 100)
    set_now(monkeypatch, INTERVAL_START_SECONDS + 100)

    assert results_outbox.list_result_photos(10) == [photo_name]


def test_a_photo_of_the_next_interval_ahead_of_the_clock_is_still_waiting(tmp_path, monkeypatch):
    queue_photo_measured_at(tmp_path, INTERVAL_START_SECONDS + SIX_HOUR_SLOT_SECONDS + 100)
    set_now(monkeypatch, INTERVAL_START_SECONDS + 100)

    assert results_outbox.list_result_photos(10) == []
