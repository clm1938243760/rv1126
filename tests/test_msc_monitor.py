from __future__ import annotations

import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from gadget_msc_printer.config import MscConfig, PdfConfig
from gadget_msc_printer.msc_monitor import MscMonitor
from gadget_msc_printer.pdf_converter import PdfConverter
from test_fat_reader import build_fat32_mbr_image, build_sample_fibx


class StubConverter:
    def __init__(self, succeeds: bool) -> None:
        self.succeeds = succeeds

    def convert(self, source: Path, source_type: str) -> Path | None:
        if not self.succeeds:
            return None
        target = source.with_suffix(".converted.pdf")
        target.write_bytes(source.read_bytes())
        return target


class MscMonitorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        gadget = root / "gadget"
        function = gadget / "functions" / "mass_storage.0" / "lun.0"
        function.mkdir(parents=True)
        self.udc_attr = gadget / "UDC"
        self.file_attr = function / "file"
        self.image = root / "ums_shared.img"
        self.image.write_bytes(b"image")
        self.udc_attr.write_text("fcc00000.usb\n", encoding="utf-8")
        self.file_attr.write_text(f"{self.image}\n", encoding="utf-8")
        config = MscConfig(
            gadget_dir=str(gadget),
            udc_device="fcc00000.usb",
            image_path=str(self.image),
            mount_dir=str(root / "mount"),
            output_dir=str(root / "output"),
            state_dir=str(root / "state"),
            protected_seed_dir=str(root / "seed"),
        )
        self.monitor = MscMonitor(config)

    def tearDown(self) -> None:
        self.temp.cleanup()

    @patch("gadget_msc_printer.msc_monitor.time.sleep")
    def test_configfs_detach_uses_newline_not_zero_byte(self, _sleep) -> None:
        udc = self.monitor._unbind_gadget()
        self.monitor._detach_backing_file()

        self.assertEqual(udc, "fcc00000.usb")
        for content in (self.udc_attr.read_bytes(), self.file_attr.read_bytes()):
            self.assertGreater(len(content), 0)
            self.assertEqual(content.strip(), b"")

    def test_attach_and_bind_restore_values(self) -> None:
        self.udc_attr.write_text("\n", encoding="utf-8")
        self.file_attr.write_text("\n", encoding="utf-8")

        self.monitor._attach_backing_file()
        self.monitor._bind_gadget("fcc00000.usb")

        self.assertEqual(self.file_attr.read_text(encoding="utf-8").strip(), str(self.image))
        self.assertEqual(self.udc_attr.read_text(encoding="utf-8").strip(), "fcc00000.usb")

    def test_extract_cycle_waits_rebind_delay_before_returning_disk(self) -> None:
        events: list[tuple[str, object]] = []

        def record_sleep(seconds: float) -> None:
            events.append(("sleep", seconds))

        self.assertEqual(self.monitor.config.rebind_delay_seconds, 0.0)
        self.monitor.config.rebind_delay_seconds = 5.0
        with (
            patch.object(self.monitor, "_unbind_gadget", side_effect=lambda: (events.append(("unbind", None)), "fcc00000.usb")[1]),
            patch.object(self.monitor, "_detach_backing_file", side_effect=lambda: events.append(("detach", None))),
            patch.object(self.monitor, "_losetup", side_effect=lambda read_only=True: (events.append(("losetup", read_only)), "/dev/loop0")[1]),
            patch.object(self.monitor, "_mount_loop", side_effect=lambda loop, read_only=True: events.append(("mount", loop))),
            patch.object(self.monitor, "_copy_new_files", side_effect=lambda: (events.append(("copy", None)), 1)[1]),
            patch.object(self.monitor, "_umount", side_effect=lambda: events.append(("umount", None))),
            patch("gadget_msc_printer.msc_monitor.subprocess.run", side_effect=lambda *a, **kw: events.append(("losetup_detach", a[0]))),
            patch("gadget_msc_printer.msc_monitor.time.sleep", side_effect=record_sleep),
            patch.object(self.monitor, "_attach_backing_file", side_effect=lambda: events.append(("attach", None))),
            patch.object(self.monitor, "_bind_gadget", side_effect=lambda udc: events.append(("bind", udc))),
        ):
            self.monitor._extract_cycle_locked()

        sleep_idx = events.index(("sleep", 5.0))
        self.assertLess(events.index(("umount", None)), sleep_idx)
        self.assertLess(sleep_idx, events.index(("attach", None)))
        self.assertLess(events.index(("attach", None)), events.index(("bind", "fcc00000.usb")))

    def test_disabling_deduplication_does_not_replay_existing_files(self) -> None:
        self.monitor.mount_dir.mkdir(parents=True)
        self.monitor.output_dir.mkdir(parents=True)
        self.monitor.state_dir.mkdir(parents=True)
        self.monitor.records_file.touch()
        source = self.monitor.mount_dir / "report.pdf"
        source.write_bytes(b"%PDF-1.4\nsame-test-content\n%%EOF\n")

        self.assertEqual(self.monitor._copy_new_files(), 0)
        self.monitor.config.deduplicate = False
        restarted = MscMonitor(self.monitor.config)
        fresh = self.monitor.mount_dir / "fresh.pdf"
        fresh.write_bytes(source.read_bytes())
        self.assertEqual(restarted._copy_new_files(), 1)
        self.assertEqual(list(self.monitor.output_dir.glob("*.pdf")), [self.monitor.output_dir / fresh.name])
        self.assertEqual(restarted._copy_new_files(), 0)
        fresh.unlink()
        self.assertEqual(restarted._copy_new_files(), 0)
        fresh.write_bytes(source.read_bytes())
        self.assertEqual(restarted._copy_new_files(), 1)
        self.assertEqual(len(list(self.monitor.output_dir.glob("fresh*.pdf"))), 2)

    def test_deduplication_uses_original_basename_and_content(self) -> None:
        self.monitor.mount_dir.mkdir(parents=True)
        self.monitor.state_dir.mkdir(parents=True)
        self.monitor.records_file.touch()
        self.assertEqual(self.monitor._copy_new_files(), 0)
        source = self.monitor.mount_dir / "report.pdf"
        source.write_bytes(b"first content")
        self.assertEqual(self.monitor._copy_new_files(), 1)
        nested = self.monitor.mount_dir / "folder"
        nested.mkdir()
        identical = nested / source.name
        identical.write_bytes(source.read_bytes())
        renamed = nested / "renamed.pdf"
        renamed.write_bytes(source.read_bytes())
        self.assertEqual(self.monitor._copy_new_files(), 1)
        self.assertFalse((self.monitor.output_dir / "folder" / source.name).exists())
        identical.write_bytes(b"other content")
        self.assertEqual(self.monitor._copy_new_files(), 1)
        self.assertEqual(self.monitor._copy_new_files(), 0)
        source.unlink()
        self.assertEqual(self.monitor._copy_new_files(), 0)
        source.write_bytes(b"first content")
        self.assertEqual(self.monitor._copy_new_files(), 0)

    def test_auto_delete_requires_successful_conversion(self) -> None:
        self.monitor.mount_dir.mkdir(parents=True)
        self.monitor.output_dir.mkdir(parents=True)
        self.monitor.state_dir.mkdir(parents=True)
        self.monitor.records_file.touch()
        self.assertEqual(self.monitor._copy_new_files(), 0)
        source = self.monitor.mount_dir / "report.pdf"
        source.write_bytes(b"%PDF-1.4\nreport\n%%EOF\n")
        self.monitor.config.auto_delete = True
        self.monitor.converter = StubConverter(False)

        self.assertEqual(self.monitor._copy_new_files(), 0)
        self.assertTrue(source.exists())
        self.assertEqual(list(self.monitor.output_dir.glob("report*.pdf")), [])

        source.write_bytes(b"%PDF-1.4\nsecond report\n%%EOF\n")
        self.monitor.converter = StubConverter(True)
        self.assertEqual(self.monitor._copy_new_files(), 1)
        self.assertFalse(source.exists())

    def test_protected_file_is_backed_up_restored_and_not_collected(self) -> None:
        self.monitor.mount_dir.mkdir(parents=True)
        self.monitor.state_dir.mkdir(parents=True)
        self.monitor.config.protected_files = ["DEVICE.INI"]
        self.monitor.config.restore_protected_files = True
        source = self.monitor.mount_dir / "DEVICE.INI"
        source.write_text("marker=1", encoding="utf-8")

        self.monitor._synchronize_protected_files()
        seed = self.monitor.protected_seed_dir / "DEVICE.INI"
        self.assertEqual(seed.read_text(encoding="utf-8"), "marker=1")
        self.assertEqual(self.monitor._iter_files(), [])

        source.unlink()
        self.monitor._synchronize_protected_files()
        self.assertEqual(source.read_text(encoding="utf-8"), "marker=1")

    def test_zero_unplug_readonly_extracts_fibx_and_pdf_without_touching_udc(self) -> None:
        pdf_out = Path(self.temp.name) / "reports_pdf"
        self.monitor.converter = PdfConverter(PdfConfig(output_dir=str(pdf_out)))
        build_fat32_mbr_image(self.image, {"existing.pdf": b"%PDF-1.4\nold\n%%EOF\n"})

        with (
            patch.object(self.monitor, "_unbind_gadget", side_effect=AssertionError("must not unbind UDC")),
            patch.object(self.monitor, "_detach_backing_file", side_effect=AssertionError("must not detach lun")),
            patch.object(self.monitor, "_losetup", side_effect=AssertionError("must not call losetup")),
            patch.object(self.monitor, "_mount_loop", side_effect=AssertionError("must not mount")),
            patch.object(self.monitor, "_bind_gadget", side_effect=AssertionError("must not rebind UDC")),
        ):
            # 1) Baseline init without touching UDC
            mtime1 = self.monitor._extract_cycle()
            self.assertTrue(mtime1)
            self.assertEqual(list((pdf_out / "msc-new").glob("*.pdf")), [])

            # 2) Windows metadata-only write (System Volume Information) must copy 0 and never unbind
            build_fat32_mbr_image(
                self.image,
                {
                    "existing.pdf": b"%PDF-1.4\nold\n%%EOF\n",
                    "System Volume Information/WPSettings.dat": b"\x01\x02\x03\x04",
                },
            )
            mtime2 = self.monitor._extract_cycle()
            self.assertTrue(mtime2)
            self.assertEqual(list((pdf_out / "msc-new").glob("*.pdf")), [])

            # 3) FibroScan writes new .fibx + Chinese .pdf -> extracted & converted with zero UDC unbind
            fibx_bytes = build_sample_fibx(b"%PDF-1.4\nfibroscan-ok\n%%EOF\n")
            pdf_bytes = b"%PDF-1.4\nchinese-report\n%%EOF\n"
            build_fat32_mbr_image(
                self.image,
                {
                    "existing.pdf": b"%PDF-1.4\nold\n%%EOF\n",
                    "System Volume Information/WPSettings.dat": b"\x01\x02\x03\x04",
                    "FibroScan/张三_肝弹.fibx": fibx_bytes,
                    "FibroScan/李四报告.pdf": pdf_bytes,
                },
            )
            mtime3 = self.monitor._extract_cycle()
            self.assertTrue(mtime3)
            self.assertEqual(self.udc_attr.read_text(encoding="utf-8").strip(), "fcc00000.usb")
            self.assertEqual(self.file_attr.read_text(encoding="utf-8").strip(), str(self.image))

            generated = sorted((pdf_out / "msc-new").glob("*.pdf"))
            self.assertEqual(len(generated), 2)
            contents = {p.read_bytes() for p in generated}
            self.assertIn(b"%PDF-1.4\nfibroscan-ok\n%%EOF\n", contents)
            self.assertIn(pdf_bytes, contents)

            # 4) Re-running extract with unchanged files copies nothing new
            mtime4 = self.monitor._extract_cycle()
            self.assertTrue(mtime4)
            self.assertEqual(len(list((pdf_out / "msc-new").glob("*.pdf"))), 2)

    def test_zero_unplug_readonly_defers_mid_write_fibx_and_pdf_until_complete(self) -> None:
        build_fat32_mbr_image(self.image, {})
        self.assertTrue(self.monitor._extract_cycle())

        # Truncated ZIP (.fibx) and truncated PDF (missing %%EOF)
        good_fibx = build_sample_fibx()
        build_fat32_mbr_image(
            self.image,
            {
                "half.fibx": good_fibx[: len(good_fibx) // 2],
                "half.pdf": b"%PDF-1.4\nincomplete-body-without-eof",
            },
        )
        # Should defer (return None) and copy nothing
        self.assertIsNone(self.monitor._extract_cycle())
        self.assertEqual(list(self.monitor.output_dir.rglob("*.*")), [])

        # Now complete both files -> should extract immediately
        build_fat32_mbr_image(
            self.image,
            {
                "half.fibx": good_fibx,
                "half.pdf": b"%PDF-1.4\ncomplete-body\n%%EOF\n",
            },
        )
        self.assertTrue(self.monitor._extract_cycle())
        copied_names = sorted(p.name for p in self.monitor.output_dir.rglob("*.*"))
        self.assertEqual(copied_names, ["half.fibx", "half.pdf"])

    def test_zero_unplug_readonly_backs_up_protected_file_without_unbind(self) -> None:
        self.monitor.config.protected_files = ["DEVICE.INI"]
        self.monitor.config.restore_protected_files = True
        build_fat32_mbr_image(self.image, {"DEVICE.INI": b"id=fibroscan\n"})
        with patch.object(self.monitor, "_unbind_gadget", side_effect=AssertionError("must not unbind")):
            self.assertTrue(self.monitor._extract_cycle())
        seed = self.monitor.protected_seed_dir / "DEVICE.INI"
        self.assertTrue(seed.is_file())
        self.assertEqual(seed.read_bytes(), b"id=fibroscan\n")

        # If protected file goes missing, falls back to writable cycle to restore it
        build_fat32_mbr_image(self.image, {})
        with (
            patch("gadget_msc_printer.usb_lock.usb_lock", return_value=nullcontext()),
            patch.object(self.monitor, "_extract_cycle_locked", return_value="restored") as fallback,
        ):
            self.assertEqual(self.monitor._extract_cycle(), "restored")
            fallback.assert_called_once()

    def test_auto_delete_prescan_skips_unbind_when_only_metadata_changed(self) -> None:
        self.monitor.config.auto_delete = True
        build_fat32_mbr_image(self.image, {})
        self.monitor.state_dir.mkdir(parents=True, exist_ok=True)
        self.monitor.records_file.touch()
        self.monitor._save_present({})

        # Metadata-only write should NOT unbind UDC even with auto_delete=True
        build_fat32_mbr_image(self.image, {"System Volume Information/WPSettings.dat": b"\x01"})
        with patch.object(self.monitor, "_extract_cycle_locked", side_effect=AssertionError("must skip unbind")):
            self.assertTrue(self.monitor._extract_cycle())

        # Real new report file DOES trigger writable cycle
        build_fat32_mbr_image(
            self.image,
            {
                "System Volume Information/WPSettings.dat": b"\x01",
                "new_report.pdf": b"%PDF-1.4\nhello\n%%EOF\n",
            },
        )
        with (
            patch("gadget_msc_printer.usb_lock.usb_lock", return_value=nullcontext()),
            patch.object(self.monitor, "_extract_cycle_locked", return_value="writable") as writable,
        ):
            self.assertEqual(self.monitor._extract_cycle(), "writable")
            writable.assert_called_once()


if __name__ == "__main__":
    unittest.main()
