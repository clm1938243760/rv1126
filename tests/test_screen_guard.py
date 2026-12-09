from __future__ import annotations

import copy
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from gadget_msc_printer.intake.config import ConfigStore, defaults, validate
from gadget_msc_printer.intake.controller import IntakeController
from gadget_msc_printer.intake.screen_guard import (
    ScreenGuardManager,
    apply_action_offset,
    match_screen_image,
)


def _draw_mock_dialog(
    canvas_size: tuple[int, int] = (640, 360),
    dialog_origin: tuple[int, int] = (120, 60),
    *,
    occlude_verify: bool = False,
    different_page: bool = False,
) -> Image.Image:
    img = Image.new('RGB', canvas_size, (235, 240, 246))
    draw = ImageDraw.Draw(img)
    # Subtle desktop background stripes
    for x in range(0, canvas_size[0], 40):
        draw.line([(x, 0), (x, canvas_size[1])], fill=(228, 234, 240), width=1)
    if different_page:
        draw.rectangle([40, 40, 580, 300], fill=(32, 48, 64))
        draw.ellipse([220, 90, 420, 250], fill=(220, 80, 60))
        return img

    ox, oy = dialog_origin
    # Dialog outer frame
    draw.rectangle([ox, oy, ox + 360, oy + 220], fill=(255, 255, 255), outline=(60, 90, 120), width=2)
    # Title bar with distinct geometric emblem (locator anchor)
    draw.rectangle([ox, oy, ox + 360, oy + 36], fill=(20, 118, 198))
    draw.rectangle([ox + 10, oy + 8, ox + 30, oy + 28], fill=(255, 210, 40))
    draw.polygon([(ox + 42, oy + 26), (ox + 56, oy + 10), (ox + 70, oy + 26)], fill=(255, 255, 255))
    draw.rectangle([ox + 82, oy + 12, ox + 148, oy + 24], fill=(230, 244, 255))
    draw.rectangle([ox + 154, oy + 16, ox + 190, oy + 22], fill=(160, 220, 255))

    # Middle form labels
    draw.rectangle([ox + 20, oy + 56, ox + 100, oy + 78], fill=(242, 245, 248), outline=(180, 190, 200))
    draw.rectangle([ox + 115, oy + 54, ox + 330, oy + 80], fill=(255, 255, 255), outline=(140, 160, 180))

    # Bottom right action button (verify anchor)
    if not occlude_verify:
        draw.rectangle([ox + 240, oy + 166, ox + 340, oy + 202], fill=(28, 168, 108), outline=(14, 110, 68), width=2)
        draw.polygon([(ox + 258, oy + 184), (ox + 268, oy + 194), (ox + 284, oy + 174)], fill=(255, 255, 255))
        draw.rectangle([ox + 292, oy + 178, ox + 328, oy + 190], fill=(245, 255, 250))
    else:
        # Modal popup covering bottom right button
        draw.rectangle([ox + 210, oy + 140, ox + 356, oy + 214], fill=(210, 40, 40), outline=(120, 0, 0), width=2)
        draw.line([(ox + 230, oy + 155), (ox + 330, oy + 200)], fill=(255, 255, 255), width=4)
        draw.line([(ox + 330, oy + 155), (ox + 230, oy + 200)], fill=(255, 255, 255), width=4)
    return img


def _to_jpeg_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format='JPEG', quality=92)
    return buf.getvalue()


class ScreenGuardAndProfileIsolationTests(unittest.IsolatedAsyncioTestCase):
    def test_qr_profile_is_isolated_from_ocr_profile_and_migrates_legacy(self):
        cfg = defaults()
        cfg['profiles'][0]['fields'].append({
            'field_key': 'ocr_only_ward', 'label': '病区', 'label_aliases': ['病区'],
            'enabled': True, 'required': False, 'position': 'right_then_below',
            'char_type': 'any', 'fixed_length': 0, 'min_ocr_score': 0.65,
        })
        cfg['profiles'][0]['actions'] = [{'type': 'input_field', 'field': 'ocr_only_ward', 'x': 10, 'y': 20}]
        cfg['qr_profile']['fields'].append({
            'field_key': 'qr_only_exam_no', 'label': '检查单号', 'api_path': 'hisExamNo',
            'enabled': True, 'required': False,
        })
        cfg['qr_profile']['actions'] = [{'type': 'input_field', 'field': 'qr_only_exam_no', 'x': 30, 'y': 40}]

        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / 'recognition.json')
            saved = store.save(cfg)
            loaded = store.load()
            self.assertEqual([a['field'] for a in loaded['profiles'][0]['actions']], ['ocr_only_ward'])
            self.assertEqual([a['field'] for a in loaded['qr_profile']['actions']], ['qr_only_exam_no'])
            self.assertNotIn('qr_only_exam_no', [f['field_key'] for f in loaded['profiles'][0]['fields']])
            self.assertNotIn('ocr_only_ward', [f['field_key'] for f in loaded['qr_profile']['fields']])
            self.assertEqual(saved['qr_profile']['id'], 'qr')

            # Legacy file without qr_profile migrates cleanly from active OCR profile
            legacy = copy.deepcopy(defaults())
            legacy.pop('qr_profile')
            legacy['qr_api']['field_mapping'] = {'patient_name': 'customName'}
            legacy['profiles'][0]['actions'] = [{'type': 'input_field', 'field': 'patient_name', 'x': 88, 'y': 99}]
            legacy_path = Path(tmp) / 'legacy.json'
            legacy_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding='utf-8')
            migrated = ConfigStore(legacy_path).load()
            self.assertEqual(migrated['qr_profile']['actions'][0]['x'], 88)
            name_field = next(f for f in migrated['qr_profile']['fields'] if f['field_key'] == 'patient_name')
            self.assertEqual(name_field['api_path'], 'customName')

    def test_screen_guard_config_validation(self):
        cfg = defaults()
        cfg['screen_guard']['enabled'] = True
        with self.assertRaisesRegex(ValueError, '锚点'):
            validate(cfg)

        cfg['screen_guard']['anchors'] = [
            {'id': 'a1', 'label': '标题', 'role': 'locator', 'x': 10, 'y': 10, 'w': 100, 'h': 30}
        ]
        validated = validate(cfg)
        self.assertTrue(validated['screen_guard']['enabled'])

        bad = copy.deepcopy(cfg)
        bad['screen_guard']['anchors'][0]['w'] = 5000
        with self.assertRaisesRegex(ValueError, '边界|范围'):
            validate(bad)

    def test_fullscreen_and_window_mode_matching_and_offset(self):
        tpl = _draw_mock_dialog(dialog_origin=(120, 60))
        anchors = [
            {'id': 'title', 'label': '窗口标题', 'role': 'locator', 'x': 124, 'y': 62, 'w': 180, 'h': 32},
            {'id': 'btn', 'label': '确认按钮', 'role': 'verify', 'x': 356, 'y': 224, 'w': 106, 'h': 40},
        ]
        base_guard = {
            'mode': 'fullscreen',
            'match_threshold': 0.80,
            'search_margin_px': 16,
            'window_verify_margin_px': 8,
            'anchors': anchors,
        }

        # Fullscreen exact & rejected
        res_ok = match_screen_image(tpl.copy(), tpl, base_guard)
        self.assertTrue(res_ok['matched'], res_ok)
        res_diff = match_screen_image(_draw_mock_dialog(different_page=True), tpl, base_guard)
        self.assertFalse(res_diff['matched'])

        # Window dragged by (+110, +54)
        win_guard = {**base_guard, 'mode': 'window'}
        dragged = _draw_mock_dialog(dialog_origin=(230, 114))
        res_win = match_screen_image(dragged, tpl, win_guard)
        self.assertTrue(res_win['matched'], res_win)
        self.assertAlmostEqual(res_win['offset']['dx'], 110, delta=3)
        self.assertAlmostEqual(res_win['offset']['dy'], 54, delta=3)

        # Window occluded on verify anchor -> rejected
        occluded = _draw_mock_dialog(dialog_origin=(230, 114), occlude_verify=True)
        res_occ = match_screen_image(occluded, tpl, win_guard)
        self.assertFalse(res_occ['matched'], res_occ)

        # Apply offset to regular + gender_branch actions
        shifted = apply_action_offset(
            [
                {'type': 'input_field', 'field': 'patient_name', 'x': 200, 'y': 100},
                {
                    'type': 'gender_branch', 'field': 'sex',
                    'male_actions': [{'type': 'click', 'x': 210, 'y': 140}],
                    'female_actions': [{'type': 'click', 'x': 250, 'y': 140}],
                },
            ],
            dx=110, dy=54, screen_width=640, screen_height=360,
            template_width=640, template_height=360,
        )
        self.assertEqual(shifted[0]['x'], 310)
        self.assertEqual(shifted[0]['y'], 154)
        self.assertEqual(shifted[1]['male_actions'][0]['x'], 320)
        self.assertEqual(shifted[1]['female_actions'][0]['y'], 194)

        with self.assertRaises(ValueError):
            apply_action_offset(
                [{'type': 'click', 'x': 600, 'y': 300}],
                dx=100, dy=100, screen_width=640, screen_height=360,
            )

    async def test_controller_press_enforces_screen_guard_and_shifts_window_coords(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gw_cfg = root / 'config.yaml'
            gw_cfg.write_text('gadget:\n  mode: msc_hid\n', encoding='utf-8')
            controller = IntakeController(gw_cfg, root / 'data', run=root / 'run')
            try:
                tpl_img = _draw_mock_dialog(dialog_origin=(120, 60))
                current_frame = {'bytes': _to_jpeg_bytes(_draw_mock_dialog(different_page=True))}
                controller.screen_guard = ScreenGuardManager(
                    root / 'data' / 'screen_guard',
                    frame_provider=lambda _dev, _w, _h: current_frame['bytes'],
                )
                # Capture template from original position
                current_frame['bytes'] = _to_jpeg_bytes(tpl_img)
                meta = await controller.capture_screen_template()

                cfg = copy.deepcopy(controller.config)
                cfg['source_mode'] = 'qr_api'
                cfg['hid']['screen_width'] = 640
                cfg['hid']['screen_height'] = 360
                cfg['hid']['start_delay_ms'] = 0
                cfg['hid']['action_delay_ms'] = 0
                cfg['qr_profile']['actions'] = [
                    {'type': 'input_field', 'field': 'patient_name', 'x': 240, 'y': 120, 'delay_after_ms': 0}
                ]
                cfg['screen_guard'].update({
                    'enabled': True,
                    'mode': 'window',
                    'match_threshold': 0.80,
                    'template_id': meta['template_id'],
                    'template_width': meta['template_width'],
                    'template_height': meta['template_height'],
                    'template_updated_at': meta['template_updated_at'],
                    'anchors': [
                        {'id': 'title', 'label': '标题', 'role': 'locator', 'x': 124, 'y': 62, 'w': 180, 'h': 32},
                        {'id': 'btn', 'label': '确认', 'role': 'verify', 'x': 356, 'y': 224, 'w': 106, 'h': 40},
                    ],
                })
                controller.save_config(cfg)

                now = time.monotonic()
                controller.camera_ready = True
                controller.last_observed_at = now
                controller.phase = 'waiting_entry'
                controller.ready_at = now - 1.0
                controller.capture_id = 'cap-sg-1'
                controller.fields = {'patient_name': {'value': '张三', 'probability': 1.0}}
                controller.history.record('cap-sg-1', 'qr', 'waiting_entry', controller.fields, {}, '')

                # 1. Wrong screen -> blocked, stays waiting_entry without claiming history
                current_frame['bytes'] = _to_jpeg_bytes(_draw_mock_dialog(different_page=True))
                with mock.patch.object(controller, '_usb_hid_blocker', return_value=''):
                    await controller.press(now, 1)
                self.assertEqual(controller.phase, 'waiting_entry')
                self.assertEqual(controller.reason, 'screen_mismatch')
                self.assertEqual(controller.snapshot()['screen_guard_live']['state'], 'mismatch')

                # 1b. Background live probe in waiting_entry detects target screen return and auto-clears block
                current_frame['bytes'] = _to_jpeg_bytes(_draw_mock_dialog(dialog_origin=(210, 100)))
                controller._sg_last_probe_at = 0.0
                controller._maybe_schedule_screen_guard_probe()
                self.assertIsNotNone(controller._sg_probe_task)
                await controller._sg_probe_task
                self.assertEqual(controller.snapshot()['screen_guard_live']['state'], 'ready')
                self.assertEqual(controller.reason, '')

                # 2. Switch to dragged window (+90, +40) -> passes and enters with shifted coords
                controller.last_observed_at = time.monotonic()
                fake_hid = mock.MagicMock(input_text=mock.AsyncMock(), close_usb_gadget_fds=mock.MagicMock())
                with (
                    mock.patch.object(controller, '_usb_hid_blocker', return_value=''),
                    mock.patch('gadget_msc_printer.intake.controller.usb_lock', return_value=mock.MagicMock()),
                    mock.patch('gadget_msc_printer.intake.controller.HidOutput', return_value=fake_hid),
                ):
                    await controller.press(time.monotonic(), 2)
                    self.assertIsNotNone(controller.entry_task)
                    await controller.entry_task
                self.assertEqual(controller.phase, 'complete')
                controller._maybe_schedule_screen_guard_probe()
                self.assertEqual(controller.snapshot()['screen_guard_live']['state'], '')
                fake_hid.input_text.assert_awaited_once()
                args = fake_hid.input_text.await_args.args
                self.assertEqual(args[0], '张三')
                self.assertAlmostEqual(args[1], 240 + 90, delta=3)
                self.assertAlmostEqual(args[2], 120 + 40, delta=3)
            finally:
                await controller.close()


if __name__ == '__main__':
    unittest.main()
