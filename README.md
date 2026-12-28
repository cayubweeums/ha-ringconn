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

## New in this version

- **Sleep stages are estimates.** Awake / REM / light / deep minutes are computed in Home Assistant from heart rate, motion and time into the night. The ring does not send stages, they will not match the RingConn app exactly, and they are not medical data. [docs/SLEEP.md](docs/SLEEP.md) has the measured accuracy.
- **New entities:** sleep stage minutes (deep / REM / light / awake), sleep start, sleep end, case battery, case charging, model number, serial number, hardware revision, manufacturer. See [docs/DASHBOARD.md](docs/DASHBOARD.md) for example dashboard cards.
- **Steps is now a daily total.** The ring's step counter resets every 15 minutes; the integration accumulates readings and syncs just before each quarter hour. It is a lower bound: steps in the last minute of a quarter, and any quarter the ring is out of Bluetooth range, are not counted.
- **Last sleep duration sensor attributes:** `stages` (list of `{stage, start, end}` in unix seconds), `deep_min`, `rem_min`, `light_min`, `awake_min`, `start_unix`, `end_unix`, and `history` (last 30 nights; no stage list).
- **Sleep history options:** "Keep sleep history forever" and "Days of sleep history to keep" (default 90) — this is the integration's own store. Sensors also have a state class, so Home Assistant keeps long-term statistics beyond the recorder's purge window.
- **Ring buttons:** "Vibrate ring" (short-short-long) and "Vibrate (long)" (one long buzz), both Gen 3 only, and "Find ring (light)" (LED on for 10 s). The ring has no vibration strength setting. Both connect, send the command, then sync.
- **Readings persist.** Sleep and history data survive integration reloads/updates and Home Assistant restarts.
- **Sync caveat:** sleep and history data only arrive when the ring syncs. Close the official RingConn app first — it takes the data before this integration can.

## Install (Home Assistant Marketplace)

Requires Home Assistant **2026.11+** (Marketplace replaced HACS).

1. **Settings → Marketplace**
2. Upper-right → **Add from link**
3. Paste: `https://github.com/cayubweeums/ha-ringconn`
4. **Install**, then restart Home Assistant
5. Keep the official RingConn app from holding the GATT link, put the ring near a connectable Bluetooth proxy, and add the discovered device

Bond, SM3 auth, and live telemetry were proven on Gen 3 `FR05.008` through a connectable proxy. History-derived HR/HRV/SpO2 stay empty until the ring has been worn and history pages arrive.

## Staying connected

The integration holds the Bluetooth link to the ring open (**Stay connected to the ring** in Configure, on by default), so vibrate, find and sync act without reconnecting. The **Connected** sensor shows whether the link is up. A ring that comes back into range is reconnected as soon as its broadcast is heard. Otherwise a dropped link is retried after 30 seconds, failed syncs after 1, 2, then every 5 minutes, and an adapter or proxy that connects but cannot pair is tried last. The link uses one connection slot, and its effect on ring battery life has not been measured; turn the option off to connect only when needed.

## Step accuracy

**Expect the step count to be low unless the ring stays in Bluetooth range of Home Assistant all day, including while you walk.** Treat it as a minimum, not a pedometer.

The ring's live step counter covers only the current 15 minutes and then starts again from zero. Home Assistant builds the daily total by reading it just before each quarter hour while awake, so:

- A quarter hour with the ring out of range, or with a failed sync, is missing from the total. A walk away from home can be missing entirely.
- Steps taken between the last reading and the end of a quarter are not counted.
- During the sleep window, or with **Sync steps while awake** off, syncs are further apart and more quarters are missed.
- The ring's stored history can fill gaps if it hands over step records. Do not count on it: this has not been verified on real hardware.

## Leaving history on the ring

The ring hands over each history record once, and third-party testing ([OpenCircuit](https://github.com/perezjuanj/OpenCircuit) `docs/PROTOCOL.md`) found that syncing during the night can lose the night's sleep data. **Leave history on the ring** in Configure (off by default) stops the integration from fetching or acknowledging history. To try it for a night:

1. Turn on **Debug mode** and **Leave history on the ring** before bed
2. In the morning, with the ring in range, turn **Leave history on the ring** off; the integration reconnects and collects whatever the ring still holds

While it is on, sleep, HRV and other history values do not update and **Measure and sync** takes no measurement. Steps and battery update only if the ring sends them on its own. Whether the ring keeps the whole night this way has not been verified on real hardware.

## Sync interval

Home Assistant polls the ring every **15 minutes** by default. Each poll reads live telemetry and drains history. It does not start a live heart-rate or SpO2 measurement; use **Measure and sync** for that.

To change the interval:

1. **Settings → Devices & services → RingConn → Configure**
2. Set **Sync interval while awake (minutes)** (5 to 180)
3. Set your usual sleep start and end times and the interval to use between them (default 22:00 to 07:00, every 30 minutes). A sync is also scheduled for the sleep end time, so last night shows up then. Waking earlier can take up to one sleep interval to show.
4. Turning step sync off saves ring battery, but awake-time steps will be undercounted more.

Saving Configure reloads the integration so the new interval takes effect.

## Debug mode

Debug is **off** after install. Normal sensors and logs stay quiet.

To collect every frame the ring offers (day, sleep, unknown opcodes):

1. **Settings → Devices & services → RingConn → Configure**
2. Turn on **Debug mode**
3. Optionally also set the integration logger to debug

With debug on, the integration INFO-logs every TX/RX hex frame, records unknown opcodes, exposes diagnostic sensors (`debug_frame_count`, `debug_unknown_opcodes`, last RX/TX, sync ok / last error), and includes the frame log in the config-entry diagnostics download. Turn debug off and those sensors, logs, and diagnostics disappear.

Debug mode also keeps a rolling **debug log** (up to 14 days) of every sync: raw frames plus decoded values, returned as `debug_log` in the diagnostics download. It adds three probe buttons for features that are not decoded yet. Each collects for a short time, then tells the ring to stop:

- **Debug probe: raw PPG** (30 s)
- **Debug probe: accelerometer** (30 s; only confirmed on Gen 2)
- **Debug probe: workout** (60 s; press it while walking)

The download contains health data and device identifiers, so share it with care.

### Long-run event log

Debug mode also records what the link and the ring did, one JSON object per line, in `/config/ringconn_logs/` (one file per day, kept 30 days, at most 200 MB): broadcasts, the adapters in range and their signal at each connection attempt, connects, failures, drops and why, keepalive replies, syncs and what triggered them, button commands, and every raw frame. The ring hands over history only once, so this is the only copy of the raw data.

After a few days, copy the folder to a computer and run:

```
python tools/analyze_log.py ringconn_logs
```

It reports uptime, which adapter works, how fast reconnects happen, what the broadcast carries, battery drain and unknown frames. The files contain health data and the ring's Bluetooth address.

## Credits

Protocol facts come from community reverse-engineering writeups, not vendor documentation:

- OpenCircuit `docs/PROTOCOL.md` (PolyForm Noncommercial 1.0.0) — observations only; no OpenCircuit source is copied.
- RingLink `docs/PROTOCOL.md` (MIT)
- OpenRing Gen 2 `PROTOCOL.md` (MIT) for Gen 2 family notes

## License

Apache License 2.0. See `LICENSE` and `NOTICE`.
