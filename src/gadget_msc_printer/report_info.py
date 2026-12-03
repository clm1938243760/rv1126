from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .config import DeviceConfig, atomic_write_text


@dataclass(frozen=True)
class ReportInfoSnapshot:
    content: bytes
    sha256: str
    device_code: str
    exam_doct: str
    exam_doct_code: str
    is_doctor_select: bool = False


class ReportInfoManager:
    def __init__(self, config: DeviceConfig) -> None:
        self.config = config

    @property
    def path(self) -> Path:
        return Path(self.config.report_info_path)

    def write(
        self,
        device_code: str,
        exam_doct: str,
        exam_doct_code: str,
        is_doctor_select: bool | None = None,
    ) -> ReportInfoSnapshot:
        device_code = _validate_value("DeviceCode", device_code)
        exam_doct = _validate_value("ExamDoct", exam_doct)
        exam_doct_code = _validate_value("ExamDoctCode", exam_doct_code)
        resolved_doctor_select = (
            bool(self.config.is_doctor_select)
            if is_doctor_select is None
            else bool(is_doctor_select)
        )
        xml_bytes = build_report_info_xml(
            device_code,
            exam_doct,
            exam_doct_code,
            is_doctor_select=resolved_doctor_select,
        )
        atomic_write_text(self.path, xml_bytes.decode("utf-8"), mode=0o640)
        return self.snapshot()

    def ensure(self) -> bool:
        if self.path.exists():
            try:
                self.snapshot()
                return True
            except ValueError:
                pass
        if (
            not self.config.device_code.strip()
            or not self.config.exam_doct.strip()
            or not self.config.exam_doct_code.strip()
        ):
            return False
        self.write(
            self.config.device_code,
            self.config.exam_doct,
            self.config.exam_doct_code,
            self.config.is_doctor_select,
        )
        return True

    def snapshot(self) -> ReportInfoSnapshot:
        try:
            content = self.path.read_bytes()
        except FileNotFoundError as exc:
            raise ValueError("ReportInfo.xml does not exist") from exc
        try:
            root = ET.fromstring(content)
        except ET.ParseError as exc:
            raise ValueError(f"ReportInfo.xml is invalid: {exc}") from exc
        if root.tag != "UploadReportInfo":
            raise ValueError("ReportInfo.xml root must be UploadReportInfo")
        root_start = content.find(b"<UploadReportInfo")
        root_end = content.find(b">", root_start)
        root_declaration = content[root_start:root_end] if root_start >= 0 and root_end >= 0 else b""
        if root.attrib or b"xmlns" in root_declaration:
            raise ValueError("ReportInfo.xml root must not contain namespace attributes")
        child_tags = [child.tag for child in root]
        if child_tags not in (
            ["DeviceCode", "ExamDoct", "ExamDoctCode"],
            ["DeviceCode", "ExamDoct", "ExamDoctCode", "IsDoctorSelect"],
        ):
            raise ValueError(
                "ReportInfo.xml must contain DeviceCode, ExamDoct, ExamDoctCode (and optional IsDoctorSelect) in order"
            )
        device_code = _validate_value("DeviceCode", root.findtext("DeviceCode", ""))
        exam_doct = _validate_value("ExamDoct", root.findtext("ExamDoct", ""))
        exam_doct_code = _validate_value("ExamDoctCode", root.findtext("ExamDoctCode", ""))
        if "IsDoctorSelect" in child_tags:
            is_doctor_select = _parse_xml_bool("IsDoctorSelect", root.findtext("IsDoctorSelect", ""))
            effective_content = content
        else:
            is_doctor_select = bool(self.config.is_doctor_select)
            effective_content = build_report_info_xml(
                device_code,
                exam_doct,
                exam_doct_code,
                is_doctor_select=is_doctor_select,
            )
        return ReportInfoSnapshot(
            content=effective_content,
            sha256=hashlib.sha256(effective_content).hexdigest(),
            device_code=device_code,
            exam_doct=exam_doct,
            exam_doct_code=exam_doct_code,
            is_doctor_select=is_doctor_select,
        )


def _validate_value(name: str, value: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{name} must not be empty")
    if len(normalized) > 128:
        raise ValueError(f"{name} must not exceed 128 characters")
    if any(ord(char) < 32 and char not in "\t\r\n" for char in normalized):
        raise ValueError(f"{name} contains invalid control characters")
    return normalized


def _parse_xml_bool(name: str, value: str) -> bool:
    normalized = str(value).strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ValueError(f"{name} must be true or false")


def build_report_info_xml(
    device_code: str,
    exam_doct: str,
    exam_doct_code: str,
    *,
    report_no: str = "",
    is_doctor_select: bool = False,
) -> bytes:
    root = ET.Element("UploadReportInfo")
    ET.SubElement(root, "DeviceCode").text = _validate_value("DeviceCode", device_code)
    ET.SubElement(root, "ExamDoct").text = _validate_value("ExamDoct", exam_doct)
    ET.SubElement(root, "ExamDoctCode").text = _validate_value("ExamDoctCode", exam_doct_code)
    ET.SubElement(root, "IsDoctorSelect").text = "true" if bool(is_doctor_select) else "false"
    normalized_report_no = str(report_no).strip()
    if normalized_report_no:
        ET.SubElement(root, "ReportNo").text = _validate_value("ReportNo", normalized_report_no)
    body = ET.tostring(root, encoding="unicode", short_empty_elements=False)
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{body}\n'.encode("utf-8")


def with_report_no(xml_content: bytes, report_no: str) -> bytes:
    try:
        root = ET.fromstring(xml_content)
    except ET.ParseError as exc:
        raise ValueError(f"ReportInfo.xml is invalid: {exc}") from exc
    if root.tag != "UploadReportInfo":
        raise ValueError("ReportInfo.xml root must be UploadReportInfo")
    raw_doctor_select = root.findtext("IsDoctorSelect")
    is_doctor_select = (
        False
        if raw_doctor_select is None
        else _parse_xml_bool("IsDoctorSelect", raw_doctor_select)
    )
    return build_report_info_xml(
        root.findtext("DeviceCode", ""),
        root.findtext("ExamDoct", ""),
        root.findtext("ExamDoctCode", ""),
        report_no=report_no,
        is_doctor_select=is_doctor_select,
    )
