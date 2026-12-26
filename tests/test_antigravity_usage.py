"""Verify Antigravity CLI quota parsing and the noninteractive probe lifecycle."""
import json
import os
import signal
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from unittest.mock import patch

from monitor_app import antigravity_cli, antigravity_usage
from monitor_app.antigravity_usage import AntigravityQuota, fetch_antigravity_usage, parse_antigravity_usage
from monitor_app.cli_discovery import PROBE_ENV


def usage_result(*buckets, name="Gemini Models"):
    return {"command": {"name": "usage", "data": {"groups": [{"name": name, "buckets": list(buckets)}]}}}


def bucket(bucket_id, window, fraction, **fields):
    return {"id": bucket_id, "window": window, "remaining_fraction": fraction, **fields}


class AntigravityQuotaTests(unittest.TestCase):
    def test_reads_group_windows_in_display_order(self):
        timestamp = "2026-12-13T16:00:15Z"
        result = usage_result(bucket("3p-weekly", "weekly", 1), bucket("3p-5h", "5h", 0),
                              name="Claude and GPT models")
        groups = result["command"]["data"]["groups"]
        groups.append({"name": "Gemini Models", "buckets": [
            bucket("gemini-weekly", "weekly", 0.77),
            bucket("gemini-5h", "5h", 0.488, reset_time=timestamp),
        ]})
        reset = datetime(2026, 12, 13, 16, 0, 15, tzinfo=timezone.utc).timestamp()

        self.assertEqual(parse_antigravity_usage(result), [
            AntigravityQuota("gemini", 300, 49, reset),
            AntigravityQuota("gemini", 10080, 77, None),
            AntigravityQuota("claude_gpt", 300, 0, None),
            AntigravityQuota("claude_gpt", 10080, 100, None),
        ])

    def test_partial_usage_skips_unknown_ids_and_unavailable_limits(self):
        result = usage_result(
            bucket("future-daily", "daily", 0.5),
            bucket("gemini-weekly", "daily", 0.33),
            bucket("gemini-weekly", "weekly", None, remaining_count=20),
            bucket("3p-weekly", "weekly", 0.50, disabled=True),
            bucket("gemini-5h", "5h", 0.18, reset_time="2026-12-13T16:00:15"),
            None,
        )
        self.assertEqual(parse_antigravity_usage(result), [AntigravityQuota("gemini", 300, 18, None)])

    def test_ignores_invalid_fractions(self):
        for fraction in (None, True, "0.5", -0.001, 1.001, float("inf"), float("nan")):
            with self.subTest(fraction=fraction):
                self.assertEqual(parse_antigravity_usage(usage_result(bucket("gemini-5h", "5h", fraction))), [])

    def test_reads_fractional_offset_timestamp(self):
        result = usage_result(bucket("gemini-5h", "5h", 0.5, reset_time="2026-12-14T01:00:15.123456789+09:00"))
        reset = datetime(2026, 12, 13, 16, 0, 15, 123456, tzinfo=timezone.utc).timestamp()
        self.assertEqual(parse_antigravity_usage(result), [AntigravityQuota("gemini", 300, 50, reset)])

    def test_requires_an_official_usage_result(self):
        for data in (None, {"groups": []}, {"command": {"name": "usage", "data": {"groups": "unavailable"}}}):
            with self.subTest(data=data):
                self.assertEqual(parse_antigravity_usage(data), [])


class AntigravityQuotaProbeTests(unittest.TestCase):
    def setUp(self):
        self.executable = self.enter_patch("find_agy_executable", return_value="agy-test")
        self.start = self.enter_patch("subprocess.Popen")
        self.process = self.start.return_value
        self.process.returncode = 0
        self.process.pid = 1234
        self.kill = self.process.kill if os.name == "nt" else self.enter_patch("os.killpg")
        self.stdout = json.dumps(usage_result(bucket("gemini-5h", "5h", 0.5))).encode()
        self.process.communicate.return_value = (self.stdout, None)

    def enter_patch(self, name, **kwargs):
        patcher = patch(f"monitor_app.antigravity_usage.{name}", **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_runs_only_the_usage_command_without_interactive_streams(self):
        self.assertEqual(fetch_antigravity_usage(), [AntigravityQuota("gemini", 300, 50, None)])
        args, options = self.start.call_args
        self.assertEqual(args, (["agy-test", "usage", "--json"],))
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        self.assertEqual(options["stdout"], subprocess.PIPE)
        self.assertEqual(options["stderr"], subprocess.DEVNULL)
        workdir = Path(options["cwd"])
        self.assertTrue(workdir.name.startswith("ai-cli-monitor-agy-"))
        self.assertFalse(workdir.exists())
        self.assertEqual(options["env"][PROBE_ENV], "1")
        self.assertEqual(options["env"]["AGY_CLI_DISABLE_AUTO_UPDATE"], "true")
        self.assertEqual(options["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(options["start_new_session"], os.name != "nt")

    @unittest.skipUnless(os.name == "nt", "Windows bundle DLL path")
    def test_windows_bundle_restores_its_dll_directory_if_the_cli_does_not_start(self):
        with patch.object(antigravity_cli.sys, "_MEIPASS", "bundle-directory", create=True), \
             patch("ctypes.windll.kernel32.SetDllDirectoryW") as set_directory:
            def fail_in_clean_environment(*args, **kwargs):
                set_directory.assert_called_once_with(None)
                raise FileNotFoundError

            self.start.side_effect = fail_in_clean_environment
            self.assertEqual(fetch_antigravity_usage(), [])
            self.assertEqual([entry.args for entry in set_directory.call_args_list], [(None,), ("bundle-directory",)])

    def test_missing_or_failed_cli_has_no_sample(self):
        self.executable.return_value = None
        self.assertEqual(fetch_antigravity_usage(), [])
        self.start.assert_not_called()

        self.executable.return_value = "agy-test"
        self.start.side_effect = FileNotFoundError
        self.assertEqual(fetch_antigravity_usage(), [])

        self.start.side_effect = None
        self.process.returncode = 1
        self.assertEqual(fetch_antigravity_usage(), [])

        self.process.returncode = 0
        self.process.communicate.return_value = (b"{malformed json", None)
        self.assertEqual(fetch_antigravity_usage(), [])

    def test_already_canceled_read_does_not_launch_cli(self):
        cancel = Event()
        cancel.set()
        self.assertEqual(fetch_antigravity_usage(cancel=cancel), [])
        self.start.assert_not_called()

    def test_cancellation_kills_and_reaps_the_child(self):
        cancel = Event()

        def cancel_while_waiting(*, timeout):
            if self.kill.called:
                return b"", None
            cancel.set()
            raise subprocess.TimeoutExpired("agy usage", timeout)

        self.process.communicate.side_effect = cancel_while_waiting
        self.assertEqual(fetch_antigravity_usage(cancel=cancel), [])
        self.assert_child_terminated()
        self.process.communicate.assert_called_with(timeout=antigravity_usage._CLEANUP_TIMEOUT)
        self.assertEqual(self.process.communicate.call_count, 2)

    def test_deadline_kills_and_reaps_the_child(self):
        self.enter_patch("time.monotonic", side_effect=[0.0, 0.0, antigravity_usage._COMMAND_TIMEOUT])
        self.process.communicate.side_effect = [
            subprocess.TimeoutExpired("agy usage", antigravity_usage._COMMAND_TIMEOUT), (b"", None),
        ]
        self.assertEqual(fetch_antigravity_usage(), [])
        self.assert_child_terminated()
        self.assertEqual(self.process.communicate.call_count, 2)

    def assert_child_terminated(self):
        if os.name == "nt":
            self.kill.assert_called_once_with()
        else:
            self.kill.assert_called_once_with(self.process.pid, signal.SIGKILL)
