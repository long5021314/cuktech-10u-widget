"""充满自动停：高电压口长时间空载（0A）→ 自动关闭该端口。

场景
----
笔记本 / 手机用 20V 档充电，充满或进入待机后就不再取电，端口会维持「20V / 0A」。
如果整夜插着，对电池不算好，也容易让人以为还在充。本模块在检测到：

    端口处于「开启」状态，且该口在 ports 列表里（v0.6.0 起各口独立开关），且
    电压 >= voltage（默认 15.0 V）
    电流 <= 0.05 A（遥测步进 0.1A，即 0A 空载）
    并持续 minutes 分钟（默认 10 分钟）

时，自动清掉该端口位（PIID 16），并记一条事件。与过压防护（guard.py）互不干扰：
- 过压防护处理的是「高压 + 非零小电流」的误插小设备场景；
- 充满自动停处理的是「高压 + 0A 空载」长时间不动（已充满 / 待机）；
- 低压口（5V 等）即使 0A 也不计时，避免把空插着的口误关掉。

分口独立开关（v0.6.0）：配置里 `ports` 是勾选启用自动停的端口列表
（如 ["c1","c2","c3","a"]，默认四口全选）；取消某个口即该口不计时/不触发。
旧版配置没有 `ports` 字段时按「四口全开」处理，行为与 v0.5.0 一致。

本模块只做纯逻辑与状态记录；Manager 的巡检线程每 0.2 秒调用 tick()，
拿到需要切断的端口后另起线程写入，再调用 finish_trip() 记录结果。
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import Any, Optional

from .guard import GUARD_PORT_META, GUARD_PORTS

MIN_IDLE_CURRENT = 0.05     # 低于此视作 0A 空载（遥测步进 0.1A）

DEFAULT_AUTOSTOP: dict[str, Any] = {
    "enabled": True,        # 总开关：关闭后所有口都不计时
    "minutes": 10.0,        # 空载持续时间（分钟）
    "voltage": 15.0,        # 判定电压阈值（V，≥）；低压口不计时
    "ports": ["c1", "c2", "c3", "a"],  # 分口独立开关：只对这些口计时（默认四口全选）
}

AUTOSTOP_LIMITS = {
    "minutes": (0.05, 720.0, 2),   # 0.05 分钟 = 3 秒（仅测试/调试用；界面给 5/10/20/30 分）
    "voltage": (5.0, 20.0, 1),
}
AUTOSTOP_KEYS = ("enabled", "minutes", "voltage", "ports")
MAX_EVENTS = 20
VIEW_EVENTS = 6


class AutoStopConfigError(ValueError):
    """充满自动停配置非法（消息可直接展示给用户）。"""


def _to_float(value: Any, key: str) -> float:
    if isinstance(value, bool):
        raise AutoStopConfigError(f"{key} 必须是数字")
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise AutoStopConfigError(f"{key} 必须是数字") from None
    if f != f or f in (float("inf"), float("-inf")):
        raise AutoStopConfigError(f"{key} 必须是有限数字")
    return f


def _norm_ports(value: Any) -> list[str]:
    """把端口列表/逗号字符串整理成合法去重列表（允许空列表 = 没有口自动停）。"""
    if isinstance(value, str):
        raw = [x for x in re.split(r"[,\s，]+", value.strip().lower()) if x]
    elif isinstance(value, (list, tuple)):
        raw = list(value)
    else:
        raise AutoStopConfigError("ports 必须是端口列表，如 [\"c1\", \"c2\"]")
    out: list[str] = []
    for x in raw:
        s = str(x).strip().lower()
        if s not in GUARD_PORTS:
            raise AutoStopConfigError(f"端口只能是 c1 / c2 / c3 / a（收到 {x!r}）")
        if s not in out:
            out.append(s)
    return out


def apply_updates(current: dict, updates: Any) -> dict:
    """校验并合并更新，返回新配置；不修改入参。非法时抛 AutoStopConfigError。"""
    if not isinstance(updates, dict) or not updates:
        raise AutoStopConfigError("请求体必须是非空 JSON 对象")
    unknown = [k for k in updates if k not in AUTOSTOP_KEYS]
    if unknown:
        raise AutoStopConfigError(
            f"未知字段：{', '.join(map(str, unknown))}（可改：{', '.join(AUTOSTOP_KEYS)}）"
        )
    cur_ports = current.get("ports")
    if not isinstance(cur_ports, (list, tuple)):
        cur_ports = DEFAULT_AUTOSTOP["ports"]
    out = {
        "enabled": bool(current.get("enabled", DEFAULT_AUTOSTOP["enabled"])),
        "minutes": float(current.get("minutes", DEFAULT_AUTOSTOP["minutes"])),
        "voltage": float(current.get("voltage", DEFAULT_AUTOSTOP["voltage"])),
        "ports": list(cur_ports),
    }
    if "enabled" in updates:
        if not isinstance(updates["enabled"], bool):
            raise AutoStopConfigError("enabled 必须是 true 或 false")
        out["enabled"] = updates["enabled"]
    if "ports" in updates:
        out["ports"] = _norm_ports(updates["ports"])
    for key, (lo, hi, nd) in AUTOSTOP_LIMITS.items():
        if key in updates:
            f = _to_float(updates[key], key)
            if not (lo <= f <= hi):
                raise AutoStopConfigError(f"{key} 超出范围 {lo}~{hi}（收到 {updates[key]}）")
            out[key] = round(f, nd)
    return out


def normalize_autostop(raw: Any) -> dict[str, Any]:
    """把（可能缺失或损坏的）配置整理成合法结构；坏字段退回默认值，不抛异常。

    旧版配置没有 `ports` 时默认四口全开（保持 v0.5.0 行为）。
    """
    out = {
        "enabled": bool(DEFAULT_AUTOSTOP["enabled"]),
        "minutes": float(DEFAULT_AUTOSTOP["minutes"]),
        "voltage": float(DEFAULT_AUTOSTOP["voltage"]),
        "ports": list(DEFAULT_AUTOSTOP["ports"]),
    }
    if not isinstance(raw, dict):
        return out
    for key in AUTOSTOP_KEYS:
        if key in raw:
            try:
                out = apply_updates(out, {key: raw[key]})
            except AutoStopConfigError:
                pass
    return out


def rule_matches(voltage: float, current: float, cfg: dict) -> bool:
    """当前读数是否满足「高压 + 0A 空载」条件（不含持续时间）。"""
    if voltage < cfg["voltage"] - 1e-9:
        return False
    return current <= MIN_IDLE_CURRENT + 1e-9


class _DevState:
    __slots__ = ("pending", "events", "seq", "trips", "tripping")

    def __init__(self) -> None:
        self.pending: dict[str, float] = {}      # port -> 条件首次成立的 monotonic 时刻
        self.events: deque[dict] = deque(maxlen=MAX_EVENTS)
        self.seq = 0
        self.trips = 0
        self.tripping: set[str] = set()


class AutoStopMonitor:
    """运行态：记录各设备的空载计时、事件历史。线程安全。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._states: dict[str, _DevState] = {}

    def _state(self, dev_id: str) -> _DevState:
        st = self._states.get(dev_id)
        if st is None:
            st = _DevState()
            self._states[dev_id] = st
        return st

    def tick(self, dev_id: str, cfg: dict, phase: Optional[str],
             mask: Optional[int], ports: dict, now: Optional[float] = None) -> list[dict]:
        """评估一台设备，返回需要立刻关闭的端口列表。"""
        now = time.monotonic() if now is None else now
        with self._lock:
            st = self._state(dev_id)
            if not cfg.get("enabled") or phase != "ready" or not isinstance(mask, int):
                st.pending.clear()
                return []
            trips: list[dict] = []
            watch = list(cfg.get("ports") or [])
            for port in list(st.pending):
                if port not in watch:
                    st.pending.pop(port, None)
            hold_sec = float(cfg["minutes"]) * 60.0
            for port in watch:
                meta = GUARD_PORT_META[port]
                if not ((mask >> meta["bit"]) & 1):
                    st.pending.pop(port, None)
                    continue
                d = ports.get(meta["piid"])
                if not isinstance(d, dict):
                    st.pending.pop(port, None)
                    continue
                v = float(d.get("voltage") or 0.0)
                a = float(d.get("current") or 0.0)
                if not rule_matches(v, a, cfg):
                    st.pending.pop(port, None)
                    continue
                t0 = st.pending.setdefault(port, now)
                elapsed = now - t0
                if elapsed >= hold_sec - 1e-9 and port not in st.tripping:
                    st.tripping.add(port)
                    st.pending.pop(port, None)
                    trips.append({
                        "port": port, "voltage": round(v, 1), "current": round(a, 1),
                        "elapsed": round(elapsed, 1),
                    })
            return trips

    def finish_trip(self, dev_id: str, port: str, ok: bool, error: str,
                    voltage: float, current: float, elapsed: float) -> dict:
        """写入结果回填（ok=True 表示端口已成功关闭）。返回事件记录。"""
        with self._lock:
            st = self._state(dev_id)
            st.tripping.discard(port)
            st.seq += 1
            if ok:
                st.trips += 1
            ev = {
                "seq": st.seq,
                "ts": round(time.time(), 3),
                "port": port,
                "voltage": round(float(voltage), 1),
                "current": round(float(current), 1),
                "elapsed": round(float(elapsed), 1),
                "ok": bool(ok),
                "error": str(error or ""),
            }
            st.events.append(ev)
            return dict(ev)

    def drop_pending(self, dev_id: str) -> None:
        """配置变更后清掉计时（不丢事件历史）。"""
        with self._lock:
            st = self._states.get(dev_id)
            if st is not None:
                st.pending.clear()

    def forget(self, dev_id: str) -> None:
        with self._lock:
            self._states.pop(dev_id, None)

    def view(self, dev_id: str, cfg: dict, phase: Optional[str],
             now: Optional[float] = None) -> dict:
        now = time.monotonic() if now is None else now
        with self._lock:
            st = self._states.get(dev_id)
            active = bool(cfg.get("enabled")) and phase == "ready"
            watch = list(cfg.get("ports") or [])
            pending: dict[str, float] = {}
            if st is not None and active:
                for port, t0 in st.pending.items():
                    if port in watch:
                        pending[port] = round(max(0.0, now - t0), 1)
            events = list(reversed(st.events))[:VIEW_EVENTS] if st is not None else []
            return {
                "active": active,
                "pending": pending,
                "trips": st.trips if st is not None else 0,
                "seq": st.seq if st is not None else 0,
                "events": [dict(e) for e in events],
            }
