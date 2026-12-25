# RingConn for Home Assistant

Local Bluetooth integration for RingConn smart rings. It uses Home Assistant's shared Bluetooth stack, so any connectable local adapter or Bluetooth proxy can sync the ring. No RingConn account or cloud is required.

**Validated only on RingConn Gen 3.** Other RingConn generations can be added from the same advertised-name match, but they are marked unvalidated until their firmware family is proven.

## What the ring actually sends

Published BLE research shows the application layer is plaintext after an LE bond. Each connection still needs an SM3 challenge keyed on the ring MAC.

On-wire metrics this integration reads:

- History epochs: heart rate, HRV (RMSSD), SpO2, respiratory rate
- Live telemetry: battery, battery voltage, steps, two skin-temperature channels, charging / case state
- On-demand live HR and SpO2 via **Measure and sync** (ring must be worn; HRV and respiratory rate still come from history)
- Device Information firmware string

Not on the wire, so not published as ring sensors:

- Sleep stages
- Stress / readiness scores
- Nightly respiratory summary

History page ACKs are destructive. This integration persists each page before ACK. It never sends history-clear, factory, or OTA commands.

Each sync bonds the ring first (`pair()` through Home Assistant Bluetooth wrappers), then enables notifications. The CCCD write that starts notifications needs that bond; enabling notify first returns Insufficient authentication.

## Install (Home Assistant Marketplace)

Requires Home Assistant **2026.11+** (Marketplace replaced HACS).

1. **Settings → Marketplace**
2. Upper-right → **Add from link**
3. Paste: `https://github.com/cayubweeums/ha-ringconn`
4. **Install**, then restart Home Assistant
5. Keep the official RingConn app from holding the GATT link, put the ring near a connectable Bluetooth proxy, and add the discovered device

Bond, SM3 auth, and live telemetry were proven on Gen 3 `FR05.008` through a connectable proxy. History-derived HR/HRV/SpO2 stay empty until the ring has been worn and history pages arrive.

## Sync interval

Home Assistant polls the ring every **15 minutes** by default. Each poll bonds, reads live telemetry, and drains history. It does not start a live heart-rate or SpO2 measurement; use **Measure and sync** for that.

To change the interval:

1. **Settings → Devices & services → RingConn → Configure**
2. Set **Sync interval (minutes)** (5 to 180)

Saving Configure reloads the integration so the new interval takes effect.

## Debug mode

Debug is **off** after install. Normal sensors and logs stay quiet.

To collect every frame the ring offers (day, sleep, unknown opcodes):

1. **Settings → Devices & services → RingConn → Configure**
2. Turn on **Debug mode**
3. Optionally also set the integration logger to debug

With debug on, the integration INFO-logs every TX/RX hex frame, records unknown opcodes, exposes diagnostic sensors (`debug_frame_count`, `debug_unknown_opcodes`, last RX/TX, sync ok / last error), and includes the frame log in the config-entry diagnostics download. Turn debug off and those sensors, logs, and diagnostics disappear.

## Credits

Protocol facts come from community reverse-engineering writeups, not vendor documentation:

- OpenCircuit `docs/PROTOCOL.md` (PolyForm Noncommercial 1.0.0) — observations only; no OpenCircuit source is copied.
- RingLink `docs/PROTOCOL.md` (MIT)
- OpenRing Gen 2 `PROTOCOL.md` (MIT) for Gen 2 family notes

## License

Apache License 2.0. See `LICENSE` and `NOTICE`.
