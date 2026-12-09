from __future__ import annotations

import asyncio
import errno
import hashlib
import io
import json
import logging
import shutil
import subprocess
import time
import zipfile
from datetime import datetime
from pathlib import Path
from pathlib import PurePosixPath

from .config import MscConfig, atomic_write_text, resolve_udc_device
from .fat_reader import (
    FatFileEntry,
    FatImageReader,
    FatIncompleteError,
    UnsupportedFilesystemError,
)
from .intake.report_activity import note_receiving
from .pdf_converter import PdfConverter

LOGGER = logging.getLogger(__name__)
CONVERTIBLE_SUFFIXES = frozenset({".pdf", ".bmp", ".jpg", ".jpeg", ".png", ".txt", ".fibx"})
MAX_INCOMPLETE_RETRIES = 5


def _is_payload_complete(name: str, data: bytes) -> bool:
    if not data:
        return False
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == ".fibx":
        try:
            with zipfile.ZipFile(io.BytesIO(data), "r") as archive:
                if not archive.infolist():
                    return False
                return archive.testzip() is None
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
            return False
    if suffix == ".pdf":
        if data.lstrip().startswith(b"%PDF-"):
            return b"%%EOF" in data[-4096:]
        return True
    if suffix == ".png":
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return b"IEND" in data[-64:]
        return True
    if suffix in (".jpg", ".jpeg"):
        if data.startswith(b"\xff\xd8"):
            return b"\xff\xd9" in data[-64:]
        return True
    return True


class MscMonitor:
    def __init__(self, config: MscConfig, converter: PdfConverter | None = None) -> None:
        self.config = config
        self.converter = converter
        self.image_path = Path(config.image_path)
        self.mount_dir = Path(config.mount_dir)
        self.output_dir = Path(config.output_dir)
        self.state_dir = Path(config.state_dir)
        self.protected_seed_dir = Path(config.protected_seed_dir)
        self.records_file = self.state_dir / "files.jsonl"
        self.present_file = self.state_dir / "present.json"
        self.last_mtime_file = self.state_dir / "last_mtime"
        self._stat_cache: dict[str, tuple[int, int, str]] = {}
        self._fat_stat_cache: dict[str, tuple[tuple[int, int, int, int], str]] = {}
        self._fat_image_identity: tuple[int, int] | None = None
        self._incomplete_attempts: dict[str, tuple[tuple[int, int, int, int], int]] = {}
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        if not self.config.enabled:
            LOGGER.info("msc monitor disabled")
            return
        self.mount_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.records_file.touch(exist_ok=True)
        LOGGER.info("watching msc image: %s", self.image_path)
        while not self._stop.is_set():
            from .intake.config import report_enabled
            if not report_enabled():
                await asyncio.sleep(1)
                continue
            if not self.image_path.exists():
                LOGGER.warning("waiting for msc image: %s", self.image_path)
                await asyncio.sleep(2)
                continue
            current = self._image_mtime()
            previous = self._read_last_mtime()
            if current and (current != previous or not self.present_file.is_file()):
                stable = await self._wait_quiet(current)
                if stable:
                    try:
                        extracted_mtime = await asyncio.to_thread(self._extract_cycle)
                    except Exception:
                        LOGGER.exception("msc extract failed; will retry")
                    else:
                        if extracted_mtime is not None:
                            self._write_last_mtime(extracted_mtime or stable)
            await asyncio.sleep(0.5)

    def _image_mtime(self) -> str:
        try:
            return str(self.image_path.stat().st_mtime_ns)
        except FileNotFoundError:
            return ""

    def _image_stamp(self) -> tuple[int, int, int] | None:
        try:
            st = self.image_path.stat()
            return (st.st_ino, st.st_size, st.st_mtime_ns)
        except FileNotFoundError:
            return None

    def _read_last_mtime(self) -> str:
        try:
            return self.last_mtime_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return ""

    def _write_last_mtime(self, value: str) -> None:
        self.last_mtime_file.write_text(value, encoding="utf-8")

    async def _wait_quiet(self, first_mtime: str) -> str:
        last = first_mtime
        quiet_started = time.monotonic()
        poll_interval = min(0.4, max(0.1, float(self.config.stable_seconds)))
        quiet_target = min(1.5, max(0.3, float(self.config.quiet_seconds)))
        while not self._stop.is_set():
            await asyncio.sleep(poll_interval)
            current = self._image_mtime()
            if not current:
                return ""
            if current != last:
                LOGGER.info("msc image still changing old=%s new=%s", last, current)
                last = current
                quiet_started = time.monotonic()
                continue
            if time.monotonic() - quiet_started >= quiet_target:
                return current
        return ""

    def _extract_cycle(self) -> str | None:
        if self.config.zero_unplug_readonly:
            if not self.config.auto_delete:
                return self._extract_readonly_or_fallback()
            should_unbind = self._readonly_needs_writable_cycle()
            if should_unbind is False:
                return self._image_mtime()
            if should_unbind is None:
                return None
        from .usb_lock import usb_lock
        with usb_lock():
            return self._extract_cycle_locked()

    def _extract_readonly_or_fallback(self) -> str | None:
        try:
            extracted_mtime, needs_writable = self._extract_readonly_image()
        except UnsupportedFilesystemError as exc:
            LOGGER.warning(
                "msc image is not FAT12/16/32 (%s); falling back to unbind mount",
                exc,
            )
            from .usb_lock import usb_lock
            with usb_lock():
                return self._extract_cycle_locked()
        if needs_writable:
            LOGGER.info("msc protected file missing; falling back to writable restore cycle")
            from .usb_lock import usb_lock
            with usb_lock():
                return self._extract_cycle_locked()
        return extracted_mtime

    def _sync_fat_cache_identity(self, stamp: tuple[int, int, int]) -> None:
        identity = (stamp[0], stamp[1])
        if self._fat_image_identity != identity:
            self._fat_stat_cache.clear()
            self._incomplete_attempts.clear()
            self._fat_image_identity = identity

    def _record_incomplete_attempt(self, rel: str, fingerprint: tuple[int, int, int, int]) -> int:
        prev = self._incomplete_attempts.get(rel)
        count = (prev[1] + 1) if (prev is not None and prev[0] == fingerprint) else 1
        self._incomplete_attempts[rel] = (fingerprint, count)
        return count

    def _allowed_extensions(self) -> set[str]:
        allowed = {ext.lower() for ext in self.config.report_extensions}
        if ".pdf" in allowed:
            allowed.add(".fibx")
        return allowed

    def _filter_fat_entries(self, entries: list[FatFileEntry]) -> list[FatFileEntry]:
        ignore = {name.lower() for name in self.config.ignore_names}
        allowed = self._allowed_extensions()
        selected: list[FatFileEntry] = []
        for entry in sorted(entries, key=lambda item: item.rel):
            parts = PurePosixPath(entry.rel).parts
            if any(part.lower() in ignore for part in parts):
                continue
            if self._is_protected_rel(entry.rel):
                continue
            if entry.name.startswith("~$"):
                continue
            suffix = PurePosixPath(entry.name).suffix.lower()
            if allowed and suffix not in allowed:
                continue
            selected.append(entry)
        return selected

    def _readonly_check_protected_files(
        self,
        reader: FatImageReader,
        all_entries: list[FatFileEntry],
        mtime_before: str,
    ) -> tuple[bool, bool]:
        """Return (needs_writable_restore, torn_read)."""
        if not self.config.protected_files:
            return (False, False)
        by_rel_lower = {entry.rel.lower(): entry for entry in all_entries}
        self.protected_seed_dir.mkdir(parents=True, exist_ok=True)
        needs_restore = False
        for configured in self.config.protected_files:
            rel_posix = PurePosixPath(str(configured).strip()).as_posix().lstrip("./")
            if not rel_posix:
                continue
            seed = self.protected_seed_dir.joinpath(*PurePosixPath(rel_posix).parts)
            entry = by_rel_lower.get(rel_posix.lower())
            if entry is not None:
                if not seed.exists():
                    data = reader.read_file_bytes(entry)
                    if self._image_mtime() != mtime_before:
                        return (False, True)
                    seed.parent.mkdir(parents=True, exist_ok=True)
                    seed.write_bytes(data)
                    LOGGER.info("msc protected file backed up (readonly): %s", rel_posix)
                continue
            if self.config.restore_protected_files and seed.is_file():
                needs_restore = True
        return (needs_restore, False)

    def _extract_readonly_image(self) -> tuple[str | None, bool]:
        stamp_before = self._image_stamp()
        if stamp_before is None:
            return ("", False)
        self._sync_fat_cache_identity(stamp_before)
        mtime_before = str(stamp_before[2])
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.records_file.touch(exist_ok=True)

        try:
            with FatImageReader(self.image_path) as reader:
                all_entries = reader.iter_files(recursive=self.config.copy_recursive)
                if self._image_mtime() != mtime_before:
                    LOGGER.info("msc image changed during readonly directory scan; retrying")
                    return (None, False)

                needs_restore, torn = self._readonly_check_protected_files(reader, all_entries, mtime_before)
                if torn:
                    return (None, False)
                if needs_restore:
                    return (None, True)

                candidates = self._filter_fat_entries(all_entries)
                if not self.present_file.is_file():
                    baseline: dict[str, str] = {}
                    for entry in candidates:
                        data = reader.read_file_bytes(entry)
                        if self._image_mtime() != mtime_before:
                            return (None, False)
                        digest = hashlib.sha256(data).hexdigest()
                        baseline[entry.rel] = digest
                        self._fat_stat_cache[entry.rel] = (entry.fingerprint, digest)
                    self._save_present(baseline)
                    LOGGER.info("msc readonly baseline initialized with %d existing files (zero-unplug)", len(baseline))
                    return (mtime_before, False)

                try:
                    previous = json.loads(self.present_file.read_text(encoding="utf-8"))
                except (FileNotFoundError, json.JSONDecodeError):
                    previous = {}
                present: dict[str, str] = {}
                records = self._load_records()
                records.update((PurePosixPath(relative).name, digest) for relative, digest in previous.items())
                copied = 0
                deferred = False
                torn_read = False
                active_rels = {entry.rel for entry in candidates}
                for stale in list(self._incomplete_attempts):
                    if stale not in active_rels:
                        self._incomplete_attempts.pop(stale, None)

                try:
                    for entry in candidates:
                        cached = self._fat_stat_cache.get(entry.rel)
                        if cached is not None and cached[0] == entry.fingerprint and previous.get(entry.rel) == cached[1]:
                            present[entry.rel] = cached[1]
                            continue

                        if entry.size == 0:
                            attempts = self._record_incomplete_attempt(entry.rel, entry.fingerprint)
                            if attempts <= MAX_INCOMPLETE_RETRIES:
                                LOGGER.info("msc readonly empty file pending flush: %s (%d/%d)", entry.rel, attempts, MAX_INCOMPLETE_RETRIES)
                                deferred = True
                            else:
                                LOGGER.warning("msc readonly skipping empty file after retries: %s", entry.rel)
                            continue

                        try:
                            data = reader.read_file_bytes(entry)
                        except FatIncompleteError as exc:
                            attempts = self._record_incomplete_attempt(entry.rel, entry.fingerprint)
                            if attempts <= MAX_INCOMPLETE_RETRIES:
                                LOGGER.info("msc readonly file chain incomplete (%s); will retry (%d/%d)", exc, attempts, MAX_INCOMPLETE_RETRIES)
                                deferred = True
                            else:
                                LOGGER.warning("msc readonly skipping unreadable file after retries: %s (%s)", entry.rel, exc)
                            continue

                        if self._image_mtime() != mtime_before:
                            LOGGER.info("msc image changed during readonly file read (%s); retrying", entry.rel)
                            torn_read = True
                            return (None, False)

                        digest = hashlib.sha256(data).hexdigest()
                        if previous.get(entry.rel) == digest:
                            self._fat_stat_cache[entry.rel] = (entry.fingerprint, digest)
                            present[entry.rel] = digest
                            self._incomplete_attempts.pop(entry.rel, None)
                            continue

                        identity = (entry.name, digest)
                        if self.config.deduplicate and identity in records:
                            self._fat_stat_cache[entry.rel] = (entry.fingerprint, digest)
                            present[entry.rel] = digest
                            self._incomplete_attempts.pop(entry.rel, None)
                            continue

                        if not _is_payload_complete(entry.name, data):
                            attempts = self._record_incomplete_attempt(entry.rel, entry.fingerprint)
                            if attempts <= MAX_INCOMPLETE_RETRIES:
                                LOGGER.info(
                                    "msc readonly file still incomplete, deferring: %s (%d/%d)",
                                    entry.rel,
                                    attempts,
                                    MAX_INCOMPLETE_RETRIES,
                                )
                                deferred = True
                                continue
                            LOGGER.warning("msc readonly file remained incomplete after retries, proceeding: %s", entry.rel)

                        self._incomplete_attempts.pop(entry.rel, None)
                        note_receiving('msc')
                        target = self._write_output_bytes(entry.rel, data)
                        if self._sha256_file(target) != digest:
                            target.unlink(missing_ok=True)
                            raise OSError(f"msc copy verification failed: {entry.rel}")
                        if self.converter and target.suffix.lower() in CONVERTIBLE_SUFFIXES:
                            self.converter.convert(target, "msc")
                        info: dict[str, str | int] = {
                            "rel": entry.rel,
                            "size": entry.size,
                            "mtime_ns": int(mtime_before),
                            "sha256": digest,
                            "signature": f"{entry.rel}|{entry.size}|{digest}",
                        }
                        self._append_record(info, target)
                        records.add(identity)
                        present[entry.rel] = digest
                        self._fat_stat_cache[entry.rel] = (entry.fingerprint, digest)
                        copied += 1
                        LOGGER.info("msc copied (readonly zero-unplug): %s -> %s", entry.rel, target)
                finally:
                    if torn_read:
                        if copied > 0:
                            self._save_present({**previous, **present})
                    else:
                        self._save_present(present)
        except FatIncompleteError as exc:
            LOGGER.info("msc readonly FAT structure busy/incomplete (%s); will retry", exc)
            return (None, False)

        mtime_after = self._image_mtime()
        LOGGER.info("msc readonly extract complete copied=%d deferred=%s (zero-unplug)", copied, deferred)
        if deferred or mtime_after != mtime_before:
            return (None, False)
        return (mtime_after, False)

    def _readonly_needs_writable_cycle(self) -> bool | None:
        """Pre-scan FAT image read-only before unbinding in auto_delete mode."""
        if not self.present_file.is_file():
            return True
        stamp_before = self._image_stamp()
        if stamp_before is None:
            return False
        self._sync_fat_cache_identity(stamp_before)
        mtime_before = str(stamp_before[2])
        try:
            with FatImageReader(self.image_path) as reader:
                all_entries = reader.iter_files(recursive=self.config.copy_recursive)
                if self._image_mtime() != mtime_before:
                    return None
                if self.config.protected_files:
                    by_rel_lower = {entry.rel.lower(): entry for entry in all_entries}
                    for configured in self.config.protected_files:
                        rel_posix = PurePosixPath(str(configured).strip()).as_posix().lstrip("./")
                        if not rel_posix:
                            continue
                        seed = self.protected_seed_dir.joinpath(*PurePosixPath(rel_posix).parts)
                        present_in_img = rel_posix.lower() in by_rel_lower
                        if present_in_img and not seed.exists():
                            return True
                        if not present_in_img and self.config.restore_protected_files and seed.is_file():
                            return True
                candidates = self._filter_fat_entries(all_entries)
                if not candidates:
                    LOGGER.info("msc readonly pre-scan found no report files; skipping UDC unbind")
                    return False
                try:
                    previous = json.loads(self.present_file.read_text(encoding="utf-8"))
                except (FileNotFoundError, json.JSONDecodeError):
                    return True
                records = self._load_records()
                records.update((PurePosixPath(relative).name, digest) for relative, digest in previous.items())
                for entry in candidates:
                    cached = self._fat_stat_cache.get(entry.rel)
                    if cached is not None and cached[0] == entry.fingerprint and previous.get(entry.rel) == cached[1]:
                        continue
                    data = reader.read_file_bytes(entry)
                    if self._image_mtime() != mtime_before:
                        return None
                    digest = hashlib.sha256(data).hexdigest()
                    if previous.get(entry.rel) == digest:
                        self._fat_stat_cache[entry.rel] = (entry.fingerprint, digest)
                        continue
                    if self.config.deduplicate and (entry.name, digest) in records:
                        self._fat_stat_cache[entry.rel] = (entry.fingerprint, digest)
                        continue
                    return True
                LOGGER.info("msc readonly pre-scan found no new reports; skipping UDC unbind")
                return False
        except UnsupportedFilesystemError:
            return True
        except FatIncompleteError:
            return None

    def _write_output_bytes(self, rel_posix: str, data: bytes) -> Path:
        rel_path = Path(*PurePosixPath(rel_posix).parts)
        target = self.output_dir / rel_path
        if target.exists():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            target = target.with_name(f"{target.stem}_{stamp}{target.suffix}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def _extract_cycle_locked(self) -> str:
        udc = self._unbind_gadget()
        self._detach_backing_file()
        loop = ""
        writable = self.config.auto_delete or (
            self.config.restore_protected_files and bool(self.config.protected_files)
        )
        try:
            loop = self._losetup(read_only=not writable)
            self._mount_loop(loop, read_only=not writable)
            if writable:
                self._synchronize_protected_files()
            copied = self._copy_new_files()
            LOGGER.info("msc extract complete copied=%d", copied)
        finally:
            self._umount()
            if loop:
                subprocess.run(["losetup", "-d", loop], check=False)
            extracted_mtime = self._image_mtime()
            self._wait_before_rebind()
            self._attach_backing_file()
            self._bind_gadget(udc)
        return extracted_mtime

    def _wait_before_rebind(self) -> None:
        delay = max(0.0, float(self.config.rebind_delay_seconds))
        if delay > 0:
            LOGGER.info("msc waiting %.2fs before rebinding UDC", delay)
            time.sleep(delay)

    def _copy_new_files(self) -> int:
        files = [(source, self._file_info(source)) for source in sorted(self._iter_files())]
        try:
            previous = json.loads(self.present_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._save_present({info["rel"]: info["sha256"] for _, info in files})
            LOGGER.info("msc baseline initialized with %d existing files", len(files))
            return 0
        present = {info["rel"]: previous[info["rel"]] for _, info in files if info["rel"] in previous}
        records = self._load_records()
        records.update((PurePosixPath(relative).name, digest) for relative, digest in previous.items())
        count = 0
        try:
            for source, info in files:
                relative, digest = info["rel"], info["sha256"]
                if present.get(relative) == digest:
                    continue
                identity = (source.name, digest)
                if self.config.deduplicate and identity in records:
                    present[relative] = digest
                    continue
                note_receiving('msc')
                target = self._copy_file(source)
                if self._sha256_file(target) != digest:
                    target.unlink(missing_ok=True)
                    raise OSError(f"msc copy verification failed: {relative}")
                converted = None
                if self.converter and target.suffix.lower() in {".pdf", ".bmp", ".jpg", ".jpeg", ".png", ".txt", ".fibx"}:
                    converted = self.converter.convert(target, "msc")
                if self.config.auto_delete and self.converter is not None and converted is None:
                    target.unlink(missing_ok=True)
                    LOGGER.warning("msc source retained because conversion did not complete: %s", relative)
                    continue
                self._append_record(info, target)
                records.add(identity)
                present[relative] = digest
                count += 1
                LOGGER.info("msc copied: %s -> %s", relative, target)
                if self.config.auto_delete and (self.converter is None or converted is not None):
                    source.unlink(missing_ok=True)
                    present.pop(relative)
                    LOGGER.info("msc source removed after verified processing: %s", relative)
        finally:
            self._save_present(present)
        return count

    def _save_present(self, present: dict[str, str]) -> None:
        atomic_write_text(self.present_file, json.dumps(present, ensure_ascii=False), 0o600)

    def _iter_files(self) -> list[Path]:
        iterator = self.mount_dir.rglob("*") if self.config.copy_recursive else self.mount_dir.glob("*")
        ignore = set(self.config.ignore_names)
        allowed = self._allowed_extensions()
        files: list[Path] = []
        for path in iterator:
            if not path.is_file():
                continue
            rel_parts = path.relative_to(self.mount_dir).parts
            if any(part in ignore for part in rel_parts):
                continue
            if self._is_protected(path):
                continue
            if path.name.startswith("~$"):
                continue
            if allowed and path.suffix.lower() not in allowed:
                continue
            files.append(path)
        return files

    def _is_protected(self, path: Path) -> bool:
        rel = path.relative_to(self.mount_dir).as_posix()
        return self._is_protected_rel(rel)

    def _is_protected_rel(self, rel: str) -> bool:
        rel_lower = rel.lower()
        for configured in self.config.protected_files:
            protected = PurePosixPath(str(configured).strip()).as_posix().lstrip("./")
            if not protected:
                continue
            protected_lower = protected.lower()
            if rel_lower == protected_lower or rel_lower.startswith(f"{protected_lower}/"):
                return True
        return False

    def _synchronize_protected_files(self) -> None:
        self.protected_seed_dir.mkdir(parents=True, exist_ok=True)
        for configured in self.config.protected_files:
            rel = PurePosixPath(str(configured).strip())
            source = self.mount_dir.joinpath(*rel.parts)
            seed = self.protected_seed_dir.joinpath(*rel.parts)
            if source.is_file():
                if not seed.exists():
                    seed.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, seed)
                    LOGGER.info("msc protected file backed up: %s", rel.as_posix())
                continue
            if self.config.restore_protected_files and seed.is_file():
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(seed, source)
                LOGGER.info("msc protected file restored: %s", rel.as_posix())

    def _copy_file(self, source: Path) -> Path:
        rel = source.relative_to(self.mount_dir)
        target = self.output_dir / rel
        if target.exists():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            target = target.with_name(f"{target.stem}_{stamp}{target.suffix}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        return target

    def _file_info(self, path: Path) -> dict[str, str | int]:
        rel = path.relative_to(self.mount_dir).as_posix()
        stat = path.stat()
        cached = self._stat_cache.get(rel)
        if cached is not None and cached[0] == stat.st_size and cached[1] == stat.st_mtime_ns:
            sha = cached[2]
        else:
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            sha = digest.hexdigest()
            self._stat_cache[rel] = (stat.st_size, stat.st_mtime_ns, sha)
        return {"rel": rel, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": sha,
                "signature": f"{rel}|{stat.st_size}|{sha}"}

    def _sha256_file(self, path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _load_records(self) -> set[tuple[str, str]]:
        records: set[tuple[str, str]] = set()
        for line in self.records_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            relative, digest = item.get("rel"), item.get("sha256")
            if relative and digest:
                records.add((PurePosixPath(relative).name, digest))
        return records

    def _append_record(self, info: dict[str, str | int], target: Path) -> None:
        record = {**info, "copied_to": str(target), "copied_at": datetime.now().isoformat(timespec="seconds")}
        with self.records_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _losetup(self, read_only: bool = True) -> str:
        command = ["losetup", "--show", "-fP"]
        if read_only:
            command.append("-r")
        command.append(str(self.image_path))
        result = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)
        return result.stdout.strip()

    def _mount_loop_ro(self, loop: str) -> None:
        self._mount_loop(loop, read_only=True)

    def _mount_loop(self, loop: str, read_only: bool) -> None:
        part = f"{loop}p1"
        device = part if Path(part).exists() else loop
        mode = "ro" if read_only else "rw,sync"
        subprocess.run(["mount", "-o", mode, device, str(self.mount_dir)], check=True)

    def _umount(self) -> None:
        if self._is_mounted():
            subprocess.run(["umount", str(self.mount_dir)], check=False)

    def _is_mounted(self) -> bool:
        try:
            with Path("/proc/mounts").open("r", encoding="utf-8") as handle:
                return any(line.split()[1] == str(self.mount_dir) for line in handle if line.split())
        except FileNotFoundError:
            return False

    def _udc_attr(self) -> Path:
        return Path(self.config.gadget_dir) / "UDC"

    def _mass_storage_file_attr(self) -> Path:
        functions = Path(self.config.gadget_dir) / "functions"
        for name in ("mass_storage.0", "mass_storage.usb0"):
            attr = functions / name / "lun.0" / "file"
            if attr.exists():
                return attr
        return functions / "mass_storage.0" / "lun.0" / "file"

    def _unbind_gadget(self) -> str:
        attr = self._udc_attr()
        current = ""
        if attr.exists():
            current = attr.read_text(encoding="utf-8").strip()
            if current:
                # A zero-byte write does not invoke configfs' store callback.
                attr.write_text("\n", encoding="utf-8")
                time.sleep(0.4)
        return current or resolve_udc_device(self.config.udc_device)

    def _bind_gadget(self, udc: str) -> None:
        if not udc:
            return
        attr = self._udc_attr()
        if not attr.exists():
            return
        if attr.read_text(encoding="utf-8").strip() == udc:
            return
        self._write_attr_with_retry(attr, udc)

    def _detach_backing_file(self) -> None:
        attr = self._mass_storage_file_attr()
        if attr.exists():
            if attr.read_text(encoding="utf-8").strip():
                attr.write_text("\n", encoding="utf-8")
                time.sleep(0.15)

    def _attach_backing_file(self) -> None:
        attr = self._mass_storage_file_attr()
        if attr.exists():
            image = str(self.image_path)
            if attr.read_text(encoding="utf-8").strip() == image:
                return
            self._write_attr_with_retry(attr, image)

    def _write_attr_with_retry(self, attr: Path, value: str) -> None:
        for attempt in range(1, 11):
            try:
                attr.write_text(f"{value}\n", encoding="utf-8")
                return
            except OSError as exc:
                if exc.errno != errno.EBUSY or attempt == 10:
                    raise
                LOGGER.warning(
                    "configfs busy path=%s attempt=%d/10",
                    attr,
                    attempt,
                )
                time.sleep(0.5)
