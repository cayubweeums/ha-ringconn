# Protocol sources

This integration is an independent Python implementation of published BLE wire
observations. No source code from the projects below is copied; their documents
are used as factual references for frame layouts, opcodes, and semantics. Each
fact this repo relies on is cited inline in code comments with the issue/section
number shown here.

| Project | License | What we reference |
| --- | --- | --- |
| [OpenCircuit](https://github.com/perezjuanj/OpenCircuit) `docs/PROTOCOL.md` | PolyForm Noncommercial 1.0.0 | Primary observation source: SM3 auth, frame framing, `0x4c` epoch layout (§5), counter/cursor time-base (§5.6, +0x96 = 150 s), structural sleep-vitals classification (#39), SpO2 duty-cycle "I am measuring sleep" witness (#190), `0x11` no-SpO2 sentinel (#195). |
| [RingLink](https://github.com/zazaulola/ringlink) `docs/PROTOCOL.md` | MIT | Session-boundary cautionary tale: unbounded epoch continuity produced a 32-hour "night". motivates gap-bounded session grouping (`SESSION_GAP_S`) instead of pure contiguity. |
| [OpenRing Gen 2](https://github.com/saassteve/openring-gen2) `PROTOCOL.md` | MIT | Gen 2 family notes (FR02/FR04 firmware prefixes, channel differences). |

## How these facts are used in code

- Ring clock zero (`1577808000`) and the XOR byte on host commands come from a capture of the vendor app talking to a Gen 3 ring (FR05.008).
- `protocol.py` — SM3 challenge/auth, XOR framing, `0x4c` page decode, cursor
  epochs. Cites OpenCircuit §3/§5 where layouts are asserted.
- `sleep_session.py` — structural vitals classification (#39), 150 s epoch
  cadence (§5.6), duty-cycle staleness window and gap-bounded sessions (#190,
  RingLink). All thresholds are named constants at the top of the module.
- `session.py` / `coordinator.py` — persist-before-ACK invariant; no factory,
  OTA, or history-clear commands (enforced by `tests/test_session_guards.py`).

## Validation status

Observed and proven on RingConn Gen 3 (`FR05.008`) through a connectable
Bluetooth proxy. Sleep-session detection is derived from the same epoch stream
and is marked unvalidated on other generations until their firmware family is
proven, matching the integration's existing generation-gating policy.