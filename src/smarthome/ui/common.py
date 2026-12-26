"""Pieces shared by the tray panel and the window."""

from __future__ import annotations

import re
import time

from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..gate import Allow, Ask


# Text size --------------------------------------------------------------------
class _TextSize(QObject):
    changed = Signal()
    percent = 100
    base: float | None = None  # Windows' own size, before any change


text_size = _TextSize()


def set_text_size(percent: int) -> None:
    """Scale all text. Sizes that depend on it follow through `text_size.changed`."""
    font = QApplication.font()
    if text_size.base is None:
        text_size.base = font.pointSizeF()
    text_size.percent = percent
    font.setPointSizeF(text_size.base * percent / 100)
    QApplication.setFont(font)
    text_size.changed.emit()


def px(size: int) -> int:
    """A width or height that grows with the text."""
    return round(size * text_size.percent / 100)


class ScaledLabel(QLabel):
    """A label whose text is larger than normal by a fixed number of points at 100%."""

    def __init__(self, text: str, points: float):
        super().__init__(text)
        self._points = points
        self._scale()
        text_size.changed.connect(self._scale)

    def _scale(self) -> None:
        font = QApplication.font()
        font.setPointSizeF(self._points * text_size.percent / 100)
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)


# Text ------------------------------------------------------------------------
def duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} s"
    hours, minutes = divmod(round(seconds / 60), 60)
    return " ".join(p for p in (f"{hours} h" if hours else "", f"{minutes} min" if minutes else "") if p)


def clock_text(at: float) -> str:
    then, now = time.localtime(at), time.localtime()
    return time.strftime("%H:%M" if then[:3] == now[:3] else "%d %b, %H:%M", then)


def power_level(value: object) -> str:
    """The heater reports levels such as "1000w"."""
    match = re.fullmatch(r"(\d+)w", str(value))
    return f"{match[1]} W" if match else str(value)


def in_fahrenheit(view) -> bool:
    return view.value("13") == "f"


def status_problem(engine, device: str) -> str | None:
    """Why the state shown can't be relied on right now, if so."""
    view = engine.view(device)
    if not engine.settings.device(device).contact:
        return "Not contacted"
    if not view.online:
        return f"Offline, last seen {clock_text(view.last_seen)}" if view.last_seen else "Offline"
    if view.waiting:
        return "Working…"
    if view.is_unknown(view.profile.power_dp):
        return "State unknown, checking…"
    if view.unconfirmed:
        return "The last change was not confirmed, checking…"
    return None


def summary(engine, device: str) -> str:
    view = engine.view(device)
    if problem := status_problem(engine, device):
        return problem
    kind = view.profile.kind
    if kind == "heater":
        parts = [f"Target {view.text('14' if in_fahrenheit(view) else '2')}"]
        if view.value("4"):
            parts.append(power_level(view.value("4")))
        return ", ".join(parts)
    if kind == "light":
        brightness = engine.brightness(device)
        mode = view.text("21")
        return mode if brightness is None or view.value("21") == "scene" else f"{mode}, {round(brightness / 10)}%"
    if kind == "plug":
        return view.text("22")
    if kind == "meter":
        return f"{view.text('19')}, {view.text('20')}"
    if kind == "unknown":
        return "Reading only"
    return "Connected"


def money(amount: float, currency: str) -> str:
    return f"{amount:,.2f} {currency}".strip()


def usage_text(engine, usage) -> str:
    """The cost, or the energy while no price is known."""
    if usage.cost is None:
        return f"{usage.kwh:,.2f} kWh"
    return money(usage.cost, engine.settings.currency)


def meter_usage(engine) -> list[tuple[str, object]]:
    """Today and this month, as far as they are known."""
    meter = engine.of_kind("meter")
    if meter is None:
        return []
    return [(name, u) for name, u in zip(("Today", "This month"), engine.usage(meter.info.id))
            if u and not u.estimated and u.kwh >= 0.005]


def countdown_list(engine, running: list[tuple[str, int]]) -> str:
    return ", ".join(f"{engine.name(d)} ({duration(s)} left)" for d, s in running)


def lock_everything(engine) -> str:
    """Lock all devices and say which countdowns can still switch something."""
    engine.gate.lock_all()
    running = [(d, s) for d in engine.device_ids() for owner, s in engine.gate.running_countdowns(d) if owner == d]
    if running:
        return f"Everything is locked, but these countdowns are still running: {countdown_list(engine, running)}."
    return "Everything is locked."


# Asking ----------------------------------------------------------------------
class QuestionBox(QDialog):
    """A yes/no question where Enter and Escape both mean no."""

    def __init__(self, parent: QWidget | None, title: str, text: str, action: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        label = QLabel(text)
        label.setWordWrap(True)
        label.setMinimumWidth(360)
        self.yes, self.cancel = QPushButton(action), QPushButton("Cancel")
        self.yes.setAutoDefault(False)
        self.cancel.setDefault(True)
        self.yes.clicked.connect(self.accept)
        self.cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.yes)
        buttons.addWidget(self.cancel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(16)
        layout.addWidget(label)
        layout.addLayout(buttons)
        self.cancel.setFocus()


def ask_person(parent: QWidget | None, title: str, text: str, action: str) -> bool:
    return QuestionBox(parent, title, text, action).exec() == QDialog.DialogCode.Accepted


def answer(engine, decision, parent: QWidget | None = None):
    """Show the question if the gate has one, and pass on the person's answer."""
    if not isinstance(decision, Ask):
        return decision
    change = decision.token.change
    name = engine.name(change.device_id)
    if ask_person(parent, name, f"{name}: {change.label}?\n\n{decision.reason}", change.label):
        return engine.confirm(decision.token)
    engine.cancel(decision.token)
    return decision


def change(engine, device: str, dps: dict, source: str, label: str, parent: QWidget | None = None) -> bool:
    return isinstance(answer(engine, engine.request(device, dps, source, label), parent), Allow)


def switch_label(on: bool) -> str:
    return "Turn on" if on else "Turn off"


def enable(widget: QWidget, on: bool) -> None:
    """Disabling a focused control must not pass the keyboard on to the next one."""
    if not on and widget.hasFocus():
        widget.clearFocus()
    widget.setEnabled(on)


def show(widget: QWidget, on: bool) -> None:
    focused = QApplication.focusWidget()
    if not on and focused and (focused is widget or widget.isAncestorOf(focused)):
        focused.clearFocus()
    widget.setVisible(on)


# Widgets ---------------------------------------------------------------------
def muted(palette: QPalette) -> QColor:
    colour = QColor(palette.color(QPalette.ColorRole.WindowText))
    colour.setAlphaF(0.62)
    return colour


class Note(QLabel):
    """Secondary text."""

    def __init__(self, text: str = "", size: float = 0):
        super().__init__(text)
        self.setWordWrap(True)
        self._size = size
        self._style()
        text_size.changed.connect(self._style)

    def _style(self) -> None:
        c = muted(self.window().palette() if self.window() is not self else self.palette())
        size = f"font-size: {self._size}pt;" if self._size else ""
        self.setStyleSheet(f"color: rgba({c.red()}, {c.green()}, {c.blue()}, {c.alpha()}); {size}")

    def changeEvent(self, event) -> None:
        if event.type() == event.Type.ApplicationPaletteChange:
            self._style()
        super().changeEvent(event)


class Notice(QLabel):
    """A short message on a coloured background; hidden while empty."""

    def __init__(self, colour: str = "#c77700"):
        super().__init__()
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        c = QColor(colour)
        self.setStyleSheet(f"background: rgba({c.red()}, {c.green()}, {c.blue()}, 45); border-radius: 6px; padding: 7px 9px;")
        self.hide()

    def show_text(self, text: str) -> None:
        self.setText(text)
        self.setVisible(bool(text))


def big_label(size: float = 18) -> QLabel:
    return ScaledLabel("–", size)


def line() -> QFrame:
    frame = QFrame()
    frame.setFrameShape(QFrame.Shape.HLine)
    frame.setFrameShadow(QFrame.Shadow.Plain)
    frame.setStyleSheet("color: rgba(128, 128, 128, 70);")
    return frame


class Switch(QAbstractButton):
    """Shows what the device reported. A click only asks; the switch moves when the device confirms."""

    asked = Signal(bool)

    def __init__(self, name: str = ""):
        super().__init__()
        self.on: bool | None = None
        self.busy = False
        self.setAccessibleName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(lambda: self.on is not None and not self.busy and self.asked.emit(not self.on))

    def show_state(self, on: bool | None, enabled: bool, busy: bool = False) -> None:
        self.on, self.busy = on, busy
        enable(self, enabled and on is not None)
        self.setAccessibleDescription({True: "On", False: "Off", None: "Unknown"}[on])
        self.update()

    def keyPressEvent(self, event) -> None:
        """Only Space and Enter; arrow keys would move on to the next device's switch."""
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
        else:
            event.ignore()

    def sizeHint(self) -> QSize:
        return QSize(px(40), px(22))

    minimumSizeHint = sizeHint

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled() or self.busy:
            p.setOpacity(0.45)
        scale = text_size.percent / 100
        p.scale(scale, scale)
        track = QRectF((self.width() / scale - 38) / 2, (self.height() / scale - 20) / 2, 38, 20)
        colour = self.palette().color(QPalette.ColorRole.Highlight) if self.on else QColor(128, 128, 128)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour)
        p.drawRoundedRect(track, 10, 10)
        p.setBrush(QColor("white"))
        x = {True: track.right() - 10, False: track.left() + 10, None: track.center().x()}[self.on]
        p.drawEllipse(QPointF(x, track.center().y()), 7, 7)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(self.palette().color(QPalette.ColorRole.WindowText), 1, Qt.PenStyle.DotLine))
            p.drawRoundedRect(track.adjusted(-1, -1, 1, 1), 11, 11)


class Padlock(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(18, 18)
        self.setToolTip("Locked. You can unlock it on its page in the window.")
        self.setAccessibleName("Locked")

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        colour = self.palette().color(QPalette.ColorRole.WindowText)
        p.setPen(QPen(colour, 1.6))
        p.drawArc(QRectF(5.5, 2, 7, 9), 0, 180 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour)
        p.drawRoundedRect(QRectF(3.5, 7.5, 11, 8), 1.8, 1.8)


def app_pixmap(text: str = "", size: int = 64, colour: QColor | None = None) -> QPixmap:
    """The app's icon: a house, or a short number."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 64, size / 64)
    if text:
        font = QFont("Segoe UI")
        font.setWeight(QFont.Weight.DemiBold)
        font.setPixelSize({1: 56, 2: 50, 3: 38}.get(len(text), 30))
        p.setFont(font)
        p.setPen(colour or QColor("white"))
        p.drawText(QRectF(0, 0, 64, 64), Qt.AlignmentFlag.AlignCenter, text)
    else:
        house = QPainterPath()
        house.moveTo(32, 6)
        for x, y in ((60, 31), (52, 31), (52, 57), (12, 57), (12, 31), (4, 31)):
            house.lineTo(x, y)
        house.closeSubpath()
        p.fillPath(house, QColor("#1a7fd4"))
        bolt = QPainterPath()
        bolt.moveTo(35, 21)
        for x, y in ((22, 40), (31, 40), (28, 53), (42, 34), (33, 34)):
            bolt.lineTo(x, y)
        bolt.closeSubpath()
        p.fillPath(bolt, QColor("white"))
    p.end()
    return pixmap
