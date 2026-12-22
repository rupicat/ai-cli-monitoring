"""Give the monitor's widgets their look: Qt stylesheets and a palette built from the theme colors and text scale."""
from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget

from monitor_app.session_display import ROW_OUTLINE_STRENGTH, ROW_SURFACE_STRENGTH, mix_color

FONT_FAMILY = "Helvetica Neue" if sys.platform == "darwin" else "맑은 고딕"
# macOS draws its windows with round corners and a shadow; elsewhere the app draws a square border line.
WINDOW_RADIUS = 10 if sys.platform == "darwin" else 0
WINDOW_BORDER_WIDTH = 0 if sys.platform == "darwin" else 1
SCROLLBAR_WIDTH = 8
SECTION_SIDE_PADDING = 8 if sys.platform == "darwin" else 12  # between the window edge and a section's content
LABEL_INSET = 3  # clear space around a label's text; the lines of the window are spaced by it
W = "#monitor_window"  # rules for widgets inside the window start with it, so they outrank the window's label rule


def text_pixels(size: int, text_scale: int) -> int:
    """Pixel height of a text size given in Windows points (96 dpi), at the text scale in percent."""
    return (round(size * 96 / 72) * text_scale + 50) // 100


def set_look(widget: QWidget, name: str, value: str) -> None:
    """Tag a widget for the stylesheet rules that match [name="value"], and apply them when the tag changes."""
    if widget.property(name) != value:
        widget.setProperty(name, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def role_label(role: str, *, wrap: bool = True, inset: int = LABEL_INSET) -> QLabel:
    """A label that gets its text size and color from its role in the stylesheet.

    A wrapping label takes whatever width its place gives it, so one long word cannot widen the window's body.
    inset is the clear space kept around the text.
    """
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)  # session names and replies can hold "<b>", which is not markup
    label.setProperty("role", role)
    label.setContentsMargins(inset, inset, inset, inset)
    if wrap:
        label.setWordWrap(True)
        policy = label.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        label.setSizePolicy(policy)
    return label


def stylesheet(colors: dict[str, str], text_scale: int) -> str:
    """Style for the monitor window and its menus.

    Widgets are matched by the names set with setObjectName and by the role and row_style tags.
    """
    c = colors

    def size(points: int) -> str:
        return f"font-size: {text_pixels(points, text_scale)}px;"

    def surface(strength: float) -> str:
        return mix_color(c["bg"], c["text"], strength)

    card_edge = surface(ROW_OUTLINE_STRENGTH)
    row_surfaces = "".join(
        f'{W} QFrame[row_style="{style}"] {{ background: {surface(strength)}; }}\n'
        for style, strength in ROW_SURFACE_STRENGTH.items()
    )
    return f"""
#monitor_window {{ background: {c["bg"]}; border-radius: {WINDOW_RADIUS}px; }}
#monitor_holder {{ border: {WINDOW_BORDER_WIDTH}px solid {c["border"]}; }}
#monitor_window QLabel {{ color: {c["text"]}; font-family: "{FONT_FAMILY}"; }}
#app_title {{ font-size: {text_pixels(10, text_scale)}px; font-weight: bold; }}
#monitor_toolbar QPushButton {{
    background: transparent; border: none; padding: 0px 4px; font-family: "{FONT_FAMILY}";
}}
#monitor_toolbar QPushButton:hover {{ background: {c["track"]}; }}
#close_button {{ color: {c["muted"]}; font-size: {text_pixels(13, 100)}px; }}
#monitor_scroll, #monitor_body {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: {c["bg"]}; width: {SCROLLBAR_WIDTH}px; margin: 0px; border: none; }}
QScrollBar::handle:vertical {{ background: {c["border"]}; min-height: 24px; }}
QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed {{ background: {c["muted"]}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
QMenu {{ background: {c["bg"]}; color: {c["text"]}; border: 1px solid {c["border"]}; font-family: "{FONT_FAMILY}"; }}
QMenu::item {{ padding: 4px 18px; }}
QMenu::item:selected {{ background: {c["track"]}; }}
QMenu::separator {{ height: 1px; background: {c["border"]}; margin: 4px 0px; }}
QToolTip {{
    background: {c["track"]}; color: {c["text"]}; border: 1px solid {c["border"]}; padding: 5px 8px;
    font-family: "{FONT_FAMILY}"; {size(8)}
}}
#refresh_button {{ color: {c["action"]}; font-size: {text_pixels(13, 100)}px; }}
#options_button {{ padding: 3px 5px; }}
#attention_filter {{
    background: {c["track"]}; color: {c["action"]}; border: none; padding: 2px 10px; text-align: right;
    font-family: "{FONT_FAMILY}"; font-weight: bold; {size(8)}
}}
#attention_filter[filtering="true"] {{ text-align: left; }}
#attention_filter:hover {{ background: {c["border"]}; color: {c["text"]}; }}
{W} QFrame[role="divider"] {{ border: none; border-top: 1px solid {c["border"]}; }}
{W} QLabel[role="heading"] {{ font-weight: bold; {size(11)} }}
{W} QLabel[role="quota_title"] {{ font-weight: bold; {size(9)} }}
{W} QLabel[role="quota_value"] {{ font-weight: bold; {size(11)} }}
{W} QLabel[role="quota_unit"] {{ {size(8)} }}
{W} QLabel[role="note"] {{ color: {c["muted"]}; {size(8)} }}
{W} QLabel[role="note"][problem="true"] {{ color: {c["low"]}; }}
{W} QLabel[role="fine"] {{ color: {c["muted"]}; {size(7)} }}
{W} QLabel[role="badge"] {{ font-weight: bold; {size(9)} }}
{W} QLabel[role="session_name"] {{ font-weight: bold; {size(8)} }}
{W} QPushButton#session_page {{
    background: transparent; border: none; color: {c["muted"]}; text-align: right; padding: 5px 3px 3px 3px;
    font-family: "{FONT_FAMILY}"; {size(8)}
}}
{W} QFrame[role="quota_card"] {{ background: {surface(.04)}; border: 1px solid {card_edge}; }}
{row_surfaces}{W} QFrame[row_style="session"] {{ border: 1px solid {card_edge}; }}
{W} QFrame[row_style="folder_header"] {{ border: 1px solid {surface(ROW_SURFACE_STRENGTH["folder_header"])}; }}
{W} QFrame[row_style="completed_group"] {{ border: 1px solid {surface(ROW_SURFACE_STRENGTH["completed_group"])}; }}
{W} QFrame[row_style="folder"] QLabel[role="session_name"] {{ color: {c["muted"]}; }}
{W} QFrame[row_style="completed_group"] QLabel[role="session_name"] {{ color: {c["action"]}; }}
{W} QFrame[row_style="folder_header"]:focus, {W} QFrame[row_style="completed_group"]:focus {{
    border: 1px solid {c["action"]};
}}
"""


def options_palette(colors: dict[str, str], theme_name: str) -> QPalette:
    """Colors for the options window's input controls, which the Fusion style draws from the palette."""
    c = colors
    palette = QPalette()
    roles = QPalette.ColorRole
    for role, color in (
        (roles.Window, c["bg"]), (roles.WindowText, c["text"]), (roles.Base, c["track"]), (roles.Text, c["text"]),
        (roles.Button, c["track"]), (roles.ButtonText, c["text"]), (roles.Highlight, c["accent"]),
        (roles.HighlightedText, c["bg"]), (roles.AlternateBase, c["bg"]), (roles.ToolTipBase, c["track"]),
        (roles.ToolTipText, c["text"]), (roles.PlaceholderText, c["muted"]),
        (roles.Light, c["border"]), (roles.Midlight, c["border"]), (roles.Mid, c["border"]), (roles.Dark, c["border"]),
        (roles.Shadow, c["bg"]),
    ):
        palette.setColor(role, QColor(color))
    disabled_text = "#9498A1" if theme_name == "black" else c["muted"]
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(disabled_text))
    palette.setColor(QPalette.ColorGroup.Disabled, roles.Base, QColor(mix_color(c["bg"], c["text"], .04)))
    return palette


def options_stylesheet(colors: dict[str, str], theme_name: str) -> str:
    """Style for the options window: its tabs, groups, labels and buttons. Its text does not follow the text scale."""
    c = colors
    black = theme_name == "black"
    dark = theme_name in ("black", "navy")
    surface = mix_color(c["bg"], c["text"], .04)
    focus = "#7AB8FF" if black else c["text"]
    edge = "#353840" if black else c["border"]
    row_surface = "#1D1F23" if black else c["bg"]
    save, save_text, save_hover = ("#1D4ED8", "#FFFFFF", "#2558DE") if black else (c["action"], c["bg"], c["accent"])
    O = "#options_window"

    def size(points: int) -> str:
        return f"font-size: {text_pixels(points, 100)}px;"

    return f"""
{O} {{ background: {c["bg"]}; }}
{O} QWidget {{ font-family: "{FONT_FAMILY}"; }}
{O} QTabWidget::pane {{ border: none; }}
{O} QTabWidget::tab-bar {{ left: 16px; }}
{O} QTabBar {{ background: {c["bg"]}; }}
{O} QTabBar::tab {{
    background: {c["bg"]}; color: {c["muted"]}; border: none; border-bottom: 2px solid {c["bg"]};
    padding: 7px 8px 5px 8px; margin-top: 8px; {size(9)}
}}
{O} QTabBar::tab:hover {{
    background: {mix_color(c["bg"], c["text"], .06)}; border-bottom: 2px solid {mix_color(c["bg"], c["text"], .06)};
}}
{O} QTabBar::tab:selected {{
    background: {mix_color(c["bg"], c["action"], .08)}; color: {c["text"]}; border-bottom: 2px solid {focus};
}}
{O} QFrame[role="options_group"] {{ background: {surface}; border: 1px solid {edge}; }}
{O} QFrame[role="integration_row"] {{ background: {row_surface}; border: 1px solid {edge}; }}
{O} QLabel {{ color: {c["text"]}; background: transparent; border: none; {size(9)} }}
{O} QLabel[role="options_heading"], {O} QLabel[role="readout"] {{ font-weight: bold; }}
{O} QLabel[role="hint"] {{ color: {c["muted"]}; {size(8)} }}
{O} QLabel[role="hint"][problem="true"] {{ color: {c["low"]}; }}
{O} QLabel[role="file_name"] {{ color: {c["muted"]}; }}
{O} QLabel[role="integration_name"] {{ font-weight: bold; {size(10)} }}
{O} QLabel[role="integration_status"] {{ color: {c["muted"]}; font-weight: bold; {size(8)} }}
{O} QLabel[role="integration_status"][state="installed"] {{ color: {c["accent"]}; }}
{O} QLabel[role="integration_status"][state="repair_needed"] {{ color: {"#FFD192" if dark else "#8A5215"}; }}
{O} QLabel[role="integration_status"][state="configuration_error"] {{ color: {c["low"]}; }}
{O} QCheckBox, {O} QComboBox, {O} QSpinBox, {O} QLineEdit {{ {size(9)} }}
{O} QLineEdit, {O} QSpinBox, {O} QComboBox {{
    background: {c["track"]}; color: {c["text"]}; border: 1px solid {edge}; padding: 2px 5px;
    selection-background-color: {c["border"]}; selection-color: {c["text"]};
}}
{O} QLineEdit:focus, {O} QSpinBox:focus, {O} QComboBox:focus {{ border: 1px solid {focus}; }}
{O} QLineEdit:disabled {{ background: {surface}; color: {c["muted"]}; }}
{O} QComboBox::drop-down {{ border: none; width: 18px; }}
{O} QComboBox QAbstractItemView {{
    background: {c["bg"]}; color: {c["text"]}; border: 1px solid {edge};
    selection-background-color: {c["track"]}; selection-color: {c["text"]};
}}
{O} QPushButton {{
    background: {c["track"]}; color: {c["action"]}; border: 1px solid transparent; padding: 3px 8px; {size(9)}
}}
{O} QPushButton:hover {{ background: {c["border"]}; color: {c["text"]}; }}
{O} QPushButton:focus {{ border: 1px solid {focus}; }}
{O} QPushButton:disabled {{ background: {c["track"]}; color: {"#9498A1" if black else c["muted"]}; }}
{O} QPushButton[action="remove"] {{ color: {c["low"]}; }}
{O} QPushButton[action="remove"]:hover {{ color: {c["text"]}; }}
{O} QPushButton[action="remove"]:disabled {{ color: {"#9498A1" if black else c["muted"]}; }}
{O} QPushButton#cancel_button {{ color: {c["text"]}; padding: 5px 12px; }}
{O} QPushButton#save_button {{ background: {save}; color: {save_text}; font-weight: bold; padding: 5px 12px; }}
{O} QPushButton#save_button:hover {{ background: {save_hover}; color: {save_text}; }}
{O} QPushButton#save_button:disabled {{ background: {c["track"]}; color: {c["muted"]}; }}
"""
