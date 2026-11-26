"""Read the installed release identity used by updater health checks."""
from pathlib import Path
import re


def application_version(root=None):
    root = Path(root) if root is not None else Path(__file__).resolve().parents[2]
    version = root/'VERSION'
    if version.is_file(): return version.read_text(encoding='ascii', errors='ignore').strip()
    try: content = (root/'pyproject.toml').read_text(encoding='utf-8')
    except OSError: return 'unknown'
    match = re.search(r'^version\s*=\s*[\"\']([^\"\']+)[\"\']', content, re.MULTILINE)
    return match.group(1) if match else 'unknown'
