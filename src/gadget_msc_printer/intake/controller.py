from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import time
from types import SimpleNamespace

from ..config import atomic_write_text, has_hid, load_config, resolve_udc_device
from .hid import HidOutput
from ..usb_lock import usb_lock
from .config import BUSY, RUN, ConfigStore, active_mode_profile, active_profile, active_qr_profile, is_qr_query_mode, validate
from .hid_scanner import HidScannerReader
from .history import History
from .geometry import capture_overlay
from .pinyin import to_pinyin
from .qr_query import (
    decode_codes_from_jpeg,
    extract_candidates,
    map_record_to_fields,
    query_api_for_code,
    query_code_for_test,
    scan_and_query_codes,
    scan_and_query_jpeg,
)
from .screen_guard import ScreenGuardManager, apply_action_offset

LOGGER = logging.getLogger(__name__)
LOOP_INTERVAL_SECONDS = 0.2
OBSERVE_STALE_SECONDS = 0.6
STATUS_HEARTBEAT_SECONDS = 1.0
CAMERA_SERVICE = 'rv1126b-gateway-camera.service'
PREVIEW_SERVICE = 'rv1126b-gateway-preview.service'


def read_json(path, default=None):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else default
    except (OSError, ValueError): return default


def normalize_gender(value):
    text = str(value or '').strip().lower()
    if text in ('男', '男性', 'm', 'male', '1'):
        return 'male'
    if text in ('女', '女性', 'f', 'female', '2'):
        return 'female'
    return ''


class IntakeController:
    def __init__(self, gateway_config_path, data_dir, run=RUN, store=None, report_provider=None):
        self.gateway_config_path = Path(gateway_config_path)
        self.run = Path(run)
        self.run.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.store = store or ConfigStore(self.gateway_config_path.with_name('recognition.json'))
        self.config = self.store.load()
        self.history = History(Path(data_dir) / 'recognition.sqlite3')
        self.screen_guard = ScreenGuardManager(Path(data_dir) / 'screen_guard')
        self.screen_guard.sync_warm_state(self.config.get('screen_guard', {}))
        self.phase = 'starting'
        self.reason = ''
        self.capture_id = ''
        self.fields = {}
        self.timings = {}
        self.invalid = set()
        self.absent_since = None
        self.entry_task = None
        self.loop_task = None
        self.sock = None
        self.trigger = 0
        self.cancel_generation = 0
        self.ready_at = float('inf')
        self.last_button_sequence = -1
        self.live = {}
        self.missing_fields = []
        self.conflict_fields = []
        self.last_observed_at = float('-inf')
        self.camera_ready = False
        self.report_provider = report_provider or (lambda: {})
        self._report_status = {}
        self._report_check_at = 0.0
        self._closed = False
        self._overlay_stamp = None
        self._overlay = {'capture_roi': [], 'ocr_polygons': []}
        self._control_text = ''
        self._schema_text = ''
        self._latest_stage = ''
        self._stopping = False
        self._manual_requested_at = 0.0
        self.scanned_code = ''
        self.qr_polygons = []
        self.qr_engine = ''
        self._qr_task = None
        self._qr_last_mtime = None
        self._qr_last_native_mtime = None
        self._qr_last_scan_at = 0.0
        self._qr_absent_since = None
        self._qr_last_queried_code = ''
        self._qr_last_failed_at = 0.0
        self._qr_not_found_cache = {}
        self._qr_error_cache = {}
        self._qr_manual_pending = False
        self._qr_once_trigger = 0
        self._qr_accepted_wake = 0
        self._qr_once_in_flight = False
        self._qr_scanning = False
        self._qr_scan_started_at = 0.0
        self._sg_probe_task = None
        self._sg_last_probe_at = 0.0
        self._sg_checking = False
        self._sg_probe_state = ''
        self._sg_probe_reason = ''
        self._sg_probe_updated_at = 0.0
        self._sg_probe_capture_id = ''
        self.qr_decoder = decode_codes_from_jpeg
        self.qr_querier = query_api_for_code
        self._loop = None
        self._service_lock = None
        self._camera_settle_task = None
        self._last_status_payload = None
        self._last_status_write_at = 0.0
        self._button_cache_stamp = None
        self._button_cache_value = {}
        self._hid_scan_task = None
        self._hid_scan_seq = 0
        self.hid_scanner = HidScannerReader(
            self._on_hid_scanner_code_threadsafe,
            button_status_path=self.run / 'button.json',
        )
        self._sync_hid_scanner()
        logging.getLogger('gadget_msc_printer.hid_runtime.hid_output').disabled = True
        self.publish_control()

    def _sync_hid_scanner(self):
        active = bool(self.config.get('enabled', True)) and self.config.get('source_mode', 'ocr') == 'hid_scanner'
        device = str(self.config.get('hid_scanner', {}).get('device') or 'auto')
        self.hid_scanner.sync_config(active, device)

    def _on_hid_scanner_code_threadsafe(self, raw_code: str, scanned_at: float) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._schedule_hid_scanner_code, raw_code, scanned_at)

    def _schedule_hid_scanner_code(self, raw_code: str, scanned_at: float) -> None:
        if self._stopping or self._closed:
            return
        if self.config.get('source_mode', 'ocr') != 'hid_scanner' or not self.config.get('enabled', True):
            return
        if self.phase == 'entering':
            return
        self._hid_scan_seq += 1
        seq = self._hid_scan_seq
        self._hid_scan_task = asyncio.create_task(self.handle_hid_scanner_code(raw_code, scanned_at, seq=seq))

    def publish_control(self):
        profile = active_profile(self.config)
        region = profile['region']
        ocr_active = self.config['enabled'] and self.config.get('source_mode', 'ocr') == 'ocr' and self.phase != 'entering'
        qr_active = self.config['enabled'] and self.config.get('source_mode', 'ocr') == 'qr_api' and self.phase != 'entering'
        qr_filling = self.config['enabled'] and self.config.get('source_mode', 'ocr') == 'qr_api' and self.phase == 'entering'
        qr_include_barcodes = bool(self.config.get('qr_api', {}).get('include_barcodes', False))
        values = {
            'RECOGNITION_ENABLED': int(ocr_active),
            'QR_SCAN_ENABLED': int(qr_active),
            'QR_FILLING': int(qr_filling),
            'QR_INCLUDE_BARCODES': int(qr_include_barcodes),
            'QR_SCAN_ONCE_TRIGGER': self._qr_once_trigger,
            'QR_ACCEPTED_WAKE': self._qr_accepted_wake,
            'QR_STATIC_TIMEOUT_MS': 1200,
            'RECOGNITION_MANUAL': int(self.config['mode'] == 'manual'),
            'MANUAL_TRIGGER': self.trigger,
            'CANCEL_GENERATION': self.cancel_generation,
            'PAPER_REMOVAL_MS': round(self.config['removal_seconds'] * 1000),
            'OCR_ROTATION': profile['ocr_rotation'], 'OCR_DOCUMENT_LONG_SIDE': profile['document_long_side'],
            'OCR_REGION_LEFT': region['left'], 'OCR_REGION_RIGHT': region['right'],
            'OCR_REGION_TOP': region['top'], 'OCR_REGION_BOTTOM': region['bottom'],
        }
        text = ''.join(f'{k}={v}\n' for k, v in values.items())
        schema = json.dumps({'schema_revision': self.config['schema_revision'], 'profile_id': profile['id'], 'fields': profile['fields'],
                             'derived_fields': profile['derived_fields']}, ensure_ascii=False)
        if schema != self._schema_text:
            atomic_write_text(self.run / 'active-field-rules.json', schema, 0o600)
            self._schema_text = schema
        if text != self._control_text:
            atomic_write_text(self.run / 'camera.env', text, 0o600)
            self._control_text = text

    def _read_button_status(self):
        path = self.run / 'button.json'
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            self._button_cache_stamp = None
            self._button_cache_value = {}
            return {}
        if stamp != self._button_cache_stamp:
            self._button_cache_value = read_json(path, {})
            self._button_cache_stamp = stamp
        return copy.deepcopy(self._button_cache_value)

    def _update_qr_scanning_state(self):
        qr_mode = self.config.get('source_mode', 'ocr') == 'qr_api'
        can_scan = qr_mode and bool(self.config['enabled']) and self.camera_ready and self.phase not in ('disabled', 'entering')
        # Reflect strictly whether the native RGA + RKNN + decode QR pipeline is actively running.
        active = can_scan and (
            self.live.get('reason') == 'qr_mode_live'
            or self._qr_once_in_flight
        )
        if active and not self._qr_scanning:
            self._qr_scan_started_at = time.time()
        elif not active:
            self._qr_scan_started_at = 0.0
        self._qr_scanning = active

    def snapshot(self):
        self._update_qr_scanning_state()
        profile = active_mode_profile(self.config)
        ocr_path = self.run/'native-ocr.json'
        try: stamp = (self.capture_id, ocr_path.stat().st_mtime_ns)
        except OSError: stamp = (self.capture_id, None)
        if stamp != self._overlay_stamp:
            self._overlay = capture_overlay(read_json(ocr_path, {}), self.capture_id)
            self._overlay_stamp = stamp
        if time.monotonic() >= self._report_check_at:
            try: self._report_status = self.report_provider()
            except Exception: self._report_status = {'unavailable': True}
            self._report_check_at = time.monotonic() + 1.0
        return {
            'phase': self.phase, 'reason': self.reason, 'capture_id': self.capture_id,
            'fields': copy.deepcopy(self.fields), 'timings': copy.deepcopy(self.timings),
            'enabled': self.config['enabled'], 'report_enabled': self.config['report_enabled'],
            'mode': self.config['mode'], 'source_mode': self.config.get('source_mode', 'ocr'),
            'active_profile': self.config['active_profile'],
            'profile_name': profile['name'],
            'schema_revision': self.config['schema_revision'],
            'field_labels': {item['field_key']: item.get('label') or item['field_key']
                             for item in profile['fields'] + profile['derived_fields']},
            'required_fields': [item['field_key'] for item in profile['fields'] + profile['derived_fields']
                                if item.get('enabled', True) and item.get('required', False)],
            'missing_fields': list(self.missing_fields), 'conflict_fields': list(self.conflict_fields),
            'camera_stage': self._latest_stage,
            'report': copy.deepcopy(self._report_status),
            'paper_detected': bool(self.live.get('paper_detected')),
            'paper_corners': self.live.get('paper_corners', []),
            **copy.deepcopy(self._overlay),
            'qr_code': self.scanned_code,
            'qr_polygons': copy.deepcopy(self.qr_polygons),
            'qr_engine': self.qr_engine,
            'qr_scanning': self._qr_scanning,
            'qr_scan_started_at': self._qr_scan_started_at,
            'frame_size': self.live.get('frame_size', {}),
            'preview_enabled': self.config['preview_enabled'],
            'preview_rotation': self.config['preview_rotation'], 'updated_at': time.time(),
            'button': self._read_button_status(),
            'hid_scanner': self.hid_scanner.status(),
            'screen_guard': copy.deepcopy(self.screen_guard.last_result),
            'screen_guard_enabled': bool(self.config.get('screen_guard', {}).get('enabled', False)),
            'screen_guard_live': {
                'state': 'checking' if self._sg_checking else self._sg_probe_state,
                'reason': self._sg_probe_reason,
                'updated_at': self._sg_probe_updated_at,
            },
        }

    def save_config(self, payload):
        # Business switches may be changed independently. Template/mode changes wait for this paper to end.
        value = validate(payload)
        comparison = copy.deepcopy(value)
        for key in ('report_enabled', 'enabled', 'preview_enabled', 'display_rotation', 'schema_revision'):
            comparison[key] = self.config[key]
        if self.phase != 'entering':
            comparison['source_mode'] = self.config.get('source_mode', 'ocr')
            comparison['hid_scanner'] = self.config.get('hid_scanner', {'device': 'auto'})
        if self.phase in BUSY and comparison != self.config:
            raise RuntimeError('本次识别或录入尚未结束，请先取走申请单或等待填写完成')
        was_enabled = self.config['enabled']
        previous_source = self.config.get('source_mode', 'ocr')
        self.config = self.store.save(value)
        self.screen_guard.sync_warm_state(self.config.get('screen_guard', {}))
        self._sync_hid_scanner()
        if was_enabled and not self.config['enabled'] and self.phase != 'entering':
            self.invalidate('recognition_disabled')
            native = read_json(self.run / 'native-status.json', {})
            if native.get('capture_id'): self.invalid.add(native['capture_id'])
            self.phase = 'disabled'
            self._qr_scanning = False
            self._qr_scan_started_at = 0.0
        elif previous_source != self.config.get('source_mode', 'ocr') and self.phase != 'entering':
            self._hid_scan_seq += 1
            self.invalidate('source_mode_changed')
            native = read_json(self.run / 'native-status.json', {})
            if native.get('capture_id'): self.invalid.add(native['capture_id'])
            self._qr_last_queried_code = ''
            self._qr_not_found_cache.clear()
            self._qr_error_cache.clear()
            self._qr_absent_since = None
            self._qr_accepted_wake = 0
            self._qr_scanning = False
            self._qr_scan_started_at = 0.0
        self.publish_control()
        return self.config

    def _get_service_lock(self):
        if self._service_lock is None:
            self._service_lock = asyncio.Lock()
        return self._service_lock

    async def _run_systemctl(self, action, *units):
        if os.name != 'posix':
            return
        existing = [u for u in units if Path('/etc/systemd/system', u).exists()]
        if not existing:
            return
        systemctl = shutil.which('systemctl')
        if not systemctl:
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                systemctl, action, *existing,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=15)
            if proc.returncode != 0:
                LOGGER.warning('systemd %s %s failed: %s', action, ','.join(existing), stderr.decode('utf-8', 'replace').strip())
        except Exception as exc:
            LOGGER.warning('systemd %s %s skipped: %s', action, ','.join(existing), exc)

    async def sync_camera_service(self):
        async with self._get_service_lock():
            uses_camera = self.config.get('source_mode', 'ocr') != 'hid_scanner'
            if not uses_camera:
                await self._run_systemctl('stop', PREVIEW_SERVICE, CAMERA_SERVICE)
                return
            await self._run_systemctl('start', CAMERA_SERVICE)
            preview_action = 'start' if self.config.get('preview_enabled', True) else 'stop'
            await self._run_systemctl(preview_action, PREVIEW_SERVICE)

    async def sync_preview_service(self):
        async with self._get_service_lock():
            if self.config.get('source_mode', 'ocr') == 'hid_scanner':
                await self._run_systemctl('stop', PREVIEW_SERVICE)
                return
            action = 'start' if self.config.get('preview_enabled', True) else 'stop'
            await self._run_systemctl(action, PREVIEW_SERVICE)

    async def _settle_camera_on_startup(self):
        try:
            await asyncio.sleep(3.0)
            if not self._stopping and self.config.get('source_mode', 'ocr') == 'hid_scanner':
                await self.sync_camera_service()
        except asyncio.CancelledError:
            pass

    def _write_status_if_needed(self, *, force=False):
        snap = self.snapshot()
        comparable = {k: v for k, v in snap.items() if k != 'updated_at'}
        for nested in ('button', 'hid_scanner', 'screen_guard_live'):
            if isinstance(comparable.get(nested), dict):
                comparable[nested] = {k: v for k, v in comparable[nested].items() if k != 'updated_at'}
        now = time.monotonic()
        if not force and comparable == self._last_status_payload and (now - self._last_status_write_at) < STATUS_HEARTBEAT_SECONDS:
            return
        atomic_write_text(self.run / 'status.json', json.dumps(snap, ensure_ascii=False), 0o600)
        self._last_status_payload = comparable
        self._last_status_write_at = now

    def invalidate(self, reason='paper_removed'):
        if self.capture_id:
            self.invalid.add(self.capture_id)
            if len(self.invalid) > 256: self.invalid = {self.capture_id}
            if self.phase in ('recognizing', 'waiting_entry'):
                self.history.record(self.capture_id, self.config['active_profile'], 'cancelled', self.fields, self.timings, reason)
        self.cancel_generation += 1
        self.capture_id = ''
        self.fields = {}
        self.timings = {}
        self.missing_fields = []
        self.conflict_fields = []
        self.ready_at = float('inf')
        self._manual_requested_at = 0.0
        self.scanned_code = ''
        self.qr_polygons = []
        self._qr_manual_pending = False
        self._reset_screen_guard_live()
        self.phase = 'waiting_paper'
        self.reason = reason

    def _reset_screen_guard_live(self):
        self._sg_probe_state = ''
        self._sg_probe_reason = ''
        self._sg_probe_updated_at = 0.0
        self._sg_probe_capture_id = ''
        self._sg_last_probe_at = 0.0

    def _classify_screen_guard_result(self, sg, sg_result, profile=None):
        if sg_result.get('matched', False):
            offset = sg_result.get('offset') or {}
            dx = int(offset.get('dx', 0))
            dy = int(offset.get('dy', 0))
            if sg.get('mode') == 'window' and profile and (dx != 0 or dy != 0):
                try:
                    apply_action_offset(
                        profile.get('actions', []),
                        dx,
                        dy,
                        int(self.config['hid']['screen_width']),
                        int(self.config['hid']['screen_height']),
                        int(sg_result.get('template_width') or sg.get('template_width') or 0),
                        int(sg_result.get('template_height') or sg.get('template_height') or 0),
                    )
                except ValueError:
                    return 'out_of_bounds', 'screen_target_out_of_bounds'
            return 'ready', ''
        reason = str(sg_result.get('reason') or 'screen_mismatch')
        if reason == 'screen_capture_unavailable':
            return 'no_signal', reason
        if reason in ('screen_template_missing', 'screen_guard_not_configured'):
            return 'unconfigured', reason
        if reason == 'screen_target_out_of_bounds':
            return 'out_of_bounds', reason
        return 'mismatch', reason

    def _maybe_schedule_screen_guard_probe(self):
        sg = self.config.get('screen_guard', {})
        if self.phase != 'waiting_entry' or not self.config.get('enabled', True) or not sg.get('enabled', False):
            if self._sg_probe_state or self._sg_probe_capture_id:
                self._reset_screen_guard_live()
            return
        if self._sg_checking:
            return
        if self._sg_probe_capture_id != self.capture_id:
            self._sg_probe_capture_id = self.capture_id
            self._sg_probe_state = 'checking'
            self._sg_probe_reason = ''
            self._sg_last_probe_at = 0.0
        if self._sg_probe_task and not self._sg_probe_task.done():
            return
        now = time.monotonic()
        if self._sg_last_probe_at and now - self._sg_last_probe_at < SCREEN_GUARD_PROBE_INTERVAL_SECONDS:
            return
        self._sg_last_probe_at = now
        self._sg_probe_task = asyncio.create_task(self._run_screen_guard_probe(self.capture_id))

    async def _run_screen_guard_probe(self, expected_cid):
        sg = copy.deepcopy(self.config.get('screen_guard', {}))
        is_qr = is_qr_query_mode(self.config.get('source_mode', 'ocr'))
        profile = copy.deepcopy(active_qr_profile(self.config) if is_qr else active_profile(self.config))
        try:
            sg_result = await asyncio.to_thread(self.screen_guard.verify_current_screen, sg)
        except Exception:
            sg_result = {'matched': False, 'reason': 'screen_capture_unavailable'}
        if self.phase != 'waiting_entry' or self.capture_id != expected_cid or self._sg_checking:
            return
        state, reason = self._classify_screen_guard_result(sg, sg_result, profile)
        self._sg_probe_state = state
        self._sg_probe_reason = reason
        self._sg_probe_updated_at = time.time()
        self._sg_last_probe_at = time.monotonic()
        # Auto-clear a previous screen-guard block once the operator switches back to the target page.
        if state == 'ready' and self.reason in SCREEN_GUARD_BLOCK_REASONS:
            self.reason = ''
        try:
            atomic_write_text(self.run / 'status.json', json.dumps(self.snapshot(), ensure_ascii=False), 0o600)
        except OSError:
            pass

    def reset_qr_round(self):
        if self.phase == 'entering':
            raise RuntimeError('当前正在录入，无法重置')
        self._hid_scan_seq += 1
        self._qr_last_queried_code = ''
        self._qr_last_failed_at = 0.0
        self._qr_not_found_cache.clear()
        self._qr_error_cache.clear()
        self._qr_absent_since = None
        self._qr_accepted_wake = 0
        self._qr_scanning = False
        self._qr_scan_started_at = 0.0
        self.invalidate('qr_reset')
        if self.config.get('source_mode', 'ocr') == 'qr_api' and self.config['mode'] == 'manual':
            self.reason = 'press_enter_to_recognize'
        else:
            self.reason = ''
        self.publish_control()
        return self.snapshot()

    async def handle_hid_scanner_code(self, raw_code: str, scanned_at: float | None = None, *, seq: int | None = None):
        cleaned_raw = str(raw_code or '').strip()
        if not cleaned_raw:
            return
        if self.config.get('source_mode', 'ocr') != 'hid_scanner' or not self.config.get('enabled', True):
            return
        if self.phase == 'entering':
            return
        if seq is None:
            self._hid_scan_seq += 1
            seq = self._hid_scan_seq
        config_snapshot = copy.deepcopy(self.config)
        profile = active_qr_profile(config_snapshot)
        qr_config = config_snapshot['qr_api']
        started = time.monotonic()

        candidates = extract_candidates(
            [{'type': 'HID_SCANNER', 'text': cleaned_raw, 'polygon': []}],
            qr_config,
        )
        self.qr_polygons = []
        self.qr_engine = 'hid_scanner'
        if not candidates:
            cid = f'hid-{int(time.time() * 1000)}-{cleaned_raw[:24]}'
            self.capture_id = cid
            self.scanned_code = cleaned_raw
            self.fields = {}
            self.timings = {'total_ms': 0.0}
            self.missing_fields = []
            self.conflict_fields = []
            self._reset_screen_guard_live()
            self.phase, self.reason = 'exception', 'hid_scanner_code_invalid'
            self.history.record(cid, profile['id'], 'exception', {}, self.timings, self.reason)
            try:
                atomic_write_text(self.run / 'status.json', json.dumps(self.snapshot(), ensure_ascii=False), 0o600)
            except OSError:
                pass
            return

        cid = f"hid-{int(time.time() * 1000)}-{candidates[0]['value'][:24]}"
        self.capture_id = cid
        self.scanned_code = candidates[0]['value']
        self.fields = {}
        self.timings = {}
        self.missing_fields = []
        self.conflict_fields = []
        self._reset_screen_guard_live()
        self.phase = 'recognizing'
        self.reason = ''
        self.history.record(cid, profile['id'], 'recognizing')
        try:
            atomic_write_text(self.run / 'status.json', json.dumps(self.snapshot(), ensure_ascii=False), 0o600)
        except OSError:
            pass

        upload_endpoint, default_hospital_code = self._gateway_upload_defaults()
        config_error = ''
        last_error = ''
        failed_code = candidates[0]['value']
        matched_candidate = None
        matched_record = None
        matched_meta = {}

        for cand in candidates[:5]:
            if seq != self._hid_scan_seq or self.phase == 'entering':
                return
            try:
                record, meta = await asyncio.to_thread(
                    self.qr_querier,
                    cand['value'],
                    qr_config,
                    upload_endpoint=upload_endpoint,
                    default_hospital_code=default_hospital_code,
                )
            except ValueError as exc:
                config_error = str(exc)
                failed_code = cand['value']
                break
            except RuntimeError as exc:
                last_error = str(exc)
                continue
            if record is not None:
                matched_candidate = cand
                matched_record = record
                matched_meta = meta
                break

        if (
            seq != self._hid_scan_seq
            or self.phase == 'entering'
            or self.config.get('source_mode', 'ocr') != 'hid_scanner'
            or not self.config.get('enabled', True)
            or self.capture_id != cid
        ):
            return

        total_ms = round((time.monotonic() - started) * 1000.0, 2)
        if config_error and matched_record is None:
            self.scanned_code = failed_code
            self.timings = {'total_ms': total_ms}
            self.phase, self.reason = 'exception', config_error
            self.history.record(cid, profile['id'], 'exception', {}, self.timings, self.reason)
        elif matched_record is not None and matched_candidate is not None:
            fields, missing = map_record_to_fields(
                matched_record, profile, qr_config, scanned_code=matched_candidate['value']
            )
            self.scanned_code = matched_candidate['value']
            self._qr_last_queried_code = matched_candidate['value']
            self.fields = fields
            self.missing_fields = missing
            self.conflict_fields = []
            self.timings = {
                'query_ms': matched_meta.get('query_ms', 0.0),
                'total_ms': total_ms,
            }
            if fields and not missing:
                self.phase, self.reason = 'waiting_entry', ''
                self.ready_at = time.monotonic()
            else:
                self.phase, self.reason = 'exception', 'field_validation_failed'
            self.history.record(cid, profile['id'], self.phase, self.fields, self.timings, self.reason)
        else:
            self.scanned_code = candidates[0]['value']
            self.timings = {'total_ms': total_ms}
            self.phase = 'exception'
            self.reason = 'qr_api_failed' if last_error else 'qr_patient_not_found'
            self.history.record(cid, profile['id'], 'exception', {}, self.timings, self.reason)

        try:
            atomic_write_text(self.run / 'status.json', json.dumps(self.snapshot(), ensure_ascii=False), 0o600)
        except OSError:
            pass

    def _ack_qr_wake(self, wake_id):
        if wake_id > 0 and self._qr_accepted_wake != wake_id:
            self._qr_accepted_wake = wake_id
            self.publish_control()

    def _is_qr_code_cached_miss(self, code_value, now):
        nf_until = self._qr_not_found_cache.get(code_value, 0.0)
        if nf_until > now:
            return 'not_found'
        if nf_until:
            self._qr_not_found_cache.pop(code_value, None)
        err_until = self._qr_error_cache.get(code_value, 0.0)
        if err_until > now:
            return 'error'
        if err_until:
            self._qr_error_cache.pop(code_value, None)
        return ''

    def _cache_qr_miss(self, code_value, kind, ttl):
        target = self._qr_not_found_cache if kind == 'not_found' else self._qr_error_cache
        now = time.monotonic()
        if len(target) >= 64:
            expired = [k for k, v in target.items() if v <= now]
            for k in expired:
                target.pop(k, None)
            if len(target) >= 64:
                target.pop(next(iter(target)), None)
        target[code_value] = now + ttl

    async def _run_manual_native_qr(self, include_barcodes):
        payload = await self._request_native_qr_once(include_barcodes)
        if payload is not None:
            await self._run_qr_scan_once(None, manual=True, native_qr=payload)
            return
        preview_path = self.run / 'preview.jpg'
        try:
            jpeg_bytes = preview_path.read_bytes()
        except OSError:
            self.phase, self.reason = 'exception', 'qr_not_found'
            return
        await self._run_qr_scan_once(jpeg_bytes, manual=True, native_qr=None)

    def _gateway_upload_defaults(self):
        try:
            gateway = load_config(self.gateway_config_path)
            return gateway.upload.endpoint, gateway.upload.hospital_code
        except Exception:
            return '', ''

    def _read_fresh_native_qr(self, max_age=2.0):
        qr_path = self.run / 'native-qr.json'
        try:
            stat = qr_path.stat()
        except OSError:
            return None, None
        if time.time() - stat.st_mtime > max_age:
            return None, None
        payload = read_json(qr_path, None)
        if not isinstance(payload, dict) or not payload.get('ok'):
            return None, None
        return stat.st_mtime_ns, payload

    async def _request_native_qr_once(self, include_barcodes):
        live_path = self.run / 'live-detection.json'
        try:
            if time.time() - live_path.stat().st_mtime > 2.0:
                return None
        except OSError:
            return None
        self._qr_once_trigger += 1
        target_trigger = self._qr_once_trigger
        prev_include = bool(self.config.get('qr_api', {}).get('include_barcodes', False))
        self._qr_once_in_flight = True
        try:
            if bool(include_barcodes) != prev_include:
                self.config.setdefault('qr_api', {})['include_barcodes'] = bool(include_barcodes)
                self.publish_control()
                self.config['qr_api']['include_barcodes'] = prev_include
            else:
                self.publish_control()
            deadline = time.monotonic() + 0.9
            while time.monotonic() < deadline:
                _, payload = self._read_fresh_native_qr(max_age=2.0)
                if payload and payload.get('trigger') == target_trigger:
                    if bool(include_barcodes) != prev_include:
                        self.publish_control()
                    return payload
                await asyncio.sleep(0.03)
            if bool(include_barcodes) != prev_include:
                self.publish_control()
            _, payload = self._read_fresh_native_qr(max_age=1.5)
            if payload and bool(payload.get('include_barcodes', False)) == bool(include_barcodes):
                return payload
            return None
        finally:
            self._qr_once_in_flight = False

    async def test_qr_scan(self, override_config=None):
        config = validate(override_config) if override_config is not None else self.config
        profile = active_qr_profile(config)
        upload_endpoint, default_hospital_code = self._gateway_upload_defaults()
        include_barcodes = bool(config['qr_api'].get('include_barcodes', False))
        if self.qr_decoder is decode_codes_from_jpeg:
            native_payload = await self._request_native_qr_once(include_barcodes)
            if native_payload is not None:
                return await asyncio.to_thread(
                    scan_and_query_codes,
                    native_payload.get('codes') or [],
                    profile,
                    config['qr_api'],
                    upload_endpoint=upload_endpoint,
                    default_hospital_code=default_hospital_code,
                    querier=self.qr_querier,
                    engine=str(native_payload.get('engine') or 'rknn_zxing'),
                    scan_timings=native_payload.get('timings') or {},
                )
        preview_path = self.run / 'preview.jpg'
        try:
            stat = preview_path.stat()
            if time.time() - stat.st_mtime > 5:
                raise RuntimeError('摄像头画面尚未就绪，请检查摄像头状态')
            jpeg_bytes = preview_path.read_bytes()
        except OSError as exc:
            raise RuntimeError('摄像头画面尚未就绪，请检查摄像头状态') from exc
        return await asyncio.to_thread(
            scan_and_query_jpeg,
            jpeg_bytes,
            profile,
            config['qr_api'],
            upload_endpoint=upload_endpoint,
            default_hospital_code=default_hospital_code,
            decoder=self.qr_decoder,
            querier=self.qr_querier,
        )

    async def test_qr_query(self, code_value, override_config=None, param_name=''):
        config = validate(override_config) if override_config is not None else self.config
        profile = active_qr_profile(config)
        upload_endpoint, default_hospital_code = self._gateway_upload_defaults()
        return await asyncio.to_thread(
            query_code_for_test,
            code_value,
            profile,
            config['qr_api'],
            upload_endpoint=upload_endpoint,
            default_hospital_code=default_hospital_code,
            querier=self.qr_querier,
            param_name_override=param_name,
        )

    async def _run_qr_scan_once(self, jpeg_bytes, manual=False, native_qr=None):
        config_snapshot = copy.deepcopy(self.config)
        profile = active_qr_profile(config_snapshot)
        qr_config = config_snapshot['qr_api']
        started = time.monotonic()
        base_timings = {}
        if native_qr is not None:
            codes = native_qr.get('codes') or []
            base_timings = dict(native_qr.get('timings') or {})
            decode_ms = float(base_timings.get('decode_ms', 0.0))
            self.qr_engine = str(native_qr.get('engine') or 'rknn_zxing')
        else:
            try:
                codes = await asyncio.to_thread(
                    self.qr_decoder,
                    jpeg_bytes,
                    include_barcodes=bool(qr_config.get('include_barcodes', False)),
                )
            except RuntimeError as exc:
                self.qr_polygons = []
                if manual or self.phase != 'waiting_entry':
                    self.phase = 'exception'
                    self.reason = 'qr_decoder_unavailable' if 'qr_decoder_unavailable' in str(exc) else 'qr_api_failed'
                return
            decode_ms = round((time.monotonic() - started) * 1000.0, 2)
            base_timings = {'decode_ms': decode_ms}
            self.qr_engine = 'zbar_fallback'
        if self.config.get('source_mode') != 'qr_api' or not self.config['enabled'] or self.phase == 'entering':
            return
        wake_id = int(native_qr.get('wake_id', 0) or 0) if native_qr is not None else 0
        candidates = extract_candidates(codes, qr_config)
        self.qr_polygons = [c['polygon'] for c in candidates if c.get('polygon')]
        now = time.monotonic()
        if not candidates:
            if manual:
                self.phase, self.reason = 'exception', 'qr_not_found'
                return
            if native_qr is not None:
                if self.phase == 'starting':
                    self.phase, self.reason = 'waiting_paper', ''
                elif self.phase == 'complete':
                    if self._qr_absent_since is None:
                        self._qr_absent_since = now
                    if now - self._qr_absent_since >= 0.5:
                        self._qr_last_queried_code = ''
                        self.scanned_code = ''
                        self._qr_absent_since = None
                return
            if self.phase in ('complete', 'exception'):
                if self._qr_absent_since is None:
                    self._qr_absent_since = now
                if now - self._qr_absent_since >= max(self.config['removal_seconds'], 0.8):
                    self._qr_last_queried_code = ''
                    self._qr_absent_since = None
                    self.capture_id = ''
                    self.scanned_code = ''
                    self.fields = {}
                    self.timings = {}
                    self.missing_fields = []
                    self.conflict_fields = []
                    self.phase = 'waiting_paper'
                    self.reason = ''
            elif self.phase == 'starting':
                self.phase, self.reason = 'waiting_paper', ''
            return

        self._qr_absent_since = None
        cand_values = [c['value'] for c in candidates]
        had_valid_result = (not manual) and self.phase in ('waiting_entry', 'complete') and bool(self.fields)
        capped_candidates = candidates[:5]
        if not manual:
            if self.phase in ('waiting_entry', 'complete') and self.scanned_code in cand_values:
                self._ack_qr_wake(wake_id)
                return
            query_candidates = []
            cached_error = False
            for cand in capped_candidates:
                miss_kind = self._is_qr_code_cached_miss(cand['value'], now)
                if miss_kind == 'error':
                    cached_error = True
                elif not miss_kind:
                    query_candidates.append(cand)
            if not query_candidates:
                if not had_valid_result and self.phase != 'exception':
                    self.scanned_code = capped_candidates[0]['value']
                    self._qr_last_queried_code = capped_candidates[0]['value']
                    self._qr_last_failed_at = now
                    self.phase = 'exception'
                    self.reason = 'qr_api_failed' if cached_error else 'qr_patient_not_found'
                return
        else:
            query_candidates = capped_candidates

        cid = f"qr-{int(time.time() * 1000)}-{query_candidates[0]['value'][:24]}"
        if not had_valid_result:
            self.capture_id = cid
            self.phase = 'recognizing'
            self.reason = ''
            self.fields = {}
            self.timings = {}
            self.missing_fields = []
            self.conflict_fields = []
            self.history.record(cid, profile['id'], 'recognizing')

        upload_endpoint, default_hospital_code = self._gateway_upload_defaults()
        last_error = ''
        config_error = ''
        failed_code = query_candidates[0]['value']
        matched_candidate = None
        matched_record = None
        matched_meta = {}

        async def _query_one(cand):
            try:
                record, meta = await asyncio.to_thread(
                    self.qr_querier,
                    cand['value'],
                    qr_config,
                    upload_endpoint=upload_endpoint,
                    default_hospital_code=default_hospital_code,
                )
                return cand, record, meta, '', ''
            except ValueError as exc:
                return cand, None, {}, 'value', str(exc)
            except RuntimeError as exc:
                return cand, None, {}, 'runtime', str(exc)

        if len(query_candidates) == 1:
            cand, record, meta, err_kind, err_msg = await _query_one(query_candidates[0])
            if err_kind == 'value':
                config_error = err_msg
                failed_code = cand['value']
            elif err_kind == 'runtime':
                last_error = err_msg
                if not manual:
                    self._cache_qr_miss(cand['value'], 'error', 2.0)
            elif record is not None:
                matched_candidate = cand
                matched_record = record
                matched_meta = meta
            else:
                if not manual:
                    self._cache_qr_miss(cand['value'], 'not_found', 10.0)
        else:
            tasks = [asyncio.create_task(_query_one(c)) for c in query_candidates]
            pending = set(tasks)
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    cand, record, meta, err_kind, err_msg = task.result()
                    if err_kind == 'value' and not config_error:
                        config_error = err_msg
                        failed_code = cand['value']
                    elif err_kind == 'runtime':
                        last_error = err_msg
                        if not manual:
                            self._cache_qr_miss(cand['value'], 'error', 2.0)
                    elif record is not None and matched_record is None:
                        matched_candidate = cand
                        matched_record = record
                        matched_meta = meta
                    elif record is None and not err_kind:
                        if not manual:
                            self._cache_qr_miss(cand['value'], 'not_found', 10.0)
                if matched_record is not None:
                    for leftover in pending:
                        def _record_leftover(t):
                            if t.cancelled() or t.exception() is not None:
                                return
                            c_item, rec, _m, e_kind, _e_msg = t.result()
                            if not manual and rec is None:
                                if not e_kind:
                                    self._cache_qr_miss(c_item['value'], 'not_found', 10.0)
                                elif e_kind == 'runtime':
                                    self._cache_qr_miss(c_item['value'], 'error', 2.0)
                        leftover.add_done_callback(_record_leftover)
                    break

        if config_error and matched_record is None:
            if self.phase == 'entering' or (not had_valid_result and self.capture_id != cid):
                return
            if had_valid_result:
                return
            self.scanned_code = failed_code
            self._qr_last_queried_code = failed_code
            self._qr_last_failed_at = time.monotonic()
            self.phase, self.reason = 'exception', config_error
            self.timings = {'decode_ms': decode_ms, 'total_ms': round((time.monotonic() - started) * 1000.0, 2)}
            self.history.record(cid, profile['id'], 'exception', {}, self.timings, self.reason)
            return

        if self.phase == 'entering' or self.config.get('source_mode') != 'qr_api' or not self.config['enabled']:
            return
        if not had_valid_result and self.capture_id != cid:
            return
        total_ms = round((time.monotonic() - started) * 1000.0, 2)
        scan_total_ms = float(base_timings.get('total_ms', decode_ms))
        if matched_record is not None and matched_candidate is not None:
            fields, missing = map_record_to_fields(
                matched_record, profile, qr_config, scanned_code=matched_candidate['value']
            )
            if had_valid_result and (not fields or missing):
                return
            self.capture_id = cid
            self.scanned_code = matched_candidate['value']
            self._qr_last_queried_code = matched_candidate['value']
            if matched_candidate.get('polygon'):
                self.qr_polygons = [matched_candidate['polygon']]
            self.fields = fields
            self.missing_fields = missing
            self.conflict_fields = []
            self.timings = {
                **base_timings,
                'decode_ms': decode_ms,
                'query_ms': matched_meta.get('query_ms', 0.0),
                'total_ms': round(scan_total_ms + total_ms, 2) if native_qr is not None else total_ms,
            }
            if fields and not missing:
                self.phase, self.reason = 'waiting_entry', ''
                self.ready_at = time.monotonic()
                self._ack_qr_wake(wake_id)
            else:
                self.phase, self.reason = 'exception', 'field_validation_failed'
            self.history.record(cid, profile['id'], self.phase, self.fields, self.timings, self.reason)
        else:
            if had_valid_result:
                return
            self.scanned_code = query_candidates[0]['value']
            self._qr_last_queried_code = query_candidates[0]['value']
            self._qr_last_failed_at = time.monotonic()
            self.timings = {
                **base_timings,
                'decode_ms': decode_ms,
                'total_ms': round(scan_total_ms + total_ms, 2) if native_qr is not None else total_ms,
            }
            self.phase = 'exception'
            self.reason = 'qr_api_failed' if last_error else 'qr_patient_not_found'
            self.history.record(cid, profile['id'], 'exception', {}, self.timings, self.reason)

    def _maybe_schedule_qr_scan(self):
        if self.config.get('source_mode', 'ocr') != 'qr_api' or not self.config['enabled']:
            return
        if not self.camera_ready or self.phase == 'entering':
            return
        if self._qr_task and not self._qr_task.done():
            return
        manual = self._qr_manual_pending
        if self.config['mode'] == 'manual' and not manual:
            return
        now = time.monotonic()
        if self.qr_decoder is decode_codes_from_jpeg:
            native_qr_mode = self.live.get('reason') in ('qr_mode_live', 'qr_mode_sleep')
            if manual and native_qr_mode:
                self._qr_last_scan_at = now
                self._qr_manual_pending = False
                include_barcodes = bool(self.config.get('qr_api', {}).get('include_barcodes', False))
                self._qr_task = asyncio.create_task(self._run_manual_native_qr(include_barcodes))
                return
            native_mtime, native_payload = self._read_fresh_native_qr(max_age=2.0)
            if native_payload is not None:
                if not manual:
                    if native_mtime == self._qr_last_native_mtime:
                        return
                    if now - self._qr_last_scan_at < 0.06:
                        return
                self._qr_last_native_mtime = native_mtime
                self._qr_last_scan_at = now
                self._qr_manual_pending = False
                self._qr_task = asyncio.create_task(
                    self._run_qr_scan_once(None, manual=manual, native_qr=native_payload)
                )
                return
            if native_qr_mode:
                return
        preview_path = self.run / 'preview.jpg'
        try:
            stat = preview_path.stat()
        except OSError:
            if manual:
                self._qr_manual_pending = False
                self.phase, self.reason = 'exception', 'camera_unavailable'
            return
        if time.time() - stat.st_mtime > 5:
            if manual:
                self._qr_manual_pending = False
                self.phase, self.reason = 'exception', 'camera_unavailable'
            return
        if not manual:
            if stat.st_mtime_ns == self._qr_last_mtime and now - self._qr_last_scan_at < 0.8:
                return
            if now - self._qr_last_scan_at < 0.35:
                return
        try:
            jpeg_bytes = preview_path.read_bytes()
        except OSError:
            if manual:
                self._qr_manual_pending = False
                self.phase, self.reason = 'exception', 'camera_unavailable'
            return
        self._qr_last_mtime = stat.st_mtime_ns
        self._qr_last_scan_at = now
        self._qr_manual_pending = False
        self._qr_task = asyncio.create_task(self._run_qr_scan_once(jpeg_bytes, manual=manual))

    def observe(self, native, live, result, now=None, camera_fresh=True):
        now = time.monotonic() if now is None else now
        self.live = live
        self.last_observed_at = now
        self.camera_ready = camera_fresh
        if self.phase == 'entering': return
        if not self.config['enabled']:
            self.phase = 'disabled'
            self.reason = 'recognition_disabled'
            return
        if self.config.get('source_mode', 'ocr') == 'hid_scanner':
            if self.phase in ('starting', 'disabled') or (self.phase == 'exception' and self.reason == 'camera_unavailable'):
                self.phase = 'waiting_paper'
                self.reason = ''
            elif self.phase == 'waiting_paper' and self.reason == 'press_enter_to_recognize':
                self.reason = ''
            return
        if not camera_fresh:
            self.phase = 'exception'
            self.reason = 'camera_unavailable'
            self.ready_at = float('inf')
            return
        if self.config.get('source_mode', 'ocr') == 'qr_api':
            if self.phase in ('starting', 'disabled') or (self.phase == 'exception' and self.reason == 'camera_unavailable'):
                self.phase = 'waiting_paper'
                self.reason = 'press_enter_to_recognize' if self.config['mode'] == 'manual' else ''
            elif self.phase == 'waiting_paper':
                if self.config['mode'] == 'manual' and self.reason in ('', 'source_mode_changed'):
                    self.reason = 'press_enter_to_recognize'
                elif self.config['mode'] == 'auto' and self.reason == 'press_enter_to_recognize':
                    self.reason = ''
            return
        if not live.get('paper_detected'):
            if self.absent_since is None: self.absent_since = now
            if now - self.absent_since >= self.config['removal_seconds']:
                if self.capture_id or self._manual_requested_at: self.invalidate()
                else: self.phase = 'waiting_paper'
                return
        else:
            self.absent_since = None
        cid = str(native.get('capture_id', ''))
        stage = native.get('stage', '')
        self._latest_stage = stage
        if cid and cid not in self.invalid and cid != self.capture_id:
            previous = self.history.get(cid)
            if previous:
                self.invalid.add(cid)
            else:
                self.capture_id = cid
                self.fields = {}
                self.timings = {}
                self.missing_fields = []
                self.conflict_fields = []
                self.phase = 'recognizing'
                self.reason = ''
                self._manual_requested_at = 0.0
                self.history.record(cid, self.config['active_profile'], 'recognizing')
        if self.capture_id and cid == self.capture_id and cid not in self.invalid:
            if self.phase in ('complete', 'waiting_entry', 'exception'): return
            if result.get('capture_id') == cid:
                self.fields = copy.deepcopy(result.get('fields', {}))
                self.timings = copy.deepcopy(result.get('timings', {}))
                self.missing_fields = list(result.get('missing_fields', []))
                self.conflict_fields = list(result.get('conflict_fields', []))
                profile = active_profile(self.config)
                for item in profile['fields'] + profile['derived_fields']:
                    if item.get('enabled', True) and item.get('required') and not str(self.fields.get(item['field_key'], {}).get('value') or '').strip():
                        if item['field_key'] not in self.missing_fields: self.missing_fields.append(item['field_key'])
                same_profile = result.get('profile_id', self.config['active_profile']) == self.config['active_profile']
                same_revision = result.get('schema_revision', self.config['schema_revision']) == self.config['schema_revision']
                if not same_profile or not same_revision:
                    self.phase, self.reason = 'exception', 'configuration_changed'
                elif result.get('status') == 'accepted' and self.fields and not self.missing_fields and not self.conflict_fields:
                    self.phase, self.reason = 'waiting_entry', ''
                    self.ready_at = now
                else:
                    self.phase, self.reason = 'exception', 'field_validation_failed'
                self.history.record(cid, self.config['active_profile'], self.phase, self.fields, self.timings, self.reason)
            elif stage in ('capture_error', 'ocr_rejected', 'structured_rejected'):
                self.phase, self.reason = 'exception', str(native.get('reason', 'recognition_failed'))
                self.history.record(cid, self.config['active_profile'], self.phase, self.fields, native.get('timings', {}), self.reason)
            else: self.phase = 'recognizing'
            return
        if self._manual_requested_at:
            # The NPU may still be finishing an invalidated round. The explicit
            # trigger belongs to this round until capture starts or paper is removed.
            return
        if self.config['mode'] == 'auto' and live.get('paper_detected'):
            self.phase, self.reason = 'paper_moving', 'waiting_stability'
        else:
            self.phase, self.reason = 'waiting_paper', 'press_enter_to_recognize' if live.get('paper_detected') else ''

    def _usb_hid_blocker(self):
        gateway = load_config(self.gateway_config_path)
        if not has_hid(gateway.gadget.mode):
            return 'hid_disabled'
        try:
            udc = resolve_udc_device(gateway.gadget.udc_device)
            if Path('/sys/class/udc', udc, 'state').read_text().strip() == 'configured':
                return ''
        except (OSError, RuntimeError, ValueError):
            pass
        return 'usb_disconnected'

    @staticmethod
    def _hid_output(options):
        return HidOutput(SimpleNamespace(enabled=True, keyboard_backend='usb_gadget', mouse_backend='usb_gadget',
                                         keyboard_device='/dev/hidg0', mouse_device='/dev/hidg1', force_caps_ascii=False,
                                         powershell_wait_ms=1800, **options))

    async def preview_mouse(self, payload):
        if not isinstance(payload, dict) or set(payload) != {'x', 'y', 'width', 'height'}:
            raise ValueError('坐标预览必须提供 X、Y 和屏幕宽高')
        width, height, x, y = (payload[key] for key in ('width', 'height', 'x', 'y'))
        for value, name, low, high in ((width, '屏幕宽度', 1, 16384), (height, '屏幕高度', 1, 16384)):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f'{name}必须是 {low}–{high} 之间的整数')
        if type(x) is not int or type(y) is not int or not (0 <= x < width and 0 <= y < height):
            raise ValueError('坐标超出目标屏幕范围')
        if self.phase in BUSY:
            raise RuntimeError('识别或填写正在进行，请完成后再定位')
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(usb_lock(blocking=False))
            except OSError:
                raise RuntimeError('USB 正忙，请稍后重试') from None
            blocker = self._usb_hid_blocker()
            if blocker == 'hid_disabled':
                raise RuntimeError('请先启用带 HID 的 USB 模式')
            if blocker == 'usb_disconnected':
                raise RuntimeError('请先连接目标电脑的 USB')
            options = dict(self.config['hid'], screen_width=width, screen_height=height)
            output = self._hid_output(options)
            try:
                await output.move_absolute(x, y)
            except (OSError, asyncio.TimeoutError):
                raise RuntimeError('鼠标未能移动，请检查 USB 连接后重试') from None
            finally:
                await asyncio.to_thread(output.close_usb_gadget_fds, 'coordinate_preview')
        return {'x': x, 'y': y}

    async def list_screen_devices(self):
        return await asyncio.to_thread(self.screen_guard.list_devices, self.config.get('screen_guard', {}))

    async def list_hid_scanners(self):
        return await asyncio.to_thread(
            self.hid_scanner.list_devices,
            self.config.get('hid_scanner', {}).get('device', 'auto'),
        )

    async def grab_screen_frame(self, override_config=None):
        sg = self.config.get('screen_guard', {})
        if isinstance(override_config, dict):
            sg = {**sg, **override_config}
        return await asyncio.to_thread(self.screen_guard.grab_frame_bytes, sg)

    async def capture_screen_template(self, override_config=None):
        sg = self.config.get('screen_guard', {})
        if isinstance(override_config, dict):
            sg = {**sg, **override_config}
        return await asyncio.to_thread(self.screen_guard.capture_template, sg)

    async def read_screen_template(self):
        return await asyncio.to_thread(self.screen_guard.read_template_bytes)

    async def test_screen_guard(self, override_config=None):
        if override_config is not None:
            if 'screen_guard' in override_config:
                validated = validate(override_config)
                sg = validated['screen_guard']
            else:
                merged = copy.deepcopy(self.config)
                merged['screen_guard'] = {**merged.get('screen_guard', {}), **override_config}
                sg = validate(merged)['screen_guard']
        else:
            sg = self.config.get('screen_guard', {})
        return await asyncio.to_thread(self.screen_guard.verify_current_screen, sg)

    async def press(self, pressed_at, sequence):
        now = time.monotonic()
        if sequence <= self.last_button_sequence or not 0 <= now - pressed_at <= .75: return
        self.last_button_sequence = sequence
        source_mode = self.config.get('source_mode', 'ocr')
        needs_camera = source_mode != 'hid_scanner'
        if (not self.config['enabled'] or (needs_camera and not self.camera_ready) or now - self.last_observed_at > OBSERVE_STALE_SECONDS or
                self.phase in ('entering', 'recognizing', 'starting', 'disabled')): return
        if self.phase == 'waiting_entry':
            is_qr = is_qr_query_mode(source_mode)
            if pressed_at < self.ready_at or now - self.last_observed_at > OBSERVE_STALE_SECONDS:
                return
            if self._sg_checking:
                return
            if not is_qr and (self.absent_since is not None or not self.live.get('paper_detected')):
                return
            blocker = self._usb_hid_blocker()
            if blocker:
                self.reason = blocker
                return
            profile = copy.deepcopy(active_qr_profile(self.config) if is_qr else active_profile(self.config))
            if not profile['actions']:
                self.reason = 'entry_actions_not_configured'
                return
            sg = self.config.get('screen_guard', {})
            if sg.get('enabled', False):
                self._sg_checking = True
                self.reason = 'screen_checking'
                try:
                    atomic_write_text(self.run / 'status.json', json.dumps(self.snapshot(), ensure_ascii=False), 0o600)
                except OSError:
                    pass
                try:
                    sg_result = await asyncio.to_thread(self.screen_guard.verify_current_screen, sg)
                finally:
                    self._sg_checking = False
                self.timings['screen_guard_ms'] = sg_result.get('elapsed_ms', 0.0)
                state, sg_reason = self._classify_screen_guard_result(sg, sg_result, profile)
                self._sg_probe_capture_id = self.capture_id
                self._sg_probe_state = state
                self._sg_probe_reason = sg_reason
                self._sg_probe_updated_at = time.time()
                self._sg_last_probe_at = time.monotonic()
                if state != 'ready':
                    self.reason = sg_reason or 'screen_mismatch'
                    try:
                        atomic_write_text(self.run / 'status.json', json.dumps(self.snapshot(), ensure_ascii=False), 0o600)
                    except OSError:
                        pass
                    return
                offset = sg_result.get('offset') or {}
                dx = int(offset.get('dx', 0))
                dy = int(offset.get('dy', 0))
                if sg.get('mode') == 'window' and (dx != 0 or dy != 0):
                    try:
                        profile['actions'] = apply_action_offset(
                            profile['actions'],
                            dx,
                            dy,
                            int(self.config['hid']['screen_width']),
                            int(self.config['hid']['screen_height']),
                            int(sg_result.get('template_width') or sg.get('template_width') or 0),
                            int(sg_result.get('template_height') or sg.get('template_height') or 0),
                        )
                    except ValueError:
                        self.reason = 'screen_target_out_of_bounds'
                        self._sg_probe_state = 'out_of_bounds'
                        self._sg_probe_reason = 'screen_target_out_of_bounds'
                        return
                self.reason = ''
            guard = usb_lock(blocking=False)
            try: guard.__enter__()
            except (BlockingIOError, OSError):
                self.reason = 'usb_busy'
                return
            if not self.history.claim(self.capture_id):
                guard.__exit__(None, None, None)
                return
            values = {key: item.get('value', '') for key, item in self.fields.items()}
            self._reset_screen_guard_live()
            self.phase, self.reason = 'entering', ''
            self.publish_control()
            self.entry_task = asyncio.create_task(self.fill(profile, values, self.capture_id, guard))
        elif self.config['mode'] == 'manual' and source_mode == 'qr_api':
            if self.phase in ('waiting_paper', 'complete', 'exception'):
                self._qr_manual_pending = True
                self.phase, self.reason = 'recognizing', ''
                self._maybe_schedule_qr_scan()
        elif self.config['mode'] == 'manual' and source_mode == 'ocr' and not self.capture_id:
            self.trigger += 1
            self._manual_requested_at = now
            self.absent_since = None
            self.phase, self.reason = 'recognizing', ''
            self.publish_control()

    async def fill(self, profile, values, cid, guard):
        started = time.monotonic()
        output = None

        async def execute(action):
            kind = action['type']
            if kind == 'condition':
                if str(values.get(action['field'], '')) == str(action.get('equals', '')):
                    await execute(action['action'])
            elif kind == 'gender_branch':
                gender = normalize_gender(values.get(action['field'], ''))
                steps = action.get('male_actions', []) if gender == 'male' else (
                    action.get('female_actions', []) if gender == 'female' else []
                )
                for step in steps:
                    await execute(step)
                if 'delay_after_ms' not in action:
                    return
            elif kind == 'input_field':
                # Optional fields that OCR did not find are skipped, never replaced with invented values.
                text = str(values.get(action['field'], ''))
                if text:
                    if action.get('convert_to_pinyin', False):
                        text = to_pinyin(text, action.get('pinyin_spacing', 'joined'))
                    await output.input_text(text, action.get('x', 0), action.get('y', 0), field=action['field'])
            else:
                await output._execute_configured_action(action, values, None)
            await asyncio.sleep(action.get('delay_after_ms', self.config['hid']['action_delay_ms']) / 1000)

        try:
            output = self._hid_output(self.config['hid'])
            await asyncio.sleep(self.config['hid']['start_delay_ms'] / 1000)
            for action in profile['actions']: await execute(action)
            self.phase, self.reason = 'complete', ''
        except Exception as exc:
            self.phase, self.reason = 'exception', 'hid_' + type(exc).__name__
        finally:
            try:
                if output is not None:
                    await asyncio.to_thread(output.close_usb_gadget_fds, 'entry_finished')
            except Exception as exc:
                self.phase, self.reason = 'exception', 'hid_close_' + type(exc).__name__
            finally:
                guard.__exit__(None, None, None)
            self.timings['entry_ms'] = round((time.monotonic() - started) * 1000, 2)
            self.history.record(cid, profile['id'], self.phase, self.fields, self.timings, self.reason)
            self.publish_control()

    def on_button(self):
        try:
            message = json.loads(self.sock.recv(2048))
            asyncio.create_task(self.press(float(message['pressed_at']), int(message['sequence'])))
        except (OSError, ValueError, TypeError, KeyError): pass

    async def start(self, app=None):
        if self.sock: return
        self._loop = asyncio.get_running_loop()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        path = self.run / 'button.sock'
        path.unlink(missing_ok=True)
        self.sock.bind(str(path))
        path.chmod(0o600)
        self.sock.setblocking(False)
        self._loop.add_reader(self.sock.fileno(), self.on_button)
        self.hid_scanner.start()
        self._sync_hid_scanner()
        self.loop_task = asyncio.create_task(self.run_loop())
        if self.config.get('source_mode', 'ocr') == 'hid_scanner':
            await self.sync_camera_service()
            self._camera_settle_task = asyncio.create_task(self._settle_camera_on_startup())
        elif not self.config.get('preview_enabled', True):
            await self.sync_preview_service()

    async def run_loop(self):
        while not self._stopping:
            try:
                if self.config.get('source_mode', 'ocr') == 'hid_scanner':
                    self.observe({}, {}, {}, camera_fresh=False)
                else:
                    native = read_json(self.run / 'native-status.json', {})
                    live = read_json(self.run / 'live-detection.json', {})
                    result = read_json(self.run / 'structured-result.json', {})
                    try: fresh = time.time() - (self.run / 'live-detection.json').stat().st_mtime < 1.0
                    except OSError: fresh = False
                    self.observe(native, live, result, camera_fresh=fresh)
                    self._maybe_schedule_qr_scan()
                self._maybe_schedule_screen_guard_probe()
                self.publish_control()
                self._write_status_if_needed()
            except Exception as exc:
                LOGGER.error('recognition monitor error: %s', type(exc).__name__)
            await asyncio.sleep(LOOP_INTERVAL_SECONDS)

    async def close(self, app=None):
        if self._closed: return
        self._stopping = True
        self.hid_scanner.stop()
        if self._camera_settle_task and not self._camera_settle_task.done():
            self._camera_settle_task.cancel()
            await asyncio.gather(self._camera_settle_task, return_exceptions=True)
        if self.entry_task and not self.entry_task.done():
            # An orderly service shutdown waits for the current filling; no automatic replay on restart.
            await self.entry_task
        if self._hid_scan_task and not self._hid_scan_task.done():
            self._hid_scan_task.cancel()
            await asyncio.gather(self._hid_scan_task, return_exceptions=True)
        if self._qr_task and not self._qr_task.done():
            self._qr_task.cancel()
            await asyncio.gather(self._qr_task, return_exceptions=True)
        if self._sg_probe_task and not self._sg_probe_task.done():
            self._sg_probe_task.cancel()
            await asyncio.gather(self._sg_probe_task, return_exceptions=True)
        if self.loop_task:
            self.loop_task.cancel()
            await asyncio.gather(self.loop_task, return_exceptions=True)
        if self.sock:
            asyncio.get_running_loop().remove_reader(self.sock.fileno())
            self.sock.close()
            (self.run / 'button.sock').unlink(missing_ok=True)
        self.screen_guard.close()
        self.history.close()
        self._closed = True
SCREEN_GUARD_BLOCK_REASONS = frozenset({
    'screen_mismatch',
    'screen_capture_unavailable',
    'screen_template_missing',
    'screen_target_out_of_bounds',
    'screen_guard_not_configured',
})
SCREEN_GUARD_PROBE_INTERVAL_SECONDS = 1.0
