"""真窗口过场动画验证：起一个演示实例，移动鼠标触发 小球→面板→小球，逐帧截图。

用法：.venv\\Scripts\\python.exe tools/test_dock_anim.py
产物：data/_anim_frames/*.png 逐帧原图 + data/anim_filmstrip_full.png（关键帧拼图）
注意：会短暂移动你的鼠标指针（约 4 秒），结束后复位到 (300, 300)。
所有时间戳用 time.time()，可直接和 data/_test_anim/app.log 的时间对齐。
"""
from __future__ import annotations

import ctypes
import datetime
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:  # noqa: BLE001
    pass

from PIL import Image, ImageChops, ImageDraw, ImageGrab

ROOT = Path(__file__).resolve().parent.parent
HOME = ROOT / "data" / "_test_anim"
FRAMES = ROOT / "data" / "_anim_frames"
TITLE = "酷态科 10U 悬浮窗"
PORT = 8791

user32 = ctypes.windll.user32


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def find_window(title: str) -> int:
    return int(user32.FindWindowW(None, title) or 0)


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = RECT()
    user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def work_area() -> tuple[int, int, int, int]:
    r = RECT()
    user32.SystemParametersInfoW(48, 0, ctypes.byref(r), 0)
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def main() -> int:
    if HOME.exists():
        shutil.rmtree(HOME, ignore_errors=True)
    HOME.mkdir(parents=True, exist_ok=True)
    if FRAMES.exists():
        shutil.rmtree(FRAMES, ignore_errors=True)
    FRAMES.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["CUKTECH_WIDGET_HOME"] = str(HOME)
    logf = open(HOME / "console.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "Scripts" / "python.exe"), str(ROOT / "app.py"), "--demo", "--port", str(PORT)],
        cwd=str(ROOT), env=env, stdout=logf, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        hwnd = 0
        for _ in range(80):
            time.sleep(0.25)
            hwnd = find_window(TITLE)
            if hwnd:
                break
        if not hwnd:
            print("FAIL: window not found")
            return 1
        time.sleep(5.5)  # 等页面加载 + 首次收成小球 + 冷却结束

        l, t, r, b = work_area()
        rx0, ry0 = max(l, r - 680), max(t, b - 930)
        rw, rh = r - rx0, b - ry0
        bx0, by0, bx1, by1 = window_rect(hwnd)
        bw, bh = bx1 - bx0, by1 - by0
        hover = (bx0 + max(4, bw // 4), by0 + bh // 2)
        print(f"window rect={window_rect(hwnd)} hover={hover} region=({rx0},{ry0},{rw}x{rh})")

        user32.SetCursorPos(200, 200)
        time.sleep(1.2)

        frames: list[tuple[float, Image.Image]] = []
        stop = threading.Event()

        def grabber():
            while not stop.is_set():
                t_cap = time.time()
                img = ImageGrab.grab(bbox=(rx0, ry0, rx0 + rw, ry0 + rh), all_screens=True).convert("RGB")
                frames.append((t_cap, img))
                time.sleep(0.004)

        th = threading.Thread(target=grabber, daemon=True)
        th.start()
        time.sleep(0.4)                     # 静止小球
        t_hover = time.time()
        user32.SetCursorPos(*hover)         # 光标靠近小球 → 展开
        time.sleep(1.05)                    # 入场动画 + 停留
        t_leave = time.time()
        user32.SetCursorPos(200, 200)       # 移开 → 0.65s 后收起（170ms 动画）
        time.sleep(1.6)
        stop.set()
        th.join(timeout=2.0)
        user32.SetCursorPos(300, 300)

        info = []
        prev = frames[0][1]
        for i, (ts, img) in enumerate(frames):
            img.save(FRAMES / f"f_{i:03d}_{ts - t_hover:+.3f}.png")
            d = ImageChops.difference(img, prev).convert("L").point(lambda v: 255 if v > 16 else 0)
            bb = d.getbbox()
            n = d.histogram()[255] if bb else 0
            info.append((i, ts - t_hover, n, bb))
            prev = img

        print(f"frames={len(frames)} span={frames[-1][0] - frames[0][0]:.2f}s")
        print(f"hover rel 0.000 | leave rel {t_leave - t_hover:.2f}s")
        for i, rel, n, bb in info:
            if n > 150:
                print(f"  f{i:03d} rel={rel:+.3f}s changed={n:6d} bbox={bb}")

        def pick(rel_target: float) -> int:
            return min(range(len(frames)), key=lambda j: abs((frames[j][0] - t_hover) - rel_target))

        wants = [0.0, 0.25, 0.35, 0.42, 0.48, 0.55, 0.65, 0.80,
                 t_leave - t_hover + 0.58, t_leave - t_hover + 0.68, t_leave - t_hover + 0.74,
                 t_leave - t_hover + 0.79, t_leave - t_hover + 0.84, t_leave - t_hover + 0.90,
                 t_leave - t_hover + 0.98, t_leave - t_hover + 1.20]
        picks = sorted(set(pick(w) for w in wants))
        cols = 4
        rows = (len(picks) + cols - 1) // cols
        tw, th_ = 340, 465
        sheet = Image.new("RGB", (cols * tw, rows * (th_ + 20)), (18, 18, 22))
        dr = ImageDraw.Draw(sheet)
        for n, idx in enumerate(picks):
            ts, img = frames[idx]
            im = img.resize((tw, th_))
            x = (n % cols) * tw
            y = (n // cols) * (th_ + 20)
            sheet.paste(im, (x, y + 20))
            dr.text((x + 4, y + 4), f"#{idx} rel={ts - t_hover:+.3f}s", fill=(235, 235, 235))
        strip = ROOT / "data" / "anim_filmstrip_full.png"
        sheet.save(strip)
        print("saved", strip, "picks=", picks)

        logp = HOME / "app.log"
        if logp.exists():
            print("--- app.log lines (relative to hover) ---")
            for line in logp.read_text(encoding="utf-8", errors="replace").splitlines():
                if any(k in line for k in ("窗口形态", "page:", "ERROR", "WARN")):
                    try:
                        t_log = datetime.datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S,%f").timestamp()
                        print(f"[{t_log - t_hover:+.3f}] {line}")
                    except Exception:
                        print(line)
        return 0
    finally:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10)
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    raise SystemExit(main())
