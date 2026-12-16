import logging

import pytest

from pravah_agent.services import clock_sync_monitor

from pravah_agent.services.clock_sync_monitor import (
    CHRONY_TRACKING_COMMAND,
    TIMEDATECTL_SYNC_COMMAND,
    ClockSyncMonitor,
    ClockSyncStatus,
    read_clock_sync_status,
    run_clock_command,
)

CHRONY_SYNCED = """Reference ID    : A9FEA97B (169.254.169.123)
Stratum         : 4
Ref time (UTC)  : Tue Dec 15 10:15:30 2026
System time     : 0.000011782 seconds slow of NTP time
Last offset     : -0.000005201 seconds
RMS offset      : 0.000020431 seconds
Frequency       : 12.345 ppm fast
Leap status     : Normal
"""

CHRONY_UNSYNCED = """Reference ID    : 00000000 ()
Stratum         : 0
Ref time (UTC)  : Thu Jan 01 00:00:00 1970
System time     : 0.000000000 seconds fast of NTP time
Leap status     : Not synchronised
"""

CHRONY_LARGE_OFFSET = CHRONY_SYNCED.replace("0.000011782 seconds slow", "7.250000000 seconds fast")


def answer_commands(answers):
    def run_command(command):
        return answers.get(tuple(command))
    return run_command


def chrony_answers(chrony_tracking_text):
    return answer_commands({tuple(CHRONY_TRACKING_COMMAND): chrony_tracking_text})


def test_a_synced_clock_is_read_from_chrony_with_its_signed_offset():
    status = read_clock_sync_status(chrony_answers(CHRONY_SYNCED))

    assert status == ClockSyncStatus(synced=True, offset_seconds=pytest.approx(-0.000011782), source_command="chronyc")


def test_a_synced_clock_logs_no_warning(caplog):
    with caplog.at_level(logging.INFO):
        ClockSyncMonitor(chrony_answers(CHRONY_SYNCED)).check_clock_sync()

    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_an_unsynced_clock_logs_a_warning(caplog):
    status = ClockSyncMonitor(chrony_answers(CHRONY_UNSYNCED)).check_clock_sync()

    assert status.synced is False
    assert any("not synced" in record.getMessage() for record in caplog.records if record.levelno == logging.WARNING)


def test_a_large_offset_logs_a_warning(caplog):
    status = ClockSyncMonitor(chrony_answers(CHRONY_LARGE_OFFSET)).check_clock_sync()

    assert status.offset_seconds == pytest.approx(7.25)
    assert any("+7.250 s off" in record.getMessage() for record in caplog.records if record.levelno == logging.WARNING)


def test_without_chrony_timedatectl_is_asked():
    run_command = answer_commands({tuple(TIMEDATECTL_SYNC_COMMAND): "NTPSynchronized=yes\n"})

    assert read_clock_sync_status(run_command) == ClockSyncStatus(True, None, "timedatectl")


def test_timedatectl_reporting_no_sync_logs_a_warning(caplog):
    run_command = answer_commands({tuple(TIMEDATECTL_SYNC_COMMAND): "NTPSynchronized=no\n"})

    status = ClockSyncMonitor(run_command).check_clock_sync()

    assert status.synced is False
    assert any(record.levelno == logging.WARNING for record in caplog.records)


def test_without_either_tool_it_logs_once_and_does_not_fail(caplog):
    monitor = ClockSyncMonitor(answer_commands({}))

    assert monitor.check_clock_sync() is None
    assert monitor.check_clock_sync() is None

    uncheckable_warnings = [record for record in caplog.records if "cannot be checked" in record.getMessage()]
    assert len(uncheckable_warnings) == 1


def test_a_missing_command_reads_as_no_answer():
    assert run_clock_command(["pravah-no-such-command-for-tests"]) is None


class StopTheLoop(BaseException):
    pass


def test_an_unexpected_failure_is_logged_with_its_traceback_and_the_checks_go_on(caplog, monkeypatch):
    attempted_commands = []

    def fail_every_time(command):
        attempted_commands.append(command)
        raise ValueError("unexpected output")

    sleeps = []

    def stop_after_two_sleeps(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise StopTheLoop()

    monkeypatch.setattr(clock_sync_monitor.time, "sleep", stop_after_two_sleeps)

    with pytest.raises(StopTheLoop):
        ClockSyncMonitor(fail_every_time)._check_clock_sync_forever()

    assert len(attempted_commands) == 2
    failures = [record for record in caplog.records if "clock check failed" in record.getMessage()]
    assert len(failures) == 2
    assert all(record.exc_info is not None for record in failures)
