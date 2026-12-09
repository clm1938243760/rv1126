from __future__ import annotations

import ctypes
import ctypes.util
import http.client
import io
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from PIL import Image

from .pinyin import HAN_RUN, to_pinyin

ZBAR_NONE = 0
ZBAR_QRCODE = 64
ZBAR_CFG_ENABLE = 0

COMPOUND_SURNAMES = (
    '欧阳', '司马', '上官', '诸葛', '东方', '皇甫', '尉迟', '公孙',
    '慕容', '夏侯', '长孙', '宇文', '司徒', '司空', '南宫', '百里',
    '独孤', '令狐', '轩辕', '端木', '钟离', '太史', '申屠', '公冶',
    '澹台', '宗政', '濮阳', '淳于', '单于', '公羊', '仲孙', '闾丘',
    '鲜于', '呼延', '拓跋', '段干', '东郭', '南门', '西门', '北郭',
    '赫连', '第五', '司寇', '巫马', '公西', '漆雕', '乐正', '壤驷',
    '公良', '夹谷', '宰父', '谷梁', '晋楚', '闫法', '汝鄢', '涂钦',
    '闻人', '夏候', '微生', '羊舌', '梁丘', '左丘', '东门', '商牟',
    '佘佴', '伯赏', '墨哈', '谯笪', '年爱', '阳佟', '言福', '万俟',
)

DEFAULT_API_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    'patient_name': ('patientName', 'name', 'patient_name'),
    'patient_id': ('patientId', 'patient_id', 'cardNo', 'cardno', 'visitCardNo'),
    'sex': ('sex', 'gender', 'patientSex'),
    'gender': ('sex', 'gender', 'patientSex'),
    'age': ('age', 'patientAge'),
    'age_unit': ('ageUnit', 'age_unit'),
    'birthday': ('birthday', 'birthDay', 'birthDate', 'birth_date'),
    'birth_date': ('birthday', 'birthDay', 'birthDate', 'birth_date'),
    'phone': ('phone', 'phoneNumber', 'telephone', 'mobile'),
    'telephone': ('phone', 'phoneNumber', 'telephone', 'mobile'),
    'id_card': ('idCard', 'idcard', 'idNumber', 'id_card'),
    'id_number': ('idCard', 'idcard', 'idNumber', 'id_card'),
    'his_exam_no': ('hisExamNo', 'applyNo', 'his_exam_no'),
    'apply_no': ('hisExamNo', 'applyNo', 'his_exam_no'),
    'report_no': ('reportNo', 'report_no'),
    'inpatient_no': ('inpatientNo', 'inpatient_no'),
    'outpatient_no': ('outpatientNo', 'outpatient_no'),
    'visit_card_no': ('visitCardNo', 'visit_card_no'),
    'ward': ('ward', 'wardName'),
    'bed_no': ('bedNo', 'bed_no'),
    'exam_item': ('examItemName', 'examItemNames', 'examItem'),
    'exam_item_name': ('examItemName', 'examItemNames', 'examItem'),
    'exam_item_code': ('examItemCode', 'exam_item_code'),
    'req_dept': ('reqDeptName', 'reqDeptCode'),
    'req_dept_name': ('reqDeptName', 'reqDeptCode'),
    'req_doc': ('reqDocName', 'reqDocCode'),
    'req_doc_name': ('reqDocName', 'reqDocCode'),
    'clinical_diagnosis': ('clinicalDiagnosisName', 'clinicalDiagnosis'),
    'patient_source': ('patientSource',),
    'visit_id': ('visitId', 'visit_id'),
    'height': ('height',),
    'weight': ('weight',),
}

COMMON_URL_ID_KEYS = (
    'patientId', 'patient_id', 'cardno', 'cardNo', 'reportNo', 'hisExamNo', 'id', 'n',
)

_ZBAR_LOCK = threading.Lock()
_ZBAR_LIB: Any = None
_HTTP_POOL_LOCK = threading.Lock()
_HTTP_CONN_POOL: dict[tuple[str, str, int, float], http.client.HTTPConnection] = {}


def _request_keepalive(
    method: str,
    url: str,
    body_bytes: bytes | None,
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, str]:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ''
    if scheme not in ('http', 'https') or not host:
        raise RuntimeError(f'qr_api_failed: invalid url {url}')
    port = parsed.port or (443 if scheme == 'https' else 80)
    path = parsed.path or '/'
    if parsed.query:
        path = f'{path}?{parsed.query}'
    req_headers = dict(headers)
    req_headers.setdefault('Connection', 'keep-alive')
    key = (scheme, host, port, round(timeout, 2))

    last_exc: Exception | None = None
    for attempt in range(2):
        conn = None
        with _HTTP_POOL_LOCK:
            conn = _HTTP_CONN_POOL.pop(key, None)
        try:
            if conn is None:
                if scheme == 'https':
                    conn = http.client.HTTPSConnection(
                        host, port, timeout=timeout, context=ssl.create_default_context()
                    )
                else:
                    conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.request(method, path, body=body_bytes, headers=req_headers)
            resp = conn.getresponse()
            status = resp.status
            raw_body = resp.read().decode('utf-8', 'replace')
            close_conn = resp.will_close or (resp.getheader('Connection') or '').lower() == 'close'
            if close_conn:
                conn.close()
            else:
                with _HTTP_POOL_LOCK:
                    old = _HTTP_CONN_POOL.get(key)
                    _HTTP_CONN_POOL[key] = conn
                    if old is not None and old is not conn:
                        try:
                            old.close()
                        except Exception:
                            pass
            return status, raw_body
        except (http.client.HTTPException, TimeoutError, OSError) as exc:
            last_exc = exc
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            if attempt == 0:
                continue
    raise RuntimeError(f'qr_api_failed: {last_exc}') from last_exc


def split_person_name(raw_name: str) -> tuple[str, str]:
    text = str(raw_name or '').strip()
    if not text:
        return '', ''
    parts = text.split()
    if len(parts) >= 2:
        return parts[0], ' '.join(parts[1:])
    surname_len = 2 if len(text) >= 3 and text.startswith(COMPOUND_SURNAMES) else 1
    return text[:surname_len], text[surname_len:]


def derive_field_value(value: str, operation: str) -> str:
    if operation == 'surname':
        return split_person_name(value)[0]
    if operation == 'given_name':
        return split_person_name(value)[1]
    if operation in ('year', 'month', 'day'):
        parts = re.fullmatch(r'(\d{4})\D+(\d{1,2})\D+(\d{1,2})\D*', value.strip())
        result = parts.group({'year': 1, 'month': 2, 'day': 3}[operation]) if parts else ''
        return result.zfill(2) if result and operation != 'year' else result
    if operation == 'uppercase':
        return value.upper()
    if operation == 'lowercase':
        return value.lower()
    return value


def _load_zbar():
    global _ZBAR_LIB
    with _ZBAR_LOCK:
        if _ZBAR_LIB is not None:
            return _ZBAR_LIB
        candidates = ['libzbar.so.0', 'libzbar.so']
        found = ctypes.util.find_library('zbar')
        if found and found not in candidates:
            candidates.append(found)
        last_error = None
        for name in candidates:
            try:
                lib = ctypes.CDLL(name)
                lib.zbar_image_scanner_create.argtypes = []
                lib.zbar_image_scanner_create.restype = ctypes.c_void_p
                lib.zbar_image_scanner_destroy.argtypes = [ctypes.c_void_p]
                lib.zbar_image_scanner_destroy.restype = None
                lib.zbar_image_scanner_set_config.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
                lib.zbar_image_scanner_set_config.restype = ctypes.c_int
                lib.zbar_scan_image.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                lib.zbar_scan_image.restype = ctypes.c_int
                lib.zbar_image_create.argtypes = []
                lib.zbar_image_create.restype = ctypes.c_void_p
                lib.zbar_image_destroy.argtypes = [ctypes.c_void_p]
                lib.zbar_image_destroy.restype = None
                lib.zbar_image_set_format.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
                lib.zbar_image_set_format.restype = None
                lib.zbar_image_set_size.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
                lib.zbar_image_set_size.restype = None
                lib.zbar_image_set_data.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
                lib.zbar_image_set_data.restype = None
                lib.zbar_image_first_symbol.argtypes = [ctypes.c_void_p]
                lib.zbar_image_first_symbol.restype = ctypes.c_void_p
                lib.zbar_symbol_next.argtypes = [ctypes.c_void_p]
                lib.zbar_symbol_next.restype = ctypes.c_void_p
                lib.zbar_symbol_get_type.argtypes = [ctypes.c_void_p]
                lib.zbar_symbol_get_type.restype = ctypes.c_int
                lib.zbar_get_symbol_name.argtypes = [ctypes.c_int]
                lib.zbar_get_symbol_name.restype = ctypes.c_char_p
                lib.zbar_symbol_get_data_length.argtypes = [ctypes.c_void_p]
                lib.zbar_symbol_get_data_length.restype = ctypes.c_uint
                lib.zbar_symbol_get_data.argtypes = [ctypes.c_void_p]
                lib.zbar_symbol_get_data.restype = ctypes.c_void_p
                lib.zbar_symbol_get_loc_size.argtypes = [ctypes.c_void_p]
                lib.zbar_symbol_get_loc_size.restype = ctypes.c_uint
                lib.zbar_symbol_get_loc_x.argtypes = [ctypes.c_void_p, ctypes.c_uint]
                lib.zbar_symbol_get_loc_x.restype = ctypes.c_int
                lib.zbar_symbol_get_loc_y.argtypes = [ctypes.c_void_p, ctypes.c_uint]
                lib.zbar_symbol_get_loc_y.restype = ctypes.c_int
                _ZBAR_LIB = lib
                return lib
            except OSError as exc:
                last_error = exc
        raise RuntimeError(f'qr_decoder_unavailable: {last_error}')


def _normalize_polygon(points: list[tuple[int, int]], scale_x: float, scale_y: float) -> list[list[int]]:
    if not points:
        return []
    scaled = [[round(x * scale_x), round(y * scale_y)] for x, y in points]
    if len(scaled) == 4:
        return scaled
    xs = [pt[0] for pt in scaled]
    ys = [pt[1] for pt in scaled]
    return [
        [min(xs), min(ys)],
        [max(xs), min(ys)],
        [max(xs), max(ys)],
        [min(xs), max(ys)],
    ]


def decode_codes_from_jpeg(jpeg_bytes: bytes, *, include_barcodes: bool = False) -> list[dict[str, Any]]:
    lib = _load_zbar()
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        orig_w, orig_h = img.size
        if max(orig_w, orig_h) > 1920:
            img.draft('L', (1920, 1080))
        gray = img.convert('L')
        if max(gray.size) > 2048:
            gray.thumbnail((1920, 1920))
        width, height = gray.size
        raw = gray.tobytes()

    scale_x = orig_w / float(width) if width else 1.0
    scale_y = orig_h / float(height) if height else 1.0

    scanner = lib.zbar_image_scanner_create()
    zimg = lib.zbar_image_create()
    try:
        if include_barcodes:
            lib.zbar_image_scanner_set_config(scanner, ZBAR_NONE, ZBAR_CFG_ENABLE, 1)
        else:
            lib.zbar_image_scanner_set_config(scanner, ZBAR_NONE, ZBAR_CFG_ENABLE, 0)
            lib.zbar_image_scanner_set_config(scanner, ZBAR_QRCODE, ZBAR_CFG_ENABLE, 1)
        fourcc = int.from_bytes(b'Y800', 'little')
        lib.zbar_image_set_format(zimg, ctypes.c_ulong(fourcc))
        lib.zbar_image_set_size(zimg, ctypes.c_uint(width), ctypes.c_uint(height))
        buf = ctypes.create_string_buffer(raw, len(raw))
        lib.zbar_image_set_data(
            zimg,
            ctypes.cast(buf, ctypes.c_void_p),
            ctypes.c_ulong(len(raw)),
            ctypes.c_void_p(0),
        )
        lib.zbar_scan_image(scanner, zimg)
        results: list[dict[str, Any]] = []
        sym = lib.zbar_image_first_symbol(zimg)
        while sym:
            sym_type = lib.zbar_get_symbol_name(lib.zbar_symbol_get_type(sym)).decode('ascii', 'replace')
            length = int(lib.zbar_symbol_get_data_length(sym))
            data_ptr = lib.zbar_symbol_get_data(sym)
            text = ctypes.string_at(data_ptr, length).decode('utf-8', 'replace').replace('\x00', '').strip()
            loc_size = int(lib.zbar_symbol_get_loc_size(sym))
            pts = [(int(lib.zbar_symbol_get_loc_x(sym, i)), int(lib.zbar_symbol_get_loc_y(sym, i))) for i in range(loc_size)]
            if text:
                results.append({
                    'type': sym_type,
                    'text': text,
                    'polygon': _normalize_polygon(pts, scale_x, scale_y),
                })
            sym = lib.zbar_symbol_next(sym)
        return results
    finally:
        lib.zbar_image_destroy(zimg)
        lib.zbar_image_scanner_destroy(scanner)


def _extract_url_param(text: str, param_name: str) -> str:
    parsed = urllib.parse.urlsplit(text)
    query_str = parsed.query if parsed.query else (text if '=' in text else '')
    if not query_str:
        return ''
    params = urllib.parse.parse_qs(query_str, keep_blank_values=False)
    if param_name in params and params[param_name]:
        return str(params[param_name][0]).strip()
    lower_target = param_name.lower()
    for key, values in params.items():
        if key.lower() == lower_target and values:
            return str(values[0]).strip()
    return ''


def extract_candidates(codes: list[dict[str, Any]], qr_config: dict[str, Any]) -> list[dict[str, Any]]:
    url_param = str(qr_config.get('url_param') or '').strip()
    code_regex = str(qr_config.get('code_regex') or '').strip()
    compiled = re.compile(code_regex) if code_regex else None

    primary: list[dict[str, Any]] = []
    secondary: list[dict[str, Any]] = []

    def push(bucket: list[dict[str, Any]], value: str, item: dict[str, Any]) -> None:
        cleaned = value.strip()
        if not cleaned:
            return
        bucket.append({
            'value': cleaned,
            'raw': item.get('text', ''),
            'type': item.get('type', ''),
            'polygon': item.get('polygon') or [],
        })

    for item in codes:
        raw_text = str(item.get('text') or '').strip()
        if not raw_text:
            continue
        if url_param or compiled is not None:
            candidate = raw_text
            if url_param:
                candidate = _extract_url_param(candidate, url_param)
                if not candidate:
                    continue
            if compiled is not None:
                match = compiled.search(candidate)
                if not match:
                    continue
                candidate = match.group(1) if match.lastindex else match.group(0)
            push(primary, candidate, item)
            continue

        is_url = raw_text.lower().startswith(('http://', 'https://'))
        if not is_url:
            push(primary, raw_text, item)
        else:
            param_hint = str(qr_config.get('param_name') or '').strip()
            keys = ([param_hint] if param_hint else []) + list(COMMON_URL_ID_KEYS)
            extracted = ''
            for key in keys:
                extracted = _extract_url_param(raw_text, key)
                if extracted:
                    break
            if extracted:
                push(secondary, extracted, item)
            push(secondary, raw_text, item)

    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in primary + secondary:
        if candidate['value'] in seen:
            continue
        seen.add(candidate['value'])
        ordered.append(candidate)
    return ordered


def resolve_query_endpoint(qr_config: dict[str, Any], upload_endpoint: str = '') -> str:
    explicit = str(qr_config.get('endpoint') or '').strip()
    if explicit:
        return explicit
    base = str(upload_endpoint or '').strip()
    if not base:
        raise ValueError('qr_api_not_configured')
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('qr_api_not_configured')
    return f'{parsed.scheme}://{parsed.netloc}/api/client/getMaster'


def _extract_record_from_response(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    if 'code' in payload or 'success' in payload:
        code = str(payload.get('code') or '').upper()
        success = payload.get('success')
        if success is False or (code and code not in ('SUCCESS', '200', '0')):
            return None
        data = payload.get('data')
    elif 'data' in payload:
        data = payload.get('data')
    else:
        data = payload

    if isinstance(data, dict):
        return data if data else None
    if isinstance(data, list):
        dicts = [item for item in data if isinstance(item, dict)]
        if not dicts:
            return None
        return dicts[0]
    return None


def query_api_for_code(
    code_value: str,
    qr_config: dict[str, Any],
    *,
    upload_endpoint: str = '',
    default_hospital_code: str = '',
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    endpoint = resolve_query_endpoint(qr_config, upload_endpoint)
    method = str(qr_config.get('method') or 'GET').upper()
    raw_param = str(qr_config.get('param_name') or 'patientId')
    param_names = [part.strip() for part in raw_param.split(',') if part.strip()] or ['patientId']
    item_param_name = str(qr_config.get('item_param_name') or 'itemCodes').strip() or 'itemCodes'
    item_codes = str(qr_config.get('item_codes') or '').strip()
    hospital_code = str(qr_config.get('hospital_code') or default_hospital_code or '').strip()
    timeout = float(qr_config.get('timeout_seconds', 5.0))

    headers = {'Content-Type': 'application/json;charset=UTF-8', 'Accept': 'application/json'}
    if hospital_code:
        headers['hospitalCode'] = hospital_code

    started = time.monotonic()
    last_meta: dict[str, Any] = {}
    for current_param in param_names:
        params: dict[str, Any] = {current_param: code_value}
        if item_codes:
            params[item_param_name] = item_codes

        body_bytes: bytes | None = None
        url = endpoint
        if method == 'GET':
            sep = '&' if '?' in url else '?'
            url = url + sep + urllib.parse.urlencode(params)
        else:
            body_bytes = json.dumps(params, ensure_ascii=False).encode('utf-8')

        try:
            http_status, raw_body = _request_keepalive(method, url, body_bytes, headers, timeout)
        except RuntimeError:
            raise
        if http_status >= 400:
            raise RuntimeError(f'qr_api_failed: HTTP {http_status}')

        try:
            parsed = json.loads(raw_body)
        except ValueError as exc:
            raise RuntimeError('qr_api_failed: invalid JSON response') from exc

        record = _extract_record_from_response(parsed)
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        last_meta = {
            'url': url,
            'method': method,
            'param_name': current_param,
            'http_status': http_status,
            'code': code_value,
            'query_ms': elapsed_ms,
        }
        if record is not None:
            return record, last_meta
    return None, last_meta


def _snake_to_camel(key: str) -> str:
    parts = key.split('_')
    return parts[0] + ''.join(p[:1].upper() + p[1:] for p in parts[1:])


def _lookup_path(record: dict[str, Any], path: str) -> Any:
    current: Any = record
    for segment in path.split('.'):
        if not isinstance(current, dict):
            return None
        if segment in current:
            current = current[segment]
            continue
        lower = segment.lower()
        matched = None
        for key, value in current.items():
            if str(key).lower() == lower:
                matched = value
                break
        if matched is None:
            return None
        current = matched
    return current


def _stringify_value(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value).strip()


def map_record_to_fields(
    record: dict[str, Any],
    profile: dict[str, Any],
    qr_config: dict[str, Any],
    *,
    scanned_code: str = '',
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    explicit_mapping = qr_config.get('field_mapping') if isinstance(qr_config.get('field_mapping'), dict) else {}
    fields: dict[str, dict[str, Any]] = {}
    missing: list[str] = []

    for spec in profile.get('fields', []):
        if not spec.get('enabled', True):
            continue
        key = spec['field_key']
        raw_val: Any = None
        matched_source = ''

        mapped_path = str(spec.get('api_path') or explicit_mapping.get(key) or '').strip()
        if mapped_path:
            if mapped_path == '$qr_code':
                raw_val = scanned_code
                matched_source = '$qr_code'
            else:
                raw_val = _lookup_path(record, mapped_path)
                matched_source = mapped_path
        elif key == 'qr_code':
            raw_val = scanned_code
            matched_source = '$qr_code'
        else:
            candidates = list(DEFAULT_API_FIELD_ALIASES.get(key, ()))
            camel = _snake_to_camel(key)
            for fallback in (key, camel):
                if fallback not in candidates:
                    candidates.append(fallback)
            for candidate in candidates:
                found = _lookup_path(record, candidate)
                if _stringify_value(found):
                    raw_val = found
                    matched_source = candidate
                    break

        text = _stringify_value(raw_val)
        if text:
            fields[key] = {
                'value': text,
                'probability': 1.0,
                'relation': f'qr_api:{matched_source}' if matched_source else 'qr_api',
            }
        elif spec.get('required', False):
            missing.append(key)

    for item in profile.get('derived_fields', []):
        if not item.get('enabled', True):
            continue
        source_key = item.get('source', '')
        source_field = fields.get(source_key)
        if not source_field:
            if item.get('required', False):
                missing.append(item['field_key'])
            continue
        derived = derive_field_value(str(source_field.get('value') or ''), str(item.get('operation') or 'copy'))
        if derived:
            fields[item['field_key']] = {
                'value': derived,
                'probability': 1.0,
                'relation': 'derived_from_' + source_key,
            }
        elif item.get('required', False):
            missing.append(item['field_key'])

    return fields, missing


def _pinyin_variants(text: str) -> tuple[bool, str, str]:
    if not text or not HAN_RUN.search(text):
        return False, text, text
    return True, to_pinyin(text, 'joined'), to_pinyin(text, 'syllables')


def flatten_record_fields(record: dict[str, Any] | None, *, max_depth: int = 4) -> list[dict[str, Any]]:
    if not isinstance(record, dict):
        return []
    entries: list[dict[str, Any]] = []

    def walk(node: Any, prefix: str, depth: int) -> None:
        if depth > max_depth or not isinstance(node, dict):
            return
        for key, value in node.items():
            name = str(key).strip()
            if not name:
                continue
            path = f'{prefix}.{name}' if prefix else name
            if isinstance(value, dict):
                walk(value, path, depth + 1)
            elif isinstance(value, list):
                if value and all(not isinstance(item, (dict, list)) for item in value):
                    text = ','.join(_stringify_value(item) for item in value if _stringify_value(item))
                    has_cn, joined, syllables = _pinyin_variants(text)
                    entries.append({
                        'path': path,
                        'value': text,
                        'has_chinese': has_cn,
                        'pinyin_joined': joined,
                        'pinyin_syllables': syllables,
                    })
            else:
                text = _stringify_value(value)
                has_cn, joined, syllables = _pinyin_variants(text)
                entries.append({
                    'path': path,
                    'value': text,
                    'has_chinese': has_cn,
                    'pinyin_joined': joined,
                    'pinyin_syllables': syllables,
                })

    walk(record, '', 0)
    entries.sort(key=lambda item: (0 if item['value'] else 1, item['path'].lower()))
    return entries


def build_field_previews(fields: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    previews: dict[str, dict[str, Any]] = {}
    for key, item in (fields or {}).items():
        text = _stringify_value(item.get('value') if isinstance(item, dict) else '')
        has_cn, joined, syllables = _pinyin_variants(text)
        previews[key] = {
            'value': text,
            'has_chinese': has_cn,
            'pinyin_joined': joined,
            'pinyin_syllables': syllables,
        }
    return previews


def query_code_for_test(
    code_value: str,
    profile: dict[str, Any],
    qr_config: dict[str, Any],
    *,
    upload_endpoint: str = '',
    default_hospital_code: str = '',
    querier=query_api_for_code,
    param_name_override: str = '',
) -> dict[str, Any]:
    cleaned = str(code_value or '').strip()
    if not cleaned:
        raise ValueError('请输入要测试查询的 ID 或码值')
    effective_qr_config = dict(qr_config)
    if str(param_name_override or '').strip():
        effective_qr_config['param_name'] = str(param_name_override).strip()
    started = time.monotonic()
    try:
        record, meta = querier(
            cleaned,
            effective_qr_config,
            upload_endpoint=upload_endpoint,
            default_hospital_code=default_hospital_code,
        )
    except ValueError as exc:
        return {
            'status': 'error',
            'engine': 'manual_query',
            'reason': str(exc),
            'error': str(exc),
            'codes': [],
            'candidates': [{'value': cleaned, 'polygon': []}],
            'matched_code': cleaned,
            'polygon': [],
            'fields': {},
            'field_previews': {},
            'missing_fields': [],
            'record': None,
            'record_fields': [],
            'meta': {},
            'timings': {'total_ms': round((time.monotonic() - started) * 1000.0, 2)},
        }
    except RuntimeError as exc:
        return {
            'status': 'error',
            'engine': 'manual_query',
            'reason': 'qr_api_failed',
            'error': str(exc),
            'codes': [],
            'candidates': [{'value': cleaned, 'polygon': []}],
            'matched_code': cleaned,
            'polygon': [],
            'fields': {},
            'field_previews': {},
            'missing_fields': [],
            'record': None,
            'record_fields': [],
            'meta': {},
            'timings': {'total_ms': round((time.monotonic() - started) * 1000.0, 2)},
        }

    total_ms = round((time.monotonic() - started) * 1000.0, 2)
    query_ms = float(meta.get('query_ms', total_ms))
    if record is None:
        return {
            'status': 'not_found',
            'engine': 'manual_query',
            'reason': 'qr_patient_not_found',
            'error': '',
            'codes': [],
            'candidates': [{'value': cleaned, 'polygon': []}],
            'matched_code': cleaned,
            'polygon': [],
            'fields': {},
            'field_previews': {},
            'missing_fields': [],
            'record': None,
            'record_fields': [],
            'meta': meta,
            'timings': {'query_ms': query_ms, 'total_ms': total_ms},
        }

    fields, missing = map_record_to_fields(record, profile, qr_config, scanned_code=cleaned)
    return {
        'status': 'accepted' if fields and not missing else 'review_required',
        'engine': 'manual_query',
        'reason': '' if fields and not missing else 'field_validation_failed',
        'codes': [],
        'candidates': [{'value': cleaned, 'polygon': []}],
        'matched_code': cleaned,
        'polygon': [],
        'fields': fields,
        'field_previews': build_field_previews(fields),
        'missing_fields': missing,
        'record': record,
        'record_fields': flatten_record_fields(record),
        'meta': meta,
        'timings': {'query_ms': query_ms, 'total_ms': total_ms},
    }


def scan_and_query_codes(
    codes: list[dict[str, Any]],
    profile: dict[str, Any],
    qr_config: dict[str, Any],
    *,
    upload_endpoint: str = '',
    default_hospital_code: str = '',
    querier=query_api_for_code,
    engine: str = 'rknn_zxing',
    scan_timings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    base_timings = dict(scan_timings or {})
    decode_ms = float(base_timings.get('decode_ms', 0.0))
    scan_total_ms = float(base_timings.get('total_ms', decode_ms))
    candidates = extract_candidates(codes, qr_config)
    if not candidates:
        return {
            'status': 'no_code',
            'engine': engine,
            'codes': codes,
            'candidates': [],
            'matched_code': '',
            'polygon': [],
            'fields': {},
            'field_previews': {},
            'missing_fields': [],
            'record': None,
            'record_fields': [],
            'meta': {},
            'timings': {**base_timings, 'decode_ms': decode_ms, 'total_ms': round(scan_total_ms, 2)},
        }

    last_error = ''
    last_meta: dict[str, Any] = {}
    for candidate in candidates[:5]:
        try:
            record, meta = querier(
                candidate['value'],
                qr_config,
                upload_endpoint=upload_endpoint,
                default_hospital_code=default_hospital_code,
            )
            last_meta = meta
        except ValueError as exc:
            return {
                'status': 'error',
                'engine': engine,
                'reason': str(exc),
                'codes': codes,
                'candidates': candidates,
                'matched_code': candidate['value'],
                'polygon': candidate['polygon'],
                'fields': {},
                'field_previews': {},
                'missing_fields': [],
                'record': None,
                'record_fields': [],
                'meta': {},
                'timings': {
                    **base_timings,
                    'decode_ms': decode_ms,
                    'total_ms': round(scan_total_ms + (time.monotonic() - started) * 1000.0, 2),
                },
            }
        except RuntimeError as exc:
            last_error = str(exc)
            continue

        if record is not None:
            fields, missing = map_record_to_fields(record, profile, qr_config, scanned_code=candidate['value'])
            query_ms = float(meta.get('query_ms', 0.0))
            total_ms = round(scan_total_ms + (time.monotonic() - started) * 1000.0, 2)
            return {
                'status': 'accepted' if fields and not missing else 'review_required',
                'engine': engine,
                'reason': '' if fields and not missing else 'field_validation_failed',
                'codes': codes,
                'candidates': candidates,
                'matched_code': candidate['value'],
                'polygon': candidate['polygon'],
                'fields': fields,
                'field_previews': build_field_previews(fields),
                'missing_fields': missing,
                'record': record,
                'record_fields': flatten_record_fields(record),
                'meta': meta,
                'timings': {
                    **base_timings,
                    'decode_ms': decode_ms,
                    'query_ms': query_ms,
                    'total_ms': total_ms,
                },
            }

    total_ms = round(scan_total_ms + (time.monotonic() - started) * 1000.0, 2)
    return {
        'status': 'error' if last_error else 'not_found',
        'engine': engine,
        'reason': 'qr_api_failed' if last_error else 'qr_patient_not_found',
        'error': last_error,
        'codes': codes,
        'candidates': candidates,
        'matched_code': candidates[0]['value'],
        'polygon': candidates[0]['polygon'],
        'fields': {},
        'field_previews': {},
        'missing_fields': [],
        'record': None,
        'record_fields': [],
        'meta': last_meta,
        'timings': {**base_timings, 'decode_ms': decode_ms, 'total_ms': total_ms},
    }


def scan_and_query_jpeg(
    jpeg_bytes: bytes,
    profile: dict[str, Any],
    qr_config: dict[str, Any],
    *,
    upload_endpoint: str = '',
    default_hospital_code: str = '',
    decoder=decode_codes_from_jpeg,
    querier=query_api_for_code,
) -> dict[str, Any]:
    t_dec0 = time.monotonic()
    codes = decoder(jpeg_bytes, include_barcodes=bool(qr_config.get('include_barcodes', False)))
    decode_ms = round((time.monotonic() - t_dec0) * 1000.0, 2)
    return scan_and_query_codes(
        codes,
        profile,
        qr_config,
        upload_endpoint=upload_endpoint,
        default_hospital_code=default_hospital_code,
        querier=querier,
        engine='zbar_fallback',
        scan_timings={'decode_ms': decode_ms, 'total_ms': decode_ms},
    )
