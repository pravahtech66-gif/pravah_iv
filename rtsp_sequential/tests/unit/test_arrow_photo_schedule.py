import json

import pytest

from streaming import config as streaming_config
from streaming import results_outbox
from streaming.arrow_photo_interval import save_arrow_photo_interval_minutes
from streaming.arrow_photo_schedule import arrow_photo_is_wanted, offer_arrow_photo, run_photo_name

HALF_HOUR_SECONDS = 1800
ALIGNED_EPOCH_SECONDS = HALF_HOUR_SECONDS * 10000
MINUTE_SECONDS = 60


@pytest.fixture(autouse=True)
def half_hour_interval():
    save_arrow_photo_interval_minutes(30)


def offer_photo_for_run(tmp_path, started_minutes, finished_minutes, content=b"png"):
    source = tmp_path / f"overlay_{started_minutes}.png"
    source.write_bytes(content)
    return offer_arrow_photo(ALIGNED_EPOCH_SECONDS + started_minutes * MINUTE_SECONDS, ALIGNED_EPOCH_SECONDS + finished_minutes * MINUTE_SECONDS, source)


def run_photo_name_started_at_minute(started_minutes):
    return run_photo_name(ALIGNED_EPOCH_SECONDS + started_minutes * MINUTE_SECONDS)


def photo_is_wanted_for_run_started(started_minutes):
    return arrow_photo_is_wanted(ALIGNED_EPOCH_SECONDS + started_minutes * MINUTE_SECONDS)


def schedule_on_disk():
    return json.loads(streaming_config.ARROW_PHOTO_SCHEDULE_PATH.read_text())


def test_with_no_photo_yet_the_first_target_is_the_next_multiple_of_the_interval_and_a_run_is_wanted_from_five_minutes_before_it():
    assert photo_is_wanted_for_run_started(24) is False
    assert photo_is_wanted_for_run_started(25) is True
    assert photo_is_wanted_for_run_started(29) is True


def test_a_run_that_starts_after_a_multiple_of_the_interval_aims_at_the_following_one():
    assert photo_is_wanted_for_run_started(31) is False
    assert photo_is_wanted_for_run_started(54) is False
    assert photo_is_wanted_for_run_started(55) is True


def test_the_first_photo_is_chosen_at_once_when_its_run_finishes_after_the_target(tmp_path):
    assert offer_photo_for_run(tmp_path, 29, 33) == run_photo_name_started_at_minute(29)

    assert results_outbox.list_result_photos(10) == [run_photo_name_started_at_minute(29)]
    assert results_outbox.read_result_photo(run_photo_name_started_at_minute(29)) == b"png"
    assert schedule_on_disk()["last_photo_finished_epoch_seconds"] == ALIGNED_EPOCH_SECONDS + 33 * MINUTE_SECONDS


def test_the_next_target_is_the_chosen_photos_finish_plus_the_interval(tmp_path):
    offer_photo_for_run(tmp_path, 29, 33)

    assert photo_is_wanted_for_run_started(57) is False
    assert photo_is_wanted_for_run_started(58) is True


def test_a_run_that_finishes_before_the_target_is_held_and_not_listed(tmp_path):
    assert offer_photo_for_run(tmp_path, 25, 28) == run_photo_name_started_at_minute(25)

    assert results_outbox.list_result_photos(10) == []
    assert (streaming_config.RESULT_PHOTOS_DIR / (run_photo_name_started_at_minute(25) + ".candidate")).exists()


def test_the_run_finishing_closest_to_the_target_is_chosen_and_a_tie_goes_to_the_earlier_run(tmp_path):
    assert offer_photo_for_run(tmp_path, 24, 28) == run_photo_name_started_at_minute(24)
    assert offer_photo_for_run(tmp_path, 28, 32) is None

    assert results_outbox.list_result_photos(10) == [run_photo_name_started_at_minute(24)]
    assert schedule_on_disk()["last_photo_finished_epoch_seconds"] == ALIGNED_EPOCH_SECONDS + 28 * MINUTE_SECONDS
    assert list(streaming_config.RESULT_PHOTOS_DIR.glob("*.candidate")) == []


def test_a_later_run_that_still_finishes_before_the_target_replaces_the_held_one(tmp_path):
    offer_photo_for_run(tmp_path, 20, 23, b"first")
    assert offer_photo_for_run(tmp_path, 25, 28, b"second") == run_photo_name_started_at_minute(25)

    assert not (streaming_config.RESULT_PHOTOS_DIR / (run_photo_name_started_at_minute(20) + ".candidate")).exists()
    assert (streaming_config.RESULT_PHOTOS_DIR / (run_photo_name_started_at_minute(25) + ".candidate")).read_bytes() == b"second"
    assert results_outbox.list_result_photos(10) == []


def test_a_run_finishing_after_the_target_wins_when_it_is_closer_than_the_held_one(tmp_path):
    offer_photo_for_run(tmp_path, 20, 24, b"held")
    assert offer_photo_for_run(tmp_path, 26, 31, b"after") == run_photo_name_started_at_minute(26)

    assert results_outbox.list_result_photos(10) == [run_photo_name_started_at_minute(26)]
    assert results_outbox.read_result_photo(run_photo_name_started_at_minute(26)) == b"after"
    assert schedule_on_disk()["last_photo_finished_epoch_seconds"] == ALIGNED_EPOCH_SECONDS + 31 * MINUTE_SECONDS


def test_the_held_run_is_chosen_when_the_run_finishing_after_the_target_is_farther(tmp_path):
    offer_photo_for_run(tmp_path, 20, 29, b"held")
    assert offer_photo_for_run(tmp_path, 28, 36, b"after") is None

    assert results_outbox.list_result_photos(10) == [run_photo_name_started_at_minute(20)]
    assert results_outbox.read_result_photo(run_photo_name_started_at_minute(20)) == b"held"


def test_the_next_target_follows_the_interval_saved_now_not_the_one_in_force_when_the_photo_was_chosen(tmp_path):
    save_arrow_photo_interval_minutes(60)
    offer_photo_for_run(tmp_path, 55, 62)
    assert schedule_on_disk()["last_photo_finished_epoch_seconds"] == ALIGNED_EPOCH_SECONDS + 62 * MINUTE_SECONDS
    assert photo_is_wanted_for_run_started(116) is False
    assert photo_is_wanted_for_run_started(117) is True

    save_arrow_photo_interval_minutes(30)

    assert photo_is_wanted_for_run_started(86) is False
    assert photo_is_wanted_for_run_started(87) is True


def test_shortening_the_interval_after_the_new_target_has_passed_makes_the_very_next_run_wanted_and_chosen(tmp_path):
    save_arrow_photo_interval_minutes(60)
    offer_photo_for_run(tmp_path, 55, 60)
    assert photo_is_wanted_for_run_started(101) is False

    save_arrow_photo_interval_minutes(30)

    assert photo_is_wanted_for_run_started(101) is True
    assert offer_photo_for_run(tmp_path, 101, 105) == run_photo_name_started_at_minute(101)
    assert results_outbox.list_result_photos(10) == [run_photo_name_started_at_minute(101), run_photo_name_started_at_minute(55)]
    assert photo_is_wanted_for_run_started(129) is False
    assert photo_is_wanted_for_run_started(130) is True


def test_a_held_run_is_judged_against_the_interval_saved_when_the_next_run_arrives(tmp_path):
    save_arrow_photo_interval_minutes(60)
    offer_photo_for_run(tmp_path, 55, 60)
    offer_photo_for_run(tmp_path, 80, 85)
    assert results_outbox.list_result_photos(10) == [run_photo_name_started_at_minute(55)]
    save_arrow_photo_interval_minutes(30)

    assert offer_photo_for_run(tmp_path, 86, 92) == run_photo_name_started_at_minute(86)

    assert results_outbox.list_result_photos(10) == [run_photo_name_started_at_minute(86), run_photo_name_started_at_minute(55)]


def test_a_held_run_whose_file_is_missing_is_forgotten(tmp_path):
    offer_photo_for_run(tmp_path, 25, 28)
    (streaming_config.RESULT_PHOTOS_DIR / (run_photo_name_started_at_minute(25) + ".candidate")).unlink()

    assert offer_photo_for_run(tmp_path, 29, 33) == run_photo_name_started_at_minute(29)

    assert results_outbox.list_result_photos(10) == [run_photo_name_started_at_minute(29)]


def test_a_damaged_schedule_file_is_treated_as_no_photo_yet(tmp_path):
    streaming_config.ARROW_PHOTO_SCHEDULE_PATH.write_text("not json")

    assert photo_is_wanted_for_run_started(29) is True
    assert offer_photo_for_run(tmp_path, 29, 33) == run_photo_name_started_at_minute(29)


def test_leftover_candidate_files_that_the_schedule_does_not_name_are_removed(tmp_path):
    streaming_config.RESULT_PHOTOS_DIR.mkdir(parents=True)
    (streaming_config.RESULT_PHOTOS_DIR / "run-5.png.candidate").write_bytes(b"orphan")

    offer_photo_for_run(tmp_path, 29, 33)

    assert list(streaming_config.RESULT_PHOTOS_DIR.glob("*.candidate")) == []


def test_the_run_start_time_is_in_the_photo_name_and_so_in_the_report(tmp_path):
    source = tmp_path / "overlay.png"
    source.write_bytes(b"png")
    results_outbox.queue_result_for_report(
        {"batch": 3, "ts": ALIGNED_EPOCH_SECONDS + 33 * MINUTE_SECONDS, "mean_speed": 0.5}, 1.0,
        source,
        ALIGNED_EPOCH_SECONDS + 29 * MINUTE_SECONDS,
    )

    assert results_outbox.list_unreported_results(1)[0]["arrowPhotoName"] == f"run-{ALIGNED_EPOCH_SECONDS + 29 * MINUTE_SECONDS}.png"


def test_a_run_that_loses_to_a_closer_one_reports_no_photo_name_in_its_result(tmp_path):
    first_source = tmp_path / "first.png"
    first_source.write_bytes(b"first")
    second_source = tmp_path / "second.png"
    second_source.write_bytes(b"second")
    results_outbox.queue_result_for_report(
        {"batch": 1, "ts": ALIGNED_EPOCH_SECONDS + 28 * MINUTE_SECONDS, "mean_speed": 0.5}, 1.0,
        first_source, ALIGNED_EPOCH_SECONDS + 24 * MINUTE_SECONDS,
    )
    results_outbox.queue_result_for_report(
        {"batch": 2, "ts": ALIGNED_EPOCH_SECONDS + 32 * MINUTE_SECONDS, "mean_speed": 0.5}, 1.0,
        second_source, ALIGNED_EPOCH_SECONDS + 28 * MINUTE_SECONDS,
    )

    reports_by_batch = {report["batch"]: report for report in results_outbox.list_unreported_results(10)}

    assert reports_by_batch[1]["arrowPhotoName"] == f"run-{ALIGNED_EPOCH_SECONDS + 24 * MINUTE_SECONDS}.png"
    assert "arrowPhotoName" not in reports_by_batch[2]


def test_a_failed_schedule_write_while_settling_never_lists_two_photos_for_one_target(tmp_path, monkeypatch):
    import streaming.arrow_photo_schedule as arrow_photo_schedule
    source = tmp_path / "overlay.png"
    source.write_bytes(b"png")
    real_write = arrow_photo_schedule.write_file_durably

    def failing_schedule_write(destination, content):
        if destination == streaming_config.ARROW_PHOTO_SCHEDULE_PATH:
            raise OSError("disk full")
        real_write(destination, content)

    monkeypatch.setattr(arrow_photo_schedule, "write_file_durably", failing_schedule_write)
    with pytest.raises(OSError):
        offer_arrow_photo(ALIGNED_EPOCH_SECONDS + 29 * MINUTE_SECONDS, ALIGNED_EPOCH_SECONDS + 33 * MINUTE_SECONDS, source)

    assert results_outbox.list_result_photos(10) == []


def test_before_any_photo_the_first_target_stays_where_the_first_run_put_it(tmp_path):
    assert photo_is_wanted_for_run_started(10) is False

    assert photo_is_wanted_for_run_started(31) is True
    assert schedule_on_disk()["first_target_epoch_seconds"] == ALIGNED_EPOCH_SECONDS + 30 * MINUTE_SECONDS
    assert offer_photo_for_run(tmp_path, 31, 35) == run_photo_name_started_at_minute(31)


def test_the_stored_first_target_is_dropped_once_a_photo_is_chosen(tmp_path):
    photo_is_wanted_for_run_started(10)
    offer_photo_for_run(tmp_path, 26, 33)

    assert "first_target_epoch_seconds" not in schedule_on_disk()
