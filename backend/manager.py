"""多设备管理：设备清单（config.json）+ 每设备独立 BLE 会话 + 扫码登录。

设计：
- 每个设备一个后台线程，各自跑独立 asyncio 事件循环里的 DeviceSession；
- HTTP 线程通过 run_coroutine_threadsafe 向对应会话投递命令；
- 所有写操作经 _write_lock 串行；写入前校验 PIID 白名单与取值范围
  （只碰公开的开关/显示/场景/倒计时/协议开关，不改电压电流与保护参数）；
- 设备凭据（token / ble_key）只存在本地 config.json。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from . import __version__
from .autostop import (AutoStopConfigError, AutoStopMonitor,
                       apply_updates as apply_autostop_updates,
                       normalize_autostop)
from .demo import DEMO_DEVICE, DemoSession
from .guard import (GUARD_LIMITS, GUARD_PORTS, GuardConfigError, GuardLog, GuardMonitor,
                    apply_updates, normalize_guard)
from .login import LoginManager
from .session import DeviceSession, radio_toggle_sync

log = logging.getLogger("cuktech.manager")

GUARD_LOOP_SEC = 0.2          # 过压防护巡检周期（秒）
GUARD_ALIVE_SEC = 2.0         # 看门狗心跳超过这个秒数未更新 → 判定巡检异常
GUARD_HEARTBEAT_SEC = 15.0    # 写入 data/guard-heartbeat.json 的间隔（用于下次启动发现离线时段）
GUARD_GAP_MIN_SEC = 90.0      # 上次心跳距现在超过这个秒数 → 启动时提示「期间防护离线」
GUARD_LOOP_GAP_SEC = 10.0     # 巡检循环相邻两轮间隔超过这个秒数 → 判定发生过系统挂起/休眠

PORT_META: dict[str, dict[str, int]] = {
    "c1": {"piid": 1, "bit": 0, "timer_piid": 9},
    "c2": {"piid": 2, "bit": 1, "timer_piid": 10},
    "c3": {"piid": 3, "bit": 2, "timer_piid": 11},
    "a": {"piid": 4, "bit": 3, "timer_piid": 12},
}

# PIID 白名单与取值范围（与 state.PIID_RANGES 一致；7/14 不开放）
WRITABLE_PIIDS: dict[int, tuple[int, int]] = {
    5: (1, 4),          # 场景模式 1=AI 2=数码生态 3=单口 4=均衡
    6: (1, 5),          # 息屏时间 1=5min 2=10min 3=30min 4=常亮 5=1min
    8: (0, 1440),       # 倒计时设置
    9: (0, 1440),       # C1 倒计时（分钟）
    10: (0, 1440),      # C2
    11: (0, 1440),      # C3
    12: (0, 1440),      # A
    13: (0, 1),         # 语言 0=EN 1=中文
    15: (0, 1),         # USB-A 小电流
    16: (0, 15),        # 端口位掩码 bit0=C1 .. bit3=A
    19: (0, 1),         # 空闲息屏
    20: (0, 1),         # 屏幕方向锁
    21: (0, 0xFFFFFFFF),  # 协议开关位图
}

SCENE_ALIASES = {
    "ai": 1, "智能": 1,
    "apple": 2, "eco": 2, "digital": 2, "数码生态": 2,
    "single": 3, "单口": 3,
    "balance": 4, "均衡": 4,
}
SCENE_LABELS = {1: "AI 智能", 2: "数码生态", 3: "单口模式", 4: "均衡模式"}
SCREEN_LABELS = {1: "5 分钟", 2: "10 分钟", 3: "30 分钟", 4: "常亮", 5: "1 分钟"}

# 设置页的键 → PIID
SETTING_KEYS = {
    "scene": 5,
    "screen_timeout": 6,
    "language": 13,
    "usb_a_low_current": 15,
    "idle_screen": 19,
    "orientation_lock": 20,
}

DEFAULT_UI = {
    "always_on_top": True,
    "auto_start": False,
    "background": "clear",     # solid 经典 / clear 透明（直接看见桌面壁纸，默认）/ blur 模糊（Win11 亚克力）
    "dock_ball": True,         # 贴边悬浮球：收起成小组件 / 小球，鼠标靠近自动展开
    "ball_pos": None,          # 收起形态位置 {dock: left/right/top/bottom/"" , x, y}（逻辑 px，相对工作区）；None=默认右下贴边
}
UI_ENUMS = {"background": ("solid", "clear", "blur")}
UI_BALL_DOCKS = ("", "left", "right", "top", "bottom")


def normalize_ball_pos(raw: Any) -> Optional[dict]:
    """校验悬浮球位置：None 或 {dock, x, y}（逻辑像素，相对工作区左上角）。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ApiError("ball_pos 必须是对象或 null")
    dock = raw.get("dock", "")
    if dock not in UI_BALL_DOCKS:
        raise ApiError("ball_pos.dock 只能是 left / right / top / bottom / ''")
    out: dict = {"dock": dock}
    for k in ("x", "y"):
        v = raw.get(k)
        if isinstance(v, bool):
            raise ApiError(f"ball_pos.{k} 必须是数字")
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise ApiError(f"ball_pos.{k} 必须是数字") from None
        if f != f or not (-2000.0 <= f <= 8000.0):
            raise ApiError(f"ball_pos.{k} 超出范围")
        out[k] = round(f, 1)
    return out


class ApiError(Exception):
    """带 HTTP 状态码的业务错误（server 层转成 JSON）。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def decode_protocol_switches(v: int) -> dict:
    """PIID 21 协议开关位图 → 可读结构（对齐米家 parseProtocolExtend）。"""
    v = int(v or 0)
    return {
        "c1": {"pd": bool(v & (1 << 0)), "pps": bool(v & (1 << 1)), "ufcs": bool(v & (1 << 2))},
        "c2": {"pd": bool(v & (1 << 8)), "pps": bool(v & (1 << 9)), "ufcs": bool(v & (1 << 10))},
        "c3": {"scp": bool(v & (1 << 17)), "ufcs": bool(v & (1 << 16))},
        "a": {"scp": bool(v & (1 << 25)), "ufcs": bool(v & (1 << 24))},
    }


def _device_id_for(cfg: dict) -> str:
    raw = cfg.get("mac") or cfg.get("did") or cfg.get("name") or "device"
    return "dev_" + re.sub(r"[^a-z0-9]", "", str(raw).lower())[:16]


class DeviceManager:
    def __init__(self, home: Path, demo: bool = False):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.config_path = self.home / "config.json"
        self.demo = bool(demo or os.environ.get("CUKTECH_WIDGET_DEMO") == "1")
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self.devices: list[dict] = []
        self.ui: dict = dict(DEFAULT_UI)
        self.sessions: dict[str, Any] = {}
        self.threads: dict[str, threading.Thread] = {}
        self.paused: set[str] = set()
        self._login: Optional[LoginManager] = None
        self._started = False
        # 过压防护（小电流设备 20V 卡死兜底） + 充满自动停（高压口长时间空载）
        self._guard = GuardMonitor()
        self._guard_stop = threading.Event()
        self._guard_thread: Optional[threading.Thread] = None
        self._guard_beat: float = 0.0
        self._autostop = AutoStopMonitor()
        self._conn_state: dict[str, dict] = {}   # 断线/重连边沿状态 + 累计统计（持久化到 data/conn.json）
        self._notifier: Optional[Callable[[str, str], None]] = None
        self._data_dir = self.home / "data"
        self._conn_path = self._data_dir / "conn.json"
        self._guard_log = GuardLog(self._data_dir / "guard-events.csv")
        self._guard_gap: Optional[dict] = None
        self._hb_path = self._data_dir / "guard-heartbeat.json"
        self._hb_last = 0.0
        self._last_loop_ts = 0.0

        if self.demo:
            self.devices = [dict(DEMO_DEVICE)]
            self._write_lock = threading.Lock()  # 保留锁语义
        else:
            self._load()
            self._load_persisted()
        self._load_guard_history()
        if not self.demo:
            self._guard_gap = self._read_guard_gap()
        self._login = LoginManager(on_ready=self._on_login_ready)

    # ------------------------------------------------------------------
    # 配置读写
    # ------------------------------------------------------------------
    def _load(self) -> None:
        if not self.config_path.exists():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            log.warning("config.json 读取失败: %s", exc)
            return
        ui = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}
        loaded: dict = {}
        for k, dv in DEFAULT_UI.items():
            if k not in ui:
                continue
            v = ui[k]
            if k == "ball_pos":
                try:
                    loaded[k] = normalize_ball_pos(v)
                except ApiError:
                    pass
            elif k in UI_ENUMS:
                if isinstance(v, str) and v in UI_ENUMS[k]:
                    loaded[k] = v
            else:
                loaded[k] = bool(v)
        self.ui = {**DEFAULT_UI, **loaded}
        devs = raw.get("devices")
        if isinstance(devs, list):
            self.devices = [d for d in devs if isinstance(d, dict) and d.get("mac") and d.get("token")]
        elif raw.get("mac") and raw.get("token"):
            # 兼容旧版单设备 config.json（如从旧工具迁移过来）
            self.devices = [raw]
        for d in self.devices:
            d.setdefault("id", _device_id_for(d))
        self._dedupe_ids()

    def _dedupe_ids(self) -> None:
        seen: set[str] = set()
        for d in self.devices:
            base = d.get("id") or _device_id_for(d)
            did = base
            n = 2
            while did in seen:
                did = f"{base}_{n}"
                n += 1
            d["id"] = did
            seen.add(did)

    def _save(self) -> None:
        if self.demo:
            return
        payload = {"version": 1, "devices": self.devices, "ui": self.ui}
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.config_path)

    # ------------------------------------------------------------------
    # 诊断状态持久化（data/conn.json）
    # ------------------------------------------------------------------
    def _write_json(self, path: Path, payload: dict) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except Exception as exc:  # noqa: BLE001
            log.warning("写 %s 失败: %s", path.name, exc)

    def _load_persisted(self) -> None:
        """恢复上次运行留下的连接统计（文件缺失/损坏则忽略）。"""
        try:
            raw = json.loads(self._conn_path.read_text(encoding="utf-8"))
            devs = raw.get("devices") if isinstance(raw, dict) else None
            if isinstance(devs, dict):
                for dev_id, d in devs.items():
                    if not isinstance(dev_id, str) or not isinstance(d, dict):
                        continue
                    try:
                        ts = lambda k: (float(d[k]) if isinstance(d.get(k), (int, float)) else None)  # noqa: E731
                        self._conn_state[dev_id] = {
                            "phase": None,
                            "ever_ready": bool(d.get("ever_ready", False)),
                            "down": False,
                            "auth": False,
                            "drops": max(0, int(d.get("drops", 0) or 0)),
                            "reconnects": max(0, int(d.get("reconnects", 0) or 0)),
                            "auth_failures": max(0, int(d.get("auth_failures", 0) or 0)),
                            "last_drop_ts": ts("last_drop_ts"),
                            "last_ready_ts": ts("last_ready_ts"),
                            "last_auth_ts": ts("last_auth_ts"),
                            "last_detail": str(d.get("last_detail") or "")[:120],
                        }
                    except (TypeError, ValueError):
                        continue
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001
            log.warning("conn.json 读取失败: %s", exc)

    def _save_conn_stats(self) -> None:
        if self.demo:
            return
        with self._lock:
            devices = {
                dev_id: {k: st.get(k) for k in (
                    "ever_ready", "drops", "reconnects", "auth_failures",
                    "last_drop_ts", "last_ready_ts", "last_auth_ts", "last_detail")}
                for dev_id, st in self._conn_state.items()
            }
        self._write_json(self._conn_path, {"version": 1, "devices": devices})

    def _conn_view(self, dev_id: str) -> dict:
        """快照里的连接诊断（累计断线/恢复次数与时间，跨重启保留）。"""
        with self._lock:
            st = self._conn_state.get(dev_id) or {}
            return {
                "drops": int(st.get("drops", 0) or 0),
                "reconnects": int(st.get("reconnects", 0) or 0),
                "auth_failures": int(st.get("auth_failures", 0) or 0),
                "down": bool(st.get("down", False)),
                "auth": bool(st.get("auth", False)),
                "ever_ready": bool(st.get("ever_ready", False)),
                "last_drop_ts": st.get("last_drop_ts"),
                "last_ready_ts": st.get("last_ready_ts"),
                "last_auth_ts": st.get("last_auth_ts"),
                "last_detail": st.get("last_detail") or "",
            }

    # ------------------------------------------------------------------
    # 过压防护：落盘恢复 / 心跳（离线时段提示）
    # ------------------------------------------------------------------
    def _load_guard_history(self) -> None:
        """把 data/guard-events.csv 的触发记录恢复到 GuardMonitor（重启后历史/计数/seq 不丢）。"""
        try:
            rows = self._guard_log.read_all()
        except Exception as exc:  # noqa: BLE001
            log.warning("恢复过压防护触发记录失败: %s", exc)
            return
        if not rows:
            return
        by_dev: dict[str, list[dict]] = {}
        for r in rows:
            did = str(r.get("device_id") or "")
            if not did:
                continue
            ev = {k: r[k] for k in ("seq", "ts", "port", "voltage", "current", "elapsed", "ok", "error")
                  if k in r}
            if "snapshot" in r:
                ev["snapshot"] = r["snapshot"]
            by_dev.setdefault(did, []).append(ev)
        for did, evs in by_dev.items():
            trips = sum(1 for e in evs if e.get("ok"))
            seq = max((int(e.get("seq") or 0) for e in evs), default=0)
            self._guard.restore(did, evs, trips=trips, seq=seq)
        log.info("已从 %s 恢复过压防护触发记录：%d 台设备 / %d 条",
                 self._guard_log.path.name, len(by_dev), len(rows))

    def _write_guard_heartbeat(self, force: bool = False) -> None:
        """写巡检心跳文件；下次启动用它判断「小窗之前没在跑」的离线时段。"""
        if self.demo:
            return
        now = time.time()
        if not force and now - self._hb_last < GUARD_HEARTBEAT_SEC:
            return
        self._hb_last = now
        self._write_json(self._hb_path, {"ts": round(now, 1), "version": __version__, "pid": os.getpid()})

    def _read_guard_gap(self) -> Optional[dict]:
        """启动时读上次心跳：若心跳陈旧且当前有设备开着防护 → 返回离线时段。"""
        try:
            raw = json.loads(self._hb_path.read_text(encoding="utf-8"))
            last = float(raw.get("ts") or 0)
        except Exception:  # noqa: BLE001
            return None
        if last <= 0:
            return None
        now = time.time()
        gap = now - last
        if gap < GUARD_GAP_MIN_SEC or not self.guard_armed():
            return None
        return {"from_ts": round(last, 1), "to_ts": round(now, 1), "seconds": int(round(gap))}

    def guard_armed(self) -> bool:
        """是否有真实设备开着过压防护（退出前确认 / 离线提示用）。"""
        if self.demo:
            return False
        with self._lock:
            return any(bool(normalize_guard(d.get("guard")).get("enabled")) and not d.get("demo")
                       for d in self.devices)

    def guard_gap(self) -> Optional[dict]:
        """上次运行结束到本次启动之间的离线时段（秒）；无则 None。"""
        return dict(self._guard_gap) if self._guard_gap else None

    def guard_log(self, dev_id: str, limit: int = 50) -> list[dict]:
        """读取某设备落盘的防护触发记录（新的在前）。"""
        with self._lock:
            self._get_device(dev_id)
        return self._guard_log.recent(dev_id, int(limit))

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
        for d in list(self.devices):
            try:
                self.start_session(d["id"])
            except Exception as exc:  # noqa: BLE001
                log.warning("启动设备 %s 会话失败: %s", d.get("name"), exc)
        self._guard_stop.clear()
        self._guard_beat = time.time()
        self._write_guard_heartbeat(force=True)
        gt = threading.Thread(target=self._guard_loop, name="port-guard", daemon=True)
        self._guard_thread = gt
        gt.start()
        log.info("过压防护看门狗已启动（巡检周期 %.1fs）", GUARD_LOOP_SEC)

    def shutdown(self) -> None:
        self._guard_stop.set()
        gt, self._guard_thread = self._guard_thread, None
        if gt is not None and gt.is_alive() and gt is not threading.current_thread():
            gt.join(timeout=1.5)
        self._write_guard_heartbeat(force=True)
        with self._lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
            self.threads.clear()
        for sess in sessions:
            try:
                sess.request_stop()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    # 会话管理
    # ------------------------------------------------------------------
    def _get_device(self, dev_id: str) -> dict:
        for d in self.devices:
            if d.get("id") == dev_id:
                return d
        raise ApiError(f"没有这台设备：{dev_id}", 404)

    def _new_session(self, dev: dict):
        if self.demo or dev.get("demo"):
            return DemoSession(dev)
        return DeviceSession(dev)

    def start_session(self, dev_id: str) -> None:
        """（重新）启动某设备的会话线程。"""
        with self._lock:
            dev = self._get_device(dev_id)
            self.paused.discard(dev_id)
            old = self.sessions.pop(dev_id, None)
            old_t = self.threads.pop(dev_id, None)
            if old is not None:
                try:
                    old.request_stop()
                except Exception:  # noqa: BLE001
                    pass
            # 等旧会话线程收尾（通常 1 秒内退出），避免新旧两条 BLE 链路抢同一设备
            if old_t is not None and old_t.is_alive() and old_t is not threading.current_thread():
                old_t.join(timeout=2.5)
            sess = self._new_session(dev)
            t = threading.Thread(target=sess.start, name=f"ble-{dev_id}", daemon=True)
            self.sessions[dev_id] = sess
            self.threads[dev_id] = t
            t.start()
        log.info("已启动设备会话: %s (%s)", dev.get("name"), dev.get("mac"))

    def stop_session(self, dev_id: str, pause: bool = True, join_timeout: float = 0.8) -> None:
        with self._lock:
            self._get_device(dev_id)
            if pause:
                self.paused.add(dev_id)
            old = self.sessions.pop(dev_id, None)
            t = self.threads.pop(dev_id, None)
        if old is not None:
            try:
                old.request_stop()
            except Exception:  # noqa: BLE001
                pass
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=join_timeout)

    def connect(self, dev_id: str) -> dict:
        self.start_session(dev_id)
        time.sleep(0.1)
        return self.snapshot(dev_id)

    def disconnect(self, dev_id: str) -> dict:
        self.stop_session(dev_id, pause=True)
        return self.snapshot(dev_id)

    def reconnect(self, dev_id: str) -> dict:
        self.start_session(dev_id)
        time.sleep(0.1)
        return self.snapshot(dev_id)

    def radio_reset(self) -> None:
        if self.demo:
            raise ApiError("演示模式不支持蓝牙复位", 400)
        threading.Thread(target=lambda: _safe_radio_reset(), name="radio-reset", daemon=True).start()

    # ------------------------------------------------------------------
    # 设备增删改
    # ------------------------------------------------------------------
    def add_device(self, cfg: dict, connect: bool = True) -> str:
        mac = str(cfg.get("mac") or "").strip().upper()
        token = str(cfg.get("token") or "").strip().lower()
        if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
            raise ApiError("MAC 地址格式应为 AA:BB:CC:DD:EE:FF")
        if not re.fullmatch(r"[0-9a-f]{24}", token):
            raise ApiError("token 应为 24 位十六进制（12 字节）")
        ble_key = str(cfg.get("ble_key") or "").strip().lower()
        if ble_key and not re.fullmatch(r"[0-9a-f]{32}", ble_key):
            raise ApiError("ble_key 应为 32 位十六进制（16 字节）")
        with self._lock:
            existing = next((d for d in self.devices
                             if d.get("mac", "").upper() == mac or
                             (cfg.get("did") and d.get("did") == cfg.get("did"))), None)
            if existing is not None:
                existing.update({k: v for k, v in {
                    "name": cfg.get("name") or existing.get("name") or "酷态科 10U",
                    "model": cfg.get("model") or existing.get("model", ""),
                    "mac": mac, "token": token, "did": cfg.get("did") or existing.get("did", ""),
                }.items() if v is not None})
                if ble_key:
                    existing["ble_key"] = ble_key
                dev_id = existing["id"]
                log.info("更新已有设备: %s (%s)", existing.get("name"), dev_id)
            else:
                dev = {
                    "id": _device_id_for({"mac": mac, "did": cfg.get("did")}),
                    "name": cfg.get("name") or "酷态科 10U",
                    "model": cfg.get("model") or "",
                    "mac": mac,
                    "token": token,
                    "ble_key": ble_key,
                    "did": cfg.get("did") or "",
                }
                # id 冲突（理论上不会）时加后缀
                if any(d["id"] == dev["id"] for d in self.devices):
                    dev["id"] = f"{dev['id']}_{int(time.time()) % 10000}"
                self.devices.append(dev)
                dev_id = dev["id"]
                log.info("新增设备: %s (%s)", dev.get("name"), dev_id)
            self._save()
        if connect and self._started:
            self.start_session(dev_id)
        return dev_id

    def remove_device(self, dev_id: str) -> None:
        if self.demo:
            raise ApiError("演示模式下不能删除演示设备", 400)
        self.stop_session(dev_id, pause=True)
        with self._lock:
            self._get_device(dev_id)
            self.devices = [d for d in self.devices if d["id"] != dev_id]
            self.paused.discard(dev_id)
            self._save()
        self._guard.forget(dev_id)
        self._autostop.forget(dev_id)
        with self._lock:
            self._conn_state.pop(dev_id, None)
        self._save_conn_stats()

    def rename_device(self, dev_id: str, name: str) -> None:
        name = str(name or "").strip()[:40]
        if not name:
            raise ApiError("名称不能为空")
        with self._lock:
            dev = self._get_device(dev_id)
            dev["name"] = name
            self._save()
            sess = self.sessions.get(dev_id)
            if sess is not None and isinstance(sess.device_info, dict):
                sess.device_info["name"] = name

    # ------------------------------------------------------------------
    # 过压防护（看门狗）
    # ------------------------------------------------------------------
    @staticmethod
    def _human_gap(sec: float) -> str:
        n = max(0, int(sec))
        if n < 60:
            return f"{n} 秒"
        if n < 3600:
            return f"{n // 60} 分钟"
        if n < 86400:
            return f"{n / 3600:.1f} 小时"
        return f"{n / 86400:.1f} 天"

    def _handle_loop_gap(self, prev_ts: float, now_ts: float) -> None:
        """巡检循环停摆后的处理（v0.8.3）：电脑休眠/系统挂起期间防护是瞎的。

        循环恢复后不能默默刷新心跳当无事发生——这里先把这段中断记成运行期离线时段
        （guard_gap.during == "runtime"）并提醒用户，然后再继续正常巡检。
        """
        gap_sec = max(0.0, float(now_ts) - float(prev_ts))
        if gap_sec < GUARD_GAP_MIN_SEC:
            log.info("看门狗巡检间隔偏长 %.1fs（短于离线提示阈值 %.0fs）", gap_sec, GUARD_GAP_MIN_SEC)
            return
        # v0.8.4：只有「真实设备 + 开着过压防护」时才提示；全关 / demo 模式不误报
        if not self.guard_armed():
            log.info("看门狗巡检中断 %.0f 秒，但当前没有开启过压防护的设备，不记离线提醒", gap_sec)
            return
        gap = {
            "from_ts": round(float(prev_ts), 1),
            "to_ts": round(float(now_ts), 1),
            "seconds": int(round(gap_sec)),
            "during": "runtime",
        }
        with self._lock:
            self._guard_gap = gap
        log.warning("过压防护巡检中断 %.0f 秒（%s → %s；电脑休眠/系统挂起？），该时段没有自动断电保护",
                    gap_sec, time.strftime("%H:%M:%S", time.localtime(prev_ts)),
                    time.strftime("%H:%M:%S", time.localtime(now_ts)))
        self._notify("过压防护离线提醒",
                     f"看门狗巡检中断 {self._human_gap(gap_sec)}（可能电脑休眠/系统挂起），期间充电器没有自动断电保护")

    def _guard_loop(self) -> None:
        self._guard_beat = time.time()
        self._last_loop_ts = self._guard_beat
        while not self._guard_stop.wait(GUARD_LOOP_SEC):
            now = time.time()
            prev, self._last_loop_ts = self._last_loop_ts, now
            if prev > 0 and now - prev >= GUARD_LOOP_GAP_SEC:
                try:
                    self._handle_loop_gap(prev, now)
                except Exception:  # noqa: BLE001
                    log.exception("处理巡检中断异常")
            self._guard_beat = now
            self._write_guard_heartbeat()
            try:
                self._guard_tick()
            except Exception:  # noqa: BLE001
                log.exception("过压防护巡检异常")

    def _guard_tick(self) -> None:
        """巡检全部设备：命中「高压 + 近零电流」并持续的端口 → 立刻关掉。"""
        now = time.monotonic()
        with self._lock:
            ids = [d["id"] for d in self.devices]
        for dev_id in ids:
            try:
                with self._lock:
                    dev = self._get_device(dev_id)
                    cfg = normalize_guard(dev.get("guard"))
                    as_cfg = normalize_autostop(dev.get("auto_stop"))
                phase, detail, sess = self._phase_of(dev_id)
                self._track_connection(dev_id, phase, detail)
                if sess is None or phase != "ready":
                    # 链路不可用：清掉待触发计时（避免恢复后拿旧计时立刻误切）
                    self._guard.tick(dev_id, cfg, phase, None, {}, now)
                    self._autostop.tick(dev_id, as_cfg, phase, None, {}, now)
                    continue
                props = dict(sess.props)
                ports = dict(sess.ports)
                mask = props.get(16)
                fw = str((getattr(sess, "device_info", None) or {}).get("fw") or "")
                trips = self._guard.tick(dev_id, cfg, phase, mask, ports, now)
                for trip in trips:
                    # 触发瞬间的四口读数 + 当时的阈值配置 → 落盘存证
                    trip["snapshot"] = self._guard_snapshot(dev, cfg, mask, ports, fw)
                    threading.Thread(
                        target=self._guard_trip, args=(dev_id, trip),
                        name=f"guard-trip-{dev_id}-{trip['port']}", daemon=True,
                    ).start()
                atrips = self._autostop.tick(dev_id, as_cfg, phase, mask, ports, now)
                for trip in atrips:
                    threading.Thread(
                        target=self._autostop_trip, args=(dev_id, trip),
                        name=f"autostop-{dev_id}-{trip['port']}", daemon=True,
                    ).start()
            except ApiError:
                continue
            except Exception:  # noqa: BLE001
                log.exception("过压防护巡检 %s 异常", dev_id)

    def _guard_snapshot(self, dev: dict, cfg: dict, mask: Any, ports_raw: dict,
                        fw: str = "") -> dict:
        """触发时刻的读数快照（用于 CSV 存证：四口 V/A/W/协议/开关 + 阈值配置）。"""
        ports: dict[str, dict] = {}
        for name, meta in PORT_META.items():
            d = ports_raw.get(meta["piid"]) or {}
            ports[name] = {
                "voltage": round(float(d.get("voltage") or 0.0), 1),
                "current": round(float(d.get("current") or 0.0), 1),
                "power": round(float(d.get("power") or 0.0), 1),
                "protocol": d.get("protocol") or "idle",
                "enabled": bool(isinstance(mask, int) and ((mask >> meta["bit"]) & 1)),
            }
        return {
            "device": str(dev.get("name") or ""),
            "firmware": str(fw or ""),
            "guard": dict(cfg),
            "ports_mask": int(mask) if isinstance(mask, int) else None,
            "ports": ports,
        }

    def _track_connection(self, dev_id: str, phase: str, detail: str = "") -> None:
        """蓝牙断线/重连的边沿通知（托盘气泡）+ 累计统计（跨重启保留）。

        只在「曾经连接成功过」之后才提示，避免首次启动/首次扫码连接的正常
        connecting → authenticating → ready 流程弹通知：
          - ready → reconnecting：通知「连接断开」（每次掉线只提示一次）
          - reconnecting/... → ready：若之前提示过断线 → 通知「已重新连接」
          - auth_failed：通知「连接异常」（token 失效等）
          - paused / stopped / login：用户主动断开/移除/未配置 → 静默复位
        """
        now = time.time()
        actions: list[tuple] = []
        save = False
        with self._lock:
            st = self._conn_state.get(dev_id)
            if st is None:
                st = {"phase": None, "ever_ready": False, "down": False, "auth": False,
                      "drops": 0, "reconnects": 0, "auth_failures": 0,
                      "last_drop_ts": None, "last_ready_ts": None, "last_auth_ts": None,
                      "last_detail": ""}
                self._conn_state[dev_id] = st
            if st["phase"] == phase:
                return
            st["phase"] = phase
            try:
                dev = self._get_device(dev_id)
                name = dev.get("name") or "充电器"
                guard_on = bool(normalize_guard(dev.get("guard")).get("enabled"))
            except ApiError:
                name, guard_on = "充电器", False
            if phase == "ready":
                if st["ever_ready"] and (st["down"] or st["auth"]):
                    if st["down"]:
                        st["reconnects"] = int(st.get("reconnects", 0)) + 1
                    st["down"] = False
                    st["auth"] = False
                    st["last_ready_ts"] = now
                    st["last_detail"] = str(detail or "")[:120]
                    if guard_on:
                        actions.append(("warn", f"蓝牙连接已恢复（过压防护恢复）：{name}（{dev_id}）"))
                        actions.append(("notify", "过压防护已恢复", f"{name} 蓝牙连接已恢复，自动断电保护已生效"))
                    else:
                        actions.append(("warn", f"蓝牙连接已恢复：{name}（{dev_id}）"))
                        actions.append(("notify", "已重新连接", f"{name} 蓝牙连接已恢复"))
                else:
                    st["last_ready_ts"] = now
                st["ever_ready"] = True
                save = True
            elif phase == "reconnecting":
                if st["ever_ready"] and not st["down"]:
                    st["down"] = True
                    st["drops"] = int(st.get("drops", 0)) + 1
                    st["last_drop_ts"] = now
                    st["last_detail"] = str(detail or "")[:120]
                    if guard_on:
                        actions.append(("warn", f"蓝牙连接断开（过压防护离线）：{name}（{dev_id}）{detail or '正在自动重连'}"))
                        actions.append(("notify", "过压防护离线", f"{name} 蓝牙连接断开，自动断电保护已暂停，正在自动重连…"))
                    else:
                        actions.append(("warn", f"蓝牙连接断开：{name}（{dev_id}）{detail or '正在自动重连'}"))
                        actions.append(("notify", "连接断开", f"{name} 蓝牙连接断开，正在自动重连…"))
                    save = True
            elif phase == "auth_failed":
                if st["ever_ready"] and not st["auth"]:
                    st["auth"] = True
                    st["auth_failures"] = int(st.get("auth_failures", 0)) + 1
                    st["last_auth_ts"] = now
                    st["last_detail"] = str(detail or "")[:120]
                    if guard_on:
                        actions.append(("error", f"蓝牙认证失败（过压防护离线）：{name}（{dev_id}）{detail}"))
                        actions.append(("notify", "过压防护离线", f"{name} 认证失败，自动断电保护不可用：{detail or 'token 可能已失效'}；请移除后重新扫码添加"))
                    else:
                        actions.append(("error", f"蓝牙认证失败：{name}（{dev_id}）{detail}"))
                        actions.append(("notify", "连接异常", f"{name} 认证失败：token 可能已失效，请移除后重新扫码添加"))
                    save = True
            elif phase in ("paused", "stopped", "login"):
                # 主动断开 / 移除 / 尚未配置：静默复位，重连成功也不再发「已重新连接」
                if st["down"] or st["auth"]:
                    st["down"] = False
                    st["auth"] = False
                    save = True
        if save:
            self._save_conn_stats()
        for act in actions:
            if act[0] == "warn":
                log.warning("%s", act[1])
            elif act[0] == "error":
                log.error("%s", act[1])
            else:
                self._notify(act[1], act[2])

    def _guard_trip(self, dev_id: str, trip: dict) -> None:
        """执行一次自动断电并记录结果（跑在独立线程里，不阻塞巡检）。"""
        port = str(trip.get("port") or "")
        ok, err = False, ""
        try:
            self.set_port(dev_id, port, False)
            ok = True
        except ApiError as exc:
            err = exc.message
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
        snapshot = trip.get("snapshot") if isinstance(trip.get("snapshot"), dict) else None
        ev = self._guard.finish_trip(
            dev_id, port, ok, err,
            trip.get("voltage", 0.0), trip.get("current", 0.0), trip.get("elapsed", 0.0),
            snapshot=snapshot,
        )
        try:
            with self._lock:
                dev_name = self._get_device(dev_id).get("name") or ""
        except ApiError:
            dev_name = ""
        self._guard_log.append(
            ev, device_id=dev_id, device=dev_name,
            firmware=str((snapshot or {}).get("firmware") or ""), snapshot=snapshot,
        )
        if ok:
            log.warning("过压防护触发 → 已自动切断 %s 的 %s 口（%sV / %sA 持续 %ss，seq=%d）",
                        dev_id, port.upper(), ev["voltage"], ev["current"], ev["elapsed"], ev["seq"])
            self._notify("过压防护", f"{port.upper()} 口 {ev['voltage']}V / {ev['current']}A，已自动断电")
        else:
            log.error("过压防护触发 → 切断 %s 的 %s 口失败：%s（seq=%d）",
                      dev_id, port.upper(), err, ev["seq"])
            self._notify("过压防护", f"{port.upper()} 口切断失败：{err or '设备无响应'}")

    def _autostop_trip(self, dev_id: str, trip: dict) -> None:
        """执行一次「充满自动停」断电并记录结果（跑在独立线程里）。"""
        port = str(trip.get("port") or "")
        ok, err = False, ""
        try:
            self.set_port(dev_id, port, False)
            ok = True
        except ApiError as exc:
            err = exc.message
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
        ev = self._autostop.finish_trip(
            dev_id, port, ok, err,
            trip.get("voltage", 0.0), trip.get("current", 0.0), trip.get("elapsed", 0.0),
        )
        mins = ev["elapsed"] / 60.0
        if ok:
            log.warning("充满自动停触发 → 已自动切断 %s 的 %s 口（%sV / %sA 空载 %.1f 分钟，seq=%d）",
                        dev_id, port.upper(), ev["voltage"], ev["current"], mins, ev["seq"])
            self._notify("充满自动停",
                         f"{port.upper()} 口已充满（{ev['voltage']}V / {ev['current']}A 持续 {mins:.1f} 分钟），已自动断电")
        else:
            log.error("充满自动停触发 → 切断 %s 的 %s 口失败：%s（seq=%d）",
                      dev_id, port.upper(), err, ev["seq"])
            self._notify("充满自动停", f"{port.upper()} 口自动断电失败：{err or '设备无响应'}")

    def _notify(self, title: str, message: str) -> None:
        """托盘通知（由 app.py 注入；--server-only / 测试环境未注入时只写日志）。"""
        fn = self._notifier
        if fn is None:
            return
        try:
            fn(title, message)
        except Exception as exc:  # noqa: BLE001
            log.debug("通知发送失败: %s", exc)

    def set_notifier(self, fn: Optional[Callable[[str, str], None]]) -> None:
        self._notifier = fn

    def update_guard(self, dev_id: str, updates: Any) -> dict:
        """修改某设备的过压防护配置（纯本地配置，不要求蓝牙在线）。"""
        with self._lock:
            dev = self._get_device(dev_id)
            cur = normalize_guard(dev.get("guard"))
            try:
                cfg = apply_updates(cur, updates)
            except GuardConfigError as exc:
                raise ApiError(str(exc)) from None
            dev["guard"] = cfg
            self._save()
        self._guard.drop_pending(dev_id)
        log.info("过压防护配置已更新：%s %s", dev.get("name"), cfg)
        return self.snapshot(dev_id)

    def update_auto_stop(self, dev_id: str, updates: Any) -> dict:
        """修改某设备的「充满自动停」配置（纯本地配置，不要求蓝牙在线）。"""
        with self._lock:
            dev = self._get_device(dev_id)
            cur = normalize_autostop(dev.get("auto_stop"))
            try:
                cfg = apply_autostop_updates(cur, updates)
            except AutoStopConfigError as exc:
                raise ApiError(str(exc)) from None
            dev["auto_stop"] = cfg
            self._save()
        self._autostop.drop_pending(dev_id)
        log.info("充满自动停配置已更新：%s %s", dev.get("name"), cfg)
        return self.snapshot(dev_id)

    def simulate_guard(self, dev_id: str, port: Any, voltage: Any = 20.0,
                       current: Any = 0.0, seconds: Any = 8.0) -> dict:
        """仅演示模式：往演示会话注入一段模拟读数，用来演练防护触发。"""
        if not self.demo:
            raise ApiError("模拟注入只在演示模式（--demo）下可用，真机不接受伪造读数", 400)
        port_s = str(port or "").lower()
        if port_s not in PORT_META:
            raise ApiError("端口只能是 c1 / c2 / c3 / a")
        def _num(val, name, lo, hi):
            try:
                f = float(val)
            except (TypeError, ValueError):
                raise ApiError(f"{name} 必须是数字") from None
            if isinstance(val, bool) or not (lo <= f <= hi):
                raise ApiError(f"{name} 超出范围 {lo}~{hi}")
            return f
        v = _num(voltage, "voltage", 0.0, 25.0)
        a = _num(current, "current", 0.0, 10.0)
        sec = _num(seconds, "seconds", 1.0, 60.0)
        phase, detail, sess = self._phase_of(dev_id)
        if sess is None or phase != "ready" or not hasattr(sess, "simulate"):
            raise ApiError(f"演示会话未就绪（{phase}{('：' + detail) if detail else ''}）", 409)
        bit = 1 << PORT_META[port_s]["bit"]
        if not (int(sess.props.get(16, 0)) & bit):
            self.set_port(dev_id, port_s, True)
        sess.simulate(port_s, v, a, sec)
        log.info("演示：已注入 %s 口模拟读数 %.1fV / %.1fA（%.0fs）", port_s.upper(), v, a, sec)
        return self.snapshot(dev_id)

    # ------------------------------------------------------------------
    # 快照
    # ------------------------------------------------------------------
    def _phase_of(self, dev_id: str) -> tuple[str, str, Any]:
        with self._lock:
            sess = self.sessions.get(dev_id)
            paused = dev_id in self.paused
        if sess is None:
            return ("paused" if paused else "stopped"), ("已断开" if paused else "未启动"), None
        return sess.phase, getattr(sess, "phase_detail", ""), sess

    def snapshot(self, dev_id: str) -> dict:
        with self._lock:
            dev = self._get_device(dev_id)
        phase, detail, sess = self._phase_of(dev_id)
        props: dict[int, Any] = {}
        ports_raw: dict[int, dict] = {}
        device_info: dict[str, str] = {}
        if sess is not None:
            try:
                props = dict(sess.props)
            except Exception:  # noqa: BLE001
                props = {}
            try:
                ports_raw = dict(sess.ports)
            except Exception:  # noqa: BLE001
                ports_raw = {}
            try:
                device_info = dict(sess.device_info)
            except Exception:  # noqa: BLE001
                device_info = {}

        mask = props.get(16)
        if not isinstance(mask, int):
            mask = 0x0F
        ports: dict[str, dict] = {}
        for name, meta in PORT_META.items():
            d = ports_raw.get(meta["piid"]) or {}
            enabled = bool((mask >> meta["bit"]) & 1)
            v = round(float(d.get("voltage") or 0.0), 1)
            a = round(float(d.get("current") or 0.0), 1)
            p = round(float(d.get("power") or 0.0), 1)
            cd = props.get(meta["timer_piid"])
            ports[name] = {
                "name": name.upper(),
                "piid": meta["piid"],
                "voltage": v,
                "current": a,
                "power": p,
                "active": bool(d.get("active")),
                "protocol": d.get("protocol") or "idle",
                "enabled": enabled,
                "countdown": int(cd) if isinstance(cd, int) else 0,
            }
        total = round(sum(p["power"] for p in ports.values() if p["enabled"]), 1)

        def pget(piid: int):
            val = props.get(piid)
            return val if isinstance(val, int) else None

        settings = {
            "scene": pget(5),
            "scene_label": SCENE_LABELS.get(pget(5)),
            "screen_timeout": pget(6),
            "screen_timeout_label": SCREEN_LABELS.get(pget(6)),
            "language": pget(13),
            "usb_a_low_current": pget(15),
            "idle_screen": pget(19),
            "orientation_lock": pget(20),
            "countdown_setting": pget(8),
            "ports_mask": mask,
            "protocol_extend": pget(21),
            "protocol_switches": decode_protocol_switches(pget(21) or 0),
        }
        guard_cfg = normalize_guard(dev.get("guard"))
        guard = {**guard_cfg, **self._guard.view(dev_id, guard_cfg, phase)}
        beat_age = (time.time() - self._guard_beat) if self._guard_beat else None
        guard["alive"] = bool(beat_age is not None and beat_age < GUARD_ALIVE_SEC)
        guard["heartbeat_age"] = round(beat_age, 1) if beat_age is not None else None
        guard["log_file"] = str(self._guard_log.path)
        guard["log_total"] = self._guard_log.count(dev_id)
        as_cfg = normalize_autostop(dev.get("auto_stop"))
        auto_stop = {**as_cfg, **self._autostop.view(dev_id, as_cfg, phase)}
        auto_stop["alive"] = guard["alive"]
        auto_stop["heartbeat_age"] = guard["heartbeat_age"]
        return {
            "id": dev_id,
            "name": dev.get("name") or "酷态科 10U",
            "model": device_info.get("model") or dev.get("model", ""),
            "mac": dev.get("mac", ""),
            "did": dev.get("did", ""),
            "demo": bool(self.demo or dev.get("demo")),
            "phase": phase,
            "detail": detail or "",
            "connected": phase == "ready",
            "paused": phase == "paused",
            "firmware": device_info.get("fw") or "",
            "total_power": total if phase == "ready" else 0.0,
            "ports": ports,
            "settings": settings,
            "guard": guard,
            "auto_stop": auto_stop,
            "conn": self._conn_view(dev_id),
            "props": {str(k): v for k, v in props.items()},
            "updated_at": time.time(),
        }

    def overview(self) -> dict:
        with self._lock:
            ids = [d["id"] for d in self.devices]
        return {
            "version": __version__,
            "demo": self.demo,
            "ui": dict(self.ui),
            "devices": [self.snapshot(i) for i in ids],
            "login": self._login.status() if self._login is not None else {},
            "guard_gap": self.guard_gap(),
        }

    # ------------------------------------------------------------------
    # 写入（白名单 + 取值范围 + 串行）
    # ------------------------------------------------------------------
    def _validate_piid(self, piid: Any, value: Any) -> tuple[int, int]:
        try:
            piid_i = int(piid)
        except (TypeError, ValueError):
            raise ApiError("PIID 必须是整数") from None
        if piid_i not in WRITABLE_PIIDS:
            raise ApiError(f"不允许写入 PIID {piid_i}（可写：{sorted(WRITABLE_PIIDS)}）")
        lo, hi = WRITABLE_PIIDS[piid_i]
        if isinstance(value, bool):
            # 开关类（0/1）允许直接传 true/false；其它属性传布尔视为类型错误
            if hi > 1:
                raise ApiError(f"PIID {piid_i} 的 value 必须是整数（0~{hi}）")
            return piid_i, int(value)
        if not isinstance(value, (int, float, str)):
            raise ApiError("value 必须是整数")
        try:
            val_i = int(value)
        except (TypeError, ValueError):
            raise ApiError("value 必须是整数") from None
        if isinstance(value, float) and value != val_i:
            raise ApiError("value 必须是整数")
        if not (lo <= val_i <= hi):
            raise ApiError(f"PIID {piid_i} 的 value 超出范围 {lo}~{hi}")
        return piid_i, val_i

    def _run_write(self, dev_id: str, coro_factory, timeout: float = 25.0) -> dict:
        """在设备事件循环里执行写命令（阻塞调用方直到回包）。"""
        with self._write_lock:
            phase, detail, sess = self._phase_of(dev_id)
            if sess is None or phase != "ready" or sess.loop is None:
                hint = {"paused": "已断开，先连接", "connecting": "正在连接", "authenticating": "正在认证",
                        "reconnecting": "正在重连"}.get(phase, phase)
                raise ApiError(f"设备未就绪（{hint}{('：' + detail) if detail else ''}）", 409)
            try:
                fut = asyncio.run_coroutine_threadsafe(coro_factory(sess), sess.loop)
            except RuntimeError as exc:
                raise ApiError(f"设备会话不可用：{exc}", 409) from None
            try:
                resp = fut.result(timeout=timeout)
            except concurrent.futures.TimeoutError:
                raise ApiError("设备响应超时（蓝牙可能已断开，稍后会自动重连）", 504) from None
            except Exception as exc:  # noqa: BLE001
                raise ApiError(f"写入失败：{exc}", 502) from None
            if resp is None:
                raise ApiError("设备没有响应", 502)
        return self.snapshot(dev_id)

    def set_prop(self, dev_id: str, piid: Any, value: Any) -> dict:
        piid_i, val_i = self._validate_piid(piid, value)

        async def _do(sess):
            return await sess.set_prop(piid_i, val_i)

        return self._run_write(dev_id, _do)

    def set_port(self, dev_id: str, port: str, on: Any) -> dict:
        port = str(port or "").lower()
        if port not in PORT_META:
            raise ApiError("端口只能是 c1 / c2 / c3 / a")
        if not isinstance(on, bool):
            raise ApiError("on 必须是 true 或 false")
        meta = PORT_META[port]
        # 读-改-写在写锁内一次完成
        with self._write_lock:
            phase, detail, sess = self._phase_of(dev_id)
            if sess is None or phase != "ready" or sess.loop is None:
                raise ApiError(f"设备未就绪（{phase}{('：' + detail) if detail else ''}）", 409)
            cur = sess.props.get(16)
            if not isinstance(cur, int):
                raise ApiError("还没读到端口状态，请稍后再试", 409)
            bit = 1 << meta["bit"]
            target = (cur | bit) if on else (cur & ~bit)
            if target == cur:
                return self.snapshot(dev_id)

            async def _do(s):
                return await s.set_prop(16, target)

            try:
                fut = asyncio.run_coroutine_threadsafe(_do(sess), sess.loop)
                resp = fut.result(timeout=25.0)
            except concurrent.futures.TimeoutError:
                raise ApiError("设备响应超时（蓝牙可能已断开）", 504) from None
            except Exception as exc:  # noqa: BLE001
                raise ApiError(f"写入失败：{exc}", 502) from None
            if resp is None:
                raise ApiError("设备没有响应", 502)
        return self.snapshot(dev_id)

    def set_countdown(self, dev_id: str, port: str, minutes: Any) -> dict:
        port = str(port or "").lower()
        if port not in PORT_META:
            raise ApiError("端口只能是 c1 / c2 / c3 / a")
        piid = PORT_META[port]["timer_piid"]
        piid_i, minutes_i = self._validate_piid(piid, minutes)
        if isinstance(minutes, bool):
            raise ApiError("minutes 必须是 0~1440 的整数")

        async def _do(sess):
            return await sess.set_prop(piid_i, minutes_i)

        return self._run_write(dev_id, _do)

    def set_mode(self, dev_id: str, mode: Any) -> dict:
        if isinstance(mode, str) and not mode.strip().lstrip("-").isdigit():
            key = mode.strip().lower()
            if key not in SCENE_ALIASES:
                raise ApiError(f"未知场景模式：{mode}（可用：ai / digital / single / balance 或 1~4）")
            val = SCENE_ALIASES[key]
        else:
            val = self._validate_piid(5, mode)[1]

        async def _do(sess):
            return await sess.set_prop(5, val)

        return self._run_write(dev_id, _do)

    def set_settings(self, dev_id: str, updates: dict) -> dict:
        if not isinstance(updates, dict) or not updates:
            raise ApiError("没有要修改的设置项")
        planned: list[tuple[int, int]] = []
        unknown = [k for k in updates if k not in SETTING_KEYS]
        if unknown:
            raise ApiError(f"未知设置项：{', '.join(unknown)}（可改：{', '.join(SETTING_KEYS)}）")
        for key, value in updates.items():
            if key == "scene" and isinstance(value, str) and not value.strip().lstrip("-").isdigit():
                k = value.strip().lower()
                if k not in SCENE_ALIASES:
                    raise ApiError(f"未知场景模式：{value}")
                value = SCENE_ALIASES[k]
            piid, val = self._validate_piid(SETTING_KEYS[key], value)
            planned.append((piid, val))
        last: Optional[dict] = None
        for piid, val in planned:
            async def _do(sess, p=piid, v=val):
                return await sess.set_prop(p, v)
            last = self._run_write(dev_id, _do)
        return last if last is not None else self.snapshot(dev_id)

    # ------------------------------------------------------------------
    # 扫码登录（添加设备）
    # ------------------------------------------------------------------
    def _on_login_ready(self, cfg: dict) -> str:
        if self.demo:
            raise ApiError("演示模式不支持添加真实设备")
        return self.add_device(cfg, connect=True)

    def login_start(self, mode: str = "qr") -> dict:
        if self.demo:
            raise ApiError("演示模式不支持扫码登录", 400)
        return self._login.start("browser" if str(mode).lower() in ("browser", "web") else "qr")

    def login_status(self) -> dict:
        return self._login.status()

    def login_pick(self, did: str) -> dict:
        if not did:
            raise ApiError("缺少 did")
        return self._login.pick(str(did))

    def login_cancel(self) -> dict:
        return self._login.cancel()

    # ------------------------------------------------------------------
    # 界面偏好
    # ------------------------------------------------------------------
    def update_ui(self, updates: dict) -> dict:
        if not isinstance(updates, dict):
            raise ApiError("ui 必须是对象")
        with self._lock:
            for k, v in updates.items():
                if k not in DEFAULT_UI:
                    raise ApiError(f"未知界面设置项：{k}")
                if k == "auto_start" and self.demo:
                    raise ApiError("演示模式不支持修改开机自启", 400)
                if k == "ball_pos":
                    self.ui[k] = normalize_ball_pos(v)
                elif k in UI_ENUMS:
                    allowed = UI_ENUMS[k]
                    if not isinstance(v, str) or v not in allowed:
                        raise ApiError(f"{k} 只能是 {' / '.join(allowed)}")
                    self.ui[k] = v
                else:
                    if not isinstance(v, bool):
                        raise ApiError(f"{k} 必须是 true 或 false")
                    self.ui[k] = v
            self._save()
            result = dict(self.ui)
        # 锁外回调（置顶等偏好立即生效，不必等 _watch_ui 0.7s 轮询）
        cb = getattr(self, "on_ui_changed", None)
        if callable(cb):
            try:
                cb(result)
            except Exception as exc:  # noqa: BLE001
                log.warning("应用界面设置变更回调失败: %s", exc)
        return result


def _safe_radio_reset() -> None:
    try:
        radio_toggle_sync()
    except Exception as exc:  # noqa: BLE001
        log.warning("蓝牙无线电复位失败: %s", exc)
