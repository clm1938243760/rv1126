from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import MSC_NEW_REPORTS_DIR, PdfConfig, UploadConfig
from .report_info import (
    ReportInfoManager,
    ReportInfoSnapshot,
    build_report_info_xml,
    with_report_no,
)

LOGGER = logging.getLogger(__name__)

REPORT_STATUS_GROUPS = {
    "success": ("uploaded",),
    "failed": ("retry_wait", "exhausted"),
    "pending": ("pending", "uploading"),
    "awaiting_selection": ("awaiting_selection",),
}
REPORT_STATUSES = {status for values in REPORT_STATUS_GROUPS.values() for status in values}
REPORT_ORIGIN = re.compile(r"^\d{8}_\d{6}_\d{6}_(msc|print)_")
EXAM_STATE_LABELS = {
    "20": "未开始",
    "30": "检查中",
    "35": "已检查",
    "40": "初步报告",
    "45": "审核报告",
    "50": "确认报告",
}
AUDITED_EXAM_STATES = frozenset({"45", "50"})
REUPLOAD_CONFIRM_EXAM_STATES = frozenset({"35", "40"})
AUDITED_BLOCK_MESSAGE = "当前报告已审核，无法上传！请取消审核后，再重新上传"
NO_CANDIDATE_MESSAGE = "未匹配到可继续处理的申请单"
UNMATCHED_205_MESSAGE = "未匹配到申请单，已转入服务端待人工匹配"

REPORT_JOB_LEGACY_COLUMNS = (
    "id",
    "pdf_path",
    "pdf_name",
    "pdf_size",
    "pdf_sha256",
    "xml_content",
    "xml_sha256",
    "device_code",
    "exam_doct_code",
    "source",
    "status",
    "attempts",
    "next_attempt_at",
    "last_attempt_at",
    "last_http_status",
    "last_error",
    "last_response",
    "created_at",
    "updated_at",
)

REPORT_JOB_COLUMNS_SQL = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pdf_path TEXT NOT NULL,
    pdf_name TEXT NOT NULL,
    pdf_size INTEGER NOT NULL,
    pdf_sha256 TEXT NOT NULL,
    xml_content BLOB NOT NULL,
    xml_sha256 TEXT NOT NULL,
    device_code TEXT NOT NULL,
    exam_doct_code TEXT NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_attempt_at REAL NOT NULL DEFAULT 0,
    last_http_status INTEGER,
    last_error TEXT NOT NULL DEFAULT '',
    last_response TEXT NOT NULL DEFAULT '',
    selected_report_no TEXT NOT NULL DEFAULT '',
    selection_candidates TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
"""


@dataclass(frozen=True)
class UploadOutcome:
    outcome: str
    error: str = ""
    candidates: list[dict[str, Any]] = field(default_factory=list)


class ReportJobStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection:
            schema = connection.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='report_jobs'"
            ).fetchone()
            normalized = "" if schema is None else "".join(str(schema["sql"]).upper().split())
            if "UNIQUE(PDF_SHA256)" in normalized:
                connection.execute("ALTER TABLE report_jobs RENAME TO report_jobs_legacy")
                connection.execute("DROP INDEX IF EXISTS report_jobs_ready")
                connection.execute(f"CREATE TABLE report_jobs ({REPORT_JOB_COLUMNS_SQL})")
                legacy_columns = ", ".join(REPORT_JOB_LEGACY_COLUMNS)
                connection.execute(
                    f"INSERT INTO report_jobs ({legacy_columns}) SELECT {legacy_columns} FROM report_jobs_legacy"
                )
                connection.execute("DROP TABLE report_jobs_legacy")
                LOGGER.info("report job database migrated for configurable deduplication")
            else:
                connection.execute(f"CREATE TABLE IF NOT EXISTS report_jobs ({REPORT_JOB_COLUMNS_SQL})")
            existing_columns = {
                str(row["name"]).lower()
                for row in connection.execute("PRAGMA table_info(report_jobs)").fetchall()
            }
            if "selected_report_no" not in existing_columns:
                connection.execute(
                    "ALTER TABLE report_jobs ADD COLUMN selected_report_no TEXT NOT NULL DEFAULT ''"
                )
            if "selection_candidates" not in existing_columns:
                connection.execute(
                    "ALTER TABLE report_jobs ADD COLUMN selection_candidates TEXT NOT NULL DEFAULT ''"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS report_jobs_ready ON report_jobs(status, next_attempt_at, id)"
            )
            connection.execute(
                "UPDATE report_jobs SET status='retry_wait', next_attempt_at=0 WHERE status='uploading'"
            )
            connection.commit()

    def enqueue(
        self,
        pdf_path: Path,
        snapshot: ReportInfoSnapshot,
        source: str,
        deduplicate: bool = True,
    ) -> int | None:
        stat = pdf_path.stat()
        digest = _sha256_file(pdf_path)
        now = time.time()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            if deduplicate and source != "msc":
                existing = connection.execute(
                    "SELECT 1 FROM report_jobs WHERE pdf_path=? OR pdf_sha256=? LIMIT 1",
                    (str(pdf_path), digest),
                ).fetchone()
            else:
                existing = connection.execute(
                    "SELECT 1 FROM report_jobs WHERE pdf_path=? LIMIT 1", (str(pdf_path),),
                ).fetchone()
            if existing is not None:
                connection.commit()
                return None
            cursor = connection.execute(
                """
                INSERT INTO report_jobs (
                    pdf_path, pdf_name, pdf_size, pdf_sha256, xml_content,
                    xml_sha256, device_code, exam_doct_code, source, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    str(pdf_path), pdf_path.name, stat.st_size, digest, snapshot.content,
                    snapshot.sha256, snapshot.device_code, snapshot.exam_doct_code,
                    source, now, now,
                ),
            )
            connection.commit()
            return int(cursor.lastrowid)

    def next_ready(self, max_attempts: int) -> dict[str, Any] | None:
        now = time.time()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM report_jobs
                WHERE status IN ('pending', 'retry_wait')
                  AND next_attempt_at <= ? AND attempts < ?
                ORDER BY id LIMIT 1
                """,
                (now, max_attempts),
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            attempts = int(row["attempts"]) + 1
            connection.execute(
                "UPDATE report_jobs SET status='uploading', attempts=?, last_attempt_at=?, updated_at=? WHERE id=?",
                (attempts, now, now, int(row["id"])),
            )
            connection.commit()
            item = dict(row)
            item["attempts"] = attempts
            return item

    def finish(
        self,
        job_id: int,
        success: bool,
        attempts: int,
        max_attempts: int,
        retry_seconds: int,
        http_status: int | None,
        error: str,
        response: str,
        *,
        outcome: str | None = None,
        candidates: list[dict[str, Any]] | None = None,
    ) -> None:
        now = time.time()
        serialized_candidates = ""
        if outcome == "awaiting_selection":
            status = "awaiting_selection"
            next_attempt = 0.0
            serialized_candidates = json.dumps(candidates or [], ensure_ascii=False)
        elif outcome == "blocked":
            status = "exhausted"
            next_attempt = 0.0
        elif success:
            status = "uploaded"
            next_attempt = 0.0
        elif attempts >= max_attempts:
            status = "exhausted"
            next_attempt = 0.0
        else:
            status = "retry_wait"
            next_attempt = now + retry_seconds
        with closing(self._connect()) as connection:
            connection.execute(
                """
                UPDATE report_jobs SET status=?, next_attempt_at=?, last_http_status=?,
                    last_error=?, last_response=?, selection_candidates=?, updated_at=? WHERE id=?
                """,
                (
                    status,
                    next_attempt,
                    http_status,
                    error[:1000],
                    response[:2000],
                    serialized_candidates,
                    now,
                    job_id,
                ),
            )
            connection.commit()

    def retry(self, job_id: int, snapshot: ReportInfoSnapshot | None = None) -> bool:
        now = time.time()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status, selected_report_no, xml_content FROM report_jobs WHERE id=?",
                (int(job_id),),
            ).fetchone()
            if row is None or str(row["status"]) == "uploaded":
                connection.commit()
                return False
            preserved_report_no = (
                ""
                if str(row["status"]) == "awaiting_selection"
                else str(row["selected_report_no"] or "").strip()
            )
            if snapshot is not None:
                xml_bytes = build_report_info_xml(
                    snapshot.device_code,
                    snapshot.exam_doct,
                    snapshot.exam_doct_code,
                    report_no=preserved_report_no,
                    is_doctor_select=snapshot.is_doctor_select,
                )
                xml_sha256 = hashlib.sha256(xml_bytes).hexdigest()
                cursor = connection.execute(
                    """
                    UPDATE report_jobs
                    SET status='pending', attempts=0, next_attempt_at=0,
                        last_error='', xml_content=?, xml_sha256=?,
                        device_code=?, exam_doct_code=?, selected_report_no=?,
                        selection_candidates='', updated_at=?
                    WHERE id=? AND status != 'uploaded'
                    """,
                    (
                        xml_bytes,
                        xml_sha256,
                        snapshot.device_code,
                        snapshot.exam_doct_code,
                        preserved_report_no,
                        now,
                        job_id,
                    ),
                )
            else:
                xml_bytes = with_report_no(bytes(row["xml_content"]), preserved_report_no)
                xml_sha256 = hashlib.sha256(xml_bytes).hexdigest()
                cursor = connection.execute(
                    """
                    UPDATE report_jobs SET status='pending', attempts=0, next_attempt_at=0,
                        last_error='', xml_content=?, xml_sha256=?, selected_report_no=?,
                        selection_candidates='', updated_at=? WHERE id=? AND status != 'uploaded'
                    """,
                    (xml_bytes, xml_sha256, preserved_report_no, now, job_id),
                )
            connection.commit()
            return cursor.rowcount > 0

    def select_application(
        self,
        job_id: int,
        report_no: str,
        snapshot: ReportInfoSnapshot | None = None,
        *,
        allow_audited: bool = False,
    ) -> dict[str, Any]:
        normalized_report_no = str(report_no).strip()
        if not normalized_report_no:
            raise ValueError("请选择要上传的申请单")
        now = time.time()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM report_jobs WHERE id=?",
                (int(job_id),),
            ).fetchone()
            if row is None:
                connection.commit()
                raise LookupError("report job not found")
            if str(row["status"]) != "awaiting_selection":
                connection.commit()
                raise ValueError("当前报告不处于待选申请单状态")
            candidates = _decode_candidates(row["selection_candidates"])
            matched = next(
                (
                    item
                    for item in candidates
                    if str(item.get("report_no", "")).strip() == normalized_report_no
                ),
                None,
            )
            if matched is None:
                connection.commit()
                raise ValueError("所选申请单不在候选列表中")
            if str(matched.get("exam_state", "")).strip() in AUDITED_EXAM_STATES and not allow_audited:
                connection.commit()
                raise ValueError(AUDITED_BLOCK_MESSAGE)
            if snapshot is not None:
                xml_bytes = build_report_info_xml(
                    snapshot.device_code,
                    snapshot.exam_doct,
                    snapshot.exam_doct_code,
                    report_no=normalized_report_no,
                    is_doctor_select=snapshot.is_doctor_select,
                )
                device_code = snapshot.device_code
                exam_doct_code = snapshot.exam_doct_code
            else:
                xml_bytes = with_report_no(bytes(row["xml_content"]), normalized_report_no)
                device_code = str(row["device_code"])
                exam_doct_code = str(row["exam_doct_code"])
            xml_sha256 = hashlib.sha256(xml_bytes).hexdigest()
            connection.execute(
                """
                UPDATE report_jobs
                SET status='pending', attempts=0, next_attempt_at=0,
                    last_error='', xml_content=?, xml_sha256=?,
                    device_code=?, exam_doct_code=?,
                    selected_report_no=?, selection_candidates='',
                    updated_at=?
                WHERE id=?
                """,
                (
                    xml_bytes,
                    xml_sha256,
                    device_code,
                    exam_doct_code,
                    normalized_report_no,
                    now,
                    int(job_id),
                ),
            )
            updated = connection.execute(
                """
                SELECT id, pdf_path, pdf_name, pdf_size, pdf_sha256, xml_sha256,
                    device_code, exam_doct_code, source, status, attempts,
                    next_attempt_at, last_attempt_at, last_http_status,
                    last_error, last_response, selected_report_no,
                    selection_candidates, created_at, updated_at
                FROM report_jobs WHERE id=?
                """,
                (int(job_id),),
            ).fetchone()
            connection.commit()
            return _format_job_row(updated)

    def get(self, job_id: int) -> dict[str, Any] | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM report_jobs WHERE id=?",
                (int(job_id),),
            ).fetchone()
        return None if row is None else _format_job_row(row)

    def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT id, pdf_path, pdf_name, pdf_size, pdf_sha256, xml_sha256,
                    device_code, exam_doct_code, source, status, attempts,
                    next_attempt_at, last_attempt_at, last_http_status,
                    last_error, last_response, selected_report_no,
                    selection_candidates, created_at, updated_at
                FROM report_jobs ORDER BY id DESC LIMIT ?
                """,
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [_format_job_row(row) for row in rows]

    def list_page(
        self,
        page: int = 1,
        page_size: int = 20,
        status: str = "",
        start_at: float | None = None,
        end_at: float | None = None,
    ) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 100))
        where: list[str] = []
        parameters: list[Any] = []

        selected_statuses: tuple[str, ...] = ()
        if status in REPORT_STATUS_GROUPS:
            selected_statuses = REPORT_STATUS_GROUPS[status]
        elif status in REPORT_STATUSES:
            selected_statuses = (status,)
        if selected_statuses:
            placeholders = ",".join("?" for _ in selected_statuses)
            where.append(f"status IN ({placeholders})")
            parameters.extend(selected_statuses)
        if start_at is not None:
            where.append("created_at >= ?")
            parameters.append(float(start_at))
        if end_at is not None:
            where.append("created_at <= ?")
            parameters.append(float(end_at))

        where_sql = " WHERE " + " AND ".join(where) if where else ""
        with closing(self._connect()) as connection:
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) AS count FROM report_jobs{where_sql}",
                    parameters,
                ).fetchone()["count"]
            )
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, pages)
            rows = connection.execute(
                f"""
                SELECT id, pdf_path, pdf_name, pdf_size, pdf_sha256, xml_sha256,
                    device_code, exam_doct_code, source, status, attempts,
                    next_attempt_at, last_attempt_at, last_http_status,
                    last_error, last_response, selected_report_no,
                    selection_candidates, created_at, updated_at
                FROM report_jobs{where_sql}
                ORDER BY id DESC LIMIT ? OFFSET ?
                """,
                [*parameters, page_size, (page - 1) * page_size],
            ).fetchall()
        return {
            "jobs": [_format_job_row(row) for row in rows],
            "page": page,
            "page_size": page_size,
            "pages": pages,
            "total": total,
        }

    def cleanup_candidates(self, cutoff: float) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT id, pdf_path, pdf_size, status, created_at
                FROM report_jobs
                WHERE status='uploaded' AND created_at < ?
                ORDER BY id
                """,
                (float(cutoff),),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_uploaded(self, job_ids: list[int]) -> int:
        ids = sorted({int(job_id) for job_id in job_ids})
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                f"DELETE FROM report_jobs WHERE status='uploaded' AND id IN ({placeholders})",
                ids,
            )
            connection.commit()
            return int(cursor.rowcount)

    def counts(self) -> dict[str, int]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT status, COUNT(*) AS count FROM report_jobs GROUP BY status").fetchall()
        return {str(row["status"]): int(row["count"]) for row in rows}

    def display_activity(self, since: float) -> dict[str, Any]:
        with closing(self._connect()) as connection:
            row = connection.execute(
                """
                SELECT status, last_error, updated_at FROM report_jobs
                WHERE status='uploading' OR (updated_at>=? AND (
                    status IN ('uploaded', 'awaiting_selection')
                    OR (status IN ('retry_wait', 'exhausted') AND last_error<>'')))
                ORDER BY CASE WHEN status='uploading' THEN 0 ELSE 1 END, updated_at DESC LIMIT 1
                """,
                (since,),
            ).fetchone()
        return dict(row) if row is not None else {}


class ReportUploadWorker:
    def __init__(self, config: UploadConfig, pdf: PdfConfig, report_info: ReportInfoManager) -> None:
        self.config = config
        self.pdf = pdf
        self.report_info = report_info
        self.store = ReportJobStore(config.state_db)
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()

    def update_config(self, config: UploadConfig) -> None:
        self.config = config

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    async def run(self) -> None:
        LOGGER.info("report upload worker watching: %s", self.pdf.output_dir)
        while not self._stop.is_set():
            try:
                from .intake.config import report_enabled
                if self.config.enabled and report_enabled():
                    await asyncio.to_thread(self.scan_once)
                    await asyncio.to_thread(self.process_ready)
            except Exception:
                LOGGER.exception("report upload cycle failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(
                    self._wake.wait(),
                    timeout=min(1.5, max(0.5, float(self.config.poll_interval_seconds))),
                )
            except asyncio.TimeoutError:
                pass

    def scan_once(self) -> int:
        try:
            snapshot = self.report_info.snapshot()
        except ValueError as exc:
            LOGGER.warning("report upload waiting for valid ReportInfo.xml: %s", exc)
            return 0
        root = Path(self.pdf.output_dir)
        root.mkdir(parents=True, exist_ok=True)
        count = 0
        now = time.time()
        for path in sorted(root.rglob("*.pdf")):
            if not path.is_file() or path.name.startswith("."):
                continue
            origin = REPORT_ORIGIN.match(path.name)
            kind = origin[1] if origin else "print" if "_print_" in path.name else "msc" if "_msc_" in path.name else ""
            age = now - path.stat().st_mtime
            new_msc = path.parent == root / MSC_NEW_REPORTS_DIR
            if not new_msc and 0 <= age < self.config.file_stable_seconds:
                continue
            if not new_msc and kind == "msc":
                continue
            source = "msc" if new_msc else "printer" if kind == "print" else "unknown"
            if self.store.enqueue(path, snapshot, source, self.config.deduplicate) is not None:
                if age < 0:
                    LOGGER.warning("report has future mtime; treating as stable: %s", path)
                count += 1
                LOGGER.info("report queued: %s", path)
        return count

    def process_ready(self, one_only: bool = False) -> int:
        processed = 0
        while self.config.enabled:
            from .intake.config import report_enabled
            if not report_enabled():
                break
            job = self.store.next_ready(self.config.max_attempts)
            if job is None:
                break
            outcome, status, response = self._upload(job)
            self.store.finish(
                int(job["id"]),
                outcome.outcome == "uploaded",
                int(job["attempts"]),
                self.config.max_attempts,
                self.config.retry_interval_seconds,
                status,
                outcome.error,
                response,
                outcome=outcome.outcome,
                candidates=outcome.candidates,
            )
            processed += 1
            if outcome.outcome == "uploaded":
                LOGGER.info("report uploaded: %s", job["pdf_path"])
            elif outcome.outcome == "awaiting_selection":
                LOGGER.warning(
                    "report awaiting application selection: %s candidates=%d",
                    job["pdf_path"],
                    len(outcome.candidates),
                )
            else:
                LOGGER.error("report upload failed: %s error=%s", job["pdf_path"], outcome.error)
            if one_only:
                break
        return processed

    def _upload(self, job: dict[str, Any]) -> tuple[UploadOutcome, int | None, str]:
        pdf_path = Path(str(job["pdf_path"]))
        if not pdf_path.exists():
            return UploadOutcome("retry", "PDF file no longer exists"), None, ""
        if _sha256_file(pdf_path) != str(job["pdf_sha256"]):
            return UploadOutcome("retry", "PDF content changed after it was queued"), None, ""
        boundary = "----k2b-h618-gateway-%s" % uuid.uuid4().hex
        body = _multipart_body(
            boundary,
            (
                ("Report", pdf_path.name, "application/pdf", pdf_path.read_bytes()),
                ("ReportInfo", "ReportInfo.xml", "application/xml", bytes(job["xml_content"])),
            ),
        )
        request = urllib.request.Request(
            self.config.endpoint,
            data=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(body)),
                "User-Agent": self.config.user_agent,
                "MacCode": str(job["device_code"]),
                "MsgId": uuid.uuid4().hex,
                "hospitalCode": self.config.hospital_code,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as result:
                status = int(getattr(result, "status", result.getcode()))
                response = result.read().decode("utf-8", errors="replace")
            return classify_upload_response(status, response), status, response
        except urllib.error.HTTPError as exc:
            response = exc.read().decode("utf-8", errors="replace")
            return (
                UploadOutcome("retry", f"HTTP {exc.code}: {response[:500]}"),
                int(exc.code),
                response,
            )
        except Exception as exc:
            return UploadOutcome("retry", str(exc)), None, ""


def classify_upload_response(status: int, text: str) -> UploadOutcome:
    if 200 <= status < 300:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return UploadOutcome("uploaded")
        if isinstance(payload, dict):
            outer_success = payload.get("success")
            outer_code = str(payload.get("code", "")).upper()
            data = payload.get("data")
            if (
                outer_success is not False
                and outer_code not in {"FAIL", "FAILED", "ERROR"}
                and (not outer_code or outer_code == "SUCCESS")
                and isinstance(data, dict)
            ):
                data_code = str(data.get("code", "")).upper()
                if data_code == "202":
                    return _classify_code_202(data.get("data"))
                if data_code == "205":
                    return UploadOutcome("blocked", UNMATCHED_205_MESSAGE)
    success, error = response_is_success(status, text)
    return UploadOutcome("uploaded" if success else "retry", error)


def _classify_code_202(raw_candidates: Any) -> UploadOutcome:
    items = raw_candidates if isinstance(raw_candidates, list) else []
    candidates = [
        _normalize_application_candidate(item)
        for item in items
        if isinstance(item, dict)
    ]
    candidates.sort(key=lambda item: item.get("req_time", ""), reverse=True)
    if len(candidates) > 1:
        return UploadOutcome(
            "awaiting_selection",
            f"匹配到 {len(candidates)} 条申请单，请选择目标申请单后重新上传",
            candidates,
        )
    if len(candidates) == 1 and candidates[0]["exam_state"] in AUDITED_EXAM_STATES:
        return UploadOutcome("blocked", AUDITED_BLOCK_MESSAGE)
    return UploadOutcome("blocked", NO_CANDIDATE_MESSAGE)


def _pick_field(item: dict[str, Any], *names: str) -> Any:
    lowered = {str(key).lower(): value for key, value in item.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value is not None:
            return value
    return None


def _text_field(item: dict[str, Any], *names: str) -> str:
    value = _pick_field(item, *names)
    return "" if value is None else str(value).strip()


def _normalize_application_candidate(item: dict[str, Any]) -> dict[str, Any]:
    exam_state = _text_field(item, "examState")
    age = _text_field(item, "age")
    age_unit = _text_field(item, "ageUnit")
    patient_source = _text_field(item, "patientSource")
    inpatient_no = _text_field(item, "inpatientNo")
    outpatient_no = _text_field(item, "outpatientNo")
    charge_raw = _pick_field(item, "chargeStatus")
    charge_status_label = {
        "0": "未缴费",
        "1": "已缴费",
        "2": "退费",
    }.get("" if charge_raw is None else str(charge_raw).strip(), "")
    return {
        "report_no": _text_field(item, "reportNo"),
        "exam_state": exam_state,
        "exam_state_label": EXAM_STATE_LABELS.get(exam_state, exam_state),
        "exam_item_name": _text_field(item, "examItemName", "examItem"),
        "patient_id": _text_field(item, "patientId"),
        "patient_name": _text_field(item, "patientName"),
        "sex": _text_field(item, "sex"),
        "age": f"{age}{age_unit}" if age else "",
        "req_time": _text_field(item, "reqTime"),
        "his_exam_no": _text_field(item, "hisExamNo"),
        "exam_item_count": _text_field(item, "examItemCount"),
        "patient_source": patient_source,
        "visit_no": inpatient_no if patient_source == "住院" else (outpatient_no or inpatient_no),
        "charge_status": charge_status_label,
        "visit_id": _text_field(item, "visitId"),
        "req_dept_name": _text_field(item, "reqDeptName"),
        "req_doc_name": _text_field(item, "reqDocName"),
        "audited": exam_state in AUDITED_EXAM_STATES,
        "needs_confirm": exam_state in REUPLOAD_CONFIRM_EXAM_STATES,
    }


def _decode_candidates(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        return []
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


def _format_job_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    if "selection_candidates" in item:
        item["selection_candidates"] = _decode_candidates(item["selection_candidates"])
    return item


def response_is_success(status: int, text: str) -> tuple[bool, str]:
    if not 200 <= status < 300:
        return False, f"HTTP status {status}"
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return True, ""
    if not isinstance(payload, dict):
        return True, ""
    success = payload.get("success")
    code = str(payload.get("code", "")).upper()
    if success is False or code in {"FAIL", "FAILED", "ERROR"}:
        return False, f"backend rejected report: {text[:500]}"
    if code and code != "SUCCESS":
        return False, f"backend returned code {code}: {text[:500]}"
    data = payload.get("data")
    if isinstance(data, dict) and "code" in data:
        data_code = str(data.get("code", "")).upper()
        if data_code in {"100", "SUCCESS"}:
            return True, ""
        if data_code in {"201", "202", "203", "204", "205", "FAIL", "FAILED", "ERROR"}:
            return False, f"backend returned data.code {data_code}: {text[:500]}"
    if success is True or code == "SUCCESS":
        return True, ""
    return True, ""


def _multipart_body(boundary: str, files: tuple[tuple[str, str, str, bytes], ...]) -> bytes:
    chunks: list[bytes] = []
    marker = boundary.encode("ascii")
    for field, filename, content_type, content in files:
        chunks.extend(
            [
                b"--" + marker + b"\r\n",
                f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'.encode("utf-8"),
                f"Content-Type: {content_type}\r\n\r\n".encode("ascii"),
                content,
                b"\r\n",
            ]
        )
    chunks.append(b"--" + marker + b"--\r\n")
    return b"".join(chunks)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
