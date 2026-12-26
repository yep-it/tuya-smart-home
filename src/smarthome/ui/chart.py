"""One device's readings over time."""

from __future__ import annotations

import time
from datetime import date, timedelta

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QButtonGroup, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..history import day_bounds
from . import common
from .controls import Combo

RANGES = {"Hour": 3600, "Day": 86400, "Week": 7 * 86400, "Month": 30 * 86400}
METRICS = {"power": ("Power", "W", 0), "voltage": ("Voltage", "V", 0), "temperature": ("Room temperature", "°C", 1)}


class HistoryChart(QWidget):
    def __init__(self, engine, device: str):
        super().__init__()
        self._engine, self._device = engine, device
        self._metrics = [m for m in METRICS if m in engine.view(device).profile.metrics]
        self._points: list[tuple[int, float | None]] = []
        self.choice = Combo()
        for m in self._metrics:
            self.choice.addItem(f"{METRICS[m][0]} ({METRICS[m][1]})", m)
        self.choice.currentIndexChanged.connect(lambda _: self.reload())
        self.title = QLabel(self.choice.itemText(0))
        self.ranges = QButtonGroup(self)
        bar = QHBoxLayout()
        bar.addWidget(self.choice if len(self._metrics) > 1 else self.title)
        bar.addStretch()
        for name in RANGES:
            button = QPushButton(name)
            button.setCheckable(True)
            button.setChecked(name == "Day")
            self.ranges.addButton(button)
            bar.addWidget(button)
        self.ranges.buttonClicked.connect(lambda _: self.reload())

        self.plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()})
        self.plot.setFixedHeight(common.px(230 if engine.view(device).profile.kind == "meter" else 180))
        self.plot.setMenuEnabled(False)
        self.plot.setMouseEnabled(False, False)
        self.plot.hideButtons()
        self.plot.wheelEvent = lambda event: event.ignore()
        self._line = self.plot.plot([], [], connect="finite")
        self._cross = pg.InfiniteLine(angle=90, movable=False)
        self._dot = pg.ScatterPlotItem(size=9)
        self._tip = pg.TextItem(anchor=(0, 1))
        for item in (self._cross, self._dot, self._tip):
            self.plot.addItem(item, ignoreBounds=True)
            item.hide()
        self.plot.scene().sigMouseMoved.connect(self._hover)
        self.empty = common.Note("No history yet. It is recorded while the app is running.")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(bar)
        layout.addWidget(self.plot)
        layout.addWidget(self.empty)
        self._timer = QTimer(self, interval=30_000, timeout=self.reload)
        engine.history_changed.connect(self._history_changed)  # a method: it is disconnected with the widget
        self._colours()

    def _colours(self) -> None:
        dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        line, text = ("#338ced" if dark else "#257de0"), common.muted(self.palette())
        self.plot.setBackground(self.palette().color(QPalette.ColorRole.Window))
        self._line.setPen(pg.mkPen(line, width=2))
        self._dot.setBrush(pg.mkBrush(line))
        self._dot.setPen(pg.mkPen(self.palette().color(QPalette.ColorRole.Window), width=2))
        self._cross.setPen(pg.mkPen(text, width=1))
        self._tip.setColor(self.palette().color(QPalette.ColorRole.WindowText))
        self._tip.fill = pg.mkBrush(self.palette().color(QPalette.ColorRole.Base))
        for side in ("left", "bottom"):
            axis = self.plot.getAxis(side)
            axis.setPen(pg.mkPen((128, 128, 128, 60)))
            axis.setTextPen(pg.mkPen(text))
            axis.setTickFont(QApplication.font())
        self._tip.setFont(QApplication.font())
        self.plot.showGrid(y=True, alpha=0.12)

    def changeEvent(self, event) -> None:
        if event.type() == event.Type.PaletteChange and hasattr(self, "_tip"):
            self._colours()
        super().changeEvent(event)

    def _history_changed(self) -> None:
        if self.isVisible():
            self.reload()

    def showEvent(self, event) -> None:
        self.reload()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def reload(self) -> None:
        metric = self.choice.currentData()
        end = self._engine._wall()
        start = end - RANGES[self.ranges.checkedButton().text()]
        self._points = self._engine.history.series(self._device, metric, start, end, points=600)
        known = [v for _, v in self._points if v is not None]
        self._line.setData(np.array([t for t, _ in self._points], dtype=float),
                           np.array([np.nan if v is None else v for _, v in self._points], dtype=float),
                           connect="finite")
        self.plot.setXRange(start, end, padding=0)
        if known:
            low, high = min(known), max(known)
            margin = max((high - low) * 0.12, 1)
            # power is an amount, so its axis starts at zero; the others are levels
            self.plot.setYRange(0 if metric == "power" else low - margin, high + margin, padding=0)
        self.plot.setVisible(bool(known))
        self.empty.setVisible(not known)

    def _hover(self, position) -> None:
        inside = self.plot.sceneBoundingRect().contains(position)
        x = self.plot.plotItem.vb.mapSceneToView(position).x() if inside else 0
        known = [(t, v) for t, v in self._points if v is not None]
        for item in (self._cross, self._dot, self._tip):
            item.setVisible(inside and bool(known))
        if not inside or not known:
            return
        at, value = min(known, key=lambda p: abs(p[0] - x))
        _, unit, decimals = METRICS[self.choice.currentData()]
        self._cross.setPos(at)
        self._dot.setData([at], [value])
        left, right = self.plot.plotItem.vb.viewRange()[0]
        self._tip.setAnchor((1 if at > (left + right) / 2 else 0, 1))
        self._tip.setText(f" {time.strftime('%d %b %H:%M', time.localtime(at))}   {value:,.{decimals}f} {unit} ")
        self._tip.setPos(at, value)


class Costs(QWidget):
    """Today and this month, side by side."""

    def __init__(self, engine):
        super().__init__()
        self._engine = engine
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(common.px(40))
        self._parts = {}
        for name in ("Today", "This month"):
            box, value, note = QVBoxLayout(), common.big_label(15), common.Note()
            note.setWordWrap(False)
            box.setSpacing(0)
            for widget in (common.Note(name), value, note):
                box.addWidget(widget)
            layout.addLayout(box)
            self._parts[name] = value, note
        layout.addStretch()

    def refresh(self) -> None:
        known = dict(common.meter_usage(self._engine))
        self.setVisible(bool(known))
        for name, (value, note) in self._parts.items():
            usage = known.get(name)
            value.setText(common.usage_text(self._engine, usage) if usage else "–")
            parts = [f"{usage.kwh:,.2f} kWh" if usage.cost is not None else "Set a price to see the cost",
                     f"since {common.clock_text(usage.since)}" if usage.since else ""] if usage else []
            note.setText(", ".join(p for p in parts if p))


class EnergyTable(QWidget):
    """Energy and cost for the last seven days."""

    def __init__(self, engine, device: str):
        super().__init__()
        self._engine, self._device = engine, device
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(28)
        self._timer = QTimer(self, interval=60_000, timeout=self.reload)
        engine.history_changed.connect(self._history_changed)  # a method: it is disconnected with the widget

    def _history_changed(self) -> None:
        if self.isVisible():
            self.reload()

    def showEvent(self, event) -> None:
        self.reload()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def rows(self) -> list[tuple[str, str, str]]:
        history, settings = self._engine.history, self._engine.settings
        today = date.fromtimestamp(self._engine._wall())
        rows = []
        for day, energy in reversed(history.daily(self._device, today - timedelta(days=6), 7)):
            if energy is None:
                continue
            cost = history.cost(self._device, *day_bounds(day))
            away = sum(kwh for _, _, kwh in energy.gaps)
            name = {0: "Today", 1: "Yesterday"}.get((today - day).days) or f"{day:%a} {day.day} {day:%b}"
            used = f"{'about ' if energy.estimated else ''}{energy.kwh:,.2f} kWh"
            if away >= 0.005:
                used += f" (incl. {away:,.2f} while this app was off)"
            rows.append((name, used, "" if cost is None else common.money(cost, settings.currency)))
        return rows

    def reload(self) -> None:
        while item := self._grid.takeAt(0):
            item.widget().hide()
            item.widget().deleteLater()
        rows = self.rows()
        if not rows:
            self._grid.addWidget(common.Note("Energy per day appears here after the app has run for a while."), 0, 0)
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                self._grid.addWidget(QLabel(text) if c else common.Note(text), r, c)
        self._grid.setColumnStretch(3, 1)
