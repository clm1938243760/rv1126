"""Cross-process exclusion between HID filling, MSC extraction and USB reconfiguration."""
from contextlib import contextmanager
import os
from pathlib import Path

LOCK_PATH = os.environ.get('GATEWAY_USB_LOCK', '/run/gateway-usb.lock')


@contextmanager
def usb_lock(blocking=True):
    import fcntl
    path = Path(LOCK_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        try: yield handle
        finally: fcntl.flock(handle, fcntl.LOCK_UN)
