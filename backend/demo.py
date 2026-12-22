"""演示模式：不连蓝牙，用模拟数据驱动界面与 API 冒烟测试。

仅在启动参数 --demo 或环境变量 CUKTECH_WIDGET_DEMO=1 时使用。
不读写 config.json（内存设备），不会碰真实硬件。
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import time

log = logging.getLogger("cuktech.demo")

DEMO_DEVICE = {
    "id": "demo10u",
    "name": "10 号 Ultra（演示）",
    "model": "njcuk.fitting.ad1204",
    "mac": "AA:BB:CC:DD:EE:FF",
    "token": "00" * 12,
    "ble_key": "00" * 16,
    "did": "demo.10u",
    "demo": True,
}

DEFAULT_PROPS = {
    5: 1, 6: 2, 7: 0, 8: 0, 9: 0, 10: 0, 11: 0, 12: 0,
    13: 1, 15: 0, 16: 0x0F, 19: 1, 20: 0, 21: 0x03030F0F,
}


class DemoSession:
    """接口与 session.DeviceSession 对齐的内存模拟会话。"""

    def __init__(self, config: dict, events=None):
        self.config = dict(config)
        if not self.config.get("id"):
            self.config["id"] = "demo10u"
        self.events = events
        self.loop = None
        self.ctrl = None  # 模拟环境没有真实控制器；Manager 仅以 phase 判定
        self.phase = "idle"
        self.phase_detail = ""
        self.props: dict[int, int] = dict(DEFAULT_PROPS)
        self.ports: dict[int, dict] = {}
        self.device_info = {
            "model": self.config.get("model", ""),
            "name": self.config.get("name", ""),
            "fw": "2.1.2_0073-demo",
        }
        self._started = False
        self._stop: asyncio.Event | None = None
        self._t0 = time.monotonic()
        self._seed = random.Random(20261221)
        self._touch_until = 0.0
        self._sim: dict[int, dict] = {}      # 模拟注入：piid -> {voltage, current, until}
        self._update_ports()

    # ---- 生命周期 ----
    def start(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._stop = asyncio.Event()
        self._started = True
        try:
            self.loop.run_until_complete(self._run())
        finally:
            try:
                self.loop.close()
            except Exception:  # noqa: BLE001
                pass

    def request_stop(self) -> None:
        if self.loop is not None and self._started and self._stop is not None:
            try:
                self.loop.call_soon_threadsafe(self._stop.set)
            except RuntimeError:
                pass

    def request_reconnect(self) -> None:
        self._touch_until = time.monotonic() + 1.2

    async def _run(self) -> None:
        self.phase = "connecting"
        self.phase_detail = self.config.get("mac", "")
        await asyncio.sleep(0.8)
        self.phase = "authenticating"
        await asyncio.sleep(0.5)
        self.phase = "ready"
        self.phase_detail = ""
        while self._stop is not None and not self._stop.is_set():
            self._update_ports()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=0.8)
            except asyncio.TimeoutError:
                pass
        self.phase = "stopped"

    # ---- 模拟数据 ----
    def _update_ports(self) -> None:
        t = time.monotonic() - self._t0
        mask = int(self.props.get(16, 0x0F))
        if time.monotonic() < self._touch_until:
            self.phase = "reconnecting"
            self.phase_detail = "手动重连中…"
            for piid in (1, 2, 3, 4):
                self.ports[piid] = {"voltage": 0.0, "current": 0.0, "power": 0.0,
                                    "active": False, "protocol": "idle"}
            return
        if self._started and self.phase == "reconnecting":
            self.phase = "ready"
            self.phase_detail = ""

        # 清理过期的模拟注入
        now_m = time.monotonic()
        for k in [k for k, v in self._sim.items() if now_m >= v["until"]]:
            self._sim.pop(k, None)

        spec = {
            1: dict(v=20.0, a=2.62, wob=0.10, proto="PD",  active=True),
            2: dict(v=0.0,  a=0.0,  wob=0.0,  proto="idle", active=False),
            3: dict(v=9.0,  a=1.85, wob=0.14, proto="QC",  active=True),
            4: dict(v=0.0,  a=0.0,  wob=0.0,  proto="idle", active=False),
        }
        for piid, sp in spec.items():
            enabled = bool(mask & (1 << (piid - 1)))
            sim = self._sim.get(piid)
            if enabled and sim is not None:
                # 模拟「卡在高压、几乎空载」的故障端口：读数来自注入，电流不波动
                v = round(float(sim["voltage"]), 1)
                a = round(float(sim["current"]), 1)
                self.ports[piid] = {
                    "voltage": v, "current": a, "power": round(v * a, 1), "active": True,
                    "protocol": "PD" if v >= 15.0 else ("QC" if v >= 8.5 else "5V"),
                    "status_raw": 1, "_raw_code": "0x00",
                    "_proto_num": 7 if v >= 15.0 else 3,
                }
            elif enabled and sp["active"]:
                wob = math.sin(t * 0.9 + piid * 1.7) * sp["wob"]
                a = max(0.05, sp["a"] + wob)
                v = sp["v"] + (0.02 * math.sin(t * 0.5 + piid) if sp["v"] > 1 else 0.0)
                v = round(v, 1)
                a = round(a, 1)
                p = round(v * a, 1)
                self.ports[piid] = {
                    "voltage": v, "current": a, "power": p, "active": True,
                    "protocol": sp["proto"], "status_raw": 1, "_raw_code": "0x00",
                    "_proto_num": 7 if sp["proto"] == "PD" else 3,
                }
            else:
                self.ports[piid] = {
                    "voltage": 0.0, "current": 0.0, "power": 0.0, "active": False,
                    "protocol": "idle", "status_raw": 0, "_raw_code": "0x00",
                    "_proto_num": None,
                }

    # ---- 模拟注入（仅演示模式，用来演练过压防护） ----
    def simulate(self, port: str, voltage: float, current: float, seconds: float = 8.0) -> None:
        piid = {"c1": 1, "c2": 2, "c3": 3, "a": 4}[port]
        self._sim[piid] = {
            "voltage": float(voltage), "current": float(current),
            "until": time.monotonic() + float(seconds),
        }
        self._update_ports()

    # ---- 与真实会话一致的命令接口 ----
    async def set_prop(self, piid: int, value: int) -> dict:
        piid, value = int(piid), int(value)
        await asyncio.sleep(0.12)
        self.props[piid] = value
        self._update_ports()
        return {"value": value, "ok": True, "demo": True}

    async def refresh_ports(self) -> None:
        self._update_ports()
