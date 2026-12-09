import unittest
from types import SimpleNamespace
from unittest import mock

from gadget_msc_printer.intake.hid import HidOutput, KeyboardFeedbackError
from gadget_msc_printer.intake.pinyin import to_pinyin
from gadget_msc_printer.hid_runtime.hid_output import HidOutput as Base, KEY, KEY_CAPSLOCK, KEY_NUMLOCK


class ConfiguredCaseTests(unittest.IsolatedAsyncioTestCase):
    def output(self, caps):
        output = object.__new__(HidOutput)
        output._wait_caps = mock.AsyncMock(return_value=caps)
        output._wait_numlock = mock.AsyncMock(return_value=True)
        output._refresh_usb_keyboard_led = mock.AsyncMock()
        output._press_key = mock.AsyncMock()
        return output

    async def test_ascii_preserves_mixed_case_for_either_caps_state(self):
        for caps in (False, True):
            output = self.output(caps)
            with mock.patch('gadget_msc_printer.intake.hid.asyncio.sleep', new=mock.AsyncMock()):
                await output.type_ascii('aB12')
            keys = []
            for character in 'aB12':
                modifier, code = KEY[character]
                if caps and character.isalpha(): modifier ^= 2
                keys.append(mock.call(modifier, code))
            self.assertEqual(output._press_key.await_args_list, keys)

    async def test_patient_id_is_not_forced_uppercase_and_toggle_is_restored(self):
        output = self.output(True)
        with mock.patch.object(Base, 'input_text', new=mock.AsyncMock()) as base:
            await output.input_text('aB12', 1, 2, 'patient_id')
        base.assert_awaited_once_with('aB12', 1, 2, field='patient_id')
        self.assertEqual(output._press_key.await_args_list, [mock.call(0, KEY_CAPSLOCK)] * 2)

    async def test_pinyin_uses_caps_feedback_and_preserves_mixed_case_and_space(self):
        for initial_caps in (False, True):
            with self.subTest(initial_caps=initial_caps):
                caps = initial_caps
                emitted = []
                output = self.output(initial_caps)
                output.click = mock.AsyncMock()
                output.select_all = mock.AsyncMock()

                async def press(modifier, code):
                    nonlocal caps
                    if code == KEY_CAPSLOCK:
                        caps = not caps
                    else:
                        self.assertTrue(caps)
                        emitted.append((modifier, code))

                async def feedback(*args, **kwargs):
                    return caps

                output._press_key.side_effect = press
                output._wait_caps.side_effect = feedback
                text = to_pinyin('张三AbC-09', 'syllables')
                self.assertEqual(text, 'zhang sanAbC-09')
                with mock.patch('gadget_msc_printer.intake.hid.asyncio.sleep', new=mock.AsyncMock()):
                    await output.input_text(text, 10, 20, 'patient_name')

                expected = [(KEY[character][0] ^ (2 if character.isalpha() else 0), KEY[character][1])
                            for character in text]
                self.assertEqual(emitted, expected)
                self.assertEqual(caps, initial_caps)
                output.click.assert_awaited_once_with(10, 20)

    async def test_failed_feedback_never_clicks_or_edits_the_field(self):
        output = self.output(None)
        with mock.patch.object(Base, 'input_text', new=mock.AsyncMock()) as base:
            with self.assertRaises(KeyboardFeedbackError): await output.input_text('aB12', 1, 2, 'custom_id')
        base.assert_not_awaited()

    async def test_non_ascii_ensures_numlock_on_and_restores_initial_state(self):
        for initial_numlock in (False, True):
            with self.subTest(initial_numlock=initial_numlock):
                numlock = initial_numlock
                output = self.output(False)
                output.config = SimpleNamespace(non_ascii_mode='alt_numpad_hex')
                entered_with_numlock = None

                async def press(modifier, code):
                    nonlocal numlock
                    if code == KEY_NUMLOCK:
                        numlock = not numlock

                async def wait_numlock(*args, **kwargs):
                    return numlock

                async def base_input(self_obj, text, x, y, field=''):
                    nonlocal entered_with_numlock
                    entered_with_numlock = numlock

                output._press_key.side_effect = press
                output._wait_numlock.side_effect = wait_numlock
                with (mock.patch('gadget_msc_printer.intake.hid.asyncio.sleep', new=mock.AsyncMock()),
                      mock.patch.object(Base, 'input_text', new=base_input)):
                    await output.input_text('周安楠', 10, 20, 'patient_name')
                self.assertTrue(entered_with_numlock)
                self.assertEqual(numlock, initial_numlock)

    async def test_non_ascii_failed_numlock_feedback_never_edits_field(self):
        output = self.output(False)
        output.config = SimpleNamespace(non_ascii_mode='alt_numpad_hex')
        output._wait_numlock = mock.AsyncMock(return_value=None)
        with mock.patch.object(Base, 'input_text', new=mock.AsyncMock()) as base:
            with self.assertRaises(KeyboardFeedbackError):
                await output.input_text('周安楠', 10, 20, 'patient_name')
        base.assert_not_awaited()
        self.assertEqual(output._press_key.await_args_list, [mock.call(0, KEY_NUMLOCK)] * 2)

    async def test_absolute_preview_sends_one_unpressed_report_at_actual_click_coordinates(self):
        output = Base(SimpleNamespace(mouse_backend='usb_gadget', screen_width=1920, screen_height=1080))
        output._write_mouse = mock.AsyncMock()
        with mock.patch('gadget_msc_printer.hid_runtime.hid_output.asyncio.sleep', new=mock.AsyncMock()):
            await output.move_absolute(960, 271)
            preview = output._write_mouse.await_args_list[:]
            self.assertEqual(preview, [mock.call(0, 16392, 8229)])
            output._write_mouse.reset_mock()
            await output.click(960, 271)
        self.assertEqual(output._write_mouse.await_args_list, [preview[0], mock.call(1, 16392, 8229), preview[0]])


if __name__ == '__main__': unittest.main()
