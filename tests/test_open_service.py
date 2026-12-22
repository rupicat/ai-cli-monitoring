"""Verify the Stream Deck launch command allowlist and its operating-system routing."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from monitor_app.os_integration import open_service as integration
from monitor_app.os_integration import windows_open_service as windows


class OpenServiceTests(unittest.TestCase):
    def test_commands_accept_only_one_known_provider(self):
        with patch.object(integration, "open_service", return_value=True) as open_app:
            self.assertIsNone(integration.open_service_command(["--demo"]))
            self.assertEqual(integration.open_service_command(["--open-service"]), 2)
            self.assertEqual(integration.open_service_command(["--open-service", "claude", "--demo"]), 2)
            self.assertEqual(integration.open_service_command(["--open-service", ".."]), 2)
            self.assertEqual(integration.open_service_command(["--open-service", "codex"]), 0)
            open_app.assert_called_once_with("codex")
            open_app.return_value = False
            self.assertEqual(integration.open_service_command(["--open-service", "claude"]), 1)

    def test_windows_existing_window_precedes_package_activation(self):
        with patch.object(integration.sys, "platform", "win32"), \
                patch.object(integration, "activate_service", return_value=True) as focus, \
                patch.object(windows, "open_installed_service", return_value=True) as open_app:
            self.assertTrue(integration.open_service("codex"))
            open_app.assert_not_called()
            focus.return_value = False
            self.assertTrue(integration.open_service("codex"))
            open_app.assert_called_once_with("codex")

    def test_windows_package_ids_cannot_be_supplied_by_plugin(self):
        with patch.object(windows, "_activate_package", return_value=True) as activate:
            self.assertFalse(windows.open_installed_service("OpenAI.ChatGPT!App"))
            self.assertTrue(windows.open_installed_service("codex"))
            self.assertTrue(windows.open_installed_service("claude"))
            self.assertEqual([c.args[0] for c in activate.call_args_list],
                             ["OpenAI.Codex_2p2nqsd0c76g0!App", "Claude_pzs8sxrjxfjjc!Claude"])

    def test_windows_antigravity_selects_only_a_verified_install_location(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"LOCALAPPDATA": directory}):
            target = Path(directory) / "Programs/antigravity/Antigravity.exe"
            target.parent.mkdir(parents=True)
            target.touch()
            with patch.object(windows.os, "startfile", create=True) as start:
                self.assertTrue(windows.open_installed_service("antigravity"))
                start.assert_called_once_with(str(target))

    def test_public_entrypoint_activates_before_log_wrapping(self):
        from monitor_app import ai_cli_monitor
        with patch.object(ai_cli_monitor.sys, "argv", ["app", "--open-service", "codex"]), \
                patch.object(integration, "open_service", return_value=True), \
                patch("monitor_app.app_logging.run_logged") as logging:
            self.assertEqual(ai_cli_monitor.main(), 0)
            logging.assert_not_called()
