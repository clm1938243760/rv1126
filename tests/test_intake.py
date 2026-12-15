from __future__ import annotations
import copy
from contextlib import nullcontext
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
import asyncio
import time
from unittest import mock

from gadget_msc_printer.intake.config import ConfigStore, defaults, validate
from gadget_msc_printer.intake.controller import IntakeController, normalize_gender
from gadget_msc_printer.intake.history import History

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'camera/report_parser/src'))
spec = importlib.util.spec_from_file_location('gateway_structured_worker', ROOT / 'camera/scripts/native_structured_worker.py')
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class IntakeConfigTests(unittest.TestCase):
    def test_landscape_migrates_legacy_direction_and_remains_stable(self):
        config = defaults()
        config.update(version=1, display_rotation=180)
        upgraded = validate(config)
        self.assertEqual((upgraded['version'], upgraded['display_rotation']), (2, 270))
        self.assertEqual(validate(upgraded)['display_rotation'], 270)

    def test_derived_boolean_and_length_bounds_are_validated(self):
        config = defaults()
        config['profiles'][0]['derived_fields'] = [{'field_key': 'copy', 'source': 'patient_name', 'operation': 'copy', 'required': 'yes'}]
        with self.assertRaises(ValueError): validate(config)
        config = defaults()
        config['profiles'][0]['fields'][0].update(min_length=20, max_length=5)
        with self.assertRaises(ValueError): validate(config)

    def test_free_fields_and_profiles(self):
        config = defaults()
        field = config['profiles'][0]['fields'][0]
        field['field_key'] = 'ward_number'
        field['label'] = '病区'
        field['label_aliases'] = ['病区']
        config['profiles'][0]['derived_fields'] = []
        config['profiles'].append({**copy.deepcopy(config['profiles'][0]), 'id': 'second', 'name': '第二套'})
        self.assertEqual(validate(config)['profiles'][0]['fields'][0]['field_key'], 'ward_number')

    def test_invalid_roi_and_field_references_block_save(self):
        config = defaults()
        config['profiles'][0]['region']['left'] = 1
        with self.assertRaises(ValueError): validate(config)
        config = defaults()
        config['profiles'][0]['actions'] = [{'type': 'input_field', 'field': 'not_a_field', 'x': 1, 'y': 1}]
        with self.assertRaises(ValueError): validate(config)

    def test_action_pinyin_options_are_saved_and_validated(self):
        config = defaults()
        action = {'type': 'input_field', 'field': 'patient_name', 'convert_to_pinyin': True, 'pinyin_spacing': 'syllables'}
        config['profiles'][0]['actions'] = [action]
        with tempfile.TemporaryDirectory() as directory:
            store = ConfigStore(Path(directory) / 'recognition.json')
            store.save(config)
            self.assertEqual(store.load()['profiles'][0]['actions'], [action])
        for options in ({'convert_to_pinyin': 'true'}, {'pinyin_spacing': 'words'}, {'pinyin_spacing': []}):
            with self.subTest(options=options):
                nested = {'type': 'condition', 'field': 'patient_name', 'action': {**action, **options}}
                config['profiles'][0]['actions'] = [nested]
                with self.assertRaisesRegex(ValueError, '拼音'):
                    validate(config)

    def test_no_literal_or_submit_action(self):
        for kind in ('input_literal', 'submit', 'save', 'wait_for_text'):
            config = defaults()
            config['profiles'][0]['actions'] = [{'type': kind}]
            with self.assertRaises(ValueError): validate(config)

    def test_derived_fields_are_explicit(self):
        config = defaults()
        config['profiles'][0]['derived_fields'] = [{'field_key': 'surname', 'source': 'patient_name', 'operation': 'surname'}]
        validate(config)
        config['profiles'][0]['derived_fields'][0]['source'] = 'external_api'
        with self.assertRaises(ValueError): validate(config)

    def test_default_and_legacy_configs_include_fixed_surname_and_given_name_fields(self):
        cfg = defaults()
        derived = cfg['profiles'][0]['derived_fields']
        self.assertEqual([item['field_key'] for item in derived], ['patient_surname', 'patient_given_name'])
        self.assertEqual([item['label'] for item in derived], ['姓', '名'])
        self.assertEqual([item['operation'] for item in derived], ['surname', 'given_name'])

        # Legacy recognition.json with empty derived_fields automatically receives fixed surname/given_name
        legacy = copy.deepcopy(cfg)
        legacy['profiles'][0]['derived_fields'] = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'recognition.json'
            path.write_text(json.dumps(legacy, ensure_ascii=False), encoding='utf-8')
            loaded = ConfigStore(path).load()
        self.assertEqual(
            [item['field_key'] for item in loaded['profiles'][0]['derived_fields']],
            ['patient_surname', 'patient_given_name'],
        )

    def test_worker_splits_standard_compound_and_spaced_names(self):
        self.assertEqual(worker.split_person_name('周安楠'), ('周', '安楠'))
        self.assertEqual(worker.split_person_name('张三'), ('张', '三'))
        self.assertEqual(worker.split_person_name('欧阳明'), ('欧阳', '明'))
        self.assertEqual(worker.split_person_name('司马相如'), ('司马', '相如'))
        self.assertEqual(worker.split_person_name('Zhang San'), ('Zhang', 'San'))

    def test_gender_branch_action_validation_and_persistence(self):
        config = defaults()
        config['profiles'][0]['fields'].append({
            'field_key': 'sex', 'label': '性别', 'label_aliases': ['性别'],
            'enabled': True, 'required': False, 'position': 'right_then_below',
            'char_type': 'any', 'fixed_length': 0, 'min_ocr_score': 0.65,
        })
        action = {
            'type': 'gender_branch',
            'field': 'sex',
            'male_actions': [
                {'type': 'click', 'x': 100, 'y': 200, 'delay_after_ms': 120},
                {'type': 'click', 'x': 100, 'y': 240, 'delay_after_ms': 100},
            ],
            'female_actions': [
                {'type': 'click', 'x': 100, 'y': 200, 'delay_after_ms': 120},
                {'type': 'key', 'key': 'down', 'delay_after_ms': 80},
                {'type': 'key', 'key': 'enter', 'delay_after_ms': 100},
            ],
            'delay_after_ms': 0,
        }
        config['profiles'][0]['actions'] = [action]
        with tempfile.TemporaryDirectory() as directory:
            store = ConfigStore(Path(directory) / 'recognition.json')
            store.save(config)
            self.assertEqual(store.load()['profiles'][0]['actions'], [action])

        bad_field = copy.deepcopy(config)
        bad_field['profiles'][0]['actions'][0]['field'] = 'missing_gender'
        with self.assertRaises(ValueError):
            validate(bad_field)

        nested_branch = copy.deepcopy(config)
        nested_branch['profiles'][0]['actions'][0]['male_actions'] = [copy.deepcopy(action)]
        with self.assertRaisesRegex(ValueError, '嵌套'):
            validate(nested_branch)

        nested_in_condition = copy.deepcopy(config)
        nested_in_condition['profiles'][0]['actions'] = [
            {'type': 'condition', 'field': 'sex', 'equals': '男', 'action': copy.deepcopy(action)}
        ]
        with self.assertRaisesRegex(ValueError, '嵌套'):
            validate(nested_in_condition)

        bad_coords = copy.deepcopy(config)
        bad_coords['profiles'][0]['actions'][0]['female_actions'] = [{'type': 'click', 'x': 99999, 'y': 10}]
        with self.assertRaises(ValueError):
            validate(bad_coords)


class IntakeWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ConfigStore(self.root / 'recognition.json')
        self.controller = IntakeController(self.root / 'config.yaml', self.root / 'data', self.root / 'run', self.store)

    def tearDown(self):
        self.controller.history.close()
        self.tmp.cleanup()

    def present(self, result=None, now=10, cid='round1', stage='ocr_running'):
        self.controller.observe({'capture_id': cid, 'stage': stage}, {'paper_detected': True}, result or {}, now)

    def test_waiting_entry_has_no_timeout_while_paper_remains(self):
        result = {'capture_id': 'round1', 'status': 'accepted', 'fields': {'patient_name': {'value': '测试'}, 'patient_id': {'value': 'T01'}}}
        self.present(result)
        self.assertEqual(self.controller.phase, 'waiting_entry')
        self.present(result, now=100000)
        self.assertEqual(self.controller.phase, 'waiting_entry')

    def test_removal_cancels_after_point_three_and_discards_late_result(self):
        self.present()
        self.controller.observe({'capture_id': 'round1'}, {'paper_detected': False}, {}, 10)
        self.controller.observe({'capture_id': 'round1'}, {'paper_detected': False}, {}, 10.29)
        self.assertEqual(self.controller.capture_id, 'round1')
        self.controller.observe({'capture_id': 'round1'}, {'paper_detected': False}, {}, 10.31)
        self.assertEqual(self.controller.phase, 'waiting_paper')
        result = {'capture_id': 'round1', 'status': 'accepted', 'fields': {'patient_name': {'value': '迟到'}}}
        self.present(result, 11)
        self.assertNotEqual(self.controller.phase, 'waiting_entry')
        self.assertFalse(self.controller.fields)

    def test_removal_during_filling_does_not_abort(self):
        self.controller.capture_id = 'round1'
        self.controller.phase = 'entering'
        for now in (1, 2, 5): self.controller.observe({}, {'paper_detected': False}, {}, now)
        self.assertEqual(self.controller.phase, 'entering')
        self.assertEqual(self.controller.capture_id, 'round1')

    def test_missing_required_or_conflicting_fields_block_entry(self):
        self.present({'capture_id': 'round1', 'status': 'review_required', 'fields': {}})
        self.assertEqual(self.controller.phase, 'exception')

    def test_configuration_change_is_blocked_for_pending_result(self):
        self.controller.phase = 'waiting_entry'
        config = copy.deepcopy(self.controller.config)
        config['mode'] = 'manual'
        with self.assertRaises(RuntimeError): self.controller.save_config(config)
        config = copy.deepcopy(self.controller.config)
        config['report_enabled'] = False
        self.assertFalse(self.controller.save_config(config)['report_enabled'])

    def test_custom_required_field_has_no_fixed_name_or_patient_id_gate(self):
        self.controller.config['profiles'][0]['fields'] = [
            {'field_key': 'ward', 'label': '病区', 'enabled': True, 'required': True}]
        self.present({'capture_id': 'round1', 'status': 'accepted', 'fields': {'ward': {'value': 'A12'}}})
        self.assertEqual(self.controller.phase, 'waiting_entry')

    def test_configured_required_field_is_checked_even_if_result_claims_accepted(self):
        self.present({'capture_id': 'round1', 'status': 'accepted', 'fields': {'patient_name': {'value': '测试'}}})
        self.assertEqual(self.controller.phase, 'exception')
        self.assertIn('patient_id', self.controller.missing_fields)

    def test_completion_is_preserved_when_the_paper_is_removed(self):
        self.controller.capture_id = 'round1'
        self.controller.phase = 'complete'
        self.controller.history.record('round1', 'default', 'complete', {'ward': {'value': 'A12'}})
        self.controller.observe({}, {'paper_detected': False}, {}, now=10)
        self.controller.observe({}, {'paper_detected': False}, {}, now=10.31)
        self.assertEqual(self.controller.phase, 'waiting_paper')
        self.assertEqual(self.controller.history.get('round1'), 'complete')

    def test_disabling_pending_recognition_cancels_and_blocks_the_late_result(self):
        self.present()
        config = copy.deepcopy(self.controller.config)
        config['enabled'] = False
        self.controller.save_config(config)
        self.assertEqual(self.controller.phase, 'disabled')
        self.assertEqual(self.controller.history.get('round1'), 'cancelled')
        self.assertIn('CANCEL_GENERATION=1', (self.root/'run/camera.env').read_text())
        config['enabled'] = True
        self.controller.save_config(config)
        self.present({'capture_id': 'round1', 'status': 'accepted', 'fields': {'patient_name': {'value': '旧结果'}, 'patient_id': {'value': 'OLD'}}})
        self.assertFalse(self.controller.fields)
        self.assertNotEqual(self.controller.phase, 'waiting_entry')

    def test_rejection_keeps_ocr_values_and_validation_details_in_history(self):
        self.present({'capture_id': 'round1', 'status': 'review_required',
                      'fields': {'patient_name': {'value': '测试'}}, 'missing_fields': ['patient_id'],
                      'timings': {'total_ms': 123}}, stage='structured_rejected')
        row = self.controller.history.listing()[0]
        self.assertEqual(row['fields']['patient_name']['value'], '测试')
        self.assertEqual(row['timings']['total_ms'], 123)
        self.assertEqual(self.controller.snapshot()['missing_fields'], ['patient_id'])
        self.assertNotIn('image', row)

    def test_old_profile_result_cannot_use_the_new_profiles_filling_actions(self):
        self.present({'capture_id': 'round1', 'status': 'accepted', 'profile_id': 'old-profile',
                      'fields': {'patient_name': {'value': '测试'}, 'patient_id': {'value': 'T01'}}})
        self.assertEqual(self.controller.phase, 'exception')
        self.assertEqual(self.controller.reason, 'configuration_changed')

    def test_report_switch_does_not_change_the_capture_rule_revision(self):
        revision = self.controller.config['schema_revision']
        config = copy.deepcopy(self.controller.config)
        config['report_enabled'] = False
        self.controller.save_config(config)
        self.assertEqual(self.controller.config['schema_revision'], revision)

    def test_preview_switch_validates_and_toggles_while_busy_without_changing_revision(self):
        self.assertTrue(self.controller.config['preview_enabled'])
        self.assertTrue(self.controller.snapshot()['preview_enabled'])
        invalid = copy.deepcopy(self.controller.config)
        invalid['preview_enabled'] = 'off'
        with self.assertRaises(ValueError):
            validate(invalid)
        revision = self.controller.config['schema_revision']
        self.controller.phase = 'waiting_entry'
        config = copy.deepcopy(self.controller.config)
        config['preview_enabled'] = False
        saved = self.controller.save_config(config)
        self.assertFalse(saved['preview_enabled'])
        self.assertFalse(self.controller.snapshot()['preview_enabled'])
        self.assertEqual(self.controller.config['schema_revision'], revision)

    def test_first_missing_sample_blocks_entry_before_confirmed_cancellation(self):
        self.present({'capture_id': 'round1', 'status': 'accepted',
                      'fields': {'patient_name': {'value': '测试'}, 'patient_id': {'value': 'T01'}}})
        self.controller.observe({'capture_id': 'round1'}, {'paper_detected': False}, {}, now=10.1)
        self.assertEqual(self.controller.phase, 'waiting_entry')
        self.assertIsNotNone(self.controller.absent_since)

    def test_completed_capture_is_not_replayed_after_process_restart(self):
        self.controller.history.record('round1', 'default', 'complete')
        self.present({'capture_id': 'round1', 'status': 'accepted', 'fields': {'a': {'value': 'x'}}})
        self.assertNotEqual(self.controller.phase, 'waiting_entry')

    def test_history_claim_is_once_only_and_interrupted_entry_not_replayed(self):
        self.controller.history.record('round1', 'default', 'waiting_entry')
        self.assertTrue(self.controller.history.claim('round1'))
        self.assertFalse(self.controller.history.claim('round1'))
        other = History(self.root / 'data/recognition.sqlite3')
        self.assertEqual(other.get('round1'), 'interrupted')
        other.close()


class GenericFieldWorkerTests(unittest.TestCase):
    def _run_worker(self, schema: dict, ocr_items: list[dict], image_size: list[int] | None = None) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = {
                'capture_id': 'test-cap',
                'image_size': image_size or [1000, 1000],
                'field_schema': schema,
                'ocr': ocr_items,
            }
            (root / 'input.json').write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            worker.process_once(root / 'input.json', root / 'unused.json', root / 'full.json', root / 'result.json', root / 'status.json')
            return json.loads((root / 'result.json').read_text(encoding='utf-8'))

    def test_arbitrary_field_and_profile_derived_value(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            schema = {'fields': [{'field_key': 'ward', 'label': '病区', 'label_aliases': ['病区'], 'required': True}],
                      'derived_fields': [{'field_key': 'ward_copy', 'source': 'ward', 'operation': 'copy'}]}
            payload = {'capture_id': 'custom-field', 'image_size': [1000, 1000], 'field_schema': schema,
                       'ocr': [{'text': '病区：A12', 'score': .99, 'box': [10, 10, 250, 40]}]}
            (root / 'input.json').write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            worker.process_once(root / 'input.json', root / 'unused.json', root / 'full.json', root / 'result.json', root / 'status.json')
            result = json.loads((root / 'result.json').read_text(encoding='utf-8'))
            self.assertEqual(result['status'], 'accepted')
            self.assertEqual(result['fields']['ward']['value'], 'A12')
            self.assertEqual(result['fields']['ward_copy']['value'], 'A12')
            self.assertNotIn('xing', result['fields'])

    def test_split_label_and_value_with_low_label_score_and_skew(self):
        schema = {'fields': [{
            'field_key': 'patient_id', 'label': '患者 ID', 'label_aliases': ['ID'],
            'required': True, 'position': 'right_then_below', 'char_type': 'alnum', 'min_ocr_score': 0.65,
        }]}
        # Label "ID：" scores 0.52 (< 0.65) and is slightly shifted vertically vs "18923131"
        result = self._run_worker(schema, [
            {'text': 'ID：', 'score': 0.52, 'box': [100, 200, 150, 224]},
            {'text': '18923131', 'score': 0.96, 'box': [165, 214, 310, 246]},
        ])
        self.assertEqual(result['status'], 'accepted')
        self.assertEqual(result['fields']['patient_id']['value'], '18923131')
        self.assertAlmostEqual(result['fields']['patient_id']['probability'], 0.96, places=4)

    def test_split_label_with_leading_colon_on_value_and_label_variants(self):
        schema = {'fields': [
            {
                'field_key': 'patient_id', 'label': '患者 ID', 'label_aliases': ['ID'],
                'required': True, 'position': 'right_then_below', 'char_type': 'alnum', 'min_ocr_score': 0.65,
            },
            {
                'field_key': 'patient_name', 'label': '姓名', 'label_aliases': ['姓名'],
                'required': True, 'position': 'right_then_below', 'char_type': 'chinese', 'min_ocr_score': 0.65,
            },
        ]}
        # Colon attached to value span + case/space/punctuation variants + split Chinese name + non-matching 姓名拼音
        result = self._run_worker(schema, [
            {'text': 'id', 'score': 0.55, 'box': [100, 200, 135, 230]},
            {'text': '：18923131', 'score': 0.95, 'box': [140, 200, 310, 230]},
            {'text': '姓名拼音：ZHANGSAN', 'score': 0.98, 'box': [100, 260, 360, 290]},
            {'text': '姓 名.', 'score': 0.58, 'box': [100, 320, 165, 350]},
            {'text': '张', 'score': 0.94, 'box': [175, 320, 205, 350]},
            {'text': '三', 'score': 0.93, 'box': [212, 320, 242, 350]},
        ])
        self.assertEqual(result['status'], 'accepted')
        self.assertEqual(result['fields']['patient_id']['value'], '18923131')
        self.assertEqual(result['fields']['patient_name']['value'], '张三')

    def test_split_label_pair_and_split_value_digits_and_missing_colon(self):
        schema = {'fields': [{
            'field_key': 'patient_id', 'label': '患者ID', 'label_aliases': ['患者ID'],
            'required': True, 'position': 'right_then_below', 'char_type': 'digits', 'fixed_length': 8, 'min_ocr_score': 0.65,
        }]}
        result = self._run_worker(schema, [
            {'text': '患者', 'score': 0.88, 'box': [80, 200, 135, 230]},
            {'text': 'ID：', 'score': 0.54, 'box': [142, 200, 185, 230]},
            {'text': '1892', 'score': 0.91, 'box': [198, 200, 265, 230]},
            {'text': '3131', 'score': 0.97, 'box': [275, 200, 342, 230]},
        ])
        self.assertEqual(result['status'], 'accepted')
        self.assertEqual(result['fields']['patient_id']['value'], '18923131')
        self.assertEqual(result['conflict_fields'], [])

        # Single-span missing colon: "ID18923131"
        schema_single = {'fields': [{
            'field_key': 'patient_id', 'label': 'ID', 'label_aliases': ['ID'],
            'required': True, 'position': 'right_then_below', 'char_type': 'digits', 'min_ocr_score': 0.65,
        }]}
        res_single = self._run_worker(schema_single, [
            {'text': 'ID18923131', 'score': 0.95, 'box': [100, 200, 300, 230]},
        ])
        self.assertEqual(res_single['status'], 'accepted')
        self.assertEqual(res_single['fields']['patient_id']['value'], '18923131')

    def test_empty_field_stops_at_next_field_label_barrier(self):
        schema = {'fields': [
            {
                'field_key': 'patient_id', 'label': 'ID', 'label_aliases': ['ID'],
                'required': True, 'position': 'right', 'char_type': 'any', 'min_ocr_score': 0.65,
            },
            {
                'field_key': 'patient_name', 'label': '姓名', 'label_aliases': ['姓名'],
                'required': True, 'position': 'right', 'char_type': 'any', 'min_ocr_score': 0.65,
            },
        ]}
        result = self._run_worker(schema, [
            {'text': 'ID：', 'score': 0.90, 'box': [100, 200, 145, 230]},
            {'text': '姓名：', 'score': 0.95, 'box': [200, 200, 260, 230]},
            {'text': '张三', 'score': 0.97, 'box': [270, 200, 330, 230]},
        ])
        self.assertEqual(result['status'], 'review_required')
        self.assertIn('patient_id', result['missing_fields'])
        self.assertEqual(result['fields']['patient_name']['value'], '张三')

    def test_fixed_roi_normalizes_unit_coords_and_handles_split_label_and_value(self):
        # Web UI stores roi in [0, 1]; spans use [0, 1000].
        # Even with char_type="any" and higher score on "ID：", label must not win or cause conflict.
        for aliases in (['ID'], []):
            with self.subTest(aliases=aliases):
                schema = {'fields': [{
                    'field_key': 'patient_id', 'label': '患者 ID', 'label_aliases': aliases,
                    'required': True, 'position': 'fixed_roi', 'roi': [0.05, 0.15, 0.45, 0.30],
                    'char_type': 'any', 'min_ocr_score': 0.65,
                }]}
                result = self._run_worker(schema, [
                    {'text': 'ID：', 'score': 0.95, 'box': [100, 200, 150, 230]},
                    {'text': '18923131', 'score': 0.93, 'box': [165, 200, 310, 230]},
                    {'text': '无关文本', 'score': 0.99, 'box': [600, 600, 800, 630]},
                ])
                self.assertEqual(result['status'], 'accepted')
                self.assertEqual(result['fields']['patient_id']['value'], '18923131')
                self.assertEqual(result['conflict_fields'], [])

        # Unlabeled fixed_roi with value split into two fragments where trailing fragment has higher score
        schema_split = {'fields': [{
            'field_key': 'patient_id', 'label': '编号', 'label_aliases': [],
            'required': True, 'position': 'fixed_roi', 'roi': [0.05, 0.15, 0.45, 0.30],
            'char_type': 'digits', 'min_ocr_score': 0.65,
        }]}
        res_split = self._run_worker(schema_split, [
            {'text': '1892', 'score': 0.90, 'box': [160, 200, 225, 230]},
            {'text': '3131', 'score': 0.98, 'box': [235, 200, 300, 230]},
        ])
        self.assertEqual(res_split['status'], 'accepted')
        self.assertEqual(res_split['fields']['patient_id']['value'], '18923131')
        self.assertEqual(res_split['conflict_fields'], [])

        # Genuine conflict inside fixed_roi (two unrelated numbers on different rows) still flags review_required
        res_conflict = self._run_worker(schema_split, [
            {'text': '18923131', 'score': 0.95, 'box': [120, 170, 280, 200]},
            {'text': '99887766', 'score': 0.94, 'box': [120, 235, 280, 265]},
        ])
        self.assertEqual(res_conflict['status'], 'review_required')
        self.assertIn('patient_id', res_conflict['conflict_fields'])


class PhysicalButtonWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.controller = IntakeController(self.root / 'config.yaml', self.root / 'data', self.root / 'run', ConfigStore(self.root / 'recognition.json'))

    async def asyncTearDown(self):
        self.controller.history.close()
        self.tmp.cleanup()

    async def test_mouse_preview_uses_draft_resolution_and_releases_usb_without_clicking(self):
        controller = self.controller
        controller.phase = 'disabled'
        original = copy.deepcopy(controller.config)
        point = {'x': 639, 'y': 479, 'width': 640, 'height': 480}
        output = mock.MagicMock(move_absolute=mock.AsyncMock())
        with (mock.patch('gadget_msc_printer.intake.controller.usb_lock', return_value=nullcontext()) as guard,
              mock.patch.object(controller, '_usb_hid_blocker', return_value=''),
              mock.patch('gadget_msc_printer.intake.controller.HidOutput', return_value=output) as factory):
            self.assertEqual(await controller.preview_mouse(point), {'x': 639, 'y': 479})
        self.assertEqual(controller.config, original)
        self.assertEqual(controller.phase, 'disabled')
        self.assertEqual((factory.call_args.args[0].screen_width, factory.call_args.args[0].screen_height), (640, 480))
        guard.assert_called_once_with(blocking=False)
        output.move_absolute.assert_awaited_once_with(639, 479)
        output.close_usb_gadget_fds.assert_called_once_with('coordinate_preview')
        output.click.assert_not_called()
        output.input_text.assert_not_called()

    async def test_mouse_preview_rejects_invalid_locations_and_busy_workflow(self):
        controller = self.controller
        point = {'x': 100, 'y': 100, 'width': 1920, 'height': 1080}
        with mock.patch('gadget_msc_printer.intake.controller.usb_lock') as guard:
            for invalid in ({'x': 1920}, {'y': -1}, {'width': 0}, {'height': 2**1500}, {'x': True}, {'button': 1}):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    await controller.preview_mouse({**point, **invalid})
            for phase in ('recognizing', 'waiting_entry', 'entering'):
                controller.phase = phase
                with self.subTest(phase=phase), self.assertRaisesRegex(RuntimeError, '正在进行'):
                    await controller.preview_mouse(point)
            guard.assert_not_called()

    async def test_mouse_preview_stops_when_usb_busy_or_disconnected(self):
        controller = self.controller
        point = {'x': 100, 'y': 100, 'width': 1920, 'height': 1080}
        with mock.patch.object(controller, '_hid_output') as factory:
            with mock.patch('gadget_msc_printer.intake.controller.usb_lock', side_effect=BlockingIOError):
                with self.assertRaisesRegex(RuntimeError, 'USB 正忙'):
                    await controller.preview_mouse(point)
            for reason, message in (('usb_disconnected', '连接目标电脑'), ('hid_disabled', '启用带 HID')):
                with (mock.patch('gadget_msc_printer.intake.controller.usb_lock', return_value=nullcontext()),
                      mock.patch.object(controller, '_usb_hid_blocker', return_value=reason),
                      self.assertRaisesRegex(RuntimeError, message)):
                    await controller.preview_mouse(point)
            factory.assert_not_called()

    async def test_manual_press_triggers_recognition_without_stability(self):
        c = self.controller
        c.config['mode'] = 'manual'
        c.observe({}, {'paper_detected': True}, {}, now=time.monotonic())
        await c.press(time.monotonic(), 1)
        self.assertEqual(c.phase, 'recognizing')
        self.assertEqual(c.trigger, 1)
        self.assertIn('RECOGNITION_MANUAL=1', (c.run / 'camera.env').read_text())
        await c.press(time.monotonic(), 1)
        self.assertEqual(c.trigger, 1)

    async def test_press_before_ocr_ready_does_not_fill_a_later_result(self):
        c = self.controller
        c.phase = 'waiting_entry'
        c.ready_at = time.monotonic()
        await c.press(c.ready_at - .1, 1)
        self.assertIsNone(c.entry_task)
        self.assertEqual(c.phase, 'waiting_entry')

    async def test_offline_manual_press_is_not_queued(self):
        c = self.controller
        c.config['mode'] = 'manual'
        c.observe({}, {}, {}, camera_fresh=False)
        await c.press(time.monotonic(), 1)
        self.assertEqual(c.trigger, 0)

    async def test_hid_constructor_failure_releases_usb_guard_and_records_failure(self):
        c = self.controller
        c.capture_id, c.phase = 'failed-open', 'entering'
        guard = mock.MagicMock()
        with mock.patch('gadget_msc_printer.intake.controller.HidOutput', side_effect=OSError('test')):
            await c.fill({'id': 'test', 'actions': []}, {}, 'failed-open', guard)
        guard.__exit__.assert_called_once()
        self.assertEqual(c.phase, 'exception')
        self.assertEqual(c.history.get('failed-open'), 'exception')

    async def test_fill_continues_after_removal_and_optional_fields_are_skipped(self):
        c = self.controller
        c.capture_id = 'filling'
        c.phase = 'entering'
        c.config['hid']['start_delay_ms'] = c.config['hid']['action_delay_ms'] = 0
        actions = [{'type': 'input_field', 'field': key, 'x': 0, 'y': 0} for key in ('first', 'optional', 'last')]
        seen = []
        class Output:
            def __init__(self, config): pass
            async def input_text(self, text, x, y, field):
                seen.append((field, text))
                c.observe({}, {'paper_detected': False}, {}, now=100)
                await asyncio.sleep(0)
            def close_usb_gadget_fds(self, reason): pass
        with mock.patch('gadget_msc_printer.intake.controller.HidOutput', Output):
            await c.fill({'id': 'test', 'actions': actions}, {'first': 'A', 'last': 'B'}, 'filling', mock.MagicMock())
        self.assertEqual(seen, [('first', 'A'), ('last', 'B')])
        self.assertEqual(c.phase, 'complete')

    async def test_pinyin_only_changes_hid_text_for_the_selected_action(self):
        controller = self.controller
        controller.config['hid']['start_delay_ms'] = controller.config['hid']['action_delay_ms'] = 0
        values = {'patient_name': '吕布 A12', 'ward': '银行'}
        action = {'type': 'input_field', 'field': 'patient_name', 'x': 10, 'y': 20}
        actions = [action, {**action, 'convert_to_pinyin': True}, {
            'type': 'condition', 'field': 'patient_name', 'equals': '吕布 A12',
            'action': {**action, 'convert_to_pinyin': True, 'pinyin_spacing': 'syllables'},
        }, {**action, 'field': 'ward', 'convert_to_pinyin': True, 'pinyin_spacing': 'syllables'}]
        output = mock.MagicMock(input_text=mock.AsyncMock())
        with mock.patch('gadget_msc_printer.intake.controller.HidOutput', return_value=output):
            await controller.fill({'id': 'test', 'actions': actions}, values, 'pinyin-test', mock.MagicMock())
        self.assertEqual(controller.phase, 'complete')
        self.assertEqual(output.input_text.await_args_list, [
            mock.call('吕布 A12', 10, 20, field='patient_name'),
            mock.call('lvbu A12', 10, 20, field='patient_name'),
            mock.call('lv bu A12', 10, 20, field='patient_name'),
            mock.call('yin hang', 10, 20, field='ward'),
        ])
        self.assertEqual(values, {'patient_name': '吕布 A12', 'ward': '银行'})

    async def test_gender_branch_executes_matching_flow_and_skips_unknown(self):
        self.assertEqual(normalize_gender('男'), 'male')
        self.assertEqual(normalize_gender('男性'), 'male')
        self.assertEqual(normalize_gender('M'), 'male')
        self.assertEqual(normalize_gender('male'), 'male')
        self.assertEqual(normalize_gender('1'), 'male')
        self.assertEqual(normalize_gender('女'), 'female')
        self.assertEqual(normalize_gender('女性'), 'female')
        self.assertEqual(normalize_gender('F'), 'female')
        self.assertEqual(normalize_gender('female'), 'female')
        self.assertEqual(normalize_gender('2'), 'female')
        self.assertEqual(normalize_gender('未知'), '')
        self.assertEqual(normalize_gender(''), '')

        controller = self.controller
        controller.config['hid']['start_delay_ms'] = controller.config['hid']['action_delay_ms'] = 0
        male_steps = [
            {'type': 'click', 'x': 300, 'y': 400, 'delay_after_ms': 0},
            {'type': 'click', 'x': 300, 'y': 440, 'delay_after_ms': 0},
        ]
        female_steps = [
            {'type': 'click', 'x': 300, 'y': 400, 'delay_after_ms': 0},
            {'type': 'key', 'key': 'down', 'delay_after_ms': 0},
            {'type': 'key', 'key': 'enter', 'delay_after_ms': 0},
        ]
        actions = [{
            'type': 'gender_branch',
            'field': 'sex',
            'male_actions': male_steps,
            'female_actions': female_steps,
        }]

        for raw_gender, expected in (
            ('男', male_steps),
            ('M', male_steps),
            ('1', male_steps),
            ('女', female_steps),
            ('F', female_steps),
            ('2', female_steps),
            ('未知', []),
            ('', []),
        ):
            with self.subTest(raw_gender=raw_gender):
                output = mock.MagicMock(_execute_configured_action=mock.AsyncMock())
                with mock.patch('gadget_msc_printer.intake.controller.HidOutput', return_value=output):
                    await controller.fill(
                        {'id': 'test', 'actions': actions},
                        {'sex': raw_gender},
                        f'gender-{raw_gender or "empty"}',
                        mock.MagicMock(),
                    )
                self.assertEqual(controller.phase, 'complete')
                executed = [call.args[0] for call in output._execute_configured_action.await_args_list]
                self.assertEqual(executed, expected)


if __name__ == '__main__': unittest.main()
