"""贴边悬浮球（加速球）+ 窗口背景（经典 / 透明 / 模糊）的 Win32 窗口控制。

窗口出现之后（进程已被 pywebview 设为 DPI 感知），这里的坐标全部是「物理像素」：
  - 面板态：366×524 面板，停在工作区离小球最近的角落（默认右下角）；
  - 小球态：68×68 小球窗口：
      * dock = right/left/top/bottom：圆心贴着对应屏幕边 → 只露出半个圆；
      * dock = ""：自由漂浮在屏幕内（完整圆，拖动后停在中间时）；
  - 光标进入小球附近（外扩 HOVER_PAD）停留 HOVER_OPEN_DELAY → 展开面板（预览，不固定）；
  - 光标停在小球或面板内 → 面板保持展开；离开面板/小球 LEAVE_DELAY 秒 → 收起成小球；
  - 点击小球 → 固定展开（pinned，鼠标移开也不收；点「最小化」或 DOM 取消固定后恢复）；
  - 拖拽小球 → 跟随光标移动，松手靠近屏幕边缘 → 吸附成贴边半圆；停在屏幕中间 → 保持完整圆；
  - 拖动面板顶栏 → 面板跟随光标；松手时面板边贴到屏幕边（BALL_SNAP_DIST 内）→ 缩成该边的半圆；
    否则弹回最近的角落；
  - 背景：solid / clear 不用系统模糊；blur 调 Win11 的 ACCENT_ENABLE_BLURBEHIND，
    让窗口后面真正的桌面壁纸被模糊（染色主要交给页面 CSS）。
  - 过场动画：小球 → 面板由页面在切形态时播放「从球心放大淡入」（球心相对面板的坐标由
    本模块通过 __setDockState 动态传给页面）；面板 → 小球先调页面 __dockAnim('out') 播
    170ms 缩小淡出，再改窗口尺寸（若中途光标回到面板/小球则 __dockAnim('cancel') 弹回）。
    页面没就绪时退回直接改尺寸。

踩坑记录（重要）：
  pywebview 的透明窗口（WebView2 DefaultBackgroundColor=Transparent）一旦被
  SetWindowPos 直接改尺寸，透明底会失效、透明区域露出一层白底。实测可靠的做法是
  「先 ShowWindow(SW_HIDE) → 改尺寸 → ShowWindow(SW_SHOWNOACTIVATE)」，
  所以 _apply() 里改尺寸都走 _resize_transparent()。_apply 的 Hide/Show 不用于拖动中的
  纯位置移动（拖动时 set_window_rect 只挪位置、不改尺寸，透明保持正常）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import logging
import sys
import threading
import time
from typing import Any, Callable, Optional

log = logging.getLogger("cuktech.dock")

# ---- 逻辑像素（96 DPI 下的 CSS px） ----
PANEL_W, PANEL_H = 366, 524
PANEL_MARGIN_RIGHT, PANEL_MARGIN_BOTTOM = 24, 14
PANEL_MARGIN_LEFT, PANEL_MARGIN_TOP = 24, 14
BALL_SIZE = 68                 # 小球窗口边长；贴边时圆心贴屏幕边 → 只露半个圆（34px）
BALL_CENTER_FROM_BOTTOM = 150  # 默认小球圆心距工作区底边
HOVER_PAD = 22                 # 光标距小球边缘多近算「靠近」
HOVER_OPEN_DELAY = 0.16        # 小球：光标停留多久后展开预览面板（留出时间点击/拖动小球）
LEAVE_DELAY = 0.65             # 鼠标离开面板/小球多久后收起（秒）
COLLAPSE_COOLDOWN = 0.6        # 收起后多少秒内不自动展开（防止边缘来回抖）
GRACE_AFTER_SHOW = 5.0         # 从托盘恢复显示后，强制保持展开的秒数
POLL_SEC = 0.05
COLLAPSE_ANIM_SEC = 0.17       # 收起前先让页面播放「缩回小球」过场动画（与 app.js 时长一致）
EXPAND_GRACE = 0.65            # 展开后宽限：入场动画（约 0.62s）期间光标还停在球上也不算离开
BALL_DRAG_THRESHOLD = 4.0      # 逻辑 px：移动超过才判定为拖动（否则算点击）
PANEL_DRAG_THRESHOLD = 4.0     # 逻辑 px：面板顶栏按下后移动超过才算拖动（否则只是点击顶栏）
BALL_SNAP_DIST = 26.0          # 逻辑 px：小球窗口边距工作区边这么近 → 吸附贴边成半圆
PANEL_DRAG_SNAP = 22.0         # 逻辑 px：拖动面板时面板边距工作区边这么近 → 缩成半圆停靠
PANEL_HEADER_H = 44.0          # 逻辑 px：面板顶部可拖动区域高度（app 上内边距 10 + 顶栏 34）
BALL_DOCKS = ("left", "right", "top", "bottom", "")

user32 = ctypes.windll.user32 if sys.platform == "win32" else None

# ---- Win32 常量 ----
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
SPI_GETWORKAREA = 48
ACCENT_DISABLED = 0
ACCENT_ENABLE_BLURBEHIND = 3
WCA_ACCENT_POLICY = 19


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _AccentPolicy(ctypes.Structure):
    _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]


class _WinCompAttrData(ctypes.Structure):
    _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.c_void_p), ("SizeOfData", ctypes.c_size_t)]


# ----------------------------------------------------------------------
# 基础 Win32 封装
# ----------------------------------------------------------------------
def find_window(title: str) -> int:
    try:
        return int(user32.FindWindowW(None, title) or 0)
    except Exception:  # noqa: BLE001
        return 0


def get_dpi_scale(hwnd: int) -> float:
    try:
        dpi = user32.GetDpiForWindow(ctypes.c_void_p(hwnd))
        if dpi:
            return float(dpi) / 96.0
    except Exception:  # noqa: BLE001
        pass
    return 1.0


def work_area_px() -> tuple[int, int, int, int]:
    r = _RECT()
    try:
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0):
            return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:  # noqa: BLE001
        pass
    return 0, 0, 1920, 1040


def cursor_pos() -> tuple[int, int]:
    pt = wt.POINT()
    try:
        user32.GetCursorPos(ctypes.byref(pt))
    except Exception:  # noqa: BLE001
        pass
    return int(pt.x), int(pt.y)


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = _RECT()
    if user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r)):
        return int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)
    return 0, 0, 0, 0


def show_window(hwnd: int, cmd: int) -> None:
    try:
        user32.ShowWindow(ctypes.c_void_p(hwnd), cmd)
    except Exception as exc:  # noqa: BLE001
        log.debug("ShowWindow(%s) 失败: %s", cmd, exc)


def set_window_rect(hwnd: int, rect: tuple[int, int, int, int]) -> bool:
    x, y, w, h = (int(v) for v in rect)
    try:
        return bool(user32.SetWindowPos(ctypes.c_void_p(hwnd), None, x, y, w, h,
                                        SWP_NOZORDER | SWP_NOACTIVATE))
    except Exception:  # noqa: BLE001
        return False


def move_window(hwnd: int, x: int, y: int, w: int, h: int) -> bool:
    """只挪位置/尺寸、不 Hide/Show 的移动（拖动时高频调用；透明底保持正常）。"""
    try:
        return bool(user32.SetWindowPos(ctypes.c_void_p(hwnd), None, int(x), int(y), int(w), int(h),
                                        SWP_NOZORDER | SWP_NOACTIVATE))
    except Exception:  # noqa: BLE001
        return False


def is_minimized(hwnd: int) -> bool:
    return bool(user32.IsIconic(ctypes.c_void_p(hwnd)))


def is_window_visible(hwnd: int) -> bool:
    return bool(user32.IsWindowVisible(ctypes.c_void_p(hwnd)))


def left_mouse_down() -> bool:
    try:
        return bool(user32.GetAsyncKeyState(0x01) & 0x8000)
    except Exception:  # noqa: BLE001
        return False


def ensure_topmost(hwnd: int) -> None:
    """用户开启「窗口置顶」时兜底补 WS_EX_TOPMOST（置顶但不抢焦点）。

    0.8.5 起贴边悬浮球不再强制置顶（避免取消置顶没效果、挡游戏）：
    只有 ``always_on_top=True`` 时巡检线程才调用本函数；取消置顶后由
    ``app.py`` 的 SetWindowPos(HWND_NOTOPMOST) 把窗口降回普通层级。
    """
    try:
        ex = int(user32.GetWindowLongW(ctypes.c_void_p(hwnd), GWL_EXSTYLE)) & 0xFFFFFFFF
        if ex & WS_EX_TOPMOST:
            return
        user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    except Exception as exc:  # noqa: BLE001
        log.debug("ensure_topmost 失败: %s", exc)


def set_tool_window(hwnd: int, on: bool) -> None:
    """悬浮球模式：隐藏任务栏按钮与 Alt-Tab 项（只留托盘图标）。"""
    try:
        ex = int(user32.GetWindowLongW(ctypes.c_void_p(hwnd), GWL_EXSTYLE))
        if on:
            new = (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        else:
            new = ex & ~WS_EX_TOOLWINDOW
        if new != ex:
            user32.SetWindowLongW(ctypes.c_void_p(hwnd), GWL_EXSTYLE, new)
            user32.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    except Exception as exc:  # noqa: BLE001
        log.debug("set_tool_window 失败: %s", exc)


def apply_backdrop(hwnd: int, mode: str) -> bool:
    """mode: solid / clear / blur / off。blur → Win11 亚克力（模糊窗口后方的桌面）。"""
    try:
        if mode == "blur":
            accent = _AccentPolicy(ACCENT_ENABLE_BLURBEHIND, 0, 0x00000000, 0)
        else:
            accent = _AccentPolicy(ACCENT_DISABLED, 0, 0x00000000, 0)
        data = _WinCompAttrData(WCA_ACCENT_POLICY, ctypes.addressof(accent), ctypes.sizeof(accent))
        res = user32.SetWindowCompositionAttribute(ctypes.c_void_p(hwnd), ctypes.byref(data))
        return bool(res)
    except Exception as exc:  # noqa: BLE001
        log.debug("apply_backdrop(%s) 失败: %s", mode, exc)
        return False


# ----------------------------------------------------------------------
# 几何计算
# ----------------------------------------------------------------------
def _clamp(v: float, lo: float, hi: float) -> int:
    if hi < lo:
        hi = lo
    return int(max(lo, min(v, hi)))


def _clean_pos(pos: Any) -> Optional[dict]:
    if not isinstance(pos, dict):
        return None
    dock = pos.get("dock", "")
    if dock not in BALL_DOCKS:
        dock = ""
    try:
        x = float(pos.get("x"))
        y = float(pos.get("y"))
    except (TypeError, ValueError):
        return None
    if not (x == x and y == y):
        return None
    return {"dock": dock, "x": x, "y": y}


def collapsed_size(scale: float) -> int:
    return max(8, round(BALL_SIZE * scale))


def collapsed_rect(scale: float, pos: Any = None) -> tuple[int, int, int, int]:
    """物理像素：小球窗口矩形。pos={dock,x,y} 为逻辑像素（相对工作区左上角）。

    dock=left/right/top/bottom 时圆心贴对应屏幕边（只露半圆）；dock="" 完整圆。
    pos=None → 默认：贴右边，圆心距工作区底边 150 逻辑 px。
    """
    l, t, r, b = work_area_px()
    s = collapsed_size(scale)
    p = _clean_pos(pos)
    if p is None:
        dock = "right"
        cy = b - round(BALL_CENTER_FROM_BOTTOM * scale)
        y = cy - s // 2
        x = r - s // 2
    else:
        dock = p["dock"]
        x = l + round(p["x"] * scale)
        y = t + round(p["y"] * scale)
    if dock == "right":
        x = r - s // 2
        y = _clamp(y, t, b - s)
    elif dock == "left":
        x = l - s // 2
        y = _clamp(y, t, b - s)
    elif dock == "top":
        y = t - s // 2
        x = _clamp(x, l, r - s)
    elif dock == "bottom":
        y = b - s // 2
        x = _clamp(x, l, r - s)
    else:  # 自由漂浮：完整圆留在工作区内
        x = _clamp(x, l, r - s)
        y = _clamp(y, t, b - s)
    return x, y, s, s


def ball_rect(scale: float, pos: Any = None) -> tuple[int, int, int, int]:
    """兼容旧调用：小球窗口矩形。"""
    return collapsed_rect(scale, pos)


def panel_rect(scale: float, pos: Any = None) -> tuple[int, int, int, int]:
    """物理像素：面板停在工作区里离小球最近的角落（左/右 × 上/下）。"""
    l, t, r, b = work_area_px()
    w, h = round(PANEL_W * scale), round(PANEL_H * scale)
    bx, by, bs, _ = collapsed_rect(scale, pos)
    left_side = (bx + bs / 2.0) < (l + r) / 2.0
    top_side = (by + bs / 2.0) < (t + b) / 2.0
    x = l + round(PANEL_MARGIN_LEFT * scale) if left_side else r - w - round(PANEL_MARGIN_RIGHT * scale)
    y = t + round(PANEL_MARGIN_TOP * scale) if top_side else b - h - round(PANEL_MARGIN_BOTTOM * scale)
    x = _clamp(x, l, r - w)
    y = _clamp(y, t, b - h)
    return x, y, w, h


def fold_origin(scale: float, pos: Any = None) -> tuple[float, float]:
    """小球圆心在「面板窗口坐标系」里的 CSS 逻辑坐标（过场动画的 transform-origin）。"""
    px, py, _pw, _ph = panel_rect(scale, pos)
    bx, by, bs, _ = collapsed_rect(scale, pos)
    ox = ((bx + bs / 2.0) - px) / (scale or 1.0)
    oy = ((by + bs / 2.0) - py) / (scale or 1.0)
    return round(ox, 1), round(oy, 1)


def _in_rect(cx: int, cy: int, rect: tuple[int, int, int, int], pad: int = 0) -> bool:
    x, y, w, h = rect
    return (x - pad) <= cx <= (x + w + pad) and (y - pad) <= cy <= (y + h + pad)


def _edge_state(rx: int, ry: int, rw: int, rh: int, l: int, t: int, r: int, b: int) -> tuple[str, float]:
    """窗口四条边离工作区边的距离，返回最近的边与距离（负值=已越界）。"""
    d = {
        "left": float(rx - l),
        "right": float(r - (rx + rw)),
        "top": float(ry - t),
        "bottom": float(b - (ry + rh)),
    }
    edge = min(d, key=lambda k: d[k])
    return edge, d[edge]


# ----------------------------------------------------------------------
# 控制器（后台线程）
# ----------------------------------------------------------------------
class DockController(threading.Thread):
    """根据光标位置在「面板」与「悬浮小球」两种窗口形态之间切换，并应用背景样式。"""

    def __init__(self, title: str, ui_getter: Callable[[], dict],
                 js_eval: Optional[Callable[[str], Any]] = None,
                 on_ball_pos: Optional[Callable[[dict], Any]] = None):
        super().__init__(name="dock-ball", daemon=True)
        self.title = title
        self._ui = ui_getter
        self._js_eval = js_eval       # 在页面里执行脚本（过场动画 / 状态同步用），可为 None
        self._on_ball_pos = on_ball_pos  # 拖动结束 → 持久化 ball_pos（manager.update_ui）
        self._stop = threading.Event()
        self._hold = False             # 页面有弹层打开 → 不收
        self._force_collapse = False   # 点最小化 → 立刻收成小球
        self._wake = False             # 从托盘恢复显示 → 展开并给一段宽限
        self._pinned = False           # 点击小球后固定展开：鼠标移开也不收
        self._grace_until = 0.0
        self._suppress_until = 0.0
        self._hover_since: Optional[float] = None
        self._leave_at = 0.0           # >0：正在播放收起过场，到点后真正缩成小球
        self._leave_force = False      # 这次收起是否来自「最小化」（不因光标回到面板而取消）
        self._outside_since: Optional[float] = None
        self._mode = ""                # "" / "ball" / "panel"（已应用的形态）
        self._geo: Optional[tuple[int, int, int, int]] = None
        self._style: Optional[tuple[str, str]] = None
        self._tool: Optional[bool] = None
        self._dock_prev = False
        self._meta_sent: Optional[tuple] = None
        self._err_at = 0.0
        # 拖拽 / 按下的状态（后台线程）
        self._press_active = False     # 小球上按下鼠标（点击或拖动判定中）
        self._dragging = False         # 小球正在拖动
        self._panel_drag = False       # 面板顶栏正在拖动
        self._drag_lock = threading.RLock()

    # ---- 外部接口 ----
    def set_hold(self, hold: bool) -> None:
        self._hold = bool(hold)

    def collapse_now(self) -> None:
        self._pinned = False
        self._hover_since = None
        self._force_collapse = True
        if self._leave_at:
            self._leave_force = True
        self._suppress_until = time.monotonic() + COLLAPSE_COOLDOWN

    def wake(self) -> None:
        """从托盘/隐藏恢复显示：展开面板并宽限几秒再允许自动收起。"""
        self._wake = True
        self._grace_until = time.monotonic() + GRACE_AFTER_SHOW
        self._outside_since = None
        self._hover_since = None

    def pin_current(self) -> bool:
        """页面点击面板内容 → 固定（不再因鼠标移开自动收起）。"""
        if self._mode != "panel":
            return False
        self._pinned = True
        self._outside_since = None
        self._hover_since = None
        if self._leave_at:
            self._cancel_leave()
        return True

    def begin_ball_press(self) -> bool:
        """页面 pointerdown 小球 → 开始「点击/拖动」判定（避免轮询漏掉快速点击）。"""
        with self._drag_lock:
            if self._mode != "ball" or self._press_active or self._panel_drag:
                return False
            self._press_active = True
        self._hover_since = None
        threading.Thread(target=self._ball_press_thread, name="dock-ball-press", daemon=True).start()
        return True

    def begin_panel_drag(self) -> bool:
        """页面在面板顶栏 pointerdown → 拖动面板（松手贴边则缩成半圆）。"""
        with self._drag_lock:
            if self._mode != "panel" or self._panel_drag or self._press_active:
                return False
            self._panel_drag = True
        log.info("开始拖动面板")
        self._hover_since = None
        threading.Thread(target=self._panel_drag_thread, name="dock-panel-drag", daemon=True).start()
        return True

    def stop(self) -> None:
        self._stop.set()

    # ---- 页面脚本（过场动画 / 状态） ----
    def _page(self, script: str) -> Any:
        if self._js_eval is None:
            return None
        try:
            return self._js_eval(script)
        except Exception as exc:  # noqa: BLE001
            log.debug("页面脚本执行失败: %s", exc)
            return None

    def _push_meta(self, scale: float, pos: Any) -> None:
        """把 dock / pinned / 动画原点同步给页面（变化时才发）。"""
        p = _clean_pos(pos)
        dock = p["dock"] if p is not None else "right"
        try:
            ox, oy = fold_origin(scale, pos)
        except Exception:  # noqa: BLE001
            ox, oy = 0.0, 0.0
        sig = (dock, bool(self._pinned), ox, oy)
        if sig == self._meta_sent:
            return
        meta = json.dumps({"dock": dock, "pinned": bool(self._pinned), "ox": ox, "oy": oy})
        ok = self._page("window.__setDockState && window.__setDockState(" + meta + ")")
        if ok:
            self._meta_sent = sig

    def _save_ball_pos(self, pos: dict) -> None:
        if self._on_ball_pos is None:
            return
        try:
            self._on_ball_pos(pos)
        except Exception as exc:  # noqa: BLE001
            log.warning("保存小球位置失败: %s", exc)

    def _cur_bg(self) -> str:
        bg = (self._ui() or {}).get("background", "solid")
        return bg if bg in ("solid", "clear", "blur") else "solid"

    def _ui_pos(self) -> Optional[dict]:
        ui = self._ui() or {}
        return _clean_pos(ui.get("ball_pos"))

    def _begin_leave(self, now: float, force: bool) -> bool:
        """开始「面板 → 小球」过场：先让页面把面板缩回小球位置。

        页面没就绪/脚本失败时返回 False，调用方直接缩窗口（保持旧行为）。
        """
        if self._leave_at:
            if force:
                self._leave_force = True
            return True
        ok = self._page("window.__dockAnim && window.__dockAnim('out')")
        if not ok:
            return False
        self._leave_at = now + COLLAPSE_ANIM_SEC
        self._leave_force = bool(force)
        return True

    def _cancel_leave(self) -> None:
        """光标在过场中途回到面板 / 托盘恢复显示 → 撤销收起，面板弹回。"""
        if not self._leave_at:
            return
        self._leave_at = 0.0
        self._leave_force = False
        self._page("window.__dockAnim && window.__dockAnim('cancel')")

    # ---- 拖动线程 ----
    def _ball_press_thread(self) -> None:
        """小球上按下鼠标：没移动=点击（固定展开）；移动=拖动，松手贴边成半圆。"""
        dragging = False
        try:
            hwnd = find_window(self.title)
            if not hwnd:
                return
            scale = get_dpi_scale(hwnd)
            cx0, cy0 = cursor_pos()
            rx, ry, rw, rh = window_rect(hwnd)
            threshold = round(BALL_DRAG_THRESHOLD * scale)
            while True:
                down = left_mouse_down()
                cx, cy = cursor_pos()
                if not dragging:
                    if abs(cx - cx0) >= threshold or abs(cy - cy0) >= threshold:
                        dragging = True
                        self._dragging = True
                        self._page("window.__setBallDrag && window.__setBallDrag(true)")
                    elif not down:
                        break
                    else:
                        time.sleep(0.01)
                        continue
                if dragging:
                    nx, ny = rx + (cx - cx0), ry + (cy - cy0)
                    move_window(hwnd, nx, ny, rw, rh)
                    self._geo = (nx, ny, rw, rh)
                    if not down:
                        break
                    time.sleep(0.012)
            if not dragging:
                # 点击小球 → 固定展开面板（鼠标移开也不收起）
                if self._mode == "ball":
                    self._pinned = True
                    self._hover_since = None
                    self._grace_until = max(self._grace_until, time.monotonic() + EXPAND_GRACE)
                    self._apply(hwnd, panel_rect(scale, self._ui_pos()), "panel", self._cur_bg())
                    self._outside_since = None
                    self._push_meta(scale, self._ui_pos())
                return
            # 拖动结束：贴边吸附（半圆）/ 自由漂浮（完整圆）
            x, y, w, h = window_rect(hwnd)
            l, t, r, b = work_area_px()
            edge, dist = _edge_state(x, y, w, h, l, t, r, b)
            snap = round(BALL_SNAP_DIST * scale)
            now = time.monotonic()
            if dist <= snap:
                if edge in ("left", "right"):
                    bx = (l - w // 2) if edge == "left" else (r - w // 2)
                    by = _clamp(y, t, b - h)
                else:
                    by = (t - h // 2) if edge == "top" else (b - h // 2)
                    bx = _clamp(x, l, r - w)
                pos = {"dock": edge, "x": round((bx - l) / scale, 1), "y": round((by - t) / scale, 1)}
            else:
                bx = _clamp(x, l, r - w)
                by = _clamp(y, t, b - h)
                pos = {"dock": "", "x": round((bx - l) / scale, 1), "y": round((by - t) / scale, 1)}
            self._save_ball_pos(pos)
            self._pinned = False
            self._suppress_until = now + COLLAPSE_COOLDOWN
            self._apply(hwnd, collapsed_rect(scale, pos), "ball", self._cur_bg())
        except Exception:  # noqa: BLE001
            log.exception("小球拖拽处理异常")
        finally:
            self._dragging = False
            self._press_active = False
            self._hover_since = None
            self._outside_since = None
            self._page("window.__setBallDrag && window.__setBallDrag(false)")

    def _panel_drag_thread(self) -> None:
        """拖动面板顶栏：跟随光标；松手时面板边贴到屏幕边 → 缩成该边的半圆。"""
        try:
            hwnd = find_window(self.title)
            if not hwnd:
                return
            scale = get_dpi_scale(hwnd)
            cx0, cy0 = cursor_pos()
            rx, ry, rw, rh = window_rect(hwnd)
            threshold = round(PANEL_DRAG_THRESHOLD * scale)
            moved = False
            while left_mouse_down():
                cx, cy = cursor_pos()
                if not moved and (abs(cx - cx0) >= threshold or abs(cy - cy0) >= threshold):
                    moved = True
                if moved:
                    nx, ny = rx + (cx - cx0), ry + (cy - cy0)
                    move_window(hwnd, nx, ny, rw, rh)
                    self._geo = (nx, ny, rw, rh)
                time.sleep(0.012)
            cx, cy = cursor_pos()
            if not moved:
                return  # 只是点了一下顶栏（没移动）→ 不触发贴边停靠
            x, y, w, h = window_rect(hwnd)
            l, t, r, b = work_area_px()
            edge, dist = _edge_state(x, y, w, h, l, t, r, b)
            snap = round(PANEL_DRAG_SNAP * scale)
            now = time.monotonic()
            log.info("面板拖动结束：rect=%s edge=%s dist=%.1f snap=%d", (x, y, w, h), edge, dist, snap)
            if dist <= snap:
                # 贴边 → 面板收成该边的半圆小球；沿边位置跟光标走
                pos = self._dock_pos_for_edge(edge, cx, cy, scale)
                log.info("面板贴边停靠 → %s pos=%s", edge, pos)
                self._save_ball_pos(pos)
                self._pinned = False
                self._suppress_until = now + COLLAPSE_COOLDOWN
                self._apply(hwnd, collapsed_rect(scale, pos), "ball", self._cur_bg())
            else:
                # 没贴边 → 弹回离小球最近的角落
                self._apply(hwnd, panel_rect(scale, self._ui_pos()), "panel", self._cur_bg())
        except Exception:  # noqa: BLE001
            log.exception("面板拖拽处理异常")
        finally:
            self._panel_drag = False
            self._hover_since = None
            self._outside_since = None

    def _dock_pos_for_edge(self, edge: str, cx: int, cy: int, scale: float) -> dict:
        """把屏幕边上的鼠标位置换算成贴边半圆小球的逻辑坐标。"""
        l, t, r, b = work_area_px()
        s = collapsed_size(scale)
        if edge in ("left", "right"):
            bx = (l - s // 2) if edge == "left" else (r - s // 2)
            by = _clamp(cy - s // 2, t, b - s)
        else:
            by = (t - s // 2) if edge == "top" else (b - s // 2)
            bx = _clamp(cx - s // 2, l, r - s)
        return {"dock": edge, "x": round((bx - l) / scale, 1), "y": round((by - t) / scale, 1)}

    # ---- 主循环 ----
    def run(self) -> None:
        while not self._stop.wait(POLL_SEC):
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                now = time.monotonic()
                if now - self._err_at > 5.0:
                    self._err_at = now
                    log.exception("dock 巡检异常: %s", exc)

    def _tick(self) -> None:
        if user32 is None:
            return
        hwnd = find_window(self.title)
        if not hwnd:
            return
        ui = self._ui() or {}
        dock_on = bool(ui.get("dock_ball", True))
        bg = ui.get("background", "solid")
        if bg not in ("solid", "clear", "blur"):
            bg = "solid"
        pos = _clean_pos(ui.get("ball_pos"))
        if self._tool != dock_on:
            set_tool_window(hwnd, dock_on)
            self._tool = dock_on
        if bool(ui.get("always_on_top", True)):
            ensure_topmost(hwnd)     # 只在开启置顶时兜底，悬浮球模式不再强制置顶
        scale = get_dpi_scale(hwnd)
        now = time.monotonic()
        self._push_meta(scale, pos)

        # 正在拖动/按压：由拖动线程移动窗口，这里不做形态切换
        if self._press_active or self._dragging or self._panel_drag:
            return

        # 1) 普通悬浮窗模式：固定面板
        if not dock_on:
            self._dock_prev = False
            self._pinned = False
            self._hover_since = None
            if self._leave_at:
                self._leave_at = 0.0
                self._leave_force = False
                self._page("window.__dockAnim && window.__dockAnim('clear')")
            self._apply(hwnd, panel_rect(scale, pos), "panel", bg)
            self._outside_since = None
            self._wake = False
            return

        # 2) 托盘恢复：强制展开一次
        if self._wake:
            self._wake = False
            self._force_collapse = False
            self._hover_since = None
            if self._leave_at:
                self._leave_at = 0.0
                self._leave_force = False
                self._page("window.__dockAnim && window.__dockAnim('cancel')")
            self._apply(hwnd, panel_rect(scale, pos), "panel", bg)
            self._outside_since = None
            return

        # 3) 刚开启悬浮球（或启动时）：先放到收起位置
        if not self._dock_prev:
            self._dock_prev = True
            self._leave_at = 0.0
            self._leave_force = False
            self._pinned = False
            self._hover_since = None
            self._outside_since = None
            self._suppress_until = now + 0.35
            self._apply(hwnd, collapsed_rect(scale, pos), "ball", bg)
            return

        if is_minimized(hwnd) or not is_window_visible(hwnd):
            return
        cx, cy = cursor_pos()
        pad = round(HOVER_PAD * scale)
        brect = collapsed_rect(scale, pos)

        # 4) 收起态：光标靠近停留 → 展开；按下 → 点击/拖动判定
        if self._mode == "ball":
            if self._geo != brect:
                self._apply(hwnd, brect, "ball", bg)
                return
            if now >= self._suppress_until and _in_rect(cx, cy, brect, pad):
                if left_mouse_down():
                    self._hover_since = None
                    if self.begin_ball_press():
                        return
                if self._hover_since is None:
                    self._hover_since = now
                if now - self._hover_since >= HOVER_OPEN_DELAY:
                    self._hover_since = None
                    self._pinned = False
                    self._apply(hwnd, panel_rect(scale, pos), "panel", bg)
                    self._outside_since = None
                    # 入场动画期间光标可能还停在收起形态上（在面板窗口外）：给一小段宽限
                    self._grace_until = max(self._grace_until, now + EXPAND_GRACE)
                    self._push_meta(scale, pos)
            else:
                self._hover_since = None
            return

        # 5) 面板态：正在播收起过场 → 到点再缩回收起形态（光标回来/按在收起形态上/有弹层则撤销）
        if self._leave_at:
            if not self._leave_force:
                if (_in_rect(cx, cy, panel_rect(scale, pos), 0)
                        or _in_rect(cx, cy, brect, pad) or self._hold or self._pinned):
                    self._cancel_leave()
                    self._outside_since = None
                    return
            if now < self._leave_at:
                return
            self._leave_at = 0.0
            self._leave_force = False
            self._outside_since = None
            self._suppress_until = now + COLLAPSE_COOLDOWN
            self._apply(hwnd, brect, "ball", bg)
            self._push_meta(scale, pos)
            return

        # 6) 面板态：判断是否该收起
        # 兜底：鼠标在面板上按下（WebView2 激活窗口的第一下可能吞掉 pointerdown）——
        # 顶栏区域 → 开始拖动；内容区域 → 固定展开（不再随鼠标移开收起）
        if left_mouse_down():
            prect = panel_rect(scale, pos)
            if _in_rect(cx, cy, prect, 0):
                if cy <= prect[1] + round(PANEL_HEADER_H * scale):
                    if not self._panel_drag:
                        self.begin_panel_drag()
                    return
                if not self._pinned:
                    self.pin_current()
                return
        if self._force_collapse:
            self._force_collapse = False
            self._pinned = False
            self._outside_since = None
            self._suppress_until = now + COLLAPSE_COOLDOWN
            if not self._begin_leave(now, force=True):
                self._apply(hwnd, brect, "ball", bg)
                self._push_meta(scale, pos)
            return
        # 「鼠标停在收起形态上」也算保持：光标在收起形态区域（含加热区）时不收起
        inside = (_in_rect(cx, cy, panel_rect(scale, pos), 0)
                  or _in_rect(cx, cy, brect, pad))
        if inside or self._hold or self._pinned or left_mouse_down() or now < self._grace_until:
            self._outside_since = None
            return
        if self._outside_since is None:
            self._outside_since = now
            return
        if now - self._outside_since >= LEAVE_DELAY:
            self._outside_since = None
            if self._begin_leave(now, force=False):
                return
            self._suppress_until = now + COLLAPSE_COOLDOWN
            self._apply(hwnd, brect, "ball", bg)
            self._push_meta(scale, pos)

    def _apply(self, hwnd: int, rect: tuple[int, int, int, int], mode: str, bg: str) -> None:
        rect = tuple(int(round(v)) for v in rect)
        if self._geo != rect:
            if window_rect(hwnd) != rect:
                self._resize_transparent(hwnd, rect)
            self._geo = rect
        if self._mode != mode:
            label = "小球" if mode == "ball" else "面板"
            log.info("窗口形态 → %s %dx%d @%d,%d", label, rect[2], rect[3], rect[0], rect[1])
            self._mode = mode
        style = (mode, bg)
        if style != self._style:
            # 收起态不用系统模糊（否则透明角/透明边会露出方形模糊底）
            apply_backdrop(hwnd, "off" if mode == "ball" else bg)
            self._style = style

    @staticmethod
    def _resize_transparent(hwnd: int, rect: tuple[int, int, int, int]) -> None:
        """透明窗口专用改尺寸：隐藏 → SetWindowPos → 不激活显示。

        直接 SetWindowPos 改尺寸会让 WebView2 丢掉透明底（透明区域变白），走一遍
        Hide/Show 才能保住透明。窗口本来不可见时不打扰（保持隐藏）。
        """
        visible = is_window_visible(hwnd)
        if visible:
            show_window(hwnd, SW_HIDE)
        set_window_rect(hwnd, rect)
        if visible:
            show_window(hwnd, SW_SHOWNOACTIVATE)
