from __future__ import annotations

import asyncio
from contextlib import nullcontext
import copy
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from gadget_msc_printer.auth import SessionStore
from gadget_msc_printer.config import AppConfig, save_config
from gadget_msc_printer.intake.config import (
    ConfigStore,
    active_mode_profile,
    defaults,
    is_qr_query_mode,
    validate,
)
from gadget_msc_printer.intake.controller import IntakeController
from gadget_msc_printer.intake.hid_scanner import (
    EV_KEY,
    EV_SYN,
    KEY_BACKSPACE,
    KEY_CAPSLOCK,
    KEY_ENTER,
    KEY_KPENTER,
    KEY_LEFTSHIFT,
    SYN_DROPPED,
    EvdevBarcodeAssembler,
    discover_hid_scanners,
    resolve_hid_scanner,
)
from gadget_msc_printer.intake.screen import render as render_screen
from gadget_msc_printer.intake.web import install as install_intake
from gadget_msc_printer.maintenance import MaintenanceManager
from gadget_msc_printer.report_info import ReportInfoManager
from gadget_msc_printer.report_upload import ReportUploadWorker
from gadget_msc_printer.web import ConfigWebApp


class EvdevBarcodeAssemblerTests(unittest.TestCase):
    def _press_release(self, asm: EvdevBarcodeAssembler, code: int, t: float) -> str | None:
        r1 = asm.feed_event(EV_KEY, code, 1, now=t)
        r2 = asm.feed_event(EV_KEY, code, 0, now=t + 0.001)
        return r1 or r2

    def test_decodes_digits_letters_shift_and_enter(self):
        asm = EvdevBarcodeAssembler()
        # Type: "P-6001" + Enter (Shift+p=25, '-'=12, '6'=7, '0'=11, '0'=11, '1'=2)
        asm.feed_event(EV_KEY, KEY_LEFTSHIFT, 1, now=1.0)
        self.assertIsNone(self._press_release(asm, 25, 1.01))
        asm.feed_event(EV_KEY, KEY_LEFTSHIFT, 0, now=1.02)
        for idx, code in enumerate((12, 7, 11, 11, 2)):
            self.assertIsNone(self._press_release(asm, code, 1.03 + idx * 0.01))
        result = self._press_release(asm, KEY_ENTER, 1.10)
        self.assertEqual(result, 'P-6001')
        self.assertFalse(asm.has_pending())

    def test_decodes_url_symbols_capslock_backspace_and_kpenter(self):
        asm = EvdevBarcodeAssembler()
        # Type "aB" with CapsLock + backspace + "?" + KPEnter
        asm.feed_event(EV_KEY, KEY_CAPSLOCK, 1, now=1.0)
        asm.feed_event(EV_KEY, KEY_CAPSLOCK, 0, now=1.01)
        # With CapsLock ON: 'a'(30) -> 'A'; Shift+'b'(48) -> 'b'
        self._press_release(asm, 30, 1.02)
        asm.feed_event(EV_KEY, KEY_LEFTSHIFT, 1, now=1.03)
        self._press_release(asm, 48, 1.04)
        asm.feed_event(EV_KEY, KEY_LEFTSHIFT, 0, now=1.05)
        # Type 'x'(45) then Backspace
        self._press_release(asm, 45, 1.06)
        self._press_release(asm, KEY_BACKSPACE, 1.07)
        # Shifted '/'(53) -> '?'
        asm.feed_event(EV_KEY, KEY_LEFTSHIFT, 1, now=1.08)
        self._press_release(asm, 53, 1.09)
        asm.feed_event(EV_KEY, KEY_LEFTSHIFT, 0, now=1.10)
        self.assertEqual(self._press_release(asm, KEY_KPENTER, 1.11), 'Ab?')

    def test_idle_flush_and_syn_dropped_reset(self):
        asm = EvdevBarcodeAssembler(idle_flush_seconds=0.3)
        self._press_release(asm, 2, 10.0)  # '1'
        self._press_release(asm, 3, 10.05)  # '2'
        self.assertIsNone(asm.flush_if_idle(10.2))
        self.assertEqual(asm.flush_if_idle(10.4), '12')
        self.assertIsNone(asm.flush_if_idle(11.0))

        self._press_release(asm, 4, 20.0)  # '3'
        asm.feed_event(EV_SYN, SYN_DROPPED, 0, now=20.01)
        self.assertFalse(asm.has_pending())


class HidScannerDiscoveryTests(unittest.TestCase):
    def test_discover_excludes_confirmation_button_and_non_usb(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_in = root / 'sys_input'
            # event0: platform power key (bustype 0019)
            (sys_in / 'event0' / 'device' / 'id').mkdir(parents=True)
            (sys_in / 'event0' / 'device' / 'name').write_text('rk805 pwrkey')
            (sys_in / 'event0' / 'device' / 'id' / 'bustype').write_text('0019')
            # event2: confirmation button 514c:8850
            (sys_in / 'event2' / 'device' / 'id').mkdir(parents=True)
            (sys_in / 'event2' / 'device' / 'capabilities').mkdir(parents=True)
            (sys_in / 'event2' / 'device' / 'name').write_text('USB Composite Device Keyboard')
            (sys_in / 'event2' / 'device' / 'id' / 'bustype').write_text('0003')
            (sys_in / 'event2' / 'device' / 'id' / 'vendor').write_text('514c')
            (sys_in / 'event2' / 'device' / 'id' / 'product').write_text('8850')
            (sys_in / 'event2' / 'device' / 'capabilities' / 'key').write_text('ffffffffffffffff')
            # event4: HID barcode scanner 2f50:0301
            (sys_in / 'event4' / 'device' / 'id').mkdir(parents=True)
            (sys_in / 'event4' / 'device' / 'capabilities').mkdir(parents=True)
            (sys_in / 'event4' / 'device' / 'name').write_text('USBKey Chip USBKey Module')
            (sys_in / 'event4' / 'device' / 'id' / 'bustype').write_text('0003')
            (sys_in / 'event4' / 'device' / 'id' / 'vendor').write_text('2f50')
            (sys_in / 'event4' / 'device' / 'id' / 'product').write_text('0301')
            (sys_in / 'event4' / 'device' / 'capabilities' / 'key').write_text('e080ffdf01cfffff fffffffffffffffe')

            btn_json = root / 'button.json'
            btn_json.write_text(json.dumps({'device': '/dev/input/event2'}), encoding='utf-8')

            devices = discover_hid_scanners(
                by_id_dir=root / 'no_by_id',
                sys_input_dir=sys_in,
                button_status_path=btn_json,
            )
            self.assertEqual(len(devices), 1)
            self.assertEqual(devices[0]['path'], '/dev/input/event4')
            self.assertEqual(devices[0]['name'], 'USBKey Chip USBKey Module')
            self.assertEqual(devices[0]['vendor_id'], '2f50')
            self.assertEqual(devices[0]['product_id'], '0301')

            with self.assertRaises(OSError):
                resolve_hid_scanner('/dev/input/event2', by_id_dir=root / 'no_by_id', sys_input_dir=sys_in, button_status_path=btn_json)


class HidScannerConfigAndControllerTests(unittest.TestCase):
    def test_config_validation_and_shared_qr_profile(self):
        cfg = defaults()
        cfg['source_mode'] = 'hid_scanner'
        cfg['hid_scanner'] = {'device': '/dev/input/by-id/usb-scanner-event-kbd'}
        validated = validate(cfg)
        self.assertEqual(validated['source_mode'], 'hid_scanner')
        self.assertEqual(validated['hid_scanner']['device'], '/dev/input/by-id/usb-scanner-event-kbd')
        self.assertTrue(is_qr_query_mode('qr_api'))
        self.assertTrue(is_qr_query_mode('hid_scanner'))
        self.assertFalse(is_qr_query_mode('ocr'))
        self.assertEqual(active_mode_profile(validated)['id'], 'qr')

        # Legacy config without hid_scanner gets default cleanly
        legacy = defaults()
        del legacy['hid_scanner']
        self.assertEqual(validate(legacy)['hid_scanner'], {'device': 'auto'})

        # Unknown source_mode rejected
        bad = defaults()
        bad['source_mode'] = 'unknown_mode'
        with self.assertRaises(ValueError):
            validate(bad)

    def test_hid_scanner_mode_queries_immediately_without_camera_and_shares_qr_rules(self):
        async def scenario():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg_path = root / 'config.yaml'
                data_dir = root / 'data'
                run_dir = root / 'run'
                data_dir.mkdir()
                app_cfg = AppConfig()
                app_cfg.runtime.data_dir = str(data_dir)
                app_cfg.gadget.mode = 'msc_hid'
                save_config(cfg_path, app_cfg)

                store = ConfigStore(root / 'recognition.json')
                rec = defaults()
                rec['source_mode'] = 'hid_scanner'
                rec['qr_api']['endpoint'] = 'http://127.0.0.1:9999/api/client/getMaster'
                rec['qr_api']['param_name'] = 'patientId'
                rec['qr_profile']['actions'] = [
                    {'type': 'input_field', 'field': 'patient_name', 'x': 100, 'y': 200, 'delay_after_ms': 0},
                    {'type': 'input_field', 'field': 'patient_id', 'x': 100, 'y': 240, 'delay_after_ms': 0},
                ]
                store.save(rec)

                controller = IntakeController(cfg_path, data_dir, run=run_dir, store=store)
                queried = []

                def fake_querier(code, qr_cfg, **kwargs):
                    queried.append(code)
                    if code == '60019825336':
                        return {'patientName': '张三', 'patientId': '60019825336', 'sex': '男'}, {'query_ms': 12.5}
                    if code == '60019825337':
                        return {'patientName': '李四', 'patientId': '60019825337', 'sex': '女'}, {'query_ms': 10.0}
                    return None, {'query_ms': 8.0}

                controller.qr_querier = fake_querier

                # Camera is offline (camera_fresh=False), yet hid_scanner stays ready and camera.env keeps OCR/QR off.
                controller.observe({}, {}, {}, now=time.monotonic(), camera_fresh=False)
                self.assertEqual(controller.phase, 'waiting_paper')
                self.assertEqual(controller.reason, '')
                env_text = (run_dir / 'camera.env').read_text(encoding='utf-8')
                self.assertIn('RECOGNITION_ENABLED=0\n', env_text)
                self.assertIn('QR_SCAN_ENABLED=0\n', env_text)

                # Scan patient 1 via URL -> extracts patientId automatically using shared qr_api logic
                await controller.handle_hid_scanner_code('https://hosp.test/q?patientId=60019825336')
                self.assertEqual(queried, ['60019825336'])
                self.assertEqual(controller.phase, 'waiting_entry')
                self.assertEqual(controller.scanned_code, '60019825336')
                self.assertEqual(controller.fields['patient_name']['value'], '张三')
                self.assertEqual(controller.fields['patient_surname']['value'], '张')

                # Scan patient 2 immediately replaces waiting_entry with no camera cooldown
                await controller.handle_hid_scanner_code('60019825337')
                self.assertEqual(queried, ['60019825336', '60019825337'])
                self.assertEqual(controller.phase, 'waiting_entry')
                self.assertEqual(controller.fields['patient_name']['value'], '李四')

                # Physical confirmation press succeeds even without camera and executes shared qr_profile actions
                typed = []

                class FakeHid:
                    async def input_text(self, text, x, y, field=''):
                        typed.append((field, text, x, y))

                    def close_usb_gadget_fds(self, reason=''):
                        pass

                now_mono = time.monotonic()
                controller.last_observed_at = now_mono
                controller.ready_at = now_mono - 0.1
                with (
                    mock.patch.object(controller, '_usb_hid_blocker', return_value=''),
                    mock.patch.object(controller, '_hid_output', return_value=FakeHid()),
                    mock.patch('gadget_msc_printer.intake.controller.usb_lock', return_value=nullcontext()),
                ):
                    await controller.press(now_mono, 1)
                    if controller.entry_task:
                        await controller.entry_task

                self.assertEqual(controller.phase, 'complete')
                self.assertEqual(typed, [('patient_name', '李四', 100, 200), ('patient_id', '60019825337', 100, 240)])

                # Switching back to qr_api retains the exact same qr_api and qr_profile settings
                updated = copy.deepcopy(controller.config)
                updated['source_mode'] = 'qr_api'
                controller.save_config(updated)
                self.assertEqual(controller.config['source_mode'], 'qr_api')
                self.assertEqual(active_mode_profile(controller.config)['actions'], rec['qr_profile']['actions'])
                await controller.close()

        asyncio.run(scenario())

    def test_screen_renders_hid_scanner_states(self):
        base = {
            'source_mode': 'hid_scanner',
            'phase': 'waiting_paper',
            'enabled': True,
            'report_enabled': True,
            'ip_address': '192.168.20.173',
            'hid_scanner': {'connection': 'connected'},
            'report': {'upload_enabled': True, 'counts': {}},
        }
        connected_img = render_screen(base, now=100)
        disconnected_img = render_screen({**base, 'hid_scanner': {'connection': 'disconnected'}}, now=100)
        self.assertNotEqual(connected_img.tobytes(), disconnected_img.tobytes())
        complete_img = render_screen({**base, 'phase': 'complete'}, now=100)
        self.assertEqual(complete_img.size, (552, 368))

    def test_web_api_lists_hid_scanners_and_switches_three_modes(self):
        async def scenario():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg_path = root / 'config.yaml'
                data_dir = root / 'data'
                data_dir.mkdir()
                app_cfg = AppConfig()
                app_cfg.runtime.data_dir = str(data_dir)
                app_cfg.web.username = 'admin'
                app_cfg.web.password = 'secret1234'
                app_cfg.web.static_dir = str(root / 'static')
                app_cfg.upload.state_db = str(data_dir / 'jobs.sqlite3')
                (root / 'static').mkdir(parents=True, exist_ok=True)
                save_config(cfg_path, app_cfg)

                report_info = ReportInfoManager(data_dir / 'ReportInfo.xml')
                uploader = ReportUploadWorker(app_cfg.upload, app_cfg.pdf, report_info)
                maintenance = MaintenanceManager(
                    app_cfg.cleanup,
                    app_cfg.runtime,
                    app_cfg.pdf,
                    app_cfg.printer,
                    app_cfg.msc,
                    uploader.store,
                )
                web_app = ConfigWebApp(
                    cfg_path,
                    app_cfg,
                    SessionStore(8),
                    report_info,
                    uploader,
                    maintenance,
                )
                with (
                    mock.patch.object(IntakeController, 'start', mock.AsyncMock()),
                    mock.patch.object(IntakeController, 'close', mock.AsyncMock()),
                ):
                    install_intake(web_app)
                try:
                    async with TestClient(TestServer(web_app.app)) as client:
                        login = await client.post('/api/login', json={'username': 'admin', 'password': 'secret1234'})
                        self.assertEqual(login.status, 200)
                        csrf = (await login.json())['csrf']
                        headers = {'X-CSRF-Token': csrf}

                        res = await client.get('/api/recognition/hid-scanner/devices')
                        self.assertEqual(res.status, 200)
                        payload = await res.json()
                        self.assertTrue(payload['ok'])
                        self.assertIn('devices', payload)
                        self.assertEqual(payload['configured_device'], 'auto')

                        cfg_resp = await client.get('/api/recognition/config')
                        cfg = (await cfg_resp.json())['config']
                        for mode in ('hid_scanner', 'qr_api', 'ocr'):
                            cfg['source_mode'] = mode
                            put = await client.put('/api/recognition/config', json=cfg, headers=headers)
                            self.assertEqual(put.status, 200)
                            body = await put.json()
                            self.assertEqual(body['config']['source_mode'], mode)
                finally:
                    web_app.intake.history.close()

        asyncio.run(scenario())

    def test_sync_camera_service_stops_camera_in_hid_scanner_mode_and_restores_on_switch(self):
        async def scenario():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg_path = root / 'config.yaml'
                data_dir = root / 'data'
                run_dir = root / 'run'
                data_dir.mkdir()
                app_cfg = AppConfig()
                app_cfg.runtime.data_dir = str(data_dir)
                save_config(cfg_path, app_cfg)

                store = ConfigStore(root / 'recognition.json')
                rec = defaults()
                rec['source_mode'] = 'hid_scanner'
                rec['preview_enabled'] = False
                store.save(rec)

                controller = IntakeController(cfg_path, data_dir, run=run_dir, store=store)
                calls = []

                async def fake_systemctl(action, *units):
                    calls.append((action, units))

                controller._run_systemctl = fake_systemctl
                await controller.sync_camera_service()
                self.assertEqual(calls, [('stop', ('rv1126b-gateway-preview.service', 'rv1126b-gateway-camera.service'))])

                calls.clear()
                updated = copy.deepcopy(controller.config)
                updated['source_mode'] = 'qr_api'
                updated['preview_enabled'] = True
                controller.save_config(updated)
                await controller.sync_camera_service()
                self.assertEqual(
                    calls,
                    [
                        ('start', ('rv1126b-gateway-camera.service',)),
                        ('start', ('rv1126b-gateway-preview.service',)),
                    ],
                )
                await controller.close()

        asyncio.run(scenario())


if __name__ == '__main__':
    unittest.main()
