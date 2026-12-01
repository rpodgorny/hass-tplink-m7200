# TP-Link M7200 integration

A Home Assistant integration that polls a TP-Link M7200 MiFi modem over its local web interface and shows what it reports.

## Language

**Status payload**:
The modem's raw reply to a status request: nested sections (`wan`, `battery`, `deviceInfo`, …) in the firmware's own field names, codes and units.
_Avoid_: status dict, response, data

**Reading**:
One value decoded from a **Status payload** and named by its sensor key, such as signal, RSSI or today's data. A reading is empty when the modem did not measure it, reported a "not measured" sentinel, or sent something undecodable.
_Avoid_: value, state, measurement

**Device identity**:
What the modem says about itself in a **Status payload**: model, firmware and hardware versions, IMEI and MAC.
_Avoid_: device info, device details

**Snapshot**:
One poll's decoded state: the **Readings** and the **Device identity**, together with the **Status payload** they came from.
_Avoid_: coordinator data, update
