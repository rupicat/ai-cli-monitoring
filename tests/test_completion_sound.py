"""Check which player and sound file the completion sound uses on macOS."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import MagicMock, patch
import wave

from monitor_app.completion_sound import play_alert_sound


class MacSoundTests(unittest.TestCase):
    def test_failed_custom_audio_falls_back_and_closing_terminates_the_player(self):
        with TemporaryDirectory() as folder:
            custom = Path(folder) / "my alert.wav"
            with wave.open(str(custom), "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\0\0" * 8)
            bad_context, default_context = MagicMock(), MagicMock()
            bad_context.__enter__.return_value.wait.return_value = 1
            default_context.__enter__.return_value.wait.return_value = -15
            closing = Event()

            def wait(_duration):
                if spawn.call_count == 2:
                    closing.set()
                return closing.is_set()

            with (patch.object(sys, "platform", "darwin"),
                  patch.object(closing, "wait", side_effect=wait),
                  patch("monitor_app.completion_sound.subprocess.Popen", side_effect=[bad_context, default_context]) as spawn,
                  patch("monitor_app.completion_sound.logging.warning")):
                play_alert_sound("claude", str(custom), closing)
            self.assertEqual(spawn.call_args_list[0].args[0], ["/usr/bin/afplay", str(custom)])
            default = Path(spawn.call_args_list[1].args[0][1])
            self.assertEqual(default.name, "claude.wav")
            self.assertTrue(default.is_file())
            bad_context.__enter__.return_value.terminate.assert_not_called()
            default_context.__enter__.return_value.terminate.assert_called_once()


class BundledSoundTests(unittest.TestCase):
    def test_every_service_and_alert_kind_selects_its_own_playable_wav(self):
        keys = (
            "claude", "claude_low", "claude_reset",
            "codex", "codex_low", "codex_reset",
            "antigravity", "antigravity_low", "antigravity_reset",
        )
        with patch.object(sys, "platform", "win32"), patch("monitor_app.completion_sound._play_windows_wav") as play:
            for key in keys:
                with self.subTest(key=key):
                    play.reset_mock()
                    play_alert_sound(key, "", Event())
                    play.assert_called_once()
                    path, length, _ = play.call_args.args
                    self.assertEqual(path.parent.name, "sounds")
                    self.assertEqual(path.name, f"{key}.wav")
                    self.assertGreater(length, 0)


if __name__ == "__main__":
    unittest.main()
