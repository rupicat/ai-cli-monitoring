import unittest

from monitor_app.codex_app_server import UsageError
from monitor_app.monitor_preferences import Preferences
from monitor_app.codex_refresh import UsagePoller
from monitor_app.monitor_usage import UsageRefreshSchedule, parse_limits, quota_label


class FollowupTests(unittest.TestCase):
    def test_slow_read_does_not_block_or_queue_more_jobs(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from monitor_app.background_status_read import BackgroundStatusRead

        started = Event()
        release = Event()

        def read():
            started.set()
            self.assertTrue(release.wait(2))
            return "snapshot"

        with ThreadPoolExecutor(max_workers=1) as executor:
            reader = BackgroundStatusRead()
            try:
                self.assertIsNone(reader.poll(executor, (1, 0), read))
                self.assertTrue(started.wait(1))
                pending = reader.pending
                self.assertIsNone(reader.poll(executor, (2, 0), read))
                self.assertIs(reader.pending, pending)
            finally:
                release.set()
            pending[0].result(1)
            self.assertEqual(reader.poll(executor, (1, 0), read), "snapshot")

    def test_completed_read_from_an_old_revision_is_discarded(self):
        from concurrent.futures import Future
        from unittest.mock import Mock

        from monitor_app.background_status_read import BackgroundStatusRead

        older = Future()
        newer = Future()
        submit = Mock(side_effect=[older, newer])
        executor = Mock(submit=submit)
        reader = BackgroundStatusRead()
        read = Mock()
        stamp = (1, 0)

        self.assertIsNone(reader.poll(executor, stamp, read, revision=1))
        older.set_result("obsolete")
        self.assertIsNone(reader.poll(executor, stamp, read, revision=2))
        newer.set_result("current")
        self.assertEqual(reader.poll(executor, stamp, read, revision=2), "current")
        self.assertEqual(submit.call_count, 2)

    def test_preferences_stay_unsaved_when_autostart_fails(self):
        from unittest.mock import patch
        from monitor_app.display_options import save_display_options

        with patch("monitor_app.display_options.startup_shortcut.set_autostart", side_effect=OSError("startup read-only")), \
             patch("monitor_app.display_options.update_preferences") as save:
            with self.assertRaises(OSError):
                save_display_options(Preferences(), False, True)
        save.assert_not_called()

    def test_preference_write_failure_rolls_back_autostart(self):
        from unittest.mock import call, patch
        from monitor_app.display_options import save_display_options

        with patch("monitor_app.display_options.startup_shortcut.set_autostart") as startup, \
             patch("monitor_app.display_options.update_preferences", side_effect=OSError("settings read-only")):
            with self.assertRaisesRegex(OSError, "settings read-only"):
                save_display_options(Preferences(), False, True)
        self.assertEqual(startup.call_args_list, [call(True), call(False)])

    def test_popup_stays_on_negative_coordinate_monitor(self):
        from monitor_app.window_geometry import popup_position

        self.assertEqual(popup_position((-240, 500), (340, 450), (-1600, 50, 0, 850)), (-340, 400))


class UsageParsingTests(unittest.TestCase):
    def test_windows_and_remaining(self):
        result = {"rateLimits": {"planType": "pro", "primary": {"usedPercent": 30.2, "windowDurationMins": 300, "resetsAt": 9999999999}, "secondary": {"usedPercent": 90, "windowDurationMins": 10080, "resetsAt": 9999999999}}}
        plan, qs, credits = parse_limits(result)
        self.assertEqual(plan, "PRO")
        self.assertEqual([q.label for q in qs], ["5시간 한도", "1주 한도"])
        self.assertEqual([q.remaining for q in qs], [70, 10])
        self.assertIsNone(credits)

    def test_new_schema_preferred(self):
        result = {"rateLimitsByLimitId": {"codex": {"planType": "plus", "primary": {"usedPercent": 0, "windowDurationMins": 60}}}}
        _, qs, _ = parse_limits(result)
        self.assertEqual(qs[0].remaining, 100)
        self.assertEqual(qs[0].label, "1시간 한도")

    def test_weekly_only_does_not_invent_five_hour_limit(self):
        result = {"rateLimits": {
            "planType": "prolite",
            "primary": {"usedPercent": 29, "windowDurationMins": 10080, "resetsAt": 1793106665},
        }}
        plan, quotas, credits = parse_limits(result)
        self.assertEqual(plan, "PROLITE")
        self.assertEqual([(q.label, q.remaining) for q in quotas], [("1주 한도", 71)])
        self.assertIsNone(credits)

    def test_future_five_hour_limit_appears_when_returned(self):
        # 서버 응답의 순서와 관계없이 5시간 한도와 주간 한도를 함께 표시.
        result = {"rateLimits": {
            "planType": "plus",
            "primary": {"usedPercent": 40, "windowDurationMins": 10080},
            "secondary": {"usedPercent": 20, "windowDurationMins": 300},
        }}
        _, quotas, _ = parse_limits(result)
        self.assertEqual([q.label for q in quotas], ["5시간 한도", "1주 한도"])
        self.assertEqual([q.remaining for q in quotas], [80, 60])

    def test_quota_text_localizes_without_changing_cli_labels(self):
        from unittest.mock import patch

        from monitor_app.monitor_i18n import error_text

        result = {"rateLimits": {
            "primary": {"usedPercent": 20, "windowDurationMins": 300, "resetsAt": 4661},
            "secondary": {"usedPercent": 90},
        }}
        _, (five_hour, secondary), _ = parse_limits(result)
        self.assertEqual((five_hour.label, secondary.label), ("5시간 한도", "추가 한도"))
        self.assertEqual(five_hour.label_for("en"), "5-hour limit")
        self.assertEqual(secondary.label_for("en"), "Additional limit")
        self.assertEqual(secondary.reset_text("ko"), "초기화 시각 미제공")
        with patch("monitor_app.monitor_usage.time.time", return_value=1000):
            self.assertEqual(five_hour.reset_text("en"), "Resets in 1h 1m")
            self.assertEqual(five_hour.reset_label, "1시간 1분 후 초기화")
        with self.assertRaises(UsageError) as missing:
            parse_limits({})
        self.assertEqual(error_text("en", missing.exception), "No displayable Codex usage data was found.")

    def test_bad_data(self):
        with self.assertRaises(UsageError):
            parse_limits({})
        with self.assertRaises(UsageError):
            parse_limits({"rateLimits": {"primary": {"usedPercent": "??"}}})

    def test_credits(self):
        result = {"rateLimits": {"primary": {"usedPercent": 23}, "credits": {"balance": "12.5"}}}
        self.assertEqual(parse_limits(result)[2], "추가 크레딧: 12.5")
        self.assertEqual(quota_label(None, "기본 한도"), "기본 한도")

class CodexDiscoveryTests(unittest.TestCase):
    def test_app_bundled_cli_found_without_path(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        from monitor_app.codex_app_server import find_codex_executable

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "OpenAI" / "Codex" / "bin" / "896a0166b774037a" / "codex.exe"
            target.parent.mkdir(parents=True)
            target.touch()
            with patch("monitor_app.codex_app_server.shutil.which", return_value=None):
                found = find_codex_executable(windows=True, environ={"LOCALAPPDATA": str(root)}, home=root)
            self.assertEqual(found, str(target))

    def test_vscode_cli_fallback(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        from monitor_app.codex_app_server import find_codex_executable

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / ".vscode" / "extensions" / "openai.chatgpt-26.1007.21434-win32-x64" / "bin" / "windows-x86_64" / "codex.exe"
            target.parent.mkdir(parents=True)
            target.touch()
            with patch("monitor_app.codex_app_server.shutil.which", return_value=None):
                found = find_codex_executable(windows=True, environ={"LOCALAPPDATA": str(root)}, home=root)
            self.assertEqual(found, str(target))

    def test_explicit_binary_override(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        from monitor_app.codex_app_server import find_codex_executable

        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "codex.exe"
            target.touch()
            with patch("monitor_app.codex_app_server.shutil.which", return_value=None):
                found = find_codex_executable(
                    windows=True, environ={"AI_CLI_MONITOR_CODEX_BIN": str(target)}, home=Path(tmp),
                )
            self.assertEqual(found, str(target))

    def test_invalid_explicit_binary_override_reports_error_even_when_codex_is_on_path(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        from monitor_app.codex_app_server import find_codex_executable

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            on_path = root / "codex.exe"
            on_path.touch()
            environ = {"AI_CLI_MONITOR_CODEX_BIN": str(root / "missing.exe")}
            with patch("monitor_app.codex_app_server.shutil.which", return_value=str(on_path)):
                with self.assertRaisesRegex(UsageError, "AI_CLI_MONITOR_CODEX_BIN"):
                    find_codex_executable(windows=True, environ=environ, home=root)

    def test_missing_binary_errors(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        from monitor_app.codex_app_server import find_codex_executable

        with TemporaryDirectory() as tmp:
            with patch("monitor_app.codex_app_server.shutil.which", return_value=None):
                with self.assertRaises(UsageError):
                    find_codex_executable(windows=True, environ={"LOCALAPPDATA": tmp}, home=Path(tmp))


    def test_macos_cli_search_preserves_path_and_finds_desktop_install(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from monitor_app.codex_app_server import find_codex_executable

        with TemporaryDirectory() as directory:
            home = Path(directory)
            bin_path = home / "Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
            bin_path.parent.mkdir(parents=True)
            bin_path.touch(mode=0o755)
            env = {"PATH": "/usr/bin"}
            with (patch("monitor_app.codex_app_server.sys.platform", "darwin"),
                  patch("monitor_app.codex_app_server.shutil.which", return_value=None) as which):
                self.assertEqual(find_codex_executable(windows=False, environ=env, home=home), str(bin_path))
            which.assert_called_once_with("codex", path=os.pathsep.join(
                ("/usr/bin", str(home / ".local" / "bin"), "/usr/local/bin", "/opt/homebrew/bin"),
            ))


class PreferencesTests(unittest.TestCase):
    def test_legacy_settings_default_to_english_and_round_trip_korean(self):
        import json
        from dataclasses import asdict, replace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from monitor_app.monitor_preferences import load_preferences, save_preferences

        with TemporaryDirectory() as directory:
            base = Path(directory)
            settings = base / "settings.json"
            original = Preferences(
                theme="cream", refresh_seconds=407, opacity=80, notify_sound=False,
                sound_files={"claude": str(base / "custom.wav")}, window_x=80, window_y=90,
                window_width=304, window_height=500, text_scale=150, session_paging=True,
                gpt_page_size=3, pinned_sessions=("claude-1",), gpt_pinned_sessions=("gpt-1",),
                ag_pinned_sessions=("ag-1",),
            )
            payload = json.loads(json.dumps(asdict(original)))
            payload.pop("language")
            settings.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(load_preferences(settings), original)
            for unknown in ("fr", [], None):
                with self.subTest(unknown=unknown):
                    settings.write_text(json.dumps({**payload, "language": unknown}), encoding="utf-8")
                    self.assertEqual(load_preferences(settings), original)
            updated = replace(original, language="ko")
            save_preferences(updated, settings)
            self.assertEqual(load_preferences(settings), updated)
            saved = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(saved.pop("language"), "ko")
            self.assertEqual(saved, payload)

    def test_optional_sections_default_visible_and_persist_separately(self):
        import json
        from dataclasses import replace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from monitor_app.monitor_preferences import load_preferences, normalize_preferences, save_preferences

        original = normalize_preferences({"language": "ko", "refresh_seconds": 300, "show_gpt_usage": 0})
        self.assertTrue(original.show_claude_usage)
        self.assertTrue(original.show_claude_sessions)
        self.assertTrue(original.show_antigravity_sessions)
        self.assertTrue(original.show_gpt_usage)
        self.assertTrue(original.show_gpt_sessions)
        updated = replace(original, show_claude_usage=False, show_antigravity_sessions=False, show_gpt_sessions=False)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            save_preferences(updated, path)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(load_preferences(path), updated)
        self.assertIs(saved["show_claude_usage"], False)
        self.assertIs(saved["show_gpt_usage"], True)
        self.assertEqual((saved["language"], saved["refresh_seconds"]), ("ko", 300))

    def test_sound_preferences_keep_valid_provider_paths_and_old_mute_setting(self):
        from monitor_app.monitor_preferences import load_preferences, normalize_preferences, save_preferences
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            sound = str(directory / "completion.WAV")
            prefs = normalize_preferences({"notify_sound": False, "quota_warning_percent": 10, "sound_files": {
                "codex": sound, "claude": "relative.wav", "antigravity": 3, "other": sound,
                "codex_low": sound, "antigravity_reset": sound, "other_low": sound,
            }})
            self.assertFalse(prefs.notify_sound)
            self.assertEqual(prefs.sound_files, {"codex": sound, "codex_low": sound, "antigravity_reset": sound})
            self.assertEqual(prefs.quota_warning_percent, 10)
            self.assertEqual(normalize_preferences({}).quota_warning_percent, 20)
            self.assertEqual(normalize_preferences({"quota_warning_percent": 105}).quota_warning_percent, 99)
            self.assertEqual(normalize_preferences({"notify_sound": False}).sound_files, {})
            settings = directory / "settings.json"
            save_preferences(prefs, settings)
            self.assertEqual(load_preferences(settings), prefs)

    def test_default_windows_settings_are_saved_inside_the_application_directory(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        from monitor_app.monitor_preferences import load_preferences, preferences_path, save_preferences

        with (TemporaryDirectory() as tmp, patch("monitor_app.app_storage.sys.platform", "win32"),
              patch("monitor_app.app_storage.application_directory", return_value=Path(tmp))):
            current = Path(tmp) / "data" / "settings.json"
            self.assertEqual(preferences_path(), current)
            self.assertEqual(load_preferences(), Preferences())
            self.assertFalse(current.exists())
            updated = Preferences(theme="cream", refresh_seconds=180, opacity=80, text_scale=130)
            save_preferences(updated)
            self.assertTrue(current.is_file())
            self.assertEqual(load_preferences(), updated)

    def test_update_changes_only_the_named_settings_and_options_leave_the_windows_own_settings(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        from monitor_app.display_options import save_display_options
        from monitor_app.monitor_preferences import load_preferences, save_preferences, update_preferences

        with (TemporaryDirectory() as tmp, patch("monitor_app.app_storage.sys.platform", "win32"),
              patch("monitor_app.app_storage.application_directory", return_value=Path(tmp))):
            save_preferences(Preferences(theme="cream", window_x=5, pinned_sessions=("a",)))
            moved = Preferences(theme="cream", window_x=40, window_y=7, pinned_sessions=("a",))
            self.assertEqual(update_preferences({"window_x": 40, "window_y": 7}), moved)
            self.assertEqual(load_preferences(), moved)
            # The options were opened before the move and the pin, and still hold the old place.
            save_display_options(Preferences(theme="navy", opacity=70, window_x=5), False, False)
            self.assertEqual(load_preferences(), Preferences(theme="navy", opacity=70, window_x=40, window_y=7,
                                                             pinned_sessions=("a",)))

    def test_text_scale_defaults_to_normal_for_missing_or_unsupported_values(self):
        from monitor_app.monitor_preferences import normalize_preferences

        self.assertEqual(normalize_preferences({}).text_scale, 100)
        for value in (None, True, "150", 70, 115, 160):
            with self.subTest(value=value):
                self.assertEqual(normalize_preferences({"text_scale": value}).text_scale, 100)
        for value in (80, 150):
            self.assertEqual(normalize_preferences({"text_scale": value}).text_scale, value)

    def test_explicit_settings_path_does_not_create_project_settings(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        from monitor_app.monitor_preferences import load_preferences, save_preferences

        with (TemporaryDirectory() as tmp,
              patch("monitor_app.monitor_preferences.data_directory", return_value=Path(tmp) / "data")):
            custom = Path(tmp) / "custom.json"
            preferences = Preferences(theme="slate", refresh_seconds=120, opacity=65)
            save_preferences(preferences, custom)
            self.assertEqual(load_preferences(custom), preferences)
            self.assertFalse((Path(tmp) / "data").exists())

    def test_default_preferences_and_bad_json(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from monitor_app.monitor_preferences import load_preferences
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "config.json"
            self.assertEqual(load_preferences(file), Preferences())
            file.write_text("not-json", encoding="utf-8")
            self.assertEqual(load_preferences(file), Preferences())

    def test_preference_save_load(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from monitor_app.monitor_preferences import load_preferences, save_preferences
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "settings" / "settings.json"
            original = Preferences(theme="slate", refresh_seconds=120, opacity=65)
            save_preferences(original, target)
            self.assertEqual(load_preferences(target), original)
            content = target.read_text(encoding="utf-8")
            self.assertNotIn("token", content.lower())

    def test_invalid_preferences_clamped(self):
        from monitor_app.monitor_preferences import normalize_preferences
        self.assertEqual(normalize_preferences(None), Preferences())
        self.assertEqual(normalize_preferences({"theme": "???", "refresh_seconds": -8, "opacity": 7}), Preferences(theme="navy", refresh_seconds=30, opacity=40))
        self.assertEqual(normalize_preferences({"theme": "black", "refresh_seconds": 99999, "opacity": 999}), Preferences(theme="black", refresh_seconds=3600, opacity=100))
        self.assertEqual(normalize_preferences({"theme": "white", "refresh_seconds": "bad", "opacity": True}), Preferences(theme="white", refresh_seconds=60, opacity=100))

    def test_all_themes_have_needed_palette(self):
        from monitor_app.monitor_preferences import THEMES
        needed = {"name", "bg", "border", "text", "muted", "track", "accent", "low", "action", "claude"}
        self.assertEqual(set(THEMES), {"navy", "black", "white", "cream", "slate"})
        self.assertTrue(all(set(palette) == needed for palette in THEMES.values()))



class UsageRefreshScheduleTests(unittest.TestCase):
    def test_common_deadlines_for_startup_periodic_manual_and_changed_interval(self):
        from unittest.mock import Mock, call, patch

        providers = Mock()
        with patch("monitor_app.monitor_usage.time.monotonic", return_value=100) as clock:
            schedule = UsageRefreshSchedule(providers.gpt, providers.claude, 60, antigravity=providers.antigravity)
            schedule.poll()
            clock.return_value = 159
            schedule.poll()
            self.assertEqual(len(providers.mock_calls), 3)
            clock.return_value = 160
            schedule.poll()
            clock.return_value = 170
            schedule.refresh()
            clock.return_value = 229
            schedule.poll()
            self.assertEqual(len(providers.mock_calls), 9)
            clock.return_value = 230
            schedule.poll()
            schedule.set_refresh_seconds(120)
            clock.return_value = 349
            schedule.poll()
            self.assertEqual(len(providers.mock_calls), 12)
            clock.return_value = 350
            schedule.poll()

        self.assertEqual(providers.mock_calls, [
            call.claude.refresh(), call.gpt.refresh(manual=False), call.antigravity.refresh(),
            call.claude.refresh(), call.gpt.refresh(manual=False), call.antigravity.refresh(),
            call.claude.refresh(), call.gpt.refresh(manual=True), call.antigravity.refresh(),
            call.claude.refresh(), call.gpt.refresh(manual=False), call.antigravity.refresh(),
            call.claude.refresh(), call.gpt.refresh(manual=False), call.antigravity.refresh(),
        ])

    def test_antigravity_skips_overlapping_requests_and_keeps_last_success(self):
        from concurrent.futures import Future
        from unittest.mock import Mock
        from monitor_app.antigravity_usage import AntigravityQuota
        from monitor_app.monitor_usage import AntigravityUsageRefresh

        first, second = Future(), Future()
        pool = Mock()
        pool.submit.side_effect = (first, second)
        source = AntigravityUsageRefresh(pool, enabled=True)
        source.refresh()
        source.refresh()
        pool.submit.assert_called_once()
        self.assertTrue(source.loading)
        quotas = [AntigravityQuota("gemini", 300, 78, None)]
        first.set_result(quotas)
        source.poll()
        last_success = source.updated_at
        self.assertGreater(last_success, 0)
        source.refresh()
        second.set_result([])
        source.poll()
        self.assertTrue(source.failed)
        self.assertEqual((source.quotas, source.updated_at), (quotas, last_success))
        source.close()
        self.assertTrue(pool.submit.call_args.kwargs["cancel"].is_set())

    def test_interval_keeps_existing_bounds(self):
        from unittest.mock import Mock

        schedule = UsageRefreshSchedule(Mock(), None, 3)
        self.assertEqual(schedule.refresh_seconds, 30)
        schedule.set_refresh_seconds(9999)
        self.assertEqual(schedule.refresh_seconds, 3600)

    def test_slow_gpt_does_not_block_a_new_claude_refresh(self):
        from queue import Queue
        from threading import Event
        from unittest.mock import Mock, patch
        from monitor_app.claude_usage import ClaudeUsagePoller

        gpt_started, release_gpt = Event(), Event()
        claude_reads = Queue()
        server = Mock(connected=True)

        def slow_gpt():
            gpt_started.set()
            if not release_gpt.wait(3):
                raise AssertionError("GPT probe was not released")
            return {"rateLimits": {"primary": {"usedPercent": 30}}}

        server.read_limits.side_effect = slow_gpt
        gpt = UsagePoller(Queue())
        claude = ClaudeUsagePoller()
        schedule = UsageRefreshSchedule(gpt, claude, 60)
        with patch("monitor_app.codex_refresh.CodexAppServer", return_value=server), \
             patch("monitor_app.claude_usage.refresh_usage_from_cli", side_effect=lambda **_: claude_reads.put(True)):
            claude.start()
            gpt.start()
            try:
                schedule.poll()
                self.assertTrue(gpt_started.wait(1))
                claude_reads.get(timeout=1)
                schedule.refresh()
                claude_reads.get(timeout=1)
                self.assertEqual(server.read_limits.call_count, 1)
            finally:
                release_gpt.set()
                claude.close()
                gpt.close()
                claude.thread.join(1)


class RetryBehaviorTests(unittest.TestCase):
    """연속 실패, 수동 복구 및 정상 주기 복귀를 실제 작업 스레드로 검증."""

    @staticmethod
    def _fake_factory(outcomes):
        import threading
        lock = threading.Lock()
        calls = []
        valid = {"rateLimits": {"planType": "prolite", "primary": {
            "usedPercent": 29, "windowDurationMins": 10080}}}

        class FakeAppServer:
            connected = True

            def open(self):
                return None

            def read_limits(self):
                with lock:
                    calls.append(True)
                    index = len(calls) - 1
                outcome = outcomes[index] if index < len(outcomes) else "ok"
                if outcome == "fail":
                    raise UsageError("서버 테스트 오류")
                return valid

            def close(self):
                return None

        return FakeAppServer, calls

    @staticmethod
    def _until_count(calls, expected, timeout=0.8):
        import time
        deadline = time.monotonic() + timeout
        while len(calls) < expected and time.monotonic() < deadline:
            time.sleep(0.004)
        assert len(calls) >= expected, (len(calls), expected)

    def test_only_gpt_retries_then_pauses_until_the_common_manual_refresh(self):
        from queue import Queue
        from unittest.mock import Mock, patch

        factory, calls = self._fake_factory(["fail", "fail", "ok", "ok"])
        inbox = Queue()
        claude = Mock()
        with patch("monitor_app.codex_refresh.CodexAppServer", factory), patch("monitor_app.codex_refresh.RETRY_SECONDS", 0.02):
            p = UsagePoller(inbox)
            schedule = UsageRefreshSchedule(p, claude, 60)
            p.start()
            try:
                schedule.poll()
                self.assertEqual(inbox.get(timeout=0.5)[0], "error")
                self.assertEqual(len(calls), 2)
                claude.refresh.assert_called_once()
                p.refresh(manual=False)
                schedule.refresh()
                self.assertEqual(inbox.get(timeout=0.5)[0], "loading")
                self.assertEqual(inbox.get(timeout=0.5)[0], "ok")
                p.refresh(manual=False)
                self.assertEqual(inbox.get(timeout=0.5)[0], "ok")
                self.assertEqual(len(calls), 4)
                self.assertEqual(claude.refresh.call_count, 2)
            finally:
                p.close()

    def test_usage_pause_keeps_updating_session_metadata_on_the_same_connection(self):
        from itertools import chain, repeat
        from pathlib import Path
        from queue import Queue
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch

        from monitor_app.codex_hook import record_hook_event
        from monitor_app.codex_session_store import read_codex_data

        inbox, session_names = Queue(), Queue()
        server = Mock(connected=True)
        valid_limits = {"rateLimits": {"primary": {"usedPercent": 29}}}
        server.read_limits.side_effect = chain(repeat({"rateLimits": {}}, 2), repeat(valid_limits))
        first = {"name": "title during retry", "cwd": "C:/fixture", "reasoningEffort": "medium", "model": "fixture"}
        paused = {**first, "name": "title while paused", "reasoningEffort": "high"}
        server.read_thread.side_effect = chain((first,), repeat(paused))

        with TemporaryDirectory() as tmp, patch("monitor_app.codex_refresh.CodexAppServer", return_value=server) as create, \
             patch("monitor_app.codex_refresh.RETRY_SECONDS", 0):
            path = Path(tmp) / "codex-status.json"
            record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": "test"}, path=path)
            poller = UsagePoller(inbox, session_path=path)
            refresh_metadata = poller.thread_metadata.refresh

            def report_refresh(read_thread, status_path):
                refresh_metadata(read_thread, status_path)
                session_names.put(read_codex_data(status_path)["sessions"]["s1"]["name"])

            with patch.object(poller.thread_metadata, "refresh", side_effect=report_refresh), \
                 patch("monitor_app.codex_refresh.logging.exception"):
                poller.start()
                try:
                    poller.refresh(manual=False)
                    self.assertEqual(inbox.get(timeout=2)[0], "error")
                    self.assertEqual(session_names.get(timeout=2), "title during retry")
                    poller.refresh(manual=False)
                    self.assertEqual(session_names.get(timeout=2), "title while paused")
                    self.assertEqual(server.read_limits.call_count, 2)
                    session = read_codex_data(path)["sessions"]["s1"]
                    self.assertEqual((session["name"], session["reasoning_effort"]), ("title while paused", "high"))
                    create.assert_called_once()
                    server.open.assert_called_once()

                    poller.refresh()
                    self.assertEqual(inbox.get(timeout=2)[0], "loading")
                    self.assertEqual(inbox.get(timeout=2)[0], "ok")
                finally:
                    poller.close()

    def test_broken_metadata_transport_is_replaced_while_usage_stays_paused(self):
        from pathlib import Path
        from queue import Queue
        from tempfile import TemporaryDirectory
        from threading import Event
        from unittest.mock import Mock, patch

        from monitor_app.codex_app_server import CodexConnectionError
        from monitor_app.codex_hook import record_hook_event
        from monitor_app.codex_session_store import read_codex_data

        first = Mock(connected=True)
        first.read_limits.return_value = {"rateLimits": {}}
        first.read_thread.side_effect = [
            {"name": "before pipe failure"},
            CodexConnectionError("pipe closed while the process is still running"),
        ]
        disconnected, recovered = Event(), Event()
        first.close.side_effect = disconnected.set
        second = Mock(connected=True)

        def read_after_reconnect(_sid):
            recovered.set()
            return {"name": "after reconnect"}

        second.read_thread.side_effect = read_after_reconnect
        with TemporaryDirectory() as tmp, \
             patch("monitor_app.codex_refresh.CodexAppServer", side_effect=(first, second)) as create, \
             patch("monitor_app.codex_refresh.RETRY_SECONDS", 0):
            path = Path(tmp) / "codex-status.json"
            record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "s1"}, path=path)
            inbox = Queue()
            poller = UsagePoller(inbox, session_path=path)
            with patch("monitor_app.codex_refresh.logging.exception"):
                poller.start()
                try:
                    poller.refresh(manual=False)
                    self.assertEqual(inbox.get(timeout=2)[0], "error")
                    poller.refresh(manual=False)
                    self.assertTrue(disconnected.wait(2))
                    poller.refresh(manual=False)
                    self.assertTrue(recovered.wait(2))
                finally:
                    poller.close()
            self.assertEqual(read_codex_data(path)["sessions"]["s1"]["name"], "after reconnect")
            self.assertEqual(first.read_limits.call_count, 2)
            first.close.assert_called_once()
            second.read_limits.assert_not_called()
            self.assertEqual(create.call_count, 2)

    def test_nonfinite_quota_fields_do_not_stop_the_worker(self):
        from queue import Queue
        from unittest.mock import Mock, patch

        server = Mock(connected=True)
        invalid = {"usedPercent": "Infinity"}
        valid = {"usedPercent": 20, "windowDurationMins": float("inf"), "resetsAt": float("-inf")}
        server.read_limits.side_effect = [
            {"rateLimits": {"primary": invalid}},
            {"rateLimits": {"primary": invalid, "secondary": valid}},
        ]
        inbox = Queue()
        with patch("monitor_app.codex_refresh.CodexAppServer", return_value=server), patch("monitor_app.codex_refresh.RETRY_SECONDS", 0), \
             patch("monitor_app.codex_refresh.logging.exception"):
            poller = UsagePoller(inbox)
            poller.start()
            try:
                poller.refresh(manual=False)
                kind, snapshot = inbox.get(timeout=2)
                self.assertEqual(kind, "ok")
                _, (quota,), _ = snapshot
                self.assertEqual((quota.remaining, quota.duration_minutes, quota.resets_at), (80, None, None))
                self.assertTrue(poller.thread.is_alive())
                self.assertEqual(server.read_limits.call_count, 2)
            finally:
                poller.close()

    def test_first_error_and_retry_success_shows_no_final_error(self):
        import queue
        from unittest.mock import patch
        factory, calls = self._fake_factory(["fail", "ok"])
        inbox = queue.Queue()
        with patch("monitor_app.codex_refresh.CodexAppServer", factory), patch("monitor_app.codex_refresh.RETRY_SECONDS", 0.02):
            p = UsagePoller(inbox)
            p.start()
            try:
                p.refresh(manual=False)
                self._until_count(calls, 2)
                self.assertEqual(inbox.get(timeout=0.5)[0], "ok")
                self.assertTrue(inbox.empty())
            finally:
                p.close()

class WindowPositionTests(unittest.TestCase):
    def test_saved_position_used_only_when_on_screen(self):
        from monitor_app.window_geometry import initial_position
        from monitor_app.monitor_preferences import normalize_preferences
        screen = (-1920, 0, 3840, 1080)
        fallback = (1500, 140)
        self.assertEqual(initial_position(Preferences(), (304, 300), screen, fallback), fallback)
        self.assertEqual(initial_position(Preferences(window_x=-1000, window_y=200), (304, 300), screen, fallback), (-1000, 200))
        self.assertEqual(initial_position(Preferences(window_x=5000, window_y=200), (304, 300), screen, fallback), fallback)
        prefs = normalize_preferences({"window_x": 12, "window_y": True})
        self.assertEqual((prefs.window_x, prefs.window_y), (12, None))


if __name__ == "__main__":
    unittest.main()
