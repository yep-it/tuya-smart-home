"""Builds dist/<version>/Smart Home/Smart Home.exe. Run with the project's own Python."""

import sys
import tomllib
from pathlib import Path

import PyInstaller.__main__
from PySide6.QtGui import QGuiApplication

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from smarthome.ui.common import app_pixmap  # noqa: E402

VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
# another folder can be given, to prepare a build while the app is running
OUTPUT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "dist" / VERSION
app = QGuiApplication([])
icon = ROOT / "build" / "smart-home.ico"
icon.parent.mkdir(exist_ok=True)
if not app_pixmap(size=256).save(str(icon), "ICO"):
    sys.exit("the icon could not be written")
start = ROOT / "build" / "start.py"
start.write_text("import sys\nfrom smarthome.app import main\nsys.exit(main())\n")
PyInstaller.__main__.run([
    str(start), "--name", "Smart Home", "--windowed", "--noconfirm", "--clean", "--icon", str(icon),
    "--paths", str(ROOT / "src"), "--distpath", str(OUTPUT), "--workpath", str(ROOT / "build"),
    "--specpath", str(ROOT / "build"), "--exclude-module", "pytest", "--exclude-module", "tkinter",
    "--log-level", "WARN",
])
