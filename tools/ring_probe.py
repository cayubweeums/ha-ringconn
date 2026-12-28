#!/usr/bin/env python3
"""Talk to a RingConn from any Linux box, using the integration's own protocol.py.

Disable the Home Assistant entry first: the ring takes one connection at a time.
Every frame is printed and appended to ring_probe.jsonl. History pages are NOT
acknowledged unless an `ack` step turns it on, because an ACK erases the page.

    python3 ring_probe.py F8:79:99:25:12:3C fetch "open 0" wait:20

Steps: fetch | open CH [CURSOR_OFFSET_S] | raw HEX | wait:S | stream:S | ack | noack |
       serve:FILE (stay connected and run each step appended to FILE; `quit` ends)
"""

import argparse
import asyncio
import importlib.util
import json
import time
from datetime import datetime
from pathlib import Path

from bleak import BleakClient, BleakScanner
from dbus_fast import BusType
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, method

_HERE = Path(__file__).resolve().parent
_PROTOCOL = _HERE / "protocol.py"
if not _PROTOCOL.exists():
    _PROTOCOL = _HERE.parent / "custom_components" / "ringconn" / "protocol.py"
_spec = importlib.util.spec_from_file_location("ringconn_protocol", _PROTOCOL)
p = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p)


def _when(unix: float) -> str:
    return datetime.fromtimestamp(unix).strftime("%m-%d %H:%M:%S")


def describe(frame: bytes) -> str:
    try:
        if frame[0] in (p.RECORD_10, p.RECORD_87):
            t = p.decode_telemetry(frame)
            return f"telemetry batt={t['battery']} mode={t['work_mode']} steps={t['steps']}"
        if frame[0] == 0x82:
            return "open: " + ("nothing to drain" if frame[1] == 0xFF else f"pages follow {frame[1:-1].hex()}")
        if frame[0] == 0x13:
            xyz = [int.from_bytes(frame[i : i + 2], "big", signed=True) for i in range(6, 156, 2)]
            spans = [max(xyz[a::3]) - min(xyz[a::3]) for a in range(3)]
            return f"accelerometer x/y/z swing={spans}"
        if frame[0] == p.RECORD_4C:
            e = p.decode_4c_page(frame)
            span = f"{_when(e[0]['counter'] + p.COUNTER_EPOCH)} .. {_when(e[-1]['counter'] + p.COUNTER_EPOCH)}" if e else ""
            return f"sleep/vitals page, {len(e)} epochs {span} remaining={frame[1:3].hex()}"
        if frame[0] == p.RECORD_47:
            r = p.decode_47_page(frame)
            return "activity page: " + ", ".join(f"{_when(x['unix'])} steps={x['steps']}" for x in r)
        if frame[0] == p.RECORD_50:
            return f"event log: {p.decode_50_page(frame)['entries'][-4:]}"
    except (ValueError, IndexError) as err:
        return f"undecoded: {err}"
    return ""


class Agent(ServiceInterface):
    """Accept Just Works pairing, so no desktop prompt or bluetoothctl is needed."""

    def __init__(self) -> None:
        super().__init__("org.bluez.Agent1")

    @method()
    def RequestConfirmation(self, device: "o", passkey: "u"):  # noqa: F821, N802
        print(f"pairing: confirmed {device}")

    @method()
    def RequestAuthorization(self, device: "o"):  # noqa: F821, N802
        print(f"pairing: authorized {device}")

    @method()
    def AuthorizeService(self, device: "o", uuid: "s"):  # noqa: F821, N802
        pass

    @method()
    def Cancel(self):  # noqa: N802
        print("pairing: cancelled by BlueZ")


async def register_agent() -> MessageBus:
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    path = "/ringprobe/agent"
    bus.export(path, Agent())
    proxy = bus.get_proxy_object("org.bluez", "/org/bluez", await bus.introspect("org.bluez", "/org/bluez"))
    manager = proxy.get_interface("org.bluez.AgentManager1")
    await manager.call_register_agent(path, "NoInputNoOutput")
    await manager.call_request_default_agent(path)
    return bus


async def main() -> None:
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("address")
    args.add_argument("steps", nargs="*")
    args.add_argument("--log", default="ring_probe.jsonl")
    opts = args.parse_args()

    log = open(opts.log, "a", buffering=1)
    queue: asyncio.Queue[bytes] = asyncio.Queue()
    ack = False

    def record(direction: str, frame: bytes) -> None:
        note = describe(frame) if direction == "rx" else ""
        log.write(json.dumps({"t": round(time.time(), 3), "dir": direction, "hex": frame.hex()}) + "\n")
        print(f"{datetime.now():%H:%M:%S.%f}"[:-3], direction, frame.hex(), note, flush=True)

    def on_notify(_handle, data: bytearray) -> None:
        frame = bytes(data)
        record("rx", frame)
        queue.put_nowait(frame)

    agent_bus = await register_agent()  # lives as long as this connection
    for attempt in range(1, 6):
        device = await BleakScanner.find_device_by_address(opts.address, timeout=60)
        if device is None:
            raise SystemExit("ring not advertising (is something else connected to it?)")
        client = BleakClient(device)
        try:
            await asyncio.wait_for(client.connect(), 25)
            break
        except Exception as err:  # noqa: BLE001 - weak links fail often, just retry
            print(f"connect attempt {attempt} failed: {err!r}")
    else:
        raise SystemExit("could not connect")

    try:

        async def send(frame: bytes) -> None:
            record("tx", frame)
            await client.write_gatt_char(p.WRITE_UUID, frame, response=True)

        async def listen(quiet: float, cap: float = 12.0) -> bytes | None:
            """Collect until the ring stays quiet or `cap` passes (live streams never do)."""
            last = None
            end = time.monotonic() + cap
            while time.monotonic() < end:
                try:
                    last = await asyncio.wait_for(queue.get(), quiet)
                except TimeoutError:
                    return last
                if last[0] == 0x4E:  # live workout record of our own session
                    await send(p.ACK_4E)
                if ack and last[0] in (p.RECORD_4C, p.RECORD_47, p.RECORD_4D, p.RECORD_50, p.RECORD_11):
                    await send(p.persist_then_ack(last, lambda _page: log.flush()))
            return last

        try:
            await asyncio.wait_for(client.pair(), 20)
        except Exception as err:  # noqa: BLE001 - go on unbonded, as the integration does
            print(f"pairing failed: {err}")
        await client.start_notify(p.NOTIFY_UUID, on_notify)
        for short in ("2a26", "2a27"):
            raw = await client.read_gatt_char(f"0000{short}-0000-1000-8000-00805f9b34fb")
            print(short, bytes(raw).decode("ascii", "replace"))
        await send(p.command_frame(p.CMD_AUTH_CHALLENGE))
        challenge = await asyncio.wait_for(queue.get(), 8)
        await send(p.auth_response(p.parse_mac(opts.address), challenge[2]))
        await asyncio.wait_for(queue.get(), 8)

        async def run(step: str) -> None:
            nonlocal ack
            name, *rest = step.replace(":", " ", 1).split()
            print("--", step)
            if name in ("ack", "noack"):
                ack = name == "ack"
                return
            if name in ("wait", "stream"):
                await listen(60.0, float(rest[0])) if name == "stream" else await listen(float(rest[0]))
                return
            if name == "fetch":
                await send(p.command_frame(p.CMD_FETCH))
            elif name == "open":
                args_ = rest[0].split()
                offset = int(args_[1]) if len(args_) > 1 else 0
                cursor = int(time.time()) - p.CURSOR_EPOCH + offset
                await send(p.sync_open_frame(cursor, int(args_[0], 16)))
            elif name == "raw":
                await send(bytes.fromhex(rest[0].replace(" ", "")))
            else:
                print(f"unknown step {step!r}")
                return
            await listen(3.0)

        for step in opts.steps:
            if not step.startswith("serve:"):
                await run(step)
                continue
            commands = Path(step[6:])
            commands.touch()
            with commands.open() as pending:
                pending.seek(0, 2)
                print("ready")
                while client.is_connected:
                    line = pending.readline().strip()
                    if not line:
                        await listen(0.5, 1.0)  # keep printing unsolicited frames
                    elif line == "quit":
                        return
                    else:
                        await run(line)
                raise SystemExit("link dropped")
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
