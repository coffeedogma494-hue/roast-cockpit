#!/usr/bin/env python3
"""
ROAST COCKPIT — Ultra-Lightweight Phidget 1048 WebSocket Sensor Bridge
Target: Ozturk 5kg + M1/Apple Silicon macOS + Phidget 1048 (USB 1048 Databridge 2xTC)

Design goals:
- ZERO compiled Python dependencies (no pydantic, fastapi, uvicorn, numpy) ->
  permanently immune to macOS arm64 vs x86_64 (Rosetta) ABI mismatches.
- Uses Python standard library asyncio + RFC 6455 WebSocket server + HTTP /health.
- Real hardware mode uses only pure-Python `Phidget22` ctypes wrapper around
  Apple Universal Binary `/Library/Frameworks/Phidget22.framework`.
- Built-in `--mock` mode requires ZERO external packages so you can test the
  full M1 <-> Chrome PWA WebSocket pipeline before plugging in USB hardware.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import math
import os
import platform
import random
import re
import signal
import struct
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

BRIDGE_VERSION = "1.2.2"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_WS_PAYLOAD_BYTES = 32 * 1024 * 1024  # 32 MB for full roast DB auto-sync

TC_TYPE_NAMES = ("K", "J", "E", "T")
MACOS_SYSTEM_SOUNDS = ("Glass", "Ping", "Submarine", "Sosumi", "Hero", "Basso", "Blow", "Funk", "Pop", "Purr", "Tink")


def resolve_sync_dir(custom_dir: Optional[str] = None) -> Tuple[Path, str]:
    """Resolve unattended auto-sync directory (prefers macOS iCloud Drive automatically)."""
    raw = (custom_dir or os.environ.get("ROAST_SYNC_DIR") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        mode = "icloud" if "CloudDocs" in str(p) else "custom"
        return p, mode

    if platform.system() == "Darwin":
        icloud_root = Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
        if icloud_root.exists():
            return icloud_root / "ROAST_COCKPIT_v2", "icloud"
        return Path.home() / "Documents" / "ROAST_COCKPIT_v2", "local"

    return Path.home() / "ROAST_COCKPIT_v2", "local"


def sanitize_filename(name: str, fallback: str = "report.md") -> str:
    """Strip path separators/traversal so client-supplied filenames stay strictly inside reports/."""
    base = os.path.basename(str(name or "").strip())
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(". ")
    if not base or base in (".", ".."):
        return fallback
    return base[:160]


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 text atomically via temp file + os.replace so iCloud never syncs partial writes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{int(time.time() * 1000)}")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)


# ==================== MINIMAL RFC 6455 WEBSOCKET SERVER ====================

class WSClient:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, peer: str) -> None:
        self.reader = reader
        self.writer = writer
        self.peer = peer
        self.closed = False

    async def send_text(self, text: str) -> None:
        if self.closed:
            return
        payload = text.encode("utf-8")
        await self._send_frame(0x1, payload)

    async def send_pong(self, payload: bytes = b"") -> None:
        if self.closed:
            return
        await self._send_frame(0xA, payload[:125])

    async def send_close(self) -> None:
        if self.closed:
            return
        try:
            await self._send_frame(0x8, b"")
        except Exception:
            pass
        await self.close()

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        n = len(payload)
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        if n < 126:
            header.append(n)
        elif n < 65536:
            header.append(126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", n))
        self.writer.write(bytes(header) + payload)
        await self.writer.drain()

    async def recv_message(self) -> Optional[str]:
        """Read next complete text frame; handles ping/pong/close automatically."""
        fragments: List[bytes] = []
        while not self.closed:
            try:
                head = await self.reader.readexactly(2)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                return None

            b1, b2 = head[0], head[1]
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F

            if length == 126:
                ext = await self.reader.readexactly(2)
                length = struct.unpack("!H", ext)[0]
            elif length == 127:
                ext = await self.reader.readexactly(8)
                length = struct.unpack("!Q", ext)[0]

            if length > MAX_WS_PAYLOAD_BYTES:
                await self.send_close()
                return None

            mask_key = await self.reader.readexactly(4) if masked else b""
            data = await self.reader.readexactly(length) if length > 0 else b""
            if masked and length > 0:
                data = bytes(data[i] ^ mask_key[i & 3] for i in range(length))

            if opcode == 0x8:  # Close
                await self.send_close()
                return None
            if opcode == 0x9:  # Ping
                await self.send_pong(data)
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode in (0x1, 0x0):
                fragments.append(data)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")
        return None

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass


# ==================== SENSOR BACKENDS ====================

class BaseSensorBackend:
    source_name = "base"

    def __init__(self, channels: List[int], tc_type: str = "K", data_rate_ms: int = 32, alpha: float = 0.35) -> None:
        self.channels = channels
        self.tc_type = tc_type.upper() if tc_type.upper() in TC_TYPE_NAMES else "K"
        self.data_rate_ms = max(32, min(1000, int(data_rate_ms)))
        self.alpha = max(0.05, min(1.0, float(alpha)))
        self.connected = False
        self.device_label = "Unknown"
        self.serial: Optional[int] = None
        self.raw_channels: Dict[str, Optional[float]] = {str(ch): None for ch in range(4)}
        self.smooth_channels: Dict[str, Optional[float]] = {str(ch): None for ch in range(4)}
        self.ambient: Optional[float] = None
        self.errors: List[str] = []

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def apply_config(self, tc_type: Optional[str] = None, data_rate_ms: Optional[int] = None, alpha: Optional[float] = None) -> None:
        if tc_type and tc_type.upper() in TC_TYPE_NAMES:
            self.tc_type = tc_type.upper()
        if data_rate_ms is not None:
            self.data_rate_ms = max(32, min(1000, int(data_rate_ms)))
        if alpha is not None:
            self.alpha = max(0.05, min(1.0, float(alpha)))

    def handle_mock_action(self, payload: Dict[str, Any]) -> None:
        pass

    def _update_channel(self, ch: int, value: Optional[float]) -> None:
        key = str(ch)
        if value is None or math.isnan(value):
            self.raw_channels[key] = None
            return
        self.raw_channels[key] = round(value, 3)
        prev = self.smooth_channels.get(key)
        if prev is None or self.alpha >= 0.99:
            self.smooth_channels[key] = round(value, 2)
        else:
            self.smooth_channels[key] = round(prev + self.alpha * (value - prev), 2)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "type": "telemetry",
            "version": BRIDGE_VERSION,
            "ts": round(time.time(), 3),
            "source": self.source_name,
            "connected": self.connected,
            "device": self.device_label,
            "serial": self.serial,
            "dataRateMs": self.data_rate_ms,
            "tcType": self.tc_type,
            "alpha": self.alpha,
            "channels": dict(self.smooth_channels),
            "rawChannels": dict(self.raw_channels),
            "ambient": round(self.ambient, 2) if self.ambient is not None else None,
            "errors": list(self.errors[-4:]),
        }


class MockPhidget1048Backend(BaseSensorBackend):
    """Realistic Ozturk 5kg 2xTC Phidget 1048 simulator (CH0=ET, CH1=BT)."""
    source_name = "mock"

    def __init__(self, channels: List[int], tc_type: str = "K", data_rate_ms: int = 32, alpha: float = 0.35) -> None:
        super().__init__(channels, tc_type, data_rate_ms, alpha)
        self.device_label = "Phidget 1048 Mock (USB 1048 Databridge 2xTC)"
        self.serial = 104800
        self.mode = "preheat"  # "preheat" | "charge_drop" | "roast"
        self.bt = 158.0
        self.et = 192.0
        self.gas_pct = 85.0
        self.damper_pct = 65.0
        self.roast_t = 0.0
        self.drop_ticks = 0
        self._last_t = time.monotonic()

    def start(self) -> None:
        self.connected = True
        self.ambient = 24.6
        self._last_t = time.monotonic()
        self._update_channel(0, self.bt)
        self._update_channel(1, self.et)

    def stop(self) -> None:
        self.connected = False

    def handle_mock_action(self, payload: Dict[str, Any]) -> None:
        action = payload.get("action")
        if "gasPct" in payload and payload["gasPct"] is not None:
            self.gas_pct = max(0.0, min(100.0, float(payload["gasPct"])))
        if "damperPct" in payload and payload["damperPct"] is not None:
            self.damper_pct = max(0.0, min(100.0, float(payload["damperPct"])))
        if action == "charge":
            self.mode = "charge_drop"
            self.drop_ticks = 0
            self.roast_t = 0.0
        elif action == "reset":
            self.mode = "preheat"
            self.bt = 158.0
            self.et = 192.0
            self.roast_t = 0.0

    def step(self) -> None:
        now = time.monotonic()
        dt = max(0.05, min(2.0, now - self._last_t))
        self._last_t = now

        if self.mode == "preheat":
            target_bt = 158.0 + (self.gas_pct - 60.0) * 0.08
            self.bt += (target_bt - self.bt) * 0.06 * dt
            target_et = self.bt + 34.0 + self.gas_pct * 0.10 - (self.damper_pct - 60.0) * 0.08
            self.et += (target_et - self.et) * 0.08 * dt
        elif self.mode == "charge_drop":
            # Rapid cooling for ~3.5s so PWA Auto-CHARGE triggers naturally
            self.bt -= 2.6 * dt
            self.et -= 1.2 * dt
            self.drop_ticks += dt
            if self.drop_ticks >= 3.5:
                self.mode = "roast"
                self.roast_t = 0.0
        elif self.mode == "roast":
            self.roast_t += dt
            t = self.roast_t
            if t < 80.0:
                tp_target = 99.0
                pull = -0.030 * (self.bt - tp_target) * math.exp(-t / 50.0) * 2.1
                gain = (0.048 + (self.gas_pct / 100.0) * 0.145) * (t / 80.0)
                self.bt += (pull + gain) * dt
            else:
                gas_drive = (self.gas_pct / 100.0) * 0.225
                damp_cool = ((self.damper_pct - 60.0) / 100.0) * 0.045
                drag = max(0.0, (self.bt - 100.0) / 140.0) * 0.085
                exo = 0.015 if 182.0 <= self.bt <= 192.0 else 0.0
                rate = max(0.03, 0.085 + gas_drive - damp_cool - drag + exo)
                self.bt += rate * dt
            et_target = self.bt + 22.0 + self.gas_pct * 0.28 - self.damper_pct * 0.12
            self.et += (et_target - self.et) * 0.08 * dt

        # Ozturk 5kg Phidget 1048 2xTC wiring: CH0=BT (원두), CH1=ET (배기)
        self._update_channel(0, self.bt + random.gauss(0, 0.05))
        self._update_channel(1, self.et + random.gauss(0, 0.08))
        self.ambient = 24.6 + random.gauss(0, 0.02)

    def snapshot(self) -> Dict[str, Any]:
        self.step()
        return super().snapshot()


class Phidget1048Backend(BaseSensorBackend):
    """Real Phidget 1048 (4-Input TemperatureSensor) backend using Phidget22."""
    source_name = "phidget1048"

    def __init__(self, channels: List[int], tc_type: str = "K", data_rate_ms: int = 32, alpha: float = 0.35) -> None:
        super().__init__(channels, tc_type, data_rate_ms, alpha)
        self.device_label = "Phidget 1048 (USB 1048 Databridge 2xTC)"
        self._sensors: Dict[int, Any] = {}
        self._ambient_sensor: Any = None
        self._attached_channels: Set[int] = set()
        self._phidget_mod: Any = None
        self._tc_enum: Any = None

    def _tc_enum_value(self, tc_type: str) -> Any:
        mapping = {
            "K": self._tc_enum.THERMOCOUPLE_TYPE_K,
            "J": self._tc_enum.THERMOCOUPLE_TYPE_J,
            "E": self._tc_enum.THERMOCOUPLE_TYPE_E,
            "T": self._tc_enum.THERMOCOUPLE_TYPE_T,
        }
        return mapping.get(tc_type.upper(), self._tc_enum.THERMOCOUPLE_TYPE_K)

    def _configure_sensor(self, ch: int, sensor: Any) -> None:
        try:
            sensor.setThermocoupleType(self._tc_enum_value(self.tc_type))
        except Exception as exc:
            self._record_error(f"CH{ch} setThermocoupleType failed: {exc}")
        try:
            min_ms = sensor.getMinDataInterval()
            max_ms = sensor.getMaxDataInterval()
            interval = max(min_ms, min(max_ms, self.data_rate_ms))
            sensor.setDataInterval(interval)
            self.data_rate_ms = interval
        except Exception as exc:
            self._record_error(f"CH{ch} setDataInterval failed: {exc}")
        try:
            sensor.setTemperatureChangeTrigger(0.0)
        except Exception:
            pass

    def _record_error(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        entry = f"[{ts}] {msg}"
        if not self.errors or self.errors[-1] != entry:
            self.errors.append(entry)
            self.errors = self.errors[-6:]

    def start(self) -> None:
        try:
            from Phidget22.Devices.TemperatureSensor import TemperatureSensor, ThermocoupleType
            from Phidget22.PhidgetException import PhidgetException
        except ImportError as exc:
            raise RuntimeError(
                "Phidget22 Python 패키지가 설치되어 있지 않습니다.\n"
                "먼저 `./bridge/setup_m1.sh`를 실행하거나, 장비 없이 테스트하려면 `--mock` 옵션을 사용하세요."
            ) from exc

        self._phidget_mod = TemperatureSensor
        self._tc_enum = ThermocoupleType

        for ch in self.channels:
            sensor = TemperatureSensor()
            sensor.setChannel(ch)

            def make_attach(c: int):
                def on_attach(dev: Any) -> None:
                    self._attached_channels.add(c)
                    self.connected = len(self._attached_channels) > 0
                    try:
                        self.serial = dev.getDeviceSerialNumber()
                        self.device_label = f"{dev.getDeviceName()} (#{self.serial})"
                    except Exception:
                        pass
                    self._configure_sensor(c, dev)
                    print(f"[Phidget1048] CH{c} attached (serial={self.serial}, {self.data_rate_ms}ms, {self.tc_type}-Type)", flush=True)
                return on_attach

            def make_detach(c: int):
                def on_detach(_dev: Any) -> None:
                    self._attached_channels.discard(c)
                    self.connected = len(self._attached_channels) > 0
                    self._update_channel(c, None)
                    print(f"[Phidget1048] CH{c} detached — waiting for USB reconnect...", flush=True)
                return on_detach

            def make_temp(c: int):
                def on_temp(_dev: Any, temperature: float) -> None:
                    self._update_channel(c, temperature)
                return on_temp

            def make_err(c: int):
                def on_err(_dev: Any, code: int, desc: str) -> None:
                    # 0x1002 = thermocouple open/unplugged on unused channel; keep bridge alive
                    self._update_channel(c, None)
                    self._record_error(f"CH{c} ({hex(code)}): {desc}")
                return on_err

            sensor.setOnAttachHandler(make_attach(ch))
            sensor.setOnDetachHandler(make_detach(ch))
            sensor.setOnTemperatureChangeHandler(make_temp(ch))
            sensor.setOnErrorHandler(make_err(ch))
            try:
                sensor.open()
            except PhidgetException as exc:
                self._record_error(f"CH{ch} open failed: {exc}")
            self._sensors[ch] = sensor

        # Cold-junction / onboard ambient temperature sensor is channel 4 on Phidget 1048
        try:
            amb = TemperatureSensor()
            amb.setChannel(4)

            def on_amb_attach(dev: Any) -> None:
                try:
                    dev.setDataInterval(500)
                    dev.setTemperatureChangeTrigger(0.0)
                except Exception:
                    pass

            def on_amb_temp(_dev: Any, temperature: float) -> None:
                self.ambient = temperature

            amb.setOnAttachHandler(on_amb_attach)
            amb.setOnTemperatureChangeHandler(on_amb_temp)
            amb.open()
            self._ambient_sensor = amb
        except Exception:
            self._ambient_sensor = None

    def apply_config(self, tc_type: Optional[str] = None, data_rate_ms: Optional[int] = None, alpha: Optional[float] = None) -> None:
        super().apply_config(tc_type=tc_type, data_rate_ms=data_rate_ms, alpha=alpha)
        for ch, sensor in self._sensors.items():
            if ch in self._attached_channels:
                self._configure_sensor(ch, sensor)

    def stop(self) -> None:
        for sensor in self._sensors.values():
            try:
                sensor.close()
            except Exception:
                pass
        if self._ambient_sensor is not None:
            try:
                self._ambient_sensor.close()
            except Exception:
                pass
        self._sensors.clear()
        self._attached_channels.clear()
        self.connected = False


# ==================== BRIDGE SERVER ====================

class RoastBridgeServer:
    def __init__(
        self,
        backend: BaseSensorBackend,
        host: str,
        port: int,
        hz: float,
        sync_dir: Optional[str] = None,
    ) -> None:
        self.backend = backend
        self.host = host
        self.port = port
        self.hz = max(0.5, min(10.0, hz))
        self.sync_dir, self.sync_mode = resolve_sync_dir(sync_dir)
        self.last_sync_ts: Optional[float] = None
        self.last_sync_report: Optional[str] = None
        self.last_sync_error: Optional[str] = None
        self.clients: Set[WSClient] = set()
        self._stop_event: Optional[asyncio.Event] = None

    def sync_status(self) -> Dict[str, Any]:
        return {
            "enabled": True,
            "mode": self.sync_mode,
            "dir": str(self.sync_dir),
            "lastSyncTs": self.last_sync_ts,
            "lastReport": self.last_sync_report,
            "lastError": self.last_sync_error,
        }

    def build_telemetry(self) -> Dict[str, Any]:
        snap = self.backend.snapshot()
        snap["sync"] = self.sync_status()
        return snap

    def _sync_save_blocking(
        self,
        db_text: Optional[str],
        report_filename: Optional[str],
        report_md: Optional[str],
        ecount_csv: Optional[str],
        batch_filename: Optional[str] = None,
        batch_json: Optional[str] = None,
        batch_prefix: Optional[str] = None,
    ) -> List[str]:
        written: List[str] = []
        self.sync_dir.mkdir(parents=True, exist_ok=True)
        reports_dir = self.sync_dir / "reports"
        batches_dir = self.sync_dir / "batches"
        exports_dir = self.sync_dir / "exports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        batches_dir.mkdir(parents=True, exist_ok=True)
        exports_dir.mkdir(parents=True, exist_ok=True)

        safe_prefix = sanitize_filename(batch_prefix, fallback="") if batch_prefix else ""

        if db_text is not None:
            db_path = self.sync_dir / "roast_cockpit_db.json"
            if db_path.exists():
                try:
                    prev_path = self.sync_dir / "roast_cockpit_db.prev.json"
                    atomic_write_text(prev_path, db_path.read_text(encoding="utf-8"))
                except Exception:
                    pass
            atomic_write_text(db_path, db_text)
            written.append("roast_cockpit_db.json")

        if batch_json is not None and batch_filename:
            safe_batch = sanitize_filename(batch_filename, fallback="roast_batch.json")
            if not safe_batch.lower().endswith(".json"):
                safe_batch += ".json"
            if safe_prefix and safe_batch.startswith(safe_prefix):
                for old in batches_dir.iterdir():
                    if old.is_file() and old.name.startswith(safe_prefix) and old.name.lower().endswith(".json") and old.name != safe_batch:
                        try:
                            old.unlink()
                        except Exception:
                            pass
            atomic_write_text(batches_dir / safe_batch, batch_json)
            written.append(f"batches/{safe_batch}")

        if report_md is not None and report_filename:
            safe_name = sanitize_filename(report_filename, fallback="roast_report.md")
            if not safe_name.lower().endswith(".md"):
                safe_name += ".md"
            if safe_prefix and safe_name.startswith(safe_prefix):
                for old in reports_dir.iterdir():
                    if old.is_file() and old.name.startswith(safe_prefix) and old.name.lower().endswith(".md") and old.name != safe_name:
                        try:
                            old.unlink()
                        except Exception:
                            pass
            atomic_write_text(reports_dir / safe_name, report_md)
            written.append(f"reports/{safe_name}")
            self.last_sync_report = safe_name

        if ecount_csv is not None:
            atomic_write_text(exports_dir / "ecount_latest.csv", ecount_csv)
            written.append("exports/ecount_latest.csv")

        self.last_sync_ts = round(time.time(), 3)
        self.last_sync_error = None
        return written

    def _sync_load_blocking(self) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
        db_path = self.sync_dir / "roast_cockpit_db.json"
        if not db_path.exists():
            return False, None, None
        raw = db_path.read_text(encoding="utf-8")
        parsed = json.loads(raw)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("batches"), list):
            raise ValueError("roast_cockpit_db.json 형식이 올바르지 않습니다.")
        return True, parsed, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(db_path.stat().st_mtime))

    def _sync_list_batches_blocking(self) -> List[Dict[str, Any]]:
        batches_dir = self.sync_dir / "batches"
        if not batches_dir.exists():
            return []
        entries: List[Tuple[float, Dict[str, Any]]] = []
        for p in batches_dir.iterdir():
            if not p.is_file():
                continue
            low = p.name.lower()
            if not (low.endswith(".json") or low.endswith(".alog")):
                continue
            if p.name.startswith("."):
                continue
            try:
                st = p.stat()
                entries.append(
                    (
                        st.st_mtime,
                        {
                            "name": p.name,
                            "size": st.st_size,
                            "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                        },
                    )
                )
            except OSError:
                continue
        entries.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in entries[:200]]

    def _sync_read_batch_blocking(self, filename: str) -> Tuple[str, str]:
        safe_name = sanitize_filename(filename, fallback="")
        if not safe_name:
            raise ValueError("잘못된 파일명입니다.")
        low = safe_name.lower()
        if not (low.endswith(".json") or low.endswith(".alog")):
            raise ValueError(".json 또는 .alog 파일만 열 수 있습니다.")
        batches_dir = (self.sync_dir / "batches").resolve()
        target = (batches_dir / safe_name).resolve()
        if target.parent != batches_dir or not target.is_file():
            raise FileNotFoundError(f"파일을 찾을 수 없습니다: {safe_name}")
        return safe_name, target.read_text(encoding="utf-8")

    async def handle_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = str(writer.get_extra_info("peername"))
        try:
            raw_req = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except Exception:
            writer.close()
            return

        lines = raw_req.decode("latin-1", errors="replace").split("\r\n")
        if not lines:
            writer.close()
            return

        req_parts = lines[0].split(" ")
        method = req_parts[0].upper() if len(req_parts) >= 1 else "GET"
        path = req_parts[1] if len(req_parts) >= 2 else "/"

        headers: Dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        upgrade = headers.get("upgrade", "").lower()
        ws_key = headers.get("sec-websocket-key", "")

        # Plain HTTP health endpoint
        if upgrade != "websocket" or not ws_key:
            if method == "OPTIONS":
                resp = (
                    "HTTP/1.1 204 No Content\r\n"
                    "Access-Control-Allow-Origin: *\r\n"
                    "Access-Control-Allow-Methods: GET, OPTIONS\r\n"
                    "Connection: close\r\n\r\n"
                )
                writer.write(resp.encode("ascii"))
                await writer.drain()
                writer.close()
                return

            body = json.dumps(
                {
                    "ok": True,
                    "service": "roast-cockpit-phidget-bridge",
                    "version": BRIDGE_VERSION,
                    "arch": platform.machine(),
                    "python": platform.python_version(),
                    "path": path,
                    "clients": len(self.clients),
                    "sync": self.sync_status(),
                    "telemetry": self.build_telemetry(),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            resp = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii") + body
            writer.write(resp)
            await writer.drain()
            writer.close()
            return

        # RFC 6455 WebSocket handshake
        accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()).decode("ascii")
        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        writer.write(handshake.encode("ascii"))
        await writer.drain()

        client = WSClient(reader, writer, peer)
        self.clients.add(client)
        print(f"[Bridge] PWA client connected: {peer} (total={len(self.clients)})", flush=True)

        try:
            # Send immediate initial telemetry frame (includes sync capabilities)
            await client.send_text(json.dumps(self.build_telemetry(), ensure_ascii=False))
            while not client.closed:
                msg = await client.recv_message()
                if msg is None:
                    break
                await self.handle_client_command(client, msg)
        except Exception as exc:
            print(f"[Bridge] Client error ({peer}): {exc}", flush=True)
        finally:
            self.clients.discard(client)
            await client.close()
            print(f"[Bridge] PWA client disconnected: {peer} (total={len(self.clients)})", flush=True)

    async def handle_client_command(self, client: WSClient, raw: str) -> None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(data, dict):
            return

        cmd = data.get("cmd")
        if cmd == "ping":
            await client.send_text(json.dumps({"type": "pong", "ts": round(time.time(), 3)}))
        elif cmd == "set_config":
            self.backend.apply_config(
                tc_type=data.get("tcType"),
                data_rate_ms=data.get("dataRateMs"),
                alpha=data.get("alpha"),
            )
            ack = {
                "type": "config_ack",
                "tcType": self.backend.tc_type,
                "dataRateMs": self.backend.data_rate_ms,
                "alpha": self.backend.alpha,
            }
            await client.send_text(json.dumps(ack))
            print(
                f"[Bridge] Config updated -> tcType={self.backend.tc_type}, "
                f"dataRateMs={self.backend.data_rate_ms}, alpha={self.backend.alpha}",
                flush=True,
            )
        elif cmd == "mock_action":
            self.backend.handle_mock_action(data)
        elif cmd == "system_alarm":
            title = str(data.get("title") or "ROAST COCKPIT")[:80]
            message = str(data.get("message") or "로스팅 알람")[:220]
            sound = str(data.get("sound") or "Glass")
            if sound not in MACOS_SYSTEM_SOUNDS:
                sound = "Glass"
            speak = bool(data.get("speak", False))
            delivered, reason = await self._dispatch_system_alarm(title, message, sound, speak)
            await client.send_text(
                json.dumps(
                    {
                        "type": "alarm_ack",
                        "delivered": delivered,
                        "reason": reason,
                        "title": title,
                        "sound": sound,
                    },
                    ensure_ascii=False,
                )
            )
        elif cmd == "sync_save":
            reason = str(data.get("reason") or "auto")[:40]
            db_val = data.get("dbJson")
            if isinstance(db_val, dict):
                db_text: Optional[str] = json.dumps(db_val, ensure_ascii=False, indent=2)
            elif isinstance(db_val, str):
                db_text = db_val
            else:
                db_text = None
            report_filename = data.get("reportFilename")
            report_md = data.get("reportMd") if isinstance(data.get("reportMd"), str) else None
            ecount_csv = data.get("ecountCsv") if isinstance(data.get("ecountCsv"), str) else None
            batch_filename = data.get("batchFilename")
            batch_val = data.get("batchJson")
            if isinstance(batch_val, dict):
                batch_json: Optional[str] = json.dumps(batch_val, ensure_ascii=False, indent=2)
            elif isinstance(batch_val, str):
                batch_json = batch_val
            else:
                batch_json = None
            batch_prefix = data.get("batchPrefix")

            loop = asyncio.get_running_loop()
            try:
                written = await loop.run_in_executor(
                    None,
                    self._sync_save_blocking,
                    db_text,
                    str(report_filename) if report_filename else None,
                    report_md,
                    ecount_csv,
                    str(batch_filename) if batch_filename else None,
                    batch_json,
                    str(batch_prefix) if batch_prefix else None,
                )
                print(
                    f"[AutoSync] ({reason}) wrote {', '.join(written)} -> {self.sync_dir}",
                    flush=True,
                )
                await client.send_text(
                    json.dumps(
                        {
                            "type": "sync_ack",
                            "ok": True,
                            "reason": reason,
                            "mode": self.sync_mode,
                            "dir": str(self.sync_dir),
                            "files": written,
                            "ts": self.last_sync_ts,
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception as exc:
                self.last_sync_error = str(exc)
                print(f"[AutoSync] ERROR ({reason}): {exc}", flush=True)
                await client.send_text(
                    json.dumps(
                        {
                            "type": "sync_ack",
                            "ok": False,
                            "reason": reason,
                            "mode": self.sync_mode,
                            "dir": str(self.sync_dir),
                            "error": str(exc),
                        },
                        ensure_ascii=False,
                    )
                )
        elif cmd == "sync_load":
            loop = asyncio.get_running_loop()
            try:
                exists, parsed, mtime = await loop.run_in_executor(None, self._sync_load_blocking)
                await client.send_text(
                    json.dumps(
                        {
                            "type": "sync_db",
                            "ok": True,
                            "exists": exists,
                            "mode": self.sync_mode,
                            "dir": str(self.sync_dir),
                            "mtime": mtime,
                            "db": parsed,
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception as exc:
                await client.send_text(
                    json.dumps(
                        {
                            "type": "sync_db",
                            "ok": False,
                            "exists": False,
                            "dir": str(self.sync_dir),
                            "error": str(exc),
                        },
                        ensure_ascii=False,
                    )
                )
        elif cmd == "sync_list_batches":
            loop = asyncio.get_running_loop()
            try:
                files = await loop.run_in_executor(None, self._sync_list_batches_blocking)
                await client.send_text(
                    json.dumps(
                        {
                            "type": "sync_batches",
                            "ok": True,
                            "mode": self.sync_mode,
                            "dir": str(self.sync_dir / "batches"),
                            "files": files,
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception as exc:
                await client.send_text(
                    json.dumps(
                        {
                            "type": "sync_batches",
                            "ok": False,
                            "mode": self.sync_mode,
                            "dir": str(self.sync_dir / "batches"),
                            "files": [],
                            "error": str(exc),
                        },
                        ensure_ascii=False,
                    )
                )
        elif cmd == "sync_read_batch":
            fname = str(data.get("filename") or "")
            loop = asyncio.get_running_loop()
            try:
                safe_name, text = await loop.run_in_executor(None, self._sync_read_batch_blocking, fname)
                await client.send_text(
                    json.dumps(
                        {
                            "type": "sync_batch_file",
                            "ok": True,
                            "name": safe_name,
                            "content": text,
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception as exc:
                await client.send_text(
                    json.dumps(
                        {
                            "type": "sync_batch_file",
                            "ok": False,
                            "name": fname,
                            "error": str(exc),
                        },
                        ensure_ascii=False,
                    )
                )
        elif cmd == "open_sync_folder":
            opened = False
            err_msg = None
            try:
                self.sync_dir.mkdir(parents=True, exist_ok=True)
                if platform.system() == "Darwin":
                    proc = await asyncio.create_subprocess_exec(
                        "open", str(self.sync_dir),
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    asyncio.create_task(proc.wait())
                    opened = True
                else:
                    err_msg = f"non-macos ({platform.system()})"
            except Exception as exc:
                err_msg = str(exc)
            await client.send_text(
                json.dumps(
                    {
                        "type": "open_folder_ack",
                        "ok": opened,
                        "dir": str(self.sync_dir),
                        "error": err_msg,
                    },
                    ensure_ascii=False,
                )
            )

    async def _dispatch_system_alarm(self, title: str, message: str, sound: str, speak: bool) -> Tuple[bool, str]:
        """Fire native macOS Notification Center banner + system sound + optional speech (non-blocking)."""
        print(f"[SystemAlarm] {title} | {message} (sound={sound}, speak={speak})", flush=True)
        if platform.system() != "Darwin":
            return False, f"non-macos ({platform.system()})"

        # Use AppleScript argv passing so title/message never touch shell interpolation
        script = (
            "on run argv\n"
            "  set notifMsg to item 1 of argv\n"
            "  set notifTitle to item 2 of argv\n"
            "  set notifSound to item 3 of argv\n"
            "  display notification notifMsg with title notifTitle sound name notifSound\n"
            "end run"
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                "osascript", "-e", script, message, title, sound,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            asyncio.create_task(proc.wait())

            # Play crisp system .aiff alert tone reliably even when Do Not Disturb banners are quiet
            sound_path = f"/System/Library/Sounds/{sound}.aiff"
            try:
                p_sound = await asyncio.create_subprocess_exec(
                    "afplay", sound_path,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                asyncio.create_task(p_sound.wait())
            except FileNotFoundError:
                pass

            if speak:
                try:
                    p_say = await asyncio.create_subprocess_exec(
                        "say", message,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    asyncio.create_task(p_say.wait())
                except FileNotFoundError:
                    pass
            return True, "macos-native"
        except Exception as exc:
            return False, str(exc)

    async def broadcast_loop(self) -> None:
        period = 1.0 / self.hz
        while not self._stop_event.is_set():
            if self.clients:
                frame = json.dumps(self.build_telemetry(), ensure_ascii=False)
                dead: List[WSClient] = []
                for client in list(self.clients):
                    try:
                        await client.send_text(frame)
                    except Exception:
                        dead.append(client)
                for client in dead:
                    self.clients.discard(client)
                    await client.close()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=period)
            except asyncio.TimeoutError:
                pass

    async def run(self) -> None:
        self._stop_event = asyncio.Event()
        self.backend.start()
        server = await asyncio.start_server(self.handle_connection, self.host, self.port)
        print("============================================================", flush=True)
        print(f" ROAST COCKPIT Phidget 1048 WebSocket Bridge v{BRIDGE_VERSION}", flush=True)
        print(f" Arch      : {platform.machine()} / Python {platform.python_version()}", flush=True)
        print(f" Mode      : {self.backend.source_name.upper()} ({self.backend.device_label})", flush=True)
        print(f" WebSocket : ws://{self.host}:{self.port}", flush=True)
        print(f" Health    : http://{self.host}:{self.port}/health", flush=True)
        print(f" AutoSync  : [{self.sync_mode.upper()}] {self.sync_dir}", flush=True)
        print(f" Settings  : channels={self.backend.channels}, tcType={self.backend.tc_type}, "
              f"dataRate={self.backend.data_rate_ms}ms, stream={self.hz}Hz", flush=True)
        print("============================================================", flush=True)

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop_event.set)
            except NotImplementedError:
                pass

        broadcaster = asyncio.create_task(self.broadcast_loop())
        try:
            await self._stop_event.wait()
        finally:
            broadcaster.cancel()
            try:
                await broadcaster
            except asyncio.CancelledError:
                pass
            for client in list(self.clients):
                await client.send_close()
            server.close()
            await server.wait_closed()
            self.backend.stop()
            print("[Bridge] Stopped cleanly.", flush=True)


def parse_channels(raw: str) -> List[int]:
    out: List[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        val = int(part)
        if 0 <= val <= 3 and val not in out:
            out.append(val)
    return out or [0, 1]


def main() -> int:
    parser = argparse.ArgumentParser(description="ROAST COCKPIT Phidget 1048 WebSocket Sensor Bridge")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="WebSocket port (default: 8765)")
    parser.add_argument("--hz", type=float, default=2.0, help="WebSocket broadcast rate in Hz (default: 2.0)")
    parser.add_argument("--channels", default="0,1", help="Phidget 1048 channels to open (default: 0,1)")
    parser.add_argument("--tc-type", default="K", choices=TC_TYPE_NAMES, help="Thermocouple type (default: K)")
    parser.add_argument("--data-rate", type=int, default=32, help="Phidget 1048 data interval in ms (default: 32)")
    parser.add_argument("--alpha", type=float, default=0.35, help="EMA smoothing factor 0.05..1.0 (default: 0.35)")
    parser.add_argument("--sync-dir", default=None, help="Override unattended auto-sync folder (default: iCloud Drive/ROAST_COCKPIT_v2 on macOS)")
    parser.add_argument("--mock", action="store_true", help="Run realistic mock Phidget 1048 stream (no USB hardware needed)")
    args = parser.parse_args()

    channels = parse_channels(args.channels)
    if args.mock:
        backend: BaseSensorBackend = MockPhidget1048Backend(
            channels=channels, tc_type=args.tc_type, data_rate_ms=args.data_rate, alpha=args.alpha
        )
    else:
        backend = Phidget1048Backend(
            channels=channels, tc_type=args.tc_type, data_rate_ms=args.data_rate, alpha=args.alpha
        )

    bridge = RoastBridgeServer(
        backend=backend,
        host=args.host,
        port=args.port,
        hz=args.hz,
        sync_dir=args.sync_dir,
    )
    try:
        asyncio.run(bridge.run())
    except RuntimeError as exc:
        print(f"\n[ERROR] {exc}\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
