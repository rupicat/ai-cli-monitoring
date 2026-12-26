"""Draw one service's session list: folders, pages, pins and preview lines."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable

from PySide6.QtCore import QPointF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QEnterEvent, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen, QResizeEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from monitor_app.monitor_i18n import text
from monitor_app.monitor_session_folders import FolderControl, fold_session_folders, folder_pages
from monitor_app.qt.session_dot import SessionDots
from monitor_app.qt.theme import LABEL_INSET, role_label, set_look
from monitor_app.session_display import PIN_NEEDLE, PIN_RED, SESSION_STATES, activity_text, idle_reason_text
from monitor_app.session_reply import fit_reply_preview
from monitor_app.session_tree import SessionRow

LEVEL_INDENT = 16  # a session under a folder or a parent session starts this much further right
# Deeper lines start where the eighth level does: that leaves half of the narrowest window for the line, and the
# list cannot scroll sideways to a line pushed out of it.
MAX_INDENT_LEVELS = 8
SUMMARY_MIN_WIDTH = 72  # a closed folder's summary gets half the line, and at least this much
LEFT_BUTTON = Qt.MouseButton.LeftButton
POINTING = Qt.CursorShape.PointingHandCursor
ROUND_PEN = (Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
Colors = Callable[[], dict[str, str]]


class Chevron(QWidget):
    """The mark on a folder line: it points down while the folder is open and right while it is closed."""

    def __init__(self, colors: Colors) -> None:
        super().__init__()
        self.setObjectName("disclosure")
        self._colors = colors
        self.expanded = False
        self.setFixedSize(13, 13)
        self.setCursor(POINTING)

    def show_state(self, expanded: bool, line_height: int) -> None:
        size = max(13, line_height) | 1  # an odd size has a middle pixel for the tip
        if size != self.width():
            self.setFixedSize(size, size)
        if expanded != self.expanded:
            self.expanded = expanded
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        center = self.width() / 2
        reach = max(3, round(self.width() * .22))
        tip = center + reach / 2
        arms = (QPointF(center - reach, tip - reach), QPointF(center, tip), QPointF(center + reach, tip - reach))
        if not self.expanded:
            arms = tuple(point.transposed() for point in arms)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(self._colors()["muted"]), 1.2, *ROUND_PEN))
        painter.drawPolyline(list(arms))


class PinMark(QWidget):
    """A push pin: red on a pinned session, gray on one that a click would pin."""

    clicked = Signal()

    def __init__(self, colors: Colors) -> None:
        super().__init__()
        self.setObjectName("pin")
        self._colors = colors
        self.pinned = False
        self.setFixedSize(15, 15)
        self.setCursor(POINTING)
        # The line keeps the pin's place while the pin is hidden, so a pointer passing over does not rewrap its name.
        policy = self.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.setSizePolicy(policy)

    def show_pinned(self, pinned: bool) -> None:
        if pinned != self.pinned:
            self.pinned = pinned
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        muted = QColor(self._colors()["muted"])
        body = QColor(PIN_RED) if self.pinned else muted
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(PIN_NEEDLE) if self.pinned else muted, 1.6, *ROUND_PEN))
        painter.drawLine(QPointF(2, 13), QPointF(6.5, 8.5))  # needle
        painter.setPen(QPen(body, 2.4, *ROUND_PEN))
        painter.drawLine(QPointF(4, 6), QPointF(9, 11))  # the plate the needle goes through
        painter.setPen(QPen(body, 3.4, *ROUND_PEN))
        painter.drawLine(QPointF(6.5, 8.5), QPointF(10, 5))  # body
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(body)
        painter.drawEllipse(QPointF(11, 4), 3, 3)  # round head

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == LEFT_BUTTON:
            self.clicked.emit()
        else:
            event.ignore()


class PreviewLine(QLabel):
    """The line under a session name: plain text, or a reply cut to the two lines that fit the width it has."""

    def __init__(self) -> None:
        super().__init__()
        self.setProperty("role", "note")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.setSizePolicy(policy)
        self.setContentsMargins(26, 3, 10, 3)
        self._reply = ""
        self._placed = False  # True once the layout has given the line its width

    def show_preview(self, plain: str, reply: str, expected_width: int) -> None:
        """Show reply fitted to the width, or plain when there is no reply.

        expected_width is the width a line that has not been laid out yet is going to get.
        """
        self._reply = reply
        if reply:
            self._fit(self.width() if self._placed else expected_width)
        else:
            self.setText(plain)

    def _fit(self, width: int) -> None:
        self.ensurePolished()  # the stylesheet's text size, before measuring with it
        margins = self.contentsMargins()
        room = width - margins.left() - margins.right() - 4
        self.setText(fit_reply_preview(self._reply, max(1, room), self.fontMetrics().horizontalAdvance))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._placed = True
        if self._reply and event.size().width() != event.oldSize().width():
            self._fit(event.size().width())


class SessionLine(QFrame):
    """One line of the list: a session, a folder name, or the control that opens a folder or its completed sessions."""

    activated = Signal(bool)  # clicked, or with True chosen from the keyboard
    pin_clicked = Signal()

    def __init__(self, dots: SessionDots, colors: Colors) -> None:
        super().__init__()
        self.row = SessionRow("idle", "")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.head = QHBoxLayout()
        self.head.setSpacing(4)
        self.dot = dots.make_dot(8)
        self.name = role_label("session_name")
        self.summary = role_label("fine", wrap=False)
        self.summary.setMinimumWidth(1)  # a long summary is cut short instead of widening the list
        self.chevron = Chevron(colors)
        self.pin = PinMark(colors)
        self.pin.clicked.connect(self.pin_clicked)
        self.head.addWidget(self.dot)
        self.head.addWidget(self.name, 1)
        for part in (self.summary, self.chevron, self.pin):
            part.hide()
            self.head.addWidget(part)
        self.preview = PreviewLine()
        self.meta = role_label("fine")
        self.meta.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.meta.setContentsMargins(9, 3, 10, 6)
        column.addLayout(self.head)
        column.addWidget(self.preview)
        column.addWidget(self.meta)

    def fit_summary(self, width: int) -> None:
        """Leave the folder name at least half of a line this wide; the summary is cut short beyond its half."""
        self.summary.setMaximumWidth(max(SUMMARY_MIN_WIDTH, width // 2))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.fit_summary(event.size().width())

    def enterEvent(self, event: QEnterEvent) -> None:
        super().enterEvent(event)
        # The pin shows only under the pointer: red on a pinned line, gray on one a click would pin.
        self.pin.setVisible(bool(self.row.session_id and not self.row.is_internal))

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.pin.hide()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == LEFT_BUTTON:
            self.activated.emit(False)
        else:
            event.ignore()  # the window opens its menu on a right click

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activated.emit(True)
        else:
            super().keyPressEvent(event)


class SessionBadge(QLabel):
    """Prefer enough width for each status line and wrap when the window is too narrow."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("session_badge")
        self.setProperty("role", "badge")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setContentsMargins(LABEL_INSET, LABEL_INSET, LABEL_INSET, LABEL_INSET)

    def sizeHint(self) -> QSize:
        size = super().sizeHint()
        if self.wordWrap():
            metrics = self.fontMetrics()
            line_width = max((metrics.horizontalAdvance(line) for line in self.text().splitlines()), default=0)
            margins = self.contentsMargins()
            width = max(size.width(), line_width + margins.left() + margins.right() + 2)
            size.setWidth(width)
            size.setHeight(super().heightForWidth(width))
        return size


class SessionList(QWidget):
    """One service's sessions. With no session it shows the service's status instead: a dot and a few words."""

    pin_toggled = Signal(str)  # session id whose pin was clicked
    acknowledged = Signal(object)  # SessionRow: a finished or failed session's line was clicked
    completed_clicked = Signal()  # a completed session can also bring its service app forward

    def __init__(self, dots: SessionDots, colors: Colors, *, waiting_label: str = "session.approval_or_input") -> None:
        """waiting_label is the message key for what a waiting session of this service waits for."""
        super().__init__()
        self._dots, self._colors, self._waiting_label = dots, colors, waiting_label
        self.page = 0
        self.page_count = 1
        self.visible_rows: tuple[SessionRow, ...] = ()  # what the list shows now, after folding and paging
        self._toggled_folders: set[tuple[str, str]] = set()
        self._items: tuple[SessionRow, ...] = ()
        self._language, self._page_size, self._keep_folder_context = "en", None, False
        self._status_color = ""
        self._lines: dict[tuple[str, str, int], QWidget] = {}  # line holders by what they show, in display order

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self._status = QWidget()
        status_row = QHBoxLayout(self._status)
        status_row.setContentsMargins(0, 3, 0, 0)
        status_row.setSpacing(6)
        self.status_dot = dots.make_dot(11)
        self.badge = SessionBadge()
        status_row.addStretch(1)
        status_row.addWidget(self.status_dot)
        status_row.addWidget(self.badge)
        self._rows = QWidget()
        self._rows_column = QVBoxLayout(self._rows)
        self._rows_column.setContentsMargins(0, 2, 0, 0)
        self._rows_column.setSpacing(0)
        self.more = QPushButton()  # "2/3 · Next ›": turns to the next page, and from the last one to the first
        self.more.setObjectName("session_page")
        self.more.setCursor(POINTING)
        self.more.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.more.clicked.connect(self.advance_page)
        self._rows_column.addWidget(self.more)
        self._rows.hide()
        column.addWidget(self._status)
        column.addWidget(self._rows)

    def render(self, dot_state: str, status: str, status_color: str, items: tuple[SessionRow, ...], *,
               language: str, page_size: int | None, keep_folder_context: bool = False) -> None:
        """Show the sessions, or the status dot and words when there is none.

        page_size is how many sessions one page holds, or None to show all on one page. keep_folder_context
        folds sessions under their folder lines and keeps a folder line on every page of its sessions.
        """
        self.badge.setWordWrap(dot_state == "idle" or "\n" in status)
        self.badge.setText(status)
        if status_color != self._status_color:  # setting a style sheet redraws the label, changed or not
            self._status_color = status_color
            self.badge.setStyleSheet(f"color: {status_color};")
        if self.status_dot.state != dot_state:
            self._dots.set_state(self.status_dot, dot_state)
        self._items, self._language = items, language
        self._page_size, self._keep_folder_context = page_size, keep_folder_context
        self._render_items()

    def lines(self) -> list[SessionLine]:
        """The lines on screen, top to bottom."""
        return [holder.line for holder in self._lines.values()]

    def rows_in_view(self) -> tuple[SessionRow, ...]:
        """The sessions whose status dot can be seen now: drawn, and not scrolled out of the body."""
        return tuple(line.row for line in self.lines()
                     if line.row.session_id and not line.row.is_internal
                     and line.dot.isVisible() and not line.dot.visibleRegion().isEmpty())

    def advance_page(self) -> None:
        self.page = (self.page + 1) % self.page_count
        self._render_items()

    def reset_page(self) -> None:
        """Start the next render from the first page."""
        self.page = 0

    def _activate(self, line: SessionLine, keyboard: bool) -> None:
        row = line.row
        if isinstance(row, FolderControl):
            self._toggled_folders.symmetric_difference_update({(row.state, row.folder_key)})
            self._render_items()
        elif not keyboard and row.session_id and not row.is_internal and row.state in ("done", "error"):
            self.acknowledged.emit(row)
            if row.state == "done":
                self.completed_clicked.emit()

    def _visible_items(self) -> tuple[tuple[SessionRow, ...], bool]:
        """The rows of the current page, and whether the service has any row at all."""
        items = self._items
        if self._keep_folder_context:
            items = fold_session_folders(items, self._toggled_folders, self._language)
        size = self._page_size
        if size is None:
            self.page_count = 1
            return items, bool(items)
        if self._keep_folder_context:
            pages = folder_pages(items, size)
            self.page_count = len(pages)
            self.page = min(self.page, self.page_count - 1)
            return pages[self.page], bool(items)
        self.page_count = max(1, (len(items) + size - 1) // size)
        self.page = min(self.page, self.page_count - 1)
        start = self.page * size
        return items[start:start + size], bool(items)

    def _sync_lines(self, items: tuple[SessionRow, ...]) -> None:
        """Keep a line's widgets while it stays on the page, so it does not blink or lose the pointer."""
        previous, self._lines = self._lines, {}
        occurrences: Counter[tuple[str, str]] = Counter()
        for index, item in enumerate(items):
            identity = ("session", item.session_id) if item.session_id else (item.state, item.folder_key or item.title)
            key = (*identity, occurrences[identity])
            occurrences[identity] += 1
            holder = previous.pop(key, None) or self._make_line()
            holder.line.row = item
            self._lines[key] = holder
            if self._rows_column.itemAt(index).widget() is not holder:
                self._rows_column.removeWidget(holder)  # it moves when it already has a place further down
                self._rows_column.insertWidget(index, holder)
        for holder in previous.values():
            self._dots.discard(holder.line.dot)
            self._rows_column.removeWidget(holder)
            holder.hide()
            holder.deleteLater()

    def _make_line(self) -> QWidget:
        # The holder's margins are the line's indent and the gap above it; the line itself is the tinted card.
        holder = QWidget()
        QVBoxLayout(holder).setSpacing(0)
        line = SessionLine(self._dots, self._colors)
        holder.layout().addWidget(line)
        holder.line = line
        line.activated.connect(lambda keyboard: self._activate(line, keyboard))
        line.pin_clicked.connect(lambda: self.pin_toggled.emit(line.row.session_id))
        return holder

    def _render_items(self) -> None:
        language = self._language
        visible, any_rows = self._visible_items()
        self.visible_rows = visible
        # The lines' own dots show each state, so the status words are for a service without sessions.
        self._status.setVisible(not any_rows)
        self._sync_lines(visible)
        for index, (holder, item) in enumerate(zip(self._lines.values(), visible)):
            line = holder.line
            control = isinstance(item, FolderControl)
            is_folder = item.state == "folder"
            style = ("folder_header" if is_folder else "completed_group") if control else (
                "folder" if is_folder else "session")
            set_look(line, "row_style", style)
            clickable = control or bool(item.session_id and not item.is_internal and item.state in ("done", "error"))
            line.setCursor(POINTING if clickable else Qt.CursorShape.ArrowCursor)
            line.setFocusPolicy(Qt.FocusPolicy.TabFocus if control else Qt.FocusPolicy.NoFocus)
            line.head.setContentsMargins(5, 4, 5, 4) if control else line.head.setContentsMargins(5, 2, 5, 0)
            line.chevron.setVisible(control)
            if control:
                line.chevron.show_state(item.expanded, line.name.fontMetrics().lineSpacing())
            line.summary.setText(item.summary if control else "")
            line.summary.setVisible(control and not item.expanded and bool(item.summary))
            line.pin.show_pinned(item.pinned)
            if not item.session_id or item.is_internal:
                line.pin.hide()
            # A folder line has no state of its own; a hidden pin keeps its place only on a session line.
            policy = line.pin.sizePolicy()
            policy.setRetainSizeWhenHidden(bool(item.session_id and not item.is_internal))
            line.pin.setSizePolicy(policy)
            line.dot.setVisible(not (is_folder or control))
            if is_folder or control:
                self._dots.discard(line.dot)
            elif line.dot.state != item.state:
                self._dots.set_state(line.dot, item.state)
            fallback = text(language, f"session.{item.state}") if item.state in SESSION_STATES else item.state
            line.name.setText(item.title or fallback)

            activity = idle_reason_text(item.idle_reason, language) if item.state == "idle" else ""
            if not activity:
                activity = (text(language, "session.interrupted") if item.interrupted
                            else activity_text(item.state, item.updated_at, self._waiting_label, language))
            context = "" if item.context_percent is None else text(language, "session.context",
                                                                   percent=item.context_percent)
            meta = " · ".join(part for part in (item.model, context, activity) if part)
            in_progress = item.state in ("working", "waiting", "approval_required")
            reply = item.start_preview if in_progress else item.reply_preview if item.state in ("done", "idle") else ""
            plain = "" if item.prompt == item.title else item.prompt
            if in_progress:
                plain = text(language, "session.started_preview")
            elif item.state == "done" and plain:
                plain = text(language, "session.request_preview", prompt=plain)
            indent = LEVEL_INDENT * min(item.level, MAX_INDENT_LEVELS)
            line.fit_summary(self._rows.width() - indent)
            line.preview.show_preview(plain, reply, self._rows.width() - indent - 2 * line.frameWidth())
            line.preview.setVisible(bool(reply or plain))
            line.meta.setText(meta)
            line.meta.setVisible(bool(meta))
            gap = 0 if index == 0 else 10 if style == "folder_header" else 4
            holder.layout().setContentsMargins(indent, gap, 0, 0)
            holder.show()
        paged = self.page_count > 1
        if paged:
            last = self.page + 1 == self.page_count
            self.more.setText(text(language, "session.first_page" if last else "session.next_page",
                                   position=f"{self.page + 1}/{self.page_count}"))
        self.more.setVisible(paged)
        self._rows.setVisible(bool(visible) or paged)
        # Qt would pass a changed height up one widget per turn of the event loop, painting in between.
        for holder in self._lines.values():
            holder.line.layout().activate()
            holder.layout().activate()
        self._rows_column.activate()
        self.layout().activate()
