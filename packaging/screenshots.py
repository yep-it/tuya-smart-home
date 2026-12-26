"""Makes the README's pictures with pretend devices and invented numbers. It never contacts a real device."""

import math
import random
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor, QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fakes import Clock, make_engine  # noqa: E402
from smarthome.ui import common  # noqa: E402
from smarthome.ui.settings_page import DeviceSettings  # noqa: E402
from smarthome.ui.tray import TrayPanel  # noqa: E402
from smarthome.ui.window import MainWindow  # noqa: E402

random.seed(4)
app = QApplication([])
out = ROOT / "docs" / "images"
clock = Clock()
clock.wall_time = datetime(2030, 3, 15, 18, 40).timestamp()
now = int(clock.wall())


def demo_home():
    engine = make_engine(Path(tempfile.mkdtemp()), clock, powers={"sw": {"lamp"}})
    s = engine.settings
    s.price, s.price_source, s.currency, s.price_corrected = 0.3, "manual", "EUR", True
    engine.history.set_price(0.3, now - 20 * 86400)
    total = 0.0
    for minute in range(15 * 1440, 0, -1):
        at = now - minute * 60
        t = datetime.fromtimestamp(at)
        watts = 160 + 40 * math.sin(minute / 37) + random.random() * 25
        watts += 1000 if t.hour in (6, 7, 18, 19, 20, 21) and minute % 50 < 30 else 0
        watts += 1900 if t.hour in (7, 13) and t.minute < 6 else 0
        total += watts / 60_000
        engine.history.add("meter", "energy_total", total, at)
        if minute < 2 * 1440:
            engine.history.add("meter", "power", watts, at)
            engine.history.add("heater", "temperature", round(19.6 + 1.6 * math.sin(minute / 230)), at)
    links = engine.links
    links["meter"].connect(clock, d1=True, d9=0, d18=5120, d19=117840, d20=23010, d123=round(total * 1000),
                           d108=6, d109=2, d107="english", d132="off", d133=5000, d134=98, d135=33)
    links["heater"].connect(clock, d1=True, d2=21, d3=20, d4="500w", d13="c", d19="2h", d20=85)
    links["heater"].report(d4="1000w")
    links["lamp"].connect(clock, d20=True, d21="colour", d22=600, d23=400, d24="001e02bc0320", d26=0, d34=False)
    links["plug"].connect(clock, d1=True, d9=0, d21=190, d22=420, d23=2301, d29=0)
    links["sw"].connect(clock, d1=True, d9=0, d47="flip")
    engine.save_look("lamp", "Evening")
    return engine


def settle():
    for _ in range(4):
        app.processEvents()


def hidden(widget):
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    palette = widget.palette()
    widget.setPalette(palette)
    widget.show()


accent = QColor("#1a7fd4")  # Windows' default look instead of this PC's own colour
for scheme, name in ((Qt.ColorScheme.Dark, "dark"), (Qt.ColorScheme.Light, "light")):
    app.styleHints().setColorScheme(scheme)
    if hasattr(app.styleHints(), "setAccentColor"):
        app.styleHints().setAccentColor(accent)
    palette = app.palette()
    for role in (QPalette.ColorRole.Highlight, QPalette.ColorRole.Accent):
        palette.setColor(role, accent)
    app.setPalette(palette)
    common.set_text_size(110)
    engine = demo_home()
    window = MainWindow(engine, extras=lambda d: DeviceSettings(engine, d, lambda *_: ""))
    panel = TrayPanel(engine)
    hidden(window), hidden(panel)
    pages = {"dark": {"meter": 830, "heater": 800}, "light": {"lamp": 640}}[name]
    for device, height in pages.items():
        window.resize(1060, height)
        window.show_device(device)
        settle()
        window.grab().save(str(out / f"{device}-{name}.png"))
    if name == "dark":
        settle()
        panel.grab().save(str(out / f"tray-{name}.png"))
    window.hide(), panel.hide()
    engine.stop()
