from __future__ import annotations

import copy
import json
import math
import os
import re
from pathlib import Path

from ..config import atomic_write_text

CONFIG_PATH = Path(os.environ.get('INTAKE_CONFIG', '/etc/gadget-msc-printer/recognition.json'))
RUN = Path(os.environ.get('INTAKE_RUN', '/run/rv1126b-gateway'))
KEY = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,63}$')
BUSY = {'recognizing', 'waiting_entry', 'entering'}
SOURCE_MODES = ('ocr', 'qr_api', 'hid_scanner')
QR_QUERY_SOURCE_MODES = ('qr_api', 'hid_scanner')


def is_qr_query_mode(source_mode: str | None) -> bool:
    return str(source_mode or 'ocr') in QR_QUERY_SOURCE_MODES
DEFAULT_NAME_SPLIT_FIELDS = (
    {'field_key': 'patient_surname', 'label': '姓', 'source': 'patient_name',
     'operation': 'surname', 'enabled': True, 'required': False},
    {'field_key': 'patient_given_name', 'label': '名', 'source': 'patient_name',
     'operation': 'given_name', 'enabled': True, 'required': False},
)


def ensure_name_split_fields(payload):
    if not isinstance(payload, dict):
        return payload
    targets = list(payload.get('profiles', []))
    if isinstance(payload.get('qr_profile'), dict):
        targets.append(payload['qr_profile'])
    for profile in targets:
        if not isinstance(profile, dict):
            continue
        fields = profile.get('fields', [])
        if not any(isinstance(f, dict) and f.get('field_key') == 'patient_name' and f.get('enabled', True) for f in fields):
            continue
        derived = profile.setdefault('derived_fields', [])
        if not isinstance(derived, list):
            continue
        existing_keys = {
            item.get('field_key')
            for item in [*fields, *derived]
            if isinstance(item, dict) and item.get('field_key')
        }
        existing_ops = {
            (item.get('source'), item.get('operation'))
            for item in derived
            if isinstance(item, dict)
        }
        for spec in DEFAULT_NAME_SPLIT_FIELDS:
            if spec['field_key'] in existing_keys:
                continue
            if (spec['source'], spec['operation']) in existing_ops:
                continue
            derived.append(copy.deepcopy(spec))
            existing_keys.add(spec['field_key'])
    return payload


def defaults():
    return {
        'version': 2, 'schema_revision': 1, 'enabled': True, 'report_enabled': True, 'mode': 'auto',
        'source_mode': 'ocr',
        'removal_seconds': 0.3, 'preview_enabled': True, 'preview_rotation': 90, 'display_rotation': 270,
        'active_profile': 'default',
        'qr_api': {
            'endpoint': '',
            'method': 'GET',
            'param_name': 'patientId',
            'item_param_name': 'itemCodes',
            'item_codes': '',
            'hospital_code': '',
            'timeout_seconds': 5.0,
            'include_barcodes': False,
            'url_param': '',
            'code_regex': '',
            'field_mapping': {},
        },
        'qr_profile': {
            'id': 'qr',
            'name': '扫码查单',
            'fields': [
                {'field_key': 'patient_name', 'label': '姓名', 'api_path': 'patientName',
                 'enabled': True, 'required': True},
                {'field_key': 'patient_id', 'label': '患者 ID', 'api_path': 'patientId',
                 'enabled': True, 'required': True},
                {'field_key': 'sex', 'label': '性别', 'api_path': 'sex',
                 'enabled': True, 'required': False},
            ],
            'derived_fields': [copy.deepcopy(item) for item in DEFAULT_NAME_SPLIT_FIELDS],
            'actions': [],
        },
        'screen_guard': {
            'enabled': False,
            'device': 'auto',
            'mode': 'fullscreen',
            'match_threshold': 0.82,
            'search_margin_px': 20,
            'window_verify_margin_px': 8,
            'capture_width': 1920,
            'capture_height': 1080,
            'template_id': '',
            'template_width': 1920,
            'template_height': 1080,
            'template_updated_at': 0,
            'anchors': [],
        },
        'hid_scanner': {
            'device': 'auto',
        },
        'hid': {'screen_width': 1920, 'screen_height': 1080, 'action_delay_ms': 150,
                'start_delay_ms': 300, 'non_ascii_mode': 'alt_numpad_hex'},
        'profiles': [{
            'id': 'default', 'name': '默认申请单', 'ocr_rotation': 90,
            'region': {'left': 0.0, 'top': 0.0, 'right': 1.0, 'bottom': 1.0},
            'document_long_side': 3200,
            'fields': [
                {'field_key': 'patient_name', 'label': '姓名', 'label_aliases': ['姓名', '患者姓名'],
                 'enabled': True, 'required': True, 'position': 'right_then_below',
                 'char_type': 'any', 'fixed_length': 0, 'min_ocr_score': 0.65},
                {'field_key': 'patient_id', 'label': '患者 ID', 'label_aliases': ['患者ID', '患者编号', '卡号'],
                 'enabled': True, 'required': True, 'position': 'right_then_below',
                 'char_type': 'alnum', 'fixed_length': 0, 'min_ocr_score': 0.65},
            ],
            'derived_fields': [copy.deepcopy(item) for item in DEFAULT_NAME_SPLIT_FIELDS],
            'actions': [],
        }],
    }


def number(value, name, low, high, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{name}必须为有效数字')
    if not low <= value <= high or integer and not isinstance(value, int):
        raise ValueError(f'{name}超出范围 {low}–{high}')


def validate_action(action, fields, hid, depth=0):
    if not isinstance(action, dict) or depth > 4:
        raise ValueError('录入动作或条件嵌套无效')
    kind = action.get('type')
    if kind not in {'click', 'double_click', 'input_field', 'key', 'hotkey', 'wait', 'condition', 'gender_branch'}:
        raise ValueError('不支持的录入动作')
    if kind in {'input_field', 'condition', 'gender_branch'} and action.get('field') not in fields:
        raise ValueError('动作引用了不存在或已停用的字段')
    if kind in {'click', 'double_click', 'input_field'}:
        number(action.get('x', 0), 'X', 0, hid['screen_width'] - 1, True)
        number(action.get('y', 0), 'Y', 0, hid['screen_height'] - 1, True)
    if kind == 'input_field':
        if type(action.get('convert_to_pinyin', False)) is not bool:
            raise ValueError('转拼音开关必须为布尔值')
        if action.get('pinyin_spacing', 'joined') not in ('joined', 'syllables'):
            raise ValueError('拼音空格规则无效')
    if kind == 'condition':
        if not isinstance(action.get('equals', ''), str): raise ValueError('条件取值必须为文字')
        validate_action(action.get('action'), fields, hid, depth + 1)
    if kind == 'gender_branch':
        if depth > 0:
            raise ValueError('性别分支不支持嵌套')
        for branch_key in ('male_actions', 'female_actions'):
            branch = action.get(branch_key, [])
            if not isinstance(branch, list) or len(branch) > 20:
                raise ValueError('性别分支流程步骤无效')
            for sub in branch:
                if isinstance(sub, dict) and sub.get('type') == 'gender_branch':
                    raise ValueError('性别分支不支持嵌套')
                validate_action(sub, fields, hid, depth + 1)
    if kind in {'key', 'hotkey'}:
        from ..hid_runtime.hid_output import KEY as CHAR_KEYS, NAMED_KEY, MODIFIER
        key = str(action.get('key', '')).lower()
        if key not in CHAR_KEYS and key not in NAMED_KEY: raise ValueError('按键名称无效')
        modifiers = action.get('modifiers', [])
        if not isinstance(modifiers, list) or any(m not in MODIFIER for m in modifiers):
            raise ValueError('组合键无效')
        # Enter is available as an explicitly configured navigation key; no save/submit action is added.
    for name in ('delay_after_ms', 'milliseconds', 'duration_ms', 'interval_ms'):
        if name in action: number(action[name], name, 0, 60000, True)


def validate(payload):
    if not isinstance(payload, dict): raise ValueError('配置必须为对象')
    value = copy.deepcopy(payload)
    has_explicit_qr_profile = 'qr_profile' in value
    allowed = set(defaults())
    if set(value) - allowed: raise ValueError('存在未知配置项')
    for key, fallback in defaults().items():
        if key == 'qr_profile' and not has_explicit_qr_profile:
            continue
        value.setdefault(key, copy.deepcopy(fallback))
    if type(value['version']) is not int or value['version'] not in (1, 2):
        raise ValueError('配置版本无效')
    number(value['schema_revision'], '规则版本', 1, 1000000000, True)
    if value['version'] == 1:
        if value['display_rotation'] in (0, 180):
            value['display_rotation'] = (value['display_rotation'] + 90) % 360
        value['version'] = 2
    for key in ('enabled', 'report_enabled', 'preview_enabled'):
        if type(value[key]) is not bool: raise ValueError('业务开关必须为布尔值')
    if value['mode'] not in ('auto', 'manual'): raise ValueError('识别模式无效')
    if value['source_mode'] not in SOURCE_MODES: raise ValueError('信息获取方式无效')
    number(value['removal_seconds'], '移除确认时间', 0.1, 5)
    for key in ('preview_rotation', 'display_rotation'):
        if type(value[key]) is not int or value[key] not in (0, 90, 180, 270): raise ValueError('旋转角度无效')
    qr_api = value['qr_api']
    if not isinstance(qr_api, dict): raise ValueError('扫码查询配置无效')
    default_qr = defaults()['qr_api']
    if set(qr_api) - set(default_qr): raise ValueError('扫码查询存在未知配置项')
    for key, fallback in default_qr.items():
        qr_api.setdefault(key, copy.deepcopy(fallback))
    for key in ('endpoint', 'param_name', 'item_param_name', 'item_codes', 'hospital_code', 'url_param', 'code_regex'):
        if not isinstance(qr_api[key], str) or len(qr_api[key]) > 512:
            raise ValueError('扫码查询文本配置无效')
        qr_api[key] = qr_api[key].strip()
    if qr_api['endpoint'] and not re.match(r'^https?://\S+$', qr_api['endpoint']):
        raise ValueError('扫码查询接口地址必须以 http:// 或 https:// 开头')
    if not qr_api['param_name']:
        qr_api['param_name'] = 'patientId'
    if not qr_api['item_param_name']:
        qr_api['item_param_name'] = 'itemCodes'
    qr_api['method'] = str(qr_api['method'] or 'GET').upper()
    if qr_api['method'] not in ('GET', 'POST'):
        raise ValueError('扫码查询请求方式仅支持 GET 或 POST')
    number(qr_api['timeout_seconds'], '扫码查询超时时间', 1, 30)
    if type(qr_api['include_barcodes']) is not bool:
        raise ValueError('条形码开关必须为布尔值')
    if qr_api['code_regex']:
        try: re.compile(qr_api['code_regex'])
        except re.error: raise ValueError('码值提取正则表达式无效')
    mapping = qr_api['field_mapping']
    if not isinstance(mapping, dict) or len(mapping) > 100:
        raise ValueError('扫码字段映射配置无效')
    normalized_mapping = {}
    for map_key, map_val in mapping.items():
        if not isinstance(map_key, str) or not KEY.fullmatch(map_key):
            raise ValueError('扫码字段映射标识无效')
        if not isinstance(map_val, str) or len(map_val.strip()) > 128:
            raise ValueError('扫码接口字段路径无效')
        if map_val.strip():
            normalized_mapping[map_key] = map_val.strip()
    qr_api['field_mapping'] = normalized_mapping
    hid = value['hid']
    if not isinstance(hid, dict): raise ValueError('HID 配置无效')
    for key, fallback in defaults()['hid'].items(): hid.setdefault(key, fallback)
    for key in ('screen_width', 'screen_height'): number(hid[key], key, 1, 16384, True)
    for key in ('action_delay_ms', 'start_delay_ms'): number(hid[key], key, 0, 10000, True)
    if hid['non_ascii_mode'] not in ('alt_numpad_hex',): raise ValueError('文字输入方式无效')
    profiles = value['profiles']
    if not isinstance(profiles, list) or not 1 <= len(profiles) <= 50: raise ValueError('需要 1–50 套配置')
    ids = set()
    for profile in profiles:
        if not isinstance(profile, dict) or not KEY.fullmatch(str(profile.get('id', ''))): raise ValueError('配置标识无效')
        if profile['id'] in ids: raise ValueError('配置标识重复')
        ids.add(profile['id'])
        if not isinstance(profile.get('name'), str) or not 1 <= len(profile['name'].strip()) <= 80: raise ValueError('配置名称无效')
        if type(profile.get('ocr_rotation')) is not int or profile['ocr_rotation'] not in (0, 90, 180, 270): raise ValueError('OCR 旋转角度无效')
        number(profile.get('document_long_side'), '纸张长边', 256, 8192, True)
        roi = profile.get('region')
        if not isinstance(roi, dict): raise ValueError('相对识别区域无效')
        for key in ('left', 'top', 'right', 'bottom'): number(roi.get(key), key, 0, 1)
        if roi['left'] >= roi['right'] or roi['top'] >= roi['bottom']: raise ValueError('识别区域大小必须为正')
        fields = profile.get('fields')
        if not isinstance(fields, list) or not 1 <= len(fields) <= 100: raise ValueError('需要 1–100 个字段')
        keys, enabled = set(), set()
        for field in fields:
            if not isinstance(field, dict) or not KEY.fullmatch(str(field.get('field_key', ''))): raise ValueError('字段标识无效')
            key = field['field_key']
            if key in keys: raise ValueError('字段标识重复')
            keys.add(key)
            if not isinstance(field.get('label'), str) or not 1 <= len(field['label']) <= 80: raise ValueError('字段名称无效')
            for flag, fallback in (('enabled', True), ('required', False)):
                field.setdefault(flag, fallback)
                if type(field[flag]) is not bool: raise ValueError('字段开关无效')
            if field['enabled']: enabled.add(key)
            aliases = field.get('label_aliases', [])
            if not isinstance(aliases, list) or len(aliases) > 30 or any(not isinstance(a, str) or len(a) > 80 for a in aliases): raise ValueError('标签关键词无效')
            if field.get('position', 'right_then_below') not in ('right', 'below', 'right_then_below', 'fixed_roi'): raise ValueError('取值位置无效')
            if field.get('char_type', 'any') not in ('any', 'digits', 'alnum', 'chinese'): raise ValueError('字符类型无效')
            number(field.get('fixed_length', 0), '字段长度', 0, 256, True)
            number(field.get('min_length', 0), '最短长度', 0, 4096, True)
            number(field.get('max_length', 4096), '最长长度', 1, 4096, True)
            if field.get('min_length', 0) > field.get('max_length', 4096):
                raise ValueError('最短长度不能大于最长长度')
            number(field.get('min_ocr_score', .65), '置信度', 0, 1)
            number(field.get('max_distance', .25), '取值距离', 0, 1000)
            try: re.compile(field.get('regex', ''))
            except (TypeError, re.error): raise ValueError('字段正则表达式无效')
            if field.get('position') == 'fixed_roi':
                region = field.get('roi')
                if not isinstance(region, list) or len(region) != 4: raise ValueError('字段相对区域需要四个坐标')
                for coordinate in region: number(coordinate, '字段区域', 0, 1)
                if region[0] >= region[2] or region[1] >= region[3]: raise ValueError('字段区域大小无效')
        if not enabled: raise ValueError('至少启用一个字段')
        derived = profile.setdefault('derived_fields', [])
        if not isinstance(derived, list) or len(derived) > 100: raise ValueError('派生字段无效')
        for item in derived:
            if not isinstance(item, dict) or not KEY.fullmatch(str(item.get('field_key', ''))): raise ValueError('派生字段标识无效')
            if item['field_key'] in keys: raise ValueError('派生字段标识重复')
            if item.get('source') not in enabled: raise ValueError('派生字段必须引用已启用的 OCR 字段或先前的派生字段')
            if item.get('operation') not in ('copy', 'surname', 'given_name', 'year', 'month', 'day', 'uppercase', 'lowercase'): raise ValueError('派生方法无效')
            for flag, fallback in (('enabled', True), ('required', False)):
                item.setdefault(flag, fallback)
                if type(item[flag]) is not bool: raise ValueError('派生字段开关无效')
            if 'label' in item and (not isinstance(item['label'], str) or len(item['label']) > 80):
                raise ValueError('派生字段名称无效')
            keys.add(item['field_key'])
            if item.get('enabled', True): enabled.add(item['field_key'])
        actions = profile.setdefault('actions', [])
        if not isinstance(actions, list) or len(actions) > 100: raise ValueError('录入动作数量无效')
        for action in actions: validate_action(action, enabled, hid)
    if value['active_profile'] not in ids: raise ValueError('当前配置不存在')

    # Migrate legacy configs without qr_profile from active OCR profile
    if not has_explicit_qr_profile:
        base_prof = next(p for p in profiles if p['id'] == value['active_profile'])
        legacy_map = qr_api.get('field_mapping') or {}
        migrated_fields = []
        for f in base_prof.get('fields', []):
            fk = f['field_key']
            migrated_fields.append({
                'field_key': fk,
                'label': f.get('label', fk),
                'api_path': str(legacy_map.get(fk) or ''),
                'enabled': bool(f.get('enabled', True)),
                'required': bool(f.get('required', False)),
            })
        value['qr_profile'] = {
            'id': 'qr',
            'name': '扫码查单',
            'fields': migrated_fields,
            'derived_fields': copy.deepcopy(base_prof.get('derived_fields', [])),
            'actions': copy.deepcopy(base_prof.get('actions', [])),
        }

    qr_profile = value['qr_profile']
    if not isinstance(qr_profile, dict):
        raise ValueError('扫码字段与录入配置无效')
    qr_profile['id'] = 'qr'
    qr_profile['name'] = str(qr_profile.get('name') or '扫码查单').strip()[:80] or '扫码查单'
    qr_fields = qr_profile.get('fields')
    if not isinstance(qr_fields, list) or not 1 <= len(qr_fields) <= 100:
        raise ValueError('扫码配置需要 1–100 个字段')
    qr_keys, qr_enabled = set(), set()
    for field in qr_fields:
        if not isinstance(field, dict) or not KEY.fullmatch(str(field.get('field_key', ''))):
            raise ValueError('扫码字段标识无效')
        fk = field['field_key']
        if fk in qr_keys:
            raise ValueError('扫码字段标识重复')
        qr_keys.add(fk)
        if not isinstance(field.get('label'), str) or not 1 <= len(field['label']) <= 80:
            raise ValueError('扫码字段名称无效')
        api_path = field.get('api_path', '')
        if not isinstance(api_path, str) or len(api_path.strip()) > 128:
            raise ValueError('扫码接口字段路径无效')
        field['api_path'] = api_path.strip()
        for flag, fallback in (('enabled', True), ('required', False)):
            field.setdefault(flag, fallback)
            if type(field[flag]) is not bool:
                raise ValueError('扫码字段开关无效')
        if field['enabled']:
            qr_enabled.add(fk)
    if not qr_enabled:
        raise ValueError('扫码配置至少启用一个字段')
    qr_derived = qr_profile.setdefault('derived_fields', [])
    if not isinstance(qr_derived, list) or len(qr_derived) > 100:
        raise ValueError('扫码派生字段无效')
    for item in qr_derived:
        if not isinstance(item, dict) or not KEY.fullmatch(str(item.get('field_key', ''))):
            raise ValueError('扫码派生字段标识无效')
        if item['field_key'] in qr_keys:
            raise ValueError('扫码派生字段标识重复')
        if item.get('source') not in qr_enabled:
            raise ValueError('扫码派生字段必须引用已启用的扫码字段或先前的派生字段')
        if item.get('operation') not in ('copy', 'surname', 'given_name', 'year', 'month', 'day', 'uppercase', 'lowercase'):
            raise ValueError('扫码派生方法无效')
        for flag, fallback in (('enabled', True), ('required', False)):
            item.setdefault(flag, fallback)
            if type(item[flag]) is not bool:
                raise ValueError('扫码派生字段开关无效')
        if 'label' in item and (not isinstance(item['label'], str) or len(item['label']) > 80):
            raise ValueError('扫码派生字段名称无效')
        qr_keys.add(item['field_key'])
        if item.get('enabled', True):
            qr_enabled.add(item['field_key'])
    qr_actions = qr_profile.setdefault('actions', [])
    if not isinstance(qr_actions, list) or len(qr_actions) > 100:
        raise ValueError('扫码录入动作数量无效')
    for action in qr_actions:
        validate_action(action, qr_enabled, hid)

    # Validate shared screen_guard config
    sg = value['screen_guard']
    if not isinstance(sg, dict):
        raise ValueError('屏幕画面门禁配置无效')
    default_sg = defaults()['screen_guard']
    if set(sg) - set(default_sg):
        raise ValueError('屏幕画面门禁存在未知配置项')
    for key, fallback in default_sg.items():
        sg.setdefault(key, copy.deepcopy(fallback))
    if type(sg['enabled']) is not bool:
        raise ValueError('屏幕门禁开关必须为布尔值')
    if not isinstance(sg['device'], str) or len(sg['device'].strip()) > 128:
        raise ValueError('采集卡设备路径无效')
    sg['device'] = sg['device'].strip() or 'auto'
    if sg['mode'] not in ('fullscreen', 'window'):
        raise ValueError('屏幕匹配模式仅支持 fullscreen 或 window')
    number(sg['match_threshold'], '匹配阈值', 0.5, 0.99)
    number(sg['search_margin_px'], '全屏搜索容差', 0, 200, True)
    number(sg['window_verify_margin_px'], '窗口校验容差', 0, 100, True)
    number(sg['capture_width'], '采集宽度', 320, 4096, True)
    number(sg['capture_height'], '采集高度', 240, 2160, True)
    if not isinstance(sg['template_id'], str) or len(sg['template_id']) > 128:
        raise ValueError('模板标识无效')
    number(sg['template_width'], '模板宽度', 320, 4096, True)
    number(sg['template_height'], '模板高度', 240, 2160, True)
    number(sg['template_updated_at'], '模板更新时间', 0, 10000000000, True)
    anchors = sg['anchors']
    if not isinstance(anchors, list) or len(anchors) > 8:
        raise ValueError('屏幕锚点数量无效（最多 8 个）')
    anchor_ids = set()
    tw, th = sg['template_width'], sg['template_height']
    for idx, anchor in enumerate(anchors):
        if not isinstance(anchor, dict):
            raise ValueError('屏幕锚点格式无效')
        aid = str(anchor.get('id') or f'anchor_{idx + 1}').strip()
        if not aid or len(aid) > 64 or aid in anchor_ids:
            raise ValueError('屏幕锚点标识无效或重复')
        anchor_ids.add(aid)
        anchor['id'] = aid
        label = str(anchor.get('label') or f'锚点 {idx + 1}').strip()
        if len(label) > 80:
            raise ValueError('屏幕锚点名称过长')
        anchor['label'] = label
        role = str(anchor.get('role') or 'verify').strip()
        if role not in ('locator', 'verify'):
            raise ValueError('屏幕锚点角色仅支持 locator 或 verify')
        anchor['role'] = role
        number(anchor.get('x', 0), '锚点 X', 0, tw - 8, True)
        number(anchor.get('y', 0), '锚点 Y', 0, th - 8, True)
        number(anchor.get('w', 0), '锚点宽度', 8, tw, True)
        number(anchor.get('h', 0), '锚点高度', 8, th, True)
        if anchor['x'] + anchor['w'] > tw or anchor['y'] + anchor['h'] > th:
            raise ValueError('屏幕锚点超出模板画面边界')
    if sg['enabled'] and not anchors:
        raise ValueError('启用屏幕画面门禁前请至少框选 1 个锚点')

    hs = value['hid_scanner']
    if not isinstance(hs, dict):
        raise ValueError('扫码枪配置无效')
    default_hs = defaults()['hid_scanner']
    if set(hs) - set(default_hs):
        raise ValueError('扫码枪存在未知配置项')
    for key, fallback in default_hs.items():
        hs.setdefault(key, copy.deepcopy(fallback))
    if not isinstance(hs['device'], str) or len(hs['device'].strip()) > 256:
        raise ValueError('扫码枪设备路径无效')
    hs['device'] = hs['device'].strip() or 'auto'
    return value


class ConfigStore:
    def __init__(self, path=CONFIG_PATH): self.path = Path(path)

    def load(self):
        if not self.path.exists(): return defaults()
        return validate(ensure_name_split_fields(json.loads(self.path.read_text(encoding='utf-8'))))

    def save(self, payload):
        value = validate(payload)
        previous = self.load()
        changed = any(value[key] != previous[key] for key in ('active_profile', 'profiles', 'qr_profile', 'hid', 'mode', 'source_mode', 'qr_api', 'screen_guard', 'hid_scanner'))
        value['schema_revision'] = previous['schema_revision'] + int(changed)
        atomic_write_text(self.path, json.dumps(value, ensure_ascii=False, indent=2) + '\n', 0o600)
        return value


def active_profile(config):
    return next(p for p in config['profiles'] if p['id'] == config['active_profile'])


def active_qr_profile(config):
    return config['qr_profile']


def active_mode_profile(config):
    if is_qr_query_mode(config.get('source_mode', 'ocr')):
        return active_qr_profile(config)
    return active_profile(config)


_REPORT_ENABLED_CACHE: tuple[str, int, int, bool] | None = None


def report_enabled():
    # Existing H618 processes retain their behavior when no merged-project config is installed.
    global _REPORT_ENABLED_CACHE
    try:
        stat = CONFIG_PATH.stat()
    except OSError:
        _REPORT_ENABLED_CACHE = None
        return True
    key_path = str(CONFIG_PATH)
    cached = _REPORT_ENABLED_CACHE
    if cached is not None and cached[0] == key_path and cached[1] == stat.st_mtime_ns and cached[2] == stat.st_size:
        return cached[3]
    try:
        value = bool(ConfigStore(CONFIG_PATH).load()['report_enabled'])
    except (OSError, ValueError):
        value = False
    _REPORT_ENABLED_CACHE = (key_path, stat.st_mtime_ns, stat.st_size, value)
    return value
