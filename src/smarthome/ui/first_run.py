"""The first start: what was found, what powers what, and where the keys go."""

from __future__ import annotations

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..gate import POWER_SUPPLIERS
from ..keys import DeviceInfo, KeyVault, import_wizard_files, wizard_files
from ..profiles import profile_for
from ..store import Level, Store, starting_protection
from . import common
from .device_page import ONLY_THIS_APP, heading

LEVEL_TEXT = {Level.LOCKED: "Locked: this app can't change it",
              Level.ASK: "Ask first: every change needs your confirmation",
              Level.NORMAL: "Normal: changes happen at once"}


def load_devices(store: Store, vault: KeyVault) -> tuple[list[DeviceInfo], str | None]:
    """The saved devices, or those the TinyTuya wizard left behind."""
    devices = vault.load()
    return (devices, vault.region) if devices else import_wizard_files(store.folder)


class LinkQuestion(QWidget):
    def __init__(self, name: str, others: dict[str, str], suggested: set[str]):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.addWidget(QLabel(f"What loses power when <b>{name}</b> is switched off?"))
        self.boxes = {d: QCheckBox(n) for d, n in others.items()}
        self.not_sure = QCheckBox("Not sure")
        for device, box in self.boxes.items():
            box.setChecked(device in suggested)
            box.clicked.connect(lambda: self.not_sure.setChecked(False))
            layout.addWidget(box)
        self.not_sure.setChecked(not suggested)
        self.not_sure.clicked.connect(self._not_sure)
        layout.addWidget(self.not_sure)

    def _not_sure(self, on: bool) -> None:
        if on:
            for box in self.boxes.values():
                box.setChecked(False)

    def powers(self) -> set[str] | None:
        return None if self.not_sure.isChecked() else {d for d, b in self.boxes.items() if b.isChecked()}


class FirstRun(QDialog):
    def __init__(self, store: Store, vault: KeyVault, devices: list[DeviceInfo], region: str | None):
        super().__init__()
        self._store, self.vault, self._devices, self._region = store, vault, devices, region
        self.setWindowTitle("Set up Smart Home")
        self.setWindowIcon(QIcon(common.app_pixmap()))
        self.resize(common.px(620), 720)
        supported = [d for d in devices if d.supported]
        kinds = {d.id: profile_for(d.product_id).kind for d in supported}
        self._protection = starting_protection(kinds)
        self.links: dict[str, LinkQuestion] = {}

        body = QWidget()
        form = QVBoxLayout(body)
        form.setContentsMargins(24, 20, 24, 20)
        form.setSpacing(6)
        title = common.big_label(16)
        title.setText("Set up Smart Home")
        form.addWidget(title)
        if supported:
            form.addWidget(common.Note("These devices were found. The app only reads them until you change something."))
            form.addWidget(heading("Protection"))
            for d in supported:
                form.addWidget(QLabel(f"<b>{d.name}</b>   {LEVEL_TEXT[self._protection[d.id].level]}"))
            form.addWidget(common.Note(f"You can change this on each device's page. {ONLY_THIS_APP}"))
            for d in devices:
                if not d.supported:
                    form.addWidget(common.Note(f"{d.name} can't be reached over the home network, so it is not shown."))
            form.addWidget(heading("What powers what"))
            form.addWidget(common.Note(
                "This keeps a locked device from losing power by accident. If you are not sure, the app asks before "
                "switching while anything is locked."))
            names = {d.id: d.name for d in supported}
            lights = {d for d, k in kinds.items() if k == "light"}
            for d in supported:
                if kinds[d.id] in POWER_SUPPLIERS:
                    suggested = lights if kinds[d.id] == "switch" else set()
                    self.links[d.id] = LinkQuestion(d.name, {k: n for k, n in names.items() if k != d.id}, suggested)
                    form.addWidget(self.links[d.id])
                    if suggested:
                        form.addWidget(common.Note("Suggested, because a switch like this often powers a lamp. "
                                                   "Please check."))
        else:
            form.addWidget(common.Note(
                "No devices were found yet. Finish the setup, then open Settings and choose “Refresh device keys” "
                "to get them from your Tuya project."))
        form.addWidget(heading("Starting"))
        self.start_with_windows = QCheckBox("Start with Windows")
        form.addWidget(self.start_with_windows)

        self._plain_files = wizard_files(store.folder)
        self.delete_files = QCheckBox("Permanently delete the unencrypted files after setup")
        if self._plain_files:
            form.addWidget(heading("Device keys"))
            form.addWidget(common.Note(
                "The app keeps the keys encrypted for your Windows account. The TinyTuya wizard left them unencrypted "
                f"in {store.folder}: {', '.join(p.name for p in self._plain_files)}."))
            form.addWidget(self.delete_files)
        form.addStretch()

        self.problem = common.Notice("#d13438")
        finish, cancel = QPushButton("Finish"), QPushButton("Cancel")
        finish.setDefault(True)
        finish.clicked.connect(self.finish)
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(24, 10, 24, 16)
        buttons.addWidget(self.problem, 1)
        buttons.addStretch()
        buttons.addWidget(finish)
        buttons.addWidget(cancel)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(body)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scroll, 1)
        layout.addWidget(common.line())
        layout.addLayout(buttons)

    def finish(self) -> None:
        for device, question in self.links.items():
            self._protection[device].powers = question.powers()
        try:
            if self._devices:
                self.vault.save(self._devices, self._region)
            self._store.settings.start_with_windows = self.start_with_windows.isChecked()
            self._store.save_settings()
            self._store.save_protection(self._protection)
            self._store.finish_setup()
        except OSError as error:
            self.problem.show_text(f"The setup could not be saved: {error.strerror or error}")
            return
        # only after the keys can be read back from the encrypted file
        if self.delete_files.isChecked() and KeyVault(self._store.folder).load() == self._devices:
            left = []
            for path in self._plain_files:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    left.append(path.name)
            if left:
                self._store.warn(f"These unencrypted files could not be deleted: {', '.join(left)} in "
                                 f"{self._store.folder}. Please delete them yourself.")
        self.accept()
