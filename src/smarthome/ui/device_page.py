"""One device: state, controls, history, details and protection."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from ..gate import POWER_SUPPLIERS
from ..profiles import Access, format_value
from ..store import Level
from . import common, controls
from .chart import Costs, EnergyTable, HistoryChart

ONLY_THIS_APP = ("This covers only this app. The Tuya phone app, its automations, a remote control "
                 "and the wall switch can still change the device.")


class ChoiceBox(QDialog):
    """A question with several answers. Enter and Escape mean the last one, Cancel."""

    def __init__(self, parent, title: str, text: str, answers: list[tuple[str, object]]):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.answer = None
        label = QLabel(text)
        label.setWordWrap(True)
        label.setMinimumWidth(420)
        self.choices, buttons = [], QHBoxLayout()
        buttons.addStretch()
        for name, value in [*answers, ("Cancel", None)]:
            button = QPushButton(name)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, v=value: self._choose(v))
            buttons.addWidget(button)
            self.choices.append(button)
        self.choices[-1].setDefault(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(16)
        layout.addWidget(label)
        layout.addLayout(buttons)

    def _choose(self, value: object) -> None:
        self.answer = value
        self.accept()

    def ask(self) -> object:
        self.exec()
        return self.answer


class UnlockBox(ChoiceBox):
    def __init__(self, parent, name: str):
        super().__init__(parent, f"Unlock {name}",
                         f"Unlock {name}?\n\nThe app will still ask before every change.",
                         [("For 10 minutes", 10), ("Until I lock it again", "until")])


def ask_about_countdowns(parent, name: str, text: str) -> str | None:
    return ChoiceBox(parent, f"Lock {name}", text,
                     [("Cancel countdown first", "cancel countdown"), ("Lock anyway", "lock anyway")]).ask()


def ask_name(parent, title: str, label: str) -> str:
    text, ok = QInputDialog.getText(parent, title, label)
    return text.strip()[:40] if ok else ""


def heading(text: str) -> QLabel:
    label = common.ScaledLabel(text, 10)
    label.setContentsMargins(0, 14, 0, 2)
    return label


class Values(QWidget):
    """Names and values in two columns."""

    def __init__(self):
        super().__init__()
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(28)
        self._grid.setColumnStretch(1, 1)
        self._labels: dict[str, QLabel] = {}

    def show_values(self, values: dict[str, str]) -> None:
        if list(values) != list(self._labels):
            while item := self._grid.takeAt(0):
                item.widget().hide()
                item.widget().deleteLater()
            self._labels = {}
            for row, name in enumerate(values):
                self._labels[name] = QLabel()
                self._labels[name].setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self._grid.addWidget(common.Note(name), row, 0)
                self._grid.addWidget(self._labels[name], row, 1)
        for name, text in values.items():
            self._labels[name].setText(text)


class Looks(QWidget):
    def __init__(self, engine, device: str):
        super().__init__()
        self._engine, self._device = engine, device
        self.buttons: dict[str, QPushButton] = {}
        self._row = QHBoxLayout()
        self.save, self.remove = QPushButton("Save this look…"), QPushButton("Delete a look…")
        self.save.clicked.connect(self._save)
        self.remove.clicked.connect(self._remove)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 5, 0, 5)
        layout.addLayout(self._row)
        layout.addStretch()
        layout.addWidget(self.save)
        layout.addWidget(self.remove)

    def refresh(self, enabled: bool) -> None:
        names = list(self._engine.settings.device(self._device).looks)
        if names != list(self.buttons):
            for button in self.buttons.values():
                button.hide()
                button.deleteLater()
            self.buttons = {}
            for name in names:
                button = QPushButton(name)
                button.clicked.connect(lambda _=False, n=name: self._apply(n))
                self._row.addWidget(button)
                self.buttons[name] = button
        for button in self.buttons.values():
            common.enable(button, enabled)
        self.save.setEnabled(self._engine.view(self._device).online)  # only reads
        self.remove.setVisible(bool(names))

    def _apply(self, name: str) -> None:
        common.answer(self._engine, self._engine.apply_look(self._device, name, "window"), self.window())

    def _save(self) -> None:
        if name := ask_name(self.window(), "Save this look", "Name for how the light looks now:"):
            self._engine.save_look(self._device, name)

    def _remove(self) -> None:
        name = ChoiceBox(self.window(), "Delete a look", "Which look should be deleted from this app?",
                         [(n, n) for n in self.buttons]).ask()
        if name:
            self._engine.delete_look(self._device, name)


class PowerLinks(QWidget):
    """Which devices this one supplies with power."""

    def __init__(self, engine, device: str):
        super().__init__()
        self._engine, self._device = engine, device
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(common.Note("Tick what loses power when this is switched off. While one of them is "
                                     "locked, this app won't switch this device off."))
        self.boxes: dict[str, QCheckBox] = {}
        for other in engine.device_ids():
            if other != device:
                self.boxes[other] = QCheckBox(engine.name(other))
                layout.addWidget(self.boxes[other])
        self.not_sure = QCheckBox("Not sure (ask me while anything is locked)")
        layout.addWidget(self.not_sure)
        for box in (*self.boxes.values(), self.not_sure):
            box.clicked.connect(lambda _=False, b=box: self._clicked(b))
        self.refresh()

    def refresh(self) -> None:
        powers = self._engine.gate.powers(self._device)
        self.not_sure.setChecked(powers is None)
        for other, box in self.boxes.items():
            box.setChecked(powers is not None and other in powers)
            box.setText(self._engine.name(other))

    def _clicked(self, box: QCheckBox) -> None:
        gate = self._engine.gate
        before = gate.powers(self._device)
        ticked = {d for d, b in self.boxes.items() if b.isChecked()}
        after = None if box is self.not_sure and box.isChecked() else ticked
        removed = sorted(self._engine.name(d) for d in (before or set()) - (after or set())
                         if gate.level(d) is Level.LOCKED)
        if removed and not common.ask_person(
                self.window(), "Change what this powers",
                f"{', '.join(removed)} is locked. Without this link, the app can switch off "
                f"{self._engine.name(self._device)} even if that turns {', '.join(removed)} off.", "Remove link"):
            self.refresh()
            return
        gate.set_powers(self._device, after)
        self.refresh()


class DevicePage(QScrollArea):
    def __init__(self, engine, device: str):
        super().__init__()
        self._engine, self._device = engine, device
        self._lock_after_countdown = False
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(26, 20, 26, 26)
        self.body.setSpacing(6)
        self.setWidget(body)
        view = engine.view(device)
        self.kind = view.profile.kind

        self.title, self.status = common.big_label(16), common.Note()
        self.switch, self.power_button = common.Switch(), QPushButton()
        self.switch.asked.connect(self._switch)
        self.power_button.clicked.connect(lambda: self._switch(not self._engine.view(self._device).is_on))
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(self.title)
        names.addWidget(self.status)
        head = QHBoxLayout()
        head.addLayout(names, 1)
        head.addWidget(self.switch)
        head.addWidget(self.power_button)
        self.body.addLayout(head)
        self.lock_notice = common.Notice()
        self.body.addWidget(self.lock_notice)
        self.headline = common.big_label(26)
        self.headline_note = common.Note()
        self.body.addWidget(self.headline)
        self.body.addWidget(self.headline_note)
        self.costs = Costs(engine) if self.kind == "meter" else None
        if self.costs:
            self.body.addWidget(self.costs)

        self.editors: dict[str, controls.Editor] = {}
        self._make_editors(view)
        if self.editors:
            self.body.addWidget(controls.stack(list(self._main_editors)))
        self.looks = None
        if self.kind == "light":
            self.looks = Looks(engine, device)
            self.body.addWidget(heading("Looks"))
            self.body.addWidget(self.looks)
        if any(m in view.profile.metrics for m in ("power", "temperature")):
            self.body.addWidget(heading("History"))
            self.body.addWidget(HistoryChart(engine, device))
        if "power" in view.profile.metrics:
            self.body.addWidget(heading("Energy"))
            self.body.addWidget(EnergyTable(engine, device))

        self.body.addWidget(heading("Protection"))
        self.protection = self._make_protection()
        self.body.addWidget(self.protection)
        self.power_links = None
        if self.kind in POWER_SUPPLIERS:
            self.body.addWidget(heading("Powers these devices"))
            self.power_links = PowerLinks(engine, device)
            self.body.addWidget(self.power_links)
        self.app_settings = QVBoxLayout()
        self.body.addLayout(self.app_settings)
        if self._setting_editors:
            self.body.addWidget(heading("Settings on the device"))
            self.body.addWidget(controls.stack(self._setting_editors))
        self._details_heading, self.details = heading("Details"), Values()
        self._other_heading, self.other = heading("Other values"), Values()
        for widget in (self._details_heading, self.details, self._other_heading, self.other):
            self.body.addWidget(widget)
        self.body.addStretch()
        self.refresh()

    # Building --------------------------------------------------------------
    def _make_editors(self, view) -> None:
        engine, device, e = self._engine, self._device, self.editors
        if self.kind == "heater":
            e["target"] = controls.TargetEditor(engine, device)
            e["4"], e["19"] = controls.ChoiceEditor(engine, device, "4"), controls.ChoiceEditor(engine, device, "19")
        elif self.kind == "light":
            e["21"] = controls.ChoiceEditor(engine, device, "21")
            e["brightness"] = controls.BrightnessEditor(engine, device)
            e["23"] = controls.IntEditor(engine, device, "23", percent=True)
            e["hue"], e["strength"] = (controls.ColourEditor(engine, device, part) for part in (0, 1))
        if view.profile.countdown_dp and self.kind != "heater":
            e["countdown"] = controls.CountdownEditor(engine, device)
        self._main_editors = list(e.values())
        for dp in view.profile.dps.values():
            if dp.section == "settings" and dp.access is Access.EDIT:
                e[dp.id] = controls.editor_for(engine, device, dp.id)
        self._setting_editors = [w for w in e.values() if w not in self._main_editors]

    def _make_protection(self) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        self.level_text = QLabel()
        self.level_text.setWordWrap(True)
        self.unlock, self.lock = QPushButton("Unlock…"), QPushButton("Lock")
        self.set_normal, self.set_ask = QPushButton("Stop asking…"), QPushButton("Ask before every change")
        buttons = QHBoxLayout()
        for button, action in ((self.unlock, self._unlock), (self.lock, self._lock),
                               (self.set_ask, lambda: self._engine.gate.set_ask(self._device)),
                               (self.set_normal, self._set_normal)):
            button.clicked.connect(lambda _=False, a=action: a())
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addWidget(self.level_text)
        layout.addLayout(buttons)
        layout.addWidget(common.Note(ONLY_THIS_APP))
        return box

    # Protection ------------------------------------------------------------
    def _unlock(self) -> None:
        choice = UnlockBox(self.window(), self._engine.name(self._device)).ask()
        if choice is not None:
            self._engine.gate.unlock(self._device, 10 if choice == 10 else None)

    def _set_normal(self) -> None:
        name = self._engine.name(self._device)
        if common.ask_person(self.window(), name, f"Stop asking before changes to {name}?\n\n"
                             "A single click will then change it at once.", "Stop asking"):
            self._engine.gate.set_normal(self._device)

    def _lock(self) -> None:
        engine, name = self._engine, self._engine.name(self._device)
        running = engine.gate.running_countdowns(self._device)
        if running:
            choice = ask_about_countdowns(
                self.window(), name, f"A countdown is still running and could change {name} after it is locked: "
                f"{common.countdown_list(engine, running)}.")
            if choice is None:
                return
            if choice == "cancel countdown":
                self._lock_after_countdown = True
                QTimer.singleShot(15_000, self, self._countdown_still_running)
                for device, _ in running:
                    profile = engine.view(device).profile
                    asked = common.change(engine, device, {profile.countdown_dp: "cancel" if profile.kind == "heater" else 0},
                                  "window", "Stop the countdown", self.window())
                    if not asked:
                        self._lock_after_countdown = False
                self.refresh()
                return
        engine.gate.lock(self._device)

    def _countdown_still_running(self) -> None:
        if self._lock_after_countdown:
            self._lock_after_countdown = False
            self._engine.message.emit(f"The countdown could not be stopped, so {self._engine.name(self._device)} "
                                      "is not locked yet.")

    # Changing --------------------------------------------------------------
    def _switch(self, on: bool) -> None:
        dp = self._engine.view(self._device).profile.power_dp
        label = common.switch_label(on)
        if self.kind == "meter":
            label = "Restore power" if on else "Cut power"
        common.change(self._engine, self._device, {dp: on}, "window", label, self.window())
        self.refresh()

    # Showing ---------------------------------------------------------------
    def refresh(self) -> None:
        engine, device = self._engine, self._device
        view, gate = engine.view(device), engine.gate
        if self._lock_after_countdown and not gate.running_countdowns(device):
            self._lock_after_countdown = False
            gate.lock(device)
            return  # locking refreshes the page
        level, name, power = gate.level(device), engine.name(device), view.profile.power_dp
        locked = level is Level.LOCKED
        self.title.setText(name)
        self.status.setText(common.status_problem(engine, device) or "Connected over the home network")
        ready = view.online and not locked
        shown = None if view.is_unknown(power) or not view.online else view.is_on
        self.switch.setVisible(power is not None and self.kind != "meter")
        self.switch.setAccessibleName(name)
        self.switch.show_state(shown, ready, view.is_working(power))
        self.power_button.setVisible(self.kind == "meter")
        self.power_button.setText("Restore power…" if view.is_on is False else "Cut power…")
        common.enable(self.power_button, ready and shown is not None and not view.is_working(power))
        self.lock_notice.show_text(f"{name} is locked, so this app can't change it. "
                                   "You can unlock it under Protection." if locked else "")
        self._show_headline(view)
        if self.costs:
            self.costs.refresh()
        for editor in self.editors.values():
            editor.refresh(ready)
            editor.mark()
        self._show_light_controls(view)
        if self.looks:
            self.looks.refresh(ready and view.is_on is True)
        if self.power_links:
            self.power_links.refresh()
        self._show_level(level, name)
        self._show_values(view)

    def _show_headline(self, view) -> None:
        text, note = "", ""
        if view.online or view.state:
            if self.kind == "heater":
                text, note = view.text("15" if common.in_fahrenheit(view) else "3"), "Room temperature"
            elif self.kind == "meter":
                text = view.text("19")
                note = f"{view.text('20')}   ·   {view.text('18')}   ·   {view.text(view.metric_dp('energy_total'))} in total"
            elif self.kind == "plug":
                text, note = view.text("22"), f"{view.text('23')}   ·   {view.text('21')}"
        if text and not view.online:
            note += "   ·   last known"
        self.headline.setText(text)
        self.headline.setVisible(bool(text))
        self.headline_note.setText(note)
        self.headline_note.setVisible(bool(note))

    def _show_light_controls(self, view) -> None:
        if self.kind == "light":
            mode = view.value("21")
            common.show(self.editors["23"], mode == "white")
            common.show(self.editors["brightness"], mode in ("white", "colour"))
            for part in ("hue", "strength"):
                common.show(self.editors[part], mode == "colour")
            common.show(self.editors["53"], "53" in view.state)

    def _show_level(self, level: Level, name: str) -> None:
        ends = self._engine.gate.unlock_ends(self._device)
        text = {Level.LOCKED: "Locked. The app reads the device but never changes it.",
                Level.ASK: "Ask first. Every change needs your confirmation.",
                Level.NORMAL: "Normal. Changes happen at once."}[level]
        if ends:
            text = f"Unlocked for now. Every change needs your confirmation. It locks again at {common.clock_text(ends)}."
        self.level_text.setText(text)
        common.show(self.unlock, level is Level.LOCKED)
        common.show(self.lock, level is not Level.LOCKED)
        self.lock.setEnabled(not self._lock_after_countdown)
        self.lock.setText("Stopping the countdown…" if self._lock_after_countdown else "Lock")
        common.show(self.set_normal, level is Level.ASK and not ends)
        common.show(self.set_ask, level is Level.NORMAL)

    def _show_values(self, view) -> None:
        details, other = {}, {}
        for dp_id in sorted(view.state, key=lambda d: (len(d), d)):
            dp = view.profile.dp(dp_id)
            if dp.access is Access.OTHER:
                other[dp.name] = str(view.state[dp_id])
            elif dp.access is Access.READ and dp.section == "detail":
                details[dp.name] = format_value(dp, view.state[dp_id])
        for title, box, values in ((self._details_heading, self.details, details),
                                   (self._other_heading, self.other, other)):
            title.setVisible(bool(values))
            box.setVisible(bool(values))
            box.show_values(values)
