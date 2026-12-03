from __future__ import annotations

import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from gadget_msc_printer.config import DeviceConfig
from gadget_msc_printer.report_info import ReportInfoManager


class ReportInfoTests(unittest.TestCase):
    def test_writes_exact_minimal_xml_without_namespaces(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ReportInfo.xml"
            manager = ReportInfoManager(DeviceConfig(report_info_path=str(path)))
            snapshot = manager.write("DEV<&1", "陈医生", "DOC-2")
            text = path.read_text(encoding="utf-8")
            root = ET.fromstring(path.read_bytes())
        self.assertTrue(text.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        self.assertNotIn("xmlns", text)
        self.assertEqual(root.tag, "UploadReportInfo")
        self.assertEqual(
            [child.tag for child in root],
            ["DeviceCode", "ExamDoct", "ExamDoctCode", "IsDoctorSelect"],
        )
        self.assertEqual(root.findtext("DeviceCode"), "DEV<&1")
        self.assertEqual(root.findtext("ExamDoct"), "陈医生")
        self.assertEqual(root.findtext("IsDoctorSelect"), "false")
        self.assertEqual(snapshot.device_code, "DEV<&1")
        self.assertEqual(snapshot.exam_doct, "陈医生")
        self.assertFalse(snapshot.is_doctor_select)

    def test_supports_is_doctor_select_true_and_legacy_three_tag_xml(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ReportInfo.xml"
            manager = ReportInfoManager(DeviceConfig(report_info_path=str(path)))
            snapshot_true = manager.write("DEV-1", "陈医生", "DOC-2", is_doctor_select=True)
            self.assertTrue(snapshot_true.is_doctor_select)
            self.assertIn(b"<IsDoctorSelect>true</IsDoctorSelect>", snapshot_true.content)

            # Legacy v1.0 XML without IsDoctorSelect stays readable and normalizes default false.
            path.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                "<UploadReportInfo><DeviceCode>DEV-1</DeviceCode><ExamDoct>陈医生</ExamDoct><ExamDoctCode>DOC-2</ExamDoctCode></UploadReportInfo>\n",
                encoding="utf-8",
            )
            legacy = manager.snapshot()
            self.assertFalse(legacy.is_doctor_select)
            self.assertIn(b"<IsDoctorSelect>false</IsDoctorSelect>", legacy.content)

    def test_rejects_invalid_is_doctor_select_value(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ReportInfo.xml"
            path.write_text(
                "<UploadReportInfo><DeviceCode>D</DeviceCode><ExamDoct>Doctor</ExamDoct><ExamDoctCode>E</ExamDoctCode><IsDoctorSelect>yes</IsDoctorSelect></UploadReportInfo>",
                encoding="utf-8",
            )
            manager = ReportInfoManager(DeviceConfig(report_info_path=str(path)))
            with self.assertRaisesRegex(ValueError, "IsDoctorSelect"):
                manager.snapshot()

    def test_rejects_extra_xml_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ReportInfo.xml"
            path.write_text(
                "<UploadReportInfo><DeviceCode>D</DeviceCode><ExamDoct>Doctor</ExamDoct><ExamDoctCode>E</ExamDoctCode><IP>X</IP></UploadReportInfo>",
                encoding="utf-8",
            )
            manager = ReportInfoManager(DeviceConfig(report_info_path=str(path)))
            with self.assertRaisesRegex(ValueError, "DeviceCode, ExamDoct"):
                manager.snapshot()

    def test_rejects_namespace_attributes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ReportInfo.xml"
            path.write_text(
                '<UploadReportInfo xmlns:xsi="urn:test"><DeviceCode>D</DeviceCode><ExamDoct>Doctor</ExamDoct><ExamDoctCode>E</ExamDoctCode></UploadReportInfo>',
                encoding="utf-8",
            )
            manager = ReportInfoManager(DeviceConfig(report_info_path=str(path)))
            with self.assertRaisesRegex(ValueError, "namespace"):
                manager.snapshot()


if __name__ == "__main__":
    unittest.main()
