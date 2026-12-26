"""Exercise the Qt main window with its sections: what it shows from its sources and how it starts and stops them."""

import os
import sys
import threading
import time
import unittest
from dataclasses import replace
from unittest.mock import Mock, call, patch

from tests.qt_support import QtTestCase, shown_texts

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QContextMenuEvent, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QToolButton, QToolTip, QWidget

from monitor_app.antigravity_hook import AntigravityStatus
from monitor_app.antigravity_usage import AntigravityQuota
from monitor_app.claude_status import ClaudeStatus
from monitor_app.claude_usage import ClaudeUsage, ClaudeWindow
from monitor_app.codex_status import CodexStatus
from monitor_app.monitor_preferences import MIN_WINDOW_WIDTH, Preferences, load_preferences, save_preferences
from monitor_app.monitor_usage import Quota
from monitor_app.qt import main_window
from monitor_app.qt.main_window import MainWindow
from monitor_app.qt.usage_panel import BAR_HEIGHT, CompactUsage, QuotaCard
from monitor_app.service_focus import ServiceFocus
from monitor_app.session_tree import SessionRow
from monitor_app.usage_display import LOW_QUOTA_COLOR

LEFT = Qt.MouseButton.LeftButton


class MainWindowSectionTests(QtTestCase):
    def setUp(self):
        super().setUp()
        self.fake_sources()
        self.play = self.replace(main_window, "play_alert_sound", Mock())
        self.activate_service = self.replace(main_window, "activate_service", Mock(return_value=True))

    def window(self, prefs=Preferences(language="en"), *, demo=True, notifier=None):
        save_preferences(prefs)
        window = MainWindow(demo=demo, has_tray=True, notifier=notifier)
        self.addCleanup(window.close)
        window.show()
        self.settle()
        return window

    def refresh(self, window):
        window.refresh_display()
        self.settle()

    def shown_names(self, window):
        parts = window.frame.body.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
        return {part.objectName() for part in parts if part.isVisible()}

    @unittest.skipUnless(os.name == "nt" or sys.platform == "darwin", "Native sound platforms")
    def test_quota_and_session_alerts_use_separate_files_on_the_same_queue(self):
        notifier = Mock()
        prefs = Preferences(language="en", notify_sound=True, notify_quota_reset=True)
        window = self.window(prefs, demo=False, notifier=notifier)
        current = Mock(return_value="codex")
        window.watch_completion_focus(current)
        self.sessions.watch_completion_focus.assert_called_once_with(current)
        inputs = dict(claude=ClaudeUsage(), antigravity=[], antigravity_at=0)
        window._quota_notifications.update(prefs, codex=[Quota("", 64, 200, 300)], codex_at=100, **inputs)
        window._quota_notifications.update(prefs, codex=[Quota("", 100, 500, 300)], codex_at=250, **inputs)
        window._queue_completion_sound("codex")
        self.wait_for(lambda: self.play.call_count == 2, "quota and completion sounds")
        self.assertEqual([entry.args[:2] for entry in self.play.call_args_list],
                         [("codex_reset", ""), ("codex", "")])
        notifier.show_quota_notification.assert_called_once()
        notifier.show_notification.assert_not_called()

    def test_sections_follow_the_display_settings(self):
        window = self.window()
        self.assertEqual(self.shown_names(window), {
            "claude_header", "claude_usage", "claude_divider", "claude_sessions", "antigravity_header",
            "antigravity_usage", "antigravity_divider", "antigravity_sessions", "gpt_header", "codex_usage",
            "gpt_divider", "gpt_sessions"})
        window.prefs = replace(window.prefs, show_claude_usage=False, show_antigravity_sessions=False,
                               show_antigravity_usage=False,
                               show_gpt_usage=False, show_gpt_sessions=False)
        self.refresh(window)
        self.assertEqual(self.shown_names(window), {"claude_header", "claude_sessions"})
        self.assertFalse(window.claude_header.findChild(QToolButton, "usage_toggle").isVisible())
        self.assertFalse(window.claude_header.findChild(QLabel, "usage_summary").isVisible())
        window.prefs = replace(window.prefs, show_claude_usage=True, show_claude_sessions=False, show_gpt_usage=True)
        self.refresh(window)  # usage cards without sessions under them need no dividing line
        self.assertEqual(self.shown_names(window), {"claude_header", "claude_usage", "gpt_header", "codex_usage"})
        window.prefs = replace(window.prefs, show_claude_usage=False)
        self.refresh(window)
        self.assertEqual(self.shown_names(window), {"gpt_header", "codex_usage"})

    def test_compact_mode_summarizes_all_services_and_preserves_details(self):
        now = time.time()
        rows = (
            SessionRow("working", "Running title", session_id="running"),
            SessionRow("approval_required", "Waiting title", session_id="waiting"),
            SessionRow("done", "Finished title", session_id="done"),
        )
        soon, later = int(now + 2 * 3600 + 15 * 60 + 40), int(now + 2 * 86400 + 3 * 3600 + 40)
        self.claude_usage.data = ClaudeUsage(ClaudeWindow(10, soon), ClaudeWindow(60, later), saved_at=now)
        self.antigravity_fetch.return_value = [
            AntigravityQuota("gemini", 300, 80, soon),
            AntigravityQuota("claude_gpt", 300, 95, now + 600),
            AntigravityQuota("gemini", 10080, 90, now + 86400),
            AntigravityQuota("claude_gpt", 10080, 55, later),
        ]
        self.sessions.cl_status = ClaudeStatus(items=rows)
        self.sessions.ag_status = AntigravityStatus(items=rows)
        self.sessions.gpt_status = CodexStatus(items=rows)
        prefs = Preferences(language="en", collapsed_usage=("antigravity",))
        window = self.window(prefs, demo=False)
        window._inbox.put(("ok", ("", [Quota("", 70, soon, 300), Quota("", 45, later, 10080)], None)))
        self.wait_for(lambda: self.antigravity_fetch.called and not window._antigravity_usage.loading)
        self.refresh(window)

        window.apply_preferences(replace(window.prefs, compact_mode=True))
        services = (
            (window.claude_header, window.usage.claude, window.claude_divider, window.claude_list, (90, 40)),
            (window.antigravity_header, window.usage.antigravity, window.antigravity_divider, window.antigravity_list,
             (80, 55)),
            (window.gpt_header, window.usage.codex, window.gpt_divider, window.gpt_list, (70, 45)),
        )
        for header, usage, divider, sessions, remaining in services:
            compact = usage.findChild(CompactUsage)
            self.assertTrue(compact.isVisible())
            self.assertFalse(header.usage_summary.isVisible())
            self.assertFalse(header.usage_toggle.isVisible())
            self.assertFalse(any(card.isVisible() for card in usage.findChildren(QuotaCard)))
            self.assertTrue(divider.isVisible())
            self.assertLess(usage.y(), divider.y())
            self.assertLess(divider.y(), sessions.y())
            for row, percent, reset in zip(compact.rows, remaining, ("2h 15m", "2d 3h")):
                self.assertTrue(row.isVisible())
                self.assertIn(f"{percent}%", row.amount.text())
                self.assertIn(reset, row.reset.text())
                self.assertEqual(row.bar.remaining, percent)
                self.assertLess(row.bar.height(), BAR_HEIGHT)
            self.assertEqual(sessions.badge.text(), "Waiting 1 · Working 1 · Done 1")
            self.assertEqual(sessions.rows_in_view(), ())

        window.apply_preferences(replace(window.prefs, language="ko", text_scale=150))
        self.refresh(window)
        self.assertEqual(window.frame.layout_geometry()[2], MIN_WINDOW_WIDTH)
        for _, usage, _, _, _ in services:
            compact = usage.findChild(CompactUsage)
            for row, reset in zip(compact.rows, ("2시간 15분", "2일 3시간")):
                label = row.reset
                self.assertIn(reset, label.text())
                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
        window.apply_preferences(replace(window.prefs, language="en", text_scale=prefs.text_scale))

        window.toggle_attention()
        self.assertEqual([row.title for row in window.claude_list.visible_rows], ["Waiting title"])
        self.assertTrue(all(not usage.isVisible() and not divider.isVisible()
                            for _, usage, divider, _, _ in services))
        window.toggle_attention()
        window.apply_preferences(replace(window.prefs, compact_mode=False))
        self.assertIn("claude_usage", self.shown_names(window))
        self.assertNotIn("antigravity_usage", self.shown_names(window))
        self.assertEqual(window.prefs.collapsed_usage, ("antigravity",))
        self.assertGreater(len(window.claude_list.visible_rows), 1)

    def test_claude_limit_reasons_show_in_full_and_compact_views_without_attention(self):
        now = time.time()
        self.sessions.cl_status = ClaudeStatus(items=(
            SessionRow("idle", "Limited", session_id="quota", idle_reason="quota_exhausted", updated_at=now),
            SessionRow("idle", "Throttled", session_id="rate", idle_reason="rate_limited", updated_at=now),
            SessionRow("working", "Running", session_id="work", updated_at=now),
        ))
        window = self.window(Preferences(language="ko", text_scale=150))
        labels = ("사용 한도 소진 · 초기화 대기", "요청 제한")
        self.assertTrue(set(labels).issubset(shown_texts(window.claude_list)))
        self.assertTrue(window.attention_button.isHidden())
        window.apply_preferences(replace(window.prefs, compact_mode=True))
        self.refresh(window)
        badge = window.claude_list.badge
        self.assertEqual(window.frame.layout_geometry()[2], MIN_WINDOW_WIDTH)
        self.assertEqual(badge.text().splitlines()[1:], list(labels))
        self.assertGreaterEqual(badge.height(), badge.heightForWidth(badge.width()))
        self.assertTrue(window.attention_button.isHidden())
        self.sessions.cl_status = ClaudeStatus(items=self.sessions.cl_status.items[:1])
        self.refresh(window)
        self.assertEqual(badge.text(), labels[0])
        self.assertGreaterEqual(badge.contentsRect().width(), badge.fontMetrics().horizontalAdvance(labels[0]))
        self.assertLess(badge.contentsRect().height(), badge.fontMetrics().lineSpacing() * 2)
        self.sessions.cl_status = ClaudeStatus()
        self.refresh(window)
        self.assertEqual(badge.text(), "대기 중")

    def test_codex_and_antigravity_share_the_idle_reason_display(self):
        self.sessions.gpt_status = CodexStatus(items=(
            SessionRow("idle", "Codex", session_id="gpt-limit", idle_reason="quota_exhausted"),
        ))
        self.sessions.ag_status = AntigravityStatus(items=(
            SessionRow("idle", "Antigravity", session_id="agy-limit", idle_reason="rate_limited"),
        ))
        window = self.window()
        reason = "Usage limit reached · Waiting for reset"
        self.assertIn(reason, shown_texts(window.gpt_list))
        self.assertIn("Rate limited", shown_texts(window.antigravity_list))
        window.apply_preferences(replace(window.prefs, compact_mode=True))
        self.refresh(window)
        self.assertEqual(window.gpt_list.badge.text(), reason)
        self.assertEqual(window.antigravity_list.badge.text(), "Rate limited")
        self.assertTrue(window.attention_button.isHidden())

    def test_compact_mode_uses_one_small_window_and_restores_the_regular_layout(self):
        positions = {
            "claude": (15, 25, 350, 440),
            "antigravity": (370, 25, 350, 440),
            "codex": (15, 465, 350, 260),
        }
        for mode in ("integrated", "split"):
            with self.subTest(mode=mode):
                prefs = Preferences(language="en", window_mode=mode, window_x=80, window_y=50,
                                    window_width=450, window_height=540, window_auto_height=False,
                                    split_window_rectangles=positions)
                window = self.window(prefs, demo=False)
                frames = window._views.active_frames()
                before = tuple(frame.layout_geometry() for frame in frames)
                window.apply_preferences(replace(window.prefs, compact_mode=True))
                self.settle()
                self.assertEqual(window._views.active_frames(), (window.frame,))
                self.assertEqual(window.frame.layout_geometry()[2], MIN_WINDOW_WIDTH)
                self.assertLess(window.frame.layout_geometry()[3], 540)
                self.assertIsNone(window.frame.requested_height)
                if mode == "split":
                    self.assertTrue(all(not frame.isVisible() for frame in frames))
                window.frame.placed.emit({"window_x": 300, "window_width": MIN_WINDOW_WIDTH})
                self.assertEqual(window.prefs.window_x, prefs.window_x)
                window.apply_preferences(replace(window.prefs, compact_mode=False))
                self.settle()
                self.assertEqual(window._views.active_frames(), frames)
                self.assertEqual(tuple(frame.layout_geometry() for frame in frames), before)
                self.assertEqual(load_preferences().window_width, prefs.window_width)
                window.close()

    def test_compact_mode_uses_the_options_window_source_monitor(self):
        displays = ((0, 0, 1280, 1000), (-1440, 70, 0, 930))
        positions = {"claude": (20, 100, 400, 350), "antigravity": (-210, 150, 400, 400), "codex": (460, 100, 400, 350)}
        prefs = Preferences(language="en", window_mode="split", window_x=410, window_y=100, window_width=450,
                            split_window_rectangles=positions)
        with (patch("monitor_app.qt.window_frame.work_areas", return_value=displays),
              patch("monitor_app.qt.window_dock_controller.work_areas", return_value=displays)):
            window = self.window(prefs, demo=False)
            source = window._views.frames["antigravity"]
            self.assertEqual(source.work_area(), displays[1])
            before = tuple(frame.layout_geometry() for frame in window._views.active_frames())
            window.show_options(source)
            self.assertIs(window.options.parentWidget(), source)
            window.options._close_saved(replace(window.prefs, compact_mode=True))
            self.settle()
            self.assertEqual(window._views.active_frames(), (window.frame,))
            x, y, width, _ = window.frame.layout_geometry()
            self.assertEqual((x, y, width), (-MIN_WINDOW_WIDTH, 150, MIN_WINDOW_WIDTH))
            self.assertEqual(window.frame.work_area(), displays[1])
            self.assertEqual(load_preferences().window_x, prefs.window_x)
            window.apply_preferences(replace(window.prefs, compact_mode=False))
            self.assertEqual(tuple(frame.layout_geometry() for frame in window._views.active_frames()), before)

    def test_saved_split_mode_uses_an_enabled_service_monitor_when_starting_compact(self):
        displays = ((0, 0, 1280, 1000), (-1440, 70, 0, 930))
        prefs = Preferences(language="en", window_mode="split", compact_mode=True, window_x=410, window_y=100,
                            show_claude_usage=False, show_claude_sessions=False,
                            split_window_rectangles={"claude": (20, 100, 400, 350),
                                                     "antigravity": (-500, 150, 400, 400)})
        with patch("monitor_app.qt.window_frame.work_areas", return_value=displays):
            window = self.window(prefs, demo=False)
            self.assertEqual(window._views.active_frames(), (window.frame,))
            self.assertEqual(window.frame.layout_geometry()[:3], (-500, 150, MIN_WINDOW_WIDTH))
            self.assertEqual(window.frame.work_area(), displays[1])

    def test_compact_antigravity_usage_distinguishes_loading_from_failure(self):
        prefs = Preferences(language="en", window_mode="split", compact_mode=True)
        window = self.window(prefs, demo=False)
        self.assertEqual(window._views.active_frames(), (window.frame,))
        panel = window.usage
        compact = panel.antigravity.findChild(CompactUsage)
        panel.show_antigravity([], "en", loading=True, failed=False, updated_at=0)
        panel.show_compact("antigravity", "en", enabled=True)
        self.assertEqual(compact.status.text(), "Loading…")
        panel.show_antigravity([], "en", loading=False, failed=True, updated_at=0)
        panel.show_compact("antigravity", "en", enabled=True)
        self.assertEqual(compact.status.text(), "Unavailable")
        self.assertTrue(compact.toolTip())
        self.assertTrue(all(not row.isVisible() for row in compact.rows))

    def test_usage_cards_collapse_independently_and_keep_sessions_visible(self):
        for source, status_class in (("cl", ClaudeStatus), ("ag", AntigravityStatus), ("gpt", CodexStatus)):
            session = SessionRow("done", f"{source} session", session_id=source)
            setattr(self.sessions, f"{source}_status", status_class(items=(session,)))
        window = self.window()
        expanded = self.shown_names(window)
        sections = (
            (window.claude_header, "claude_usage", "claude_divider"),
            (window.antigravity_header, "antigravity_usage", "antigravity_divider"),
            (window.gpt_header, "codex_usage", "gpt_divider"),
        )
        for header, usage, divider in sections:
            with self.subTest(provider=header.objectName()):
                toggle = header.findChild(QToolButton, "usage_toggle")
                summary = header.findChild(QLabel, "usage_summary")
                self.assertTrue(toggle.isVisible())
                self.assertFalse(summary.isVisible())
                expanded_name = toggle.accessibleName()
                self.assertTrue(expanded_name.strip())

                QTest.mouseClick(toggle, LEFT)
                self.settle()

                self.assertEqual(self.shown_names(window), expanded - {usage, divider})
                self.assertTrue({"cl session", "ag session", "gpt session"}.issubset(shown_texts(window.frame)))
                self.assertTrue(summary.isVisible())
                self.assertTrue(summary.text().strip())
                if header is window.antigravity_header:
                    self.assertEqual(summary.text(), "5h 92% · 1w 48%")
                self.assertTrue(toggle.accessibleName().strip())
                self.assertNotEqual(toggle.accessibleName(), expanded_name)

                QTest.mouseClick(toggle, LEFT)
                self.settle()

                self.assertEqual(self.shown_names(window), expanded)
                self.assertFalse(summary.isVisible())
                self.assertEqual(toggle.accessibleName(), expanded_name)

    def test_collapsed_usage_controls_fit_at_minimum_window_width(self):
        # Qt's offscreen plugin can start without system fonts on Windows.
        if os.name == "nt" and not QFontDatabase.families():
            fonts = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Fonts")
            for filename in ("malgun.ttf", "malgunbd.ttf"):
                font_id = QFontDatabase.addApplicationFont(os.path.join(fonts, filename))
                if font_id >= 0:
                    self.addCleanup(QFontDatabase.removeApplicationFont, font_id)
        text_scale = 150 if QFontDatabase.families() else 100
        for language in ("en", "ko"):
            with self.subTest(language=language):
                window = self.window(Preferences(language=language, window_width=MIN_WINDOW_WIDTH,
                                                 text_scale=text_scale,
                                                 collapsed_usage=("claude", "antigravity", "codex")))
                viewport = window.frame.scroll.viewport()
                self.assertEqual(window.frame.width(), MIN_WINDOW_WIDTH)
                for header in (window.claude_header, window.antigravity_header, window.gpt_header):
                    for part_type, name in ((QLabel, "usage_summary"), (QToolButton, "usage_toggle")):
                        part = header.findChild(part_type, name)
                        self.assertTrue(part.isVisible())
                        self.assertGreater(part.width(), 0)
                        left = part.mapTo(viewport, QPoint()).x()
                        self.assertGreaterEqual(left, 0, (header.objectName(), name))
                        self.assertLessEqual(left + part.width(), viewport.width(), (header.objectName(), name))
                window.close()

    def test_collapsed_usage_is_restored_when_the_window_reopens(self):
        now = time.time()
        self.claude_usage.data = ClaudeUsage(ClaudeWindow(7, now + 3600), ClaudeWindow(32, now + 86400), now)
        window = self.window(demo=False)
        QTest.mouseClick(window.claude_header.findChild(QToolButton, "usage_toggle"), LEFT)
        self.settle()
        window.close()

        restored = self.window(load_preferences(), demo=False)
        summary = restored.claude_header.findChild(QLabel, "usage_summary")
        self.assertTrue(summary.isVisible())
        self.assertEqual(summary.text(), "5h 93% · 1w 68%")
        names = self.shown_names(restored)
        self.assertFalse({"claude_usage", "claude_divider"}.intersection(names))
        self.assertTrue({"claude_sessions", "antigravity_usage", "codex_usage"}.issubset(names))

    def test_antigravity_cards_refresh_and_stop_when_usage_is_disabled(self):
        self.antigravity_fetch.return_value = [
            AntigravityQuota("gemini", 300, 92, time.time() + 7200),
            AntigravityQuota("claude_gpt", 10080, 100, None),
        ]
        window = self.window(Preferences(language="en", show_antigravity_sessions=False), demo=False)
        self.wait_for(lambda: self.antigravity_fetch.called)
        self.wait_for(lambda: not window._antigravity_usage.loading)
        self.refresh(window)
        names = self.shown_names(window)
        self.assertIn("antigravity_usage", names)
        self.assertNotIn("antigravity_divider", names)
        self.assertTrue({"Gemini", "Claude / GPT", "92%", "100%"}.issubset(shown_texts(window.usage.antigravity)))
        self.assertNotIn("Reset time unavailable", shown_texts(window.usage.antigravity))
        window.apply_preferences(replace(window.prefs, show_antigravity_usage=False))
        window.refresh_usage()
        self.refresh(window)
        self.assertNotIn("antigravity_header", self.shown_names(window))
        self.antigravity_fetch.assert_called_once()

    def test_saved_quota_threshold_recolors_existing_cards_for_all_services(self):
        reset_at = int(time.time()) + 3600
        self.claude_usage.data = ClaudeUsage(ClaudeWindow(85, reset_at), saved_at=time.time())
        self.antigravity_fetch.return_value = [AntigravityQuota("gemini", 300, 15, reset_at)]
        window = self.window(demo=False)
        window._inbox.put(("ok", ("", [Quota("", 15, reset_at, 300)], None)))
        self.wait_for(lambda: self.antigravity_fetch.called and not window._antigravity_usage.loading)
        self.refresh(window)
        sections = (window.usage.claude, window.usage.codex, window.usage.antigravity)
        cards = [next(card for card in section.findChildren(QuotaCard) if card.bar.remaining == 15)
                 for section in sections]
        for threshold in (20, 10, 15):
            window.apply_preferences(replace(window.prefs, quota_warning_percent=threshold))
            for card, accent in zip(cards, ("claude", "accent", "action"), strict=True):
                expected = LOW_QUOTA_COLOR if threshold >= 15 else window._colors()[accent]
                self.assertEqual(card.bar.color, expected)
                self.assertIn(expected, card.value.styleSheet())
                self.assertIn(expected, card.unit.styleSheet())
        self.play.assert_not_called()

    def test_window_grows_with_its_sections(self):
        window = self.window(Preferences(language="en", show_gpt_usage=False, show_gpt_sessions=False,
                                         show_antigravity_sessions=False))
        short = window.frame.height()
        window.prefs = replace(window.prefs, show_antigravity_sessions=True, show_gpt_sessions=True)
        self.refresh(window)
        self.assertGreater(window.frame.height(), short)

    def test_attention_filter_leaves_only_the_sessions_waiting_for_the_user(self):
        first = SessionRow("done", "Same title", "First completion", updated_at=19, session_id="a", level=1, pinned=True)
        second = replace(first, session_id="b", prompt="Second completion", pinned=False)
        waiting = SessionRow("waiting", "Claude permission", session_id="cl-wait", level=1)
        self.sessions.cl_status = ClaudeStatus(working_count=1, waiting_count=1, unread_done_count=2, items=(
            SessionRow("folder", "Folder", folder_key="/work"),
            SessionRow("working", "Busy worker", session_id="busy", level=1),
            SessionRow("working", "Another worker", session_id="busy2", level=1),
            SessionRow("folder", "Review", folder_key="/review"), first, second, waiting,
        ))
        self.sessions.ag_status = AntigravityStatus(waiting_count=1, items=(
            SessionRow("waiting", "Antigravity permission", session_id="ag-wait"),
        ))
        self.sessions.gpt_status = CodexStatus(items=(
            SessionRow("working", "Automatic review", session_id="auto"),
            SessionRow("waiting", "Codex question", session_id="question"),
            SessionRow("approval_required", "Codex approval", session_id="approval"),
        ))
        window = self.window(Preferences(language="en", session_paging=True, claude_page_size=2,
                                         show_claude_usage=True, show_gpt_usage=False,
                                         show_antigravity_sessions=False, show_gpt_sessions=False), demo=False)
        button = window.frame.findChild(QPushButton, "attention_filter")
        stale_mark = window.frame.findChild(QWidget, "stale_mark")
        self.assertTrue(button.isVisible() and stale_mark.isVisible())
        self.assertEqual((button.text(), button.property("filtering")), ("Needs your input · 4", "false"))
        self.assertLess(button.y(), window.frame.scroll.y())  # between the toolbar and the scrolled body
        QTest.mouseClick(window.claude_list.more, LEFT)
        self.settle()
        self.assertIn("2/3 · Next ›", shown_texts(window.frame))

        QTest.mouseClick(button, LEFT)
        self.settle()
        texts = shown_texts(window.frame)
        names = {"Claude permission", "Antigravity permission", "Codex question", "Codex approval"}
        self.assertTrue(names.issubset(texts), texts.keys())
        self.assertFalse({"Folder", "Busy worker", "Same title", "Automatic review"}.intersection(texts))
        self.assertEqual((button.text(), button.property("filtering")), ("‹ All sessions", "true"))
        self.assertFalse(stale_mark.isVisible())
        self.assertEqual(self.shown_names(window), {"claude_header", "claude_sessions", "antigravity_header",
                                                    "antigravity_sessions", "gpt_header", "gpt_sessions"})
        for header in (window.claude_header, window.antigravity_header, window.gpt_header):
            self.assertFalse(header.findChild(QToolButton, "usage_toggle").isVisible())
            self.assertFalse(header.findChild(QLabel, "usage_summary").isVisible())
        QTest.mouseClick(texts["Codex approval"], LEFT)
        self.sessions.acknowledge_gpt.assert_not_called()
        self.sessions.toggle_pin.return_value = replace(window.prefs, pinned_sessions=("cl-wait",))
        window.claude_list.pin_toggled.emit("cl-wait")  # the filter stays on when a pin is saved
        self.settle()
        self.assertEqual([row.title for row in window.claude_list.visible_rows], ["Claude permission"])

        self.sessions.gpt_status = CodexStatus()
        self.refresh(window)
        texts = shown_texts(window.frame)
        self.assertTrue({"Claude permission", "Antigravity permission"}.issubset(texts))
        self.assertFalse({"Codex question", "Codex approval", "GPT"}.intersection(texts))
        self.sessions.cl_status = replace(self.sessions.cl_status, waiting_count=0,
                                          items=self.sessions.cl_status.items[:-1])
        self.sessions.ag_status = AntigravityStatus()
        self.refresh(window)
        self.assertEqual(self.shown_names(window), {"empty_attention"})
        self.assertIn("No sessions need your input.", shown_texts(window.frame))
        self.assertTrue(button.isVisible())

        QTest.mouseClick(button, LEFT)
        self.settle()
        texts = shown_texts(window.frame)
        self.assertIn("Request: First completion", texts)
        self.assertIn("< First · 2/2", texts)  # the list is on the page it was on, now the last one
        self.assertNotIn("Antigravity permission", texts)
        self.assertFalse(button.isVisible())

        self.sessions.ag_status = AntigravityStatus(waiting_count=1, items=(waiting,))
        self.refresh(window)
        self.assertTrue(button.isVisible() and stale_mark.isVisible())
        self.assertEqual(button.text(), "Needs your input · 1")

    def test_click_on_a_finished_session_marks_it_as_seen_for_its_service(self):
        done = SessionRow("done", "Finished", session_id="done")
        self.sessions.cl_status = ClaudeStatus(items=(replace(done, title="Claude done"),))
        self.sessions.ag_status = AntigravityStatus(items=(replace(done, title="Antigravity done"),))
        self.sessions.gpt_status = CodexStatus(items=(replace(done, title="Codex done"),))
        self.sessions.acknowledge_claude.return_value = True
        self.sessions.acknowledge_antigravity.return_value = False
        window = self.window()
        for name in ("Claude done", "Antigravity done", "Codex done"):
            QTest.mouseClick(shown_texts(window.frame)[name], LEFT)
        self.sessions.acknowledge_claude.assert_called_once_with(self.sessions.cl_status.items[0])
        self.sessions.acknowledge_antigravity.assert_called_once_with(self.sessions.ag_status.items[0])
        self.sessions.acknowledge_gpt.assert_called_once_with(self.sessions.gpt_status.items[0])

    def test_only_completed_rows_bring_their_service_forward(self):
        done = SessionRow("done", "Claude done", session_id="cl")
        self.sessions.cl_status = ClaudeStatus(items=(done, replace(done, state="working", title="Claude works",
                                                                    session_id="cl-working")))
        ag = replace(done, title="Antigravity done", session_id="ag")
        self.sessions.ag_status = AntigravityStatus(items=(ag, replace(ag, state="error", title="Antigravity error",
                                                                     session_id="ag-error")))
        gpt = replace(done, title="Codex done", session_id="gpt")
        self.sessions.gpt_status = CodexStatus(items=(gpt, replace(gpt, state="waiting", title="Codex waits",
                                                                 session_id="gpt-wait")))
        window = self.window(demo=False)
        for title in ("Claude works", "Antigravity error", "Codex waits"):
            QTest.mouseClick(shown_texts(window.frame)[title], LEFT)
        self.activate_service.assert_not_called()
        for title in ("Claude done", "Antigravity done", "Codex done"):
            QTest.mouseClick(shown_texts(window.frame)[title], LEFT)
        self.assertEqual(self.activate_service.call_args_list, [call("claude"), call("antigravity"), call("codex")])
        self.sessions.acknowledge_gpt.assert_called_once_with(gpt)
        now = time.time()
        window.service_focused(ServiceFocus("codex", now))
        self.sessions.acknowledge_focused_service.assert_not_called()
        window.service_focused(ServiceFocus(None, now + 1))
        window.service_focused(ServiceFocus("codex", now + 2))
        self.sessions.acknowledge_focused_service.assert_called_once_with("codex", now + 2)

    def test_right_click_anywhere_in_the_body_opens_the_window_menu(self):
        self.sessions.cl_status = ClaudeStatus(items=(SessionRow("done", "Finished", session_id="done"),))
        window = self.window()
        window.menu.popup = Mock()
        for part in (shown_texts(window.frame)["Finished"], window.claude_header, window.claude_list.lines()[0].dot):
            place = part.mapToGlobal(QPoint(2, 2))
            QApplication.sendEvent(part, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(2, 2), place))
            window.menu.popup.assert_called_once_with(place)
            window.menu.popup.reset_mock()

    def test_turning_to_an_ai_app_marks_its_finished_sessions_as_seen(self):
        window = self.window()
        for provider in ("claude", "codex", "antigravity"):
            window.service_focused(ServiceFocus(provider, 20))
        self.assertEqual(self.sessions.acknowledge_focused_service.call_args_list,
                         [call("claude", 20), call("codex", 20), call("antigravity", 20)])

    def test_completed_row_is_acknowledged_after_staying_in_each_ai_app(self):
        cases = (("claude", "cl_status", "acknowledge_claude"),
                 ("antigravity", "ag_status", "acknowledge_antigravity"),
                 ("codex", "gpt_status", "acknowledge_gpt"))
        current = Mock(return_value=None)
        window = self.window(demo=False)
        window.watch_completion_focus(current)
        with patch("monitor_app.qt.completion_acknowledgment.GRACE_MS", 80):
            for provider, status, method in cases:
                with self.subTest(provider=provider):
                    current.return_value = provider
                    call_time = time.time()
                    window.service_focused(ServiceFocus(provider, call_time))
                    arrived = SessionRow("done", provider, updated_at=time.time(), session_id=provider, pinned=True)
                    older = SessionRow("done", "Previously completed", updated_at=1, session_id="old")
                    setattr(self.sessions, status, replace(getattr(self.sessions, status), items=(older, arrived)))
                    self.refresh(window)
                    ack = getattr(self.sessions, method)
                    ack.assert_not_called()
                    window.service_focused(ServiceFocus(provider, time.time()))
                    self.sessions.acknowledge_focused_service.assert_called_with(provider, call_time)
                    self.wait_for(lambda: ack.call_count, f"{provider} automatic acknowledgment")
                    ack.assert_called_once_with(arrived)

    def test_leaving_the_ai_app_cancels_confirmation_without_rearming(self):
        current = Mock(return_value="claude")
        window = self.window(demo=False)
        window.watch_completion_focus(current)
        arrived = SessionRow("done", "Keep this", updated_at=time.time(), session_id="new")
        self.sessions.cl_status = ClaudeStatus(items=(arrived,))
        with patch("monitor_app.qt.completion_acknowledgment.GRACE_MS", 70):
            self.refresh(window)
            current.return_value = None
            window.service_focused(ServiceFocus(None, time.time()))
            QTest.qWait(100)
            self.sessions.acknowledge_claude.assert_not_called()

            current.return_value = "claude"
            arrival = time.time()
            window.service_focused(ServiceFocus("claude", arrival))
            self.refresh(window)
            QTest.qWait(100)
            self.sessions.acknowledge_claude.assert_not_called()
            self.sessions.acknowledge_focused_service.assert_called_once_with("claude", arrival)

    def test_only_a_completion_on_screen_counts_down(self):
        current = Mock(return_value="claude")
        window = self.window(Preferences(language="en", session_paging=True, claude_page_size=1), demo=False)
        window.watch_completion_focus(current)
        arrived = SessionRow("done", "On the second page", updated_at=time.time(), session_id="second")
        first = SessionRow("done", "On the first page", updated_at=time.time(), session_id="first")
        self.sessions.cl_status = ClaudeStatus(items=(first, arrived))  # both finished after the monitor started
        with patch("monitor_app.qt.completion_acknowledgment.GRACE_MS", 60):
            for hide, show in ((window.hide, window.show),  # the window is in the tray
                               (window.toggle_attention, window.toggle_attention)):  # only waiting sessions shown
                with self.subTest(hidden_by=hide.__name__):
                    hide()
                    self.settle()
                    self.refresh(window)
                    QTest.qWait(100)
                    self.sessions.acknowledge_claude.assert_not_called()
                    show()
                    self.settle()
            self.refresh(window)  # on screen again: the three seconds start now
            self.wait_for(lambda: self.sessions.acknowledge_claude.call_count, "the completion on the first page")
            QTest.qWait(100)
            self.assertEqual(self.sessions.acknowledge_claude.call_args_list, [call(first)])
            window.claude_list.advance_page()
            self.settle()
            self.refresh(window)
            self.wait_for(lambda: self.sessions.acknowledge_claude.call_count == 2, "the one on the next page")
            self.assertEqual(self.sessions.acknowledge_claude.call_args, call(arrived))

    def test_completion_that_leaves_the_screen_briefly_starts_its_three_seconds_again(self):
        current = Mock(return_value="claude")
        window = self.window(Preferences(language="en", session_paging=True, claude_page_size=1), demo=False)
        window.watch_completion_focus(current)
        first = SessionRow("done", "On the first page", updated_at=time.time(), session_id="first")
        later = SessionRow("idle", "On the second page", session_id="later")
        with patch("monitor_app.qt.completion_acknowledgment.GRACE_MS", 400), \
             patch("monitor_app.qt.completion_acknowledgment.CHECK_MS", 20):
            for leave, come_back in ((None, None),  # stays on screen: the countdown starts at the refresh
                                     (window.hide, window.show),
                                     (window.toggle_attention, window.toggle_attention),
                                     (window.claude_list.advance_page, window.claude_list.reset_page)):
                with self.subTest(left_by=leave.__name__ if leave else "nothing"):
                    first = replace(first, updated_at=time.time())  # a new completion in the same session
                    self.sessions.cl_status = ClaudeStatus(items=(first, later))
                    self.sessions.acknowledge_claude.reset_mock()
                    self.refresh(window)
                    counted_from = time.monotonic()
                    if leave is not None:
                        QTest.qWait(100)
                        leave()  # no refresh while away
                        self.settle()
                        QTest.qWait(100)
                        come_back()
                        self.refresh(window)  # seen again
                        counted_from = time.monotonic()
                        QTest.qWait(300)  # past the first deadline
                        self.sessions.acknowledge_claude.assert_not_called()
                    self.wait_for(lambda: self.sessions.acknowledge_claude.call_count, "the confirmation")
                    self.assertGreaterEqual(time.monotonic() - counted_from, 0.35, "three seconds counted from the refresh")
                    self.assertEqual(self.sessions.acknowledge_claude.call_args_list, [call(first)])

    def test_brief_visit_to_an_app_that_cannot_be_named_starts_the_countdown_again(self):
        current = Mock(return_value="claude")
        window = self.window(demo=False)
        window.watch_completion_focus(current)
        arrived = SessionRow("done", "Finished", updated_at=time.time(), session_id="new")
        self.sessions.cl_status = ClaudeStatus(items=(arrived,))
        with patch("monitor_app.qt.completion_acknowledgment.GRACE_MS", 400), \
             patch("monitor_app.qt.completion_acknowledgment.CHECK_MS", 20):
            self.refresh(window)
            QTest.qWait(100)
            current.return_value = None  # a window that could not be named; Windows reports no switch for it
            QTest.qWait(100)
            current.return_value = "claude"  # back in Claude: again no switch is reported
            QTest.qWait(400)  # past the first deadline
            self.sessions.acknowledge_claude.assert_not_called()
            self.refresh(window)
            counted_from = time.monotonic()
            self.wait_for(lambda: self.sessions.acknowledge_claude.call_count, "the confirmation after a fresh countdown")
            self.assertGreaterEqual(time.monotonic() - counted_from, 0.35)

    def test_completion_that_could_not_be_saved_as_seen_is_tried_again(self):
        current = Mock(return_value="claude")
        window = self.window(demo=False)
        window.watch_completion_focus(current)
        self.sessions.acknowledge_claude.side_effect = [False, True]  # the hook held the status file the first time
        arrived = SessionRow("done", "Finished", updated_at=time.time(), session_id="new")
        self.sessions.cl_status = ClaudeStatus(items=(arrived,))
        with patch("monitor_app.qt.completion_acknowledgment.GRACE_MS", 40), \
             patch("monitor_app.qt.completion_acknowledgment.RETRY_MS", 40):
            self.refresh(window)
            self.wait_for(lambda: self.sessions.acknowledge_claude.call_count == 2, "the second try")
        self.assertEqual(self.sessions.acknowledge_claude.call_args_list, [call(arrived), call(arrived)])

    def test_app_in_front_that_cannot_be_looked_up_at_start_is_logged_once_and_looked_up_again(self):
        with self.assertLogs(level="ERROR") as logs:
            self.check_start_without_known_app(Mock(side_effect=OSError("access denied")))
        failed = [line for line in logs.output if "FOREGROUND_LOOKUP_FAILED" in line]
        self.assertEqual(len(failed), 1, "one log line for a run of failures")

    def test_app_in_front_that_cannot_be_named_at_start_is_looked_up_again(self):
        with self.assertNoLogs(level="ERROR"):
            self.check_start_without_known_app(Mock(return_value=None))  # Windows names no app for it

    def check_start_without_known_app(self, current):
        window = self.window(demo=False)
        arrived = SessionRow("done", "Finished", updated_at=time.time(), session_id="new")
        with patch("monitor_app.qt.completion_acknowledgment.GRACE_MS", 40):
            window.watch_completion_focus(current)  # the monitor still starts, with no app in front known
            self.sessions.cl_status = ClaudeStatus(items=(arrived,))
            self.refresh(window)  # seen while the app in front is still not known
            self.refresh(window)
            QTest.qWait(100)
            self.sessions.acknowledge_claude.assert_not_called()
            current.side_effect, current.return_value = None, "claude"  # Claude was in front; no switch reported
            self.refresh(window)
            self.wait_for(lambda: self.sessions.acknowledge_claude.call_count, "the confirmation")

    def test_pin_click_keeps_the_saved_pins_and_turns_the_codex_list_to_its_first_page(self):
        rows = tuple(SessionRow("idle", f"Session {index}", session_id=f"s{index}") for index in range(3))
        self.sessions.cl_status = ClaudeStatus(items=rows)
        self.sessions.gpt_status = CodexStatus(items=rows)
        window = self.window(Preferences(language="en", gpt_page_size=2, claude_page_size=2))
        pinned = replace(window.prefs, gpt_pinned_sessions=("s2",))
        self.sessions.toggle_gpt_pin.return_value = pinned
        self.sessions.toggle_pin.return_value = None  # the pin could not be saved
        for sessions in (window.gpt_list, window.claude_list):
            sessions.advance_page()
            self.assertEqual(sessions.page, 1)
            sessions.pin_toggled.emit("s2")
        self.sessions.toggle_gpt_pin.assert_called_once_with("s2")
        self.sessions.toggle_pin.assert_called_once_with("s2")
        self.assertEqual((window.gpt_list.page, window.claude_list.page), (0, 1))
        self.assertIs(window.prefs, pinned)

    def test_refresh_button_menu_and_tray_ask_both_usage_sources_now(self):
        window = self.window(demo=False)
        self.poller.refresh.reset_mock()
        self.claude_poller.refresh.reset_mock()
        QTest.mouseClick(window.frame.findChild(QPushButton, "refresh_button"), LEFT)
        next(action for action in window.menu.actions() if action.objectName() == "menu_refresh").trigger()
        window.handle_command("refresh")
        self.assertEqual(self.poller.refresh.call_args_list, [call(manual=True)] * 3)
        self.assertEqual(self.claude_poller.refresh.call_count, 3)

    def test_refresh_asked_for_while_the_window_shuts_down_starts_nothing(self):
        window = self.window(demo=False)
        worker_may_end = threading.Event()
        self.addCleanup(worker_may_end.set)
        self.poller.close.side_effect = lambda: worker_may_end.wait(3)
        window.shutdown()
        self.poller.refresh.reset_mock()
        self.claude_poller.refresh.reset_mock()
        window.handle_command("refresh")  # the menu bar icon still answers until the worker has ended
        self.poller.refresh.assert_not_called()
        self.claude_poller.refresh.assert_not_called()
        worker_may_end.set()

    def test_pulse_follows_the_scrolled_body(self):
        done = tuple(SessionRow("done", f"Done {index}", session_id=f"d{index}") for index in range(40))
        self.sessions.cl_status = ClaudeStatus(items=done)
        self.sessions.gpt_status = CodexStatus(items=(SessionRow("working", "Busy", session_id="busy"),))
        window = self.window(Preferences(language="en", session_paging=False, show_antigravity_usage=False))
        bar = window.frame.scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertFalse(window.dots.pulsing)  # the only session in progress is below what shows
        bar.setValue(bar.maximum())
        self.assertTrue(window.dots.pulsing)
        bar.setValue(0)
        self.assertFalse(window.dots.pulsing)
        self.sessions.cl_status = ClaudeStatus(items=done[:1])  # what was above it went away: it moved into view
        self.refresh(window)
        self.assertTrue(window.dots.pulsing)

    def test_refresh_button_tells_when_usage_was_last_read(self):
        window = self.window()
        button = window.frame.findChild(QPushButton, "refresh_button")
        self.assertEqual(button.toolTip(), "No usage update yet")
        now = time.time()
        self.claude_usage.data = ClaudeUsage(ClaudeWindow(11, now + 3600), None, now - 5)
        self.refresh(window)
        self.assertTrue(button.toolTip().startswith("Updated"), button.toolTip())
        self.claude_usage.poll.assert_called()

    def test_refresh_tip_that_is_on_screen_follows_a_new_reading(self):
        window = self.window()
        button = window.frame.findChild(QPushButton, "refresh_button")
        QToolTip.showText(button.mapToGlobal(QPoint(4, 4)), button.toolTip(), button)
        self.addCleanup(QToolTip.hideText)
        self.assertEqual(QToolTip.text(), "No usage update yet")
        now = time.time()
        self.claude_usage.data = ClaudeUsage(ClaudeWindow(11, now + 3600), None, now - 5)
        self.refresh(window)
        self.assertTrue(QToolTip.text().startswith("Updated"), QToolTip.text())
        # A tip of another widget is left alone.
        QToolTip.showText(button.mapToGlobal(QPoint(4, 4)), "Options", window.options_button)
        self.claude_usage.data = ClaudeUsage(ClaudeWindow(11, now + 3600), None, now - 500)
        self.refresh(window)
        self.assertEqual(QToolTip.text(), "Options")

    def test_refresh_step_that_fails_is_reported_once_and_the_others_still_run(self):
        window = self.window()
        self.sessions.poll_claude.side_effect = ValueError("broken status file")
        with self.assertLogs(level="ERROR") as logs:
            self.refresh(window)
            self.refresh(window)
        self.assertEqual([line.split("\n")[0] for line in logs.output],
                         ["ERROR:root:DISPLAY_REFRESH_ERROR step=refresh_claude"])
        self.assertEqual(self.sessions.poll_gpt.call_count, 2)
        self.sessions.poll_claude.side_effect = None
        self.refresh(window)
        self.sessions.poll_claude.side_effect = ValueError("broken again")
        with self.assertLogs(level="ERROR") as logs:
            self.refresh(window)
        self.assertEqual(len(logs.output), 1)

    def test_window_refreshes_by_itself(self):
        window = self.window()
        self.wait_for(lambda: self.sessions.poll_claude.call_count, "the first refresh")
        self.assertEqual(window._refresh_timer.interval(), 1000)

    def test_finished_session_plays_the_sound_chosen_for_its_service(self):
        sound = str(self.settings.with_name("done.wav"))
        window = self.window(Preferences(language="en", sound_files={"claude": sound}))
        queue_sound = self.session_updates.call_args.kwargs["queue_completion_sound"]
        queue_sound("claude")
        queue_sound("codex")
        self.wait_for(lambda: self.play.call_count == 2, "the completion sounds")
        self.assertEqual([played.args[:2] for played in self.play.call_args_list],
                         [("claude", sound), ("codex", "")])
        window.prefs = replace(window.prefs, notify_sound=False)
        queue_sound("claude")
        self.settle()
        self.assertEqual(self.play.call_count, 2)

    def test_session_reader_gets_the_notifier_on_windows_only_and_the_current_preferences(self):
        notifier = object()
        window = self.window(notifier=notifier)
        options = self.session_updates.call_args.kwargs
        self.assertIs(options["tray"], notifier if os.name == "nt" else None)
        self.assertTrue(options["demo"])
        window.prefs = replace(window.prefs, theme="cream")
        self.assertIs(options["get_preferences"](), window.prefs)

    def test_workers_start_after_the_window_is_built_and_a_failed_start_stops_the_started(self):
        save_preferences(Preferences(language="en"))
        self.session_updates.side_effect = OSError("no status folder")
        with self.assertRaises(OSError):
            MainWindow(demo=False, has_tray=True)
        for source in (self.poller, self.claude_poller, self.approval_watch):
            source.start.assert_not_called()
        self.session_updates.side_effect = None
        self.claude_poller.start.side_effect = RuntimeError("can't start new thread")
        with self.assertRaises(RuntimeError):
            MainWindow(demo=False, has_tray=True)
        self.poller.start.assert_called_once_with()
        self.poller.close.assert_called_once_with()
        self.claude_poller.close.assert_called_once_with()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual([part for part in self.app.topLevelWidgets() if part.objectName() == "monitor_window"], [])

    def test_source_that_fails_to_close_does_not_keep_the_rest_running(self):
        save_preferences(Preferences(language="en"))
        window = MainWindow(demo=False, has_tray=True)
        results = []
        window.finished.connect(results.append)
        window.shutdown(restart=True)
        self.wait_for(lambda: results, "the end of the window")
        self.claude_poller.close.side_effect = TimeoutError("still running")
        with self.assertLogs(level="ERROR") as logs:
            window.close()
        self.assertIn("SOURCE_CLOSE_ERROR", logs.output[0])
        self.assertEqual(results, ["restart"])
        with self.assertRaises(RuntimeError):
            window._background.submit(print)

    def test_shutdown_ends_the_usage_worker_before_it_reports_and_close_stops_the_rest(self):
        save_preferences(Preferences(language="en"))
        window = MainWindow(demo=False, has_tray=True)
        results, worker_may_end = [], threading.Event()
        self.poller.close.side_effect = lambda: worker_may_end.wait(3)  # a worker still busy connecting
        window.finished.connect(lambda result: results.append((result, threading.current_thread().name)))
        window.show()
        window.shutdown(restart=True)
        QTest.qWait(50)
        self.assertEqual(results, [])  # not before the worker has ended
        self.assertFalse(window.frame.isVisible())
        worker_may_end.set()
        self.wait_for(lambda: results, "the end of the window")
        self.assertEqual(results, [("restart", threading.main_thread().name)])
        self.poller.close.assert_called_once_with()
        self.claude_poller.close.assert_not_called()
        polls = self.sessions.poll_claude.call_count
        QTest.qWait(350)
        self.assertEqual(self.sessions.poll_claude.call_count, polls)  # no refresh after shutdown
        window.close()
        self.claude_poller.close.assert_called_once_with()
        self.poller.close.assert_called_once_with()
        if os.name == "nt":  # the watcher of Codex approval prompts exists on Windows only
            self.approval_watch.start.assert_called_once_with()
            self.approval_watch.close.assert_called_once_with()
        else:
            self.approval_watch.start.assert_not_called()
        with self.assertRaises(RuntimeError):
            window._background.submit(print)

    def test_window_released_without_a_shutdown_still_ends_the_usage_worker(self):
        save_preferences(Preferences(language="en"))
        window = MainWindow(demo=True, has_tray=True)
        ended = []
        self.poller.close.side_effect = lambda: (time.sleep(.1), ended.append(True))
        window.close()
        self.assertEqual(ended, [True])  # close waits for the worker, so a restart cannot overlap it
        self.claude_poller.close.assert_not_called()  # the demo never started one


if __name__ == "__main__":
    unittest.main()
