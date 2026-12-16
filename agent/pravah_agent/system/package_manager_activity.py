import errno
import fcntl
import pathlib
from typing import Iterable, List, Optional

PACKAGE_MANAGER_LOCK_PATHS = (
    pathlib.Path("/var/lib/dpkg/lock-frontend"),
    pathlib.Path("/var/lib/dpkg/lock"),
)
PACKAGE_MANAGER_PROCESS_NAMES = frozenset({"apt", "apt-get", "dpkg"})
UNATTENDED_UPGRADE_PROCESS_NAME = "unattended-upgr"
UNATTENDED_UPGRADE_WORKER_SCRIPT_NAME = "unattended-upgrade"
INTERPRETER_NAME_PREFIXES = ("python", "perl", "sh", "bash", "dash")
PROCESS_DIRECTORY = pathlib.Path("/proc")


def package_manager_is_running(
    lock_paths: Iterable[pathlib.Path] = PACKAGE_MANAGER_LOCK_PATHS,
    process_directory: pathlib.Path = PROCESS_DIRECTORY,
) -> bool:
    return any(_lock_is_held(lock_path) for lock_path in lock_paths) or _package_manager_process_exists(
        process_directory)


def _lock_is_held(lock_path: pathlib.Path) -> bool:
    try:
        lock_file = open(lock_path, "rb")
    except OSError:
        return False
    with lock_file:
        try:
            fcntl.lockf(lock_file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as failure:
            return failure.errno in (errno.EACCES, errno.EAGAIN)
        fcntl.lockf(lock_file, fcntl.LOCK_UN)
    return False


def _package_manager_process_exists(process_directory: pathlib.Path) -> bool:
    try:
        process_entries = list(process_directory.iterdir())
    except OSError:
        return False
    for process_entry in process_entries:
        if not process_entry.name.isdigit():
            continue
        try:
            process_name = (process_entry / "comm").read_text().strip()
        except OSError:
            continue
        if process_name in PACKAGE_MANAGER_PROCESS_NAMES:
            return True
        if process_name == UNATTENDED_UPGRADE_PROCESS_NAME and _is_unattended_upgrade_worker(process_entry):
            return True
    return False


def _is_unattended_upgrade_worker(process_entry: pathlib.Path) -> bool:
    try:
        command_line_bytes = (process_entry / "cmdline").read_bytes()
    except OSError:
        return False
    script_name = _read_script_name(command_line_bytes)
    return script_name == UNATTENDED_UPGRADE_WORKER_SCRIPT_NAME


def _read_script_name(command_line_bytes: bytes) -> Optional[str]:
    arguments: List[str] = [
        argument.decode("utf-8", "replace") for argument in command_line_bytes.split(b"\0") if argument]
    if not arguments:
        return None
    first_name = pathlib.PurePosixPath(arguments[0]).name
    if not first_name.startswith(INTERPRETER_NAME_PREFIXES):
        return first_name
    for argument in arguments[1:]:
        if not argument.startswith("-"):
            return pathlib.PurePosixPath(argument).name
    return None
