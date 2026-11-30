"""Read the result lists that the campaign scripts append to.

Each finished run adds one line:

    ### <label> key=value ... <run id> <pytest result> min MemAvailable <kB> kB wall <s>s [STOPPED]

The run id is the 12-hex-digit name of the run directory. Other lines (comments, "LIST DONE")
are skipped.
"""
import re
from pathlib import Path

RUN_ID = re.compile(r'[0-9a-f]{12}')


def read(path):
    """One dict per run line: label, run (id or None), fields (the key=value words) and text."""
    path = Path(path)
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        if not line.startswith('### '):
            continue
        parts = line.split()
        fields = dict(p.split('=', 1) for p in parts[2:] if '=' in p)
        run = next((p for p in parts[2:] if RUN_ID.fullmatch(p)), None)
        rows.append(dict(label=parts[1], run=run, fields=fields, text=line))
    return rows


def pytest_status(text):
    """The pytest outcome words of a result line, for example "10 passed, 1 skipped"."""
    found = re.search(r'\d+ (passed|failed)[^=]*?(?= in |  |$)', text)
    return found.group(0).strip() if found else ''
