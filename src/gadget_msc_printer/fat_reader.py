from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct
from typing import BinaryIO, Iterator


class FatReadError(Exception):
    """Base error raised while parsing a FAT disk image read-only."""


class UnsupportedFilesystemError(FatReadError):
    """Raised when the disk image does not contain a recognized FAT12/16/32 volume."""


class FatIncompleteError(FatReadError):
    """Raised when a file or directory chain looks partially written or inconsistent."""


@dataclass(frozen=True)
class FatFileEntry:
    rel: str
    name: str
    size: int
    first_cluster: int
    wrt_date: int
    wrt_time: int

    @property
    def fingerprint(self) -> tuple[int, int, int, int]:
        return (self.size, self.first_cluster, self.wrt_date, self.wrt_time)


FAT_PARTITION_TYPES = frozenset({0x01, 0x04, 0x06, 0x0B, 0x0C, 0x0E})
ATTR_READ_ONLY = 0x01
ATTR_HIDDEN = 0x02
ATTR_SYSTEM = 0x04
ATTR_VOLUME_ID = 0x08
ATTR_DIRECTORY = 0x10
ATTR_ARCHIVE = 0x20
ATTR_LONG_NAME = 0x0F
ATTR_LONG_NAME_MASK = 0x3F


def _is_power_of_two(value: int) -> bool:
    return value > 0 and (value & (value - 1)) == 0


def _short_name_checksum(raw_name11: bytes) -> int:
    checksum = 0
    for byte in raw_name11:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + byte) & 0xFF
    return checksum


def _decode_short_name(raw_name11: bytes, nt_res: int) -> str:
    base_raw = raw_name11[:8]
    ext_raw = raw_name11[8:11]
    if base_raw[0] == 0x05:
        base_raw = bytes([0xE5]) + base_raw[1:]
    base_bytes = base_raw.rstrip(b" ")
    ext_bytes = ext_raw.rstrip(b" ")

    def _decode(data: bytes, lower: bool) -> str:
        for encoding in ("ascii", "gbk", "cp437", "latin-1"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("latin-1", errors="replace")
        return text.lower() if lower else text

    base = _decode(base_bytes, bool(nt_res & 0x08))
    ext = _decode(ext_bytes, bool(nt_res & 0x10))
    return f"{base}.{ext}" if ext else base


def _extract_lfn_fragment(entry: bytes) -> str:
    raw = entry[1:11] + entry[14:26] + entry[28:32]
    chars: list[int] = []
    for offset in range(0, 26, 2):
        code = raw[offset] | (raw[offset + 1] << 8)
        if code == 0x0000 or code == 0xFFFF:
            break
        chars.append(code)
    if not chars:
        return ""
    return struct.pack(f"<{len(chars)}H", *chars).decode("utf-16-le", errors="replace")


class FatImageReader:
    """Zero-dependency, strictly read-only FAT12/16/32 reader for raw/MBR disk images."""

    def __init__(self, image_path: str | Path) -> None:
        self.image_path = Path(image_path)
        self._fp: BinaryIO | None = None
        self._image_size = 0
        self.part_offset = 0
        self.bytes_per_sector = 512
        self.sectors_per_cluster = 1
        self.cluster_size = 512
        self.reserved_sectors = 0
        self.num_fats = 0
        self.root_entry_count = 0
        self.total_sectors = 0
        self.sectors_per_fat = 0
        self.root_dir_sectors = 0
        self.first_data_sector = 0
        self.count_of_clusters = 0
        self.fat_type = 32
        self.root_cluster = 0
        self._fat_offset = 0
        self._fat_bytes = 0
        self._fat_sector_cache: dict[int, bytes] = {}

    def __enter__(self) -> FatImageReader:
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        if self._fp is not None:
            return
        fp = self.image_path.open("rb")
        try:
            fp.seek(0, 2)
            self._image_size = fp.tell()
            if self._image_size < 512:
                raise UnsupportedFilesystemError("image smaller than one sector")
            self._fp = fp
            self._fat_sector_cache.clear()
            self._parse_volume()
        except Exception:
            self._fp = None
            fp.close()
            raise

    def close(self) -> None:
        if self._fp is not None:
            self._fp.close()
            self._fp = None
        self._fat_sector_cache.clear()

    def _read_at(self, offset: int, size: int) -> bytes:
        if self._fp is None:
            raise FatReadError("FAT image reader is closed")
        if offset < 0 or size < 0 or offset + size > self._image_size:
            raise FatIncompleteError(f"read out of bounds offset={offset} size={size} image={self._image_size}")
        self._fp.seek(offset)
        data = self._fp.read(size)
        if len(data) != size:
            raise FatIncompleteError(f"short read expected={size} actual={len(data)}")
        return data

    def _try_parse_bpb(self, offset: int) -> bool:
        if offset < 0 or offset + 512 > self._image_size:
            return False
        bpb = self._read_at(offset, 512)
        if bpb[510:512] != b"\x55\xAA":
            return False
        if bpb[0] not in (0xEB, 0xE9):
            return False
        bytes_per_sector = struct.unpack_from("<H", bpb, 11)[0]
        sectors_per_cluster = bpb[13]
        reserved_sectors = struct.unpack_from("<H", bpb, 14)[0]
        num_fats = bpb[16]
        root_entry_count = struct.unpack_from("<H", bpb, 17)[0]
        total_16 = struct.unpack_from("<H", bpb, 19)[0]
        fat_16 = struct.unpack_from("<H", bpb, 22)[0]
        total_32 = struct.unpack_from("<I", bpb, 32)[0]
        fat_32 = struct.unpack_from("<I", bpb, 36)[0]

        if bytes_per_sector not in (512, 1024, 2048, 4096):
            return False
        if not _is_power_of_two(sectors_per_cluster) or sectors_per_cluster > 128:
            return False
        if reserved_sectors == 0 or num_fats not in (1, 2):
            return False
        total_sectors = total_16 or total_32
        sectors_per_fat = fat_16 or fat_32
        if total_sectors == 0 or sectors_per_fat == 0:
            return False

        root_dir_sectors = ((root_entry_count * 32) + (bytes_per_sector - 1)) // bytes_per_sector
        first_data_sector = reserved_sectors + (num_fats * sectors_per_fat) + root_dir_sectors
        if first_data_sector >= total_sectors:
            return False
        data_sectors = total_sectors - first_data_sector
        count_of_clusters = data_sectors // sectors_per_cluster
        if count_of_clusters == 0:
            return False
        if offset + total_sectors * bytes_per_sector > self._image_size:
            return False

        if count_of_clusters < 4085:
            fat_type = 12
            root_cluster = 0
        elif count_of_clusters < 65525:
            fat_type = 16
            root_cluster = 0
        else:
            fat_type = 32
            if fat_16 != 0 or root_entry_count != 0:
                return False
            root_cluster = struct.unpack_from("<I", bpb, 44)[0] & 0x0FFFFFFF
            if root_cluster < 2 or root_cluster >= count_of_clusters + 2:
                return False

        self.part_offset = offset
        self.bytes_per_sector = bytes_per_sector
        self.sectors_per_cluster = sectors_per_cluster
        self.cluster_size = bytes_per_sector * sectors_per_cluster
        self.reserved_sectors = reserved_sectors
        self.num_fats = num_fats
        self.root_entry_count = root_entry_count
        self.total_sectors = total_sectors
        self.sectors_per_fat = sectors_per_fat
        self.root_dir_sectors = root_dir_sectors
        self.first_data_sector = first_data_sector
        self.count_of_clusters = count_of_clusters
        self.fat_type = fat_type
        self.root_cluster = root_cluster
        self._fat_offset = offset + reserved_sectors * bytes_per_sector
        self._fat_bytes = sectors_per_fat * bytes_per_sector
        return True

    def _parse_volume(self) -> None:
        sector0 = self._read_at(0, 512)
        if sector0[510:512] == b"\x55\xAA":
            preferred: list[int] = []
            fallback: list[int] = []
            for idx in range(4):
                entry = sector0[446 + idx * 16 : 446 + (idx + 1) * 16]
                part_type = entry[4]
                lba_start = struct.unpack_from("<I", entry, 8)[0]
                sector_count = struct.unpack_from("<I", entry, 12)[0]
                if part_type == 0 or lba_start == 0 or sector_count == 0:
                    continue
                byte_offset = lba_start * 512
                if part_type in FAT_PARTITION_TYPES:
                    preferred.append(byte_offset)
                else:
                    fallback.append(byte_offset)
            for offset in (*preferred, *fallback):
                if self._try_parse_bpb(offset):
                    return
        if self._try_parse_bpb(0):
            return
        raise UnsupportedFilesystemError("no valid FAT12/16/32 partition found in image")

    def _read_fat_sector(self, sector_index: int) -> bytes:
        cached = self._fat_sector_cache.get(sector_index)
        if cached is not None:
            return cached
        if sector_index < 0 or sector_index >= self.sectors_per_fat:
            raise FatIncompleteError(f"FAT sector out of range: {sector_index}")
        data = self._read_at(
            self._fat_offset + sector_index * self.bytes_per_sector,
            self.bytes_per_sector,
        )
        self._fat_sector_cache[sector_index] = data
        return data

    def _read_fat_bytes(self, byte_offset: int, length: int) -> bytes:
        if byte_offset < 0 or byte_offset + length > self._fat_bytes:
            raise FatIncompleteError(f"FAT offset out of range: {byte_offset}")
        sec_idx = byte_offset // self.bytes_per_sector
        sec_off = byte_offset % self.bytes_per_sector
        sector = self._read_fat_sector(sec_idx)
        if sec_off + length <= self.bytes_per_sector:
            return sector[sec_off : sec_off + length]
        first_part = sector[sec_off:]
        second_part = self._read_fat_sector(sec_idx + 1)[: length - len(first_part)]
        return first_part + second_part

    def _next_cluster(self, cluster: int) -> int:
        if self.fat_type == 32:
            raw = self._read_fat_bytes(cluster * 4, 4)
            return struct.unpack("<I", raw)[0] & 0x0FFFFFFF
        if self.fat_type == 16:
            raw = self._read_fat_bytes(cluster * 2, 2)
            return struct.unpack("<H", raw)[0]
        fat_offset = cluster + (cluster // 2)
        raw = self._read_fat_bytes(fat_offset, 2)
        value = struct.unpack("<H", raw)[0]
        return (value >> 4) if (cluster & 1) else (value & 0x0FFF)

    def _is_eoc(self, value: int) -> bool:
        if self.fat_type == 32:
            return value >= 0x0FFFFFF8
        if self.fat_type == 16:
            return value >= 0xFFF8
        return value >= 0xFF8

    def _is_bad(self, value: int) -> bool:
        if self.fat_type == 32:
            return value == 0x0FFFFFF7
        if self.fat_type == 16:
            return value == 0xFFF7
        return value == 0xFF7

    def _cluster_offset(self, cluster: int) -> int:
        if cluster < 2 or cluster >= self.count_of_clusters + 2:
            raise FatIncompleteError(f"cluster out of range: {cluster}")
        first_sector = self.first_data_sector + (cluster - 2) * self.sectors_per_cluster
        return self.part_offset + first_sector * self.bytes_per_sector

    def _cluster_chain(self, first_cluster: int, max_clusters: int | None = None) -> list[int]:
        if first_cluster < 2 or first_cluster >= self.count_of_clusters + 2:
            raise FatIncompleteError(f"invalid start cluster: {first_cluster}")
        limit = self.count_of_clusters if max_clusters is None else min(max_clusters, self.count_of_clusters)
        chain: list[int] = []
        seen: set[int] = set()
        current = first_cluster
        while True:
            if current in seen:
                raise FatIncompleteError(f"FAT cluster cycle detected at cluster {current}")
            if current < 2 or current >= self.count_of_clusters + 2:
                raise FatIncompleteError(f"FAT chain points to invalid cluster {current}")
            seen.add(current)
            chain.append(current)
            nxt = self._next_cluster(current)
            if self._is_eoc(nxt):
                return chain
            if nxt == 0 or self._is_bad(nxt):
                raise FatIncompleteError(f"FAT chain interrupted at cluster {current} -> {nxt}")
            if len(chain) >= limit:
                raise FatIncompleteError("FAT chain exceeded expected maximum clusters")
            current = nxt

    def _read_cluster_chain_bytes(self, first_cluster: int, max_clusters: int | None = None) -> bytes:
        chain = self._cluster_chain(first_cluster, max_clusters=max_clusters)
        chunks = [self._read_at(self._cluster_offset(cluster), self.cluster_size) for cluster in chain]
        return b"".join(chunks)

    def iter_file_chunks(self, entry: FatFileEntry) -> Iterator[bytes]:
        if entry.size == 0:
            return
        expected_clusters = (entry.size + self.cluster_size - 1) // self.cluster_size
        chain = self._cluster_chain(entry.first_cluster, max_clusters=expected_clusters + 16)
        if len(chain) < expected_clusters:
            raise FatIncompleteError(
                f"file {entry.rel} cluster chain shorter than size: clusters={len(chain)} expected={expected_clusters}"
            )
        remaining = entry.size
        for cluster in chain:
            if remaining <= 0:
                break
            to_read = min(self.cluster_size, remaining)
            yield self._read_at(self._cluster_offset(cluster), to_read)
            remaining -= to_read

    def read_file_bytes(self, entry: FatFileEntry) -> bytes:
        return b"".join(self.iter_file_chunks(entry))

    def iter_files(self, recursive: bool = True) -> list[FatFileEntry]:
        results: list[FatFileEntry] = []
        visited_dirs: set[int] = set()
        if self.fat_type == 32:
            visited_dirs.add(self.root_cluster)
            root_bytes = self._read_cluster_chain_bytes(self.root_cluster, max_clusters=4096)
        else:
            root_offset = self.part_offset + (self.reserved_sectors + self.num_fats * self.sectors_per_fat) * self.bytes_per_sector
            root_bytes = self._read_at(root_offset, self.root_dir_sectors * self.bytes_per_sector)
        self._scan_directory(root_bytes, "", recursive, visited_dirs, results)
        return results

    def _scan_directory(
        self,
        raw_dir: bytes,
        prefix: str,
        recursive: bool,
        visited_dirs: set[int],
        results: list[FatFileEntry],
    ) -> None:
        lfn_parts: dict[int, str] = {}
        lfn_expected_count = 0
        lfn_checksum: int | None = None

        def _reset_lfn() -> None:
            nonlocal lfn_expected_count, lfn_checksum
            lfn_parts.clear()
            lfn_expected_count = 0
            lfn_checksum = None

        total_entries = len(raw_dir) // 32
        for idx in range(total_entries):
            entry = raw_dir[idx * 32 : (idx + 1) * 32]
            first_byte = entry[0]
            if first_byte == 0x00:
                break
            if first_byte == 0xE5:
                _reset_lfn()
                continue

            attr = entry[11]
            if (attr & ATTR_LONG_NAME_MASK) == ATTR_LONG_NAME:
                seq = first_byte & 0x3F
                is_last = bool(first_byte & 0x40)
                checksum = entry[13]
                if seq == 0:
                    _reset_lfn()
                    continue
                if is_last:
                    _reset_lfn()
                    lfn_expected_count = seq
                    lfn_checksum = checksum
                elif lfn_checksum != checksum or seq > lfn_expected_count:
                    _reset_lfn()
                    continue
                lfn_parts[seq] = _extract_lfn_fragment(entry)
                continue

            if attr & ATTR_VOLUME_ID:
                _reset_lfn()
                continue

            raw_name11 = entry[:11]
            nt_res = entry[12]
            name = ""
            if (
                lfn_expected_count > 0
                and lfn_checksum == _short_name_checksum(raw_name11)
                and len(lfn_parts) == lfn_expected_count
            ):
                name = "".join(lfn_parts[seq] for seq in range(1, lfn_expected_count + 1)).strip()
            _reset_lfn()
            if not name:
                name = _decode_short_name(raw_name11, nt_res)
            if not name or name in (".", ".."):
                continue
            if "/" in name or "\\" in name:
                continue

            high_cluster = struct.unpack_from("<H", entry, 20)[0] if self.fat_type == 32 else 0
            low_cluster = struct.unpack_from("<H", entry, 26)[0]
            first_cluster = ((high_cluster << 16) | low_cluster) & 0x0FFFFFFF
            wrt_time = struct.unpack_from("<H", entry, 22)[0]
            wrt_date = struct.unpack_from("<H", entry, 24)[0]
            file_size = struct.unpack_from("<I", entry, 28)[0]
            rel = f"{prefix}/{name}" if prefix else name

            if attr & ATTR_DIRECTORY:
                if not recursive or first_cluster < 2 or first_cluster in visited_dirs:
                    continue
                visited_dirs.add(first_cluster)
                sub_bytes = self._read_cluster_chain_bytes(first_cluster, max_clusters=4096)
                self._scan_directory(sub_bytes, rel, recursive, visited_dirs, results)
                continue

            results.append(
                FatFileEntry(
                    rel=rel,
                    name=name,
                    size=file_size,
                    first_cluster=first_cluster,
                    wrt_date=wrt_date,
                    wrt_time=wrt_time,
                )
            )
