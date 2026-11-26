"""Wait for the web controller to publish this boot's runtime configuration."""
import json
import time
from .config import RUN

if __name__ == '__main__':
    end = time.monotonic() + 30
    while time.monotonic() < end:
        try:
            json.loads((RUN / 'active-field-rules.json').read_text(encoding='utf-8'))
            if (RUN / 'camera.env').is_file() and (RUN / 'button.sock').exists(): break
        except (OSError, ValueError): pass
        time.sleep(.1)
    else: raise SystemExit('Intake controller runtime configuration is not ready')
