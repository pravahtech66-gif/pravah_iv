import json

import pytest

from streaming import arrow_photo_interval
from streaming import config as streaming_config


def test_the_interval_defaults_to_six_hours_when_nothing_was_saved():
    assert arrow_photo_interval.load_arrow_photo_interval_minutes() == 360


def test_a_saved_interval_is_loaded_back():
    arrow_photo_interval.save_arrow_photo_interval_minutes(90)

    assert arrow_photo_interval.load_arrow_photo_interval_minutes() == 90


def test_a_stored_interval_below_thirty_minutes_is_raised_to_thirty():
    streaming_config.ARROW_PHOTO_INTERVAL_PATH.write_text(json.dumps({"interval_minutes": 5}))

    assert arrow_photo_interval.load_arrow_photo_interval_minutes() == 30


@pytest.mark.parametrize("stored_text", ["not json", "[]", '{"interval_minutes": "60"}', '{"interval_minutes": true}'])
def test_an_unreadable_stored_interval_falls_back_to_the_default(stored_text):
    streaming_config.ARROW_PHOTO_INTERVAL_PATH.write_text(stored_text)

    assert arrow_photo_interval.load_arrow_photo_interval_minutes() == 360


@pytest.mark.parametrize("interval_minutes, is_valid", [
    (29, False), (30, True), (360, True), (1440, True), (0, False), (-30, False), (30.0, False), ("60", False),
    (True, False), (None, False),
])
def test_only_whole_minutes_of_at_least_thirty_are_valid(interval_minutes, is_valid):
    assert arrow_photo_interval.is_valid_arrow_photo_interval_minutes(interval_minutes) is is_valid
