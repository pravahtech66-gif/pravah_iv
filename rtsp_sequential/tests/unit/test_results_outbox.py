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
