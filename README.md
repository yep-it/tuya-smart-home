# Tuya Smart Home for Windows

A small Windows tray app that shows and controls Tuya / Smart Life devices **directly over your home network**. It keeps working without the internet, and any device can be **locked** so that the app never changes it by accident.

![Energy meter page with today's and this month's cost and a power graph](docs/images/meter-dark.png)

## What it does

- **Tray panel:** current power, room temperature, energy cost and a switch for each device.
- **A page for each device:** controls, details, settings and graphs.
- **Protection for each device:** Locked, Ask first or Normal, plus "Lock everything" in one click.
- **Energy:** use and cost per day and month, with high-power alerts.
- **Extras:** hotkeys, saved light looks, heater reminder and temperature limit, quiet hours, an activity log, export to CSV and adjustable text size.
- **Optional history from Tuya's cloud,** to fill the graphs for the time when the PC was off.

| Tray panel | A locked light |
|---|---|
| ![Tray panel](docs/images/tray-dark.png) | ![Page of a locked light with disabled controls](docs/images/lamp-light.png) |

![Heater page with target temperature, power level and temperature graph](docs/images/heater-dark.png)

*The screenshots show pretend devices and invented readings.*

## Supported devices

The app has controls for these models, which it was made for:

| Device | Controls |
|---|---|
| Heater JH-07R | On/off, target temperature, power level, timer |
| ATORCH GR2PWS/L energy meter | Readings, main switch, countdown, screen settings |
| Tuya smart plug with power metering | On/off, countdown, readings |
| Ceiling light (IR-CBU) | On/off, brightness, white tone, colour, countdown, looks |
| Mini switch K601 | On/off, countdown, wall switch type |

Tuya devices differ even when they look the same. **A model the app doesn't know is shown read-only, with its raw values.** To add one, describe its values in [`src/smarthome/profiles.py`](src/smarthome/profiles.py).

Devices behind a hub and battery-powered sensors can't be reached this way.

## Getting started

You need Windows 11, [Python 3.13](https://www.python.org/downloads/) or newer, and devices that are already set up in the Tuya Smart or Smart Life phone app.

**1. Install**

```powershell
git clone https://github.com/yep-it/tuya-smart-home.git
cd tuya-smart-home
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
```

**2. Get your device keys**

Each Tuya device has a secret local key. You get them once, with a free Tuya developer account. [TinyTuya's guide](https://github.com/jasonacox/tinytuya#setup-wizard---getting-local-keys) explains how to create the cloud project and link your phone app. Then run its wizard in the app's data folder:

```powershell
$tool = "$PWD\.venv\Scripts\python.exe"
mkdir "$env:LOCALAPPDATA\smart-home" -Force
cd "$env:LOCALAPPDATA\smart-home"
& $tool -m tinytuya wizard -no-poll
```

The wizard prints your keys and saves them in plain text. Don't share its output. The app stores the keys encrypted and offers to delete the plain files.

**3. Start the app,** from the project folder again

```powershell
.venv\Scripts\python -m smarthome.app
```

Or build a program that runs without Python, in `dist\<version>\Smart Home\Smart Home.exe`:

```powershell
.venv\Scripts\python packaging\build.py
```

The first start shows what was found and asks which switch powers which device. Lights start **Locked** and energy meters **Ask first**.

## How the protection works

- Every change passes through one gate, which checks the level again at the moment of sending. For a locked device, the app only reads.
- If you tell the app that a switch powers a locked light, it won't switch that off either.
- Unlocking needs a confirmation and can end by itself after 10 minutes.
- If the protection settings are lost or damaged, everything is locked.
- Changes are sent once. They are never repeated or sent later.

**This covers only this app.** The Tuya phone app, its automations, remote controls and wall switches can still change a device.

## Privacy

- No telemetry, and no network port is opened.
- Device keys, and the Tuya Access ID and Secret if you turn on history from Tuya, are encrypted for your Windows account.
- The internet is used only for "Refresh device keys" and the optional history from Tuya.
- Your data is in `%LOCALAPPDATA%\smart-home`. Never publish the files from that folder.

## Safety

Some of these devices switch heaters or the power of a whole circuit. Don't rely on this app for safety, don't leave a heater running unattended, and follow the manufacturer's instructions. The software comes without any warranty.

## Development

```powershell
.venv\Scripts\python -m pytest
```

The tests use pretend devices and block access to the network. `packaging\screenshots.py` makes the pictures above.

## Licence

[MIT](LICENSE). See also the [third-party notices](THIRD_PARTY_NOTICES.md).

This project is not affiliated with or endorsed by Tuya, ATORCH or any other manufacturer. Product names belong to their owners.
