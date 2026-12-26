"""Tuya's cloud: device keys and logs. The only part of the app that uses the internet."""

from __future__ import annotations

import tinytuya

from .keys import CloudAccess, DeviceInfo, devices_from_tuya

REGIONS = {"eu": "Central Europe", "eu-w": "Western Europe", "us": "Western America", "us-e": "Eastern America",
           "in": "India", "cn": "China", "sg": "Singapore"}
EXPIRED = ("Your free Tuya cloud trial has expired. Sign in to iot.tuya.com, open Cloud → Project Management, "
           "choose Upgrade IoT Core Plan or IoT Core, and use “Extend trial period”. It is free and usually approved "
           "quickly. Then try again. Your devices keep working in the meantime.")


class CloudError(Exception):
    """Shown to the person; never contains the ID or Secret."""


class TooFrequent(CloudError):
    """Tuya limits how often one device's log can be read."""


def _expired(reply: object) -> bool:
    return isinstance(reply, dict) and (
        reply.get("code") == 28841002 or "expired" in str(reply.get("msg", "")).lower())


class LogReader:
    """Reads device logs. It can't change anything."""

    PAGE = 100

    def __init__(self, cloud):
        self._cloud = cloud

    def page(self, device: str, codes: str, start: float, end: float,
             key: str | None = None) -> tuple[list[tuple[float, str, object]], str | None]:
        """Up to 100 rows (time, name, value), newest first, and the key of the next page."""
        query = {"start_time": int(start * 1000), "end_time": int(end * 1000), "type": "7", "size": self.PAGE,
                 "query_type": 1, "codes": codes}
        if key:
            query["start_row_key"] = key
        try:
            reply = self._cloud.cloudrequest(f"/v1.0/devices/{device}/logs", query=query)
        except Exception:
            reply = None
        if _expired(reply):
            raise CloudError(EXPIRED)
        if not isinstance(reply, dict) or "success" not in reply:
            raise CloudError("Tuya could not be reached. The app will try again later.")
        if reply.get("code") == 40000309:
            raise TooFrequent("Tuya asked the app to slow down. It will continue later.")
        if not reply["success"]:
            raise CloudError(f"Tuya refused the request (code {reply.get('code')}). The app will try again later.")
        result = reply.get("result") or {}
        rows = [(r["event_time"] / 1000, r.get("code"), r.get("value")) for r in result.get("logs") or []]
        return rows, (result.get("next_row_key") or None) if result.get("has_next") and rows else None


def connect(access: CloudAccess) -> LogReader:
    try:
        cloud = tinytuya.Cloud(apiRegion=access.region, apiKey=access.id, apiSecret=access.secret)
    except Exception:
        raise CloudError("Tuya could not be reached. The app will try again later.") from None
    if "28841002" in str(cloud.error):
        raise CloudError(EXPIRED)
    if cloud.error:
        raise CloudError("Tuya did not accept this. Check the Access ID, the Access Secret and the region.")
    return LogReader(cloud)


def fetch_devices(access_id: str, secret: str, region: str) -> list[DeviceInfo]:
    try:
        cloud = tinytuya.Cloud(apiRegion=region, apiKey=access_id, apiSecret=secret)
    except Exception:
        raise CloudError("Tuya could not be reached. Check your internet connection.") from None
    try:
        items = cloud.getdevices()
    except Exception:
        items = None
    devices = devices_from_tuya(items) if isinstance(items, list) else []
    if devices:
        return devices
    try:
        reply = cloud.cloudrequest("/v1.0/iot-01/associated-users/devices")
    except Exception:
        reply = None
    if _expired(reply):
        raise CloudError(EXPIRED)
    if isinstance(items, list):
        raise CloudError("Tuya answered, but your project has no devices. Check the region, and that your phone "
                         "app account is linked to the project.")
    raise CloudError("Tuya did not accept this. Check the Access ID, the Access Secret and the region.")
