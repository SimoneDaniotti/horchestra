import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Never let a test start a real git fetch of the skills kit.
os.environ.setdefault("HORCHESTRA_KIT_AUTO", "0")
