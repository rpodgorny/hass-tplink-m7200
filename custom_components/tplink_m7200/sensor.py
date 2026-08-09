"""Sensors — all read from the single `status` payload (nested under `wan`
etc.). Field names verified against M7200 HW v4.0 / FW 4.0.5.

`connectStatus`/`networkType` ints are mapped to labels from the firmware's
own enum tables.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import M7200ConfigEntry
from .entity import M7200Entity

# Entities are coordinator-driven and have no update() method, so Home
# Assistant would create no semaphore anyway; stated explicitly.
PARALLEL_UPDATES = 0

_bytes = dict(
    device_class=SensorDeviceClass.DATA_SIZE,
    native_unit_of_measurement=UnitOfInformation.BYTES,
    state_class=SensorStateClass.TOTAL_INCREASING,
    suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
)
_speed = dict(
    device_class=SensorDeviceClass.DATA_RATE,
    native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
    state_class=SensorStateClass.MEASUREMENT,
)


@dataclass(frozen=True, kw_only=True)
class M7SensorDesc(SensorEntityDescription):
    path: tuple[str, ...] = ()  # nested lookup into the status dict
    convert: Callable[[Any], Any] | None = None


def _num(v: Any) -> float:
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


SENSORS: tuple[M7SensorDesc, ...] = (
    # "bars"/"devices"/"messages" are not SI units, but HA's history chart only
    # draws a line for entities that HAVE a unit — without one they fall back to
    # the colored-bar timeline. Applies to signal, connected_devices, unread_sms.
    M7SensorDesc(key="signal", translation_key="signal", path=("wan", "signalStrength"), convert=_num, native_unit_of_measurement="bars", state_class=SensorStateClass.MEASUREMENT),
    M7SensorDesc(key="network_type", translation_key="network_type", path=("wan", "networkType"), convert=_mapper(_NETWORK_TYPE)),
    M7SensorDesc(key="connect_status", translation_key="connect_status", path=("wan", "connectStatus"), convert=_mapper(_CONNECT_STATUS)),
    M7SensorDesc(key="roaming", translation_key="roaming", path=("wan", "roaming"), convert=_mapper(_YESNO)),
    M7SensorDesc(key="operator", translation_key="operator", path=("wan", "operatorName")),
    M7SensorDesc(key="wan_ip", translation_key="wan_ip", path=("wan", "ipv4")),
    M7SensorDesc(key="wan_ipv6", translation_key="wan_ipv6", path=("wan", "ipv6"), convert=_ip6),
    M7SensorDesc(key="total_data", translation_key="total_data", path=("wan", "totalStatistics"), convert=_num, **_bytes),
    M7SensorDesc(key="today_data", translation_key="today_data", path=("wan", "dailyStatistics"), convert=_num, **_bytes),
    M7SensorDesc(key="rx_speed", translation_key="rx_speed", path=("wan", "rxSpeed"), convert=_num, **_speed),
    M7SensorDesc(key="tx_speed", translation_key="tx_speed", path=("wan", "txSpeed"), convert=_num, **_speed),
    M7SensorDesc(key="connected_devices", translation_key="connected_devices", path=("connectedDevices", "number"), convert=_num, native_unit_of_measurement="devices", state_class=SensorStateClass.MEASUREMENT),
    M7SensorDesc(key="unread_sms", translation_key="unread_sms", path=("message", "unreadMessages"), convert=_num, native_unit_of_measurement="messages", state_class=SensorStateClass.MEASUREMENT),
    M7SensorDesc(key="battery", translation_key="battery", path=("battery", "voltage"), native_unit_of_measurement=PERCENTAGE, device_class=SensorDeviceClass.BATTERY),
    # radio quality — diagnostic
    M7SensorDesc(key="rssi", translation_key="rssi", path=("wan", "rssi"), convert=_rssi, native_unit_of_measurement="dBm", device_class=SensorDeviceClass.SIGNAL_STRENGTH, state_class=SensorStateClass.MEASUREMENT, entity_category=EntityCategory.DIAGNOSTIC),
    M7SensorDesc(key="rsrp", translation_key="rsrp", path=("wan", "rsrp"), native_unit_of_measurement="dBm", device_class=SensorDeviceClass.SIGNAL_STRENGTH, entity_category=EntityCategory.DIAGNOSTIC, entity_registry_enabled_default=False),
    M7SensorDesc(key="rsrq", translation_key="rsrq", path=("wan", "rsrq"), native_unit_of_measurement="dB", entity_category=EntityCategory.DIAGNOSTIC, entity_registry_enabled_default=False),
    M7SensorDesc(key="snr", translation_key="snr", path=("wan", "snr"), convert=_snr, native_unit_of_measurement="dB", suggested_display_precision=1, entity_category=EntityCategory.DIAGNOSTIC, entity_registry_enabled_default=False),
    M7SensorDesc(key="band", translation_key="band", path=("wan", "band"), entity_category=EntityCategory.DIAGNOSTIC, entity_registry_enabled_default=False),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: M7200ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities(
        M7200Sensor(entry.runtime_data, entry.entry_id, d) for d in SENSORS
    )


class M7200Sensor(M7200Entity, SensorEntity):
    entity_description: M7SensorDesc

    def __init__(self, coordinator, entry_id: str, desc: M7SensorDesc) -> None:
        super().__init__(coordinator, entry_id, desc.key)
        self.entity_description = desc

    @property
    def native_value(self):
        node: Any = self.coordinator.data or {}
        for k in self.entity_description.path:
            if not isinstance(node, dict):
                return None
            node = node.get(k)
        if node is None:
            return None
        conv = self.entity_description.convert
        try:
            return conv(node) if conv else node
        except (ValueError, TypeError):
            return None
