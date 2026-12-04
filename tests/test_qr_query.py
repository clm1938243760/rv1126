from __future__ import annotations

import asyncio
from contextlib import nullcontext
import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from gadget_msc_printer.auth import SessionStore
from gadget_msc_printer.config import AppConfig, save_config
from gadget_msc_printer.intake.config import ConfigStore, defaults, validate
from gadget_msc_printer.intake.controller import IntakeController
from gadget_msc_printer.intake.qr_query import (
    extract_candidates,
    flatten_record_fields,
    map_record_to_fields,
    query_api_for_code,
    query_code_for_test,
    resolve_query_endpoint,
    scan_and_query_jpeg,
)
from gadget_msc_printer.intake.screen import render as render_screen
from gadget_msc_printer.intake.web import install as install_intake
from gadget_msc_printer.maintenance import MaintenanceManager
from gadget_msc_printer.report_info import ReportInfoManager
from gadget_msc_printer.report_upload import ReportUploadWorker
from gadget_msc_printer.web import ConfigWebApp


class _MockApiServer:
    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _handle(self, method: str):
                length = int(self.headers.get('Content-Length', '0') or '0')
                body = self.rfile.read(length).decode('utf-8') if length else ''
                parsed = urlsplit(self.path)
                req = {
                    'method': method,
                    'path': parsed.path,
                    'query': {k: v[0] for k, v in parse_qs(parsed.query).items()},
                    'headers': dict(self.headers.items()),
                    'body': body,
                }
                outer.requests.append(req)
                status, payload = outer.handler_fn(req)
                data = payload.encode('utf-8') if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json;charset=UTF-8')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._handle('GET')

            def do_POST(self):
                self._handle('POST')

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f'http://127.0.0.1:{self.port}'

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class QrQueryCoreTests(unittest.TestCase):
    def test_extract_candidates_prioritizes_plain_ids_and_deduplicates(self):
        codes = [
            {'type': 'QR-Code', 'text': 'https://p1.tjhapp.com.cn/p?cardno=60019825336&n=1', 'polygon': [[1, 1], [2, 1], [2, 2], [1, 2]]},
            {'type': 'QR-Code', 'text': '60019825336', 'polygon': [[10, 10], [20, 10], [20, 20], [10, 20]]},
            {'type': 'QR-Code', 'text': '126081503386', 'polygon': [[30, 30], [40, 30], [40, 40], [30, 40]]},
        ]
        cands = extract_candidates(codes, {'param_name': 'patientId'})
        values = [c['value'] for c in cands]
        self.assertEqual(values[:2], ['60019825336', '126081503386'])
        self.assertEqual(values.count('60019825336'), 1)

    def test_extract_candidates_with_url_param_and_regex(self):
        codes = [
            {'type': 'QR-Code', 'text': 'https://example.org/scan?cardno=PAT-001234&x=1', 'polygon': []},
            {'type': 'QR-Code', 'text': 'plain-ignored', 'polygon': []},
        ]
        cands = extract_candidates(codes, {'url_param': 'cardno', 'code_regex': r'PAT-(\d+)'})
        self.assertEqual([c['value'] for c in cands], ['001234'])

        cands_no_group = extract_candidates(
            [{'type': 'QR-Code', 'text': 'ID:998877', 'polygon': []}],
            {'code_regex': r'\d+'},
        )
        self.assertEqual([c['value'] for c in cands_no_group], ['998877'])

    def test_resolve_endpoint_uses_upload_origin_fallback(self):
        self.assertEqual(
            resolve_query_endpoint({}, 'http://192.168.112.139:9081/api/client/uploadOriginalReport'),
            'http://192.168.112.139:9081/api/client/getMaster',
        )
        self.assertEqual(
            resolve_query_endpoint({'endpoint': 'http://10.0.0.1/custom'}, 'http://192.168.112.139:9081/x'),
            'http://10.0.0.1/custom',
        )
        with self.assertRaisesRegex(ValueError, 'qr_api_not_configured'):
            resolve_query_endpoint({}, '')

    def test_query_api_get_post_and_errors(self):
        def handler(req):
            if req['path'] == '/api/client/getMaster':
                pid = req['query'].get('patientId')
                if pid == '60019825336':
                    return 200, {'code': 'SUCCESS', 'success': True, 'data': {'patientName': '周安楠', 'patientId': pid, 'sex': '男'}}
                return 200, {'code': 'SUCCESS', 'success': True, 'data': None}
            if req['path'] == '/api/client/getExamMaster':
                body = json.loads(req['body'])
                return 200, {'code': 'SUCCESS', 'success': True, 'data': [{'patientName': '李四', 'hisExamNo': body['hisExamNo']}]}
            if req['path'] == '/broken':
                return 500, {'error': 'boom'}
            return 200, 'not-json'

        with _MockApiServer(handler) as api:
            record, meta = query_api_for_code(
                '60019825336',
                {'method': 'GET', 'param_name': 'patientId'},
                upload_endpoint=f'{api.base_url}/api/client/uploadOriginalReport',
                default_hospital_code='tejian01',
            )
            self.assertEqual(record['patientName'], '周安楠')
            self.assertEqual(meta['http_status'], 200)
            self.assertEqual(api.requests[-1]['headers'].get('Hospitalcode') or api.requests[-1]['headers'].get('hospitalCode'), 'tejian01')

            none_record, _ = query_api_for_code(
                '000000',
                {'method': 'GET', 'param_name': 'patientId'},
                upload_endpoint=f'{api.base_url}/api/client/uploadOriginalReport',
            )
            self.assertIsNone(none_record)

            post_record, _ = query_api_for_code(
                'R202612030001',
                {'endpoint': f'{api.base_url}/api/client/getExamMaster', 'method': 'POST', 'param_name': 'hisExamNo', 'item_codes': 'rtcf', 'hospital_code': 'H01'},
            )
            self.assertEqual(post_record['patientName'], '李四')
            sent_body = json.loads(api.requests[-1]['body'])
            self.assertEqual(sent_body, {'hisExamNo': 'R202612030001', 'itemCodes': 'rtcf'})

            with self.assertRaisesRegex(RuntimeError, 'qr_api_failed: HTTP 500'):
                query_api_for_code('1', {'endpoint': f'{api.base_url}/broken'})

            with self.assertRaisesRegex(RuntimeError, 'invalid JSON'):
                query_api_for_code('1', {'endpoint': f'{api.base_url}/badjson'})

    def test_map_record_to_fields_with_aliases_explicit_mapping_and_derived(self):
        cfg = defaults()
        profile = cfg['profiles'][0]
        profile['fields'].append({'field_key': 'birthday', 'label': '出生日期', 'enabled': True, 'required': False})
        profile['fields'].append({'field_key': 'scan_raw', 'label': '扫码原值', 'enabled': True, 'required': False})
        profile['derived_fields'].append({'field_key': 'birth_year', 'label': '出生年', 'source': 'birthday', 'operation': 'year', 'enabled': True, 'required': False})
        record = {
            'patient': {'fullName': '欧阳修'},
            'patientId': '60019825336',
            'sex': '男',
            'age': '32岁',
            'birthday': '1994-05-06',
        }
        qr_cfg = {'field_mapping': {'patient_name': 'patient.fullName', 'scan_raw': '$qr_code'}}
        fields, missing = map_record_to_fields(record, profile, qr_cfg, scanned_code='60019825336')
        self.assertEqual(missing, [])
        self.assertEqual(fields['patient_name']['value'], '欧阳修')
        self.assertEqual(fields['patient_surname']['value'], '欧阳')
        self.assertEqual(fields['patient_given_name']['value'], '修')
        self.assertEqual(fields['patient_id']['value'], '60019825336')
        self.assertEqual(fields['birth_year']['value'], '1994')
        self.assertEqual(fields['scan_raw']['value'], '60019825336')

    def test_scan_and_query_jpeg_falls_back_across_multiple_qr_codes(self):
        cfg = defaults()
        profile = cfg['profiles'][0]
        fake_codes = [
            {'type': 'QR-Code', 'text': 'UNKNOWN_CODE', 'polygon': [[1, 1], [2, 1], [2, 2], [1, 2]]},
            {'type': 'QR-Code', 'text': '60019825336', 'polygon': [[10, 10], [50, 10], [50, 50], [10, 50]]},
        ]

        def fake_decoder(_bytes, include_barcodes=False):
            return fake_codes

        def fake_querier(code, qr_cfg, upload_endpoint='', default_hospital_code=''):
            if code == '60019825336':
                return {'patientName': '周安楠', 'patientId': code, 'sex': '男', 'age': '28'}, {'http_status': 200, 'query_ms': 12.5}
            return None, {'http_status': 200, 'query_ms': 5.0}

        res = scan_and_query_jpeg(b'jpeg', profile, cfg['qr_api'], decoder=fake_decoder, querier=fake_querier)
        self.assertEqual(res['status'], 'accepted')
        self.assertEqual(res['matched_code'], '60019825336')
        self.assertEqual(res['fields']['patient_name']['value'], '周安楠')
        self.assertEqual(res['fields']['patient_surname']['value'], '周')
        self.assertEqual(res['fields']['patient_given_name']['value'], '安楠')


class QrConfigValidationTests(unittest.TestCase):
    def test_source_mode_and_qr_api_validation_and_revision(self):
        cfg = defaults()
        self.assertEqual(cfg['source_mode'], 'ocr')
        cfg['source_mode'] = 'qr_api'
        cfg['qr_api']['endpoint'] = 'http://192.168.112.139:9081/api/client/getMaster'
        cfg['qr_api']['field_mapping'] = {'patient_name': 'patientName', 'empty_ignored': '   '}
        validated = validate(cfg)
        self.assertEqual(validated['qr_api']['field_mapping'], {'patient_name': 'patientName'})

        with tempfile.TemporaryDirectory() as td:
            store = ConfigStore(Path(td) / 'recognition.json')
            first = store.load()
            rev1 = first['schema_revision']
            updated = copy.deepcopy(first)
            updated['source_mode'] = 'qr_api'
            saved = store.save(updated)
            self.assertEqual(saved['schema_revision'], rev1 + 1)

        bad = defaults()
        bad['source_mode'] = 'invalid'
        with self.assertRaises(ValueError):
            validate(bad)

        bad = defaults()
        bad['qr_api']['endpoint'] = 'ftp://bad'
        with self.assertRaises(ValueError):
            validate(bad)

        bad = defaults()
        bad['qr_api']['code_regex'] = '[unclosed'
        with self.assertRaises(ValueError):
            validate(bad)


class QrControllerAndWebTests(unittest.IsolatedAsyncioTestCase):
    def _make_controller(self, td: str) -> IntakeController:
        root = Path(td)
        cfg_path = root / 'config.yaml'
        app_cfg = AppConfig()
        app_cfg.runtime.data_dir = str(root / 'data')
        app_cfg.upload.endpoint = 'http://127.0.0.1:9081/api/client/uploadOriginalReport'
        app_cfg.upload.hospital_code = 'tejian01'
        save_config(cfg_path, app_cfg)
        ctrl = IntakeController(cfg_path, root / 'data')
        ctrl.run = root / 'run'
        ctrl.run.mkdir(parents=True, exist_ok=True)
        ctrl.publish_control()
        return ctrl

    async def test_qr_auto_flow_disables_rknn_and_fills_without_paper(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = self._make_controller(td)
            try:
                cfg = copy.deepcopy(ctrl.config)
                cfg['source_mode'] = 'qr_api'
                cfg['mode'] = 'auto'
                cfg['removal_seconds'] = 0.1
                cfg['profiles'][0]['actions'] = [{'type': 'input_field', 'field': 'patient_name', 'x': 100, 'y': 200}]
                ctrl.save_config(cfg)

                env_text = (ctrl.run / 'camera.env').read_text(encoding='utf-8')
                self.assertIn('RECOGNITION_ENABLED=0', env_text)

                (ctrl.run / 'preview.jpg').write_bytes(b'fake-jpeg')
                decoded_state = {'codes': [{'type': 'QR-Code', 'text': '60019825336', 'polygon': [[10, 10], [40, 10], [40, 40], [10, 40]]}]}
                ctrl.qr_decoder = lambda _b, include_barcodes=False: list(decoded_state['codes'])
                ctrl.qr_querier = lambda code, qr_cfg, upload_endpoint='', default_hospital_code='': (
                    {'patientName': '周安楠', 'patientId': code, 'sex': '男', 'age': '28'},
                    {'http_status': 200, 'query_ms': 9.0, 'url': 'http://mock/getMaster'},
                )

                now = time.monotonic()
                ctrl.observe({}, {'paper_detected': False, 'frame_size': {'width': 3840, 'height': 2160}}, {}, now=now, camera_fresh=True)
                self.assertEqual(ctrl.phase, 'waiting_paper')

                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(ctrl.phase, 'waiting_entry')
                self.assertEqual(ctrl.scanned_code, '60019825336')
                self.assertEqual(ctrl.fields['patient_name']['value'], '周安楠')
                self.assertEqual(ctrl.snapshot()['source_mode'], 'qr_api')
                self.assertEqual(len(ctrl.snapshot()['qr_polygons']), 1)

                filled = []
                async def fake_fill(profile, values, cid, guard):
                    filled.append((cid, dict(values)))
                    ctrl.phase = 'complete'

                ctrl._usb_hid_blocker = lambda: ''
                ctrl.fill = fake_fill

                ctrl.ready_at = time.monotonic() - 0.05
                ctrl.last_observed_at = time.monotonic()
                with mock.patch('gadget_msc_printer.intake.controller.usb_lock', return_value=nullcontext()):
                    await ctrl.press(time.monotonic(), 1)
                self.assertEqual(ctrl.phase, 'entering')
                await ctrl.entry_task
                self.assertEqual(ctrl.phase, 'complete')
                self.assertEqual(filled[0][1]['patient_name'], '周安楠')

                # Pulling QR out of frame resets round after absence threshold
                decoded_state['codes'] = []
                ctrl._qr_last_scan_at = 0.0
                await ctrl._run_qr_scan_once(b'fake-jpeg', manual=False)
                ctrl._qr_absent_since = time.monotonic() - 1.0
                await ctrl._run_qr_scan_once(b'fake-jpeg', manual=False)
                self.assertEqual(ctrl.phase, 'waiting_paper')
                self.assertEqual(ctrl.scanned_code, '')
            finally:
                ctrl.history.close()

    async def test_qr_manual_trigger_and_reset_and_test_endpoint(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = self._make_controller(td)
            try:
                cfg = copy.deepcopy(ctrl.config)
                cfg['source_mode'] = 'qr_api'
                cfg['mode'] = 'manual'
                ctrl.save_config(cfg)
                (ctrl.run / 'preview.jpg').write_bytes(b'fake-jpeg')
                ctrl.qr_decoder = lambda _b, include_barcodes=False: [
                    {'type': 'QR-Code', 'text': 'P001', 'polygon': [[0, 0], [10, 0], [10, 10], [0, 10]]}
                ]
                ctrl.qr_querier = lambda code, qr_cfg, upload_endpoint='', default_hospital_code='': (
                    {'patientName': '张三', 'patientId': code, 'sex': '男', 'age': '30'},
                    {'http_status': 200, 'query_ms': 4.0},
                )
                ctrl.observe({}, {'paper_detected': False}, {}, now=time.monotonic(), camera_fresh=True)
                self.assertEqual((ctrl.phase, ctrl.reason), ('waiting_paper', 'press_enter_to_recognize'))
                ctrl._maybe_schedule_qr_scan()
                self.assertIsNone(ctrl._qr_task)

                await ctrl.press(time.monotonic(), 1)
                self.assertIsNotNone(ctrl._qr_task)
                await ctrl._qr_task
                self.assertEqual(ctrl.phase, 'waiting_entry')

                test_res = await ctrl.test_qr_scan()
                self.assertEqual(test_res['status'], 'accepted')
                self.assertEqual(test_res['matched_code'], 'P001')

                snap = ctrl.reset_qr_round()
                self.assertEqual(snap['phase'], 'waiting_paper')
                self.assertEqual(snap['qr_code'], '')

                # Switching source_mode while waiting_entry invalidates the pending round; entering stays blocked.
                ctrl.phase = 'waiting_entry'
                ctrl.capture_id = 'cap-old'
                switch_cfg = copy.deepcopy(ctrl.config)
                switch_cfg['source_mode'] = 'ocr'
                ctrl.save_config(switch_cfg)
                self.assertEqual(ctrl.config['source_mode'], 'ocr')
                self.assertEqual(ctrl.phase, 'waiting_paper')
                self.assertIn('cap-old', ctrl.invalid)

                ctrl.phase = 'entering'
                back_cfg = copy.deepcopy(ctrl.config)
                back_cfg['source_mode'] = 'qr_api'
                with self.assertRaises(RuntimeError):
                    ctrl.save_config(back_cfg)
            finally:
                ctrl.history.close()

    async def test_controller_prefers_native_rknn_zxing_json_without_jpeg_decode(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = self._make_controller(td)
            try:
                cfg = copy.deepcopy(ctrl.config)
                cfg['source_mode'] = 'qr_api'
                cfg['mode'] = 'auto'
                cfg['qr_api']['include_barcodes'] = True
                ctrl.save_config(cfg)

                env_text = (ctrl.run / 'camera.env').read_text(encoding='utf-8')
                self.assertIn('RECOGNITION_ENABLED=0', env_text)
                self.assertIn('QR_SCAN_ENABLED=1', env_text)
                self.assertIn('QR_INCLUDE_BARCODES=1', env_text)

                native_payload = {
                    'ok': True,
                    'engine': 'rknn_zxing',
                    'sequence': 42,
                    'trigger': 0,
                    'include_barcodes': True,
                    'frame_size': {'width': 3840, 'height': 2160},
                    'codes': [
                        {
                            'type': 'QR-Code',
                            'text': '60019825336',
                            'score': 0.94,
                            'source': 'npu_crop',
                            'polygon': [[100, 100], [260, 100], [260, 260], [100, 260]],
                        }
                    ],
                    'timings': {'rga_ms': 1.8, 'npu_ms': 21.5, 'decode_ms': 4.2, 'total_ms': 27.5},
                }
                (ctrl.run / 'native-qr.json').write_text(json.dumps(native_payload), encoding='utf-8')
                ctrl.qr_querier = lambda code, qr_cfg, upload_endpoint='', default_hospital_code='': (
                    {'patientName': '周安楠', 'patientId': code, 'sex': '男', 'age': '28'},
                    {'http_status': 200, 'query_ms': 12.0, 'url': 'http://mock/getMaster'},
                )

                now = time.monotonic()
                ctrl.observe({}, {'paper_detected': False, 'frame_size': {'width': 3840, 'height': 2160}}, {}, now=now, camera_fresh=True)
                ctrl._maybe_schedule_qr_scan()
                self.assertIsNotNone(ctrl._qr_task)
                await ctrl._qr_task
                self.assertEqual(ctrl.phase, 'waiting_entry')
                self.assertEqual(ctrl.qr_engine, 'rknn_zxing')
                self.assertEqual(ctrl.scanned_code, '60019825336')
                self.assertEqual(ctrl.fields['patient_name']['value'], '周安楠')
                self.assertEqual(ctrl.timings['npu_ms'], 21.5)
                self.assertEqual(ctrl.snapshot()['qr_engine'], 'rknn_zxing')
            finally:
                ctrl.history.close()

    async def test_qr_wake_ack_same_code_sleep_new_code_replace_and_entering_lock(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / 'config.yaml'
            save_config(cfg_path, AppConfig())
            ctrl = IntakeController(cfg_path, root / 'data', run=root / 'run')
            try:
                cfg = copy.deepcopy(ctrl.config)
                cfg['enabled'] = True
                cfg['source_mode'] = 'qr_api'
                ctrl.save_config(cfg)

                queried = []
                def mock_query(code, qr_cfg, upload_endpoint='', default_hospital_code=''):
                    queried.append(code)
                    if code == '60019825336':
                        return {'patientName': '周安楠', 'patientId': code, 'sex': '男', 'age': '28'}, {'http_status': 200, 'query_ms': 10.0}
                    if code == '60019825337':
                        return {'patientName': '李四', 'patientId': code, 'sex': '女', 'age': '30'}, {'http_status': 200, 'query_ms': 11.0}
                    return None, {'http_status': 200, 'query_ms': 8.0}

                ctrl.qr_querier = mock_query
                live_active = {'paper_detected': False, 'reason': 'qr_mode_live', 'frame_size': {'width': 3840, 'height': 2160}}
                ctrl.observe({}, live_active, {}, now=time.monotonic(), camera_fresh=True)

                def write_native_qr(wake_id, codes, bump_mtime_ns=1):
                    p = ctrl.run / 'native-qr.json'
                    p.write_text(json.dumps({
                        'ok': True, 'engine': 'rknn_zxing', 'sequence': wake_id * 10 + bump_mtime_ns,
                        'trigger': 0, 'wake_id': wake_id, 'awake': True,
                        'include_barcodes': False, 'frame_size': {'width': 3840, 'height': 2160},
                        'codes': [{'type': 'QR-Code', 'text': c, 'score': 0.9, 'source': 'npu_crop', 'polygon': [[10, 10], [80, 10], [80, 80], [10, 80]]} for c in codes],
                        'timings': {'rga_ms': 12.0, 'npu_ms': 32.0, 'decode_ms': 15.0, 'total_ms': 59.0},
                    }), encoding='utf-8')
                    st = p.stat()
                    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + bump_mtime_ns * 1_000_000))

                # 1. Wake 1: new patient accepted -> QR_ACCEPTED_WAKE=1
                write_native_qr(1, ['60019825336'], 1)
                ctrl._qr_last_scan_at = 0.0
                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(ctrl.phase, 'waiting_entry')
                self.assertEqual(ctrl.scanned_code, '60019825336')
                self.assertIn('QR_ACCEPTED_WAKE=1\n', (ctrl.run / 'camera.env').read_text(encoding='utf-8'))
                self.assertEqual(queried, ['60019825336'])

                # 2. Wake 2: same patient code -> ignored without re-querying AND acks wake_id=2 to sleep
                write_native_qr(2, ['60019825336'], 2)
                ctrl._qr_last_scan_at = 0.0
                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(ctrl.scanned_code, '60019825336')
                self.assertEqual(queried, ['60019825336'])
                self.assertIn('QR_ACCEPTED_WAKE=2\n', (ctrl.run / 'camera.env').read_text(encoding='utf-8'))

                # 3. Wake 3: unrelated code not found -> keeps previous patient and does NOT ack wake 3
                write_native_qr(3, ['126081503386'], 3)
                ctrl._qr_last_scan_at = 0.0
                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(ctrl.phase, 'waiting_entry')
                self.assertEqual(ctrl.scanned_code, '60019825336')
                self.assertIn('QR_ACCEPTED_WAKE=2\n', (ctrl.run / 'camera.env').read_text(encoding='utf-8'))

                # 4. Wake 3 next frame: new valid patient code -> replaces previous patient AND acks wake 3
                write_native_qr(3, ['60019825337'], 4)
                ctrl._qr_last_scan_at = 0.0
                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(ctrl.phase, 'waiting_entry')
                self.assertEqual(ctrl.scanned_code, '60019825337')
                self.assertEqual(ctrl.fields['patient_name']['value'], '李四')
                self.assertIn('QR_ACCEPTED_WAKE=3\n', (ctrl.run / 'camera.env').read_text(encoding='utf-8'))

                # 5. During HID entering: QR_FILLING=1, QR_SCAN_ENABLED=0, incoming QR ignored
                ctrl.phase = 'entering'
                ctrl.publish_control()
                env_text = (ctrl.run / 'camera.env').read_text(encoding='utf-8')
                self.assertIn('QR_FILLING=1\n', env_text)
                self.assertIn('QR_SCAN_ENABLED=0\n', env_text)
                write_native_qr(4, ['60019825336'], 5)
                ctrl._qr_last_scan_at = 0.0
                ctrl._qr_task = None
                ctrl._maybe_schedule_qr_scan()
                self.assertIsNone(ctrl._qr_task)

                # 6. Native sleep mode with stale/missing native-qr.json must NOT fall back to ZBar preview.jpg
                ctrl.phase = 'waiting_entry'
                (ctrl.run / 'native-qr.json').unlink()
                (ctrl.run / 'preview.jpg').write_bytes(b'fake-jpeg')
                ctrl.observe({}, {'paper_detected': False, 'reason': 'qr_mode_sleep', 'frame_size': {'width': 3840, 'height': 2160}}, {}, now=time.monotonic(), camera_fresh=True)
                ctrl._qr_task = None
                ctrl._maybe_schedule_qr_scan()
                self.assertIsNone(ctrl._qr_task)
                self.assertFalse(ctrl.snapshot()['qr_scanning'])

                # 7. Active native QR scan exposes qr_scanning=True in snapshot and sets qr_scan_started_at
                ctrl.observe({}, {'paper_detected': False, 'reason': 'qr_mode_live', 'frame_size': {'width': 3840, 'height': 2160}}, {}, now=time.monotonic(), camera_fresh=True)
                snap_live = ctrl.snapshot()
                self.assertTrue(snap_live['qr_scanning'])
                self.assertGreater(snap_live['qr_scan_started_at'], 0.0)
                ctrl.phase = 'entering'
                snap_enter = ctrl.snapshot()
                self.assertFalse(snap_enter['qr_scanning'])
                self.assertEqual(snap_enter['qr_scan_started_at'], 0.0)
            finally:
                ctrl.history.close()

    async def test_per_code_not_found_cache_allows_new_valid_code_in_same_frame(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / 'config.yaml'
            app_cfg = AppConfig()
            app_cfg.upload.endpoint = 'http://192.168.112.27:19010/api/client/uploadOriginalReport'
            save_config(cfg_path, app_cfg)
            ctrl = IntakeController(cfg_path, root / 'data', run=root / 'run')
            queried = []

            def fake_query(code, qr_cfg, upload_endpoint='', default_hospital_code=''):
                queried.append(code)
                if code == '60019825336':
                    return {'patientName': '周安楠', 'patientId': code}, {'http_status': 200, 'query_ms': 12.0}
                if code == 'P2026120313041700001':
                    return {'patientName': '周公', 'patientId': code}, {'http_status': 200, 'query_ms': 10.0}
                return None, {'http_status': 200, 'query_ms': 25.0}

            try:
                cfg = copy.deepcopy(ctrl.config)
                cfg['enabled'] = True
                cfg['source_mode'] = 'qr_api'
                cfg['mode'] = 'auto'
                ctrl.save_config(cfg)
                ctrl.qr_querier = fake_query
                ctrl.observe({}, {'paper_detected': False, 'reason': 'qr_mode_live', 'frame_size': {'width': 3840, 'height': 2160}}, {}, now=time.monotonic(), camera_fresh=True)
                def write_native_qr(wake_id, codes, bump_ms):
                    p = ctrl.run / 'native-qr.json'
                    p.write_text(json.dumps({
                        'ok': True,
                        'engine': 'rknn_zxing',
                        'sequence': wake_id * 10 + bump_ms,
                        'trigger': 0,
                        'wake_id': wake_id,
                        'awake': True,
                        'include_barcodes': False,
                        'frame_size': {'width': 3840, 'height': 2160},
                        'codes': [{'type': 'QR-Code', 'text': c, 'score': 0.9, 'source': 'npu_crop', 'polygon': [[10, 10], [80, 10], [80, 80], [10, 80]]} for c in codes],
                        'timings': {'rga_ms': 12.0, 'npu_ms': 32.0, 'decode_ms': 15.0, 'total_ms': 59.0},
                    }), encoding='utf-8')
                    st = p.stat()
                    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + bump_ms * 1_000_000))

                # 1. Frame 1 decodes only the non-patient QR -> exception, caches miss, does NOT ack wake 1
                write_native_qr(1, ['126081503386'], 1)
                ctrl._qr_last_scan_at = 0.0
                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(ctrl.phase, 'exception')
                self.assertEqual(ctrl.reason, 'qr_patient_not_found')
                self.assertEqual(queried, ['126081503386'])

                # 2. Frame 2 still only has cached miss -> 0 extra API calls
                write_native_qr(1, ['126081503386'], 2)
                ctrl._qr_last_scan_at = 0.0
                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(queried, ['126081503386'])

                # 3. Frame 3 (immediately after, within 3s) decodes BOTH invalid + valid patient QR:
                # MUST NOT be blocked by previous exception, MUST skip cached invalid QR, query ONLY valid QR, and ack wake 1
                write_native_qr(1, ['126081503386', '60019825336'], 3)
                ctrl._qr_last_scan_at = 0.0
                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(ctrl.phase, 'waiting_entry')
                self.assertEqual(ctrl.scanned_code, '60019825336')
                self.assertEqual(ctrl.fields['patient_name']['value'], '周安楠')
                self.assertEqual(queried, ['126081503386', '60019825336'])
                self.assertIn('QR_ACCEPTED_WAKE=1\n', (ctrl.run / 'camera.env').read_text(encoding='utf-8'))

                # 4. Swapping from valid result to another slip with a new invalid QR + new valid QR:
                # Frame 4 has only new invalid QR -> caches it, preserves current patient
                write_native_qr(2, ['99999999999'], 4)
                ctrl._qr_last_scan_at = 0.0
                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(ctrl.scanned_code, '60019825336')
                self.assertEqual(queried, ['126081503386', '60019825336', '99999999999'])

                # Frame 5 has [cached invalid, new valid] -> skips cached invalid, queries ONLY new valid, replaces patient + acks wake 2
                write_native_qr(2, ['99999999999', 'P2026120313041700001'], 5)
                ctrl._qr_last_scan_at = 0.0
                ctrl._maybe_schedule_qr_scan()
                await ctrl._qr_task
                self.assertEqual(ctrl.scanned_code, 'P2026120313041700001')
                self.assertEqual(ctrl.fields['patient_name']['value'], '周公')
                self.assertEqual(queried, ['126081503386', '60019825336', '99999999999', 'P2026120313041700001'])
                self.assertIn('QR_ACCEPTED_WAKE=2\n', (ctrl.run / 'camera.env').read_text(encoding='utf-8'))

                # 5. reset_qr_round clears negative cache so manual/fresh scan can re-query
                ctrl.reset_qr_round()
                self.assertEqual(ctrl._qr_not_found_cache, {})
            finally:
                ctrl.history.close()

    async def test_web_qr_test_and_reset_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / 'config.yaml'
            app_cfg = AppConfig()
            app_cfg.runtime.data_dir = str(root / 'data')
            app_cfg.web.static_dir = str(root / 'static')
            app_cfg.upload.db_path = str(root / 'data' / 'jobs.sqlite3')
            (root / 'static').mkdir(parents=True, exist_ok=True)
            save_config(cfg_path, app_cfg)

            report_info = ReportInfoManager(root / 'data' / 'ReportInfo.xml')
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
            with mock.patch.object(IntakeController, 'start', mock.AsyncMock()), mock.patch.object(IntakeController, 'close', mock.AsyncMock()):
                install_intake(web_app)
            try:
                web_app.intake.run = root / 'run'
                web_app.intake.run.mkdir(parents=True, exist_ok=True)
                (web_app.intake.run / 'preview.jpg').write_bytes(b'fake-jpeg')
                web_app.intake.qr_decoder = lambda _b, include_barcodes=False: [
                    {'type': 'QR-Code', 'text': '60019825336', 'polygon': [[1, 1], [5, 1], [5, 5], [1, 5]]}
                ]
                web_app.intake.qr_querier = lambda code, qr_cfg, upload_endpoint='', default_hospital_code='': (
                    {'patientName': '周安楠', 'patientId': code, 'sex': '男', 'age': '28'},
                    {'http_status': 200, 'query_ms': 6.0},
                )

                async with TestClient(TestServer(web_app.app)) as client:
                    login = await client.post('/api/login', json={'username': app_cfg.web.username, 'password': app_cfg.web.password})
                    self.assertEqual(login.status, 200)
                    csrf = (await login.json())['csrf']
                    headers = {'X-CSRF-Token': csrf}

                    no_csrf = await client.post('/api/recognition/qr-test', json={'config': web_app.intake.config})
                    self.assertEqual(no_csrf.status, 403)

                    res = await client.post('/api/recognition/qr-test', json={'config': web_app.intake.config}, headers=headers)
                    self.assertEqual(res.status, 200)
                    body = await res.json()
                    self.assertTrue(body['ok'])
                    self.assertEqual(body['status'], 'accepted')
                    self.assertEqual(body['fields']['patient_name']['value'], '周安楠')
                    self.assertTrue(any(item['path'] == 'patientName' and item['pinyin_joined'] == 'zhouannan' for item in body['record_fields']))
                    self.assertEqual(body['field_previews']['patient_name']['pinyin_syllables'], 'zhou an nan')

                    # Direct query by ID works even when camera preview is absent
                    (web_app.intake.run / 'preview.jpg').unlink()
                    direct_cfg = copy.deepcopy(web_app.intake.config)
                    direct_cfg['qr_api']['item_param_name'] = 'examItemCode'
                    direct_cfg['qr_api']['item_codes'] = 'rtcf'
                    direct = await client.post(
                        '/api/recognition/qr-test',
                        json={'config': direct_cfg, 'code': '60011633192'},
                        headers=headers,
                    )
                    self.assertEqual(direct.status, 200)
                    direct_body = await direct.json()
                    self.assertTrue(direct_body['ok'])
                    self.assertEqual(direct_body['engine'], 'manual_query')
                    self.assertEqual(direct_body['matched_code'], '60011633192')
                    self.assertEqual(direct_body['fields']['patient_id']['value'], '60011633192')

                    reset = await client.post('/api/recognition/qr-reset', headers=headers)
                    self.assertEqual(reset.status, 200)
                    reset_body = await reset.json()
                    self.assertTrue(reset_body['ok'])
                    self.assertEqual(reset_body['phase'], 'waiting_paper')
            finally:
                web_app.intake.history.close()

    def test_screen_renders_qr_states(self):
        for phase, reason in (
            ('waiting_paper', ''),
            ('waiting_paper', 'press_enter_to_recognize'),
            ('recognizing', ''),
            ('exception', 'qr_not_found'),
            ('exception', 'qr_patient_not_found'),
            ('exception', 'qr_api_failed'),
        ):
            img = render_screen({'source_mode': 'qr_api', 'phase': phase, 'reason': reason, 'fields': {}, 'report': {}})
            self.assertEqual(img.size, (552, 368))

    def test_custom_item_param_name_and_direct_query_previews(self):
        def handler(req):
            self.assertEqual(req['query'].get('patientId'), '60011633192')
            self.assertEqual(req['query'].get('examItemCode'), 'rtcf')
            return 200, {
                'code': 'SUCCESS',
                'success': True,
                'data': {
                    'patientName': '周公',
                    'patientId': '60011633192',
                    'examItemName': '人体成分',
                    'extra': {'dept': '放射科'},
                },
            }

        with _MockApiServer(handler) as srv:
            cfg = validate(defaults())
            cfg['qr_api']['endpoint'] = f'{srv.base_url}/api/client/getMaster'
            cfg['qr_api']['item_param_name'] = 'examItemCode'
            cfg['qr_api']['item_codes'] = 'rtcf'
            result = query_code_for_test('60011633192', cfg['profiles'][0], cfg['qr_api'])
            self.assertEqual(result['status'], 'accepted')
            self.assertEqual(result['engine'], 'manual_query')
            by_path = {item['path']: item for item in result['record_fields']}
            self.assertEqual(by_path['patientName']['pinyin_joined'], 'zhougong')
            self.assertEqual(by_path['patientName']['pinyin_syllables'], 'zhou gong')
            self.assertTrue(by_path['patientName']['has_chinese'])
            self.assertEqual(by_path['extra.dept']['value'], '放射科')
            self.assertEqual(result['field_previews']['patient_surname']['pinyin_joined'], 'zhou')
            self.assertEqual(result['field_previews']['patient_given_name']['pinyin_joined'], 'gong')

    def test_multi_param_fallback_from_patient_id_to_exam_no(self):
        seen = []

        def handler(req):
            seen.append(dict(req['query']))
            if req['query'].get('hisExamNo') == 'R2026120313063000001':
                return 200, {
                    'code': 'SUCCESS',
                    'success': True,
                    'data': {
                        'patientName': '周公',
                        'patientId': 'P2026120313041700001',
                        'hisExamNo': 'R2026120313063000001',
                    },
                }
            return 200, {'code': 'SUCCESS', 'success': True, 'data': None}

        with _MockApiServer(handler) as srv:
            cfg = validate(defaults())
            cfg['qr_api']['endpoint'] = f'{srv.base_url}/api/client/getMaster'
            cfg['qr_api']['param_name'] = 'patientId,hisExamNo,reportNo'
            result = query_code_for_test('R2026120313063000001', cfg['profiles'][0], cfg['qr_api'])
            self.assertEqual(result['status'], 'accepted')
            self.assertEqual(result['meta']['param_name'], 'hisExamNo')
            self.assertEqual(seen, [{'patientId': 'R2026120313063000001'}, {'hisExamNo': 'R2026120313063000001'}])

            seen.clear()
            override_res = query_code_for_test(
                'R2026120313063000001',
                cfg['profiles'][0],
                cfg['qr_api'],
                param_name_override='hisExamNo',
            )
            self.assertEqual(override_res['status'], 'accepted')
            self.assertEqual(seen, [{'hisExamNo': 'R2026120313063000001'}])


if __name__ == '__main__':
    unittest.main()
