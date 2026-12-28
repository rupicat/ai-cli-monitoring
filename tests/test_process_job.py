import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from monitor_app import process_job
from monitor_app import startup_shortcut



class BindChildrenTests(unittest.TestCase):
    def test_failed_setup_closes_only_a_created_job(self):
        for job, set_limit, assign in ((0, False, False), (123, False, False), (123, True, False)):
            with self.subTest(job=job, set_limit=set_limit, assign=assign):
                kernel = Mock()
                kernel.CreateJobObjectW.return_value = job
                kernel.SetInformationJobObject.return_value = set_limit
                kernel.AssignProcessToJobObject.return_value = assign
                with (
                    patch.object(process_job, "os", SimpleNamespace(name="nt")),
                    patch.object(process_job, "_kernel", return_value=kernel),
                    patch.object(process_job, "_job_handle", None),
                    patch.object(process_job.ctypes, "get_last_error", return_value=5, create=True),
                    patch.object(process_job.ctypes, "WinError", return_value=OSError("setup failed"), create=True),
                    self.assertLogs(level="ERROR"),
                ):
                    self.assertFalse(process_job.bind_children())
                    self.assertIsNone(process_job._job_handle)
                if job:
                    kernel.CloseHandle.assert_called_once_with(job)
                else:
                    kernel.CloseHandle.assert_not_called()

    def test_success_keeps_and_reuses_the_job(self):
        kernel = Mock()
        kernel.CreateJobObjectW.return_value = 123
        kernel.SetInformationJobObject.return_value = True
        kernel.AssignProcessToJobObject.return_value = True
        with (
            patch.object(process_job, "os", SimpleNamespace(name="nt")),
            patch.object(process_job, "_kernel", return_value=kernel),
            patch.object(process_job, "_job_handle", None),
        ):
            self.assertTrue(process_job.bind_children())
            self.assertEqual(process_job._job_handle, 123)
            self.assertTrue(process_job.bind_children())
        kernel.CreateJobObjectW.assert_called_once()
        kernel.CloseHandle.assert_not_called()

class LaunchCommandTests(unittest.TestCase):
    def test_source_run_uses_script_and_keeps_options(self):
        with patch.object(sys, "argv", ["C:/app/ai_cli_monitor.pyw", "--demo"]), patch.object(sys, "frozen", False, create=True):
            command = process_job.launch_command()
        self.assertTrue(command[1].endswith("ai_cli_monitor.pyw"))
        self.assertEqual(command[2:], ["--demo"])

    def test_frozen_run_uses_exe_only(self):
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", "C:/app/AI CLI 모니터.exe"):
            self.assertEqual(process_job.launch_command([]), ["C:/app/AI CLI 모니터.exe"])
            self.assertEqual(startup_shortcut.autostart_command(), '"C:/app/AI CLI 모니터.exe"')


    def test_shortcut_prefers_built_exe_next_to_source(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            (Path(tmp) / startup_shortcut.APP_EXE_NAME).write_bytes(b"")
            with patch.object(sys, "argv", [str(Path(tmp) / "ai_cli_monitor.py")]), patch.object(sys, "frozen", False, create=True):
                self.assertEqual(startup_shortcut.autostart_launch_command(), [str(Path(tmp).resolve() / startup_shortcut.APP_EXE_NAME)])


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class StartupShortcutTests(unittest.TestCase):
    def test_enable_creates_shortcut_and_disable_removes_it(self):
        import os
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"APPDATA": tmp}):
            link = startup_shortcut.startup_shortcut()
            self.assertTrue(str(link).startswith(tmp))
            self.assertFalse(startup_shortcut.autostart_enabled())
            shortcut_bytes = b"test shortcut"

            def create_staged_shortcut(command, **_kwargs):
                self.assertEqual(command[:4], ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand"])
                staging, = link.parent.glob("monitor-shortcut-*")
                (staging / link.name).write_bytes(shortcut_bytes)

            with patch.object(startup_shortcut.subprocess, "run", side_effect=create_staged_shortcut) as run:
                startup_shortcut.set_autostart(True)
                self.assertTrue(link.is_file())
                self.assertEqual(link.read_bytes(), shortcut_bytes)
                self.assertTrue(startup_shortcut.autostart_enabled())
                startup_shortcut.set_autostart(False)
                self.assertFalse(link.exists())
                self.assertFalse(startup_shortcut.autostart_enabled())
                run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
