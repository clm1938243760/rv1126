from __future__ import annotations

import json
import logging
import socket
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlparse

from .config import TerminalRegisterConfig

LOGGER = logging.getLogger(__name__)

DEFAULT_TERMINAL_REGISTER_ENDPOINT = "http://192.168.112.139:9081/api/client/saveTerminalConfig"
DEFAULT_CLIENT_VERSION = "0.81.1"
DEFAULT_DICOM_JSON = json.dumps(
    {
        "pluginPath": None,
        "webSoketUrl": None,
        "localAET": None,
        "localPort": None,
        "remoteAET": None,
        "remoteIP": None,
        "remotePort": None,
    },
    separators=(",", ":"),
)
DEFAULT_LOCAL_LISTEN_JSON = json.dumps(
    {
        "uploadType": None,
        "uploadFileFolder": None,
        "matchSource": None,
        "folderNum": None,
        "matchField": None,
        "splitStr": None,
        "splitIndex": None,
        "strProcessingRules": None,
    },
    separators=(",", ":"),
)


def _detect_mac_address(net_root: Path = Path("/sys/class/net")) -> str:
    if net_root.is_dir():
        preferred = ("eth0", "end0", "enp0s3", "wlan0")
        names = [name for name in preferred if (net_root / name).is_dir()]
        for item in sorted(net_root.iterdir()):
            if item.name not in names and item.name != "lo" and not item.name.startswith(("docker", "br-", "veth")):
                names.append(item.name)
        for name in names:
            addr_file = net_root / name / "address"
            try:
                value = addr_file.read_text(encoding="utf-8").strip().upper()
            except OSError:
                continue
            if value and value != "00:00:00:00:00:00":
                return value
    node = uuid.getnode()
    return ":".join(f"{(node >> shift) & 0xFF:02X}" for shift in range(40, -1, -8))


def _detect_primary_ip(target_host: str = "192.168.112.139") -> str:
    probe_host = target_host or "192.168.112.139"
    for host in (probe_host, "10.255.255.255"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((host, 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            continue
        finally:
            sock.close()
    return ""


def detect_board_identity(
    endpoint: str = DEFAULT_TERMINAL_REGISTER_ENDPOINT,
    client_version: str = DEFAULT_CLIENT_VERSION,
) -> dict[str, str]:
    target_host = urlparse(endpoint).hostname or "192.168.112.139"
    return {
        "name": socket.gethostname().strip() or "kickpi-k2b",
        "mac_id": _detect_mac_address(),
        "ip": _detect_primary_ip(target_host),
        "client_version": client_version,
    }


def _normalize_json_string(raw: str, default_json: str, field_name: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return default_json
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{field_name} 必须是合法的 JSON 字符串: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{field_name} 必须是 JSON 对象")
    return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))


def build_save_terminal_payload(config: TerminalRegisterConfig) -> tuple[dict[str, str], dict[str, Any]]:
    endpoint = str(config.endpoint or "").strip()
    parsed_url = urlparse(endpoint)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError("注册接口地址必须是合法的 HTTP 或 HTTPS URL")

    required = (
        ("终端名称 (name)", config.name),
        ("院区编码 (hospitalAreaCode)", config.hospital_area_code),
        ("科室编码 (deptCode)", config.dept_code),
        ("授权码 (licenseNo)", config.license_no),
        ("网卡 MAC (macId)", config.mac_id),
        ("设备名称 (deviceName)", config.device_name),
        ("检查项目编码 (examItemCode)", config.exam_item_code),
    )
    for label, value in required:
        if not str(value or "").strip():
            raise ValueError(f"请填写{label}")

    name = config.name.strip()
    if any(ch in name for ch in "\r\n"):
        raise ValueError("终端名称不能包含换行符")

    dicom_str = _normalize_json_string(config.dicom, DEFAULT_DICOM_JSON, "dicom")
    local_listen_str = _normalize_json_string(config.local_listen, DEFAULT_LOCAL_LISTEN_JSON, "localListen")

    device_entry = {
        "assetCode": str(config.asset_code or "").strip(),
        "collectMode": int(config.collect_mode),
        "deviceCode": str(config.device_code or "").strip(),
        "deviceCompany": str(config.device_company or "").strip() or "-",
        "deviceName": config.device_name.strip(),
        "model": str(config.model or "").strip() or "-",
        "examItemCode": config.exam_item_code.strip(),
        "dicom": dicom_str,
        "localListen": local_listen_str,
        "remark": str(config.remark or "").strip(),
    }
    body: dict[str, Any] = {
        "name": name,
        "clientVersion": str(config.client_version or "").strip() or DEFAULT_CLIENT_VERSION,
        "hospitalAreaCode": config.hospital_area_code.strip(),
        "deptCode": config.dept_code.strip(),
        "ip": str(config.ip or "").strip(),
        "licenseNo": config.license_no.strip(),
        "macId": config.mac_id.strip().upper(),
        "devices": [device_entry],
    }
    try:
        name.encode("ascii")
        header_mac_code = name
    except UnicodeEncodeError:
        header_mac_code = quote(name, safe="-_.~")

    headers = {
        "Content-Type": "application/json",
        "macCode": header_mac_code,
    }
    hospital_code = str(config.hospital_code or "").strip()
    if hospital_code:
        try:
            hospital_code.encode("ascii")
            header_hospital_code = hospital_code
        except UnicodeEncodeError:
            header_hospital_code = quote(hospital_code, safe="-_.~")
        headers["hospitalCode"] = header_hospital_code
    return headers, body


def extract_registered_device_code(
    devices: Any,
    *,
    requested_device_code: str = "",
    device_name: str = "",
    exam_item_code: str = "",
) -> str:
    if not isinstance(devices, list):
        return ""
    entries = [
        item
        for item in devices
        if isinstance(item, dict) and str(item.get("deviceCode") or "").strip()
    ]
    if not entries:
        return ""

    req_code = str(requested_device_code or "").strip()
    req_name = str(device_name or "").strip()
    req_item = str(exam_item_code or "").strip()

    if req_code:
        for item in reversed(entries):
            if str(item.get("deviceCode") or "").strip() == req_code:
                return req_code
    if req_name and req_item:
        for item in reversed(entries):
            if (
                str(item.get("deviceName") or "").strip() == req_name
                and str(item.get("examItemCode") or "").strip() == req_item
            ):
                return str(item.get("deviceCode") or "").strip()
    if req_name:
        for item in reversed(entries):
            if str(item.get("deviceName") or "").strip() == req_name:
                return str(item.get("deviceCode") or "").strip()
    if req_item:
        for item in reversed(entries):
            if str(item.get("examItemCode") or "").strip() == req_item:
                return str(item.get("deviceCode") or "").strip()
    return str(entries[-1].get("deviceCode") or "").strip()


def submit_terminal_registration(
    config: TerminalRegisterConfig,
    *,
    timeout: int = 20,
    user_agent: str = "K2B-H618-Gadget-Gateway",
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    headers, body = build_save_terminal_payload(config)
    headers["User-Agent"] = user_agent
    payload_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        config.endpoint.strip(),
        data=payload_bytes,
        headers=headers,
        method="POST",
    )
    open_fn = opener or urllib.request.urlopen
    http_status: int | None = None
    raw_text = ""
    try:
        with open_fn(request, timeout=max(1, int(timeout))) as response:
            http_status = int(getattr(response, "status", response.getcode()))
            raw_text = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        http_status = int(exc.code)
        raw_text = exc.read().decode("utf-8", errors="replace")
        return {
            "ok": False,
            "http_status": http_status,
            "error": f"注册接口返回 HTTP {http_status}: {raw_text[:400]}",
            "msg": "",
            "terminal": None,
            "devices": [],
            "raw_response": raw_text[:4000],
            "request_payload": body,
        }
    except Exception as exc:
        return {
            "ok": False,
            "http_status": http_status,
            "error": f"无法连接注册接口: {exc}",
            "msg": "",
            "terminal": None,
            "devices": [],
            "raw_response": raw_text[:4000],
            "request_payload": body,
        }

    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return {
            "ok": False,
            "http_status": http_status,
            "error": f"注册接口返回的不是合法 JSON: {raw_text[:300]}",
            "msg": "",
            "terminal": None,
            "devices": [],
            "raw_response": raw_text[:4000],
            "request_payload": body,
        }

    if not isinstance(parsed, dict):
        return {
            "ok": False,
            "http_status": http_status,
            "error": "注册接口返回格式异常",
            "msg": "",
            "terminal": None,
            "devices": [],
            "raw_response": raw_text[:4000],
            "request_payload": body,
        }

    code = str(parsed.get("code", "")).upper()
    success_flag = parsed.get("success")
    msg = str(parsed.get("msg", "") or "")
    ok = (200 <= (http_status or 0) < 300) and (
        success_flag is True or (success_flag is not False and code == "SUCCESS")
    )
    data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
    terminal = data.get("terminal") if isinstance(data.get("terminal"), dict) else None
    devices = data.get("devices") if isinstance(data.get("devices"), list) else []

    if not ok:
        error = msg or f"服务端返回失败 (code={code or 'unknown'})"
        return {
            "ok": False,
            "http_status": http_status,
            "error": error,
            "msg": msg,
            "terminal": terminal,
            "devices": devices,
            "raw_response": raw_text[:4000],
            "request_payload": body,
        }

    return {
        "ok": True,
        "http_status": http_status,
        "error": "",
        "msg": msg or "成功",
        "terminal": terminal,
        "devices": devices,
        "raw_response": raw_text[:4000],
        "request_payload": body,
        "registered_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
