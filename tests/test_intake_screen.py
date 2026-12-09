import io
import unittest

from PIL import Image
from gadget_msc_printer.intake.report_activity import notification
from gadget_msc_printer.intake.screen import (
    frame_image,
    png_preview,
    qr_notification,
    render,
    required_values,
    screen_guard_badge,
)


class ScreenTests(unittest.TestCase):
    def state(self):
        return dict(phase='waiting_entry', mode='auto', report_enabled=True, ip_address='198.51.100.173',
                    required_fields=['ward'], field_labels={'ward': '病区'}, fields={'ward': {'value': 'A12'}},
                    report={'upload_enabled': True, 'counts': {'uploaded': 1}})

    def test_landscape_black_background_and_framebuffer_mapping(self):
        state = self.state()
        logical = render(state)
        self.assertEqual(logical.size, (552, 368))
        self.assertEqual(logical.getpixel((0, 0)), (0, 0, 0))
        physical = frame_image(state, 270)
        self.assertEqual(physical.size, (368, 552))
        self.assertEqual(physical.rotate(270, expand=True).tobytes(), logical.tobytes())

    def test_report_notification_does_not_replace_recognition_area(self):
        before = self.state()
        first = render(before, now=100)
        for stage in ('uploading', 'uploaded', 'retry_wait'):
            with self.subTest(stage=stage):
                status = {**before, 'report': {'upload_enabled': True, 'activity': {'status': stage, 'updated_at': 99}}}
                second = render(status, now=100)
                self.assertEqual(first.crop((0, 0, 552, 288)).tobytes(), second.crop((0, 0, 552, 288)).tobytes())
                self.assertEqual(first.crop((0, 336, 220, 368)).tobytes(), second.crop((0, 336, 220, 368)).tobytes())
                self.assertNotEqual(first.crop((300, 336, 552, 368)).tobytes(), second.crop((300, 336, 552, 368)).tobytes())
                changed_ip = {**status, 'ip_address': '10.3.20.78'}
                self.assertEqual(second.tobytes(), render(changed_ip, now=100).tobytes())
                self.assertNotEqual(first.tobytes(), second.tobytes())

    def test_required_fields_only_are_paged_in_config_order(self):
        state = self.state()
        state['fields'] = {f'field_{index}': {'value': index} for index in range(5)}
        state['required_fields'] = ['field_2', 'field_0', 'field_3']
        self.assertEqual(required_values(state), [('field_2', '2'), ('field_0', '0'), ('field_3', '3')])
        self.assertNotEqual(render(state, field_page=0).tobytes(), render(state, field_page=1).tobytes())
        self.assertEqual(render(state, field_page=0).tobytes(), render(state, field_page=2).tobytes())
        changed = {**state, 'fields': {**state['fields'], 'field_1': {'value': 'do not display'}}}
        self.assertEqual(render(state).tobytes(), render(changed).tobytes())
        entering = {**state, 'phase': 'entering'}
        self.assertEqual(render(entering).tobytes(), render({**entering, 'fields': {}}).tobytes())

    def test_notifications_expire_and_do_not_replay_old_queue_counts(self):
        status = self.state()
        self.assertEqual(notification(status, 100), '')
        report = status['report']
        report.update(upload_enabled=False, received_at=98)
        self.assertEqual(notification(status, 100), 'receiving')
        self.assertEqual(notification(status, 104), 'receiving')
        self.assertEqual(notification(status, 105), '')
        report.update(upload_enabled=True, activity={'status': 'uploaded', 'updated_at': 99})
        self.assertEqual(notification(status, 100), 'success')
        self.assertEqual(notification(status, 110), 'success')
        self.assertEqual(notification(status, 111), '')
        report['activity'] = {'status': 'retry_wait', 'updated_at': 99}
        self.assertEqual(notification(status, 100), 'failed')
        report['activity'] = {'status': 'awaiting_selection', 'updated_at': 99}
        self.assertEqual(notification(status, 100), 'awaiting_selection')
        report['activity'] = {
            'status': 'exhausted',
            'last_error': '当前报告已审核，无法上传！请取消审核后，再重新上传',
            'updated_at': 99,
        }
        self.assertEqual(notification(status, 100), 'audited')
        report['activity'] = {
            'status': 'exhausted',
            'last_error': '未匹配到申请单，已转入服务端待人工匹配',
            'updated_at': 99,
        }
        self.assertEqual(notification(status, 100), 'unmatched')
        report['activity'] = {'status': 'uploading', 'updated_at': 99}
        self.assertEqual(notification(status, 120), 'uploading')
        self.assertEqual(notification({**status, 'report_enabled': False}, 100), '')

    def test_authenticated_preview_payload_is_a_png_in_physical_dimensions(self):
        with Image.open(io.BytesIO(png_preview(self.state()))) as picture:
            self.assertEqual(picture.size, (368, 552))
            self.assertEqual(picture.format, 'PNG')

    def test_qr_scanning_popup_only_shows_in_qr_mode_and_coexists_with_report_toast(self):
        ocr_state = self.state()
        self.assertEqual(qr_notification({**ocr_state, 'qr_scanning': True}, 100), '')
        self.assertEqual(
            render(ocr_state, now=100).tobytes(),
            render({**ocr_state, 'qr_scanning': True}, now=100).tobytes(),
        )

        qr_idle = {**ocr_state, 'source_mode': 'qr_api', 'enabled': True, 'qr_scanning': False}
        self.assertEqual(qr_notification(qr_idle, 100), '')
        self.assertEqual(qr_notification({**qr_idle, 'phase': 'recognizing'}, 100), '')
        self.assertEqual(qr_notification({**qr_idle, 'qr_scanning': True}, 100), 'scanning')
        self.assertEqual(qr_notification({**qr_idle, 'qr_scanning': False, 'qr_scan_started_at': 99.9}, 100), '')
        self.assertEqual(qr_notification({**qr_idle, 'enabled': False, 'qr_scanning': True}, 100), '')
        self.assertEqual(qr_notification({**qr_idle, 'phase': 'entering', 'qr_scanning': True}, 100), '')
        self.assertEqual(qr_notification({**qr_idle, 'phase': 'exception', 'reason': 'camera_unavailable', 'qr_scanning': True}, 100), '')

        idle_img = render(qr_idle, now=100)
        scanning_img = render({**qr_idle, 'qr_scanning': True}, now=100)
        # Main recognition area stays intact; bottom-left changes while bottom-right IP area stays intact
        self.assertEqual(idle_img.crop((0, 0, 552, 288)).tobytes(), scanning_img.crop((0, 0, 552, 288)).tobytes())
        self.assertNotEqual(idle_img.crop((0, 290, 248, 368)).tobytes(), scanning_img.crop((0, 290, 248, 368)).tobytes())
        self.assertEqual(idle_img.crop((320, 290, 552, 368)).tobytes(), scanning_img.crop((320, 290, 552, 368)).tobytes())

        # Coexistence with bottom-right report upload toast leaves a clean black gap between the two popups
        both_state = {
            **qr_idle,
            'qr_scanning': True,
            'report': {'upload_enabled': True, 'activity': {'status': 'uploading', 'updated_at': 99}},
        }
        both_img = render(both_state, now=100)
        self.assertEqual(idle_img.crop((0, 0, 552, 288)).tobytes(), both_img.crop((0, 0, 552, 288)).tobytes())
        # Gap column x=246 at y=310 (middle of toast height) must be pure black (no overlap)
        self.assertEqual(both_img.getpixel((246, 310)), (0, 0, 0))
        # Portrait orientation also renders cleanly with a black gap between popups
        portrait = render(both_state, size=(368, 552), now=100)
        self.assertEqual(portrait.getpixel((164, 500)), (0, 0, 0))

    def test_screen_guard_top_badge_and_alert_banner_coexist_with_qr_and_report_toasts(self):
        base = {
            **self.state(),
            'source_mode': 'qr_api',
            'qr_scanning': True,
            'screen_guard_enabled': True,
            'report': {'upload_enabled': True, 'activity': {'status': 'uploading', 'updated_at': 99}},
        }
        self.assertEqual(screen_guard_badge({**base, 'phase': 'waiting_paper', 'screen_guard_live': {'state': 'ready'}}), '')
        ready_state = {**base, 'screen_guard_live': {'state': 'ready'}}
        self.assertEqual(screen_guard_badge(ready_state), 'ready')
        blocked_state = {**base, 'reason': 'screen_mismatch', 'screen_guard_live': {'state': 'mismatch'}}
        self.assertEqual(screen_guard_badge(blocked_state), 'mismatch_blocked')
        checking_state = {**base, 'reason': 'screen_checking', 'screen_guard_live': {'state': 'checking'}}
        self.assertEqual(screen_guard_badge(checking_state), 'checking')

        plain_img = render(base, now=100)
        ready_img = render(ready_state, now=100)
        blocked_img = render(blocked_state, now=100)
        checking_img = render(checking_state, now=100)

        # Top-right header area (y=10..36) shows the live screen-guard badge without touching bottom toasts (y=288..368).
        self.assertNotEqual(plain_img.crop((340, 8, 530, 38)).tobytes(), ready_img.crop((340, 8, 530, 38)).tobytes())
        self.assertEqual(plain_img.crop((0, 288, 552, 368)).tobytes(), ready_img.crop((0, 288, 552, 368)).tobytes())
        self.assertEqual(plain_img.crop((0, 288, 552, 368)).tobytes(), blocked_img.crop((0, 288, 552, 368)).tobytes())

        # Blocked state renders red alert banner in y=100..134 while preserving patient card area (y=148..270).
        self.assertNotEqual(ready_img.crop((24, 100, 528, 134)).tobytes(), blocked_img.crop((24, 100, 528, 134)).tobytes())
        self.assertEqual(ready_img.crop((24, 148, 528, 270)).tobytes(), blocked_img.crop((24, 148, 528, 270)).tobytes())
        # Checking state renders distinct blue banner/title.
        self.assertNotEqual(blocked_img.crop((24, 42, 528, 134)).tobytes(), checking_img.crop((24, 42, 528, 134)).tobytes())


if __name__ == '__main__': unittest.main()
