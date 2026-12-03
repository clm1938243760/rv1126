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
from .config import BUSY, RUN, ConfigStore, active_profile, validate
from .history import History
from .geometry import capture_overlay
from .pinyin import to_pinyin

LOGGER = logging.getLogger(__name__)


def read_json(path, default=None):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else default
    except (OSError, ValueError): return default


class IntakeController:
    def __init__(self, gateway_config_path, data_dir, run=RUN, store=None, report_provider=None):
        self.gateway_config_path = Path(gateway_config_path)
        self.run = Path(run)
        self.run.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.store = store or ConfigStore(self.gateway_config_path.with_name('recognition.json'))
        self.config = self.store.load()
        self.history = History(Path(data_dir) / 'recognition.sqlite3')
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
        logging.getLogger('gadget_msc_printer.hid_runtime.hid_output').disabled = True
        self.publish_control()

    def publish_control(self):
        profile = active_profile(self.config)
        region = profile['region']
        values = {
            'RECOGNITION_ENABLED': int(self.config['enabled'] and self.phase != 'entering'),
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

    def snapshot(self):
        profile = active_profile(self.config)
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
            'mode': self.config['mode'], 'active_profile': self.config['active_profile'],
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
            'frame_size': self.live.get('frame_size', {}),
            'preview_enabled': self.config['preview_enabled'],
            'preview_rotation': self.config['preview_rotation'], 'updated_at': time.time(),
            'button': read_json(self.run / 'button.json', {}),
        }

    def save_config(self, payload):
        # Business switches may be changed independently. Template/mode changes wait for this paper to end.
        value = validate(payload)
        comparison = copy.deepcopy(value)
        for key in ('report_enabled', 'enabled', 'preview_enabled', 'display_rotation', 'schema_revision'):
            comparison[key] = self.config[key]
        if self.phase in BUSY and comparison != self.config:
            raise RuntimeError('本次识别或录入尚未结束，请先取走申请单或等待填写完成')
        was_enabled = self.config['enabled']
        self.config = self.store.save(value)
        if was_enabled and not self.config['enabled'] and self.phase != 'entering':
            self.invalidate('recognition_disabled')
            native = read_json(self.run / 'native-status.json', {})
            if native.get('capture_id'): self.invalid.add(native['capture_id'])
            self.phase = 'disabled'
        self.publish_control()
        return self.config

    async def sync_preview_service(self):
        if os.name != 'posix' or not Path('/etc/systemd/system/rv1126b-gateway-preview.service').exists():
            return
        systemctl = shutil.which('systemctl')
        if not systemctl:
            return
        action = 'start' if self.config.get('preview_enabled', True) else 'stop'
        try:
            proc = await asyncio.create_subprocess_exec(
                systemctl, action, 'rv1126b-gateway-preview.service',
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=15)
            if proc.returncode != 0:
                LOGGER.warning('preview service %s failed: %s', action, stderr.decode('utf-8', 'replace').strip())
        except Exception as exc:
            LOGGER.warning('preview service %s skipped: %s', action, exc)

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
        self.phase = 'waiting_paper'
        self.reason = reason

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
        if not camera_fresh:
            self.phase = 'exception'
            self.reason = 'camera_unavailable'
            self.ready_at = float('inf')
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

    async def press(self, pressed_at, sequence):
        now = time.monotonic()
        if sequence <= self.last_button_sequence or not 0 <= now - pressed_at <= .75: return
        self.last_button_sequence = sequence
        if (not self.config['enabled'] or not self.camera_ready or now - self.last_observed_at > .25 or
                self.phase in ('entering', 'recognizing', 'starting', 'disabled')): return
        if self.phase == 'waiting_entry':
            if (pressed_at < self.ready_at or self.absent_since is not None or
                    not self.live.get('paper_detected') or now - self.last_observed_at > .25): return
            blocker = self._usb_hid_blocker()
            if blocker:
                self.reason = blocker
                return
            profile = copy.deepcopy(active_profile(self.config))
            if not profile['actions']:
                self.reason = 'entry_actions_not_configured'
                return
            guard = usb_lock(blocking=False)
            try: guard.__enter__()
            except (BlockingIOError, OSError):
                self.reason = 'usb_busy'
                return
            if not self.history.claim(self.capture_id):
                guard.__exit__(None, None, None)
                return
            values = {key: item.get('value', '') for key, item in self.fields.items()}
            self.phase, self.reason = 'entering', ''
            self.publish_control()
            self.entry_task = asyncio.create_task(self.fill(profile, values, self.capture_id, guard))
        elif self.config['mode'] == 'manual' and not self.capture_id:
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
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        path = self.run / 'button.sock'
        path.unlink(missing_ok=True)
        self.sock.bind(str(path))
        path.chmod(0o600)
        self.sock.setblocking(False)
        asyncio.get_running_loop().add_reader(self.sock.fileno(), self.on_button)
        self.loop_task = asyncio.create_task(self.run_loop())
        if not self.config.get('preview_enabled', True):
            await self.sync_preview_service()

    async def run_loop(self):
        while not self._stopping:
            try:
                native = read_json(self.run / 'native-status.json', {})
                live = read_json(self.run / 'live-detection.json', {})
                result = read_json(self.run / 'structured-result.json', {})
                try: fresh = time.time() - (self.run / 'live-detection.json').stat().st_mtime < 1.0
                except OSError: fresh = False
                self.observe(native, live, result, camera_fresh=fresh)
                self.publish_control()
                atomic_write_text(self.run / 'status.json', json.dumps(self.snapshot(), ensure_ascii=False), 0o600)
            except Exception as exc:
                LOGGER.error('recognition monitor error: %s', type(exc).__name__)
            await asyncio.sleep(.05)

    async def close(self, app=None):
        if self._closed: return
        self._stopping = True
        if self.entry_task and not self.entry_task.done():
            # An orderly service shutdown waits for the current filling; no automatic replay on restart.
            await self.entry_task
        if self.loop_task:
            self.loop_task.cancel()
            await asyncio.gather(self.loop_task, return_exceptions=True)
        if self.sock:
            asyncio.get_running_loop().remove_reader(self.sock.fileno())
            self.sock.close()
            (self.run / 'button.sock').unlink(missing_ok=True)
        self.history.close()
        self._closed = True
