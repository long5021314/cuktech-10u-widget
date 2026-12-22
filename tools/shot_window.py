"""开发用：截取悬浮窗真实窗口区域（圆角透明处会露出桌面）。

用法: .venv\\Scripts\\python.exe tools/shot_window.py [输出路径] [--title 标题]
"""
from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

TITLE = "酷态科 10U 悬浮窗"


def main() -> int:
    try:  # 先声明 DPI 感知，保证 GetWindowRect 返回物理像素
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        pass
    out = Path(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else "data/shots/real.png")
    title = TITLE
    if "--title" in sys.argv:
        title = sys.argv[sys.argv.index("--title") + 1]

    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        print("window not found:", title)
        return 1

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.4)
    from PIL import ImageGrab

    out.parent.mkdir(parents=True, exist_ok=True)
    pad = 10
    img = ImageGrab.grab(
        bbox=(r.left - pad, r.top - pad, r.right + pad, r.bottom + pad), all_screens=True)
    img.save(out)
    print("saved", out, img.size, (r.left, r.top, r.right, r.bottom))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
