"""Sensors — one per status.KEYS, each showing that reading from the latest
Snapshot. What a reading means is status.py's business; this file only says
how Home Assistant should present it.
"""

from __future__ import annotations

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

from .coordinator import M7200ConfigEntry, M7200Coordinator
from .entity import M7200Entity
from .status import KEYS

# Entities are coordinator-driven and have no update() method, so Home
# Assistant would create no semaphore anyway; stated explicitly.
PARALLEL_UPDATES = 0

_BYTES = {
    "device_class": SensorDeviceClass.DATA_SIZE,
    "native_unit_of_measurement": UnitOfInformation.BYTES,
    "state_class": SensorStateClass.TOTAL_INCREASING,
    "suggested_unit_of_measurement": UnitOfInformation.GIGABYTES,
}
_SPEED = {
    "device_class": SensorDeviceClass.DATA_RATE,
    "native_unit_of_measurement": UnitOfDataRate.BYTES_PER_SECOND,
    "state_class": SensorStateClass.MEASUREMENT,
}
_DIAGNOSTIC = {"entity_category": EntityCategory.DIAGNOSTIC}
_HIDDEN_DIAGNOSTIC = {**_DIAGNOSTIC, "entity_registry_enabled_default": False}

# Presentation for every key in status.KEYS, and nothing else: setup looks keys
# up strictly, and the test suite checks both sets match.
#
# "bars"/"devices"/"messages" are not SI units, but HA's history chart only
# draws a line for entities that HAVE a unit — without one they fall back to
# the colored-bar timeline. Applies to signal, connected_devices, unread_sms.
_META: dict[str, dict[str, Any]] = {
    "signal": {"native_unit_of_measurement": "bars", "state_class": SensorStateClass.MEASUREMENT},
    "network_type": {},
    "connect_status": {},
    "roaming": {},
    "operator": {},
    "wan_ip": {},
    "wan_ipv6": {},
    "total_data": _BYTES,
    "today_data": _BYTES,
    "rx_speed": _SPEED,
    "tx_speed": _SPEED,
    "connected_devices": {"native_unit_of_measurement": "devices", "state_class": SensorStateClass.MEASUREMENT},
    "unread_sms": {"native_unit_of_measurement": "messages", "state_class": SensorStateClass.MEASUREMENT},
    "battery": {"native_unit_of_measurement": PERCENTAGE, "device_class": SensorDeviceClass.BATTERY},
    # radio quality — diagnostic
    "rssi": {"native_unit_of_measurement": "dBm", "device_class": SensorDeviceClass.SIGNAL_STRENGTH, "state_class": SensorStateClass.MEASUREMENT, **_DIAGNOSTIC},
    "rsrp": {"native_unit_of_measurement": "dBm", "device_class": SensorDeviceClass.SIGNAL_STRENGTH, **_HIDDEN_DIAGNOSTIC},
    "rsrq": {"native_unit_of_measurement": "dB", **_HIDDEN_DIAGNOSTIC},
    "snr": {"native_unit_of_measurement": "dB", "suggested_display_precision": 1, **_HIDDEN_DIAGNOSTIC},
    "band": _HIDDEN_DIAGNOSTIC,
}


async def async_setup_entry(
    hass: HomeAssistant, entry: M7200ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities(
        M7200Sensor(
            entry.runtime_data,
            entry.entry_id,
            SensorEntityDescription(key=key, translation_key=key, **_META[key]),
        )
        for key in KEYS
    )


class M7200Sensor(M7200Entity, SensorEntity):
    def __init__(
        self, coordinator: M7200Coordinator, entry_id: str, desc: SensorEntityDescription
    ) -> None:
        super().__init__(coordinator, entry_id, desc.key)
        self.entity_description = desc

    @property
    def native_value(self) -> Any:
        return self.coordinator.data.readings.get(self.entity_description.key)
