"""酷态科 10U 悬浮窗 — 入口。

用法：
  .venv\\Scripts\\pythonw.exe app.py            正常启动（置顶小悬浮窗 + 托盘）
  .venv\\Scripts\\python.exe  app.py --demo     演示模式（模拟数据，不碰蓝牙）
  .venv\\Scripts\\python.exe  app.py --server-only   只跑本地 API 服务，不建窗口
  .venv\\Scripts\\python.exe  app.py --autostart     开机自启：静默到托盘
  CuktechWidget.exe                             打包后的单文件版（资源在 sys._MEIPASS，
                                                数据目录默认 %LOCALAPPDATA%\\CuktechWidget，
                                                可用环境变量 CUKTECH_WIDGET_HOME 覆盖）
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent
# 打包成 exe（PyInstaller onefile）后：只读资源在解包目录 sys._MEIPASS，
# 可写数据（config.json / app.log / data/runtime.json）放到 %LOCALAPPDATA%\CuktechWidget。
FROZEN = bool(getattr(sys, "frozen", False))
RES = Path(getattr(sys, "_MEIPASS", ROOT)) if FROZEN else ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import __version__, winutil  # noqa: E402
from backend.dock import BALL_CENTER_FROM_BOTTOM, BALL_SIZE, DockController  # noqa: E402
from backend.manager import DeviceManager  # noqa: E402
from backend.server import DEFAULT_PORT, ServerThread  # noqa: E402

WINDOW_TITLE = "酷态科 10U 悬浮窗"
WIN_W, WIN_H = 366, 524
MUTEX_NAME = "Local\\CuktechWidgetSingleton_v1"
APP_DIR_NAME = "CuktechWidget"


def default_home() -> Path:
    """可写数据目录：环境变量 CUKTECH_WIDGET_HOME > 打包后 %LOCALAPPDATA%\\CuktechWidget > 源码目录。"""
    env = os.environ.get("CUKTECH_WIDGET_HOME")
    if env:
        return Path(env)
    if FROZEN:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_DIR_NAME
    return ROOT

log = logging.getLogger("cuktech.app")

_user32 = ctypes.windll.user32 if sys.platform == "win32" else None


# ----------------------------------------------------------------------
# 日志
# ----------------------------------------------------------------------
def setup_logging(home: Path) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        fh = logging.handlers.RotatingFileHandler(home / "app.log", maxBytes=1_000_000,
                                                  backupCount=2, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except Exception:  # noqa: BLE001
        pass
    if sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="酷态科 10 号 Ultra 小悬浮窗")
    p.add_argument("--demo", action="store_true", help="演示模式：模拟数据，不连蓝牙")
    p.add_argument("--port", type=int, default=None, help="本地 API 端口（默认 8765）")
    p.add_argument("--autostart", action="store_true", help="开机自启：启动后静默到托盘")
    p.add_argument("--server-only", action="store_true", help="只运行本地 HTTP API，不创建窗口")
    p.add_argument("--no-tray", action="store_true", help="不创建系统托盘图标")
    p.add_argument("--no-transparent", action="store_true", help="关闭窗口圆角透明（排障用）")
    return p.parse_args()


# ----------------------------------------------------------------------
# Windows 窗口辅助
# ----------------------------------------------------------------------
def work_area() -> tuple[int, int, int, int]:
    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    r = RECT()
    try:
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(r), 0):
            return r.left, r.top, r.right, r.bottom
    except Exception:  # noqa: BLE001
        pass
    return 0, 0, 1920, 1080


def find_window(title: str = WINDOW_TITLE) -> int:
    try:
        return int(_user32.FindWindowW(None, title) or 0)
    except Exception:  # noqa: BLE001
        return 0


def show_hwnd(hwnd: int) -> None:
    SW_RESTORE = 9
    try:
        _user32.ShowWindow(hwnd, SW_RESTORE)
        _user32.SetForegroundWindow(hwnd)
    except Exception:  # noqa: BLE001
        pass


def hide_hwnd(hwnd: int) -> None:
    SW_HIDE = 0
    try:
        _user32.ShowWindow(hwnd, SW_HIDE)
    except Exception:  # noqa: BLE001
        pass


def set_topmost_now(hwnd: int, on: bool) -> bool:
    """用 Win32 SetWindowPos 立即切换置顶层级（不移动、不改尺寸、不抢焦点）。

    SWP_NOACTIVATE 保证在游戏里切置顶不会把游戏切到后台；HWND_TOPMOST=-1 /
    HWND_NOTOPMOST=-2 直接改原生 WS_EX_TOPMOST，比跨线程改 WinForms TopMost 可靠。
    """
    if _user32 is None or not hwnd:
        return False
    SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x0002, 0x0001, 0x0010
    insert_after = -1 if on else -2
    try:
        ok = _user32.SetWindowPos(
            ctypes.c_void_p(hwnd), ctypes.c_void_p(insert_after),
            0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        return bool(ok)
    except Exception as exc:  # noqa: BLE001
        log.warning("SetWindowPos 切置顶失败: %s", exc)
        return False


def _give_back_foreground(prev_hwnd: int, my_pid: int, timeout: float = 12.0, window: float = 3.0) -> None:
    """首次显示窗口时 pywebview/窗口重排会多次抢前台：启动这几秒内一抢到就还给原窗口。"""
    t0 = time.monotonic()
    first: Optional[float] = None
    n = 0
    try:
        while time.monotonic() - t0 < timeout:
            time.sleep(0.12)
            if _user32 is None:
                return
            fg = _user32.GetForegroundWindow()
            if not fg:
                continue
            pid = ctypes.c_ulong(0)
            _user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            if pid.value != my_pid:
                if first is not None and n and time.monotonic() - first > 0.8:
                    return  # 已交还且稳定
                continue
            now = time.monotonic()
            if first is None:
                first = now
            if now - first > window:
                if n:
                    log.info("启动期焦点归还结束（共 %d 次）", n)
                return
            if not prev_hwnd or not _user32.IsWindow(prev_hwnd) or _user32.IsIconic(prev_hwnd):
                return
            ok = bool(_user32.SetForegroundWindow(prev_hwnd))
            n += 1
            log.info("启动抢焦点已归还原窗口 hwnd=%s ok=%s (#%d)", prev_hwnd, ok, n)
    except Exception as exc:  # noqa: BLE001
        log.debug("归还前台失败: %s", exc)


def msgbox(text: str, title: str = WINDOW_TITLE, error: bool = False) -> None:
    try:
        _user32.MessageBoxW(None, text, title, 0x10 if error else 0x40)
    except Exception:  # noqa: BLE001
        print(text)


def fmt_gap(seconds: float) -> str:
    """离线时长的人话（秒 → 分/小时/天）。"""
    sec = max(0, int(seconds))
    if sec < 60:
        return f"{sec} 秒"
    if sec < 3600:
        return f"{sec // 60} 分钟"
    if sec < 86400:
        return f"{sec / 3600:.1f} 小时"
    return f"{sec / 86400:.1f} 天"


# ----------------------------------------------------------------------
# 系统托盘
# ----------------------------------------------------------------------
class Tray:
    def __init__(self, app: "WidgetApp"):
        import pystray
        from PIL import Image
        self._pystray = pystray
        self.app = app
        self.image = Image.open(RES / "assets" / "icon.png").resize((64, 64), Image.LANCZOS)
        menu = pystray.Menu(
            pystray.MenuItem("显示面板", self._show, default=True),
            pystray.MenuItem("窗口置顶", self._toggle_pin,
                             checked=lambda item: bool(self.app.manager.ui.get("always_on_top", True))),
            pystray.MenuItem("重新连接", self._reconnect),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self._quit),
        )
        self.icon = pystray.Icon("cuktech-widget", self.image, f"{WINDOW_TITLE}（{__version__}）", menu)
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self.icon.run, name="tray", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:  # noqa: BLE001
            pass

    def _show(self, icon=None, item=None) -> None:
        self.app.show_window()

    def _toggle_pin(self, icon=None, item=None) -> None:
        try:
            cur = bool(self.app.manager.ui.get("always_on_top", True))
            self.app.manager.update_ui({"always_on_top": not cur})
        except Exception as exc:  # noqa: BLE001
            log.warning("托盘切换置顶失败: %s", exc)

    def _reconnect(self, icon=None, item=None) -> None:
        try:
            devs = self.app.manager.devices
            if not devs:
                return
            active = self.app.manager.sessions and next(iter(self.app.manager.sessions), None)
            dev_id = active or devs[0]["id"]
            threading.Thread(target=self.app.manager.reconnect, args=(dev_id,), daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            log.warning("托盘重新连接失败: %s", exc)

    def notify(self, title: str, message: str) -> None:
        """系统托盘气泡通知（Shell_NotifyIcon info，不抢焦点、不弹窗）。"""
        try:
            self.icon.notify(str(message), str(title))
            log.info("托盘通知：[%s] %s", title, message)
        except Exception as exc:  # noqa: BLE001
            log.warning("托盘通知失败: %s", exc)

    def _quit(self, icon=None, item=None) -> None:
        # 不在 pystray 自己的消息循环里弹模态确认框，避免卡死/窗口丢失
        threading.Thread(target=self.app.quit, name="tray-quit", daemon=True).start()


# ----------------------------------------------------------------------
# 暴露给前端的 pywebview JS API（只做窗口动作）
# ----------------------------------------------------------------------
class JsApi:
    def __init__(self, app: "WidgetApp"):
        self._app = app

    def quit(self) -> bool:
        """页面右上角电源键「退出」：另起线程跑确认与销毁，不阻塞 WebView 桥。"""
        threading.Thread(target=self._app.quit, name="ui-quit", daemon=True).start()
        return True

    def minimize(self) -> bool:
        try:
            if self._app.manager.ui.get("dock_ball", True) and self._app.dock is not None:
                self._app.dock.collapse_now()      # 悬浮球模式：最小化 = 收成小球
            else:
                self._app.window.minimize()
        except Exception as exc:  # noqa: BLE001
            log.warning("最小化失败: %s", exc)
        return True

    def set_hold(self, hold: bool = False) -> bool:
        """页面打开模态/弹层时 hold=True：悬浮球先别自动收起。"""
        try:
            if self._app.dock is not None:
                self._app.dock.set_hold(bool(hold))
        except Exception as exc:  # noqa: BLE001
            log.debug("set_hold 失败: %s", exc)
        return True

    def pin_panel(self) -> bool:
        """点击了面板内容 → 固定展开（鼠标移开也不自动收起）。"""
        try:
            if self._app.dock is not None:
                self._app.dock.pin_current()
        except Exception as exc:  # noqa: BLE001
            log.debug("pin_panel 失败: %s", exc)
        return True

    def begin_panel_drag(self) -> bool:
        """按住面板顶栏 → 拖动窗口（松手贴到屏幕边会缩成半圆停靠）。"""
        try:
            log.info("页面请求拖动面板")
            if self._app.dock is not None:
                return bool(self._app.dock.begin_panel_drag())
        except Exception as exc:  # noqa: BLE001
            log.warning("开始拖动面板失败: %s", exc)
        return False

    def ball_press(self) -> bool:
        """小球 pointerdown → 交给 dock 判定：点击=固定展开，移动=拖动。"""
        try:
            if self._app.dock is not None:
                return bool(self._app.dock.begin_ball_press())
        except Exception as exc:  # noqa: BLE001
            log.warning("小球按下处理失败: %s", exc)
        return False

    def version(self) -> str:
        return __version__

    def jslog(self, msg: str = "") -> bool:
        """页面关键状态日志（过场动画/形态切换），写入 app.log 便于排障。"""
        try:
            log.info("page: %s", str(msg)[:200])
        except Exception:  # noqa: BLE001
            pass
        return True


# ----------------------------------------------------------------------
# 应用
# ----------------------------------------------------------------------
class WidgetApp:
    def __init__(self, manager: DeviceManager, port: int, start_hidden: bool,
                 use_tray: bool, transparent: bool = True):
        self.manager = manager
        self.port = port
        self.start_hidden = start_hidden and use_tray
        self.use_tray = use_tray
        self.transparent = transparent
        self.window = None
        self.tray: Tray | None = None
        self._quitting = False
        self._confirming = False
        self._quit_lock = threading.Lock()
        self._last_top: bool | None = None
        self._watch_stop = threading.Event()
        self._page_loaded = threading.Event()   # 页面加载完成后才允许从后台线程调 evaluate_js
        self._ico = str(RES / "assets" / "icon.ico")
        self.dock = DockController(
            WINDOW_TITLE, lambda: dict(self.manager.ui), js_eval=self._eval_js,
            on_ball_pos=lambda pos: self.manager.update_ui({"ball_pos": pos}),
        )
        # 界面偏好（置顶）一改就立即生效
        self.manager.on_ui_changed = self._on_ui_changed

    # ---- 页面脚本（过场动画） ----
    def _on_loaded(self) -> None:
        self._page_loaded.set()

    def _eval_js(self, script: str):
        if not self._page_loaded.is_set() or self.window is None:
            return None
        return self.window.evaluate_js(script)

    # ---- 窗口 ----
    def _create_window(self):
        import webview

        ui = self.manager.ui
        dock_on = bool(ui.get("dock_ball", True))
        left, top, right, bottom = work_area()
        if dock_on:
            # 启动即贴边小球：圆心贴屏幕右边缘，只露左半个圆
            w = h = BALL_SIZE
            x = right - BALL_SIZE // 2
            y = max(top + 8, bottom - BALL_CENTER_FROM_BOTTOM - BALL_SIZE // 2)
        else:
            w, h = WIN_W, WIN_H
            x = max(left, right - WIN_W - 24)
            y = max(top, bottom - WIN_H - 14)
        kwargs = {}
        if self.transparent:
            kwargs["transparent"] = True
        self.window = webview.create_window(
            WINDOW_TITLE,
            f"http://127.0.0.1:{self.port}/",
            js_api=JsApi(self),
            width=w,
            height=h,
            x=x,
            y=y,
            min_size=(56, 56),
            resizable=False,
            frameless=True,
            easy_drag=False,
            on_top=bool(ui.get("always_on_top", True)),
            shadow=False,
            background_color="#0a0e14",
            hidden=self.start_hidden,
            **kwargs,
        )
        self.window.events.closing += self._on_closing
        self.window.events.loaded += self._on_loaded
        return self.window

    def _on_closing(self):
        if self._quitting or not self.use_tray:
            if not self._quitting and not self._confirm_quit():
                return False
            return True
        # 收进托盘而不是退出
        log.info("窗口关闭请求 → 收进托盘（进程与过压防护继续运行；彻底退出请点右上角电源键或托盘「退出」）")
        hwnd = find_window()
        if hwnd:
            hide_hwnd(hwnd)
        return False

    def _confirm_quit(self) -> bool:
        """有真实设备开着过压防护时，退出前确认：退出后防护一起停，避免以为它还在守。"""
        try:
            if not self.manager.guard_armed():
                return True
        except Exception:  # noqa: BLE001
            return True
        try:
            # 先把窗口显示出来并作为确认框的属主：确认框居中在窗口所在的屏、不会跑到
            # 别的显示器或被游戏盖住（之前用 NULL 父窗在托盘线程里弹，确认框经常看不到，
            # 进程就一直挂着退不掉）。
            log.info("请求退出：正在弹出过压防护确认框")
            self.show_window()
            owner = find_window() or 0
            MB_YESNO, MB_ICONWARNING, MB_DEFBUTTON2 = 0x04, 0x30, 0x100
            MB_SETFOREGROUND, MB_TOPMOST = 0x10000, 0x40000
            res = _user32.MessageBoxW(
                ctypes.c_void_p(owner) if owner else None,
                "退出后悬浮窗将关闭，过压防护也会一起停止：\n"
                "充电器将不再受自动断电保护，直到下次启动悬浮窗。\n\n"
                "确定要退出吗？",
                WINDOW_TITLE,
                MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SETFOREGROUND | MB_TOPMOST)
            log.info("退出确认框 → %s", "确定退出" if res == 6 else "取消")
            return res == 6   # IDYES
        except Exception as exc:  # noqa: BLE001
            log.warning("退出确认框失败（按允许退出处理）: %s", exc)
            return True

    def show_window(self) -> None:
        hwnd = find_window()
        if hwnd:
            show_hwnd(hwnd)
            self.dock.wake()
            return
        try:
            self.window.show()
            self.window.restore()
            self.dock.wake()
        except Exception as exc:  # noqa: BLE001
            log.warning("显示窗口失败: %s", exc)

    # ---- 界面偏好同步（置顶 / 开机自启） ----
    def _apply_topmost(self, on: bool) -> None:
        """同步置顶状态：原生 Win32 立即改 z-order，同时更新 pywebview 缓存属性。"""
        on = bool(on)
        changed = self._last_top is None or self._last_top != on
        self._last_top = on
        try:
            if self.window is not None:
                self.window.on_top = on
        except Exception as exc:  # noqa: BLE001
            log.debug("pywebview window.on_top 同步异常: %s", exc)
        hwnd = find_window()
        if hwnd:
            set_topmost_now(hwnd, on)
        if changed:
            log.info("窗口置顶 → %s", on)

    def _on_ui_changed(self, ui: dict) -> None:
        self._apply_topmost(bool(ui.get("always_on_top", True)))

    def _watch_ui(self) -> None:
        applied = {
            "always_on_top": bool(self.manager.ui.get("always_on_top", True)),
            "auto_start": bool(self.manager.ui.get("auto_start", False)),
        }
        self._apply_topmost(applied["always_on_top"])
        if not self.manager.demo:
            try:
                if winutil.is_autostart_enabled() != applied["auto_start"]:
                    winutil.set_autostart(applied["auto_start"])
            except Exception as exc:  # noqa: BLE001
                log.warning("初始开机自启同步失败: %s", exc)
        while not self._watch_stop.wait(0.7):
            # 置顶只看 always_on_top（贴边悬浮球不再强制置顶）
            cur_top = bool(self.manager.ui.get("always_on_top", True))
            cur_start = bool(self.manager.ui.get("auto_start", False)) if not self.manager.demo else applied["auto_start"]
            if cur_top != applied["always_on_top"]:
                applied["always_on_top"] = cur_top
                self._apply_topmost(cur_top)
            if cur_start != applied["auto_start"]:
                applied["auto_start"] = cur_start
                winutil.set_autostart(cur_start)

    # ---- 托盘 / 系统通知 ----
    def _notify(self, title: str, message: str) -> None:
        if self.tray is not None:
            self.tray.notify(title, message)
        else:
            log.info("通知（无托盘）：[%s] %s", title, message)

    # ---- 退出 ----
    def _quit_watchdog(self, seconds: float = 10.0) -> None:
        """兜底看门狗：进入退出流程后若 10 秒仍未退出进程，强制结束不留僵尸进程。

        正常退出会在 1~2 秒内完成，daemon 线程随进程结束自动消失，不会触发。
        """
        time.sleep(seconds)
        log.error("退出流程超时（%.0fs）仍未完成，执行强制结束 os._exit(0)", seconds)
        os._exit(0)

    def quit(self) -> None:
        """执行完整退出（确认 → 停看门线程/托盘 → 销毁窗口 → main 清理资源）。

        建议在工作线程调用；内部有锁防重入（重复点退出不会弹多个确认框）。
        """
        with self._quit_lock:
            if self._quitting or self._confirming:
                return
            self._confirming = True
        try:
            allowed = self._confirm_quit()
        finally:
            self._confirming = False
        if not allowed:
            log.info("退出已取消")
            return
        self._quitting = True
        log.info("开始退出：正在停止看门线程、悬浮球与托盘")
        threading.Thread(target=self._quit_watchdog, args=(10.0,),
                         name="quit-watchdog", daemon=True).start()
        self._watch_stop.set()
        try:
            self.dock.stop()
        except Exception:  # noqa: BLE001
            pass
        if self.tray is not None:
            self.tray.stop()
        try:
            self.window.destroy()
        except Exception as exc:  # noqa: BLE001
            log.warning("销毁窗口失败: %s（将由 10s 退出看门狗兜底收尾）", exc)

    def run(self) -> None:
        import webview

        prev_fg = 0
        try:
            if _user32 is not None:
                prev_fg = int(_user32.GetForegroundWindow() or 0)
        except Exception:  # noqa: BLE001
            prev_fg = 0
        self._create_window()
        if prev_fg and not self.start_hidden:
            threading.Thread(target=_give_back_foreground, args=(prev_fg, os.getpid()),
                             name="give-back-focus", daemon=True).start()
        if self.use_tray:
            try:
                self.tray = Tray(self)
                self.tray.start()
            except Exception as exc:  # noqa: BLE001
                log.warning("托盘启动失败（不影响主窗口）: %s", exc)
                self.tray = None
                if self.start_hidden:
                    self.window.show()
        threading.Thread(target=self._watch_ui, name="ui-watch", daemon=True).start()
        if self.tray is not None:
            self.manager.set_notifier(self._notify)
        try:
            gap = self.manager.guard_gap()
            if gap and int(gap.get("seconds") or 0) >= 60:
                self._notify("过压防护离线提醒",
                             f"悬浮窗上次离线 {fmt_gap(gap['seconds'])}，期间充电器没有自动断电保护")
        except Exception as exc:  # noqa: BLE001
            log.debug("启动离线提示失败: %s", exc)
        self.dock.start()
        icon = self._ico if os.path.exists(self._ico) else None
        log.info("启动窗口: %dx%d port=%d hidden=%s demo=%s",
                 WIN_W, WIN_H, self.port, self.start_hidden, self.manager.demo)
        # WebView2 的缓存/本地存储放在数据目录下（与 config.json 同处，不污染 pywebview 公共目录）
        storage = default_home() / "webview"
        webview.start(debug=False, icon=icon, storage_path=str(storage))


# ----------------------------------------------------------------------
# 单实例 / 运行时信息
# ----------------------------------------------------------------------
def acquire_single_instance() -> int | None:
    try:
        k32 = ctypes.windll.kernel32
        handle = k32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return 0
        if k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            k32.CloseHandle(handle)
            return None
        return int(handle)
    except Exception:  # noqa: BLE001
        return 0


def write_runtime(home: Path, port: int, demo: bool) -> Path:
    data_dir = home / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "runtime.json"
    info = {"pid": os.getpid(), "port": port, "url": f"http://127.0.0.1:{port}/",
            "api": f"http://127.0.0.1:{port}/api/help", "demo": bool(demo),
            "version": __version__, "started_at": time.time()}
    try:
        path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log.warning("写 runtime.json 失败: %s", exc)
    return path


def clear_runtime(path: Path) -> None:
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        if info.get("pid") == os.getpid():
            path.unlink()
    except Exception:  # noqa: BLE001
        pass


# ----------------------------------------------------------------------
# main
# ----------------------------------------------------------------------
def main() -> int:
    args = parse_args()
    home = default_home()
    try:
        home.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        print(f"无法创建数据目录 {home}：{exc}", file=sys.stderr)
        return 1
    setup_logging(home)
    log.info("===== Cuktech Widget %s 启动 argv=%s frozen=%s home=%s =====",
             __version__, sys.argv[1:], FROZEN, home)

    if not args.server_only:
        handle = acquire_single_instance()
        if handle is None:
            hwnd = find_window()
            if hwnd:
                show_hwnd(hwnd)
            else:
                msgbox("悬浮窗已经在运行了。\n如果看不到窗口，请在任务栏或系统托盘的闪电图标里找。")
            return 0

    manager = DeviceManager(home, demo=args.demo)

    preferred = args.port or int(os.environ.get("CUKTECH_WIDGET_PORT", DEFAULT_PORT))
    srv: ServerThread | None = None
    port = preferred
    tried = 0
    while True:
        srv = ServerThread(manager, RES / "web", port=port)
        srv.start()
        srv.ready.wait(10)
        if srv.error is None:
            break
        tried += 1
        if args.port is not None or tried >= 10:
            text = f"本地服务启动失败（端口 {port}）：{srv.error}"
            log.error(text)
            if not args.server_only:
                msgbox(text, error=True)
            else:
                print(text, file=sys.stderr)
            return 1
        log.warning("端口 %d 被占用，尝试下一个…", port)
        port += 1

    runtime_path = write_runtime(home, port, manager.demo)
    log.info("API: http://127.0.0.1:%d/api/help", port)
    manager.start()
    rc = 0
    try:
        if args.server_only:
            print(f"酷态科 10U 本地 API 已启动：http://127.0.0.1:{port}/api/help"
                  f"（demo={manager.demo}，Ctrl+C 退出）", flush=True)
            while True:
                time.sleep(0.5)
        else:
            start_hidden = bool(args.autostart) and not args.no_tray
            app = WidgetApp(manager, port, start_hidden=start_hidden,
                            use_tray=not args.no_tray, transparent=not args.no_transparent)
            app.run()
    except KeyboardInterrupt:
        log.info("收到 Ctrl+C，退出")
    finally:
        log.info("正在关闭…")
        try:
            manager.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            srv.stop()
        except Exception:  # noqa: BLE001
            pass
        clear_runtime(runtime_path)
        log.info("已退出")
    return rc


if __name__ == "__main__":
    sys.exit(main())
