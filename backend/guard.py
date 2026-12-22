"""过压防护（防「小电流设备被卡在 20V」的自动断电看门狗）。

背景
----
酷态科 10 号 Ultra（AD1204U / njcuk.fitting.ad1204）在旧固件（如 2.1.2_0073）
上存在极低概率的协议芯片不响应问题：端口未经协商就可能维持在最高 20V
（空载时电压也不归零），此时接入耳机、键盘、鼠标等低压设备有被烧毁的风险。
官方已在 2.1.2_0079 固件中修复 —— 升级固件才是根治，本模块只是软件侧兜底。

判定规则（每个设备独立配置，存于 config.json 的 device["guard"]）
--------------------------------------------------------------------
端口处于「开启」状态，且同时满足：
  - 电压 >= voltage（默认 15.0 V）
  - 0 < 电流 <= current（默认 0.2 A，遥测分辨率 0.1 A）
并持续 hold 秒（默认 1.0 秒）→ 判定为「小电流设备插在高压口上」，自动清端口位（PIID 16）。

注意：电流读数为 0.0A 的空载**不触发**。笔记本 / 手机在 20V 档充满、睡眠或暂停取电时
常见「20V / 0A」，这是正常的 PD 保持电压，空载本身不会烧任何设备；只有真有设备在取电
（出现非零小电流）时才会在 hold 秒内被切断。

严格模式（strict，默认关）：只接小电流设备的端口可以打开 —— 只要电压
>= voltage 并持续 hold 秒就切断，不看电流。用于覆盖「端口卡在 20V 且
设备已经在上边取电（电流高于阈值）」的情况；代价是该口不能再用 15V+
给手机/笔记本快充（会被当成异常切掉）。

误触发说明：正在用 15/20V 充电的手机、笔记本在低功率涓流（非零但 <= 阈值）
时仍会被判定并切断；持续 0A 空载（充满待机）不会。监控端口建议只勾选接
小电流设备的口；不想被切的口不要勾。

本模块只做纯逻辑与状态记录，不直接碰 BLE：Manager 的巡检线程调用 tick()，
拿到需要切断的端口后另起线程执行写入，再调用 finish_trip() 记录结果。
"""
from __future__ import annotations

import csv
import json
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("cuktech.guard")

# 端口 → 端口数据 PIID / 端口开关位（与 manager.PORT_META 一致）
GUARD_PORTS = ("c1", "c2", "c3", "a")
GUARD_PORT_META = {
    "c1": {"piid": 1, "bit": 0},
    "c2": {"piid": 2, "bit": 1},
    "c3": {"piid": 3, "bit": 2},
    "a": {"piid": 4, "bit": 3},
}

MIN_TRIP_CURRENT = 0.05   # 低于此视作空载（遥测步进 0.1A）：0A 空载不触发防护

DEFAULT_GUARD: dict[str, Any] = {
    "enabled": True,          # 总开关（默认开：C1/C2 接耳机等小设备）
    "strict": False,          # 严格模式：只看电压，不看电流（仅适合「只接小电流设备」的口）
    "ports": ["c1", "c2"],    # 监控端口
    "voltage": 15.0,          # 触发电压（V，≥）
    "current": 0.2,           # 低电流阈值（A，≤；严格模式下不生效）
    "hold": 1.0,              # 条件需持续的秒数
}

# 可调范围：voltage / current / hold
GUARD_LIMITS = {
    "voltage": (5.0, 20.0, 1),
    "current": (0.05, 5.0, 2),
    "hold": (0.5, 30.0, 1),
}
GUARD_KEYS = ("enabled", "strict", "ports", "voltage", "current", "hold")
MAX_EVENTS = 20
VIEW_EVENTS = 6
MAX_LOG_ROWS = 5000      # 落盘 CSV 最多保留的行数（超出裁掉最旧的）


def _iso_local(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001
        return ""


_CSV_FORMULA_PREFIX = ("=", "+", "-", "@")


def csv_safe(value: Any) -> str:
    """CSV 公式注入防护：Excel 会把 = + - @ 开头的单元格当公式，前置单引号中和。

    v0.8.4：部分电子表格会忽略前导空白（" =1+1" 照样当公式），所以检查**第一个非空白字符**；
    以制表符/回车/换行开头也直接中和。保留原始字段内容，不改写文本。
    """
    s = str(value if value is not None else "")
    if not s:
        return s
    stripped = s.lstrip()          # 去掉所有前导空白（空格/制表符/换行/全角空格等）
    if s[0] in ("\t", "\r", "\n") or (stripped and stripped[0] in _CSV_FORMULA_PREFIX):
        return "'" + s
    return s


class GuardConfigError(ValueError):
    """防护配置非法（消息可直接展示给用户）。"""


def _to_float(value: Any, key: str) -> float:
    if isinstance(value, bool):
        raise GuardConfigError(f"{key} 必须是数字")
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise GuardConfigError(f"{key} 必须是数字") from None
    if f != f or f in (float("inf"), float("-inf")):
        raise GuardConfigError(f"{key} 必须是有限数字")
    return f


def _norm_ports(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = [x for x in re.split(r"[,\s，]+", value.strip().lower()) if x]
    elif isinstance(value, (list, tuple)):
        raw = list(value)
    else:
        raise GuardConfigError("ports 必须是端口列表，如 [\"c1\", \"c2\"]")
    out: list[str] = []
    for x in raw:
        s = str(x).strip().lower()
        if s not in GUARD_PORTS:
            raise GuardConfigError(f"端口只能是 c1 / c2 / c3 / a（收到 {x!r}）")
        if s not in out:
            out.append(s)
    return out


def apply_updates(current: dict, updates: Any) -> dict:
    """校验并合并更新，返回新配置；不修改入参。非法时抛 GuardConfigError。"""
    if not isinstance(updates, dict) or not updates:
        raise GuardConfigError("请求体必须是非空 JSON 对象")
    unknown = [k for k in updates if k not in GUARD_KEYS]
    if unknown:
        raise GuardConfigError(f"未知字段：{', '.join(map(str, unknown))}（可改：{', '.join(GUARD_KEYS)}）")
    out = {
        "enabled": bool(current.get("enabled", DEFAULT_GUARD["enabled"])),
        "strict": bool(current.get("strict", DEFAULT_GUARD["strict"])),
        "ports": list(current.get("ports") or []),
        "voltage": float(current.get("voltage", DEFAULT_GUARD["voltage"])),
        "current": float(current.get("current", DEFAULT_GUARD["current"])),
        "hold": float(current.get("hold", DEFAULT_GUARD["hold"])),
    }
    for flag in ("enabled", "strict"):
        if flag in updates:
            if not isinstance(updates[flag], bool):
                raise GuardConfigError(f"{flag} 必须是 true 或 false")
            out[flag] = updates[flag]
    if "ports" in updates:
        out["ports"] = _norm_ports(updates["ports"])
    for key, (lo, hi, nd) in GUARD_LIMITS.items():
        if key in updates:
            f = _to_float(updates[key], key)
            if not (lo <= f <= hi):
                raise GuardConfigError(f"{key} 超出范围 {lo}~{hi}（收到 {updates[key]}）")
            out[key] = round(f, nd)
    return out


def normalize_guard(raw: Any) -> dict[str, Any]:
    """把（可能缺失或损坏的）配置整理成合法结构；坏字段退回默认值，不抛异常。"""
    out = {
        "enabled": bool(DEFAULT_GUARD["enabled"]),
        "strict": bool(DEFAULT_GUARD["strict"]),
        "ports": list(DEFAULT_GUARD["ports"]),
        "voltage": float(DEFAULT_GUARD["voltage"]),
        "current": float(DEFAULT_GUARD["current"]),
        "hold": float(DEFAULT_GUARD["hold"]),
    }
    if not isinstance(raw, dict):
        return out
    for key in GUARD_KEYS:
        if key in raw:
            try:
                out = apply_updates(out, {key: raw[key]})
            except GuardConfigError:
                pass
    return out


def rule_matches(voltage: float, current: float, cfg: dict) -> bool:
    """当前读数是否命中条件（不含持续时长）。

    普通模式：高压且**有非零小电流**在取电（小电流设备插在 20V 上）。
    0A 空载不算：笔记本充满 / 待机时 20V / 0A 是正常的 PD 保持电压。
    严格模式：只看高压 —— 卡在 20V 且已有设备在上边取电也能切。
    """
    if voltage < cfg["voltage"] - 1e-9:
        return False
    if cfg.get("strict"):
        return True
    return MIN_TRIP_CURRENT < current <= cfg["current"] + 1e-9


class _DevState:
    __slots__ = ("pending", "events", "seq", "trips", "tripping")

    def __init__(self) -> None:
        self.pending: dict[str, float] = {}      # port -> 条件首次成立的 monotonic 时刻
        self.events: deque[dict] = deque(maxlen=MAX_EVENTS)
        self.seq = 0
        self.trips = 0                           # 成功切断次数
        self.tripping: set[str] = set()          # 正在执行写入的端口


class GuardLog:
    """过压防护触发记录落盘（CSV，一行一次触发，含时四口读数与配置快照）。

    文件默认 data/guard-events.csv（UTF-8 带 BOM，Excel 可直接打开）。
    列：ts,time,device_id,device,port,voltage,current,elapsed,ok,error,seq,firmware,snapshot
      - time 是本地 ISO 时间（含时区）；
      - snapshot 是 JSON：{firmware, guard: 当时阈值配置, ports_mask, ports: 四口完整读数}。
    重启后 Manager 会把里面的记录恢复到 GuardMonitor，界面仍能看到历史与累计次数、
    seq 接着往后编；超过 MAX_LOG_ROWS 行时裁掉最旧的。线程安全。
    """

    COLUMNS = ("ts", "time", "device_id", "device", "port", "voltage", "current",
               "elapsed", "ok", "error", "seq", "firmware", "snapshot")

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}
        self._rows = 0
        self._loaded = False

    # ---- 内部 ----
    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        counts: dict[str, int] = {}
        rows = 0
        try:
            if self.path.exists() and self.path.stat().st_size > 0:
                with self.path.open("r", encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f)
                    for r in reader:
                        rows += 1
                        did = str(r.get("device_id") or "")
                        if did:
                            counts[did] = counts.get(did, 0) + 1
        except Exception as exc:  # noqa: BLE001
            log.warning("读取防护记录 %s 失败: %s", self.path.name, exc)
        self._counts = counts
        self._rows = rows

    def _trim_locked(self) -> None:
        """只保留最近 MAX_LOG_ROWS 条记录（v0.8.3：按 CSV 记录而不是物理行裁剪）。

        旧实现用 splitlines() 按物理换行拆行；字段里若含换行（多行 error、设备名等），
        一条记录会被拆成多行，裁掉后就损坏了。这里改用 csv.reader 读完整记录、
        csv.writer 重写临时文件再原子替换。
        """
        try:
            with self.path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.reader(f)
                try:
                    header = next(reader)
                except StopIteration:
                    return
                rows = [r for r in reader if r]
            if len(rows) <= MAX_LOG_ROWS:
                self._rows = len(rows)
                return
            rows = rows[-MAX_LOG_ROWS:]
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            with tmp.open("w", encoding="utf-8", newline="") as f:
                f.write("\ufeff")
                w = csv.writer(f, lineterminator="\r\n")
                w.writerow(header)
                w.writerows(rows)
            os.replace(tmp, self.path)
            self._rows = len(rows)
            # 重算计数（按表头定位 device_id 列，不依赖列顺序）
            try:
                did_idx = header.index("device_id")
            except ValueError:
                did_idx = 2
            counts: dict[str, int] = {}
            for r in rows:
                if len(r) > did_idx and r[did_idx]:
                    did = r[did_idx]
                    counts[did] = counts.get(did, 0) + 1
            self._counts = counts
        except Exception as exc:  # noqa: BLE001
            log.warning("裁剪防护记录失败: %s", exc)

    # ---- 对外 ----
    def count(self, dev_id: str) -> int:
        with self._lock:
            self._ensure_loaded()
            return int(self._counts.get(dev_id, 0))

    def append(self, event: dict, *, device_id: str, device: str = "",
               firmware: str = "", snapshot: Optional[dict] = None) -> None:
        ts = float(event.get("ts") or time.time())
        snap_txt = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")) if snapshot else ""
        row = [
            f"{ts:.3f}", _iso_local(ts), csv_safe(device_id), csv_safe(device),
            csv_safe(str(event.get("port") or "").lower()),
            f"{float(event.get('voltage') or 0):.1f}",
            f"{float(event.get('current') or 0):.1f}", f"{float(event.get('elapsed') or 0):.1f}",
            "1" if event.get("ok") else "0", csv_safe(event.get("error")),
            str(int(event.get("seq") or 0)), csv_safe(firmware), snap_txt,
        ]
        with self._lock:
            self._ensure_loaded()
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                new_file = not self.path.exists() or self.path.stat().st_size == 0
                with self.path.open("a", encoding="utf-8", newline="") as f:
                    if new_file:
                        f.write("\ufeff")
                        csv.writer(f, lineterminator="\r\n").writerow(self.COLUMNS)
                    csv.writer(f, lineterminator="\r\n").writerow(row)
                self._rows += 1
                if device_id:
                    self._counts[device_id] = int(self._counts.get(device_id, 0)) + 1
                if self._rows > MAX_LOG_ROWS:
                    self._trim_locked()
            except Exception as exc:  # noqa: BLE001
                log.warning("写防护记录 %s 失败: %s", self.path.name, exc)

    def read_all(self) -> list[dict]:
        """按文件顺序（旧→新）返回全部记录。"""
        with self._lock:
            if not self.path.exists():
                return []
            out: list[dict] = []
            try:
                with self.path.open("r", encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f):
                        try:
                            row: dict[str, Any] = {
                                "ts": float(r.get("ts") or 0),
                                "device_id": str(r.get("device_id") or ""),
                                "device": str(r.get("device") or ""),
                                "port": str(r.get("port") or "").lower(),
                                "voltage": round(float(r.get("voltage") or 0), 1),
                                "current": round(float(r.get("current") or 0), 1),
                                "elapsed": round(float(r.get("elapsed") or 0), 1),
                                "ok": str(r.get("ok") or "").strip().lower() in ("1", "true", "yes"),
                                "error": str(r.get("error") or ""),
                                "seq": int(float(r.get("seq") or 0)),
                                "firmware": str(r.get("firmware") or ""),
                            }
                            raw_snap = r.get("snapshot") or ""
                            if raw_snap:
                                try:
                                    row["snapshot"] = json.loads(raw_snap)
                                except Exception:  # noqa: BLE001
                                    pass
                            out.append(row)
                        except (TypeError, ValueError):
                            continue
            except Exception as exc:  # noqa: BLE001
                log.warning("读取防护记录 %s 失败: %s", self.path.name, exc)
            return out

    def recent(self, device_id: str, limit: Optional[int] = None) -> list[dict]:
        """某设备的落盘记录，新的在前；去掉 device_id/device/firmware 等存储字段。

        多个端口可能同时触发（各自线程写盘），文件里行序不一定等于 seq 顺序；
        v0.8.3 起先按 (ts, seq) 排序再截取，保证「最新在前」与 limit 正确。
        """
        rows = [r for r in self.read_all() if r.get("device_id") == device_id]
        rows.sort(key=lambda r: (float(r.get("ts") or 0), int(r.get("seq") or 0)))
        if limit is not None and limit > 0:
            rows = rows[-limit:]
        out: list[dict] = []
        for r in reversed(rows):
            ev: dict[str, Any] = {k: r[k] for k in ("seq", "ts", "port", "voltage", "current",
                                                     "elapsed", "ok", "error") if k in r}
            if "snapshot" in r:
                ev["snapshot"] = r["snapshot"]
            out.append(ev)
        return out


class GuardMonitor:
    """运行态：记录各设备的待触发计时、事件历史。线程安全。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._states: dict[str, _DevState] = {}

    def _state(self, dev_id: str) -> _DevState:
        st = self._states.get(dev_id)
        if st is None:
            st = _DevState()
            self._states[dev_id] = st
        return st

    # ------------------------------------------------------------------
    # 巡检（由 Manager 的看门狗线程按 ~0.2s 调用）
    # ------------------------------------------------------------------
    def tick(self, dev_id: str, cfg: dict, phase: Optional[str],
             mask: Optional[int], ports: dict, now: Optional[float] = None) -> list[dict]:
        """评估一台设备，返回需要立刻切断的端口列表。

        条件不满足 / 端口未启用 / 设备未就绪时清掉对应的待触发计时。
        """
        now = time.monotonic() if now is None else now
        with self._lock:
            st = self._state(dev_id)
            if not cfg.get("enabled") or phase != "ready" or not isinstance(mask, int):
                st.pending.clear()
                return []
            watch = list(cfg.get("ports") or [])
            for port in list(st.pending):
                if port not in watch:
                    st.pending.pop(port, None)
            trips: list[dict] = []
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
                if elapsed >= float(cfg["hold"]) - 1e-9 and port not in st.tripping:
                    st.tripping.add(port)
                    st.pending.pop(port, None)
                    trips.append({
                        "port": port, "voltage": round(v, 1), "current": round(a, 1),
                        "elapsed": round(elapsed, 1),
                    })
            return trips

    def finish_trip(self, dev_id: str, port: str, ok: bool, error: str,
                    voltage: float, current: float, elapsed: float,
                    snapshot: Optional[dict] = None) -> dict:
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
            if snapshot:
                ev["snapshot"] = snapshot
            st.events.append(ev)
            return dict(ev)

    def restore(self, dev_id: str, events: list[dict], trips: Optional[int] = None,
                seq: Optional[int] = None) -> None:
        """用落盘记录恢复运行态（应用重启后最近事件、累计次数与 seq 接着用）。"""
        with self._lock:
            st = self._state(dev_id)
            ordered = sorted((dict(e) for e in events if isinstance(e, dict)),
                             key=lambda e: (int(e.get("seq") or 0), float(e.get("ts") or 0)))
            recent = ordered[-MAX_EVENTS:]
            st.events = deque(recent, maxlen=MAX_EVENTS)
            st.trips = int(trips if trips is not None else sum(1 for e in recent if e.get("ok")))
            st.seq = max([int(seq or 0)] + [int(e.get("seq") or 0) for e in recent])

    def drop_pending(self, dev_id: str) -> None:
        """配置变更后清掉待触发计时（不丢事件历史）。"""
        with self._lock:
            st = self._states.get(dev_id)
            if st is not None:
                st.pending.clear()

    def forget(self, dev_id: str) -> None:
        with self._lock:
            self._states.pop(dev_id, None)

    # ------------------------------------------------------------------
    # 快照视图
    # ------------------------------------------------------------------
    def view(self, dev_id: str, cfg: dict, phase: Optional[str],
             now: Optional[float] = None) -> dict:
        now = time.monotonic() if now is None else now
        with self._lock:
            st = self._states.get(dev_id)
            active = bool(cfg.get("enabled")) and phase == "ready"
            pending: dict[str, float] = {}
            if st is not None and active:
                for port, t0 in st.pending.items():
                    if port in (cfg.get("ports") or []):
                        pending[port] = round(max(0.0, now - t0), 1)
            events = list(reversed(st.events))[:VIEW_EVENTS] if st is not None else []
            return {
                "active": active,
                "pending": pending,
                "trips": st.trips if st is not None else 0,
                "seq": st.seq if st is not None else 0,
                "events": [dict(e) for e in events],
            }
