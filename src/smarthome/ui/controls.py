"""Controls for single values. They show what the device reported and send only what a person did."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractSlider, QComboBox, QHBoxLayout, QLabel, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from ..profiles import decode_colour, encode_colour, format_value
from . import common

SEND_AFTER = 700  # ms after the last step or key press


class _NoWheel:
    """Scrolling the page must never change a value."""

    def wheelEvent(self, event) -> None:
        event.ignore()


class Combo(_NoWheel, QComboBox):
    def keyPressEvent(self, event) -> None:
        """Keys only open the list; while it is closed they never change the value."""
        opens = (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F4)
        alt_down = event.key() == Qt.Key.Key_Down and event.modifiers() & Qt.KeyboardModifier.AltModifier
        if event.key() in opens or alt_down:
            self.showPopup()
        else:
            event.ignore()


class Slider(_NoWheel, QSlider):
    pass


class Spin(_NoWheel, QSpinBox):
    pass


class Editor(QWidget):
    dps: tuple[str, ...] = ()  # the values this control changes

    def __init__(self, engine, device: str, name: str):
        super().__init__()
        self.engine, self.device, self.name = engine, device, name
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 5, 0, 5)
        outer.setSpacing(2)
        self.row = QHBoxLayout()
        outer.addLayout(self.row)
        self.help = common.Note()
        self.help.hide()
        outer.addWidget(self.help)
        self.row.setSpacing(10)
        self.title = QLabel(name)
        self.title.setMinimumWidth(common.px(150))
        self.row.addWidget(self.title)

    @property
    def view(self):
        return self.engine.view(self.device)

    def send(self, dps: dict, label: str) -> bool:
        done = common.change(self.engine, self.device, dps, "window", label, self.window())
        self.refresh(self.control_enabled())
        return done

    def control_enabled(self) -> bool:
        return self._control().isEnabled()

    def _control(self) -> QWidget:
        raise NotImplementedError

    def refresh(self, enabled: bool) -> None:
        raise NotImplementedError

    def mark(self) -> None:
        """Say so if the device did not confirm the last change to this value."""
        unknown = any(self.view.is_unknown(dp) for dp in self.dps)
        self.title.setText(f"{self.name} (not confirmed)" if unknown else self.name)


class BoolEditor(Editor):
    def __init__(self, engine, device: str, dp: str):
        super().__init__(engine, device, engine.view(device).profile.dp(dp).name)
        self.dp, self.dps, self.switch = dp, (dp,), common.Switch(self.name)
        self.switch.asked.connect(lambda on: self.send({dp: on}, f"{self.name}: {'on' if on else 'off'}"))
        self.row.addStretch()
        self.row.addWidget(self.switch)

    def _control(self):
        return self.switch

    def refresh(self, enabled: bool) -> None:
        value = self.view.value(self.dp)
        self.switch.show_state(value if isinstance(value, bool) else None,
                               enabled, self.view.is_working(self.dp))


class ChoiceEditor(Editor):
    def __init__(self, engine, device: str, dp: str, note: QLabel | None = None):
        super().__init__(engine, device, engine.view(device).profile.dp(dp).name)
        self.dp, self.dps, self.combo, self._shown = dp, (dp,), Combo(), None
        self.combo.setMinimumWidth(common.px(150))
        self.combo.setAccessibleName(self.name)
        self.combo.activated.connect(self._chosen)
        self.note = common.Note()
        self.note.setWordWrap(False)
        self.row.addStretch()
        self.row.addWidget(self.note)
        self.row.addWidget(self.combo)

    def _control(self):
        return self.combo

    def _chosen(self, index: int) -> None:
        value = self.combo.itemData(index)
        if value is not None and value != self.view.value(self.dp):
            self.send({self.dp: value}, f"{self.name}: {self.combo.itemText(index)}")

    def refresh(self, enabled: bool) -> None:
        dp = self.view.profile.dp(self.dp)
        if dp.learned:
            seen = self.engine.settings.device(self.device).seen.get(self.dp, [])
            options = sorted(((common.power_level(v), v) for v in seen), key=lambda o: (len(o[1]), o[1]))
            self.help.setText("The app offers only levels your heater has reported. To add the others, choose each one "
                              "once on the heater or in the Tuya app while this app is running.")
            self.help.setVisible(len(options) < 2)
        else:
            options = [(text, value) for value, text in dp.options.items()]
        if options != self._shown:
            self._shown = options
            self.combo.clear()
            for text, value in options:
                self.combo.addItem(text, value)
        value = self.view.value(self.dp)
        if not self.view.is_working(self.dp):
            index = next((i for i, (_, v) in enumerate(options) if v == value), -1)
            self.combo.setPlaceholderText(format_value(dp, value))
            self.combo.setCurrentIndex(index)
        common.enable(self.combo, enabled and not self.view.is_working(self.dp))
        if self.view.profile.kind == "heater" and self.dp == self.view.profile.countdown_dp:
            left = self.view.value("20")
            self.note.setText(f"{common.duration(left * 60)} left" if isinstance(left, int) and left > 0 else "")


class SliderEditor(Editor):
    """Sends once, when the handle is released or shortly after the last key press."""

    def __init__(self, engine, device: str, name: str, low: int, high: int, step: int = 1):
        super().__init__(engine, device, name)
        self.slider, self.value = Slider(Qt.Orientation.Horizontal), QLabel()
        self.slider.setRange(low, high)
        self.slider.setTracking(False)
        self.slider.setSingleStep(step)
        self.slider.setPageStep(step * 5)
        self.slider.setAccessibleName(name)
        self.value.setMinimumWidth(common.px(110))
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.row.addWidget(self.slider, 1)
        self.row.addWidget(self.value)
        self._keys = QTimer(self, singleShot=True, interval=SEND_AFTER, timeout=self._keys_done)
        self.slider.sliderPressed.connect(self._keys.stop)
        self.slider.sliderReleased.connect(self._send_position)
        self.slider.sliderMoved.connect(lambda _: self._show_value())
        self.slider.actionTriggered.connect(self._stepped)

    # What the slider stands for; replaced for colour and brightness
    def current(self) -> int | None:
        raise NotImplementedError

    def write(self, value: int) -> None:
        raise NotImplementedError

    def busy(self) -> bool:
        raise NotImplementedError

    def text(self, value: int) -> str:
        return str(value)

    def _control(self):
        return self.slider

    def _stepped(self, action: int) -> None:
        if not self.slider.isSliderDown() and action != QAbstractSlider.SliderAction.SliderMove.value:
            self._keys.start()

    def _keys_done(self) -> None:
        if not self.slider.isSliderDown():
            self._send_position()

    def _send_position(self) -> None:
        self._keys.stop()
        value = self.slider.sliderPosition()
        if self.slider.isEnabled() and value != self.current():
            self.write(value)
        self.refresh(self.slider.isEnabled())

    def _moving(self) -> bool:
        return self.slider.isSliderDown() or self._keys.isActive()

    def _show_value(self) -> None:
        now, wanted = self.current(), self.slider.sliderPosition()
        if now is None:
            self.value.setText("–")
        elif self._moving() and wanted != now:
            self.value.setText(f"Now {self.text(now)} → {self.text(wanted)}")
        else:
            self.value.setText(self.text(now))

    def refresh(self, enabled: bool) -> None:
        if not enabled:
            self._keys.stop()
            if self.slider.isSliderDown():
                self.slider.blockSignals(True)
                self.slider.setSliderDown(False)
                self.slider.blockSignals(False)
        now = self.current()
        if now is not None and not self._moving() and not self.busy():
            self.slider.setValue(now)
        common.enable(self.slider, enabled and now is not None)
        self._show_value()


class IntEditor(SliderEditor):
    def __init__(self, engine, device: str, dp: str, percent: bool = False):
        definition = engine.view(device).profile.dp(dp)
        super().__init__(engine, device, definition.name, definition.min, definition.max, 10 if percent else 1)
        self.dp, self.dps, self._percent = dp, (dp,), percent

    def current(self):
        value = self.view.value(self.dp)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def write(self, value: int) -> None:
        self.send({self.dp: value}, f"{self.name}: {self.text(value)}")

    def busy(self) -> bool:
        return self.view.is_working(self.dp)

    def text(self, value: int) -> str:
        return f"{round(value / 10)}%" if self._percent else format_value(self.view.profile.dp(self.dp), value)


class BrightnessEditor(SliderEditor):
    dps = ("22", "24")

    def __init__(self, engine, device: str):
        super().__init__(engine, device, "Brightness", 10, 1000, 10)

    def current(self):
        return self.engine.brightness(self.device)

    def write(self, value: int) -> None:
        common.answer(self.engine, self.engine.set_brightness(self.device, value, "window"), self.window())

    def busy(self) -> bool:
        return self.view.is_working("22") or self.view.is_working("24")

    def text(self, value: int) -> str:
        return f"{round(value / 10)}%"


class ColourEditor(SliderEditor):
    """Hue (part 0) or saturation (part 1) of the lamp's colour."""
    dps = ("24",)

    def __init__(self, engine, device: str, part: int):
        super().__init__(engine, device, ("Colour", "Strength")[part], 0, (360, 1000)[part], (5, 10)[part])
        self._part = part
        if part == 0:
            stops = ", ".join(f"stop:{i / 6:.3f} hsv({min(i * 60, 359)}, 220, 235)" for i in range(7))
            self.slider.setStyleSheet(
                f"QSlider::groove:horizontal {{ height: 8px; border-radius: 4px; "
                f"background: qlineargradient(x1:0, y1:0, x2:1, y2:0, {stops}); }}"
                "QSlider::handle:horizontal { width: 16px; margin: -5px 0; border-radius: 8px; "
                "background: white; border: 1px solid rgb(90, 90, 90); }")
            self.swatch = QLabel()
            self.swatch.setFixedSize(QSize(22, 22))
            self.row.addWidget(self.swatch)

    def current(self):
        colour = decode_colour(self.view.value("24"))
        return colour and colour[self._part]

    def write(self, value: int) -> None:
        colour = list(decode_colour(self.view.value("24")))
        colour[self._part] = value
        self.send({"24": encode_colour(*colour)}, f"{self.name}: {self.text(value)}")

    def busy(self) -> bool:
        return self.view.is_working("24")

    def text(self, value: int) -> str:
        return f"{value}°" if self._part == 0 else f"{round(value / 10)}%"

    def _show_value(self) -> None:
        super()._show_value()
        if self._part == 0 and self.current() is not None:
            colour = QColor.fromHsv(min(self.slider.sliderPosition(), 359), 220, 235)
            self.swatch.setStyleSheet(f"background: {colour.name()}; border-radius: 11px;")


class TargetEditor(Editor):
    """The heater's target. Quick steps are collected and sent as one change."""
    dps = ("2", "14")

    def __init__(self, engine, device: str):
        super().__init__(engine, device, "Target temperature")
        self.minus, self.value, self.plus = QPushButton("−"), QLabel(), QPushButton("+")
        self.minus.setAccessibleName("Lower")
        self.plus.setAccessibleName("Higher")
        for button in (self.minus, self.plus):
            button.setFixedWidth(common.px(40))
        self.value.setMinimumWidth(common.px(70))
        self.value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.row.addStretch()
        for widget in (self.minus, self.value, self.plus):
            self.row.addWidget(widget)
        self._want: int | None = None
        self._enabled = False
        self._timer = QTimer(self, singleShot=True, interval=SEND_AFTER, timeout=self._send)
        self.minus.clicked.connect(lambda: self._step(-1))
        self.plus.clicked.connect(lambda: self._step(1))

    def _control(self):
        return self.minus

    @property
    def _dp(self):
        return self.view.profile.dp("14" if common.in_fahrenheit(self.view) else "2")

    def _limits(self) -> tuple[int, int]:
        limit = self.engine.settings.heater_max_c
        return self._dp.min, min(self._dp.max, limit if self._dp.id == "2" else int(limit * 9 / 5 + 32))

    def _reported(self) -> int | None:
        value = self.view.value(self._dp.id)
        return value if isinstance(value, int) else None

    def _step(self, by: int) -> None:
        low, high = self._limits()
        start = self._want if self._want is not None else self._reported()
        self._want = max(low, min(high, start + by))
        self._timer.start()
        self.refresh(self._enabled)

    def _send(self) -> None:
        want = self._want
        if want is None or not self._enabled or want == self._reported():
            self._want = None
        elif not self.send({self._dp.id: want}, f"Set target to {format_value(self._dp, want)}"):
            self._want = None
        self.refresh(self._enabled)

    def refresh(self, enabled: bool) -> None:
        self._enabled = enabled
        reported = self._reported()
        if not enabled:
            self._timer.stop()
        if not enabled or not (self._timer.isActive() or self.view.is_working(self._dp.id)):
            self._want = None
        shown = self._want if self._want is not None else reported
        working = self.view.is_working(self._dp.id)
        self.value.setText(format_value(self._dp, shown) + (" …" if working else ""))
        low, high = self._limits()
        ready = enabled and shown is not None and not working
        common.enable(self.minus, ready and shown > low)
        common.enable(self.plus, ready and shown < high)


class CountdownEditor(Editor):
    def __init__(self, engine, device: str):
        self.dp = engine.view(device).profile.countdown_dp
        super().__init__(engine, device, "Turn off after")
        self.dps = (self.dp,)
        self.minutes, self.start, self.stop = Spin(), QPushButton("Start"), QPushButton("Stop")
        self.minutes.setRange(1, engine.view(device).profile.dp(self.dp).max // 60)
        self.minutes.setValue(30)
        self.minutes.setSuffix(" min")
        self.minutes.setAccessibleName("Countdown in minutes")
        self.left = common.Note()
        self.left.setWordWrap(False)
        self.row.addStretch()
        for widget in (self.left, self.minutes, self.start, self.stop):
            self.row.addWidget(widget)
        self.start.clicked.connect(self._start)
        self.stop.clicked.connect(lambda: self.send({self.dp: 0}, "Stop the countdown"))

    def _control(self):
        return self.start

    def _start(self) -> None:
        seconds = self.minutes.value() * 60
        result = "off" if self.view.is_on else "on"
        self.send({self.dp: seconds}, f"Turn {result} after {common.duration(seconds)}")

    def refresh(self, enabled: bool) -> None:
        value = self.view.value(self.dp)
        running = isinstance(value, int) and value > 0
        self.left.setText(f"{'Off' if self.view.is_on else 'On'} in {common.duration(value)}" if running else "")
        self.name = "Turn on after" if self.view.is_on is False else "Turn off after"
        self.title.setText(self.name)
        ready = enabled and not self.view.is_working(self.dp)
        for widget in (self.minutes, self.start, self.stop):
            common.enable(widget, ready)
        common.show(self.stop, running)


def editor_for(engine, device: str, dp: str) -> Editor:
    kind = engine.view(device).profile.dp(dp).type
    return {"bool": BoolEditor, "enum": ChoiceEditor, "int": IntEditor}[kind](engine, device, dp)


def stack(widgets: list[QWidget]) -> QWidget:
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    for widget in widgets:
        layout.addWidget(widget)
    return box
