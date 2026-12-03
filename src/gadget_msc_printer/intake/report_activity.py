from pathlib import Path
import time

from ..config import atomic_write_text
from .config import RUN

RECEIVE_SECONDS = 7
RESULT_SECONDS = 12
SOURCES = ('msc', 'printer')


def note_receiving(source):
    try:
        if RUN.is_dir():
            atomic_write_text(RUN / f'report-{source}.time', str(time.time()), 0o600)
    except OSError:
        pass


def last_received(run=RUN):
    timestamps = [0.0]
    for source in SOURCES:
        try:
            timestamps.append(float(Path(run, f'report-{source}.time').read_text()))
        except (OSError, ValueError):
            pass
    return max(timestamps)


def notification(status, now):
    if not status.get('report_enabled'):
        return ''
    report = status.get('report', {})
    job = report.get('activity') or {}
    stage = job.get('status')
    received = report.get('received_at', 0)
    updated = job.get('updated_at', 0)
    if report.get('upload_enabled') and stage == 'uploading':
        return 'uploading'
    if (report.get('upload_enabled') and updated >= received and 0 <= now - updated < RESULT_SECONDS):
        if stage == 'uploaded':
            return 'success'
        if stage == 'awaiting_selection':
            return 'awaiting_selection'
        if stage in ('retry_wait', 'exhausted'):
            if stage == 'exhausted' and '已审核' in str(job.get('last_error', '')):
                return 'audited'
            if stage == 'exhausted' and '待人工匹配' in str(job.get('last_error', '')):
                return 'unmatched'
            return 'failed'
    return 'receiving' if 0 <= now - received < RECEIVE_SECONDS else ''
