"""Reuse verified keyboard feedback while preserving each configured field's exact case."""
import asyncio

from ..hid_runtime.hid_output import (
    HidOutput as BaseHidOutput,
    KEY,
    KEY_CAPSLOCK,
    KEY_NUMLOCK,
    HID_CHAR_DELAY_SECONDS,
)


class KeyboardFeedbackError(RuntimeError):
    pass


class HidOutput(BaseHidOutput):
    async def input_text(self, text, x, y, field=''):
        is_ascii = all(char in KEY for char in text)
        needs_caps = is_ascii and any(char.isascii() and char.isalpha() for char in text)
        needs_numlock = (
            bool(text)
            and not is_ascii
            and getattr(getattr(self, 'config', None), 'non_ascii_mode', 'alt_numpad_hex') == 'alt_numpad_hex'
        )
        if not needs_caps and not needs_numlock:
            await super().input_text(text, x, y, field=field)
            return
        if needs_numlock:
            toggles = 0
            try:
                # Windows Alt+Numpad hex Unicode input requires NumLock ON.
                await self._refresh_usb_keyboard_led()
                for _ in range(2):
                    self._led_state = None
                    await self._press_key(0, KEY_NUMLOCK)
                    toggles += 1
                    numlock = await self._wait_numlock(timeout=.7)
                    if numlock is None:
                        raise KeyboardFeedbackError('keyboard_led_unverified')
                    if numlock:
                        break
                else:
                    raise KeyboardFeedbackError('keyboard_numlock_unverified')
                await asyncio.sleep(0.05)
                await super().input_text(text, x, y, field=field)
            finally:
                if toggles % 2:
                    await self._press_key(0, KEY_NUMLOCK)
                self._led_state = None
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
