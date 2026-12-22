"""Exercise the split window option, docking gestures and restoration from saved settings."""
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton, QWidget

from monitor_app.monitor_preferences import Preferences, load_preferences, save_preferences
from monitor_app.qt.main_window import MainWindow
from monitor_app.qt import window_dock_controller, window_frame
from monitor_app.window_docking import DockLink
from tests.qt_support import DISPLAY, QtTestCase


LEFT = Qt.MouseButton.LeftButton
NO_BUTTON = Qt.MouseButton.NoButton
NO_MODIFIER = Qt.KeyboardModifier.NoModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
RECTANGLES = {
    "claude": (20, 30, 304, 210),
    "antigravity": (350, 30, 304, 210),
    "codex": (670, 325, 304, 210),
}


class SplitWindowTests(QtTestCase):
    def setUp(self):
        super().setUp()
        self.fake_sources()
        self.replace(window_dock_controller, "work_areas", lambda: (DISPLAY,))
        self.windows = []
        self.addCleanup(self.close_windows)

    def start(self):
        window = MainWindow(demo=False, has_tray=True)
        self.windows.append(window)
        window.show()
        self.settle()
        return window

    def close_windows(self):
        while self.windows:
            self.windows.pop().close()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def drag(self, frame, target, modifier=NO_MODIFIER):
        handle = frame.findChild(QWidget, "monitor_toolbar")
        start = handle.mapToGlobal(QPoint(16, 12))
        finish = start + QPoint(*target) - frame.pos()
        for kind, position, button, buttons in (
            (QEvent.Type.MouseButtonPress, start, LEFT, LEFT),
            (QEvent.Type.MouseMove, finish, NO_BUTTON, LEFT),
            (QEvent.Type.MouseButtonRelease, finish, LEFT, NO_BUTTON),
        ):
            event = QMouseEvent(kind, QPointF(handle.mapFromGlobal(position)), QPointF(position), button, buttons, modifier)
            self.app.sendEvent(handle, event)
        self.settle()

    def pull(self, frame, grip_name, distance):
        grip = frame.findChild(QWidget, grip_name)
        start = grip.mapToGlobal(QPoint(50, 1))
        for kind, moved, button, buttons in (
            (QEvent.Type.MouseButtonPress, 0, LEFT, LEFT),
            (QEvent.Type.MouseMove, distance // 2, NO_BUTTON, LEFT),
            (QEvent.Type.MouseMove, distance, NO_BUTTON, LEFT),
            (QEvent.Type.MouseButtonRelease, distance, LEFT, NO_BUTTON),
        ):
            position = start + QPoint(0, moved)
            local = QPointF(grip.mapFromGlobal(position))
            self.app.sendEvent(grip, QMouseEvent(kind, local, QPointF(position), button, buttons, NO_MODIFIER))
            self.settle()

    def apply_mode(self, window, mode):
        window.show_options()
        window.options.window_mode_picker.setCurrentIndex(window.options.window_mode_picker.findData(mode))
        QTest.mouseClick(window.options.save_button, LEFT)
        self.wait_for(lambda: window.options is None, "window layout save")
        self.settle()

    def test_applies_both_modes_and_reuses_one_service_view_per_provider(self):
        save_preferences(Preferences(window_x=40, window_y=80, split_window_rectangles=RECTANGLES,
                                     window_auto_height=False, window_height=240))
        window = self.start()
        self.assertTrue(window.frame.isVisible())
        self.assertIs(window.claude_list.window(), window.frame)
        self.apply_mode(window, "split")
        self.assertFalse(window.frame.isVisible())
        frames = window._views.frames
        self.assertTrue(all(frame.isVisible() for frame in frames.values()))
        for name, service in (("claude_list", "claude"), ("antigravity_list", "antigravity"), ("gpt_list", "codex")):
            self.assertIs(getattr(window, name).window(), frames[service])
        window.hide()
        self.assertTrue(all(frame.isHidden() for frame in frames.values()))
        window.show()
        self.assertTrue(all(frame.isVisible() for frame in frames.values()))
        self.assertEqual(self.session_updates.call_count, 1)
        self.apply_mode(window, "integrated")
        self.assertTrue(window.frame.isVisible())
        self.assertEqual((window.frame.x(), window.frame.y(), window.frame.height()), (40, 80, 240))
        self.assertIs(window.gpt_list.window(), window.frame)
        self.assertTrue(all(frame.isHidden() for frame in frames.values()))
        self.apply_mode(window, "split")
        self.assertEqual(load_preferences().window_mode, "split")
        self.assertIs(window.gpt_list.window(), frames["codex"])

    def test_restoring_after_a_display_is_removed_leaves_each_toolbar_reachable(self):
        area = ((0, 0, 590, 700),)
        self.replace(window_frame, "work_areas", lambda: area)
        self.replace(window_dock_controller, "work_areas", lambda: area)
        links = (DockLink("claude", "antigravity", "horizontal"), DockLink("antigravity", "codex", "horizontal"))
        save_preferences(Preferences(window_mode="split", split_window_rectangles=RECTANGLES,
                                     split_window_links=links))
        window = self.start()
        self.assertTrue(all(0 <= frame.x() + 40 < 590 for frame in window._views.frames.values()))
        self.assertEqual(load_preferences().split_window_links, links)

    def test_vertical_stack_stays_inside_one_screen_with_independent_scroll_areas(self):
        links = (DockLink("claude", "antigravity", "vertical"), DockLink("antigravity", "codex", "vertical"))
        rectangles = dict.fromkeys(RECTANGLES, (50, 25, 304, 420))
        save_preferences(Preferences(window_mode="split", window_auto_height=False,
                                     split_window_rectangles=rectangles, split_window_links=links))
        window = self.start()
        stack = [window._views.frames[service] for service in RECTANGLES]
        self.assertEqual([frame.x() for frame in stack], [50, 50, 50])
        for above, below in zip(stack, stack[1:]):
            self.assertEqual(above.y() + above.height(), below.y())
            self.assertIsNot(above.scroll, below.scroll)
        self.assertGreaterEqual(stack[0].y(), DISPLAY[1])
        self.assertLessEqual(stack[-1].y() + stack[-1].height(), DISPLAY[3])
        self.assertEqual([frame.requested_height for frame in stack], [420, 420, 420])

    def test_window_beside_a_vertical_stack_can_use_the_whole_screen_height(self):
        screen_height = DISPLAY[3] - DISPLAY[1]
        for neighbor in ("codex", "antigravity"):  # the upper and the lower window of the stack
            with self.subTest(neighbor=neighbor):
                links = (DockLink("claude", neighbor, "horizontal"), DockLink("codex", "antigravity", "vertical"))
                rectangles = dict.fromkeys(RECTANGLES, (20, DISPLAY[1], 304, 210))
                save_preferences(Preferences(window_mode="split", window_auto_height=False,
                                             split_window_rectangles=rectangles, split_window_links=links))
                frames = self.start()._views.frames
                claude = frames["claude"]
                self.pull(claude, "resize_bottom", screen_height)
                self.assertEqual(claude.y(), frames[neighbor].y())
                self.assertEqual(claude.y() + claude.height(), DISPLAY[3])
                self.assertEqual(frames["codex"].y(), DISPLAY[1])
                self.assertEqual([frames[service].height() for service in ("codex", "antigravity")], [210, 210])
                self.close_windows()

    def start_stack(self):
        links = (DockLink("codex", "antigravity", "vertical"),)
        rectangles = {**RECTANGLES, "codex": (350, 50, 304, 210), "antigravity": (350, 260, 304, 300)}
        save_preferences(Preferences(window_mode="split", window_auto_height=False,
                                     split_window_rectangles=rectangles, split_window_links=links))
        frames = self.start()._views.frames
        return frames["codex"], frames["antigravity"]

    def test_lower_stacked_window_grows_past_half_the_screen(self):
        upper, lower = self.start_stack()
        self.pull(lower, "resize_bottom", 400)
        self.assertEqual((upper.y(), upper.height()), (50, 210))
        self.assertEqual((lower.y(), lower.y() + lower.height()), (260, DISPLAY[3]))
        self.assertGreater(lower.height(), (DISPLAY[3] - DISPLAY[1]) // 2)
        self.assertEqual(load_preferences().split_window_rectangles["antigravity"], (350, 260, 304, 440))

    def test_either_side_of_the_shared_border_resizes_the_upper_window(self):
        for lower_side in (False, True):
            with self.subTest(lower_side=lower_side):
                upper, lower = self.start_stack()
                grip = (lower, "resize_top") if lower_side else (upper, "resize_bottom")
                self.pull(*grip, 200)
                self.assertEqual((upper.y(), upper.height()), (50, 410))
                self.assertEqual((lower.y(), lower.height()), (460, 240))  # gives way at the bottom of the screen
                self.pull(*grip, -150)
                self.assertEqual((upper.y(), upper.height()), (50, 260))
                self.assertEqual((lower.y(), lower.height()), (310, 240))
                saved = load_preferences().split_window_rectangles
                self.assertEqual((saved["codex"][3], saved["antigravity"][3]), (260, 240))
                self.close_windows()

    def test_detached_window_resizes_from_its_own_top_edge(self):
        upper, lower = self.start_stack()
        QTest.mouseClick(lower.findChild(QPushButton, "detach_button"), LEFT)
        self.pull(lower, "resize_top", 50)
        self.assertEqual((upper.y(), upper.height()), (50, 210))
        self.assertEqual((lower.y(), lower.height()), (310, 250))

    def test_docked_windows_ignore_temporary_native_sizes(self):
        links = (DockLink("claude", "antigravity", "horizontal"),)
        save_preferences(Preferences(window_mode="split", window_auto_height=False,
                                     split_window_rectangles=RECTANGLES, split_window_links=links))
        frames = self.start()._views.frames
        claude, antigravity = frames["claude"], frames["antigravity"]
        claude.resize(405, 280)
        antigravity.resize(228, 157)
        self.settle()
        self.drag(claude, (55, 42))
        self.assertEqual(antigravity.x(), claude.x() + 304)
        self.assertEqual((claude.width(), antigravity.width()), (304, 304))
        saved = load_preferences()
        self.assertEqual(saved.split_window_links, links)
        self.assertEqual(saved.split_window_rectangles["claude"], (55, 42, 304, 210))
        self.assertEqual(saved.split_window_rectangles["antigravity"], (359, 42, 304, 210))

    def test_drag_attach_move_detach_and_reopen_using_saved_placement(self):
        save_preferences(Preferences(window_mode="split", window_auto_height=False, window_height=220,
                                     split_window_rectangles=RECTANGLES))
        window = self.start()
        frames = window._views.frames
        claude, ag, gpt = (frames[service] for service in ("claude", "antigravity", "codex"))
        self.drag(ag, (332, 47))
        self.assertEqual((ag.x(), ag.y()), (claude.x() + claude.width(), claude.y()))
        self.assertEqual(load_preferences().split_window_links, (DockLink("claude", "antigravity", "horizontal"),))
        self.drag(claude, (55, 42))
        self.assertEqual((ag.x(), ag.y()), (claude.x() + claude.width(), claude.y()))
        self.drag(gpt, (claude.x() + 8, claude.y() + claude.height() + 6))
        self.assertEqual((gpt.x(), gpt.y()), (claude.x(), claude.y() + claude.height()))
        saved = load_preferences()
        self.assertEqual(saved.split_window_links, (
            DockLink("claude", "antigravity", "horizontal"),
            DockLink("claude", "codex", "vertical"),
        ))
        geometry = {service: frame.geometry().getRect() for service, frame in frames.items()}
        self.assertEqual(saved.split_window_rectangles, geometry)

        self.close_windows()
        reopened = self.start()
        frames = reopened._views.frames
        self.assertEqual({service: frame.geometry().getRect() for service, frame in frames.items()}, geometry)
        self.assertEqual(reopened.prefs.split_window_links, saved.split_window_links)
        detach = frames["codex"].findChild(QPushButton, "detach_button")
        QTest.mouseClick(detach, LEFT)
        self.assertEqual(load_preferences().split_window_links, saved.split_window_links[:1])

        self.drag(frames["antigravity"], (600, 300), SHIFT)
        self.assertEqual(load_preferences().split_window_links, ())
        self.assertEqual(frames["claude"].geometry().getRect(), geometry["claude"])
