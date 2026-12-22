"""Show each service's hook integration in the options window and install, repair or remove it."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from monitor_app.app_version import read_app_version
from monitor_app.hook_integrations import Integration, IntegrationStatus, integrations
from monitor_app.monitor_i18n import error_text, text
from monitor_app.qt.theme import set_look

ACTIONS = ("install", "repair", "remove")


def wrapping_label(role: str, words: str = "") -> QLabel:
    """A label that wraps inside the width its place gives it and shows its text as written."""
    label = QLabel(words)
    label.setProperty("role", role)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    policy = label.sizePolicy()
    policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
    label.setSizePolicy(policy)
    return label


@dataclass(frozen=True)
class IntegrationRow:
    service: Integration
    status: QLabel
    detail: QLabel  # what to check; shown while the integration needs a repair
    buttons: dict[str, QPushButton]  # by action


class IntegrationTab(QWidget):
    """One card per service with its state and its install, repair and remove buttons.

    Changes go to the service's settings at once; they are not part of what the options window saves.
    """

    changed = Signal()  # what the tab shows changed, so its height may have too

    def __init__(self, *, demo: bool, language: str) -> None:
        super().__init__()
        self.setObjectName("integration_tab")
        self._demo, self._language = demo, language
        column = QVBoxLayout(self)
        column.setContentsMargins(16, 12, 16, 12)
        column.setSpacing(0)
        self._rows = [self._build_row(service, column) for service in integrations()]
        self.feedback = wrapping_label("hint", self._text("integration.instructions"))
        self.feedback.setObjectName("integration_feedback")
        column.addWidget(self.feedback)
        try:
            version = self._text("integration.version", version=read_app_version())
        except (OSError, ValueError):
            version = self._text("integration.version_unavailable")
        self.version = QLabel(version)
        self.version.setObjectName("integration_version")
        self.version.setProperty("role", "hint")
        self.version.setAlignment(Qt.AlignmentFlag.AlignRight)
        column.addSpacing(10)
        column.addWidget(self.version)

    def _text(self, key: str, **values: object) -> str:
        return text(self._language, key, **values)

    def _build_row(self, service: Integration, column: QVBoxLayout) -> IntegrationRow:
        provider = service.provider
        frame = QFrame()
        frame.setObjectName(f"integration_{provider}")
        frame.setProperty("role", "integration_row")
        grid = QGridLayout(frame)
        grid.setContentsMargins(10, 8, 10, 8)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(0)
        heading = QHBoxLayout()
        heading.setSpacing(8)
        name = QLabel(service.label)
        name.setProperty("role", "integration_name")
        status = wrapping_label("integration_status")
        status.setObjectName(f"integration_status_{provider}")
        status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        heading.addWidget(name)
        heading.addWidget(status, 1)
        detail = wrapping_label("hint", self._text("integration.repair_detail"))
        detail.setContentsMargins(0, 2, 0, 0)
        detail.hide()
        grid.addLayout(heading, 0, 0, 1, len(ACTIONS))
        grid.addWidget(detail, 1, 0, 1, len(ACTIONS))
        buttons = {}
        for index, action in enumerate(ACTIONS):
            button = QPushButton(self._text(f"integration.{action}"))
            button.setObjectName(f"integration_{action}_{provider}")
            button.setProperty("action", action)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, chosen=action: self._apply(service, chosen))
            grid.addWidget(button, 3, index)
            grid.setColumnStretch(index, 1)  # three buttons of one width
            buttons[action] = button
        grid.setRowMinimumHeight(2, 6)
        column.addWidget(frame)
        column.addSpacing(8)
        return IntegrationRow(service, status, detail, buttons)

    def refresh(self) -> None:
        """Read each service's state again and show it."""
        for row in self._rows:
            if self._demo:
                state = IntegrationStatus.DEMO
            else:
                try:
                    state = row.service.status()
                except (OSError, ValueError):
                    state = IntegrationStatus.CONFIGURATION_ERROR
            label = self._text(f"integration.status.{state.value}", service=row.service.label)
            row.status.setText(f"●  {label}")
            set_look(row.status, "state", state.value)
            row.detail.setVisible(state is IntegrationStatus.REPAIR_NEEDED)
            for action, button in row.buttons.items():
                # Install is for a service without the hooks; repair and remove are for one that has them.
                fits = (state is IntegrationStatus.NOT_INSTALLED) == (action == "install")
                button.setEnabled(not self._demo and state is not IntegrationStatus.CONFIGURATION_ERROR and fits)
        self.changed.emit()

    def _apply(self, service: Integration, action: str) -> None:
        try:
            changed = service.apply(remove=action == "remove")
        except (OSError, ValueError) as exc:
            self.feedback.setText(f"{service.label} · {error_text(self._language, exc)}")
            set_look(self.feedback, "problem", "true")
        else:
            key = "integration.changed" if changed else "integration.confirmed"
            detail = self._text(key, service=service.label, action=self._text(f"integration.{action}"))
            if action != "remove" and service.provider == "codex":
                detail += "\n" + self._text("integration.codex_trust")
            self.feedback.setText(detail)
            set_look(self.feedback, "problem", "false")
        self.refresh()
