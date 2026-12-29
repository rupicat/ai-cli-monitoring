"""Verify pet mode and the contract for importing user artwork."""
from dataclasses import replace
from io import BytesIO
from unittest.mock import Mock
import json
import struct
import time
from zipfile import ZipFile

from tests.qt_support import QtTestCase

from PySide6.QtCore import QBuffer, QIODevice, QPoint, Qt
from PySide6.QtGui import QColor, QImage, QMovie
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from monitor_app import pet_pack
from monitor_app.antigravity_hook import AntigravityStatus
from monitor_app.antigravity_usage import AntigravityQuota
from monitor_app.claude_status import ClaudeStatus
from monitor_app.codex_status import CodexStatus
from monitor_app.monitor_usage import Quota
from monitor_app.monitor_preferences import Preferences, load_preferences, save_preferences
from monitor_app.qt import pet_options, pet_window
from monitor_app.qt.main_window import MainWindow
from monitor_app.qt.pet_options import PetOptions
from monitor_app.qt.pet_window import PetPortrait, service_summary
from monitor_app.session_tree import SessionRow


def package(manifest: object, files: dict[str, bytes]) -> bytes:
    target = BytesIO()
    with ZipFile(target, "w") as archive:
        archive.writestr("pet.json", json.dumps(manifest))
        for path, data in files.items():
            archive.writestr(path, data)
    return target.getvalue()


class PetModeTests(QtTestCase):
    def setUp(self):
        super().setUp()
        self.replace(pet_pack, "data_directory", lambda: self.settings.parent)
        self.replace(pet_window, "work_areas", lambda: ((0, 0, 1000, 700), (1000, 0, 2000, 700)))

    def monitor(self, preferences):
        save_preferences(preferences, self.settings)
        self.fake_sources()
        window = MainWindow(demo=False, has_tray=True)
        self.addCleanup(window.close)
        window._refresh_timer.stop()
        window.show()
        self.settle()
        return window

    def test_switch_from_split_and_expand_three_services_from_existing_snapshots(self):
        window = self.monitor(Preferences(window_mode="split", window_x=110, window_y=100))
        old = {key: frame.layout_geometry() for key, frame in window._views.frames.items()}
        self.sessions.cl_status = ClaudeStatus(items=(SessionRow("working", title="First", session_id="1"),))
        self.sessions.gpt_status = CodexStatus(items=(SessionRow("approval_required", title="Review", session_id="2"),))
        self.sessions.ag_status = AntigravityStatus(items=(SessionRow("done", title="Finished", session_id="3"),))
        window.apply_preferences(replace(window.prefs, pet_mode=True))
        pet = window._pet
        self.assertTrue(pet.isVisible())
        self.assertFalse(window._views.visible())
        now = int(time.time())
        window.usage.current = ("", [Quota("", 62, now + 2 * 3600 + 32 * 60 + 30, 300),
                                     Quota("", 44, now + 6 * 86400 + 19 * 3600 + 1800, 10080)], None)
        self.assertFalse(pet.portrait.icon().isNull())
        self.assertEqual([(name.text(), state.text()) for _, name, _, state in pet._rows], [
            ("Claude", "Working 1"), ("GPT", "Approval needed 1"), ("Antigravity", "Done 1"),
        ])
        QTest.mouseClick(pet.portrait, Qt.MouseButton.LeftButton)
        self.settle()
        detail = window._pet_detail
        self.assertTrue(detail.isVisible())
        self.assertTrue(pet.portrait.isVisible())
        self.assertFalse(pet._summary.isVisible())
        self.assertEqual(pet.width(), pet.portrait.width())
        self.assertFalse(window.frame.isVisible())
        self.assertTrue(all(card.summary.isVisible() and not card.details.isVisible()
                            for card in detail.cards.values()))
        card = detail.cards["codex"]
        five_hour, weekly = card.quota.meters.values()
        self.assertEqual((five_hour.value.text(), weekly.value.text()), ("62%", "44%"))
        self.assertEqual((five_hour.duration.text(), weekly.duration.text()), ("2h 32m", "6d 19h"))
        self.assertTrue(five_hour.bar.isVisible() and weekly.bar.isVisible())
        self.assertEqual(five_hour.y(), weekly.y())
        self.assertLess(five_hour.x(), weekly.x())
        half_width = weekly.bar.width()
        self.assertGreater(half_width, 40)
        self.assertGreater(card.status.height(), 6)
        self.assertGreater(card.icon.height(), 6)
        window.apply_preferences(replace(window.prefs, pet_show_five_hour=False))
        self.settle()
        self.assertFalse(five_hour.isVisible())
        self.assertTrue(weekly.isVisible())
        self.assertGreater(weekly.bar.width(), half_width)
        window.apply_preferences(replace(window.prefs, pet_show_five_hour=True, pet_show_weekly=False))
        self.settle()
        self.assertTrue(five_hour.isVisible())
        self.assertFalse(weekly.isVisible())
        self.assertGreater(five_hour.bar.width(), half_width)
        window.apply_preferences(replace(window.prefs, pet_show_weekly=True))
        QTest.mouseClick(detail.cards["codex"].summary, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertFalse(window.usage.codex.isVisible())
        self.assertEqual(card.content.count(), 1)
        self.assertTrue(five_hour.isVisible() and weekly.isVisible())
        self.assertTrue(window.gpt_list.isVisible())
        self.assertFalse(window.claude_list.isVisible())
        self.assertEqual(self.sessions.acknowledge_antigravity.call_count, 0)
        QTest.mouseClick(pet.portrait, Qt.MouseButton.LeftButton)
        self.assertFalse(detail.isVisible())
        self.assertTrue(pet._summary.isVisible())
        QTest.mouseClick(pet.portrait, Qt.MouseButton.LeftButton)
        QTest.mouseClick(detail.close_button, Qt.MouseButton.LeftButton)
        self.assertTrue(pet._summary.isVisible())
        QTest.mouseClick(pet.portrait, Qt.MouseButton.LeftButton)
        QTest.keyClick(detail, Qt.Key.Key_Escape)
        self.settle()
        self.assertTrue(pet._summary.isVisible())
        window.apply_preferences(replace(window.prefs, pet_mode=False))
        self.assertFalse(pet.isVisible())
        self.assertTrue(window._views.split)
        self.assertEqual({key: frame.layout_geometry()[:3] for key, frame in window._views.frames.items()},
                         {key: geometry[:3] for key, geometry in old.items()})

    def test_antigravity_expands_shared_quota_without_repeating_gemini(self):
        window = self.monitor(Preferences(pet_mode=True, show_antigravity_sessions=False))
        quotas = [
            AntigravityQuota("gemini", 300, 72, None),
            AntigravityQuota("gemini", 10080, 58, None),
            AntigravityQuota("claude_gpt", 300, 22, None),
            AntigravityQuota("claude_gpt", 10080, 18, None),
        ]
        window._antigravity_usage.poll = Mock()
        window._antigravity_usage.quotas = quotas
        window._toggle_pet_detail()
        self.settle()
        detail = window._pet_detail
        card = detail.cards["antigravity"]
        gemini, shared = card.quota.meters, detail.shared_meters.meters
        self.assertEqual((gemini[300].value.text(), gemini[10080].value.text()), ("72%", "58%"))
        self.assertFalse(detail.shared_quota.isVisible())

        QTest.mouseClick(card.summary, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertTrue(detail.shared_quota.isVisible())
        self.assertEqual((shared[300].value.text(), shared[10080].value.text()), ("22%", "18%"))
        self.assertEqual(detail.shared_title.text(), "Claude / GPT")
        self.assertFalse(window.antigravity_list.isVisible())
        self.assertFalse(window.usage.antigravity.isVisible())
        window.apply_preferences(replace(window.prefs, pet_show_five_hour=False))
        self.settle()
        self.assertFalse(gemini[300].isVisible())
        self.assertFalse(shared[300].isVisible())
        self.assertTrue(shared[10080].isVisible())

        QTest.mouseClick(card.summary, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertFalse(detail.shared_quota.isVisible())

    def test_pet_status_width_reserves_long_labels_and_displays_full_large_counts(self):
        window = self.monitor(Preferences(pet_mode=True, language="ko"))
        pet = window._pet
        self.sessions.cl_status = ClaudeStatus(items=(SessionRow("idle", session_id="1", idle_reason="quota_exhausted"),))
        window._refresh_pet()
        self.settle()
        pill, _, _, quota_label = pet._rows[0]
        self.assertEqual(quota_label.text(), "사용 한도 소진")
        self.assertEqual(quota_label.toolTip(), "사용 한도 소진 · 초기화 대기")
        self.assertLess(pill.width(), 253)
        initial_width = pill.width()

        self.sessions.cl_status = ClaudeStatus(items=(SessionRow("working", session_id="1"),))
        window._refresh_pet()
        self.settle()
        self.assertEqual(pill.width(), initial_width)

        window.apply_preferences(replace(window.prefs, language="en", text_scale=150))
        self.sessions.cl_status = ClaudeStatus(items=tuple(
            SessionRow("approval_required", session_id=str(index)) for index in range(100)
        ))
        window._refresh_pet()
        self.settle()
        self.assertEqual(quota_label.text(), "Approval needed 100")
        self.assertGreaterEqual(quota_label.width(), quota_label.fontMetrics().horizontalAdvance(quota_label.text()))
        self.assertEqual(pill.width() - quota_label.geometry().right() - 1, 8)

    def test_portrait_outline_only_appears_after_keyboard_navigation(self):
        surface = QWidget()
        self.addCleanup(self.release, surface)
        layout = QHBoxLayout(surface)
        previous, portrait = QPushButton("Previous"), PetPortrait()
        layout.addWidget(previous)
        layout.addWidget(portrait)
        portrait.set_art(b"", motion=False)
        surface.show()
        surface.activateWindow()
        previous.setFocus()
        self.settle()
        edge = QPoint(1, portrait.height() // 2)
        no_outline = portrait.grab().toImage().pixelColor(edge)
        QTest.keyClick(previous, Qt.Key.Key_Tab)
        self.assertTrue(portrait.hasFocus())
        self.assertEqual(portrait.grab().toImage().pixelColor(edge), QColor("#8394b3"))
        QTest.mouseClick(portrait, Qt.MouseButton.LeftButton)
        self.assertEqual(portrait.grab().toImage().pixelColor(edge), no_outline)

    def test_default_pet_plays_all_four_poses_as_sessions_change(self):
        window = self.monitor(Preferences(pet_mode=True))
        portrait = window._pet.portrait
        pack = pet_pack.default_pack()
        self.assertIsNotNone(pack)
        self.assertEqual(set(pack.images), {"idle", "working", "attention", "completed"})

        def set_state(provider, state):
            self.sessions.cl_status = ClaudeStatus()
            self.sessions.gpt_status = CodexStatus()
            self.sessions.ag_status = AntigravityStatus()
            if provider:
                key = {"claude": "cl_status", "codex": "gpt_status", "antigravity": "ag_status"}[provider]
                current = getattr(self.sessions, key)
                setattr(self.sessions, key, replace(current, items=(SessionRow(state, session_id=provider),)))
            window._refresh_pet()

        for provider, state, pose in (
            (None, "idle", "idle"),
            ("claude", "working", "working"),
            ("codex", "approval_required", "attention"),
            ("codex", "waiting", "attention"),
            ("antigravity", "done", "completed"),
        ):
            with self.subTest(state=state):
                set_state(provider, state)
                self.assertEqual(portrait._art, pack.images[pose])
                movie = portrait._movie
                self.assertEqual(movie.frameCount(), 2)
                observed = set()
                movie.frameChanged.connect(observed.add)
                if pose == "idle":
                    QTest.qWait(3250)
                    self.assertIn(1, observed)
                else:
                    self.wait_for(lambda: 1 in observed, f"{pose} animation to advance")
                movie.frameChanged.disconnect(observed.add)

        window.apply_preferences(replace(window.prefs, pet_motion=False))
        self.assertEqual(portrait._art, pack.images["completed"])
        self.assertIsNone(portrait._movie)
        self.assertFalse(portrait.icon().isNull())

    def test_detail_toolbar_and_icons_with_panel_above_and_to_the_right(self):
        window = self.monitor(Preferences(pet_mode=True, pet_x=120, pet_y=420))
        window._usage_refresh.refresh = Mock()
        detail, pet = window._pet_detail, window._pet
        QTest.mouseClick(pet.portrait, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertGreaterEqual(detail.x(), pet.x())
        self.assertLess(detail.geometry().bottom(), pet.y())
        self.assertLess(detail._tail_x, detail.width() // 3)

        last = detail.cards["antigravity"].summary
        last.setFocus()
        self.settle()
        snapshot = detail.grab()
        image, scale = snapshot.toImage(), snapshot.devicePixelRatio()
        panel_bottom = detail.surface.geometry().bottom()
        for x in (1, detail.width() - 2):
            self.assertEqual(image.pixelColor(int(x * scale), int((panel_bottom - 1) * scale)).alpha(), 0)
        self.assertFalse(detail.app_icon.pixmap().isNull())
        self.assertLess(detail.app_icon.x(), detail.title.x())
        self.assertLess(detail.options_button.x(), detail.refresh_button.x())
        self.assertLess(detail.refresh_button.x(), detail.close_button.x())
        self.assertFalse(detail.options_button.icon().isNull())
        self.assertEqual(window._pet_menu.actions()[0].text(), "Options")
        self.assertNotIn(window._pet_menu.actions()[0], window.menu.actions())
        self.assertEqual(detail.refresh_button.toolTip(), window.refresh_button.toolTip())
        for card in detail.cards.values():
            size = card.icon.pixmap().deviceIndependentSize()
            self.assertAlmostEqual(max(size.width(), size.height()), 20, delta=1)
        QTest.mouseClick(detail.refresh_button, Qt.MouseButton.LeftButton)
        window._usage_refresh.refresh.assert_called_once_with()
        self.assertTrue(detail.isVisible())
        QTest.mouseClick(detail.options_button, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertIs(window.options.parentWidget(), detail)
        window.options.reject()
        self.settle()
        self.assertTrue(detail.isVisible())

    def test_detail_anchors_to_idle_art_when_the_skin_or_pose_changes(self):
        def art(first_row, last_row):
            image = QImage(100, 100, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            for y in range(first_row, last_row):
                for x in range(20, 80):
                    image.setPixelColor(x, y, QColor("white"))
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            self.assertTrue(image.save(buffer, "PNG"))
            return bytes(buffer.data())

        pack = pet_pack.PetPack("Padded pet", {"idle": art(25, 80), "working": art(5, 100)})
        self.replace(pet_window, "load_pack", lambda key: pack if key else None)
        window = self.monitor(Preferences(pet_mode=True, pet_x=120, pet_y=420))
        pet, detail = window._pet, window._pet_detail
        window._toggle_pet_detail()
        self.settle()
        office_top = pet.portrait_anchor().top()
        self.assertEqual(office_top - detail.geometry().bottom() - 1, pet_window.GAP)

        window.apply_preferences(replace(window.prefs, pet_pack="a" * 32))
        self.settle()
        anchor = pet.portrait_anchor()
        self.assertGreater(anchor.top(), office_top + 20)
        self.assertEqual(anchor.top() - detail.geometry().bottom() - 1, pet_window.GAP)
        initial = detail.geometry()

        self.sessions.cl_status = ClaudeStatus(items=(SessionRow("working", session_id="1"),))
        window._refresh_pet()
        self.settle()
        self.assertEqual(pet.portrait._art, pack.images["working"])
        self.assertEqual(pet.portrait_anchor(), anchor)
        self.assertEqual(detail.geometry(), initial)

        pet.place(pet.x(), 0)
        detail.reposition()
        self.assertFalse(detail._tail_below)
        self.assertEqual(detail.y() - pet.portrait_anchor().bottom() - 1, pet_window.GAP)

    def test_drag_and_restart_use_separate_coordinates_and_detail_stays_on_display(self):
        window = self.monitor(Preferences(pet_mode=True, compact_mode=True, window_x=20, window_y=40,
                                          pet_x=1400, pet_y=450))
        self.sessions.cl_status = ClaudeStatus(items=(SessionRow("working", title="Unabridged session", session_id="1"),))
        pet = window._pet
        self.assertEqual(pet.pos(), QPoint(1400, 450))
        point = pet.portrait.rect().center()
        QTest.mousePress(pet.portrait, Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseMove(pet.portrait, point + QPoint(40, -20))
        QTest.mouseRelease(pet.portrait, Qt.MouseButton.LeftButton, pos=point)
        saved = load_preferences(self.settings)
        self.assertEqual((saved.window_x, saved.window_y), (20, 40))
        self.assertEqual((saved.pet_x, saved.pet_y), (1440, 430))
        self.assertFalse(window.frame.isVisible())
        QTest.mouseClick(pet.portrait, Qt.MouseButton.LeftButton)
        self.assertIn("Unabridged session", [row.title for row in window.claude_list.visible_rows])
        self.assertGreaterEqual(window._pet_detail.x(), 1000)
        self.assertLessEqual(window._pet_detail.geometry().right(), 1999)
        self.assertLessEqual(window._pet_detail.geometry().bottom(), 699)
        window.hide()
        self.assertFalse(pet.isVisible())
        window.show()
        self.assertTrue(pet.isVisible())
        self.assertFalse(window.frame.isVisible())
        window.apply_preferences(replace(window.prefs, pet_mode=False))
        self.assertEqual(window.frame.pos(), QPoint(20, 40))

    def test_character_size_previews_saves_and_applies_without_resizing_status_rows(self):
        window = self.monitor(Preferences(pet_mode=True, pet_x=1630, pet_y=430,
                                          window_width=430, notify_sound=False))
        pet, detail = window._pet, window._pet_detail
        original_size = pet.portrait.size()
        pill_width = pet._rows[0][0].width()
        window._toggle_pet_detail()
        self.settle()

        window.show_options()
        options = window.options
        self.assertEqual(options.pet_options.scale.value(), 100)
        self.assertTrue(options.pet_options.five_hour.isChecked() and options.pet_options.weekly.isChecked())
        options.pet_options.five_hour.setChecked(False)
        options.pet_options.scale.setValue(50)
        self.settle()
        self.assertEqual(options.pet_options._portrait.size(), original_size * .5)
        self.assertEqual(pet.portrait.size(), original_size)
        options.reject()
        self.settle()
        self.assertEqual(load_preferences(self.settings).pet_scale, 100)
        self.assertTrue(load_preferences(self.settings).pet_show_five_hour)

        window.show_options()
        options = window.options
        options.pet_options.weekly.setChecked(False)
        options.pet_options.scale.setValue(200)
        self.settle()
        self.assertEqual(options.pet_options._portrait.size(), original_size * 2)
        options.apply()
        self.wait_for(lambda: window.options is None, "size preference to apply")
        self.settle()
        saved = load_preferences(self.settings)
        self.assertEqual((saved.pet_scale, saved.window_width), (200, 430))
        self.assertTrue(saved.pet_show_five_hour)
        self.assertFalse(saved.pet_show_weekly)
        self.assertFalse(detail.cards["codex"].quota.meters[10080].isVisible())
        self.assertEqual(pet.portrait.size(), original_size * 2)
        self.assertLessEqual(pet.geometry().right(), 1999)
        self.assertLessEqual(detail.geometry().right(), 1999)
        self.assertTrue(detail.isVisible())
        self.assertEqual(pet.width(), pet.portrait.width())
        detail.hide()
        self.settle()
        self.assertEqual(pet._rows[0][0].width(), pill_width)
        window.show_options()
        self.assertEqual(window.options.pet_options.scale.value(), 200)
        window.options.reject()
        self.settle()

    def test_summary_prioritizes_visible_attention_without_counting_duplicate_rows(self):
        rows = (SessionRow("working", session_id="one"), SessionRow("working", session_id="one"),
                SessionRow("approval_required", session_id="internal", is_internal=True),
                SessionRow("idle", session_id="two", idle_reason="quota_exhausted"))
        self.assertEqual(service_summary(rows, "en"), ("working", "Working 1"))
        self.assertEqual(service_summary(rows[-1:], "ko"), ("quota_exhausted", "사용 한도 소진 · 초기화 대기"))

    def test_example_import_preview_install_reload_and_reject_invalid_package(self):
        example = self.settings.with_name("sample.zip")
        pet_pack.export_example(example)
        _, pack = pet_pack.read_archive(example)
        self.assertEqual(pack.name, "Office Pet")
        controls = PetOptions(Preferences())
        self.addCleanup(self.release, controls)
        dialogs = self.replace(pet_options,
                               "QFileDialog", type("Dialog", (), {"getOpenFileName": staticmethod(
                                   lambda *args: (str(example), ""))}))
        controls._import()
        self.assertEqual(controls._name.text(), "Office Pet")
        self.assertFalse((self.settings.parent / "pets").exists())
        key = controls.selected_key(demo=False)
        example.unlink()
        self.assertEqual(pet_pack.load_pack(key), pack)
        window = self.monitor(Preferences(pet_mode=True, pet_pack=key))
        self.assertEqual(window._pet._pack, pack)
        self.assertFalse(window._pet.portrait.icon().isNull())
        invalid = self.settings.with_name("bad.zip")
        invalid.write_bytes(package({"version": 1, "name": "Bad", "images": {"idle": "../bad.png"}},
                                    {"../bad.png": pack.images["idle"]}))
        with self.assertRaises(ValueError):
            pet_pack.read_archive(invalid)
        dialogs.getOpenFileName = staticmethod(lambda *args: (str(invalid), ""))
        controls._import()
        self.assertEqual(controls.selected_key(demo=False), key)
        controls._use_default()
        self.assertEqual(controls.selected_key(demo=False), "")

    def test_animated_webp_plays_while_visible_and_motion_can_be_disabled(self):
        def chunk(kind, payload):
            return kind + struct.pack("<I", len(payload)) + payload + b"\0" * (len(payload) % 2)

        body = b"WEBP" + chunk(b"VP8X", b"\x02\0\0\0\x07\0\0\x07\0\0") + chunk(b"ANIM", b"\0" * 6)
        for color in ("white", "blue"):
            image = QImage(8, 8, QImage.Format.Format_RGB32)
            image.fill(QColor(color))
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            self.assertTrue(image.save(buffer, "WEBP"))
            frame_header = b"\0" * 6 + b"\x07\0\0\x07\0\0\x50\0\0\x02"
            body += chunk(b"ANMF", frame_header + bytes(buffer.data())[12:])
        animated = chunk(b"RIFF", body)
        pack = pet_pack.read_pack(package({"version": 1, "name": "Motion", "images": {"idle": "idle.webp"}},
                                         {"idle.webp": animated}))
        portrait = PetPortrait()
        self.addCleanup(self.release, portrait)
        portrait.set_art(pack.images["idle"], motion=True)
        portrait.show()
        self.wait_for(lambda: portrait._movie is not None and portrait._movie.currentFrameNumber() == 1,
                      "second animation frame")
        portrait.hide()
        self.assertEqual(portrait._movie.state(), QMovie.MovieState.NotRunning)
        portrait.set_art(pack.images["idle"], motion=False)
        self.assertIsNone(portrait._movie)
        self.assertFalse(portrait.icon().isNull())

    def test_zip_limits_and_missing_idle(self):
        for manifest, name, content in [
            ({"version": 2, "name": "Future", "images": {"idle": "idle.png"}}, "idle.png", b""),
            ({"version": 1, "name": "Missing", "images": {"working": "idle.png"}}, "idle.png", b""),
            ({"version": 1, "name": "Bad art", "images": {"idle": "idle.png"}}, "idle.png", b"bad"),
            ({"version": 1, "name": "Huge", "images": {"idle": "idle.png"}},
             "idle.png", b"0" * pet_pack.ARCHIVE_LIMIT),
        ]:
            with self.subTest(manifest=manifest), self.assertRaises(ValueError):
                pet_pack.read_pack(package(manifest, {name: content}))
