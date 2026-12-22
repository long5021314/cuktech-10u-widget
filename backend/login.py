"""小米账号登录：米家 App 扫码 / 浏览器登录，成功后回调交出设备凭据。

派生自 li-hardy-han/cuktech-10-ultra-control (MIT) 的 app/xlogin.py，
改为回调式（不直接写 config.json），由 DeviceManager 决定如何入库。

流程（小米云官方那套设备码登录）：
1. /longPolling/loginUrl 拿二维码图片 + 登录页 URL + 长轮询端点
2. 两种完成方式，走同一个长轮询：扫码 / 浏览器登录
3. 长轮询返回后拿 ssecurity + 一次性 location，换 serviceToken
4. 用 serviceToken 问云要设备列表（带 token），再问 ble_key（beaconkey）
5. 回调 on_ready(cfg) 入库

安全提醒：产出的 cfg 含设备 token 与蓝牙密钥，等价于充电器的钥匙，
只存本地 config.json，不要发给别人。
"""
from __future__ import annotations

import logging
import threading
import time
import webbrowser
from typing import Callable, Optional

from .xcloud import QrCodeXiaomiCloudClient, XiaomiCloudLoginError

_LOGGER = logging.getLogger("cuktech.login")

# 型号/名字里带这些字样的，优先当成 10 号 Ultra（AD1204）等酷态科充电器
DEVICE_HINTS = ("njcuk", "ad1204", "cuktech", "charger", "10u", "10号", "10 号", "酷态科")

POLL_TICK = 0.5
BEACONKEY_TIMEOUT = 20.0


def _mask(secret: str, keep: int = 4) -> str:
    if not secret:
        return "<空>"
    return f"len={len(secret)} …{secret[-keep:]}"


def _is_relevant(dev) -> bool:
    blob = f"{getattr(dev, 'model', '')} {getattr(dev, 'name', '')}".lower()
    return any(h in blob for h in DEVICE_HINTS)


class LoginManager:
    """一次扫码登录会话的完整状态机。

    state: idle / waiting / fetching / need_pick / ready / error / cancelled
    """

    def __init__(self, on_ready: Optional[Callable[[dict], Optional[str]]] = None,
                 on_event: Optional[Callable[[str, str], None]] = None):
        self._on_ready = on_ready
        self._on_event = on_event
        self._lock = threading.Lock()
        self._client: Optional[QrCodeXiaomiCloudClient] = None
        self._thread: Optional[threading.Thread] = None
        self._cancel = threading.Event()
        self._state = "idle"
        self._message = ""
        self._qr: Optional[str] = None
        self._login_url: Optional[str] = None
        self._devices: list[dict] = []
        self._config: Optional[dict] = None
        self._added_id: Optional[str] = None
        self._started_at = 0.0
        self._expires_in = 300
        self._mode = "qr"

    # ---------- 对外接口 ----------

    def start(self, mode: str = "qr") -> dict:
        """开始一次登录。mode = qr（面板里显示二维码）| browser（交给系统浏览器）。"""
        self.cancel()
        self._cancel.clear()
        self._mode = mode
        self._config = None
        self._added_id = None
        self._devices = []
        self._qr = None
        self._login_url = None
        self._set("waiting", "正在获取二维码…")

        try:
            client = QrCodeXiaomiCloudClient()
            info = client.start_qr_login()
        except Exception as e:  # noqa: BLE001 - 网络错误原样回给界面
            _LOGGER.exception("获取二维码失败")
            self._set("error", f"获取二维码失败：{e}")
            return self.status()

        self._client = client
        self._qr = info.get("qr_image")
        self._login_url = info.get("login_url")
        self._started_at = time.time()
        self._expires_in = int(getattr(client, "_timeout", 300) or 300)

        if mode == "browser" and self._login_url:
            try:
                webbrowser.open(self._login_url)
                self._set("waiting", "已在浏览器打开登录页，登录完成后会自动继续")
            except Exception as e:  # noqa: BLE001
                _LOGGER.warning("打开浏览器失败：%s", e)
                self._set("waiting", "无法自动打开浏览器，请把链接复制到浏览器打开")
        else:
            self._set("waiting", "用米家 App 扫下面的二维码")

        self._thread = threading.Thread(target=self._wait_and_finish, args=(client,), daemon=True)
        self._thread.start()
        return self.status()

    def status(self) -> dict:
        with self._lock:
            remain = max(0, int(self._expires_in - (time.time() - self._started_at))) \
                if self._state == "waiting" else 0
            return {
                "state": self._state,
                "message": self._message,
                "qr": self._qr,
                "login_url": self._login_url,
                "mode": self._mode,
                "remain": remain,
                "devices": list(self._devices),
                "config": dict(self._config) if self._config else None,
                "added_id": self._added_id,
            }

    def pick(self, did: str) -> dict:
        """多台设备时选一台，继续收尾。"""
        if self._state != "need_pick":
            return self.status()
        dev = next((d for d in self._devices if d.get("did") == did), None)
        if dev is None:
            return self.status()
        client = self._client
        self._set("fetching", f"正在获取「{dev.get('name') or '设备'}」的蓝牙密钥…")
        self._thread = threading.Thread(target=self._finish_with, args=(client, dev), daemon=True)
        self._thread.start()
        return self.status()

    def cancel(self) -> dict:
        self._cancel.set()
        client = self._client
        if client is not None:
            try:
                client.stop_poll()
            except Exception:  # noqa: BLE001
                pass
        th = self._thread
        if th and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.0)
        self._thread = None
        if self._state not in ("ready", "idle"):
            self._set("cancelled", "已取消")
        return self.status()

    # ---------- 内部 ----------

    def _wait_and_finish(self, client: QrCodeXiaomiCloudClient) -> None:
        deadline = time.time() + self._expires_in + 30
        while time.time() < deadline:
            if self._cancel.is_set():
                return
            if client._poll_done:          # noqa: SLF001
                break
            self._heartbeat()
            time.sleep(POLL_TICK)
        else:
            self._set("error", "二维码已过期，请刷新后重试")
            return

        if client._poll_error:             # noqa: SLF001
            self._set("error", str(client._poll_error))
            return

        self._set("fetching", "登录成功，正在向小米云要设备列表…")
        try:
            client.complete_qr_login()
            _LOGGER.info("serviceToken: %s", _mask(client._service_token or ""))
            devices = client.get_devices()
        except XiaomiCloudLoginError as e:
            self._set("error", str(e))
            return
        except Exception as e:             # noqa: BLE001
            _LOGGER.exception("拉取设备失败")
            self._set("error", f"拉取设备失败：{e}")
            return

        if not devices:
            self._set("error", "这个小米账号下没有可用的设备（需要在米家里添加过充电器）")
            return

        # 优先只显示像酷态科充电器的设备；一台都没有再退回显示全部
        relevant = [d for d in devices if _is_relevant(d)]
        candidates = relevant or devices
        candidates = self._rank(candidates)
        if len(candidates) == 1:
            d = candidates[0]
            self._finish_with(client, {"did": d.did, "name": d.name, "model": d.model,
                                       "mac": d.mac, "_token": d.token})
            return

        self._devices = [{"did": d.did, "name": d.name, "model": d.model, "mac": d.mac}
                         for d in candidates]
        self._set("need_pick", f"账号下有 {len(candidates)} 台设备，请选择要添加的那一台")

    def _finish_with(self, client: QrCodeXiaomiCloudClient, dev: dict) -> None:
        token = dev.get("_token")
        if token is None:                   # 从 need_pick 进来时要重新查一次
            try:
                all_devs = client.get_devices()
            except Exception as e:          # noqa: BLE001
                self._set("error", f"重新获取设备失败：{e}")
                return
            match = next((d for d in all_devs if d.did == dev.get("did")), None)
            if match is None:
                self._set("error", "设备已不在账号下，请重新登录")
                return
            token = match.token
            dev = {"did": match.did, "name": match.name, "model": match.model, "mac": match.mac}

        if self._cancel.is_set():
            return
        try:
            key = client.get_beaconkey(dev["did"], timeout=BEACONKEY_TIMEOUT)
        except Exception as e:              # noqa: BLE001
            _LOGGER.exception("获取 beaconkey 失败")
            self._set("error", f"获取蓝牙密钥失败：{e}")
            return
        if not key:
            self._set("error", "取不到蓝牙密钥（beaconkey）。请确认设备已绑定米家、固件较新且支持蓝牙直连")
            return

        mac = (dev.get("mac") or "").upper()
        if not mac:
            self._set("error", "设备没有 MAC 地址，无法建立蓝牙连接")
            return
        cfg = {
            "name": dev.get("name") or "酷态科 10U",
            "model": dev.get("model") or "",
            "mac": mac,
            "token": token,
            "ble_key": key,
            "did": dev.get("did") or "",
        }
        _LOGGER.info("登录完成：%s (%s) mac=%s token=%s ble_key=%s",
                     cfg["name"], cfg["model"], cfg["mac"], _mask(cfg["token"]),
                     _mask(cfg["ble_key"]))
        with self._lock:
            self._config = cfg
        added = None
        if self._on_ready is not None:
            try:
                added = self._on_ready(cfg)
            except Exception as e:          # noqa: BLE001
                _LOGGER.exception("保存设备失败")
                self._set("error", f"保存设备失败：{e}")
                return
        else:
            # 没给回调时，cancelled/error 以外的状态保留；测试用
            pass
        with self._lock:
            self._added_id = added
        self._set("ready", f"已添加：{cfg['name']}")

    def _heartbeat(self) -> None:
        with self._lock:
            if self._state == "waiting":
                remain = max(0, int(self._expires_in - (time.time() - self._started_at)))
                base = ("用米家 App 扫下面的二维码" if self._mode == "qr"
                        else "已在浏览器打开登录页，登录完成后会自动继续")
                self._message = f"{base}（剩 {remain} 秒）"

    def _set(self, state: str, message: str) -> None:
        with self._lock:
            self._state = state
            self._message = message
        _LOGGER.info("登录状态：%s - %s", state, message)
        if self._on_event:
            try:
                self._on_event(state, message)
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _rank(devices: list) -> list:
        def score(d) -> int:
            blob = f"{getattr(d, 'model', '')} {getattr(d, 'name', '')}".lower()
            return -sum(1 for h in DEVICE_HINTS if h in blob)
        return sorted(devices, key=score)
