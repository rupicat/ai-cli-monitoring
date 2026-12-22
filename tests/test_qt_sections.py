"""Exercise the Qt status dots, session lists and usage cards on their own, drawn off screen."""

import queue
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

from tests.qt_support import QtTestCase, shown_texts

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QEnterEvent, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget

from monitor_app.claude_usage import ClaudeUsage, ClaudeWindow
from monitor_app.monitor_i18n import Message
from monitor_app.monitor_preferences import THEMES
from monitor_app.monitor_usage import Quota
from monitor_app.qt import theme, usage_panel
from monitor_app.qt.session_dot import SessionDots
from monitor_app.qt.session_list import SessionList
from monitor_app.qt.usage_panel import QuotaCard, UsagePanel
from monitor_app.session_tree import SessionRow
from monitor_app.usage_display import LOW_QUOTA_COLOR

LEFT = Qt.MouseButton.LeftButton
NAVY = THEMES["navy"]


class SectionTestCase(QtTestCase):
    def host(self, *parts: QWidget, width: int = 380) -> QWidget:
        """Show the parts in a window styled like the monitor, so they lay out and take the theme's text sizes."""
        window = QWidget()
        window.setObjectName("monitor_window")
        window.setStyleSheet(theme.stylesheet(NAVY, 100))
        column = QVBoxLayout(window)
        column.setAlignment(Qt.AlignmentFlag.AlignTop)
        for part in parts:
            column.addWidget(part)
        window.resize(width, 600)
        window.show()
        self.addCleanup(self.release, window)
        self.settle()
        return window

    def session_list(self, **options):
        self.dots = dots = SessionDots(lambda: NAVY)
        self.addCleanup(self.release, dots)
        sessions = SessionList(dots, lambda: NAVY, **options)
        self.host(sessions)
        return sessions

    def draw(self, sessions, items, *, page_size=None, keep_folder_context=True, status=("idle", "Idle")):
        sessions.render(*status, NAVY["muted"], items, language="en", page_size=page_size,
                        keep_folder_context=keep_folder_context)
        self.settle()


class SessionDotsTests(SectionTestCase):
    def setUp(self):
        super().setUp()
        self.dots = SessionDots(lambda: NAVY)
        self.addCleanup(self.release, self.dots)

    def pixels(self, dot, background):
        """The dot drawn over the background, as rows of (red, green, blue)."""
        image = QImage(dot.size(), QImage.Format.Format_ARGB32)
        image.fill(QColor(background))
        dot.render(image, renderFlags=QWidget.RenderFlag.DrawChildren)  # without the widget's own background
        return [[image.pixelColor(x, y).getRgb()[:3] for x in range(image.width())] for y in range(image.height())]

    def assert_same_picture(self, first, second):
        # Smoothed edges may round one step apart on the two sides.
        for first_row, second_row in zip(first, second):
            for one, other in zip(first_row, second_row):
                self.assertLessEqual(max(abs(a - b) for a, b in zip(one, other)), 2, (first, second))

    def test_dots_are_round_with_smooth_edges_and_an_idle_one_is_a_ring(self):
        background = QColor("#202735").getRgb()[:3]
        for size, state, key in ((8, "done", "action"), (11, "idle", "muted")):
            with self.subTest(size=size, state=state):
                color = QColor(NAVY[key]).getRgb()[:3]
                dot = self.dots.make_dot(size)
                self.addCleanup(self.release, dot)
                self.dots.set_state(dot, state)
                pixels = self.pixels(dot, "#202735")
                self.assert_same_picture(pixels, pixels[::-1])
                self.assert_same_picture(pixels, [row[::-1] for row in pixels])
                self.assertTrue(any(pixel not in (color, background) for row in pixels for pixel in row))
                self.assertEqual(pixels[size // 2][size // 2], background if state == "idle" else color)
                self.assertEqual(pixels[0][0], background)
                self.assertTrue(any(color in row for row in pixels))  # the full color, in the disc or on the ring

    def test_only_a_shown_dot_of_a_session_in_progress_pulses(self):
        dot = self.dots.make_dot(8)
        self.dots.set_state(dot, "working")
        self.assertFalse(self.dots.pulsing)  # not on screen yet
        window = self.host(dot)
        self.assertTrue(self.dots.pulsing)
        fades = set()
        for _ in range(4):
            QTest.qWait(110)
            fades.add(dot.fade)
        self.assertGreater(len(fades), 1)
        self.assertTrue(all(0 <= fade <= .75 for fade in fades))
        window.hide()
        self.assertFalse(self.dots.pulsing)
        window.show()
        self.assertTrue(self.dots.pulsing)
        self.dots.set_state(dot, "done")
        self.assertEqual((self.dots.pulsing, dot.fade), (False, 0))
        self.dots.set_state(dot, "waiting")
        self.assertTrue(self.dots.pulsing)
        self.dots.discard(dot)
        self.assertFalse(self.dots.pulsing)

    def test_pulse_stops_while_every_dot_in_progress_is_scrolled_out_of_view(self):
        dot = self.dots.make_dot(8)
        self.dots.set_state(dot, "working")
        content = QWidget()
        column = QVBoxLayout(content)
        column.addSpacing(600)
        column.addWidget(dot)
        area = QScrollArea()
        area.setWidget(content)
        area.setWidgetResizable(True)
        area.resize(200, 200)
        area.show()
        self.addCleanup(self.release, area)
        self.settle()
        self.dots.sync()
        self.assertFalse(self.dots.pulsing)  # below the part of the content that shows
        area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
        self.dots.sync()
        self.assertTrue(self.dots.pulsing)
        area.verticalScrollBar().setValue(0)
        QTest.qWait(250)  # the timer finds nothing in view and stops by itself
        self.assertFalse(self.dots.pulsing)

    def test_dot_deleted_together_with_its_list_is_forgotten(self):
        kept, gone = self.dots.make_dot(8), self.dots.make_dot(8)
        for dot in (kept, gone):
            self.dots.set_state(dot, "working")
        window, other = self.host(kept), QWidget()
        QVBoxLayout(other).addWidget(gone)
        other.show()
        self.assertTrue(self.dots.pulsing)
        other.deleteLater()  # Qt deletes the dot with its window; nobody called discard for it
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.dots.sync()  # must not reach for the deleted dot
        self.assertTrue(self.dots.pulsing)
        window.hide()
        self.assertFalse(self.dots.pulsing)

    def test_no_dot_pulses_when_the_system_turned_animations_off(self):
        self.dots.motion_enabled = False
        dot = self.dots.make_dot(8)
        self.dots.set_state(dot, "working")
        self.host(dot)
        self.assertEqual((self.dots.pulsing, dot.state), (False, "working"))


class SessionListTests(SectionTestCase):
    def test_service_without_sessions_shows_its_status_words_and_dot(self):
        sessions = self.session_list()
        self.draw(sessions, (), status=("working", "Working · Project"))
        self.assertEqual(list(shown_texts(sessions)), ["Working · Project"])
        self.assertEqual((sessions.status_dot.state, sessions.status_dot.isVisible()), ("working", True))
        self.assertIn(NAVY["muted"], sessions.badge.styleSheet())
        self.draw(sessions, (SessionRow("idle", "Session", session_id="one"),), status=("working", "Working · Project"))
        self.assertEqual(list(shown_texts(sessions)), ["Session"])
        self.assertFalse(sessions.status_dot.isVisible())

    def test_folder_toggle_keeps_the_other_lines_and_their_widgets(self):
        sessions = self.session_list()
        acknowledged = []
        sessions.acknowledged.connect(acknowledged.append)
        first = SessionRow("folder", "First folder", folder_key="/first")
        child = SessionRow("idle", "First session", level=1, session_id="first-child")
        second = SessionRow("folder", "Second folder", folder_key="/second")
        peer = SessionRow("done", "Second session", level=1, session_id="second-child")
        self.draw(sessions, (first, child, second, peer))
        lines = {line.name.text(): line for line in sessions.lines()}
        self.assertEqual(list(lines), ["First folder", "First session", "Second folder", "Second session"])
        self.assertEqual([line.property("row_style") for line in lines.values()],
                         ["folder_header", "session", "folder_header", "session"])
        self.assertEqual([line.dot.isVisible() for line in lines.values()], [False, True, False, True])
        folder = lines["First folder"]
        self.assertTrue(folder.chevron.isVisible() and folder.chevron.expanded)
        for expanded in (False, True):
            QTest.mouseClick(folder.chevron, LEFT)
            self.settle()
            now = {line.name.text(): line for line in sessions.lines()}
            self.assertEqual("First session" in now, expanded)
            self.assertEqual(folder.chevron.expanded, expanded)
            for name in ("First folder", "Second folder", "Second session"):
                self.assertIs(now[name], lines[name])
                self.assertTrue(now[name].isVisible())
        self.assertIsNot(now["First session"], lines["First session"])
        QTest.mouseClick(lines["Second session"].name, LEFT)
        self.assertEqual(acknowledged, [peer])

    def test_subagents_expand_and_preserve_an_internal_completion_as_a_display_row(self):
        sessions = self.session_list()
        acknowledgments = []
        sessions.acknowledged.connect(acknowledgments.append)
        folder = SessionRow("folder", "Folder")
        parent = SessionRow("working", "Parent", session_id="parent", level=1, is_parent=True)
        child = SessionRow("done", "Internal review", session_id="internal", level=2, is_subagent=True,
                           is_internal=True, updated_at=time.time())
        stopped = replace(child, state="idle", title="Stopped review", session_id="stopped", interrupted=True)
        self.draw(sessions, (folder, parent, child, stopped))
        group = sessions.lines()[-1]
        self.assertEqual(group.name.text(), "Subagents 2")
        self.assertIn("Stopped 1", group.summary.text())
        self.assertNotIn("Internal review", shown_texts(sessions))
        QTest.mouseClick(group.chevron, LEFT)
        self.settle()
        self.assertIn("Internal review", shown_texts(sessions))
        self.assertIn("Stopped", shown_texts(sessions))
        QTest.mouseClick(shown_texts(sessions)["Internal review"], LEFT)
        self.assertEqual(acknowledgments, [])
        self.assertFalse(any(row.is_internal for row in sessions.rows_in_view()))
        QTest.mouseClick(group.chevron, LEFT)
        self.settle()
        self.assertNotIn("Internal review", shown_texts(sessions))

    def test_closed_folder_shows_what_is_inside_and_opens_from_the_keyboard(self):
        sessions = self.session_list()
        acknowledged = []
        sessions.acknowledged.connect(acknowledged.append)
        folder = SessionRow("folder", "Folder", folder_key="/work")
        rows = (folder, SessionRow("working", "Busy worker", session_id="busy", level=1),
                SessionRow("working", "Another worker", session_id="busy2", level=1),
                SessionRow("done", "Finished", session_id="finished", level=1))
        self.draw(sessions, rows)
        header = sessions.lines()[0]
        self.assertNotIn("Working 2 · Done 1", shown_texts(sessions))
        self.assertEqual(header.focusPolicy(), Qt.FocusPolicy.TabFocus)
        QTest.keyClick(header, Qt.Key.Key_Return)
        self.settle()
        self.assertEqual(list(shown_texts(sessions)), ["Folder", "Working 2 · Done 1"])
        self.assertFalse(header.chevron.expanded)
        self.assertEqual(sessions.visible_rows[0].title, "Folder")
        QTest.keyClick(header, Qt.Key.Key_Space)
        self.settle()
        self.assertIn("Busy worker", shown_texts(sessions))
        finished = sessions.lines()[-1]
        self.assertEqual(finished.focusPolicy(), Qt.FocusPolicy.NoFocus)
        QTest.keyClick(finished, Qt.Key.Key_Return)  # only a click marks a finished session as seen
        self.assertEqual(acknowledged, [])

    def test_closed_folder_keeps_half_of_a_narrow_line_for_its_name(self):
        self.dots = SessionDots(lambda: NAVY)
        self.addCleanup(self.release, self.dots)
        sessions = SessionList(self.dots, lambda: NAVY)
        self.host(sessions, width=304)
        states = ("working", "waiting", "done", "error")
        rows = (SessionRow("folder", "my-folder", folder_key="/work"), *(
            SessionRow(state, f"{state} {index}", session_id=f"{state}{index}", level=1, updated_at=time.time())
            for state in states for index in range(3)))
        self.draw(sessions, rows)
        header = sessions.lines()[0]
        QTest.mouseClick(header.chevron, LEFT)
        self.settle()
        self.assertTrue(header.summary.isVisible())
        # Give the width cap a long summary regardless of the active font's metrics.
        header.summary.setText("Working 100 · Waiting for approval 100 · Done 100")
        self.settle()
        self.assertGreater(header.summary.sizeHint().width(), header.width() // 2)
        self.assertLessEqual(header.summary.width(), header.width() // 2)
        self.assertGreater(header.name.width(), header.width() // 3)

    def test_very_deep_nesting_stays_inside_the_width_of_the_list(self):
        sessions = self.session_list()
        rows = tuple(SessionRow("idle", f"Level {level}", session_id=f"s{level}", level=level) for level in range(23))
        self.draw(sessions, rows, keep_folder_context=False)
        lines = sessions.lines()
        lefts = [line.mapTo(sessions, QPoint(0, 0)).x() for line in lines]
        self.assertEqual(lefts[:4], [0, 16, 32, 48])
        self.assertEqual(sessions.width(), sessions.parentWidget().width() - 2 * sessions.x())  # not widened
        self.assertEqual(set(lefts[8:]), {128})  # the indent stops growing
        self.assertGreaterEqual(lines[-1].width(), lines[0].width() // 2)

    def test_session_text_that_looks_like_markup_is_shown_as_written(self):
        sessions = self.session_list()
        rows = (SessionRow("folder", "<i>Folder</i>", folder_key="/work"),
                SessionRow("done", "<b></b>", "<code>markup</code>", "<u>Model</u>", time.time(), level=1,
                           session_id="one", reply_preview="<s>Reply</s>"))
        self.draw(sessions, rows)
        header, line = sessions.lines()
        plain = Qt.TextFormat.PlainText
        for label in (header.name, header.summary, line.name, line.preview, line.meta, sessions.badge):
            self.assertEqual(label.textFormat(), plain)
        self.assertGreater(line.name.sizeHint().width(), 20)  # the tags take room: they are drawn, not obeyed

    def test_same_session_replaces_the_completed_preview_as_soon_as_a_turn_starts(self):
        sessions = self.session_list()
        session = SessionRow("done", "Session", "Prior request", session_id="same", reply_preview="Prior final.")
        started = replace(session, state="working", prompt="Current request")
        progressed = replace(started, start_preview="Reading the settings.")
        completed = replace(progressed, state="done", reply_preview="Current final.")
        restarted = replace(completed, state="working", start_preview="")
        all_previews = {"Prior final.", "Work started", "Reading the settings.", "Current final."}
        for row, expected in ((session, "Prior final."), (started, "Work started"),
                              (progressed, "Reading the settings."), (completed, "Current final."),
                              (restarted, "Work started")):
            with self.subTest(state=row.state, expected=expected):
                self.draw(sessions, (row,), keep_folder_context=False)
                visible = set(shown_texts(sessions))
                self.assertEqual(all_previews.intersection(visible), {expected})
                self.assertNotIn("Current request", visible)

    def test_line_shows_the_request_of_a_finished_session_and_its_model_context_and_age(self):
        sessions = self.session_list()
        now = time.time()
        self.draw(sessions, (
            SessionRow("done", "Finished", "Tidy the notes", "Opus", now - 600, session_id="done", context_percent=42),
            SessionRow("waiting", "Asked", "", "", now - 5, session_id="wait"),
            SessionRow("idle", "Same words", "Same words", session_id="idle"),
        ), keep_folder_context=False)
        finished, asked, idle = sessions.lines()
        self.assertEqual((finished.preview.text(), finished.meta.text()),
                         ("Request: Tidy the notes", "Opus · Context 42% · Done 10m ago"))
        self.assertEqual((asked.preview.text(), asked.meta.text()),
                         ("Work started", "Waiting for approval or input"))
        self.assertFalse(idle.preview.isVisible())  # a prompt that only repeats the name is not shown twice

    def test_waiting_words_follow_the_service(self):
        sessions = self.session_list(waiting_label="session.input")
        self.draw(sessions, (SessionRow("waiting", "Asked", updated_at=time.time(), session_id="wait"),))
        self.assertEqual(sessions.lines()[0].meta.text(), "Waiting for input")

    def test_long_reply_is_cut_to_two_lines_that_fit_the_width(self):
        sessions = self.session_list()
        reply = "Current answer. " + "More details. " * 24
        self.draw(sessions, (SessionRow("done", "Session", "Request", session_id="one", reply_preview=reply),))
        preview = sessions.lines()[0].preview
        fitted = preview.text()
        self.assertTrue(fitted.startswith("Current answer.") and fitted.endswith("…"))
        self.assertEqual(len(fitted.splitlines()), 2)
        self.assertEqual(preview.height(), preview.heightForWidth(preview.width()))
        self.assertLess(preview.height(), 3 * preview.fontMetrics().lineSpacing())
        sessions.window().resize(300, 600)
        self.wait_for(lambda: preview.text() != fitted, "the fit to the new width")
        narrower = preview.text()
        self.assertLess(len(narrower), len(fitted))
        self.assertEqual(len(narrower.splitlines()), 2)

    def test_pages_keep_the_folder_line_and_turn_back_to_the_first(self):
        sessions = self.session_list()
        acknowledged = []
        sessions.acknowledged.connect(acknowledged.append)
        first = SessionRow("done", "Same title", "First completion", updated_at=19, session_id="a", level=1, pinned=True)
        second = replace(first, session_id="b", prompt="Second completion", pinned=False)
        rows = (SessionRow("folder", "Folder", folder_key="/work"),
                SessionRow("working", "Busy worker", session_id="busy", level=1),
                SessionRow("working", "Another worker", session_id="busy2", level=1),
                SessionRow("folder", "Review", folder_key="/review"), first, second,
                SessionRow("waiting", "Permission", session_id="wait", level=1))
        self.draw(sessions, rows, page_size=2)
        self.assertEqual((sessions.page, sessions.page_count), (0, 3))
        self.assertEqual([row.title for row in sessions.visible_rows], ["Folder", "Busy worker", "Another worker"])
        self.assertEqual(sessions.more.text(), "1/3 · Next ›")
        QTest.mouseClick(sessions.lines()[1], LEFT)  # a session still working has nothing to mark as seen
        self.assertEqual(acknowledged, [])
        QTest.mouseClick(sessions.more, LEFT)
        self.settle()
        self.assertEqual([row.session_id for row in sessions.visible_rows], ["", "a", "b"])
        texts = shown_texts(sessions)
        self.assertIn("Request: First completion", texts)
        self.assertNotIn("Busy worker", texts)
        QTest.mouseClick(texts["Request: Second completion"], LEFT)
        self.assertEqual(acknowledged, [second])
        QTest.mouseClick(sessions.more, LEFT)
        self.assertEqual((sessions.page, sessions.more.text()), (2, "< First · 3/3"))
        self.assertEqual([row.title for row in sessions.visible_rows], ["Review", "Permission"])
        QTest.mouseClick(sessions.more, LEFT)
        self.assertEqual(sessions.page, 0)
        self.draw(sessions, rows)  # paging turned off
        self.assertEqual(len(sessions.visible_rows), 7)
        self.assertFalse(sessions.more.isVisible())

    def test_page_that_no_longer_exists_falls_back_to_the_last_one(self):
        rows = tuple(SessionRow("idle", f"Session {index}", session_id=str(index)) for index in range(5))
        for folders in (False, True):
            with self.subTest(keep_folder_context=folders):
                sessions = self.session_list()
                self.draw(sessions, rows, page_size=2, keep_folder_context=folders)
                sessions.advance_page()
                sessions.advance_page()
                self.assertEqual([row.title for row in sessions.visible_rows], ["Session 4"])
                self.draw(sessions, rows[:3], page_size=2, keep_folder_context=folders)
                self.assertEqual((sessions.page, [row.title for row in sessions.visible_rows]), (1, ["Session 2"]))

    def test_dot_of_a_line_that_went_away_no_longer_pulses(self):
        sessions = self.session_list()
        self.draw(sessions, (SessionRow("working", "Busy", session_id="busy"),))
        self.assertTrue(self.dots.pulsing)
        self.draw(sessions, (SessionRow("done", "Other", session_id="other"),))
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.dots.sync()  # must not reach for the deleted line's dot
        self.assertFalse(self.dots.pulsing)

    def test_pin_shows_under_the_pointer_and_a_click_on_it_reports_the_session(self):
        sessions = self.session_list()
        toggled, acknowledged = [], []
        sessions.pin_toggled.connect(toggled.append)
        sessions.acknowledged.connect(acknowledged.append)
        self.draw(sessions, (SessionRow("folder", "Folder", folder_key="/work"),
                             SessionRow("done", "Pinned", session_id="pinned", level=1, pinned=True),
                             SessionRow("working", "Plain", session_id="plain", level=1)))
        folder, pinned, plain = sessions.lines()

        def point_at(line, kind):
            event = QEnterEvent(QPointF(2, 2), QPointF(2, 2), QPointF(2, 2)) if kind == "enter" else QEvent(
                QEvent.Type.Leave)
            QApplication.sendEvent(line, event)

        self.assertFalse(any(line.pin.isVisible() for line in (folder, pinned, plain)))
        name_width = pinned.name.width()
        for line in (folder, pinned, plain):
            point_at(line, "enter")
        self.settle()
        self.assertEqual([line.pin.isVisible() for line in (folder, pinned, plain)], [False, True, True])
        self.assertEqual((pinned.pin.pinned, plain.pin.pinned), (True, False))
        self.assertEqual(pinned.name.width(), name_width)  # the name keeps its width, so it does not rewrap
        QTest.mouseClick(pinned.pin, LEFT)
        QTest.mouseClick(plain.pin, LEFT)
        self.assertEqual((toggled, acknowledged), (["pinned", "plain"], []))
        point_at(pinned, "leave")
        self.assertFalse(pinned.pin.isVisible())

    def test_rows_given_without_folders_are_shown_as_they_are(self):
        sessions = self.session_list()
        waiting = SessionRow("waiting", "Permission", session_id="wait", level=1)
        approval = SessionRow("approval_required", "Approval", updated_at=time.time(), session_id="approval")
        self.draw(sessions, (waiting, approval), keep_folder_context=False)
        self.assertEqual(sessions.visible_rows, (waiting, approval))
        self.assertEqual([line.name.text() for line in sessions.lines()], ["Permission", "Approval"])
        self.assertEqual(sessions.lines()[1].meta.text(), "Approval needed")


def quota(label="5-hour limit", remaining=66, minutes=300):
    return Quota(label, remaining, int(time.time()) + 2 * 3600 + 90, minutes)


class UsagePanelTests(SectionTestCase):
    def panel(self, *, demo=False):
        self.inbox = queue.Queue()
        panel = UsagePanel(lambda: NAVY, self.inbox, demo=demo)
        self.host(panel.stale_mark, panel.claude, panel.codex)
        return panel

    def cards(self, section):
        return [card for card in section.findChildren(QuotaCard) if card.isVisible()]

    def test_claude_cards_show_what_is_left_in_the_service_color_and_low_shares_in_red(self):
        panel = self.panel()
        now = time.time()
        panel.show_claude(ClaudeUsage(ClaudeWindow(11, now + 3 * 3600 - 20), ClaudeWindow(85, now + 2 * 86400), now), "en")
        self.settle()
        five_hour, week = self.cards(panel.claude)
        self.assertEqual((five_hour.title.text(), five_hour.value.text(), five_hour.unit.text()),
                         ("5-hour limit", "89%", "left"))
        self.assertTrue(five_hour.reset.text().startswith("Resets in 2h 59m"), five_hour.reset.text())
        self.assertEqual((five_hour.bar.remaining, five_hour.bar.color), (89, NAVY["claude"]))
        self.assertIn(NAVY["claude"], five_hour.value.styleSheet())
        self.assertEqual((week.value.text(), week.bar.remaining, week.bar.color), ("15%", 15, LOW_QUOTA_COLOR))
        self.assertIn(LOW_QUOTA_COLOR, week.unit.styleSheet())
        self.assertNotIn("No usage yet · appears after a Claude chat", shown_texts(panel.claude))
        self.assertFalse(panel.stale_mark.isVisible())

    def test_bar_is_filled_by_the_share_that_is_left(self):
        panel = self.panel()
        now = time.time()
        panel.show_claude(ClaudeUsage(ClaudeWindow(75, now + 3600), None, now), "en")
        self.settle()
        bar = self.cards(panel.claude)[0].bar
        image = bar.grab().toImage()
        middle = image.height() // 2
        filled = [x for x in range(image.width()) if image.pixelColor(x, middle).name() == NAVY["claude"]]
        self.assertAlmostEqual(len(filled) / image.width(), .25, delta=.03)
        self.assertEqual(image.pixelColor(image.width() * 3 // 4, middle).name(), NAVY["track"])

    def test_claude_without_usage_says_so_and_old_usage_is_marked(self):
        panel = self.panel()
        panel.show_claude(ClaudeUsage(), "en")
        self.settle()
        self.assertEqual(self.cards(panel.claude), [])
        self.assertIn("No usage yet · appears after a Claude chat", shown_texts(panel.claude))
        self.assertTrue(panel.stale_mark.isVisible())
        self.assertIn("No saved usage data.", panel.stale_mark.toolTip())
        old = time.time() - 3600
        panel.show_claude(ClaudeUsage(ClaudeWindow(11, old + 9000), None, old), "ko")
        self.assertTrue(panel.stale_mark.isVisible())
        self.assertIn("Claude 사용량 갱신 필요", panel.stale_mark.toolTip())
        panel.show_claude(ClaudeUsage(ClaudeWindow(11, old + 9000), None, old), "ko", visible=False)
        self.assertFalse(panel.stale_mark.isVisible())

    def test_demo_shows_claude_usage_without_the_stale_warning(self):
        panel = self.panel(demo=True)
        now = time.time()
        panel.show_claude(ClaudeUsage(ClaudeWindow(11, now + 3600), None, now - 3600), "en")
        self.settle()
        self.assertEqual([card.value.text() for card in self.cards(panel.claude)], ["89%"])
        self.assertFalse(panel.stale_mark.isVisible())
        self.assertEqual(panel.stale_mark.toolTip(), "")

    def test_codex_shows_loading_then_the_cards_and_keeps_them_under_an_error(self):
        panel = self.panel()
        panel.read_updates()
        panel.show_codex("en")
        self.settle()
        self.assertEqual(list(shown_texts(panel.codex)), ["Checking usage…"])
        self.assertEqual(panel.last_refresh_message("en"), "No usage update yet")
        self.inbox.put(("ok", ("PRO", [quota(), quota("1-week limit", 12, 10080)], Message("usage.unlimited_credits"))))
        with patch.object(usage_panel.time, "time", return_value=time.time() - 300):  # read five minutes ago
            panel.read_updates()
        panel.show_codex("en")
        self.settle()
        texts = shown_texts(panel.codex)
        self.assertNotIn("Checking usage…", texts)
        self.assertIn("Extra credits: Unlimited", texts)
        first, second = self.cards(panel.codex)
        self.assertEqual((first.title.text(), first.value.text(), first.bar.color), ("5-hour limit", "66%", NAVY["accent"]))
        self.assertEqual((second.value.text(), second.bar.color), ("12%", LOW_QUOTA_COLOR))
        self.assertTrue(panel.last_refresh_message("en").startswith("Updated 5 min"), panel.last_refresh_message("en"))
        self.inbox.put(("loading", None))
        self.inbox.put(("error", Message("usage.failed")))
        panel.read_updates()
        panel.show_codex("en")
        self.settle()
        # A read that failed is not a newer reading.
        self.assertTrue(panel.last_refresh_message("en").startswith("Updated 5 min"), panel.last_refresh_message("en"))
        status = next(part for text, part in shown_texts(panel.codex).items() if text.startswith("Usage error"))
        self.assertEqual(status.property("problem"), "true")
        self.assertEqual(len(self.cards(panel.codex)), 2)
        self.inbox.put(("ok", ("PRO", [quota()], None)))
        panel.read_updates()
        panel.show_codex("en")
        self.settle()
        self.assertEqual(len(self.cards(panel.codex)), 1)
        self.assertFalse(status.isVisible())
        self.assertNotIn("Extra credits: Unlimited", shown_texts(panel.codex))

    def test_demo_usage_is_labeled_as_a_sample(self):
        panel = self.panel(demo=True)
        self.inbox.put(("ok", ("PRO", [quota()], None)))
        panel.read_updates()
        panel.show_codex("en")
        self.settle()
        self.assertIn("Demo · sample usage", shown_texts(panel.codex))


if __name__ == "__main__":
    unittest.main()
