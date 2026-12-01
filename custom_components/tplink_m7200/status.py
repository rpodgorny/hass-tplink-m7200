"""Decode the modem's status payload into readings and device identity.

Everything that knows what the `status` reply looks like lives here: which
nested field each sensor reads, the firmware's enum tables, the sentinels it
uses for "not measured", and its unit scaling. No Home Assistant imports, so the
test suite can load this module and feed it payloads directly.

Field names verified against M7200 HW v4.0 / FW 4.0.5.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

_LOGGER = logging.getLogger(__name__)


def _num(v: Any) -> int:
    return int(float(v))  # counters/speeds arrive as float-strings


# Firmware enums (from the M7200 web UI login.min.js).
_NETWORK_TYPE = {
    0: "No service", 1: "2G (GSM)", 2: "3G (WCDMA)", 3: "4G (LTE)",
    4: "TD-SCDMA", 5: "CDMA 1x", 6: "CDMA EVDO", 7: "4G+ (LTE+)",
}
_CONNECT_STATUS = {
    0: "Disabled", 1: "Disconnected", 2: "Connecting", 3: "Disconnecting", 4: "Connected",
}
_YESNO = {0: "No", 1: "Yes"}


def _mapper(table: dict[int, str]) -> Callable[[Any], str]:
    return lambda v: table.get(int(v), f"unknown ({v})")


# The firmware reports "no IPv6 assigned" using the IPv4 sentinel 0.0.0.0.
_NO_IP6 = {"", "0.0.0.0", "::", "0:0:0:0:0:0:0:0"}


def _ip6(v: Any) -> str | None:
    s = str(v).strip()
    return None if s in _NO_IP6 else s


def _rssi(v: Any) -> int | None:
    """0 is the firmware's "not measured" marker — 0 dBm is 1 mW at the
    antenna, which no modem reports. Seen interleaved between valid readings."""
    n = int(float(v))
    return None if n == 0 else n


def _snr(v: Any) -> float:
    """Decidecibels. Always even across 3781 observed samples, i.e. 0.2 dB
    quantisation, spanning -58..256 raw = -5.8..25.6 dB — the LTE SINR range.
    Correlates +0.49 with RSRQ and +0.46 with RSRP."""
    return int(float(v)) / 10


# Sensor key -> (path into the payload, decoder or None for "as is").
# Order is the order entities are created in.
_FIELDS: dict[str, tuple[tuple[str, ...], Callable[[Any], Any] | None]] = {
    "signal": (("wan", "signalStrength"), _num),
    "network_type": (("wan", "networkType"), _mapper(_NETWORK_TYPE)),
    "connect_status": (("wan", "connectStatus"), _mapper(_CONNECT_STATUS)),
    "roaming": (("wan", "roaming"), _mapper(_YESNO)),
    "operator": (("wan", "operatorName"), None),
    "wan_ip": (("wan", "ipv4"), None),
    "wan_ipv6": (("wan", "ipv6"), _ip6),
    "total_data": (("wan", "totalStatistics"), _num),
    "today_data": (("wan", "dailyStatistics"), _num),
    "rx_speed": (("wan", "rxSpeed"), _num),
    "tx_speed": (("wan", "txSpeed"), _num),
    "connected_devices": (("connectedDevices", "number"), _num),
    "unread_sms": (("message", "unreadMessages"), _num),
    "battery": (("battery", "voltage"), None),
    "rssi": (("wan", "rssi"), _rssi),
    "rsrp": (("wan", "rsrp"), None),
    "rsrq": (("wan", "rsrq"), None),
    "snr": (("wan", "snr"), _snr),
    "band": (("wan", "band"), None),
}

KEYS: tuple[str, ...] = tuple(_FIELDS)


@dataclass(frozen=True)
class Identity:
    """What the modem says about itself, from the payload's `deviceInfo`."""

    model: str | None = None
    firmware: str | None = None
    hardware: str | None = None
    imei: str | None = None
    mac: str | None = None


@dataclass(frozen=True)
class Snapshot:
    """One poll's decoded state, with the payload it came from."""

    raw: dict[str, Any]
    readings: dict[str, Any]
    identity: Identity


def _lookup(raw: Any, path: tuple[str, ...]) -> Any:
    node = raw
    for k in path:
        if not isinstance(node, dict):
            return None
        node = node.get(k)
    return node


def _decode_readings(raw: dict[str, Any]) -> dict[str, Any]:
    readings: dict[str, Any] = {}
    for key, (path, convert) in _FIELDS.items():
        value = _lookup(raw, path)
        if value is None or convert is None:
            readings[key] = value
            continue
        try:
            readings[key] = convert(value)
        except (ValueError, TypeError) as err:
            # One odd field must not blank the rest; debug-level so a firmware
            # that changes a format shows up without flooding normal logs.
            _LOGGER.debug("cannot decode %s=%r: %s", key, value, err)
            readings[key] = None
    return readings


def _decode_identity(raw: dict[str, Any]) -> Identity:
    info = raw.get("deviceInfo")
    if not isinstance(info, dict):
        return Identity()
    return Identity(
        model=info.get("model"),
        firmware=info.get("firmwareVer"),
        hardware=info.get("hardwareVer"),
        imei=info.get("imei"),
        mac=info.get("mac") or None,
    )


def decode(raw: dict[str, Any]) -> Snapshot:
    """Decode a status payload. Never raises on odd content: a field that is
    missing, a sentinel, or undecodable becomes a None reading."""
    return Snapshot(raw=raw, readings=_decode_readings(raw), identity=_decode_identity(raw))
