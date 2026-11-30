from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import AioHTTPTestCase

from gadget_msc_printer.auth import SessionStore
from gadget_msc_printer.config import AppConfig, TerminalRegisterConfig, load_config, save_config
from gadget_msc_printer.driver_manager import DriverManager
from gadget_msc_printer.maintenance import MaintenanceManager
from gadget_msc_printer.report_info import ReportInfoManager
from gadget_msc_printer.report_upload import ReportUploadWorker
from gadget_msc_printer.terminal_register import (
    DEFAULT_DICOM_JSON,
    DEFAULT_LOCAL_LISTEN_JSON,
    build_save_terminal_payload,
    extract_registered_device_code,
    submit_terminal_registration,
)
from gadget_msc_printer.web import ConfigWebApp


class _FakeHttpResponse:
    def __init__(self, status: int, body: dict) -> None:
        self.status = status
        self._bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        del exc_type, exc, tb
        return False


SAMPLE_SUCCESS_RESPONSE = {
    "code": "SUCCESS",
    "data": {
        "devices": [
            {
                "bindStatus": "1",
                "collectMode": 1,
                "deptCode": "TJ001",
                "deviceCode": "D2026102200002",
                "deviceName": "OCR卡顿问题测试2026.10.22",
                "examItemCode": "zysc",
                "examItemName": "研发测试-自由上传",
                "hospitalAreaCode": "yuanqu002",
                "hospitalCode": "tejian01",
                "id": "2113225969483964417",
                "isValid": 1,
                "terminalDeviceId": "2113230722397954050",
            }
        ],
        "terminal": {
            "code": "T2026102200005",
            "deptCode": "TJ001",
            "deptName": "特检科室",
            "hospitalAreaCode": "yuanqu002",
            "hospitalCode": "tejian01",
            "id": "2113230722397954050",
            "ip": "192.168.112.85",
            "macId": "00:50:56:90:BF:20",
            "name": "DESKTOP-FL4O4DI",
            "status": "normal",
        },
    },
    "msg": "成功",
    "success": True,
}


class TerminalRegisterUnitTests(unittest.TestCase):
    def test_build_payload_matches_save_terminal_config_spec(self) -> None:
        cfg = TerminalRegisterConfig(
            endpoint="http://192.168.112.139:9081/api/client/saveTerminalConfig",
            name="DESKTOP-FL4O4DI",
            client_version="4.1.1.199|4.3.2611.2432",
            hospital_area_code="yuanqu002",
            dept_code="TJ001",
            ip="192.168.112.85",
            license_no="2D417A6D149BD2289901D49A205ED7C9",
            mac_id="00:50:56:90:bf:20",
            device_code="D2026102200002",
            device_name="OCR卡顿问题测试2026.10.22",
            device_company="XX",
            model="XX",
            asset_code="",
            exam_item_code="zysc",
            collect_mode=1,
            remark="",
        )
        headers, body = build_save_terminal_payload(cfg)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["macCode"], "DESKTOP-FL4O4DI")
        self.assertEqual(body["macId"], "00:50:56:90:BF:20")
        self.assertEqual(len(body["devices"]), 1)
        dev = body["devices"][0]
        self.assertEqual(dev["deviceCode"], "D2026102200002")
        self.assertEqual(dev["examItemCode"], "zysc")
        self.assertEqual(dev["dicom"], DEFAULT_DICOM_JSON)
        self.assertIn("webSoketUrl", dev["dicom"])
        self.assertEqual(dev["localListen"], DEFAULT_LOCAL_LISTEN_JSON)

    def test_submit_registration_parses_success_response(self) -> None:
        cfg = TerminalRegisterConfig(
            name="DESKTOP-FL4O4DI",
            hospital_code="tejian01",
            hospital_area_code="yuanqu002",
            dept_code="TJ001",
            license_no="2D417A6D149BD2289901D49A205ED7C9",
            mac_id="00:50:56:90:BF:20",
            device_code="D2026102200002",
            device_name="OCR卡顿问题测试2026.10.22",
            exam_item_code="zysc",
        )
        captured = {}

        def fake_opener(request, timeout=20):
            captured["url"] = request.full_url
            captured["macCode"] = request.get_header("Maccode")
            captured["hospitalCode"] = request.get_header("Hospitalcode")
            captured["body"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return _FakeHttpResponse(200, SAMPLE_SUCCESS_RESPONSE)

        result = submit_terminal_registration(cfg, opener=fake_opener)
        self.assertTrue(result["ok"])
        self.assertEqual(captured["url"], "http://192.168.112.139:9081/api/client/saveTerminalConfig")
        self.assertEqual(captured["macCode"], "DESKTOP-FL4O4DI")
        self.assertEqual(captured["hospitalCode"], "tejian01")
        self.assertEqual(result["terminal"]["code"], "T2026102200005")
        self.assertEqual(len(result["devices"]), 1)

    def test_chinese_terminal_name_encodes_mac_code_header_as_ascii(self) -> None:
        cfg = TerminalRegisterConfig(
            name="体检终端01",
            hospital_area_code="yuanqu002",
            dept_code="TJ001",
            license_no="2D417A6D149BD2289901D49A205ED7C9",
            mac_id="00:50:56:90:BF:20",
            device_code="D2026102200002",
            device_name="测试设备",
            exam_item_code="zysc",
        )
        headers, body = build_save_terminal_payload(cfg)
        headers["macCode"].encode("latin-1")
        self.assertEqual(body["name"], "体检终端01")
        self.assertIn("%", headers["macCode"])

    def test_empty_device_code_allowed_and_extracted_from_server_response(self) -> None:
        cfg = TerminalRegisterConfig(
            name="noble-frgtdt",
            hospital_code="tejian01",
            hospital_area_code="yuanqu002",
            dept_code="TJ001",
            license_no="74928163058419273640581927463508",
            mac_id="12:F7:35:2B:FC:53",
            device_code="",
            device_name="报告001",
            exam_item_code="rtcf",
        )
        headers, body = build_save_terminal_payload(cfg)
        self.assertEqual(headers["hospitalCode"], "tejian01")
        self.assertEqual(body["devices"][0]["deviceCode"], "")
        picked = extract_registered_device_code(
            [
                {"deviceCode": "D2026113000001", "deviceName": "其他设备", "examItemCode": "zysc"},
                {"deviceCode": "D2026113000003", "deviceName": "报告001", "examItemCode": "rtcf"},
            ],
            requested_device_code="",
            device_name="报告001",
            exam_item_code="rtcf",
        )
        self.assertEqual(picked, "D2026113000003")


class TerminalRegisterWebTests(AioHTTPTestCase):
    async def get_application(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        static_dir = root / "dist"
        static_dir.mkdir()
        (static_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")
        self.config_path = root / "config.yaml"
        cfg = AppConfig()
        cfg.runtime.data_dir = str(root / "data")
        cfg.web.static_dir = str(static_dir)
        cfg.device.report_info_path = str(root / "device" / "ReportInfo.xml")
        cfg.device.device_code = "OLD-DEV"
        cfg.device.exam_doct = "张医生"
        cfg.device.exam_doct_code = "DOC01"
        cfg.upload.state_db = str(root / "state" / "jobs.sqlite3")
        cfg.upload.hospital_code = "oldhosp"
        cfg.pdf.output_dir = str(root / "reports_pdf")
        cfg.printer.output_dir = str(root / "print_jobs")
        cfg.msc.output_dir = str(root / "msc_files")
        cfg.physical_printer.state_db = str(root / "state" / "physical.sqlite3")
        Path(cfg.runtime.data_dir).mkdir(parents=True, exist_ok=True)
        save_config(self.config_path, cfg)
        sessions = SessionStore(8)
        report_info = ReportInfoManager(cfg.device)
        uploader = ReportUploadWorker(cfg.upload, cfg.pdf, report_info)
        maintenance = MaintenanceManager(
            cfg.cleanup, cfg.runtime, cfg.pdf, cfg.printer, cfg.msc, uploader.store
        )
        self.server_obj = ConfigWebApp(
            self.config_path,
            cfg,
            sessions,
            report_info,
            uploader,
            maintenance,
            driver_manager=DriverManager(root=root / "drivers"),
        )
        return self.server_obj.app

    async def tearDownAsync(self) -> None:
        await super().tearDownAsync()
        self.temp.cleanup()

    async def _login_csrf(self) -> str:
        resp = await self.client.post(
            "/api/login",
            json={"username": "tejian01", "password": "change-me-before-deploy"},
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        return data["csrf"]

    async def test_get_and_post_terminal_register_syncs_local_config_and_xml(self) -> None:
        csrf = await self._login_csrf()
        get_resp = await self.client.get("/api/terminal/register")
        self.assertEqual(get_resp.status, 200)
        get_data = await get_resp.json()
        self.assertTrue(get_data["ok"])
        self.assertEqual(get_data["config"]["device_code"], "")

        with patch(
            "gadget_msc_printer.web.submit_terminal_registration",
            return_value={
                "ok": True,
                "http_status": 200,
                "error": "",
                "msg": "成功",
                "terminal": SAMPLE_SUCCESS_RESPONSE["data"]["terminal"],
                "devices": SAMPLE_SUCCESS_RESPONSE["data"]["devices"],
                "raw_response": json.dumps(SAMPLE_SUCCESS_RESPONSE, ensure_ascii=False),
                "registered_at": "2026-11-30T07:00:00+00:00",
            },
        ):
            post_resp = await self.client.post(
                "/api/terminal/register",
                headers={"X-CSRF-Token": csrf},
                json={
                    "endpoint": "http://192.168.112.139:9081/api/client/saveTerminalConfig",
                    "name": "DESKTOP-FL4O4DI",
                    "hospital_code": "tejian01",
                    "hospital_area_code": "yuanqu002",
                    "dept_code": "TJ001",
                    "ip": "192.168.112.85",
                    "license_no": "2D417A6D149BD2289901D49A205ED7C9",
                    "mac_id": "00:50:56:90:BF:20",
                    "device_code": "",
                    "device_name": "OCR卡顿问题测试2026.10.22",
                    "exam_item_code": "zysc",
                    "collect_mode": 1,
                    "sync_local_config": True,
                },
            )
            self.assertEqual(post_resp.status, 200)
            post_data = await post_resp.json()

        self.assertTrue(post_data["ok"])
        self.assertTrue(post_data["xml_updated"])
        self.assertEqual(post_data["returned_device_code"], "D2026102200002")
        self.assertEqual(post_data["config"]["device_code"], "D2026102200002")
        self.assertEqual(post_data["config"]["terminal_code"], "T2026102200005")

        saved = load_config(self.config_path)
        self.assertEqual(saved.device.device_code, "D2026102200002")
        self.assertEqual(saved.terminal_register.device_code, "D2026102200002")
        self.assertEqual(saved.upload.hospital_code, "tejian01")
        self.assertEqual(saved.company_update.hospital_area_code, "yuanqu002")
        self.assertEqual(saved.company_update.dept_code, "TJ001")
        self.assertEqual(saved.terminal_register.terminal_code, "T2026102200005")
        snap = ReportInfoManager(saved.device).snapshot()
        self.assertEqual(snap.device_code, "D2026102200002")

    async def test_config_api_reads_and_updates_hospital_code(self) -> None:
        csrf = await self._login_csrf()
        resp = await self.client.get("/api/config")
        self.assertEqual(resp.status, 200)
        cfg_data = await resp.json()
        self.assertEqual(cfg_data["hospital_code"], "oldhosp")

        put_resp = await self.client.put(
            "/api/config",
            headers={"X-CSRF-Token": csrf},
            json={
                "device_code": "D2026113000001",
                "exam_doct": "张医生",
                "exam_doct_code": "DOC01",
                "upload_enabled": True,
                "deduplicate": True,
                "endpoint": "http://192.168.112.139:9081/api/client/uploadOriginalReport",
                "hospital_code": "tejian01_ceshi",
                "hospital_area_code": "yuanqu002",
                "timeout_seconds": 30,
                "retry_interval_seconds": 60,
                "max_attempts": 3,
                "cleanup_enabled": True,
                "cleanup_interval_hours": 24,
                "report_retention_days": 30,
                "log_retention_days": 14,
            },
        )
        self.assertEqual(put_resp.status, 200)
        saved = load_config(self.config_path)
        self.assertEqual(saved.upload.hospital_code, "tejian01_ceshi")
        self.assertEqual(saved.company_update.hospital_area_code, "yuanqu002")
        self.assertEqual(saved.terminal_register.hospital_area_code, "yuanqu002")
        self.assertEqual(self.server_obj.uploader.config.hospital_code, "tejian01_ceshi")

    async def test_retry_report_refreshes_latest_report_info_xml(self) -> None:
        csrf = await self._login_csrf()
        pdf_dir = Path(self.server_obj.config.pdf.output_dir)
        pdf_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = pdf_dir / "20261130_170000_000001_print_sample.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\n%sample\n%%EOF\n")

        old_snapshot = self.server_obj.report_info.write("D2026113000002", "旧医生", "OLD01")
        job_id = self.server_obj.uploader.store.enqueue(pdf_path, old_snapshot, "printer", False)
        self.assertIsNotNone(job_id)
        self.server_obj.uploader.store.finish(
            int(job_id), False, 1, 1, 60, 200, "backend returned data.code 205", "{}"
        )

        # Update device_code and doctor via /api/config (regenerates ReportInfo.xml)
        put_resp = await self.client.put(
            "/api/config",
            headers={"X-CSRF-Token": csrf},
            json={
                "device_code": "D2026113000001",
                "exam_doct": "新医生",
                "exam_doct_code": "NEW01",
                "upload_enabled": True,
                "deduplicate": False,
                "endpoint": "http://192.168.112.139:9081/api/client/uploadOriginalReport",
                "hospital_code": "tejian01",
                "hospital_area_code": "yuanqu002",
                "timeout_seconds": 30,
                "retry_interval_seconds": 60,
                "max_attempts": 1,
                "cleanup_enabled": True,
                "cleanup_interval_hours": 24,
                "report_retention_days": 30,
                "log_retention_days": 14,
            },
        )
        self.assertEqual(put_resp.status, 200)

        retry_resp = await self.client.post(
            f"/api/reports/{job_id}/retry",
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(retry_resp.status, 200)
        retry_data = await retry_resp.json()
        self.assertTrue(retry_data["ok"])

        updated_job = self.server_obj.uploader.store.get(int(job_id))
        self.assertIsNotNone(updated_job)
        self.assertEqual(updated_job["status"], "pending")
        self.assertEqual(updated_job["device_code"], "D2026113000001")
        self.assertEqual(updated_job["exam_doct_code"], "NEW01")
        self.assertIn(b"<DeviceCode>D2026113000001</DeviceCode>", bytes(updated_job["xml_content"]))
        self.assertIn("新医生".encode("utf-8"), bytes(updated_job["xml_content"]))


if __name__ == "__main__":
    unittest.main()
