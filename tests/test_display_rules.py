"""Check the display rules the monitor window draws from."""

import unittest
from unittest.mock import patch

from monitor_app import service_focus, session_display, usage_display, window_geometry
from monitor_app.antigravity_hook import AntigravityStatus
from monitor_app.claude_status import ClaudeStatus
from monitor_app.claude_usage import ClaudeUsage, ClaudeWindow
from monitor_app.monitor_preferences import Preferences
from monitor_app.session_tree import SessionRow

COLORS = {"low": "#low", "action": "#action", "text": "#text", "muted": "#muted"}


class SessionDisplayTests(unittest.TestCase):
    def test_activity_text_follows_state_and_age(self):
        with patch.object(session_display.time, "time", return_value=10_000.0):
            for state, age, expected in (
                ("working", 0, "작업 중"),
                ("working", 30, "작업 중"),
                ("working", 150, "작업 중 (2분 전 활동)"),
                ("waiting", 30, "방금 응답 요청"),
                ("waiting", 7300, "2시간째 응답 대기"),
                ("approval_required", 150, "승인 필요"),
                ("done", 30, "방금 완료"),
                ("error", 150, "2분 전 완료"),
                ("idle", 30, "방금 활동"),
                ("idle", 3700, "1시간 전 활동"),
            ):
                with self.subTest(state=state, age=age):
                    updated_at = 10_000.0 - age if age else 0.0
                    self.assertEqual(session_display.activity_text(state, updated_at, "session.input", "ko"), expected)
            self.assertEqual(session_display.activity_text("idle", 0.0, "session.input", "ko"), "")
            self.assertEqual(session_display.activity_text("working", 9_850.0, "session.input", "en"), "Working · 2m ago")

    def test_attention_rows_keep_only_rows_that_need_an_answer(self):
        rows = tuple(SessionRow(state, title=state) for state in
                     ("working", "waiting", "done", "approval_required", "error", "idle", "folder"))
        self.assertEqual([row.state for row in session_display.attention_rows(rows)], ["waiting", "approval_required"])

    def test_mix_color_moves_from_the_first_color_toward_the_second(self):
        self.assertEqual(session_display.mix_color("#000000", "#ffffff", 0), "#000000")
        self.assertEqual(session_display.mix_color("#000000", "#ffffff", 1), "#ffffff")
        self.assertEqual(session_display.mix_color("#102030", "#304050", .5), "#203040")
        self.assertEqual(session_display.mix_color("#000000", "#ffffff", .5), "#808080")

    def test_badges_put_waiting_first_then_work_then_unread_completions(self):
        long_name = "a-very-long-project-name"
        for status, expected in (
            (ClaudeStatus(), ("idle", "대기 중", "#muted")),
            (ClaudeStatus(working_count=1, latest_title="monitor"), ("working", "monitor", "#text")),
            (ClaudeStatus(working_count=2, latest_title="monitor"), ("working", "2개 세션", "#text")),
            (ClaudeStatus(working_count=1, waiting_count=1, latest_title="monitor"), ("waiting", "승인 필요 · monitor", "#low")),
            (ClaudeStatus(waiting_count=2, latest_title="monitor"), ("waiting", "승인 필요 2건", "#low")),
            (ClaudeStatus(working_count=1, unread_done_count=2), ("working", "완료 2건 확인", "#action")),
            (ClaudeStatus(unread_done_count=1), ("done", "완료", "#action")),
            (ClaudeStatus(unread_done_count=3, latest_title=long_name), ("done", "3건 · a-very-long-pro…", "#action")),
            (ClaudeStatus(working_count=1, latest_title="sixteen-letters!"), ("working", "sixteen-letters!", "#text")),
            (ClaudeStatus(working_count=1, latest_title="seventeen-letters"), ("working", "seventeen-lette…", "#text")),
        ):
            with self.subTest(status=status):
                self.assertEqual(session_display.cl_badge_appearance(status, COLORS, "ko"), expected)
        for status, expected in (
            (AntigravityStatus(), ("idle", "대기 중", "#muted")),
            (AntigravityStatus(working_count=1, latest_title="monitor"), ("working", "monitor", "#text")),
            (AntigravityStatus(waiting_count=1, latest_title="monitor"), ("waiting", "승인 필요 · monitor", "#low")),
            (AntigravityStatus(unread_done_count=1, latest_title="monitor"), ("done", "monitor", "#action")),
            (AntigravityStatus(unread_done_count=1, latest_error=True), ("error", "오류", "#low")),
            (AntigravityStatus(unread_done_count=2, latest_error=True, latest_title="monitor"), ("error", "2건 · monitor", "#low")),
        ):
            with self.subTest(status=status):
                self.assertEqual(session_display.ag_badge_appearance(status, COLORS, "ko"), expected)


class UsageDisplayTests(unittest.TestCase):
    def test_claude_quotas_list_only_reported_windows_and_refill_after_reset(self):
        with patch.object(usage_display.time, "time", return_value=1_000.0):
            self.assertEqual(usage_display.claude_quotas(ClaudeUsage()), [])
            weekly_only = usage_display.claude_quotas(ClaudeUsage(seven_day=ClaudeWindow(46, 5_000.0)))
            self.assertEqual([(quota.duration_minutes, quota.remaining, quota.resets_at) for quota in weekly_only],
                             [(10080, 54, 5000)])
            both = usage_display.claude_quotas(ClaudeUsage(ClaudeWindow(85, 900.0), ClaudeWindow(46, 5_000.0)))
            self.assertEqual([(quota.duration_minutes, quota.remaining) for quota in both], [(300, 100), (10080, 54)])

    def test_usage_is_stale_without_quotas_or_after_thirty_minutes(self):
        quotas = usage_display.claude_quotas(ClaudeUsage(ClaudeWindow(10, 0.0)))
        with patch.object(usage_display.time, "time", return_value=10_000.0):
            self.assertTrue(usage_display.claude_usage_is_stale(ClaudeUsage(saved_at=10_000.0), []))
            self.assertFalse(usage_display.claude_usage_is_stale(ClaudeUsage(saved_at=10_000.0 - 1_800), quotas))
            self.assertTrue(usage_display.claude_usage_is_stale(ClaudeUsage(saved_at=10_000.0 - 1_801), quotas))

    def test_stale_message_says_when_usage_was_last_saved(self):
        self.assertEqual(usage_display.stale_message(ClaudeUsage(), "ko").splitlines(),
                         ["Claude 사용량 갱신 필요", "저장된 사용량이 없습니다.", "Claude에서 대화하면 자동으로 채워집니다."])
        with patch("monitor_app.claude_usage.time.time", return_value=10_000.0):
            lines = usage_display.stale_message(ClaudeUsage(saved_at=10_000.0 - 3_600), "ko").splitlines()
        self.assertEqual(lines[0], "Claude 사용량 갱신 필요")
        self.assertTrue(lines[1].startswith("마지막 갱신: 1시간 전 ("), lines[1])
        self.assertEqual(lines[2:], ["옵션의 사용량 갱신 주기마다, 그리고 Claude 응답이 끝날 때 자동으로 갱신됩니다.",
                                     "↻ 버튼을 누르면 바로 다시 조회합니다."])

    def test_last_refresh_uses_the_newest_successful_sample(self):
        window = ClaudeWindow(10, 0.0)
        with patch("monitor_app.claude_usage.time.time", return_value=100.0):
            self.assertEqual(usage_display.last_refresh_message(ClaudeUsage(), 0.0, "ko"), "아직 사용량 갱신 기록 없음")
            # A saved time without any usage window is not a successful sample.
            self.assertEqual(usage_display.last_refresh_message(ClaudeUsage(saved_at=95.0), 0.0, "ko"), "아직 사용량 갱신 기록 없음")
            self.assertEqual(usage_display.last_refresh_message(ClaudeUsage(window, saved_at=90.0), 0.0, "ko"), "10초 전 갱신")
            self.assertEqual(usage_display.last_refresh_message(ClaudeUsage(window, saved_at=90.0), 94.0, "en"), "Updated 6s ago")

    def test_low_quota_switches_to_the_warning_color_at_twenty_percent(self):
        self.assertEqual(usage_display.quota_color(21, "#accent"), "#accent")
        self.assertEqual(usage_display.quota_color(20, "#accent"), "#d53670")
        self.assertEqual(usage_display.quota_color(0, "#accent"), "#d53670")

    def test_gpt_status_text_prefers_errors_then_demo_then_loading(self):
        def status(**overrides):
            state = {"last_error": "", "has_usage": True, "demo": False, "loading": False, **overrides}
            return usage_display.gpt_status_text("ko", **state)

        self.assertIsNone(status())
        self.assertEqual(status(loading=True), "사용량 확인 중…")
        self.assertEqual(status(has_usage=False), "사용량 확인 중…")
        self.assertEqual(status(demo=True), "데모 화면 · 실제 사용량이 아닙니다")
        self.assertEqual(status(demo=True, loading=True), "데모 화면 · 실제 사용량이 아닙니다")
        self.assertEqual(status(demo=True, has_usage=False), "사용량 확인 중…")
        self.assertEqual(status(last_error="boom", demo=True).splitlines(),
                         ["사용량 조회 오류 · 자동 재시도 중지", "이전 조회값 표시 중", "boom", "↻ 눌러 다시 조회"])
        self.assertEqual(status(last_error="boom", has_usage=False).splitlines(),
                         ["사용량 조회 오류 · 자동 재시도 중지", "boom", "↻ 눌러 다시 조회"])


class WindowGeometryTests(unittest.TestCase):
    def test_body_fits_its_content_when_the_work_area_has_room(self):
        fitted = window_geometry.fit_height(300, 60, 100, 0, 1000, None)
        self.assertEqual(fitted, window_geometry.FittedHeight(300, 100, False))
        self.assertEqual(fitted.window_height(60), 360)

    def test_tall_content_scrolls_inside_the_work_area(self):
        self.assertEqual(window_geometry.fit_height(2000, 60, 100, 0, 1000, None),
                         window_geometry.FittedHeight(840, 100, True))

    def test_window_near_the_bottom_moves_up_to_keep_its_minimum_height(self):
        self.assertEqual(window_geometry.fit_height(300, 60, 950, 0, 1000, None),
                         window_geometry.FittedHeight(140, 800, True))
        self.assertEqual(window_geometry.fit_height(300, 60, -50, 0, 1000, None).top, 0)
        # A short body near the bottom moves up only as far as it needs.
        self.assertEqual(window_geometry.fit_height(50, 60, 950, 0, 1000, None),
                         window_geometry.FittedHeight(50, 890, False))

    def test_work_area_shorter_than_the_minimum_height_still_gets_a_body(self):
        self.assertEqual(window_geometry.fit_height(300, 60, 0, 0, 100, None),
                         window_geometry.FittedHeight(40, 0, True))

    def test_height_chosen_by_the_user_wins_over_content_height(self):
        self.assertEqual(window_geometry.fit_height(300, 60, 100, 0, 1000, 260),
                         window_geometry.FittedHeight(200, 100, True))
        self.assertEqual(window_geometry.fit_height(300, 60, 100, 0, 1000, 500),
                         window_geometry.FittedHeight(440, 100, False))
        # A chosen height smaller than the window chrome still leaves one body pixel.
        self.assertEqual(window_geometry.fit_height(300, 60, 100, 0, 1000, 50),
                         window_geometry.FittedHeight(1, 100, True))

    def test_window_dragged_off_the_work_area_returns_to_its_right_edge(self):
        self.assertEqual(window_geometry.visible_x(500, 300, 0, 1600), 500)
        self.assertEqual(window_geometry.visible_x(-260, 300, 0, 1600), -260)
        self.assertEqual(window_geometry.visible_x(-261, 300, 0, 1600), 1270)
        self.assertEqual(window_geometry.visible_x(1560, 300, 0, 1600), 1560)
        self.assertEqual(window_geometry.visible_x(1561, 300, 0, 1600), 1270)
        self.assertEqual(window_geometry.visible_x(1570, 2000, 0, 1600), 0)

    def test_first_start_goes_to_the_right_side_of_the_primary_display(self):
        displays = ((0, 25, 1680, 1050), (1680, 0, 3600, 1080))
        self.assertEqual(window_geometry.initial_geometry(Preferences(), displays, demo=False), (1346, 165, 304))
        # A display shorter than the usual top offset still shows the whole starting window.
        self.assertEqual(window_geometry.initial_geometry(Preferences(), ((0, 0, 800, 150),), demo=False),
                         (466, 67, 304))

    def test_saved_position_and_width_are_used_on_the_display_that_holds_them(self):
        displays = ((0, 25, 1680, 1050), (1680, 0, 3600, 1080))
        saved = Preferences(window_x=2000, window_y=300, window_width=500)
        self.assertEqual(window_geometry.initial_geometry(saved, displays, demo=False), (2000, 300, 500))
        # A display that is gone sends the window back to the primary one.
        self.assertEqual(window_geometry.initial_geometry(saved, displays[:1], demo=False), (1150, 165, 500))
        # A saved width wider than the display is cut to it.
        wide = Preferences(window_x=10, window_y=40, window_width=2400)
        self.assertEqual(window_geometry.initial_geometry(wide, displays[:1], demo=False), (10, 40, 1680))

    def test_demo_ignores_the_saved_position_and_width(self):
        saved = Preferences(window_x=200, window_y=300, window_width=500)
        self.assertEqual(window_geometry.initial_geometry(saved, ((0, 25, 1680, 1050),), demo=True), (1346, 165, 304))

    def test_work_area_is_the_display_holding_the_point_or_the_closest_one(self):
        displays = ((0, 25, 1680, 1050), (1680, 0, 3600, 1080))
        self.assertEqual(window_geometry.nearest_work_area(1700, 500, displays), displays[1])
        self.assertEqual(window_geometry.nearest_work_area(100, 10, displays), displays[0])
        self.assertEqual(window_geometry.nearest_work_area(5000, 2000, displays), displays[1])


class ServiceFocusTests(unittest.TestCase):
    def test_windows_matches_the_foreground_process_path(self):
        for path, service in (
            (r"C:\Apps\Claude.exe", "claude"),
            (r"C:\Apps\Antigravity.exe", "antigravity"),
            (r"C:\WindowsApps\OpenAI.Codex_26_x64\app\ChatGPT.exe", "codex"),
            (r"C:\WindowsApps\OpenAI.ChatGPT_1_x64\app\ChatGPT.exe", None),
            (r"C:\WindowsApps\OpenAI.Codex_26_x64\app\resources\codex.exe", None),
            (r"C:\Windows\explorer.exe", None),
            ("", None),
        ):
            with self.subTest(path=path):
                self.assertEqual(service_focus.focused_service(path, windows=True), service)

    def test_macos_matches_the_app_executable_name(self):
        for executable, service in (
            ("Claude", "claude"), ("Antigravity", "antigravity"), ("ChatGPT", "codex"), ("Codex", "codex"),
            ("Finder", None), ("Claude.exe", None), ("", None), (None, None),
        ):
            with self.subTest(executable=executable):
                self.assertEqual(service_focus.focused_service(executable, windows=False), service)


if __name__ == "__main__":
    unittest.main()
