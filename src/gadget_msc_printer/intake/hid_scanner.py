"""Pure USB HID keyboard barcode/QR scanner discovery and evdev reader."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import select
import struct
import threading
import time
from typing import Any, Callable

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows unit test environment
    fcntl = None  # type: ignore[assignment]

LOGGER = logging.getLogger(__name__)

EVENT = struct.Struct('llHHI')
EV_SYN = 0
EV_KEY = 1
EV_LED = 17
SYN_REPORT = 0
SYN_DROPPED = 3
EVIOCGRAB = 0x40044590

LED_NUML = 0
LED_CAPSL = 1
LED_SCROLLL = 2

KEY_BACKSPACE = 14
KEY_TAB = 15
KEY_ENTER = 28
KEY_LEFTSHIFT = 42
KEY_RIGHTSHIFT = 54
KEY_CAPSLOCK = 58
KEY_NUMLOCK = 69
KEY_SCROLLLOCK = 70
KEY_KPENTER = 96

LOCK_KEY_TO_LED = {
    KEY_NUMLOCK: LED_NUML,
    KEY_CAPSLOCK: LED_CAPSL,
    KEY_SCROLLLOCK: LED_SCROLLL,
}

EXCLUDED_USB_IDS = {
    ('514c', '8850'),  # Physical confirmation button (enter_button.py)
}

KEYMAP_NORMAL: dict[int, str] = {
    2: '1', 3: '2', 4: '3', 5: '4', 6: '5', 7: '6', 8: '7', 9: '8', 10: '9', 11: '0',
    12: '-', 13: '=', 15: '\t',
    16: 'q', 17: 'w', 18: 'e', 19: 'r', 20: 't', 21: 'y', 22: 'u', 23: 'i', 24: 'o', 25: 'p',
    26: '[', 27: ']',
    30: 'a', 31: 's', 32: 'd', 33: 'f', 34: 'g', 35: 'h', 36: 'j', 37: 'k', 38: 'l',
    39: ';', 40: "'", 41: '`', 43: '\\',
    44: 'z', 45: 'x', 46: 'c', 47: 'v', 48: 'b', 49: 'n', 50: 'm',
    51: ',', 52: '.', 53: '/', 57: ' ',
    # Keypad digits & operators
    55: '*', 71: '7', 72: '8', 73: '9', 74: '-', 75: '4', 76: '5', 77: '6', 78: '+',
    79: '1', 80: '2', 81: '3', 82: '0', 83: '.', 98: '/',
}

KEYMAP_SHIFT: dict[int, str] = {
    2: '!', 3: '@', 4: '#', 5: '$', 6: '%', 7: '^', 8: '&', 9: '*', 10: '(', 11: ')',
    12: '_', 13: '+', 15: '\t',
    16: 'Q', 17: 'W', 18: 'E', 19: 'R', 20: 'T', 21: 'Y', 22: 'U', 23: 'I', 24: 'O', 25: 'P',
    26: '{', 27: '}',
    30: 'A', 31: 'S', 32: 'D', 33: 'F', 34: 'G', 35: 'H', 36: 'J', 37: 'K', 38: 'L',
    39: ':', 40: '"', 41: '~', 43: '|',
    44: 'Z', 45: 'X', 46: 'C', 47: 'V', 48: 'B', 49: 'N', 50: 'M',
    51: '<', 52: '>', 53: '?', 57: ' ',
    55: '*', 71: '7', 72: '8', 73: '9', 74: '-', 75: '4', 76: '5', 77: '6', 78: '+',
    79: '1', 80: '2', 81: '3', 82: '0', 83: '.', 98: '/',
}


class EvdevBarcodeAssembler:
    """Assemble Linux evdev keyboard events from a pure HID scanner into scanned codes."""

    def __init__(self, idle_flush_seconds: float = 0.35, max_length: int = 512) -> None:
        self.idle_flush_seconds = max(0.05, float(idle_flush_seconds))
        self.max_length = max(32, int(max_length))
        self._shift_down: set[int] = set()
        self._caps_lock = False
        self._num_lock = True
        self._scroll_lock = False
        self._chars: list[str] = []
        self._last_char_at = 0.0

    def reset(self) -> None:
        self._shift_down.clear()
        self._caps_lock = False
        self._num_lock = True
        self._scroll_lock = False
        self._chars.clear()
        self._last_char_at = 0.0

    def led_state(self, led_code: int) -> int:
        if led_code == LED_CAPSL:
            return int(self._caps_lock)
        if led_code == LED_NUML:
            return int(self._num_lock)
        if led_code == LED_SCROLLL:
            return int(self._scroll_lock)
        return 0

    def has_pending(self) -> bool:
        return bool(self._chars)

    def _flush(self) -> str | None:
        if not self._chars:
            return None
        text = ''.join(self._chars).strip()
        self._chars.clear()
        self._last_char_at = 0.0
        return text or None

    def flush_if_idle(self, now: float | None = None) -> str | None:
        if not self._chars:
            return None
        current = time.monotonic() if now is None else float(now)
        if self._last_char_at and current - self._last_char_at >= self.idle_flush_seconds:
            return self._flush()
        return None

    def feed_event(self, typ: int, code: int, value: int, now: float | None = None) -> str | None:
        if typ == EV_SYN and code == SYN_DROPPED:
            self.reset()
            return None
        if typ != EV_KEY:
            return None
        if code in (KEY_LEFTSHIFT, KEY_RIGHTSHIFT):
            if value == 0:
                self._shift_down.discard(code)
            elif value == 1:
                self._shift_down.add(code)
            return None
        if code == KEY_CAPSLOCK:
            if value == 1:
                self._caps_lock = not self._caps_lock
            return None
        if code == KEY_NUMLOCK:
            if value == 1:
                self._num_lock = not self._num_lock
            return None
        if code == KEY_SCROLLLOCK:
            if value == 1:
                self._scroll_lock = not self._scroll_lock
            return None
        if value != 1:
            return None
        if code in (KEY_ENTER, KEY_KPENTER):
            return self._flush()
        if code == KEY_BACKSPACE:
            if self._chars:
                self._chars.pop()
            return None

        shifted = bool(self._shift_down)
        ch = KEYMAP_SHIFT.get(code) if shifted else KEYMAP_NORMAL.get(code)
        if ch is None:
            return None
        if self._caps_lock and ch.isalpha():
            ch = ch.lower() if ch.isupper() else ch.upper()
        if len(self._chars) < self.max_length:
            self._chars.append(ch)
            self._last_char_at = time.monotonic() if now is None else float(now)
        return None


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return ''


def _button_excluded_paths(button_status_path: Path | None) -> set[str]:
    excluded: set[str] = set()
    if button_status_path is None:
        return excluded
    try:
        payload = json.loads(button_status_path.read_text(encoding='utf-8'))
        dev = str(payload.get('device') or '').strip() if isinstance(payload, dict) else ''
    except (OSError, ValueError):
        dev = ''
    if dev:
        excluded.add(dev)
        try:
            excluded.add(str(Path(dev).resolve()))
        except OSError:
            pass
    return excluded


def _has_keyboard_keys(key_caps_hex: str) -> bool:
    """Check Linux sysfs capabilities/key hex bitmask for digit/letter keyboard keys."""
    if not key_caps_hex:
        return False
    words = [part for part in key_caps_hex.split() if part]
    if not words:
        return False
    try:
        # Lowest 64-bit (or 32-bit) word holds keycodes 0..63 (includes 1-0, QWERTY, Enter).
        low = int(words[-1], 16)
    except ValueError:
        return False
    # Require at least digits '1'..'0' (bits 2..11) and Enter (bit 28).
    required_mask = (0x3FF << 2) | (1 << KEY_ENTER)
    return (low & required_mask) == required_mask


def discover_hid_scanners(
    *,
    by_id_dir: Path | str = '/dev/input/by-id',
    sys_input_dir: Path | str = '/sys/class/input',
    button_status_path: Path | str | None = '/run/rv1126b-gateway/button.json',
    excluded_paths: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Discover USB HID keyboard barcode scanners, excluding the confirmation button."""
    excluded = set(excluded_paths or ())
    if button_status_path is not None:
        excluded |= _button_excluded_paths(Path(button_status_path))

    sys_root = Path(sys_input_dir)
    found: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    def _sysfs_meta(event_name: str) -> tuple[str, str, str, str, str]:
        dev_dir = sys_root / event_name / 'device'
        name = _read_text(dev_dir / 'name')
        vendor = _read_text(dev_dir / 'id' / 'vendor').lower()
        product = _read_text(dev_dir / 'id' / 'product').lower()
        bustype = _read_text(dev_dir / 'id' / 'bustype').lower()
        key_caps = _read_text(dev_dir / 'capabilities' / 'key')
        return name, vendor, product, bustype, key_caps

    by_id = Path(by_id_dir)
    if by_id.is_dir():
        for entry in sorted(by_id.iterdir()):
            ename = entry.name
            if not ename.endswith('-event-kbd'):
                continue
            if str(entry) in excluded or ename.lower().startswith('usb-514c_'):
                continue
            try:
                resolved = str(entry.resolve())
            except OSError:
                continue
            if resolved in excluded or resolved in seen_paths:
                continue
            event_name = Path(resolved).name
            if not event_name.startswith('event'):
                continue
            name, vendor, product, _bustype, _key_caps = _sysfs_meta(event_name)
            if (vendor, product) in EXCLUDED_USB_IDS:
                continue
            display_name = name or ename.replace('usb-', '').replace('-event-kbd', '').replace('_', ' ')
            seen_paths.add(resolved)
            found.append({
                'path': resolved,
                'by_id': str(entry),
                'name': display_name,
                'vendor_id': vendor,
                'product_id': product,
                'preferred': True,
            })

    if sys_root.is_dir():
        for node in sorted(sys_root.iterdir()):
            event_name = node.name
            if not event_name.startswith('event') or not event_name[5:].isdigit():
                continue
            dev_path = f'/dev/input/{event_name}'
            if dev_path in excluded or dev_path in seen_paths:
                continue
            name, vendor, product, bustype, key_caps = _sysfs_meta(event_name)
            if bustype != '0003':  # USB only
                continue
            if (vendor, product) in EXCLUDED_USB_IDS:
                continue
            if not _has_keyboard_keys(key_caps):
                continue
            seen_paths.add(dev_path)
            found.append({
                'path': dev_path,
                'by_id': '',
                'name': name or event_name,
                'vendor_id': vendor,
                'product_id': product,
                'preferred': False,
            })

    found.sort(key=lambda item: (not item['preferred'], item['by_id'] or item['path']))
    return found


def resolve_hid_scanner(
    configured: str = 'auto',
    *,
    by_id_dir: Path | str = '/dev/input/by-id',
    sys_input_dir: Path | str = '/sys/class/input',
    button_status_path: Path | str | None = '/run/rv1126b-gateway/button.json',
) -> tuple[str, str]:
    """Return (device_path, display_name) for the configured scanner or raise OSError."""
    spec = str(configured or 'auto').strip()
    if spec and spec != 'auto':
        excluded = _button_excluded_paths(Path(button_status_path)) if button_status_path is not None else set()
        try:
            resolved = str(Path(spec).resolve())
        except OSError:
            resolved = spec
        if spec in excluded or resolved in excluded:
            raise OSError('指定的扫码枪设备与物理确认按键冲突')
        if not Path(spec).exists():
            raise OSError(f'指定的扫码枪设备不存在：{spec}')
        devices = discover_hid_scanners(
            by_id_dir=by_id_dir,
            sys_input_dir=sys_input_dir,
            button_status_path=button_status_path,
        )
        matched = next((d for d in devices if spec in (d['path'], d['by_id']) or resolved == d['path']), None)
        return spec, (matched['name'] if matched else Path(spec).name)

    devices = discover_hid_scanners(
        by_id_dir=by_id_dir,
        sys_input_dir=sys_input_dir,
        button_status_path=button_status_path,
    )
    if not devices:
        raise OSError('未检测到 USB HID 扫码枪设备')
    chosen = devices[0]
    return chosen['by_id'] or chosen['path'], chosen['name']


class HidScannerReader:
    """Background evdev reader for pure USB HID barcode/QR scanners."""

    def __init__(
        self,
        on_code: Callable[[str, float], None],
        *,
        button_status_path: Path | str | None = '/run/rv1126b-gateway/button.json',
        idle_flush_seconds: float = 0.35,
    ) -> None:
        self._on_code = on_code
        self._button_status_path = button_status_path
        self._idle_flush_seconds = idle_flush_seconds
        self._lock = threading.Lock()
        self._active = False
        self._configured_device = 'auto'
        self._generation = 0
        self._stop = False
        self._thread: threading.Thread | None = None
        self._wake_r: int | None = None
        self._wake_w: int | None = None
        self._wake_event = threading.Event()
        self._status: dict[str, Any] = {
            'connection': 'idle',
            'device': '',
            'device_name': '',
            'configured_device': 'auto',
            'last_code': '',
            'last_scan_at': 0.0,
            'scan_count': 0,
            'error': '',
            'updated_at': 0.0,
        }

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            if os.name == 'posix' and self._wake_r is None:
                self._wake_r, self._wake_w = os.pipe()
                os.set_blocking(self._wake_r, False)
                os.set_blocking(self._wake_w, False)
            self._thread = threading.Thread(target=self._run, name='hid-scanner-reader', daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop = True
            self._active = False
            self._generation += 1
            thread = self._thread
        self._signal_wake()
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        with self._lock:
            self._thread = None
            for fd in (self._wake_r, self._wake_w):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            self._wake_r = None
            self._wake_w = None
            self._status['connection'] = 'stopped'
            self._status['updated_at'] = time.time()

    def sync_config(self, active: bool, device: str = 'auto') -> None:
        norm_device = str(device or 'auto').strip() or 'auto'
        with self._lock:
            changed = (bool(active) != self._active) or (norm_device != self._configured_device)
            self._active = bool(active)
            self._configured_device = norm_device
            self._status['configured_device'] = norm_device
            if not self._active:
                self._status['connection'] = 'idle'
                self._status['error'] = ''
                self._status['updated_at'] = time.time()
            if changed:
                self._generation += 1
        if changed:
            self._signal_wake()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def list_devices(self, configured_device: str | None = None) -> dict[str, Any]:
        devices = discover_hid_scanners(button_status_path=self._button_status_path)
        snap = self.status()
        return {
            'devices': devices,
            'configured_device': str(configured_device or snap.get('configured_device') or 'auto'),
            'status': snap,
        }

    def _signal_wake(self) -> None:
        self._wake_event.set()
        wake_w = self._wake_w
        if wake_w is not None:
            try:
                os.write(wake_w, b'1')
            except OSError:
                pass

    def _drain_wake(self) -> None:
        self._wake_event.clear()
        wake_r = self._wake_r
        if wake_r is not None:
            try:
                while os.read(wake_r, 64):
                    pass
            except OSError:
                pass

    def _set_status(self, **kwargs: Any) -> None:
        with self._lock:
            self._status.update(kwargs)
            self._status['updated_at'] = time.time()

    def _emit(self, code_text: str) -> None:
        now = time.time()
        with self._lock:
            self._status['last_code'] = code_text
            self._status['last_scan_at'] = now
            self._status['scan_count'] = int(self._status.get('scan_count', 0)) + 1
            self._status['updated_at'] = now
        try:
            LOGGER.info('hid scanner emitted code=%r (len=%d)', code_text, len(code_text))
            self._on_code(code_text, now)
        except Exception as exc:
            LOGGER.warning('hid scanner callback error: %s', exc)

    @staticmethod
    def _write_led(fd: int, led_code: int, value: int) -> None:
        try:
            os.write(fd, EVENT.pack(0, 0, EV_LED, led_code, int(bool(value))) + EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0))
        except OSError:
            pass

    @classmethod
    def _write_led_states(cls, fd: int, assembler: EvdevBarcodeAssembler) -> None:
        for led_code in (LED_NUML, LED_CAPSL, LED_SCROLLL):
            cls._write_led(fd, led_code, assembler.led_state(led_code))

    def _run(self) -> None:
        assembler = EvdevBarcodeAssembler(idle_flush_seconds=self._idle_flush_seconds)
        last_error = ''
        while True:
            self._drain_wake()
            with self._lock:
                if self._stop:
                    return
                active = self._active
                configured = self._configured_device
                gen = self._generation
            if not active:
                self._wake_event.wait(timeout=0.5)
                continue
            if os.name != 'posix' or fcntl is None:
                self._set_status(connection='disconnected', device='', device_name='', error='当前平台不支持 evdev 扫码枪读取')
                self._wake_event.wait(timeout=1.0)
                continue

            fd = None
            writable = False
            try:
                dev_path, dev_name = resolve_hid_scanner(
                    configured,
                    button_status_path=self._button_status_path,
                )
                try:
                    fd = os.open(dev_path, os.O_RDWR | os.O_NONBLOCK)
                    writable = True
                except OSError:
                    fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)
                    writable = False
                fcntl.ioctl(fd, EVIOCGRAB, 1)
                assembler.reset()
                if writable:
                    self._write_led_states(fd, assembler)
                last_error = ''
                self._set_status(connection='connected', device=dev_path, device_name=dev_name, error='')
                LOGGER.info('hid scanner connected device=%s name=%s writable=%s', dev_path, dev_name, writable)
                pending = b''
                while True:
                    with self._lock:
                        if self._stop or not self._active or self._generation != gen:
                            break
                    timeout = 0.08 if assembler.has_pending() else 0.5
                    watch = [fd] + ([self._wake_r] if self._wake_r is not None else [])
                    ready, _, _ = select.select(watch, [], [], timeout)
                    if self._wake_r is not None and self._wake_r in ready:
                        self._drain_wake()
                        with self._lock:
                            if self._stop or not self._active or self._generation != gen:
                                break
                    if fd in ready:
                        data = os.read(fd, EVENT.size * 64)
                        if not data:
                            raise OSError('扫码枪已断开连接')
                        pending += data
                        now_mono = time.monotonic()
                        while len(pending) >= EVENT.size:
                            _sec, _usec, typ, code, value = EVENT.unpack(pending[:EVENT.size])
                            pending = pending[EVENT.size:]
                            emitted = assembler.feed_event(typ, code, value, now=now_mono)
                            if writable and typ == EV_KEY and value == 1 and code in LOCK_KEY_TO_LED:
                                led_code = LOCK_KEY_TO_LED[code]
                                self._write_led(fd, led_code, assembler.led_state(led_code))
                            if emitted:
                                self._emit(emitted)
                    else:
                        flushed = assembler.flush_if_idle(time.monotonic())
                        if flushed:
                            self._emit(flushed)
            except OSError as exc:
                msg = str(exc)
                if msg != last_error:
                    LOGGER.warning('hid scanner unavailable: %s', msg)
                    last_error = msg
                self._set_status(connection='disconnected', device='', device_name='', error=msg)
                self._wake_event.wait(timeout=1.0)
            finally:
                assembler.reset()
                if fd is not None:
                    try:
                        fcntl.ioctl(fd, EVIOCGRAB, 0)
                    except OSError:
                        pass
                    try:
                        os.close(fd)
                    except OSError:
                        pass
