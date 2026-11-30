"""Make the suite's modules importable by their plain names.

The Python modules are grouped into folders (lab/, collectors/, scenarios/, analysis/, ui/) but
import each other by module name, because several of them also run as stand-alone scripts inside
router namespaces. Every entry point imports this module first:

    sys.path.insert(0, <this folder>)
    import capstone_paths  # noqa: F401
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE_DIRS = ('lab', 'collectors', 'scenarios', 'analysis', 'ui')

for _name in SOURCE_DIRS:
    _path = str(ROOT / _name)
    if _path not in sys.path:
        sys.path.insert(0, _path)

# Where campaign scripts write result lists and run directories (campaigns/common.sh).
OUT = Path(os.environ.get('OUT', '/tmp/overnight'))
RUNS = Path(os.environ.get('RUNS', '/tmp/capstone-inject'))
