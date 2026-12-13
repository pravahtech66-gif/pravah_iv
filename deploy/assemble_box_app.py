import argparse
import pathlib
import shutil
import sys

REPOSITORY_ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE_APP_DIRECTORY = REPOSITORY_ROOT / "rtsp"
OVERLAY_APP_DIRECTORY = REPOSITORY_ROOT / "rtsp_sequential"

EXCLUDED_FROM_BASE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", ".DS_Store", "bin", "recordings", "results", "rtsp_simulator.py"
)
EXCLUDED_FROM_OVERLAY = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")


def assemble_box_app(target_directory: pathlib.Path, include_tests: bool) -> None:
    if target_directory.exists() and any(target_directory.iterdir()):
        raise SystemExit(f"{target_directory} is not empty")
    shutil.copytree(BASE_APP_DIRECTORY, target_directory, ignore=EXCLUDED_FROM_BASE, dirs_exist_ok=True)
    shutil.copytree(OVERLAY_APP_DIRECTORY, target_directory, ignore=EXCLUDED_FROM_OVERLAY, dirs_exist_ok=True)
    if not include_tests:
        shutil.rmtree(target_directory / "tests")


def main(arguments) -> None:
    parser = argparse.ArgumentParser(description="Assemble the box app: rtsp/ with rtsp_sequential/ laid over it")
    parser.add_argument("target_directory", type=pathlib.Path)
    parser.add_argument("--with-tests", action="store_true")
    parsed = parser.parse_args(arguments)
    assemble_box_app(parsed.target_directory, parsed.with_tests)


if __name__ == "__main__":
    main(sys.argv[1:])
