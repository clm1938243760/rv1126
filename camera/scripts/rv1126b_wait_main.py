#!/usr/bin/env python3
"""Start selfpath only after the native mainpath has produced a fresh detection."""
import json
from pathlib import Path
import time

path = Path('/run/rv1126b-gateway/live-detection.json')
deadline = time.monotonic() + 25
while time.monotonic() < deadline:
    try:
        with path.open() as stream:
            value = json.load(stream)
        if value.get('sequence', 0) > 0 and time.time() - path.stat().st_mtime < 1:
            break
    except (OSError, ValueError):
        pass
    time.sleep(.2)
else:
    raise SystemExit('CSI1 main capture did not become ready')
