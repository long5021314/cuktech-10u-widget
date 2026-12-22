"""酷态科 10 号 Ultra — 单个设备的 BLE 会话（在独立线程的事件循环里运行）。

派生自 li-hardy-han/cuktech-10-ultra-control (MIT) 的 app/session.py，
去掉了 GUI 事件泵依赖，保持同样的重连/无线电复位/串行事务策略：

- 每次重连重建 controller（复用旧对象实测会卡死）
- 连续失败时尝试蓝牙无线电 OFF/ON 复位
- 推送监听与命令事务共用 controller._cmd_lock，避免抢走命令响应帧
"""
from __future__ import annotations

import asyncio
import logging
import queue
import time
from typing import Any, Optional

from .ble import CuktechBLEController, protocol
from . import state as app_state

log = logging.getLogger("cuktech.session")

SIID = protocol.SIID_CHARGER

# 轮询的属性（初始刷新 + 界面显示）
SETTING_PIIDS = (5, 6, 7, 8, 9, 10, 11, 12, 13, 15, 16, 19, 20, 21)
CAP_PIIDS = (17, 18)          # 端口协议能力
PORT_PIIDS = (1, 2, 3, 4)     # 端口实时数据
PORT_NAMES = {1: "c1", 2: "c2", 3: "c3", 4: "a"}

RECONNECT_DELAYS = (2.0, 5.0, 10.0, 15.0, 30.0)
# 默认不自动复位蓝牙无线电：复位会断开本机所有蓝牙设备（耳机/鼠标等），
# 而当手机米家占着充电器时会反复触发。设置页提供「蓝牙复位」手动按钮。
RADIO_RESET_EVERY = 0
PORT_REFRESH_SEC = 10.0       # 端口 GET 兜底刷新周期（推送为主）


class DeviceSession:
    """一个充电器连接会话（生命周期全部在 BLE 线程内）。"""

    def __init__(self, config: dict, events: Optional["queue.Queue[tuple]"] = None):
        self.config = config
        self.events = events
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.ctrl: Optional[CuktechBLEController] = None

        # 状态镜像（BLE 线程写；HTTP 线程只做只读快照）
        self.props: dict[int, Any] = {}      # piid -> value
        self.ports: dict[int, dict] = {}     # piid -> decode_port 结果
        self.device_info: dict[str, str] = {}
        self.phase = "idle"                  # idle/connecting/authenticating/ready/reconnecting/stopped/paused
        self.phase_detail = ""

        self._stop = asyncio.Event()
        self._started = False
        self._force_reconnect = False

    # ------------------------------------------------------------------
    # 线程入口
    # ------------------------------------------------------------------
    def start(self) -> None:
        """在后台线程里调用：创建事件循环并跑主循环。"""
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._started = True
        try:
            self.loop.run_until_complete(self.run())
        finally:
            try:
                self.loop.close()
            except Exception:  # noqa: BLE001
                pass

    def request_stop(self) -> None:
        """线程安全：请求停止。"""
        if self.loop is not None and self._started:
            try:
                self.loop.call_soon_threadsafe(self._stop.set)
            except RuntimeError:       # 循环已关闭
                pass

    def request_reconnect(self) -> None:
        """线程安全：请求断开并重连（下一次就绪循环检查时生效）。"""
        self._force_reconnect = True

    # ------------------------------------------------------------------
    # 事件发射
    # ------------------------------------------------------------------
    def _emit(self, kind: str, *payload: Any) -> None:
        if self.events is not None:
            try:
                self.events.put_nowait((kind, *payload))
            except queue.Full:
                pass
        if kind == "log":
            log.info("%s", payload[0] if payload else "")

    def _set_phase(self, phase: str, detail: str = "") -> None:
        self.phase = phase
        self.phase_detail = detail
        self._emit("phase", phase, detail)

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------
    def has_credentials(self) -> bool:
        return bool(self.config.get("mac") and self.config.get("token"))

    async def _idle_until_configured(self) -> None:
        while not self._stop.is_set() and not self.has_credentials():
            self._set_phase("login", "请先登录米家账号")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass

    async def run(self) -> None:
        fail_count = 0
        auth_fail_streak = 0
        self._set_phase("connecting" if self.has_credentials() else "login")
        while not self._stop.is_set():
            if not self.has_credentials():
                await self._idle_until_configured()
                if self._stop.is_set():
                    break
            try:
                await self._connect_and_auth()
                fail_count = 0
                auth_fail_streak = 0
                await self._ready_loop()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                if self._stop.is_set():
                    break
                if str(exc) == "认证失败":
                    auth_fail_streak += 1
                else:
                    auth_fail_streak = 0
                if auth_fail_streak >= 3:
                    # token 可能失效（换绑/重配对）——停止无效重试，等用户重新添加
                    self._set_phase("auth_failed", "认证失败：token 可能已失效，请在设备菜单移除后重新扫码添加")
                    await self._teardown()
                    await self._stop.wait()
                    return
                fail_count += 1
                delay = RECONNECT_DELAYS[min(fail_count - 1, len(RECONNECT_DELAYS) - 1)]
                log.warning("会话异常（第 %d 次）: %s → %.0f 秒后重连",
                            fail_count, exc, delay)
                detail = f"{exc}; {delay:.0f}s 后重连"
                if fail_count >= 2:
                    detail += "（多次失败可在设置页点「蓝牙复位」）"
                self._set_phase("reconnecting", detail)
                await self._teardown()
                if RADIO_RESET_EVERY and fail_count % RADIO_RESET_EVERY == 0:
                    await self._maybe_radio_reset()
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
        self._set_phase("stopped")
        await self._teardown()

    async def _connect_and_auth(self) -> None:
        self._set_phase("connecting", self.config.get("mac", ""))
        # 每次都重建 controller（复用旧对象实测会卡死）
        self.ctrl = CuktechBLEController(self.config["mac"],
                                         bytes.fromhex(self.config["token"]))
        await self.ctrl.connect()
        if self._stop.is_set():
            raise asyncio.CancelledError()
        self._set_phase("authenticating")
        ok = await self.ctrl.authenticate()
        if not ok:
            raise ConnectionError("认证失败")
        if self._stop.is_set():
            raise asyncio.CancelledError()
        self._emit("log", "认证成功，命令通道就绪")

        try:
            await self.ctrl.read_device_info()
        except Exception as exc:  # noqa: BLE001
            log.warning("read_device_info 失败: %s", exc)
        self.device_info = {
            "model": self.config.get("model", ""),
            "name": self.config.get("name", ""),
            "fw": getattr(self.ctrl, "firmware_version", "") or "",
        }
        self._emit("device", dict(self.device_info))
        self._set_phase("ready")

    async def _ready_loop(self) -> None:
        if self._stop.is_set():
            return
        ctrl = self.ctrl
        assert ctrl is not None

        # 1) 初始全量刷新（串行 GET，逐条更新镜像）
        self._emit("log", "读取全部属性…")
        await self.get_properties(SETTING_PIIDS + CAP_PIIDS + PORT_PIIDS)

        # 2) 主循环：推送监听 + 周期性端口兜底 GET
        last_port_get = 0.0
        while not self._stop.is_set():
            if self._force_reconnect:
                self._force_reconnect = False
                raise ConnectionError("手动重连")
            now = time.monotonic()
            if now - last_port_get >= PORT_REFRESH_SEC:
                last_port_get = now
                try:
                    await self.refresh_ports()
                except Exception as exc:  # noqa: BLE001
                    raise ConnectionError(f"端口刷新失败: {exc}") from exc

            # 推送监听：与命令事务互斥（共用 controller._cmd_lock）
            async with ctrl._cmd_lock:
                data = await ctrl.wait_notify("cmd_recv", timeout=0.8)
            if data is None:
                if not ctrl.client.is_connected:
                    raise ConnectionError("蓝牙链路断开")
                continue
            try:
                pt, _ = await ctrl._try_decode_inline(data)
            except Exception as exc:  # noqa: BLE001
                log.debug("推送解码失败: %s", exc)
                continue
            if not pt or len(pt) < 8:
                continue
            self._handle_plaintext(pt)

    def _handle_plaintext(self, pt: bytes) -> None:
        piid = pt[7]
        if piid in PORT_PIIDS:
            try:
                hw = None
                val = self.props.get(17 if piid in (1, 2) else 18)
                # 不强行传 hw：与 decode_port_v2 缺省行为保持一致
                dec = app_state.decode_port(piid, pt, hw_protocol=hw)
            except Exception as exc:  # noqa: BLE001
                log.debug("decode_port 失败: %s", exc)
                return
            if dec:
                self.ports[piid] = dec
                self._emit("port", piid, dict(dec))
        elif piid in SETTING_PIIDS or piid in CAP_PIIDS:
            if pt[11] >= 4 and len(pt) >= 17:
                value = int.from_bytes(pt[13:17], "little")
            elif len(pt) >= 14:
                value = pt[13]
            else:
                return
            self.props[piid] = value
            self._emit("prop", piid, value)

    # ------------------------------------------------------------------
    # 属性读写（由 Manager 通过 run_coroutine_threadsafe 调用）
    # ------------------------------------------------------------------
    async def get_properties(self, piids) -> dict[int, Any]:
        ctrl = self.ctrl
        assert ctrl is not None
        out: dict[int, Any] = {}
        for piid in piids:
            if self._stop.is_set():
                break
            try:
                resp = await ctrl.send_miot_command(SIID, piid, value=None)
            except Exception as exc:  # noqa: BLE001
                log.warning("GET PIID%d 失败: %s", piid, exc)
                raise ConnectionError(f"GET PIID{piid}: {exc}") from exc
            if not resp:
                self._emit("prop", piid, None)
                continue
            value = resp.get("value")
            raw = resp.get("raw")
            if piid in PORT_PIIDS and raw:
                dec = app_state.decode_port(piid, raw)
                if dec:
                    self.ports[piid] = dec
                    out[piid] = dec
                    self._emit("port", piid, dict(dec))
                continue
            if value is not None:
                self.props[piid] = value
                out[piid] = value
                self._emit("prop", piid, value)
        return out

    async def refresh_ports(self) -> None:
        await self.get_properties(PORT_PIIDS)

    async def set_prop(self, piid: int, value: int) -> Optional[dict]:
        """写属性；写完回读一次（PIID 21 也回读；其余尽量回读）。"""
        ctrl = self.ctrl
        if ctrl is None:
            raise ConnectionError("会话未就绪")
        resp = await ctrl.send_miot_command(SIID, piid, value=int(value))
        if resp is None:
            self._emit("log", f"SET PIID{piid}={value} 无响应")
            return None
        self._emit("log", f"SET PIID{piid}={value} → "
                          f"{'ack_only' if resp.get('ack_only') else 'ok'}")
        await asyncio.sleep(0.25)
        try:
            back = await ctrl.send_miot_command(SIID, piid, value=None)
        except Exception as exc:  # noqa: BLE001
            log.warning("回读 PIID%d 失败: %s", piid, exc)
            return resp
        if back and back.get("value") is not None:
            self.props[piid] = back["value"]
            self._emit("prop", piid, back["value"])
        return resp

    # ------------------------------------------------------------------
    # 蓝牙无线电复位（扫描不到设备时的救命招）
    # ------------------------------------------------------------------
    async def _maybe_radio_reset(self) -> None:
        log.warning("连续失败 → 尝试蓝牙无线电复位")
        self._emit("log", "尝试蓝牙无线电复位（关→开）…")
        try:
            await asyncio.to_thread(radio_toggle_sync)
            self._emit("log", "无线电复位完成")
        except Exception as exc:  # noqa: BLE001
            self._emit("log", f"无线电复位失败: {exc}")

    async def _teardown(self) -> None:
        ctrl = self.ctrl
        self.ctrl = None
        if ctrl is None:
            return
        try:
            await ctrl.stop_all_notifications()
        except Exception:  # noqa: BLE001
            pass
        try:
            await ctrl.disconnect()
        except Exception:  # noqa: BLE001
            pass


# ----------------------------------------------------------------------
# 无线电复位（同步实现，跑在 to_thread 里）
# ----------------------------------------------------------------------
def radio_toggle_sync() -> None:
    """关闭再打开蓝牙无线电（会短暂断掉本机所有蓝牙设备）。"""
    import asyncio as _asyncio
    from winrt.windows.devices.radios import Radio, RadioState

    async def _inner() -> None:
        access = await Radio.request_access_async()
        if access != 1:
            raise RuntimeError(f"无无线电访问权限: {access}")
        radios = await Radio.get_radios_async()
        # RadioKind: Other=0, WiFi=1, MobileBroadband=2, Bluetooth=3, FM=4
        bt = [r for r in radios if r.kind == 3]
        if not bt:
            raise RuntimeError("没有蓝牙无线电")
        radio = bt[0]
        await radio.set_state_async(RadioState.OFF)
        await _asyncio.sleep(3.0)
        await radio.set_state_async(RadioState.ON)
        for _ in range(10):
            await _asyncio.sleep(1.0)
            if radio.state == RadioState.ON:
                break

    _asyncio.run(_inner())
