"""Reuse verified keyboard feedback while preserving each configured field's exact case."""
import asyncio

from ..hid_runtime.hid_output import HidOutput as BaseHidOutput, KEY, KEY_CAPSLOCK, HID_CHAR_DELAY_SECONDS


class KeyboardFeedbackError(RuntimeError):
    pass


class HidOutput(BaseHidOutput):
    async def input_text(self, text, x, y, field=''):
        needs_feedback = all(char in KEY for char in text) and any(char.isascii() and char.isalpha() for char in text)
        if not needs_feedback:
            await super().input_text(text, x, y, field=field)
            return
        toggles = 0
        try:
            # Always solicit fresh host feedback before touching this field.
            await self._refresh_usb_keyboard_led()
            for _ in range(2):
                self._led_state = None
                await self._press_key(0, KEY_CAPSLOCK)
                toggles += 1
                caps = await self._wait_caps(timeout=.7)
                if caps is None: raise KeyboardFeedbackError('keyboard_led_unverified')
                if caps: break
            else:
                raise KeyboardFeedbackError('keyboard_caps_unverified')
            await super().input_text(text, x, y, field=field)
        finally:
            if toggles % 2:
                await self._press_key(0, KEY_CAPSLOCK)
            self._led_state = None

    async def type_ascii(self, text):
        caps = await self._wait_caps() if any(char.isascii() and char.isalpha() for char in text) else False
        if caps is None: raise KeyboardFeedbackError('keyboard_led_unavailable')
        for character in text:
            modifier, code = KEY[character]
            if caps and character.isascii() and character.isalpha(): modifier ^= 0x02
            await self._press_key(modifier, code)
            await asyncio.sleep(HID_CHAR_DELAY_SECONDS)
