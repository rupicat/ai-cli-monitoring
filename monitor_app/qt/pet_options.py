"""Edit the selected pet and preview the artwork before applying options."""
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QFileDialog, QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget

from monitor_app.monitor_i18n import text
from monitor_app.monitor_preferences import MAX_PET_SCALE, MIN_PET_SCALE, Preferences
from monitor_app.pet_pack import default_pack, export_example, load_pack, read_archive, store_pack
from monitor_app.qt.pet_window import PetPortrait


class PetOptions(QWidget):
    error = Signal(str, str)

    def __init__(self, prefs: Preferences) -> None:
        super().__init__()
        self._language = prefs.language
        self._key = prefs.pet_pack
        self._pack = load_pack(self._key)
        self._pending: bytes | None = None
        self._portrait = PetPortrait()
        self._portrait.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._portrait.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._name = QLabel()
        self._name.setTextFormat(Qt.TextFormat.PlainText)
        self._name.setWordWrap(True)
        self.scale = QSpinBox()
        self.scale.setObjectName("pet_scale")
        self.scale.setRange(MIN_PET_SCALE, MAX_PET_SCALE)
        self.scale.setSingleStep(10)
        self.scale.setSuffix("%")
        self.scale.setValue(prefs.pet_scale)
        self.scale.valueChanged.connect(self._portrait.set_scale)
        self._portrait.set_scale(prefs.pet_scale)
        self.motion = QCheckBox(self._tr("pet_motion"))
        self.motion.setObjectName("pet_motion")
        self.motion.setChecked(prefs.pet_motion)
        self.motion.toggled.connect(self._update)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        artwork = QHBoxLayout()
        artwork.addWidget(self._portrait)
        artwork.addWidget(self._name, 1)
        column.addLayout(artwork)
        size = QHBoxLayout()
        label = QLabel(self._tr("pet_scale"))
        label.setBuddy(self.scale)
        size.addWidget(label)
        size.addStretch(1)
        size.addWidget(self.scale)
        column.addLayout(size)
        buttons = QHBoxLayout()
        for name, key, slot in (
            ("pet_import", "pet_import", self._import),
            ("pet_export", "pet_export", self._export),
            ("pet_default", "pet_default", self._use_default),
        ):
            button = QPushButton(self._tr(key))
            button.setObjectName(name)
            button.setAutoDefault(False)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        buttons.addStretch()
        column.addLayout(buttons)
        column.addWidget(self.motion)
        self.five_hour = QCheckBox(self._tr("pet_show_five_hour"))
        self.weekly = QCheckBox(self._tr("pet_show_weekly"))
        self.five_hour.setChecked(prefs.pet_show_five_hour)
        self.weekly.setChecked(prefs.pet_show_weekly)
        column.addWidget(self.five_hour)
        column.addWidget(self.weekly)
        self._update()

    def _tr(self, key: str) -> str:
        return text(self._language, f"options.{key}")

    def _update(self) -> None:
        pack = self._pack or default_pack()
        art = pack.images.get("working", pack.images["idle"]) if pack else b""
        self._portrait.set_art(art, self.motion.isChecked())
        self._name.setText(self._pack.name if self._pack else self._tr("pet_default_name"))

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, self._tr("pet_import"), "", "Pet ZIP (*.zip)")
        if not path:
            return
        try:
            self._pending, self._pack = read_archive(Path(path))
        except (OSError, ValueError):
            self.error.emit(self._tr("pet_invalid"), self._tr("pet_invalid_hint"))
            return
        self._update()

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, self._tr("pet_export"), "office-pet.zip", "Pet ZIP (*.zip)")
        if path:
            try:
                export_example(Path(path))
            except OSError:
                self.error.emit(self._tr("save_failed"), self._tr("pet_file_error"))

    def _use_default(self) -> None:
        self._key, self._pack, self._pending = "", None, None
        self._update()

    def selected_key(self, *, demo: bool) -> str:
        return store_pack(self._pending) if self._pending is not None and not demo else self._key
