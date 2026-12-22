"""Exercise the Qt window shell with real widgets drawn off screen: frame, main window, tray and app run."""

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.qt_support import DISPLAY, QtTestCase

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QSystemTrayIcon, QWidget

from monitor_app.monitor_preferences import THEMES, Preferences, load_preferences, save_preferences
from monitor_app.qt import app as qt_app
from monitor_app.monitor_session_updates import MonitorSessionUpdates
from monitor_app.qt import main_window, theme
from monitor_app.qt.main_window import MainWindow
from monitor_app.qt.tray import MENU_ITEMS, MonitorTray
from monitor_app.qt.window_frame import WindowFrame
from monitor_app.service_focus import ServiceFocus

LEFT = Qt.MouseButton.LeftButton
ICON = Path(__file__).resolve().parents[1] / "assets" / "ai-cli-monitor.png"


class ThemeTests(unittest.TestCase):
    def test_stylesheet_carries_the_theme_colors_and_scaled_text(self):
        colors = THEMES["navy"]
        style = theme.stylesheet(colors, 100)
        self.assertIn(f'#monitor_window {{ background: {colors["bg"]};', style)
        self.assertIn(f'#close_button {{ color: {colors["muted"]};', style)
        self.assertIn("#app_title { font-size: 13px;", style)
        self.assertIn("#app_title { font-size: 20px;", theme.stylesheet(colors, 150))

    def test_text_size_is_the_windows_point_size_in_pixels_at_the_scale(self):
        self.assertEqual([theme.text_pixels(8, scale) for scale in (80, 100, 150)], [9, 11, 17])
        self.assertEqual(theme.text_pixels(10, 120), 16)


class WindowFrameTests(QtTestCase):
    def frame(self, prefs=Preferences(), *, demo=False):
        frame = WindowFrame(prefs, demo=demo)
        self.addCleanup(self.release, frame)
        self.placed = []
        frame.placed.connect(self.placed.append)
        self.header = QLabel("header")
        self.header.setFixedHeight(20)
        frame.add_header(self.header)
        frame.drag_by(self.header)
        frame.fit_height()
        frame.show()
        self.settle()
        return frame

    def add_rows(self, frame, count, height=40):
        for _ in range(count):
            row = QWidget()
            row.setFixedHeight(height)
            frame.body_layout.addWidget(row)
        self.settle()

    def move_mouse(self, widget, start, end):
        """Press at start, move to end and let go where the mouse is."""
        target = widget.mapToGlobal(end)
        QTest.mousePress(widget, LEFT, pos=start)
        QTest.mouseMove(widget, end)
        QTest.mouseRelease(widget, LEFT, pos=widget.mapFromGlobal(target))
        self.settle()

    def test_first_window_starts_at_the_right_side_and_restores_a_saved_place(self):
        first = self.frame()
        self.assertEqual((first.x(), first.y(), first.width()), (666, 140, 304))
        saved = self.frame(Preferences(window_x=120, window_y=90, window_width=420))
        self.assertEqual((saved.x(), saved.y(), saved.width()), (120, 90, 420))

    def test_dragging_a_header_moves_the_window_and_reports_its_place(self):
        frame = self.frame()
        self.move_mouse(self.header, QPoint(30, 10), QPoint(70, 35))
        self.assertEqual((frame.x(), frame.y()), (706, 165))
        self.assertEqual(self.placed, [{"window_x": 706, "window_y": 165}])

    def test_drag_between_displays_restores_transient_native_sizes(self):
        from monitor_app.qt import window_frame

        displays = (DISPLAY, (1200, 0, 2000, 500))
        self.replace(window_frame, "work_areas", lambda: displays)
        frame = self.frame(Preferences(window_x=350, window_y=200, window_width=404, window_height=350))
        QTest.mousePress(self.header, LEFT, pos=QPoint(30, 10))
        QTest.mouseMove(self.header, QPoint(960, 10))
        frame.resize(539, 467)  # A temporary logical resize reported by the OS.
        self.settle()
        self.assertEqual((frame.x(), frame.y(), frame.width(), frame.height()), (1280, 200, 404, 350))
        QTest.mouseRelease(self.header, LEFT, pos=QPoint(30, 10))
        self.settle()
        self.assertEqual((frame.width(), frame.height(), frame.requested_height), (404, 300, 350))
        self.assertEqual(self.placed, [{"window_x": 1280}])

        self.move_mouse(self.header, QPoint(30, 10), QPoint(-900, 10))
        self.assertEqual((frame.x(), frame.width(), frame.height()), (350, 404, 350))

    def test_click_without_a_move_reports_nothing(self):
        frame = self.frame()
        self.move_mouse(self.header, QPoint(30, 10), QPoint(30, 10))
        self.assertEqual((frame.x(), frame.y()), (666, 140))
        self.assertEqual(self.placed, [])

    def test_second_press_of_a_quick_pair_drags_too(self):
        frame = self.frame()
        QTest.mouseClick(self.header, LEFT, pos=QPoint(30, 10))

        def send(kind, position, button=LEFT, held=LEFT):
            event = QMouseEvent(kind, QPointF(position), QPointF(self.header.mapToGlobal(position)), button, held,
                                Qt.KeyboardModifier.NoModifier)
            self.app.sendEvent(self.header, event)

        # Qt reports the press that follows quickly as a double click instead of a press.
        send(QEvent.Type.MouseButtonDblClick, QPoint(30, 10))
        send(QEvent.Type.MouseMove, QPoint(70, 35), Qt.MouseButton.NoButton)
        send(QEvent.Type.MouseButtonRelease, QPoint(30, 10), held=Qt.MouseButton.NoButton)
        self.assertEqual((frame.x(), frame.y()), (706, 165))
        self.assertEqual(self.placed, [{"window_x": 706, "window_y": 165}])

    def test_window_dropped_below_the_display_reports_the_place_it_was_pulled_back_to(self):
        frame = self.frame(Preferences(window_x=400, window_y=100, window_height=260))
        self.move_mouse(self.header, QPoint(30, 10), QPoint(30, 590))
        self.assertEqual((frame.y(), frame.height()), (500, 200))
        self.assertEqual(self.placed, [{"window_y": 500}])

    def test_window_hidden_in_the_middle_of_a_drag_forgets_the_drag(self):
        frame = self.frame()
        QTest.mousePress(self.header, LEFT, pos=QPoint(30, 10))
        frame.hide()
        frame.show()
        QTest.mouseMove(self.header, QPoint(70, 35))
        QTest.mouseRelease(self.header, LEFT, pos=QPoint(70, 35))
        self.assertEqual((frame.x(), frame.y()), (666, 140))
        self.assertEqual(self.placed, [])

    def test_press_on_a_button_in_a_header_does_not_drag(self):
        frame = self.frame()
        button = QPushButton("x", self.header)
        button.setGeometry(0, 0, 20, 20)
        button.show()
        self.move_mouse(button, QPoint(5, 5), QPoint(60, 40))
        self.assertEqual((frame.x(), frame.y()), (666, 140))

    def test_bottom_right_corner_resizes_and_reports_the_size_only(self):
        frame = self.frame(Preferences(window_height=200))
        height = frame.height()
        self.move_mouse(frame.findChild(QWidget, "resize_bottom_right"), QPoint(6, 6), QPoint(56, 306))
        self.assertEqual((frame.x(), frame.y(), frame.width(), frame.height()), (666, 140, 354, height + 300))
        self.assertEqual(self.placed, [{"window_width": 354, "window_height": height + 300}])

    def test_top_left_corner_keeps_the_opposite_corner_and_reports_the_new_place(self):
        frame = self.frame(Preferences(window_x=400, window_y=300, window_height=240))
        self.assertEqual(frame.height(), 240)
        self.move_mouse(frame.findChild(QWidget, "resize_top_left"), QPoint(6, 6), QPoint(-34, -24))
        self.assertEqual((frame.x(), frame.y(), frame.width(), frame.height()), (360, 270, 344, 270))
        self.assertEqual(self.placed, [{"window_x": 360, "window_y": 270, "window_width": 344, "window_height": 270}])

    def test_automatic_height_disables_vertical_resize_and_uses_horizontal_corners(self):
        frame = self.frame(Preferences(window_auto_height=True, window_height=260))
        bottom = frame.findChild(QWidget, "resize_bottom")
        corner = frame.findChild(QWidget, "resize_top_right")
        self.assertFalse(bottom.isVisible())
        self.assertEqual(corner.cursor().shape(), Qt.CursorShape.SizeHorCursor)
        start = frame.y(), frame.height()
        self.move_mouse(corner, QPoint(6, 6), QPoint(56, -24))
        self.assertEqual((frame.y(), frame.height(), frame.width()), (*start, 354))
        self.assertIsNone(frame.requested_height)
        self.assertEqual(self.placed, [{"window_width": 354}])

    def test_resize_along_one_axis_reports_only_that_axis(self):
        frame = self.frame()
        self.move_mouse(frame.findChild(QWidget, "resize_bottom_right"), QPoint(6, 6), QPoint(56, 6))
        self.move_mouse(self.header, QPoint(30, 10), QPoint(70, 10))
        self.assertEqual(self.placed, [{"window_width": 354}, {"window_x": 706}])

    def test_right_button_pressed_during_a_drag_ends_it_at_the_place_reached(self):
        frame = self.frame()
        QTest.mousePress(self.header, LEFT, pos=QPoint(30, 10))
        QTest.mouseMove(self.header, QPoint(70, 35))
        QTest.mousePress(self.header, Qt.MouseButton.RightButton, pos=QPoint(30, 10))  # opens the menu
        self.assertEqual(self.placed, [{"window_x": 706, "window_y": 165}])
        QTest.mouseMove(self.header, QPoint(90, 60))
        QTest.mouseRelease(self.header, Qt.MouseButton.RightButton, pos=QPoint(30, 10))
        QTest.mouseRelease(self.header, LEFT, pos=QPoint(30, 10))
        self.assertEqual((frame.x(), frame.y()), (706, 165))

    def test_window_does_not_shrink_below_its_minimum_size(self):
        frame = self.frame(Preferences(window_x=400, window_y=300, window_width=400, window_height=300))
        self.move_mouse(frame.findChild(QWidget, "resize_bottom_right"), QPoint(6, 6), QPoint(-500, -500))
        self.assertEqual((frame.width(), frame.height()), (304, 200))
        self.assertEqual(self.placed, [{"window_width": 304, "window_height": 200}])
        self.move_mouse(frame.findChild(QWidget, "resize_bottom_right"), QPoint(6, 6), QPoint(-500, -500))
        self.assertEqual(len(self.placed), 1)  # Already at the minimum: nothing changed.

    def test_top_edge_stops_at_the_top_of_the_display(self):
        frame = self.frame(Preferences(window_x=400, window_y=50, window_height=240))
        self.move_mouse(frame.findChild(QWidget, "resize_top"), QPoint(100, 2), QPoint(100, -200))
        self.assertEqual((frame.y(), frame.height()), (0, 290))

    def test_demo_starts_at_the_default_place_with_automatic_height(self):
        frame = self.frame(Preferences(window_x=100, window_y=100, window_width=500, window_height=400), demo=True)
        self.assertEqual((frame.x(), frame.y(), frame.width(), frame.requested_height), (666, 140, 304, None))

    def test_window_is_as_tall_as_its_body_until_the_display_ends(self):
        frame = self.frame()
        chrome = frame.height() - frame.scroll.height()
        self.assertEqual((chrome, frame.scroll.height()), (28, 0))
        self.add_rows(frame, 3)
        self.assertEqual((frame.height(), frame.scroll.height()), (chrome + 120, 120))
        self.assertEqual(frame.scroll.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.add_rows(frame, 20)
        self.assertEqual((frame.y(), frame.y() + frame.height()), (140, DISPLAY[3]))
        self.assertEqual(frame.scroll.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.assertEqual(frame.scroll.verticalScrollBar().maximum(), 23 * 40 - frame.scroll.height())

    def test_body_that_shrinks_takes_the_window_back(self):
        frame = self.frame()
        self.add_rows(frame, 5)
        tall = frame.height()
        frame.body_layout.itemAt(0).widget().hide()
        self.settle()
        self.assertEqual(frame.height(), tall - 40)

    def test_height_the_user_chose_stays_when_the_body_changes(self):
        frame = self.frame(Preferences(window_height=260))
        self.add_rows(frame, 2)
        self.assertEqual(frame.height(), 260)
        self.assertEqual(frame.scroll.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.add_rows(frame, 10)
        self.assertEqual(frame.height(), 260)
        self.assertEqual(frame.scroll.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOn)

    def test_wrapped_text_counts_the_width_the_scrollbar_takes(self):
        frame = self.frame(Preferences(window_height=200))
        label = QLabel("word " * 400)
        label.setWordWrap(True)
        frame.body_layout.addWidget(label)
        self.settle()
        bar = frame.scroll.verticalScrollBar()
        self.assertEqual(frame.scroll.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.assertEqual(label.width(), frame.scroll.width() - bar.width())
        self.assertEqual(bar.maximum(), label.heightForWidth(label.width()) - frame.scroll.height())

    def test_close_request_is_passed_on_and_leaves_the_window_open(self):
        frame = self.frame()
        requests = []
        frame.close_requested.connect(lambda: requests.append("close"))
        event = QCloseEvent()
        self.app.sendEvent(frame, event)
        self.assertEqual((requests, event.isAccepted(), frame.isVisible()), (["close"], False, True))


class MainWindowTests(QtTestCase):
    def setUp(self):
        super().setUp()
        self.fake_sources()

    def window(self, prefs=Preferences(), *, has_tray=True, demo=False):
        save_preferences(prefs)
        window = MainWindow(demo=demo, has_tray=has_tray)
        self.addCleanup(window.close)
        self.results = []
        window.finished.connect(self.results.append)
        window.show()
        self.settle()
        return window

    def test_window_stays_on_top_without_a_frame_at_the_saved_opacity_and_theme(self):
        window = self.window(Preferences(opacity=70, theme="cream"))
        flags = window.frame.windowFlags()
        self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(flags & Qt.WindowType.FramelessWindowHint)
        self.assertAlmostEqual(window.frame.windowOpacity(), .7, places=2)
        self.assertIn(THEMES["cream"]["bg"], window.frame.styleSheet())
        self.assertEqual(window.frame.findChild(QLabel, "app_title").text(), "AI CLI Monitoring")

    def drag_title(self, window):
        title = window.frame.findChild(QLabel, "app_title")
        QTest.mousePress(title, LEFT, pos=QPoint(5, 5))
        QTest.mouseMove(title, QPoint(25, 45))
        QTest.mouseRelease(title, LEFT, pos=QPoint(5, 5))

    def test_dragging_the_toolbar_saves_the_new_place(self):
        window = self.window()
        self.drag_title(window)
        self.assertEqual((window.frame.x(), window.frame.y()), (686, 180))
        self.assertEqual(window.prefs, Preferences(window_x=686, window_y=180))
        self.assertEqual(load_preferences(), window.prefs)

    def test_resizing_saves_the_size_and_the_next_window_opens_with_it(self):
        window = self.window(Preferences(text_scale=150, window_height=240))
        self.assertEqual(window.frame.width(), 304)
        grip = window.frame.findChild(QWidget, "resize_bottom_right")
        QTest.mousePress(grip, LEFT, pos=QPoint(6, 6))
        QTest.mouseMove(grip, QPoint(56, 106))  # still above the bottom of the display
        QTest.mouseRelease(grip, LEFT, pos=QPoint(6, 6))
        height = window.frame.height()
        self.assertLess(window.frame.y() + height, DISPLAY[3])
        self.assertEqual(load_preferences(), Preferences(window_width=354, window_height=height, text_scale=150))
        again = self.window(load_preferences())
        self.assertEqual((again.frame.width(), again.frame.height()), (354, height))

    def test_demo_moves_without_saving(self):
        saved = Preferences(window_x=100, window_y=100)
        window = self.window(saved, demo=True)
        self.drag_title(window)
        self.assertEqual((window.frame.x(), window.frame.y()), (686, 180))
        self.assertEqual((window.prefs, load_preferences()), (saved, saved))

    def test_failed_save_is_logged_and_keeps_the_old_preferences(self):
        window = self.window()
        with patch.object(main_window, "update_preferences", side_effect=OSError("disk full")), \
                self.assertLogs(level="ERROR") as logs:
            self.drag_title(window)
        self.assertIn("WINDOW_POSITION_SAVE_ERROR", logs.output[0])
        self.assertEqual(window.prefs, Preferences())
        self.assertEqual((window.frame.x(), window.frame.y()), (686, 180))

    def test_close_button_and_escape_hide_the_window_while_a_tray_can_bring_it_back(self):
        window = self.window()
        QTest.mouseClick(window.frame.findChild(QPushButton, "close_button"), LEFT)
        self.assertFalse(window.frame.isVisible())
        window.handle_command("show")
        self.assertTrue(window.frame.isVisible())
        QTest.keyClick(window.frame, Qt.Key.Key_Escape)
        self.assertFalse(window.frame.isVisible())
        window.show()
        window.frame.close()  # the system's close request
        self.assertFalse(window.frame.isVisible())
        self.assertEqual(self.results, [])

    def test_close_button_quits_when_there_is_no_tray(self):
        window = self.window(has_tray=False)
        QTest.mouseClick(window.frame.findChild(QPushButton, "close_button"), LEFT)
        self.assertFalse(window.frame.isVisible())
        self.wait_for(lambda: self.results, "the end of the window")
        self.assertEqual(self.results, ["quit"])

    def test_menu_hides_restarts_and_quits(self):
        window = self.window()
        actions = {action.objectName(): action for action in window.menu.actions() if not action.isSeparator()}
        self.assertEqual(list(actions), ["menu_refresh", "menu_hide", "menu_restart", "menu_quit"])
        actions["menu_hide"].trigger()
        self.assertFalse(window.frame.isVisible())
        window.show()
        actions["menu_restart"].trigger()
        self.wait_for(lambda: self.results, "the end of the window")
        self.assertEqual(self.results, ["restart"])

    def test_menu_without_a_tray_only_quits(self):
        window = self.window(has_tray=False)
        actions = [action for action in window.menu.actions() if not action.isSeparator()]
        self.assertEqual([action.objectName() for action in actions], ["menu_refresh", "menu_quit"])
        actions[-1].trigger()
        self.wait_for(lambda: self.results, "the end of the window")
        self.assertEqual(self.results, ["quit"])

    def test_menu_follows_the_saved_language(self):
        window = self.window(Preferences(language="ko"))
        self.assertEqual(window.menu.actions()[-1].text(), "종료")

    def test_requests_after_shutdown_are_ignored(self):
        window = self.window()
        window.handle_command("quit")
        window.handle_command("restart")
        window.handle_command("show")
        window.show_if_hidden()
        window.close_window()
        self.wait_for(lambda: self.results, "the end of the window")
        self.settle()
        self.assertEqual(self.results, ["quit"])
        self.assertFalse(window.frame.isVisible())

    def test_hidden_window_returns_when_the_app_is_activated(self):
        window = self.window()
        with self.assertLogs(level="INFO") as logs:
            window.show_if_hidden()  # Visible already: nothing to do.
            window.hide()
            self.assertEqual(sum("WINDOW_SHOW" in line for line in logs.output), 0)
            window.show_if_hidden()
        self.assertTrue(window.frame.isVisible())
        self.assertEqual(sum("WINDOW_SHOW" in line for line in logs.output), 1)


class MonitorTrayTests(QtTestCase):
    def test_menu_choices_are_reported_as_commands(self):
        tray = MonitorTray(ICON, "en", demo=False)
        self.addCleanup(self.release, tray)
        chosen = []
        tray.selected.connect(chosen.append)
        # The macOS icon only opens the menu, so its menu also hides the window.
        commands = (["show", "hide", "refresh", "restart", "quit"] if sys.platform == "darwin"
                    else ["show", "restart", "quit"])
        self.assertEqual([item[0] for item in MENU_ITEMS if item is not None], commands)
        for command in commands:
            tray.action(command).trigger()
        self.assertEqual(chosen, commands)

    def test_labels_follow_the_language(self):
        tray = MonitorTray(ICON, "en", demo=False)
        self.addCleanup(self.release, tray)
        self.assertEqual((tray.action("show").text(), tray.action("quit").text()), ("Open AI CLI Monitoring", "Quit"))
        tray.set_language("ko")
        self.assertEqual((tray.action("show").text(), tray.action("quit").text()), ("AI CLI 모니터 열기", "종료"))

    def test_notification_goes_to_the_icon_where_the_system_shows_them(self):
        tray = MonitorTray(ICON, "en", demo=False)
        self.addCleanup(self.release, tray)
        with patch.object(QSystemTrayIcon, "showMessage") as show_message, \
             patch.object(QSystemTrayIcon, "isVisible", return_value=True), \
             patch.object(QSystemTrayIcon, "supportsMessages", return_value=True) as supported:
            tray.show_notification("Claude completed", "Project")
            show_message.assert_called_once_with("Claude completed", "Project", QSystemTrayIcon.MessageIcon.Information)
            supported.return_value = False
            tray.show_notification("Claude completed", "Project")
            show_message.assert_called_once()


class FakeLock:
    def __init__(self, *, free=True):
        self.free, self.closed, self.on_show_request = free, 0, None

    def acquire(self):
        return self.free

    def close(self):
        self.closed += 1


class FakeWatch:
    def __init__(self):
        self.stopped = 0

    def stop(self):
        self.stopped += 1


class RunAppTests(QtTestCase):
    def setUp(self):
        super().setUp()
        self.lock, self.watch, self.requests = FakeLock(), FakeWatch(), None
        self.frames, self.windows = [], []
        self.bind_children = Mock()  # On Windows the real one would tie the test runner's children to a job.
        self.addCleanup(self.app.setQuitOnLastWindowClosed, self.app.quitOnLastWindowClosed())

        def instance_lock(demo, on_show_request):
            self.lock.demo, self.lock.on_show_request = demo, on_show_request
            return self.lock

        def start_watch(requests):
            self.requests = requests
            return self.watch

        def main_window(**options):
            self.windows.append(MainWindow(**options))
            return self.windows[-1]

        # The off-screen desktop has no tray; with one, the window hides instead of quitting when it is closed.
        for target, name, value in ((qt_app, "instance_lock", instance_lock),
                                    (qt_app, "start_app_switch_watch", start_watch),
                                    (qt_app, "MainWindow", main_window),
                                    (qt_app.process_job, "bind_children", self.bind_children),
                                    (MonitorTray, "available", True)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def frame(self):
        return next(widget for widget in self.app.topLevelWidgets() if isinstance(widget, WindowFrame))

    def tray(self):
        return self.app.findChild(MonitorTray, "monitor_tray")

    def run_app(self, *steps):
        """Run the app and carry out the steps one after another, 30 ms apart, once its loop turns."""
        done = []
        timers = QObject()  # Owns the pending step, so a loop that ends early leaves none behind for the next test.

        def step(index=0):
            if index == 0:
                self.frames.append(self.frame())
            steps[index]()
            if index + 1 < len(steps):
                QTimer.singleShot(30, timers, lambda: step(index + 1))
            else:
                done.append(True)

        QTimer.singleShot(0, timers, step)
        watchdog = QTimer(timers)
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(self.app.exit)
        watchdog.start(5000)
        try:
            result = qt_app.run_app(demo=True)
            ran_out = not watchdog.isActive()
        finally:
            self.release(timers)
        self.assertFalse(ran_out, "the app did not end by itself")
        self.assertEqual(done, [True])
        return result

    def test_language_saved_in_the_options_relabels_the_tray_menu(self):
        labels = []
        self.run_app(lambda: self.windows[0].language_changed.emit("ko"),
                     lambda: labels.append(self.tray().action("quit").text()),
                     lambda: self.tray().action("quit").trigger())
        self.assertEqual(labels, ["종료"])

    def test_tray_quit_ends_the_app_and_releases_window_tray_watch_and_lock(self):
        visible = []
        result = self.run_app(lambda: visible.append(self.frame().isVisible()),
                              lambda: self.tray().action("quit").trigger())
        self.assertEqual((result, visible), ("quit", [True]))
        self.assertTrue(self.lock.demo)
        self.assertEqual((self.lock.closed, self.watch.stopped, self.bind_children.call_count), (1, 1, 1))
        self.assertFalse(shiboken6.isValid(self.frames[0]))
        self.assertFalse(shiboken6.isValid(self.windows[0]))
        self.assertIsNone(self.tray())
        self.assertEqual([w for w in self.app.topLevelWidgets() if isinstance(w, WindowFrame)], [])

    def test_tray_restart_is_reported_and_a_second_run_starts_clean(self):
        self.assertEqual(self.run_app(lambda: self.tray().action("restart").trigger()), "restart")
        self.assertEqual(self.run_app(lambda: self.tray().action("quit").trigger()), "quit")
        self.assertEqual((self.lock.closed, self.watch.stopped), (2, 2))
        self.assertFalse(any(shiboken6.isValid(frame) for frame in self.frames))

    def test_second_launch_only_reports_that_the_app_is_running(self):
        self.lock.free = False
        self.assertEqual(qt_app.run_app(demo=True), "already_running")
        self.assertEqual((self.lock.closed, self.bind_children.call_count), (1, 0))
        self.assertIsNone(self.requests)
        self.assertEqual([w for w in self.app.topLevelWidgets() if isinstance(w, WindowFrame)], [])

    def test_show_request_from_another_thread_brings_the_hidden_window_back(self):
        seen = []

        def ask_from_a_listener_thread():
            self.frame().hide()
            thread = threading.Thread(target=self.lock.on_show_request)
            thread.start()
            thread.join()
            seen.append(self.frame().isVisible())  # Not yet: the request waits for the Qt thread.

        result = self.run_app(ask_from_a_listener_thread, lambda: seen.append(self.frame().isVisible()),
                              lambda: self.tray().action("quit").trigger())
        self.assertEqual((result, seen), ("quit", [False, True]))

    def test_app_switch_from_another_thread_reaches_the_window_on_the_qt_thread(self):
        handled, seen = [], []
        focus = ServiceFocus("claude", time.time())

        def report():
            thread = threading.Thread(target=self.requests.service_focused.emit, args=(focus,))
            thread.start()
            thread.join()
            handled.append(len(seen))  # Not yet: the report waits for the Qt thread.

        def acknowledge(_sessions, provider, through):
            seen.append((provider, through, threading.current_thread() is threading.main_thread()))

        with patch.object(MonitorSessionUpdates, "acknowledge_focused_service", acknowledge):
            self.run_app(report, lambda: handled.append(len(seen)), lambda: self.tray().action("quit").trigger())
        self.assertEqual(handled, [0, 1])
        self.assertEqual(seen, [("claude", focus.through, True)])

    def test_request_still_queued_at_shutdown_does_not_reach_the_released_window(self):
        def activate_and_quit():
            self.frame().hide()
            self.requests.activated.emit()
            self.lock.on_show_request()
            self.tray().action("quit").trigger()

        with self.assertLogs(level="INFO") as logs:
            self.assertEqual(self.run_app(activate_and_quit), "quit")
            # The next run turns the event loop again; nothing of the first run may still be delivered.
            self.assertEqual(self.run_app(lambda: self.tray().action("quit").trigger()), "quit")
        self.assertEqual(sum("WINDOW_SHOW" in line for line in logs.output), 2)  # one per start
        self.assertFalse(any(shiboken6.isValid(window) for window in self.windows))
        self.lock.on_show_request()  # A listener thread that reports late finds nobody to tell.

    def test_quit_request_from_the_system_shuts_the_window_down_in_order(self):
        with self.assertLogs(level="INFO") as logs:
            self.assertEqual(self.run_app(QApplication.quit), "quit")
        self.assertTrue(any("SHUTDOWN_REQUEST reason=quit" in line for line in logs.output))
        self.assertFalse(shiboken6.isValid(self.frames[0]))

    def test_window_that_fails_to_start_still_releases_the_lock(self):
        with patch.object(qt_app, "MainWindow", side_effect=RuntimeError("no window")), \
                self.assertRaises(RuntimeError):
            qt_app.run_app(demo=True)
        self.assertEqual(self.lock.closed, 1)
        self.assertIsNone(self.tray())
        self.lock.on_show_request()  # Nobody is left to show; the request is dropped.


if __name__ == "__main__":
    unittest.main()
