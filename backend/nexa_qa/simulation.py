"""Protocol-serving, deterministic synthetic meter data for an isolated QA lab.

Each Simulator is one Modbus address space (1–247 slave/unit IDs). Scale out
with separate instances, serial buses or TCP listeners. Generic register
maps are examples; they are NOT compatibility claims for real manufacturers.

No controller data is injected. The TCP and RTU handlers serve wire requests.
"""
from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
import math
import random
import struct
import time
from typing import Any

_TYPES = {
    "Int16": "h", "UInt16": "H", "Int32": "i", "UInt32": "I",
    "Int64": "q", "UInt64": "Q", "Float32": "f", "Float64": "d",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fmt(register: dict) -> str:
    try:
        return ">" + _TYPES[register["data_type"]]
    except KeyError as exc:
        raise ValueError(f"Unsupported register data type: {register.get('data_type')}") from exc


def register_width(register: dict) -> int:
    return struct.calcsize(_fmt(register)) // 2


def _reorder(words: list[bytes], register: dict) -> list[bytes]:
    if register.get("word_order", "big") == "little":
        words = words[::-1]
    if register.get("byte_order", "big") == "little":
        words = [word[::-1] for word in words]
    return words


def encode_value(value: float | int, register: dict) -> list[int]:
    """Engineering value / scale -> raw words, configurable byte and word order."""
    fmt = _fmt(register)
    scale = register.get("scale", 1)
    raw = value if scale == 1 else value / scale
    if fmt[-1] not in "fd":
        raw = round(raw)
    data = struct.pack(fmt, raw)
    words = _reorder([data[i:i+2] for i in range(0, len(data), 2)], register)
    return [int.from_bytes(word, "big") for word in words]


def decode_value(words: list[int], register: dict) -> float | int:
    if len(words) != register_width(register):
        raise ValueError("Register value has unexpected word count")
    data = b"".join(_reorder([x.to_bytes(2, "big") for x in words], register))
    return struct.unpack(_fmt(register), data)[0] * register.get("scale", 1)


def _register(name: str, address: int, unit: str, data_type: str = "Float32",
              *, scale: float = 1, function: int = 3, writable: bool = False) -> dict:
    return dict(name=name, address=address, data_type=data_type, scale=scale,
                unit=unit, function=function, word_order="big", byte_order="big",
                writable=writable)


def _profile(kind: str, items: list[tuple[str, str, str]], base: int = 0) -> dict:
    regs = []
    address = base
    for name, unit, data_type in items:
        reg = _register(name, address, unit, data_type)
        regs.append(reg)
        address += register_width(reg)
    regs.append(_register("meter_serial", 100, "", "UInt32"))
    return {"name": f"Generic {kind}", "kind": kind, "verified": False,
            "registers": regs}


GENERIC_PROFILES = {
    "electricity": _profile("electricity", [
        ("energy_kwh", "kWh", "Float64"), ("reactive_energy_kvarh", "kvarh", "Float64"),
        ("voltage_l1_v", "V", "Float32"), ("voltage_l2_v", "V", "Float32"),
        ("voltage_l3_v", "V", "Float32"), ("current_l1_a", "A", "Float32"),
        ("current_l2_a", "A", "Float32"), ("current_l3_a", "A", "Float32"),
        ("power_kw", "kW", "Float32"), ("reactive_power_kvar", "kvar", "Float32"),
        ("apparent_power_kva", "kVA", "Float32"), ("power_factor", "", "Float32"),
        ("frequency_hz", "Hz", "Float32"), ("max_demand_kw", "kW", "Float32"),
        ("phase_imbalance_pct", "%", "Float32"),
    ]),
    "btu": _profile("btu", [
        ("energy_kwh", "kWh", "Float64"), ("volume_m3", "m³", "Float64"),
        ("power_kw", "kW", "Float32"), ("flow_m3h", "m³/h", "Float32"),
        ("supply_temp_c", "°C", "Float32"), ("return_temp_c", "°C", "Float32"),
        ("delta_t_c", "°C", "Float32"),
    ]),
    "water": _profile("water", [
        ("volume_m3", "m³", "Float64"), ("flow_m3h", "m³/h", "Float32"),
    ]),
    "gas": _profile("gas", [
        ("volume_m3", "m³", "Float64"), ("flow_m3h", "m³/h", "Float32"),
    ]),
}


def validate_profile(profile: dict) -> dict:
    profile = deepcopy(profile)
    if profile.get("kind") not in GENERIC_PROFILES:
        raise ValueError("Unknown metering profile kind")
    registers = profile.get("registers", [])
    if not registers or len(registers) > 512:
        raise ValueError("Provide 1–512 registers")
    occupied: set[tuple[int, int]] = set()
    names: set[str] = set()
    for r in registers:
        if r["name"] in names:
            raise ValueError("Duplicate register name")
        names.add(r["name"])
        width = register_width(r)
        address = r["address"]
        if isinstance(address, bool) or not isinstance(address, int) or not 0 <= address <= 65536 - width:
            raise ValueError("Invalid Modbus register address")
        r.setdefault("function", 3)
        r.setdefault("scale", 1)
        r.setdefault("byte_order", "big")
        r.setdefault("word_order", "big")
        r.setdefault("writable", False)
        r.setdefault("unit", "")
        if r["function"] not in (3, 4):
            raise ValueError("Only holding/input registers (FC3/4) are supported")
        if r["writable"] and r["function"] != 3:
            raise ValueError("Only holding registers can be writable")
        if r["byte_order"] not in ("big", "little") or r["word_order"] not in ("big", "little"):
            raise ValueError("Byte/word order must be big or little")
        if not isinstance(r["scale"], (float, int)) or not math.isfinite(r["scale"]) or r["scale"] == 0:
            raise ValueError("Scale must be finite and nonzero")
        span = {(r["function"], a) for a in range(address, address+width)}
        if span & occupied:
            raise ValueError("Overlapping registers in profile")
        occupied |= span
    profile.setdefault("name", f"Generic {profile['kind']}")
    profile.setdefault("verified", False)
    return profile


SCENARIOS = {
    "normal", "peak", "overnight", "rapid_change", "constant", "reset", "rollover",
    "timeout", "delayed", "malformed", "offline", "reconnect", "leakage", "low_delta_t",
    "incorrect_mapping",
}


class Simulator:
    def __init__(self, count: int, seed: int = 42, *,
                 update_interval: float = 1.0, profiles: list[dict] | None = None,
                 serial_prefix: str = "VIRTUAL"):
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 247:
            raise ValueError("Each Modbus endpoint supports 1–247 devices. Use more endpoints for larger runs.")
        if not math.isfinite(update_interval) or update_interval <= 0:
            raise ValueError("Update interval must be positive and finite")
        if profiles is not None and not profiles:
            raise ValueError("At least one profile is required")
        self.update_interval = float(update_interval)
        self.seed = seed
        self.devices: list[dict] = []
        self._values: dict[int, dict[str, float | int]] = {}
        self._rng = {i: random.Random(f"{seed}:{i}") for i in range(1, count + 1)}
        self._server: asyncio.Server | None = None
        self._clients: set[asyncio.StreamWriter] = set()
        self._serial = None
        self._rtu_task: asyncio.Task | None = None
        # These counters refer to real COM I/O, not direct frame-handler tests.
        self.rtu_wire_log: deque = deque(maxlen=200)
        self.rtu_rx_frames = 0
        self.rtu_tx_frames = 0
        self.rtu_crc_errors = 0
        self.rtu_units_replied: set[int] = set()
        self.rtu_failure = False
        self._start = time.monotonic()
        self._ticks = 0
        self._schedule: list[dict] = []
        self._one_shots: set[tuple[int, int]] = set()
        self._overrides: dict[int, dict[str, float | int]] = {}
        self.request_log: deque = deque(maxlen=10000)
        self.requests = 0
        self.errors = 0
        templates = [validate_profile(p) for p in (profiles or list(GENERIC_PROFILES.values()))]
        for i in range(1, count+1):
            p = deepcopy(templates[(i-1) % len(templates)])
            self.devices.append({"serial": f"{serial_prefix}-{i:04d}", "unit_id": i,
                                 "kind": p["kind"], "registers": p["registers"],
                                 "profile": p["name"], "verified": p["verified"],
                                 "protocol": "modbus"})
            self._values[i] = {
                "energy_kwh": 1000.0 * i, "reactive_energy_kvarh": 100.0 * i,
                "volume_m3": 200.0 * i, "meter_serial": 100000 + i,
                "max_demand_kw": 0.0,
            }
            self._overrides[i] = {}
            self._update_device(i, 0, 0.0)
        self._last_served: dict[str, dict[str, Any]] = {}

    def schedule(self, scenario: str, at: float = 0, duration: float = 1e9,
                 unit_id: int | None = None, *, delay_seconds: float = 0.5,
                 counter_limit: float = 1_000_000.0) -> None:
        """Schedule lab-only fault or load scenario relative to simulator creation."""
        if scenario not in SCENARIOS:
            raise ValueError(f"Scenario not implemented: {scenario}")
        if not all(math.isfinite(x) for x in (at, duration, delay_seconds, counter_limit)) or at < 0 or duration <= 0 or not 0 <= delay_seconds <= 10 or counter_limit <= 0:
            raise ValueError("Invalid scenario timing")
        if unit_id is not None and not 1 <= unit_id <= len(self.devices):
            raise ValueError("Unknown unit ID")
        self._schedule.append(dict(name=scenario, at=at, duration=duration,
                                   unit_id=unit_id, delay_seconds=delay_seconds, counter_limit=counter_limit))

    def _active(self, i: int, elapsed: float) -> list[tuple[int, dict]]:
        return [(idx, s) for idx, s in enumerate(self._schedule)
                if (s["unit_id"] is None or s["unit_id"] == i)
                and s["at"] <= elapsed < s["at"] + s["duration"]]

    def _advance(self, elapsed: float | None = None) -> None:
        elapsed = max(0.0, time.monotonic() - self._start) if elapsed is None else elapsed
        goal = int(elapsed // self.update_interval)
        # Update deterministic step-by-step for repeatability. No wall clock data
        # or source of random values outside each device's seeded generator.
        while self._ticks < goal:
            self._ticks += 1
            t = self._ticks * self.update_interval
            for i in self._values:
                self._update_device(i, self._ticks, t)

    def advance(self, seconds: float) -> None:
        """Explicit deterministic simulation clock advance, useful for software tests."""
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Advance must be nonnegative and finite")
        self._advance(self._ticks * self.update_interval + seconds)

    def _update_device(self, i: int, tick: int, elapsed: float) -> None:
        v = self._values[i]
        rng = self._rng[i]
        active = self._active(i, elapsed)
        scenarios = {s["name"] for _, s in active}
        dt = self.update_interval / 3600 if tick else 0
        if "constant" in scenarios and tick:
            return
        for idx, s in active:
            if s["name"] in ("reset", "rollover") and (idx, i) not in self._one_shots:
                for name in ("energy_kwh", "reactive_energy_kvarh", "volume_m3"):
                    v[name] = 0.0 if s["name"] == "reset" else math.nextafter(s["counter_limit"], 0)
                self._one_shots.add((idx, i))
        # Day starts at 06:00 on a synthetic timeline (no wall-clock dependency).
        hour = (6 + elapsed/3600) % 24
        daily = 0.25 + 0.75 * max(0.0, math.sin(math.pi*(hour-5)/17))
        load = daily * (1 + rng.uniform(-0.07, 0.07))
        if "peak" in scenarios: load *= 1.7
        if "overnight" in scenarios: load *= 0.15
        if "rapid_change" in scenarios: load *= (0.25 if tick % 2 == 0 else 2.0)
        kind = self.devices[i-1]["kind"]
        if kind == "electricity":
            kva = (12.0 + 1.3 * (i % 20)) * load
            pf = rng.uniform(0.91, 0.99)
            volts = [230 + rng.uniform(-2.7, 2.7) for _ in range(3)]
            active_kw = kva * pf
            reactive_kvar = kva * math.sqrt(1-pf*pf)
            amps = [(kva * 1000 / 3) / volt * rng.uniform(0.98, 1.02) for volt in volts]
            avg_i = sum(amps)/3
            v.update(power_kw=active_kw, reactive_power_kvar=reactive_kvar,
                     apparent_power_kva=kva, power_factor=pf,
                     frequency_hz=60+rng.uniform(-0.04, 0.04),
                     max_demand_kw=max(v["max_demand_kw"], active_kw),
                     phase_imbalance_pct=100 * max(abs(a-avg_i) for a in amps)/max(avg_i, 0.01))
            for n in range(3):
                v[f"voltage_l{n+1}_v"] = volts[n]
                v[f"current_l{n+1}_a"] = amps[n]
            v["energy_kwh"] += active_kw * dt
            v["reactive_energy_kvarh"] += reactive_kvar * dt
        elif kind == "btu":
            flow = (3.0 + i % 9) * load
            supply = 6.0 + rng.uniform(-0.25, 0.25)
            delta = 0.8 if "low_delta_t" in scenarios else 4.0 + 2*load
            power = 1.163 * flow * delta
            v.update(flow_m3h=flow, supply_temp_c=supply, return_temp_c=supply+delta,
                     delta_t_c=delta, power_kw=power)
            v["energy_kwh"] += power * dt
            v["volume_m3"] += flow * dt
        else:
            flow = 0 if "overnight" in scenarios else ((0.2 if kind == "water" else 1.0) * (1 + i % 7) * load)
            if kind == "water" and "leakage" in scenarios: flow += 0.25
            v["flow_m3h"] = flow
            v["volume_m3"] += flow * dt
        for _, s in active:
            if s["name"] == "rollover":
                for counter in ("energy_kwh", "reactive_energy_kvarh", "volume_m3"):
                    v[counter] %= s["counter_limit"]

    def _words(self, unit_id: int) -> tuple[dict[tuple[int,int],int], dict[str, float | int]]:
        words: dict[tuple[int,int],int] = {}
        expected = {}
        values = self._values[unit_id]
        for r in self.devices[unit_id-1]["registers"]:
            value = self._overrides[unit_id].get(r["name"], values.get(r.get("source", r["name"]), r.get("initial",0)))
            encoded = encode_value(value, r)
            expected[r["name"]] = decode_value(encoded, r)
            for n, word in enumerate(encoded):
                words[r["function"], r["address"]+n] = word
        return words, expected

    def snapshot(self) -> dict[str, dict[str, float | int]]:
        self._advance()
        return {d["serial"]: self._words(d["unit_id"])[1] for d in self.devices}

    def last_served(self) -> dict:
        return deepcopy(self._last_served)

    async def _handle_pdu(self, unit: int, pdu: bytes) -> bytes | None:
        self.requests += 1
        if not pdu:
            self.errors += 1
            return None
        fc = pdu[0]
        if not 1 <= unit <= len(self.devices):
            self.errors += 1
            return None

        def exception(code: int) -> bytes:
            self.errors += 1
            return bytes([fc | 0x80, code])

        elapsed = time.monotonic() - self._start
        active = [s for _, s in self._active(unit, elapsed)]
        names = {s["name"] for s in active}
        if ("timeout" in names or "offline" in names) and "reconnect" not in names:
            self.errors += 1
            return None
        if "delayed" in names:
            await asyncio.sleep(max(s["delay_seconds"] for s in active if s["name"] == "delayed"))
        self._advance()
        words, expected = self._words(unit)
        if fc in (3, 4):
            if len(pdu) != 5:
                return exception(3)
            address, quantity = struct.unpack(">HH", pdu[1:])
            if not 1 <= quantity <= 125:
                return exception(3)
            # Unmapped holes are rejected, rather than returning plausible but wrong data.
            requested = [(fc, a) for a in range(address, address+quantity)]
            if any(k not in words for k in requested):
                return exception(2)
            payload = [words[k] for k in requested]
            if "incorrect_mapping" in names:
                payload[0] ^= 0x0100
            out = bytes([fc, len(payload)*2]) + struct.pack(">"+"H"*len(payload), *payload)
            if "malformed" in names:
                self.errors += 1
                out = out[:-1]
            covered = {r["name"]: expected[r["name"]] for r in self.devices[unit-1]["registers"]
                       if r["function"] == fc and address <= r["address"]
                       and r["address"]+register_width(r) <= address+quantity}
            event = dict(serial=self.devices[unit-1]["serial"], unit_id=unit,
                         function=fc, address=address, quantity=quantity,
                         values=covered, timestamp=utc_now(),
                         elapsed=elapsed, scenario=sorted(names),
                         response_valid=not bool(names & {"malformed","incorrect_mapping"}))
            self.request_log.append(event)
            self._last_served[event["serial"]] = event
            return out
        if fc in (6,16):
            if fc == 6 and len(pdu) == 5:
                address, raw_word = struct.unpack(">HH", pdu[1:])
                quantity, payload = 1, [raw_word]
            elif fc == 16 and len(pdu) >= 6:
                address, quantity, byte_count = struct.unpack(">HHB", pdu[1:6])
                if not 1 <= quantity <= 123 or byte_count != 2*quantity or len(pdu) != 6+byte_count:
                    return exception(3)
                payload = list(struct.unpack(">"+"H"*quantity,pdu[6:]))
            else:
                return exception(3)
            regs = [r for r in self.devices[unit-1]["registers"]
                    if r["function"] == 3 and r["writable"] and address <= r["address"]
                    and r["address"] + register_width(r) <= address + quantity]
            covered = {a for r in regs for a in range(r["address"], r["address"] + register_width(r))}
            if covered != set(range(address,address+quantity)):
                return exception(2)
            edits = {}
            for r in regs:
                offset = r["address"]-address
                new_value = decode_value(payload[offset:offset+register_width(r)],r)
                if isinstance(new_value, float) and not math.isfinite(new_value):
                    return exception(3)
                edits[r["name"]] = new_value
            self._overrides[unit].update(edits)
            return pdu if fc==6 else bytes([fc])+struct.pack(">HH",address,quantity)
        return exception(1)

    async def start_tcp(self, host: str = "127.0.0.1", port: int = 0) -> int:
        """Start a real Modbus TCP listener. LAN binding is explicit."""
        if self._server is not None:
            raise RuntimeError("TCP listener already running")
        self._server = await asyncio.start_server(self._tcp_client, host, port, limit=1024)
        return int(self._server.sockets[0].getsockname()[1])

    async def _tcp_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._clients.add(writer)
        try:
            while True:
                header = await reader.readexactly(7)
                transaction, protocol, length, unit = struct.unpack(">HHHB", header)
                if protocol != 0 or not 2 <= length <= 254:
                    self.errors += 1
                    break
                request = await reader.readexactly(length-1)
                response = await self._handle_pdu(unit, request)
                if response is not None:
                    writer.write(struct.pack(">HHHB", transaction, 0, len(response)+1, unit)+response)
                    await writer.drain()
        except (asyncio.IncompleteReadError, OSError, ConnectionError):
            pass
        finally:
            writer.close()
            try: await writer.wait_closed()
            except (OSError, ConnectionError): pass
            self._clients.discard(writer)

    async def start_rtu(self, port: str, baudrate: int = 9600, *,
                        parity: str = "N", stopbits: float = 1, bytesize: int = 8) -> None:
        """Serve real Modbus RTU over a pyserial-managed USB/RS485 adapter.

        Port must be physically connected to the controller bus; adapter
        topology, polarity, termination, RS485 direction and timing must be
        validated by an operator before factory approval.
        """
        if self._serial is not None:
            raise RuntimeError("Serial bus already running")
        if not port or baudrate <= 0 or parity not in ("N","E","O") or stopbits not in (1,2) or bytesize != 8:
            raise ValueError("Invalid serial configuration")
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("Modbus RTU requires the optional pyserial package") from exc
        self._serial = serial.Serial(port, baudrate=baudrate, parity=parity,
                                     stopbits=stopbits, bytesize=bytesize, timeout=0.01,
                                     write_timeout=1)
        self._rtu_task = asyncio.create_task(self._rtu_loop())

    async def _rtu_loop(self) -> None:
        buf = bytearray()
        handle = self._serial
        last_rx = time.monotonic()
        try:
            while handle is not None and handle.is_open:
                data = await asyncio.to_thread(handle.read, max(1, min(handle.in_waiting, 256)))
                if data:
                    buf.extend(data)
                    last_rx = time.monotonic()
                elif buf and time.monotonic() - last_rx > 0.05:
                    # USB drivers can deliver a single request in several chunks.
                    # Discard only a stale incomplete frame; no unsolicited reply.
                    buf.clear()
                while len(buf) >= 4:
                    if buf[1] == 16 and len(buf) < 7:
                        break
                    length = rtu_request_length(buf)
                    if length == 0 or length > 256:
                        del buf[0]
                        continue
                    if len(buf) < length:
                        break
                    packet = bytes(buf[:length])
                    if crc16(packet[:-2]) != int.from_bytes(packet[-2:], "little"):
                        self.errors += 1
                        self.rtu_crc_errors += 1
                        # Recover from a malformed byte stream without replying.
                        del buf[0]
                        continue
                    del buf[:length]
                    self.rtu_rx_frames += 1
                    received = utc_now()
                    out = await self.serve_rtu_frame(packet)
                    event = {"timestamp": received, "unit_id": packet[0],
                             "function": packet[1], "request_hex": packet.hex(" "),
                             "response_hex": None, "status": "No reply"}
                    if out is not None:
                        written = await asyncio.to_thread(handle.write, out)
                        if written != len(out):
                            raise OSError("Incomplete serial write")
                        await asyncio.to_thread(handle.flush)
                        self.rtu_tx_frames += 1
                        event.update(response_hex=out.hex(" "), status="Exception sent" if out[1] & 0x80 else "Response sent")
                        if not out[1] & 0x80:
                            self.rtu_units_replied.add(packet[0])
                    self.rtu_wire_log.append(event)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.errors += 1
            self.rtu_failure = True
            raise

    def set_simulated_value(self, unit_id: int, name: str, value: float | int) -> None:
        """Set a virtual register's engineering value; no physical writes."""
        if not 1 <= unit_id <= len(self.devices) or not math.isfinite(value):
            raise ValueError("Invalid virtual unit or value")
        reg = next((r for r in self.devices[unit_id-1]["registers"] if r["name"] == name), None)
        if reg is None:
            raise ValueError("Unknown virtual register")
        encode_value(value, reg)  # Validate range before changing the value.
        self._overrides[unit_id][name] = value

    async def serve_rtu_frame(self, packet: bytes) -> bytes | None:
        """Handle a complete RTU ADU (including CRC), independent of serial I/O.

        This can be byte-level tested without claiming physical RS485 validation.
        """
        if not 4 <= len(packet) <= 256 or crc16(packet[:-2]) != int.from_bytes(packet[-2:],"little"):
            self.errors += 1
            return None
        if packet[0] == 0:
            # Broadcast has no reply. No broadcast writes: avoid mutating
            # unrelated virtual devices without explicitly targeted request.
            return None
        response = await self._handle_pdu(packet[0],packet[1:-2])
        if response is None:
            return None
        out = bytes([packet[0]]) + response
        return out + crc16(out).to_bytes(2,"little")

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        clients = list(self._clients)
        for client in clients:
            client.close()
        if clients:
            await asyncio.gather(*(c.wait_closed() for c in clients), return_exceptions=True)
        if self._rtu_task is not None:
            self._rtu_task.cancel()
            await asyncio.gather(self._rtu_task,return_exceptions=True)
            self._rtu_task=None
        if self._serial is not None:
            self._serial.close()
            self._serial=None


def crc16(data: bytes) -> int:
    crc = 0xffff
    for octet in data:
        crc ^= octet
        for _ in range(8):
            crc = (crc >> 1) ^ 0xa001 if crc & 1 else crc >> 1
    return crc


def rtu_request_length(data: bytes | bytearray) -> int:
    if len(data) < 2: return 4
    if data[1] in (3,4,6): return 8
    if data[1] == 16:
        return 9 + data[6] if len(data)>=7 else 8
    # Unknown supported-length request; allow the protocol exception for an
    # 8-byte conventional request, but do not attempt arbitrary framing.
    return 8


async def probe_tcp(host: str, port: int, unit_id: int, register: dict,
                    timeout: float = 2.0) -> float | int:
    """Independent, real TCP client request for software loopback verification."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host,port), timeout)
    try:
        function = register.get("function", 3)
        width = register_width(register)
        pdu = struct.pack(">BHH", function, register["address"], width)
        writer.write(struct.pack(">HHHB", 47,0,len(pdu)+1,unit_id)+pdu)
        await writer.drain()
        h = await asyncio.wait_for(reader.readexactly(7), timeout)
        transaction, protocol, n, unit = struct.unpack(">HHHB", h)
        if (transaction,protocol,unit) != (47,0,unit_id) or not 2 <= n <= 254:
            raise ValueError("Invalid response header")
        response = await asyncio.wait_for(reader.readexactly(n-1), timeout)
        if len(response) != 2+width*2 or response[:2]!=bytes([function,width*2]):
            raise ValueError("Invalid, exception or malformed response")
        return decode_value(list(struct.unpack(">"+"H"*width,response[2:])),register)
    finally:
        writer.close()
        await writer.wait_closed()
