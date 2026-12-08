import importlib.util
import os
import sys
import unittest
from unittest.mock import patch

try:
    import multiclip
except ModuleNotFoundError:
    _dir = os.path.dirname(os.path.abspath(__file__))
    _candidate = os.path.join(_dir, "multiclip.py")
    if not os.path.exists(_candidate):
        for _fname in os.listdir(_dir):
            if _fname.lower() == "multiclip.py":
                _candidate = os.path.join(_dir, _fname)
                break
    _spec = importlib.util.spec_from_file_location("multiclip", _candidate)
    if _spec is None or _spec.loader is None:
        raise
    multiclip = importlib.util.module_from_spec(_spec)
    sys.modules["multiclip"] = multiclip
    _spec.loader.exec_module(multiclip)


class FakeClipboard:
    def __init__(self, initial_text=""):
        self.text = initial_text
        self.seq = 100

    def paste(self):
        return self.text

    def copy(self, val):
        self.text = val
        self.seq += 1


class TestClipboardRestoration(unittest.TestCase):
    def setUp(self):
        if multiclip.action_lock.locked():
            multiclip.action_lock.release()
        self.addCleanup(
            lambda: multiclip.action_lock.release()
            if multiclip.action_lock.locked()
            else None
        )

        # Isolate ClipStore in every test so clips.json on disk is never touched
        self._save_patcher = patch.object(multiclip.store, "save")
        self.mock_save = self._save_patcher.start()
        self.addCleanup(self._save_patcher.stop)

        orig_slots = dict(multiclip.store.slots)
        self.addCleanup(lambda: setattr(multiclip.store, "slots", orig_slots))
        multiclip.store.slots = {str(i): "" for i in range(multiclip.NUM_SLOTS)}
        multiclip.store.slots["1"] = "initial_slot_1"

    def test_1_successful_restoration(self):
        """1. Copy and restoration both succeed: slot 1 updates, original clipboard
        is restored, deferred 'Saved to slot 1' notification is sent once,
        save_to_slot returns True, and action_lock is released.
        """
        clip = FakeClipboard(initial_text="original_user_clipboard")

        def simulate_ctrl_c(hotkey):
            if hotkey == "ctrl+c":
                clip.copy("copied_selection")

        with patch("multiclip.pyperclip.paste", side_effect=clip.paste), \
             patch("multiclip.pyperclip.copy", side_effect=clip.copy), \
             patch("multiclip._get_clipboard_seq", side_effect=lambda: clip.seq), \
             patch("multiclip.keyboard.release"), \
             patch("multiclip.keyboard.send", side_effect=simulate_ctrl_c), \
             patch("multiclip.notify") as mock_notify:
            result = multiclip.save_to_slot(1)

        self.assertTrue(result)
        self.assertEqual(multiclip.store.get_slot(1), "copied_selection")
        self.assertEqual(clip.text, "original_user_clipboard")
        mock_notify.assert_called_once_with("Saved to slot 1", "copied_selection")
        self.assertFalse(multiclip.action_lock.locked())

    def test_2_restoration_failure_after_retries_when_save_succeeds(self):
        """2. Copy into slot 1 succeeds, but restoration fails across all
        CLIPBOARD_RETRIES attempts: emits a single combined warning clarifying
        that the slot was saved but the clipboard could not be restored,
        returns False, and releases action_lock.
        """
        clip = FakeClipboard(initial_text="original_user_clipboard")
        pre_cleared = False
        restore_attempts = 0

        def copy_failing_on_restore(val):
            nonlocal pre_cleared, restore_attempts
            if not pre_cleared and val == "":
                pre_cleared = True
                clip.copy(val)
                return
            restore_attempts += 1
            raise OSError("OpenClipboard denied during restore")

        def simulate_ctrl_c(hotkey):
            if hotkey == "ctrl+c":
                clip.copy("copied_selection")

        with patch("multiclip.pyperclip.paste", side_effect=clip.paste), \
             patch("multiclip.pyperclip.copy", side_effect=copy_failing_on_restore), \
             patch("multiclip._get_clipboard_seq", side_effect=lambda: clip.seq), \
             patch("multiclip.CLIPBOARD_RETRY_DELAY", 0.001), \
             patch("multiclip.keyboard.release"), \
             patch("multiclip.keyboard.send", side_effect=simulate_ctrl_c), \
             patch("multiclip.notify") as mock_notify:
            result = multiclip.save_to_slot(1)

        self.assertFalse(result)
        self.assertEqual(restore_attempts, multiclip.CLIPBOARD_RETRIES)
        self.assertEqual(multiclip.store.get_slot(1), "copied_selection")
        mock_notify.assert_called_once_with(
            "Saved to slot 1 (clipboard restore failed)",
            "Slot was saved, but your previous clipboard could not be restored",
        )
        self.assertFalse(multiclip.action_lock.locked())

    def test_3_exception_during_ctrl_c_followed_by_restoration_failure(self):
        """3. keyboard.send('ctrl+c') raises RuntimeError AND restoration fails:
        the exact RuntimeError instance propagates with its diagnostic note,
        notify warns of the restoration failure, slot 1 is unchanged, and
        action_lock is released.
        """
        clip = FakeClipboard(initial_text="original_user_clipboard")
        pre_cleared = False
        restore_attempts = 0
        send_error = RuntimeError("SendInput failed")

        def copy_failing_on_restore(val):
            nonlocal pre_cleared, restore_attempts
            if not pre_cleared and val == "":
                pre_cleared = True
                clip.copy(val)
                return
            restore_attempts += 1
            raise OSError("OpenClipboard denied during restore")

        with patch("multiclip.pyperclip.paste", side_effect=clip.paste), \
             patch("multiclip.pyperclip.copy", side_effect=copy_failing_on_restore), \
             patch("multiclip._get_clipboard_seq", side_effect=lambda: clip.seq), \
             patch("multiclip.CLIPBOARD_RETRY_DELAY", 0.001), \
             patch("multiclip.keyboard.release"), \
             patch("multiclip.keyboard.send", side_effect=send_error), \
             patch("multiclip.notify") as mock_notify:
            with self.assertRaises(RuntimeError) as ctx:
                multiclip.save_to_slot(1)

        self.assertIs(ctx.exception, send_error)
        if hasattr(ctx.exception, "__notes__"):
            self.assertIn(
                "Clipboard restoration failed after exhausting retries.",
                ctx.exception.__notes__,
            )
        self.assertEqual(restore_attempts, multiclip.CLIPBOARD_RETRIES)
        self.assertEqual(multiclip.store.get_slot(1), "initial_slot_1")
        mock_notify.assert_called_once_with(
            "Clipboard restore failed",
            "Could not restore your previous clipboard contents",
        )
        self.assertFalse(multiclip.action_lock.locked())

    def test_4_notification_exception_during_cleanup_does_not_hide_ctrl_c_exception(self):
        """4. When keyboard.send('ctrl+c') raises RuntimeError, restoration fails,
        AND notify() itself raises an exception during cleanup:
        - notify() is invoked and raises,
        - the cleanup notification error does NOT replace send_error,
        - the restoration failure note is still attached to send_error,
        - slot 1 is unchanged and action_lock is released.
        """
        clip = FakeClipboard(initial_text="original_user_clipboard")
        pre_cleared = False
        restore_attempts = 0
        send_error = RuntimeError("SendInput failed")

        def copy_failing_on_restore(val):
            nonlocal pre_cleared, restore_attempts
            if not pre_cleared and val == "":
                pre_cleared = True
                clip.copy(val)
                return
            restore_attempts += 1
            raise OSError("OpenClipboard denied during restore")

        with patch("multiclip.pyperclip.paste", side_effect=clip.paste), \
             patch("multiclip.pyperclip.copy", side_effect=copy_failing_on_restore), \
             patch("multiclip._get_clipboard_seq", side_effect=lambda: clip.seq), \
             patch("multiclip.CLIPBOARD_RETRY_DELAY", 0.001), \
             patch("multiclip.keyboard.release"), \
             patch("multiclip.keyboard.send", side_effect=send_error), \
             patch("multiclip.notify", side_effect=RuntimeError("Tray balloon failed")) as mock_notify:
            with self.assertRaises(RuntimeError) as ctx:
                multiclip.save_to_slot(1)

        self.assertIs(ctx.exception, send_error)
        if hasattr(ctx.exception, "__notes__"):
            self.assertIn(
                "Clipboard restoration failed after exhausting retries.",
                ctx.exception.__notes__,
            )
        self.assertEqual(restore_attempts, multiclip.CLIPBOARD_RETRIES)
        self.assertEqual(multiclip.store.get_slot(1), "initial_slot_1")
        mock_notify.assert_called_once_with(
            "Clipboard restore failed",
            "Could not restore your previous clipboard contents",
        )
        self.assertFalse(multiclip.action_lock.locked())

    def test_5_paste_successful_and_restored(self):
        """5. Paste from slot 1 stages slot text onto clipboard, sends ctrl+v while
        slot text is on clipboard, restores original clipboard afterward, emits
        deferred 'Pasted slot 1' notification, returns True, and releases action_lock.
        """
        clip = FakeClipboard(initial_text="original_user_clipboard")
        clipboard_during_ctrl_v = None

        def observe_ctrl_v(hotkey):
            nonlocal clipboard_during_ctrl_v
            if hotkey == "ctrl+v":
                clipboard_during_ctrl_v = clip.text

        with patch("multiclip.pyperclip.paste", side_effect=clip.paste), \
             patch("multiclip.pyperclip.copy", side_effect=clip.copy), \
             patch("multiclip.KEYPRESS_SETTLE_DELAY", 0.001), \
             patch("multiclip.keyboard.release") as mock_release, \
             patch("multiclip.keyboard.send", side_effect=observe_ctrl_v) as mock_send, \
             patch("multiclip.notify") as mock_notify:
            result = multiclip.paste_from_slot(1)

        self.assertTrue(result)
        self.assertEqual(clipboard_during_ctrl_v, "initial_slot_1")
        self.assertEqual(clip.text, "original_user_clipboard")
        mock_send.assert_called_once_with("ctrl+v")
        self.assertEqual(mock_release.call_count, 3)
        mock_notify.assert_called_once_with("Pasted slot 1", "initial_slot_1")
        self.assertFalse(multiclip.action_lock.locked())

    def test_6_paste_exception_during_ctrl_v_followed_by_successful_restoration(self):
        """6. When keyboard.send('ctrl+v') raises an exception after staging slot 1
        onto the clipboard, the finally block still restores the original clipboard,
        propagates the exact exception, suppresses any premature success notification,
        and releases action_lock.
        """
        clip = FakeClipboard(initial_text="original_user_clipboard")
        send_error = RuntimeError("SendInput Ctrl+V failed")

        with patch("multiclip.pyperclip.paste", side_effect=clip.paste), \
             patch("multiclip.pyperclip.copy", side_effect=clip.copy), \
             patch("multiclip.KEYPRESS_SETTLE_DELAY", 0.001), \
             patch("multiclip.keyboard.release"), \
             patch("multiclip.keyboard.send", side_effect=send_error), \
             patch("multiclip.notify") as mock_notify:
            with self.assertRaises(RuntimeError) as ctx:
                multiclip.paste_from_slot(1)

        self.assertIs(ctx.exception, send_error)
        self.assertEqual(clip.text, "original_user_clipboard")
        mock_notify.assert_not_called()
        self.assertFalse(multiclip.action_lock.locked())

    def test_7_paste_restoration_failure_after_retries(self):
        """7. When Ctrl+V is sent but restoring the original clipboard fails across
        all CLIPBOARD_RETRIES attempts, paste_from_slot retries CLIPBOARD_RETRIES
        times, emits a warning clarifying that the paste keystroke was sent but
        restoration failed, returns False, and releases action_lock.
        """
        clip = FakeClipboard(initial_text="original_user_clipboard")
        staged = False
        restore_attempts = 0

        def copy_failing_on_restore(val):
            nonlocal staged, restore_attempts
            if not staged and val == "initial_slot_1":
                staged = True
                clip.copy(val)
                return
            restore_attempts += 1
            raise OSError("OpenClipboard denied during restore")

        with patch("multiclip.pyperclip.paste", side_effect=clip.paste), \
             patch("multiclip.pyperclip.copy", side_effect=copy_failing_on_restore), \
             patch("multiclip.CLIPBOARD_RETRY_DELAY", 0.001), \
             patch("multiclip.KEYPRESS_SETTLE_DELAY", 0.001), \
             patch("multiclip.keyboard.release"), \
             patch("multiclip.keyboard.send") as mock_send, \
             patch("multiclip.notify") as mock_notify:
            result = multiclip.paste_from_slot(1)

        self.assertFalse(result)
        mock_send.assert_called_once_with("ctrl+v")
        self.assertEqual(restore_attempts, multiclip.CLIPBOARD_RETRIES)
        mock_notify.assert_called_once_with(
            "Pasted slot 1 (clipboard restore failed)",
            "Paste keystroke was sent, but your previous clipboard could not be restored",
        )
        self.assertFalse(multiclip.action_lock.locked())

    def test_8_paste_empty_slot(self):
        """8. Attempting to paste from an empty slot (slot 2) notifies that the slot
        is empty, does not read or modify the clipboard or send Ctrl+V, returns False,
        and releases action_lock.
        """
        clip = FakeClipboard(initial_text="original_user_clipboard")

        with patch("multiclip.pyperclip.paste", side_effect=clip.paste) as mock_paste, \
             patch("multiclip.pyperclip.copy", side_effect=clip.copy) as mock_copy, \
             patch("multiclip.keyboard.send") as mock_send, \
             patch("multiclip.notify") as mock_notify:
            result = multiclip.paste_from_slot(2)

        self.assertFalse(result)
        mock_paste.assert_not_called()
        mock_copy.assert_not_called()
        mock_send.assert_not_called()
        self.assertEqual(clip.text, "original_user_clipboard")
        mock_notify.assert_called_once_with("Slot 2 is empty", "Nothing to paste")
        self.assertFalse(multiclip.action_lock.locked())

    def test_9_paste_backup_failure_aborts_before_modifying_clipboard(self):
        """9. When reading the original clipboard fails across all CLIPBOARD_RETRIES
        attempts, paste_from_slot aborts before staging slot text or sending Ctrl+V,
        notifies that backup failed, returns False, and releases action_lock.
        """
        paste_attempts = 0

        def failing_paste():
            nonlocal paste_attempts
            paste_attempts += 1
            raise OSError("OpenClipboard denied during backup read")

        with patch("multiclip.pyperclip.paste", side_effect=failing_paste), \
             patch("multiclip.pyperclip.copy") as mock_copy, \
             patch("multiclip.CLIPBOARD_RETRY_DELAY", 0.001), \
             patch("multiclip.keyboard.send") as mock_send, \
             patch("multiclip.notify") as mock_notify:
            result = multiclip.paste_from_slot(1)

        self.assertFalse(result)
        self.assertEqual(paste_attempts, multiclip.CLIPBOARD_RETRIES)
        mock_copy.assert_not_called()
        mock_send.assert_not_called()
        mock_notify.assert_called_once_with(
            "Slot 1", "Clipboard busy; could not back up clipboard"
        )
        self.assertFalse(multiclip.action_lock.locked())


if __name__ == "__main__":
    unittest.main()
