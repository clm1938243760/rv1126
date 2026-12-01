from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from gadget_msc_printer.config import MscConfig, PdfConfig
from gadget_msc_printer.msc_monitor import MscMonitor
from gadget_msc_printer.pdf_converter import PdfConverter


SAMPLE_PDF = b"%PDF-1.3\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def _make_fibx(
    path: Path,
    *,
    report_name: str = "report.pdf",
    pdf_bytes: bytes | None = SAMPLE_PDF,
    xml_report_link: str | None = "report.pdf",
) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if xml_report_link is not None:
            archive.writestr(
                "ExamReport.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    f"<Root><Exam><ReportLink>{xml_report_link}</ReportLink></Exam></Root>"
                ).encode("utf-8"),
            )
        if pdf_bytes is not None:
            archive.writestr(report_name, pdf_bytes)
        archive.writestr("Data/Measure0/elasto.jpg", b"\xff\xd8\xff\xd9")
    return path


class FibxSupportTests(unittest.TestCase):
    def test_converter_extracts_report_pdf_from_fibx(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fibx = _make_fibx(root / "AF01421_20261201_144708.fibx")
            converter = PdfConverter(PdfConfig(output_dir=str(root / "reports_pdf")))
            out = converter.convert(fibx, "msc")
            self.assertIsNotNone(out)
            self.assertEqual(converter.last_outcome, "completed")
            self.assertEqual(out.parent.name, "msc-new")
            self.assertEqual(out.read_bytes(), SAMPLE_PDF)

    def test_converter_follows_custom_report_link_in_exam_xml(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            custom_pdf = b"%PDF-1.4\n%custom\n%%EOF\n"
            fibx = _make_fibx(
                root / "custom_exam.fibx",
                report_name="Reports/final_exam.pdf",
                pdf_bytes=custom_pdf,
                xml_report_link="Reports\\final_exam.pdf",
            )
            converter = PdfConverter(PdfConfig(output_dir=str(root / "reports_pdf")))
            out = converter.convert(fibx, "msc")
            self.assertIsNotNone(out)
            self.assertEqual(out.read_bytes(), custom_pdf)

    def test_converter_rejects_fibx_without_valid_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fibx = _make_fibx(root / "broken.fibx", pdf_bytes=b"NOT_A_PDF", xml_report_link="report.pdf")
            converter = PdfConverter(PdfConfig(output_dir=str(root / "reports_pdf")))
            out = converter.convert(fibx, "msc")
            self.assertIsNone(out)
            self.assertIn("不是有效 PDF", converter.last_error)

    def test_msc_monitor_processes_fibx_even_with_legacy_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            mount_dir = root / "mount"
            mount_dir.mkdir()
            msc_cfg = MscConfig(
                mount_dir=str(mount_dir),
                output_dir=str(root / "msc_files"),
                state_dir=str(root / "state"),
                protected_seed_dir=str(root / "protected"),
                report_extensions=[".pdf", ".jpg", ".txt"],
            )
            converter = PdfConverter(PdfConfig(output_dir=str(root / "reports_pdf")))
            monitor = MscMonitor(msc_cfg, converter)
            monitor.output_dir.mkdir(parents=True, exist_ok=True)
            monitor.state_dir.mkdir(parents=True, exist_ok=True)
            monitor.records_file.touch()

            # Initialize baseline with empty disk
            self.assertEqual(monitor._copy_new_files(), 0)

            # Drop a new .fibx file into the simulated USB disk
            _make_fibx(mount_dir / "AF01421_20261201_144708.fibx")
            copied = monitor._copy_new_files()
            self.assertEqual(copied, 1)

            pdfs = list((root / "reports_pdf" / "msc-new").glob("*.pdf"))
            self.assertEqual(len(pdfs), 1)
            self.assertEqual(pdfs[0].read_bytes(), SAMPLE_PDF)


if __name__ == "__main__":
    unittest.main()
