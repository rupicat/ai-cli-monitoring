"""Exercise the Qt options window and its integrations tab, alone and opened from the main window, drawn off screen."""

import json
import os
import threading
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import Mock

from tests.qt_support import DISPLAY, QtTestCase

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFont, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QLineEdit, QMessageBox, QPushButton

from monitor_app import integration_status
from monitor_app.qt.app import connect_integration_status
from monitor_app.claude_status import ClaudeStatus
from monitor_app.display_options import save_display_options
from monitor_app.hook_integrations import IntegrationStatus
from monitor_app.monitor_i18n import Message
from monitor_app.monitor_preferences import (
    THEMES, Preferences, load_preferences, save_preferences, update_preferences,
)
from monitor_app.qt import integration_tab, main_window, options_window
from monitor_app.qt.integration_tab import IntegrationTab
from monitor_app.qt.main_window import MainWindow
from monitor_app.qt.options_window import OptionsWindow
from monitor_app.session_tree import SessionRow

LEFT = Qt.MouseButton.LeftButton


class FakeService:
    """A service whose hooks the integrations tab can ask about and change."""

    def __init__(self, provider, label, state):
        self.provider, self.label, self.state = provider, label, state
        self.applied = []  # the remove flag of every change asked for
        self.changes = True  # what apply reports: whether it changed the settings
        self.error = None

    def status(self):
        if isinstance(self.state, Exception):
            raise self.state
        return self.state

    def apply(self, *, remove=False):
        if self.error is not None:
            raise self.error
        self.applied.append(remove)
        self.state = IntegrationStatus.NOT_INSTALLED if remove else IntegrationStatus.INSTALLED
        return self.changes


class OptionsTestCase(QtTestCase):
    def setUp(self):
        super().setUp()
        self.services = (FakeService("codex", "Codex", IntegrationStatus.NOT_INSTALLED),
                         FakeService("claude", "Claude", IntegrationStatus.INSTALLED),
                         FakeService("antigravity", "Antigravity", IntegrationStatus.REPAIR_NEEDED))
        self.replace(integration_tab, "integrations", lambda: self.services)
        self.replace(integration_tab, "read_app_version", lambda: "1.2.3")
        self.errors = []  # title and text of every error box the options window put up
        self.error_formats = []
        self.replace(options_window, "QMessageBox", self.error_box())
        self.save = self.replace(options_window, "save_display_options", Mock())
        self.replace(options_window.startup_shortcut, "autostart_enabled", lambda: False)

    def error_box(self):
        """A message box that is not put on screen; the test reads what it would have said."""
        test = self

        class ErrorBox:
            Icon, StandardButton = QMessageBox.Icon, QMessageBox.StandardButton

            def __init__(self, icon, title, words, buttons, parent):
                test.assertEqual((icon, buttons), (self.Icon.Critical, self.StandardButton.Ok))
                self.said, self.format = (title, words), None

            def setTextFormat(self, text_format):
                self.format = text_format

            def exec(self):
                test.errors.append(self.said)
                test.error_formats.append(self.format)

        return ErrorBox

    def part(self, window, kind, name):
        found = window.findChild(kind, name)
        self.assertIsNotNone(found, name)
        return found


class OptionsWindowTests(OptionsTestCase):
    def setUp(self):
        super().setUp()
        self.prefs = Preferences(language="en")
        self.background = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.background.shutdown)

    def options(self, *, demo=False, display=DISPLAY):
        window = OptionsWindow(lambda: self.prefs, demo=demo, background=self.background, work_area=lambda: display)
        self.addCleanup(self.release, window)
        self.saved, self.tried = [], []
        window.saved.connect(self.saved.append)
        window.previewed.connect(self.tried.append)
        window.show()
        self.settle()
        return window

    def click(self, window, name):
        button = self.part(window, QPushButton, name)
        self.assertTrue(button.isVisible(), f"{name} is on a tab that is not in front")
        QTest.mouseClick(button, LEFT)

    def test_controls_show_the_current_preferences(self):
        self.prefs = Preferences(language="ko", theme="cream", text_scale=120, opacity=85, refresh_seconds=300,
                                 session_paging=False, gpt_page_size=9, show_gpt_usage=False, notify_sound=False,
                                 sound_files={"claude": "/sounds/a-very-long-file-name-for-the-claude-alert.wav"})
        window = self.options()
        self.assertEqual(window.windowTitle(), "AI CLI 모니터 · 옵션")
        self.assertEqual([window.tabs.tabText(index) for index in range(window.tabs.count())],
                         ["표시 설정", "표시 항목", "연동 관리", "알람", "플러그인"])
        self.assertLess(window.tabs.tabBar().mapTo(window, window.tabs.tabBar().tabRect(4).topRight()).x(),
                        window.width())
        self.assertEqual((window.language_picker.currentText(), window.theme_picker.currentText(),
                          window.text_size_picker.currentText()), ("한국어", "웜 크림", "120%"))
        self.assertEqual((window.opacity_slider.value() * 5, window.opacity_readout.text()), (85, "85%"))
        self.assertEqual(window.refresh_seconds.value(), 300)
        self.assertFalse(window.paging_check.isChecked())
        field = self.part(window, QLineEdit, "gpt_page_size")
        self.assertEqual((field.text(), field.isEnabled()), ("9", False))  # no paging, so no page size to set
        self.assertFalse(self.part(window, QCheckBox, "show_gpt_usage").isChecked())
        self.assertTrue(self.part(window, QCheckBox, "show_claude_sessions").isChecked())
        self.assertFalse(window.notify_sound_check.isChecked())
        self.assertEqual(self.part(window, QLabel, "sound_file_claude").text(), "a-very-long-file-na…de-alert.wav")
        self.assertEqual(self.part(window, QLabel, "sound_file_codex").text(), "기본 음원")
        self.assertEqual([self.part(window, QPushButton, f"reset_sound_{name}").isEnabled()
                          for name in ("claude", "codex")], [True, False])
        self.assertEqual(window.autostart_check.isEnabled(), os.name == "nt")
        self.assertFalse(self.options(demo=True).autostart_check.isEnabled())

    def test_codex_auto_resume_is_opt_in_and_saved_only_on_apply(self):
        self.save.side_effect = save_display_options
        window = self.options()
        toggle = self.part(window, QCheckBox, "codex_auto_resume")
        other = self.part(window, QCheckBox, "antigravity_auto_resume")
        self.assertFalse(toggle.isChecked())
        self.assertFalse(other.isChecked())
        toggle.setChecked(True)
        other.setChecked(True)
        self.click(window, "cancel_button")
        self.save.assert_not_called()
        self.assertEqual(load_preferences().codex_auto_resume_since, 0)
        self.assertEqual(load_preferences().antigravity_auto_resume_since, 0)

        window = self.options()
        self.part(window, QCheckBox, "codex_auto_resume").setChecked(True)
        self.part(window, QCheckBox, "antigravity_auto_resume").setChecked(True)
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "Codex auto-resume setting")
        self.prefs = load_preferences()
        self.assertGreater(self.prefs.codex_auto_resume_since, 0)
        self.assertGreater(self.prefs.antigravity_auto_resume_since, 0)

        window = self.options()
        toggle = self.part(window, QCheckBox, "codex_auto_resume")
        self.assertTrue(toggle.isChecked())
        toggle.setChecked(False)
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "Codex auto-resume disabled")
        self.assertEqual(load_preferences().codex_auto_resume_since, 0)

    def test_window_mode_is_selected_in_options_and_only_saved_on_apply(self):
        self.prefs = Preferences(language="ko")
        self.save.side_effect = save_display_options
        window = self.options()
        picker = window.window_mode_picker
        self.assertEqual((picker.currentData(), picker.currentText()), ("integrated", "통합 창"))
        picker.setCurrentIndex(picker.findData("split"))
        self.assertEqual(picker.currentText(), "AI별 분리 창")
        self.assertEqual(self.tried, [])
        self.click(window, "cancel_button")
        self.save.assert_not_called()
        self.assertEqual(load_preferences().window_mode, "integrated")

        window = self.options()
        picker = window.window_mode_picker
        picker.setCurrentIndex(picker.findData("split"))
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "the window mode save")
        self.assertEqual(self.saved[0].window_mode, "split")
        self.assertEqual(load_preferences().window_mode, "split")

    def test_theme_text_size_and_opacity_are_tried_out_as_they_change_and_cancel_saves_nothing(self):
        window = self.options()
        closed = []
        window.finished.connect(closed.append)
        window.theme_picker.setCurrentIndex(window.theme_picker.findData("white"))
        window.text_size_picker.setCurrentIndex(window.text_size_picker.findData(130))
        window.opacity_slider.setValue(12)
        self.assertEqual([(tried.theme, tried.text_scale, tried.opacity) for tried in self.tried],
                         [("white", 100, 100), ("white", 130, 100), ("white", 130, 60)])
        self.assertEqual(window.opacity_readout.text(), "60%")
        self.assertEqual(self.tried[-1].language, "en")
        window.language_picker.setCurrentIndex(window.language_picker.findData("ko"))
        self.assertEqual(len(self.tried), 3)  # the language changes only when saved
        self.click(window, "cancel_button")
        self.assertEqual(closed, [QDialog.DialogCode.Rejected])
        self.assertEqual(self.saved, [])
        self.save.assert_not_called()

    def test_opacity_between_two_steps_of_the_slider_stays_as_saved_until_the_slider_moves(self):
        self.prefs = Preferences(language="en", opacity=83)
        window = self.options()
        self.assertEqual(window.opacity_readout.text(), "83%")
        window.theme_picker.setCurrentIndex(window.theme_picker.findData("white"))
        self.assertEqual(self.tried[-1].opacity, 83)
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "the save")
        self.assertEqual(self.saved[0].opacity, 83)
        window = self.options()
        window.opacity_slider.setValue(window.opacity_slider.value() - 1)
        self.assertEqual((window.opacity_readout.text(), self.tried[-1].opacity), ("80%", 80))
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "the save")
        self.assertEqual(self.saved[0].opacity, 80)

    def test_escape_and_the_close_button_cancel(self):
        for close in (lambda window: QTest.keyClick(window, Qt.Key.Key_Escape), lambda window: window.close()):
            window = self.options()
            closed = []
            window.finished.connect(closed.append)
            close(window)
            self.assertEqual(closed, [QDialog.DialogCode.Rejected])
        self.assertEqual(self.saved, [])

    def test_refresh_interval_outside_its_limits_is_not_saved_and_the_user_is_told_why(self):
        window = self.options()
        for seconds in (29, 3601):
            window.refresh_seconds.setValue(seconds)
            self.click(window, "save_button")
            self.assertEqual(self.errors[-1],
                             ("Invalid setting", "Enter a usage refresh interval from 30 to 3600 seconds."))
        self.assertEqual(len(self.errors), 2)
        self.assertTrue(window.isVisible())
        self.assertEqual(self.saved, [])
        self.save.assert_not_called()
        window.refresh_seconds.setValue(60)
        window.refresh_seconds.stepBy(-5)  # the arrows stop at the limits
        self.assertEqual(window.refresh_seconds.value(), 30)
        window.refresh_seconds.stepBy(1)
        self.assertEqual(window.refresh_seconds.value(), 60)

    def test_emptied_refresh_interval_stays_empty_and_is_not_saved(self):
        window = self.options()
        field = window.refresh_seconds
        field.setFocus()
        field.selectAll()
        QTest.keyClick(field, Qt.Key.Key_Delete)
        QTest.keyClick(field, Qt.Key.Key_Return)  # ends the typing, as leaving the field does
        self.assertEqual(field.text(), "")  # not the interval from before
        self.assertEqual(self.saved, [])  # and Return in a field does not save
        self.click(window, "save_button")
        self.assertEqual(self.errors, [("Invalid setting", "Enter the usage refresh interval in seconds.")])
        self.assertTrue(window.isVisible())
        self.save.assert_not_called()
        QTest.keyClicks(field, "45")
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "the save")
        self.assertEqual(self.saved[0].refresh_seconds, 45)
        field.clear()
        field.stepBy(1)  # the arrows start again from the shortest interval
        self.assertEqual(field.value(), 30)

    def test_page_size_must_be_a_whole_number_from_one_while_paging_is_on(self):
        window = self.options()
        field = self.part(window, QLineEdit, "antigravity_page_size")
        for typed in ("0", "many", ""):
            field.setText(typed)
            self.click(window, "save_button")
            self.assertEqual(self.errors[-1][1], "Enter at least 1 row per page for Antigravity.")
        self.assertEqual(len(self.errors), 3)
        self.assertTrue(field.hasFocus())
        self.assertEqual(self.saved, [])
        window.paging_check.setChecked(False)  # without paging the sizes are left as they were
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "the save")
        self.assertEqual((self.saved[0].session_paging, self.saved[0].antigravity_page_size), (False, 6))

    def test_apply_saves_away_from_the_screen_thread_and_reports_what_was_saved(self):
        window = self.options()
        threads, closed = [], []
        self.save.side_effect = lambda *_args: threads.append(threading.current_thread())
        window.finished.connect(closed.append)
        window.language_picker.setCurrentIndex(window.language_picker.findData("ko"))
        window.theme_picker.setCurrentIndex(window.theme_picker.findData("black"))
        window.text_size_picker.setCurrentIndex(window.text_size_picker.findData(90))
        window.opacity_slider.setValue(16)
        window.refresh_seconds.setValue(120)
        window.autostart_check.setChecked(True)
        self.part(window, QLineEdit, "claude_page_size").setText("3")
        self.part(window, QCheckBox, "show_antigravity_usage").setChecked(False)
        self.part(window, QCheckBox, "show_antigravity_sessions").setChecked(False)
        window.notify_sound_check.setChecked(False)
        self.assertFalse(window.quota_reset_check.isChecked())
        self.assertFalse(window.quota_low_check.isChecked())
        window.quota_reset_check.setChecked(True)
        window.quota_low_check.setChecked(True)
        self.assertEqual(window.quota_warning_percent.value(), 20)
        window.quota_warning_percent.setValue(10)
        self.assertFalse(window.compact_mode_check.isChecked())
        window.compact_mode_check.setChecked(True)
        self.prefs = replace(self.prefs, pinned_sessions=("kept",))  # pinned while the options were open
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "the save")
        expected = replace(self.prefs, language="ko", theme="black", text_scale=90, opacity=80, refresh_seconds=120,
                           claude_page_size=3, show_antigravity_usage=False, show_antigravity_sessions=False,
                           notify_sound=False, notify_quota_reset=True, notify_quota_low=True, quota_warning_percent=10, compact_mode=True)
        self.assertEqual(self.saved, [expected])
        self.save.assert_called_once_with(expected, False, True)
        self.assertIsNot(threads[0], threading.main_thread())
        self.assertEqual(closed, [QDialog.DialogCode.Accepted])

    def test_controls_wait_while_saving_and_a_failed_save_keeps_the_window_open(self):
        window = self.options()
        may_end = threading.Event()
        self.addCleanup(may_end.set)

        def fail(*_args):
            may_end.wait(3)
            raise OSError("<b>disk</b> full")

        self.save.side_effect = fail
        save_button = self.part(window, QPushButton, "save_button")
        self.click(window, "save_button")
        self.assertEqual((save_button.text(), save_button.isEnabled()), ("Saving…", False))
        self.assertFalse(window.tabs.isEnabled())
        self.assertFalse(self.part(window, QPushButton, "cancel_button").isEnabled())
        window.theme_picker.setCurrentIndex(window.theme_picker.findData("white"))
        self.assertEqual(self.tried, [])  # nothing is tried out while the save is under way
        window.close()
        self.assertTrue(window.isVisible())  # the save ends first
        may_end.set()
        self.wait_for(lambda: self.errors, "the report of the failed save")
        self.assertEqual(self.errors, [("Save failed", "Could not save settings: <b>disk</b> full")])
        self.assertEqual(self.error_formats, [Qt.TextFormat.PlainText])  # the system's words are not read as markup
        self.assertEqual((save_button.text(), save_button.isEnabled()), ("Apply and save", True))
        self.assertTrue(window.tabs.isEnabled() and window.isVisible())
        self.assertEqual(self.saved, [])
        self.save.side_effect = None
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "the second save")

    def test_demo_applies_without_writing_anything(self):
        window = self.options(demo=True)
        window.refresh_seconds.setValue(90)
        self.click(window, "save_button")
        self.assertEqual([saved.refresh_seconds for saved in self.saved], [90])
        self.save.assert_not_called()
        self.assertFalse(window.isVisible())

    def test_alert_sound_is_chosen_checked_previewed_and_reset(self):
        sound = self.settings.parent / "done.wav"
        with wave.open(str(sound), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b"\0\0" * 800)
        broken = self.settings.parent / "broken.wav"
        broken.write_bytes(b"not audio")
        window = self.options()
        window.tabs.setCurrentIndex(3)
        played = []
        window.sound_preview.connect(lambda provider, path: played.append((provider, path)))
        choose = self.replace(options_window.QFileDialog, "getOpenFileName", Mock(return_value=(str(broken), "")))
        label, reset = self.part(window, QLabel, "sound_file_codex"), self.part(window, QPushButton, "reset_sound_codex")
        self.click(window, "choose_sound_codex")
        self.assertEqual(self.errors[-1], ("Invalid sound file", "Choose a playable PCM WAV file."))
        self.assertEqual(label.text(), "Default sound")
        self.assertEqual(choose.call_args.args[1:], ("Choose a Codex alert sound", "", "WAV audio (*.wav)"))
        choose.return_value = ("", "")  # the user closed the file window
        self.click(window, "choose_sound_codex")
        self.assertEqual(len(self.errors), 1)
        choose.return_value = (str(sound), "")
        self.click(window, "choose_sound_codex")
        self.assertEqual((label.text(), reset.isEnabled()), ("done.wav", True))
        self.click(window, "preview_sound_codex")
        self.click(window, "preview_sound_claude")
        self.click(window, "choose_sound_codex_low")
        self.click(window, "preview_sound_codex_low")
        self.click(window, "preview_sound_codex_reset")
        self.assertEqual(played, [("codex", str(sound)), ("claude", ""),
                                  ("codex_low", str(sound)), ("codex_reset", "")])
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "the save")
        self.assertEqual(self.saved[0].sound_files, {"codex": str(sound), "codex_low": str(sound)})
        self.prefs = self.saved[0]
        window = self.options()
        window.tabs.setCurrentIndex(3)
        self.assertEqual(self.part(window, QLabel, "sound_file_codex").text(), "done.wav")
        self.click(window, "reset_sound_codex")
        self.assertEqual(self.part(window, QLabel, "sound_file_codex").text(), "Default sound")
        self.assertFalse(self.part(window, QPushButton, "reset_sound_codex").isEnabled())
        self.click(window, "save_button")
        self.wait_for(lambda: self.saved, "the save")
        self.assertEqual(self.saved[0].sound_files, {"codex_low": str(sound)})

    def test_return_presses_the_button_that_has_the_focus(self):
        window = self.options()
        played = []
        window.sound_preview.connect(lambda provider, path: played.append((provider, path)))
        window.tabs.setCurrentIndex(3)
        preview = self.part(window, QPushButton, "preview_sound_claude")
        preview.setFocus()
        QTest.keyClick(preview, Qt.Key.Key_Return)
        self.assertEqual(played, [("claude", "")])
        window.tabs.setCurrentIndex(2)
        install = self.part(window, QPushButton, "integration_install_codex")
        install.setFocus()
        QTest.keyClick(install, Qt.Key.Key_Enter)
        self.assertEqual(self.services[0].applied, [False])
        window.tabs.setCurrentIndex(0)
        field = self.part(window, QLineEdit, "claude_page_size")
        field.setFocus()
        QTest.keyClick(field, Qt.Key.Key_Return)  # in a field it neither saves nor cancels
        self.settle()
        self.assertTrue(window.isVisible())
        self.assertEqual(self.saved, [])
        self.save.assert_not_called()

    def test_window_is_as_tall_as_the_tab_in_front_and_stays_inside_the_display(self):
        window = self.options()
        heights = []
        for index in range(window.tabs.count()):
            window.tabs.setCurrentIndex(index)
            self.settle()
            heights.append(window.height())
            self.assertEqual(window.width(), 376)
            self.assertEqual(self.part(window, QPushButton, "save_button").isVisible(), index != 2)
            page = window.tabs.widget(index).widget()
            needed = page.heightForWidth(page.width()) if page.hasHeightForWidth() else page.sizeHint().height()
            self.assertEqual(page.height(), needed)  # nothing of the tab is cut off, and no gap under it
            scrolling = window.tabs.widget(index)
            if index == 3:
                self.assertGreater(scrolling.verticalScrollBar().maximum(), 0)
                last_sound = self.part(window, QPushButton, "preview_sound_antigravity_reset")
                scrolling.ensureWidgetVisible(last_sound)
                self.assertTrue(scrolling.viewport().rect().contains(last_sound.mapTo(scrolling.viewport(), last_sound.rect().center())))
            else:
                self.assertEqual(scrolling.viewport().height(), needed)
        self.assertGreater(heights[0], heights[1])  # the display tab has more on it than the sections tab
        self.assertEqual(len(set(heights)), window.tabs.count())
        left, top, right, bottom = DISPLAY
        window.move(right - 40, bottom - 40)
        window.tabs.setCurrentIndex(0)
        self.settle()
        outline = window.frameGeometry()  # with the title bar and borders
        self.assertLessEqual(outline.x() + outline.width(), right)
        self.assertLessEqual(outline.y() + outline.height(), bottom)

    def test_every_english_tab_name_fits_in_the_window(self):
        # The off-screen platform knows the window's font only by its English name and would measure a narrower one.
        QFont.insertSubstitution("맑은 고딕", "Malgun Gothic")
        self.addCleanup(QFont.removeSubstitutions, "맑은 고딕")
        window = self.options()
        tab_bar = window.tabs.tabBar()
        for index in range(tab_bar.count()):
            tab = tab_bar.tabRect(index).translated(tab_bar.mapTo(window, tab_bar.rect().topLeft()))
            self.assertTrue(window.rect().contains(tab), window.tabs.tabText(index))

    def test_tab_too_tall_for_the_display_scrolls_and_the_buttons_stay_on_it(self):
        short = (0, 0, 1000, 300)
        window = self.options(display=short)
        for index in (0, 3):
            window.tabs.setCurrentIndex(index)
            self.settle()
            outline = window.frameGeometry()
            self.assertGreaterEqual(outline.y(), 0)
            self.assertLessEqual(outline.y() + outline.height(), 300)
            scrolling = window.tabs.widget(index)
            self.assertGreater(scrolling.widget().height(), scrolling.viewport().height())  # the rest scrolls into view
            self.assertGreater(scrolling.verticalScrollBar().maximum(), 0)
            button = self.part(window, QPushButton, "save_button")
            self.assertTrue(button.isVisible())
            self.assertLessEqual(button.mapTo(window, button.rect().bottomLeft()).y(), window.height())


class IntegrationTabTests(OptionsTestCase):
    def tab(self, *, demo=False):
        tab = IntegrationTab(demo=demo, language="en")
        self.addCleanup(self.release, tab)
        tab.resize(340, 400)
        tab.show()
        tab.refresh()
        self.settle()
        return tab

    def buttons(self, tab, provider):
        return {action: self.part(tab, QPushButton, f"integration_{action}_{provider}").isEnabled()
                for action in ("install", "repair", "remove")}

    def status(self, tab, provider):
        label = self.part(tab, QLabel, f"integration_status_{provider}")
        return label.text(), label.property("state")

    def test_each_service_shows_its_state_and_the_buttons_that_fit_it(self):
        tab = self.tab()
        self.assertEqual(self.status(tab, "codex"), ("●  Not installed", "not_installed"))
        self.assertEqual(self.status(tab, "claude"), ("●  Installed", "installed"))
        self.assertEqual(self.status(tab, "antigravity"), ("●  Repair needed", "repair_needed"))
        self.assertEqual(self.buttons(tab, "codex"), {"install": True, "repair": False, "remove": False})
        self.assertEqual(self.buttons(tab, "claude"), {"install": False, "repair": True, "remove": True})
        self.assertEqual(self.buttons(tab, "antigravity"), {"install": False, "repair": True, "remove": True})
        details = [label for label in tab.findChildren(QLabel) if label.text() == "Check the installation path or settings."]
        self.assertEqual([label.isVisible() for label in details], [False, False, True])
        self.assertEqual(tab.version.text(), "Version 1.2.3")
        self.assertTrue(tab.feedback.text().startswith("Install hooks for each service"))
        self.services[1].state = IntegrationStatus.DISABLED
        self.services[2].state = ValueError("broken settings")
        tab.refresh()
        self.assertEqual(self.status(tab, "claude"), ("●  Installed · Claude hooks off", "disabled"))
        self.assertEqual(self.status(tab, "antigravity"), ("●  Check settings", "configuration_error"))
        self.assertEqual(self.buttons(tab, "antigravity"), {"install": False, "repair": False, "remove": False})

    def test_buttons_change_the_hooks_at_once_and_say_what_happened(self):
        tab = self.tab()
        codex, claude, _antigravity = self.services
        QTest.mouseClick(self.part(tab, QPushButton, "integration_install_codex"), LEFT)
        self.assertEqual(codex.applied, [False])
        self.assertEqual(tab.feedback.text(), "Codex hooks · Install complete\n"
                         "In Codex, review and trust these hooks in Settings → Hooks or /hooks.")
        self.assertEqual(self.status(tab, "codex"), ("●  Installed", "installed"))
        self.assertEqual(self.buttons(tab, "codex"), {"install": False, "repair": True, "remove": True})
        claude.changes = False
        QTest.mouseClick(self.part(tab, QPushButton, "integration_repair_claude"), LEFT)
        self.assertEqual(tab.feedback.text(), "Claude hooks checked (Repair)")
        QTest.mouseClick(self.part(tab, QPushButton, "integration_remove_codex"), LEFT)
        self.assertEqual(codex.applied, [False, True])
        self.assertEqual(tab.feedback.text(), "Codex hooks · Remove complete")
        self.assertEqual(tab.feedback.property("problem"), "false")
        self.assertEqual(self.status(tab, "codex"), ("●  Not installed", "not_installed"))

    def test_change_that_fails_is_reported_in_the_tab(self):
        tab = self.tab()
        self.services[1].error = OSError(Message("integration.error.changed_elsewhere"))
        QTest.mouseClick(self.part(tab, QPushButton, "integration_remove_claude"), LEFT)
        self.assertEqual(tab.feedback.text(), "Claude · Another program changed the settings. Try again.")
        self.assertEqual(tab.feedback.property("problem"), "true")
        self.assertEqual(self.status(tab, "claude"), ("●  Installed", "installed"))

    def test_demo_changes_and_reads_nothing(self):
        for service in self.services:
            service.status = Mock()
        tab = self.tab(demo=True)
        for service in self.services:
            self.assertEqual(self.status(tab, service.provider), ("●  Demo", "demo"))
            self.assertEqual(set(self.buttons(tab, service.provider).values()), {False})
            service.status.assert_not_called()


class MainWindowOptionsTests(OptionsTestCase):
    def setUp(self):
        super().setUp()
        self.fake_sources()
        self.play = self.replace(main_window, "play_alert_sound", Mock())

    def window(self, prefs=Preferences(language="en"), *, demo=True):
        save_preferences(prefs)
        window = MainWindow(demo=demo, has_tray=True)
        # After close: the closed windows are gone before the next test looks for one.
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.addCleanup(window.close)
        window.show()
        self.settle()
        return window

    def open_options(self, window):
        QTest.mouseClick(self.part(window.frame, QPushButton, "options_button"), LEFT)
        self.settle()
        return window.options

    def test_options_button_opens_one_options_window_next_to_the_monitor(self):
        window = self.window()
        button = self.part(window.frame, QPushButton, "options_button")
        self.assertEqual(button.toolTip(), "Options")
        self.assertFalse(button.icon().isNull())
        options = self.open_options(window)
        self.assertTrue(options.isVisible())
        self.assertIs(options.parentWidget(), window.frame)
        self.assertIs(self.open_options(window), options)
        # Beside the monitor, and with its borders inside the display.
        frame = options.frameGeometry()
        beside = (min(window.frame.x(), DISPLAY[2] - frame.width()),
                  min(window.frame.y() + 30, DISPLAY[3] - frame.height()))
        self.assertGreater(options.frameGeometry().width(), options.width())
        self.assertEqual((options.x(), options.y()), beside)
        window.hide()
        self.assertFalse(options.isVisible())  # it leaves and comes back with the monitor
        window.show()
        self.assertTrue(options.isVisible())
        window.shutdown()
        self.wait_for(lambda: not window._poller.thread.is_alive(), "the end of the usage worker")
        window.show_options()
        self.assertFalse(options.isVisible())

    def test_look_tried_in_the_options_shows_on_the_monitor_and_cancel_brings_the_saved_look_back(self):
        window = self.window()
        saved_style, saved_prefs = window.frame.styleSheet(), window.prefs
        options = self.open_options(window)
        options.theme_picker.setCurrentIndex(options.theme_picker.findData("white"))
        options.opacity_slider.setValue(10)
        options.text_size_picker.setCurrentIndex(options.text_size_picker.findData(150))
        self.assertAlmostEqual(window.frame.windowOpacity(), .5, places=2)
        self.assertNotEqual(window.frame.styleSheet(), saved_style)
        self.assertIn(THEMES["white"]["bg"], window.frame.styleSheet())
        self.assertIs(window.prefs, saved_prefs)  # tried out, not taken
        # The monitor's new stylesheet does not take the theme's colors from the controls of the options.
        for control in (options.opacity_slider, options.theme_picker, options.paging_check):
            self.assertEqual(control.palette().color(QPalette.ColorRole.Window).name(), THEMES["white"]["bg"])
        options.reject()
        self.settle()
        self.assertIsNone(window.options)
        self.assertAlmostEqual(window.frame.windowOpacity(), 1, places=2)
        self.assertEqual(window.frame.styleSheet(), saved_style)

    def test_saved_options_take_effect_in_the_window_at_once(self):
        rows = tuple(SessionRow("idle", f"Session {index}", session_id=f"s{index}") for index in range(5))
        self.sessions.cl_status = ClaudeStatus(items=rows)
        window = self.window(Preferences(language="en", claude_page_size=2))
        languages = []
        window.language_changed.connect(languages.append)
        window.claude_list.advance_page()
        self.assertEqual(window.claude_list.page, 1)
        options = self.open_options(window)
        options.language_picker.setCurrentIndex(options.language_picker.findData("ko"))
        options.theme_picker.setCurrentIndex(options.theme_picker.findData("cream"))
        options.refresh_seconds.setValue(600)
        self.part(options, QLineEdit, "claude_page_size").setText("3")
        self.part(options, QCheckBox, "show_gpt_usage").setChecked(False)
        QTest.mouseClick(self.part(options, QPushButton, "save_button"), LEFT)
        self.settle()
        self.assertIsNone(window.options)
        prefs = window.prefs
        self.assertEqual((prefs.language, prefs.theme, prefs.refresh_seconds, prefs.claude_page_size, prefs.show_gpt_usage),
                         ("ko", "cream", 600, 3, False))
        self.assertEqual(languages, ["ko"])
        self.assertEqual(window._usage_refresh.refresh_seconds, 600)
        self.assertEqual((window.claude_list.page, len(window.claude_list.visible_rows)), (0, 3))
        self.assertFalse(window.usage.codex.isVisible())
        labels = {action.objectName(): action.text() for action in window.menu.actions() if action.objectName()}
        self.assertEqual((labels["menu_refresh"], labels["menu_quit"]), ("지금 새로고침", "종료"))
        self.assertEqual(self.part(window.frame, QPushButton, "options_button").toolTip(), "옵션")
        self.assertEqual(self.open_options(window).windowTitle(), "AI CLI 모니터 · 옵션")

    def test_saved_stream_deck_setting_controls_refresh_and_quit(self):
        from monitor_app.antigravity_usage import AntigravityQuota
        from monitor_app.claude_usage import ClaudeUsage, ClaudeWindow
        from monitor_app.monitor_usage import Quota

        data_dir = self.settings.parent
        integration_path = data_dir / "integrations" / "status-v1.json"
        self.replace(integration_status, "data_directory", lambda: data_dir)
        self.save.side_effect = save_display_options
        window = self.window(Preferences(show_claude_sessions=False, claude_page_size=1), demo=False)
        publisher = connect_integration_status(window)
        self.assertIsNotNone(publisher)
        self.addCleanup(publisher.close)
        self.claude_usage.data = ClaudeUsage(seven_day=ClaudeWindow(12, 0))
        window.usage.current = ("PLUS", [Quota("5h", 40, None, 300)], None)
        window._antigravity_usage.quotas = [
            AntigravityQuota("gemini", 300, 97, None), AntigravityQuota("claude_gpt", 300, 2, None),
        ]
        rows = tuple(SessionRow("working", session_id=f"s{index}") for index in range(3))
        self.sessions.poll_claude.side_effect = lambda: setattr(self.sessions, "cl_status", ClaudeStatus(items=rows))

        def change_sharing(enabled):
            options = self.open_options(window)
            check = self.part(options, QCheckBox, "stream_deck_status")
            tab = options.tabs.tabBar()
            self.assertEqual(options.tabs.tabText(4), "Plugins")
            self.assertLess(tab.mapTo(options, tab.tabRect(4).topRight()).x(), options.width())
            self.assertFalse(check.isVisible())
            options.tabs.setCurrentIndex(4)
            self.settle()
            self.assertTrue(check.isVisible())
            self.assertGreaterEqual(check.width(), check.sizeHint().width())
            self.assertEqual(check.text(), "Share sessions and usage with external apps")
            self.assertEqual(check.isChecked(), not enabled)
            check.setChecked(enabled)
            QTest.mouseClick(options.save_button, LEFT)
            self.wait_for(lambda: window.options is None, "external sharing setting save")
            self.assertEqual(load_preferences().stream_deck_status, enabled)
            window.refresh_display()
            return json.loads(integration_path.read_text(encoding="utf-8"))

        window.refresh_display()
        self.assertFalse(integration_path.exists())
        online = change_sharing(True)
        self.assertTrue(online["online"])
        self.assertEqual(online["services"]["claude"]["working"], 3)
        self.assertEqual(online["usage"], {
            "claude": {"5h": None, "7d": 88},
            "codex": {"5h": 40, "7d": None},
            "antigravity": {"5h": 97, "7d": None},
        })
        self.assertFalse(change_sharing(False)["online"])
        self.assertTrue(change_sharing(True)["online"])
        window.close_window()
        window.refresh_display()
        self.assertTrue(json.loads(integration_path.read_text(encoding="utf-8"))["online"])
        window.shutdown()
        window.refresh_display()
        self.assertFalse(json.loads(integration_path.read_text(encoding="utf-8"))["online"])

    def test_demo_never_publishes_with_stream_deck_enabled(self):
        data_directory = self.replace(integration_status, "data_directory", Mock(return_value=self.settings.parent))
        window = self.window(Preferences(stream_deck_status=True))
        self.assertIsNone(connect_integration_status(window))
        window.refresh_display()
        window.shutdown()
        data_directory.assert_not_called()

    def test_height_mode_saves_the_current_height_and_switches_back_to_automatic(self):
        rows = tuple(SessionRow("idle", f"Session {index}", session_id=f"s{index}") for index in range(4))
        self.sessions.cl_status = ClaudeStatus(items=rows)
        window = self.window(Preferences(language="en"), demo=False)
        self.wait_for(lambda: not window._antigravity_usage.loading, "initial usage snapshot")
        self.settle()
        height = window.frame.height()
        self.assertGreaterEqual(height, 200)
        self.save.side_effect = save_display_options

        options = self.open_options(window)
        self.assertTrue(options.auto_height_check.isChecked())
        options.auto_height_check.setChecked(False)
        options.reject()
        self.assertTrue(window.prefs.uses_automatic_height)

        options = self.open_options(window)
        options.auto_height_check.setChecked(False)
        QTest.mouseClick(options.save_button, LEFT)
        self.wait_for(lambda: window.options is None, "manual height save")
        saved = load_preferences()
        self.assertEqual((saved.window_auto_height, saved.window_height), (False, height))
        self.assertEqual(window.frame.height(), height)
        self.sessions.cl_status = ClaudeStatus()
        window.refresh_display()
        self.settle()
        self.assertEqual(window.frame.height(), height)

        options = self.open_options(window)
        self.assertFalse(options.auto_height_check.isChecked())
        options.auto_height_check.setChecked(True)
        QTest.mouseClick(options.save_button, LEFT)
        self.wait_for(lambda: window.options is None, "automatic height save")
        self.assertTrue(load_preferences().uses_automatic_height)
        self.assertLess(window.frame.height(), height)

    def blocked_save(self, end):
        """Make the save of the options wait; returns the event that lets it go on to end()."""
        may_end = threading.Event()
        self.addCleanup(may_end.set)

        def save(updated, *_autostart):
            may_end.wait(3)
            end(updated)

        self.save.side_effect = save
        return may_end

    def test_window_moved_and_session_pinned_while_the_options_are_saved_stay_as_the_user_left_them(self):
        window = self.window(demo=False)
        may_end = self.blocked_save(lambda updated: save_display_options(updated, False, False))
        options = self.open_options(window)
        options.theme_picker.setCurrentIndex(options.theme_picker.findData("cream"))
        QTest.mouseClick(self.part(options, QPushButton, "save_button"), LEFT)
        window.frame.placed.emit({"window_x": 120, "window_y": 90})  # the user drags the monitor meanwhile

        def pin(_session):  # the session reader saves the pin by itself, as the window saves its place
            update_preferences({"gpt_pinned_sessions": ("s1",)})
            return replace(window.prefs, gpt_pinned_sessions=("s1",))

        self.sessions.toggle_gpt_pin.side_effect = pin
        window.toggle_gpt_pin("s1")
        may_end.set()
        self.wait_for(lambda: window.options is None, "the save")
        expected = Preferences(language="en", theme="cream", window_x=120, window_y=90, gpt_pinned_sessions=("s1",))
        self.assertEqual(window.prefs, expected)
        self.assertEqual(load_preferences(), expected)

    def test_options_and_a_move_saved_in_either_order_are_both_there_for_a_restart_that_comes_at_once(self):
        for moved in ("before the options are written", "after the options are written"):
            with self.subTest(moved=moved):
                window = self.window(demo=False)
                written = threading.Event()
                may_write = self.blocked_save(lambda updated: (save_display_options(updated, False, False),
                                                               written.set()))
                ended = []
                window.finished.connect(ended.append)
                options = self.open_options(window)
                options.theme_picker.setCurrentIndex(options.theme_picker.findData("cream"))
                QTest.mouseClick(self.part(options, QPushButton, "save_button"), LEFT)
                if moved.startswith("before"):
                    window.frame.placed.emit({"window_x": 120, "window_y": 90})
                may_write.set()
                self.assertTrue(written.wait(3))  # the file is written; the window has not heard of it yet
                if moved.startswith("after"):
                    window.frame.placed.emit({"window_x": 120, "window_y": 90})
                window.shutdown(restart=True)
                self.wait_for(lambda: ended, "the end of the shutdown")
                self.assertEqual(load_preferences(),
                                 Preferences(language="en", theme="cream", window_x=120, window_y=90))

    def test_restart_waits_for_the_save_under_way_and_a_save_that_fails_then_is_only_logged(self):
        window = self.window(demo=False)

        def fail(_updated):
            raise OSError("disk full")

        may_end = self.blocked_save(fail)
        ended = []
        window.finished.connect(ended.append)
        options = self.open_options(window)
        QTest.mouseClick(self.part(options, QPushButton, "save_button"), LEFT)
        with self.assertLogs(level="ERROR") as logged:
            window.shutdown(restart=True)
            QTest.qWait(50)
            self.assertEqual(ended, [])  # the new monitor must find the options that were applied
            may_end.set()
            self.wait_for(lambda: ended, "the end of the shutdown")
            self.settle()
        self.assertEqual(ended, ["restart"])
        self.assertIn("OPTIONS_SAVE_ERROR", logged.output[0])
        self.assertEqual(self.errors, [])  # nothing is put up once the monitor is leaving
        self.assertEqual(window.prefs, Preferences(language="en"))

    def test_sound_preview_plays_the_sound_that_is_chosen_in_the_options(self):
        sound = str(self.settings.with_name("done.wav"))
        window = self.window(Preferences(language="en", sound_files={"claude": sound}))
        options = self.open_options(window)
        options.tabs.setCurrentIndex(3)
        self.settle()
        QTest.mouseClick(self.part(options, QPushButton, "preview_sound_claude"), LEFT)
        self.wait_for(lambda: self.play.call_count, "the preview")
        self.assertEqual(self.play.call_args.args[:2], ("claude", sound))


if __name__ == "__main__":
    unittest.main()
