import subprocess
import sys

from pravah_agent.system.package_manager_activity import package_manager_is_running

LOCK_HOLDER_PROGRAM = (
    "import fcntl, sys\n"
    "lock_file = open(sys.argv[1], 'r+b')\n"
    "fcntl.lockf(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
    "print('held', flush=True)\n"
    "sys.stdin.readline()\n"
)


def make_process_directory(tmp_path, processes):
    process_directory = tmp_path / "proc"
    process_directory.mkdir(exist_ok=True)
    for process_id, (process_name, command_line_arguments) in enumerate(processes, start=100):
        process_entry = process_directory / str(process_id)
        process_entry.mkdir(exist_ok=True)
        (process_entry / "comm").write_text(process_name + "\n")
        if command_line_arguments is not None:
            (process_entry / "cmdline").write_bytes(b"\0".join(a.encode() for a in command_line_arguments) + b"\0")
    (process_directory / "self").mkdir(exist_ok=True)
    return process_directory


def test_a_machine_without_the_lock_files_or_processes_is_not_running_a_package_manager(tmp_path):
    process_directory = make_process_directory(tmp_path, [("bash", ["bash"]), ("python3", ["python3", "app.py"])])

    assert package_manager_is_running([tmp_path / "missing"], process_directory) is False


def test_an_unheld_lock_file_is_not_running_a_package_manager(tmp_path):
    lock_path = tmp_path / "lock-frontend"
    lock_path.write_text("")

    assert package_manager_is_running([lock_path], make_process_directory(tmp_path, [])) is False


def test_a_lock_file_held_by_another_process_is_a_running_package_manager(tmp_path):
    lock_path = tmp_path / "lock-frontend"
    lock_path.write_text("")
    holder = subprocess.Popen(
        [sys.executable, "-c", LOCK_HOLDER_PROGRAM, str(lock_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"

        assert package_manager_is_running([lock_path], make_process_directory(tmp_path, [])) is True
    finally:
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(timeout=10)

    assert package_manager_is_running([lock_path], make_process_directory(tmp_path, [])) is False


def test_a_lock_file_that_cannot_be_opened_is_not_a_running_package_manager(tmp_path):
    lock_path = tmp_path / "lock-frontend"
    lock_path.write_text("")
    lock_path.chmod(0)

    try:
        assert package_manager_is_running([lock_path], make_process_directory(tmp_path, [])) is False
    finally:
        lock_path.chmod(0o644)


def test_the_unattended_upgrades_shutdown_helper_alone_is_not_a_running_package_manager(tmp_path):
    process_directory = make_process_directory(tmp_path, [(
        "unattended-upgr",
        ["/usr/bin/python3", "/usr/share/unattended-upgrades/unattended-upgrade-shutdown", "--wait-for-signal"])])

    assert package_manager_is_running([tmp_path / "missing"], process_directory) is False


def test_the_unattended_upgrade_worker_is_a_running_package_manager(tmp_path):
    process_directory = make_process_directory(
        tmp_path, [("unattended-upgr", ["/usr/bin/python3", "/usr/bin/unattended-upgrade", "--debug"])])

    assert package_manager_is_running([tmp_path / "missing"], process_directory) is True


def test_the_unattended_upgrade_worker_run_directly_is_a_running_package_manager(tmp_path):
    process_directory = make_process_directory(tmp_path, [("unattended-upgr", ["/usr/bin/unattended-upgrade"])])

    assert package_manager_is_running([tmp_path / "missing"], process_directory) is True


def test_an_unattended_upgrade_process_with_an_unreadable_command_line_is_skipped(tmp_path):
    process_directory = make_process_directory(tmp_path, [("unattended-upgr", None)])

    assert package_manager_is_running([tmp_path / "missing"], process_directory) is False


def test_a_process_without_a_readable_name_is_skipped(tmp_path):
    process_directory = make_process_directory(tmp_path, [("bash", ["bash"])])
    (process_directory / "100" / "comm").unlink()

    assert package_manager_is_running([tmp_path / "missing"], process_directory) is False


def test_a_running_apt_process_is_a_running_package_manager(tmp_path):
    process_directory = make_process_directory(tmp_path, [("bash", None), ("apt", None)])

    assert package_manager_is_running([tmp_path / "missing"], process_directory) is True


def test_a_running_apt_get_process_is_a_running_package_manager(tmp_path):
    process_directory = make_process_directory(tmp_path, [("apt-get", None)])

    assert package_manager_is_running([tmp_path / "missing"], process_directory) is True


def test_a_running_dpkg_process_is_a_running_package_manager(tmp_path):
    process_directory = make_process_directory(tmp_path, [("dpkg", None)])

    assert package_manager_is_running([tmp_path / "missing"], process_directory) is True
