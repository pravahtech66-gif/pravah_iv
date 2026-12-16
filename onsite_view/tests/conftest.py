import pathlib
import sys

ONSITE_VIEW_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(ONSITE_VIEW_DIR) not in sys.path:
    sys.path.insert(0, str(ONSITE_VIEW_DIR))
