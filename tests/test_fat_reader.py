from __future__ import annotations

import io
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from gadget_msc_printer.fat_reader import (
    FatImageReader,
    FatIncompleteError,
    UnsupportedFilesystemError,
)


def _short_name_checksum(raw11: bytes) -> int:
    checksum = 0
    for b in raw11:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + b) & 0xFF
    return checksum


def _encode_lfn_entries(long_name: str, raw11: bytes) -> bytes:
    checksum = _short_name_checksum(raw11)
    code_units = list(struct.unpack(f"<{len(long_name.encode('utf-16-le')) // 2}H", long_name.encode("utf-16-le")))
    chunks = [code_units[i : i + 13] for i in range(0, len(code_units), 13)] or [[]]
    entries = bytearray()
    total = len(chunks)
    for idx in range(total, 0, -1):
        part = list(chunks[idx - 1])
        if len(part) < 13:
            part.append(0x0000)
            part.extend([0xFFFF] * (13 - len(part)))
        order = idx | (0x40 if idx == total else 0)
        entry = bytearray(32)
        entry[0] = order
        entry[1:11] = struct.pack("<5H", *part[0:5])
        entry[11] = 0x0F
        entry[12] = 0x00
        entry[13] = checksum
        entry[14:26] = struct.pack("<6H", *part[5:11])
        entry[26:28] = b"\x00\x00"
        entry[28:32] = struct.pack("<2H", *part[11:13])
        entries.extend(entry)
    return bytes(entries)


def _make_short_entry(
    raw11: bytes,
    attr: int,
    first_cluster: int,
    size: int,
    wrt_date: int = 0x5B88,
    wrt_time: int = 0x4800,
) -> bytes:
    entry = bytearray(32)
    entry[0:11] = raw11
    entry[11] = attr
    struct.pack_into("<H", entry, 20, (first_cluster >> 16) & 0xFFFF)
    struct.pack_into("<H", entry, 22, wrt_time)
    struct.pack_into("<H", entry, 24, wrt_date)
    struct.pack_into("<H", entry, 26, first_cluster & 0xFFFF)
    struct.pack_into("<I", entry, 28, size)
    return bytes(entry)


def build_fat32_mbr_image(
    path: Path,
    files: dict[str, bytes],
    *,
    with_mbr: bool = True,
    deleted_name: str | None = None,
    corrupt_truncate_rel: str | None = None,
) -> None:
    """Build a valid FAT32 disk image matching setup_msc_gadget.sh (MBR start=32, type=0x0c)."""
    bps = 512
    spc = 1
    reserved = 32
    num_fats = 2
    # >= 65525 clusters makes it strictly FAT32 per Microsoft specification
    data_clusters = 65600
    sectors_per_fat = ((data_clusters + 2) * 4 + bps - 1) // bps
    total_part_sectors = reserved + num_fats * sectors_per_fat + data_clusters * spc
    part_start_lba = 32 if with_mbr else 0
    total_image_sectors = part_start_lba + total_part_sectors

    img = bytearray(total_image_sectors * bps)
    if with_mbr:
        struct.pack_into("<B", img, 446 + 4, 0x0C)
        struct.pack_into("<I", img, 446 + 8, part_start_lba)
        struct.pack_into("<I", img, 446 + 12, total_part_sectors)
        img[510:512] = b"\x55\xAA"

    part_off = part_start_lba * bps
    bpb = bytearray(512)
    bpb[0:3] = b"\xEB\x58\x90"
    bpb[3:11] = b"MSDOS5.0"
    struct.pack_into("<H", bpb, 11, bps)
    bpb[13] = spc
    struct.pack_into("<H", bpb, 14, reserved)
    bpb[16] = num_fats
    struct.pack_into("<H", bpb, 17, 0)
    struct.pack_into("<H", bpb, 19, 0)
    bpb[21] = 0xF8
    struct.pack_into("<H", bpb, 22, 0)
    struct.pack_into("<I", bpb, 32, total_part_sectors)
    struct.pack_into("<I", bpb, 36, sectors_per_fat)
    struct.pack_into("<I", bpb, 44, 2)  # root cluster = 2
    struct.pack_into("<H", bpb, 48, 1)  # FSInfo
    struct.pack_into("<H", bpb, 50, 6)  # Backup boot sector
    bpb[66] = 0x29
    bpb[71:82] = b"USB DISK   "
    bpb[82:90] = b"FAT32   "
    bpb[510:512] = b"\x55\xAA"
    img[part_off : part_off + 512] = bpb

    fat_off = part_off + reserved * bps
    data_off = part_off + (reserved + num_fats * sectors_per_fat) * bps

    def set_fat(cluster: int, value: int) -> None:
        struct.pack_into("<I", img, fat_off + cluster * 4, value & 0x0FFFFFFF)

    def cluster_offset(cluster: int) -> int:
        return data_off + (cluster - 2) * bps * spc

    set_fat(0, 0x0FFFFFF8)
    set_fat(1, 0x0FFFFFFF)
    next_cluster = 3  # 2 is root dir

    def alloc_chain(payload: bytes, truncate_last: bool = False) -> int:
        nonlocal next_cluster
        if not payload:
            return 0
        cluster_size = bps * spc
        n = (len(payload) + cluster_size - 1) // cluster_size
        start = next_cluster
        for i in range(n):
            c = start + i
            chunk = payload[i * cluster_size : (i + 1) * cluster_size]
            off = cluster_offset(c)
            img[off : off + len(chunk)] = chunk
            if truncate_last and i == n - 1:
                set_fat(c, 0x00000000)
            elif i == n - 1:
                set_fat(c, 0x0FFFFFFF)
            else:
                if truncate_last and i == n - 2:
                    set_fat(c, 0x0FFFFFFF)
                else:
                    set_fat(c, c + 1)
        next_cluster += n
        return start

    # Organize into nested dict tree: {name: bytes | dict}
    tree: dict[str, object] = {}
    for rel, content in files.items():
        parts = [p for p in rel.strip("/").split("/") if p]
        cur = tree
        for d in parts[:-1]:
            cur = cur.setdefault(d, {})  # type: ignore[assignment]
        cur[parts[-1]] = content

    short_seq = 0

    def make_raw11(name: str) -> bytes:
        nonlocal short_seq
        short_seq += 1
        ext = ""
        if "." in name and not name.startswith("."):
            ext = name.rsplit(".", 1)[1][:3].upper()
            ext = "".join(ch for ch in ext if ch.isascii() and ch.isalnum())[:3]
        base = f"F{short_seq:05d}~1"[:8]
        return (base.ljust(8) + ext.ljust(3)).encode("ascii")

    def write_dir(node: dict[str, object], dir_cluster: int, prefix: str = "") -> None:
        nonlocal next_cluster
        buf = bytearray()
        if prefix == "":
            # Volume label entry should be skipped
            buf.extend(_make_short_entry(b"USB DISK   ", 0x08, 0, 0))
            if deleted_name:
                raw_del = make_raw11(deleted_name)
                del_entry = bytearray(_make_short_entry(raw_del, 0x20, 0, 12))
                del_entry[0] = 0xE5
                buf.extend(del_entry)
        for name, item in node.items():
            rel = f"{prefix}/{name}" if prefix else name
            raw11 = make_raw11(name)
            buf.extend(_encode_lfn_entries(name, raw11))
            if isinstance(item, dict):
                sub_cluster = next_cluster
                next_cluster += 1
                write_dir(item, sub_cluster, rel)
                buf.extend(_make_short_entry(raw11, 0x10, sub_cluster, 0))
            else:
                assert isinstance(item, bytes)
                truncate = corrupt_truncate_rel == rel
                fc = alloc_chain(item, truncate_last=truncate)
                buf.extend(_make_short_entry(raw11, 0x20, fc, len(item)))
        # Store directory across one or more clusters starting at dir_cluster
        cluster_size = bps * spc
        n = max(1, (len(buf) + cluster_size - 1) // cluster_size)
        clusters = [dir_cluster]
        for _ in range(n - 1):
            clusters.append(next_cluster)
            next_cluster += 1
        for i, c in enumerate(clusters):
            chunk = buf[i * cluster_size : (i + 1) * cluster_size]
            off = cluster_offset(c)
            img[off : off + len(chunk)] = chunk
            set_fat(c, 0x0FFFFFFF if i == n - 1 else clusters[i + 1])

    write_dir(tree, 2)
    path.write_bytes(img)


def build_sample_fibx(pdf_bytes: bytes = b"%PDF-1.4\nfibroscan-report\n%%EOF\n") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ExamReport.xml", "<ExamReport><ReportLink>report.pdf</ReportLink></ExamReport>")
        zf.writestr("report.pdf", pdf_bytes)
    return buf.getvalue()


class FatImageReaderTests(unittest.TestCase):
    def test_reads_mbr_fat32_lfn_chinese_nested_and_multicluster_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "ums_shared.img"
            fibx_data = build_sample_fibx(b"%PDF-1.4\n" + b"A" * 2048 + b"\n%%EOF\n")
            pdf_data = b"%PDF-1.4\n" + b"B" * 1600 + b"\n%%EOF\n"
            build_fat32_mbr_image(
                img,
                {
                    "exports/张三_肝弹检查报告_20261208.fibx": fibx_data,
                    "DEVICE.INI": b"marker=1\n",
                    "System Volume Information/WPSettings.dat": b"\x00\x01\x02",
                    "nested/sub/report_long_filename_test.pdf": pdf_data,
                },
                deleted_name="OLD.PDF",
            )
            with FatImageReader(img) as reader:
                self.assertEqual(reader.fat_type, 32)
                entries = {e.rel: e for e in reader.iter_files(recursive=True)}
                self.assertEqual(
                    set(entries),
                    {
                        "exports/张三_肝弹检查报告_20261208.fibx",
                        "DEVICE.INI",
                        "System Volume Information/WPSettings.dat",
                        "nested/sub/report_long_filename_test.pdf",
                    },
                )
                self.assertEqual(reader.read_file_bytes(entries["exports/张三_肝弹检查报告_20261208.fibx"]), fibx_data)
                self.assertEqual(reader.read_file_bytes(entries["nested/sub/report_long_filename_test.pdf"]), pdf_data)
                self.assertEqual(reader.read_file_bytes(entries["DEVICE.INI"]), b"marker=1\n")

    def test_reads_superfloppy_fat32_without_mbr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "raw.img"
            payload = b"%PDF-1.4\nsuperfloppy\n%%EOF\n"
            build_fat32_mbr_image(img, {"report.pdf": payload}, with_mbr=False)
            with FatImageReader(img) as reader:
                entries = reader.iter_files()
                self.assertEqual([e.rel for e in entries], ["report.pdf"])
                self.assertEqual(reader.read_file_bytes(entries[0]), payload)

    def test_truncated_cluster_chain_raises_incomplete_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "broken.img"
            build_fat32_mbr_image(
                img,
                {"partial.pdf": b"%PDF-1.4\n" + b"X" * 1600 + b"\n%%EOF\n"},
                corrupt_truncate_rel="partial.pdf",
            )
            with FatImageReader(img) as reader:
                entry = reader.iter_files()[0]
                with self.assertRaises(FatIncompleteError):
                    reader.read_file_bytes(entry)

    def test_non_fat_image_raises_unsupported_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "garbage.img"
            img.write_bytes(b"not a fat filesystem" * 100)
            with self.assertRaises(UnsupportedFilesystemError):
                with FatImageReader(img):
                    pass


if __name__ == "__main__":
    unittest.main()
