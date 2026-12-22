"""集成测试（进程内）：充满自动停托盘/面板通知文案（v0.8.0 起不再带设备类型推测）。

跑在演示模式（DeviceManager(demo=True)），不碰真实蓝牙。
运行：
  .venv\\Scripts\\python.exe tools/test_autostop_notify.py
"""
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.manager import DeviceManager  # noqa: E402


notes: list[tuple[float, str, str]] = []
home = Path(tempfile.mkdtemp(prefix="cuktech-as-"))
mgr = DeviceManager(home=home, demo=True)
mgr.set_notifier(lambda title, msg: notes.append((time.monotonic(), title, msg)))
mgr.start()


def wait_ready(timeout=8.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        d = mgr.snapshot("demo10u")
        if d["phase"] == "ready":
            return d
        time.sleep(0.1)
    raise AssertionError("demo 会话未 ready")


def wait_note(title, timeout=8.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        for _, t, m in notes:
            if t == title:
                return m
        time.sleep(0.1)
    raise AssertionError(f"未收到通知 {title!r}：{notes}")


try:
    wait_ready()
    time.sleep(2.5)  # 让 C1 的 PD 20V/2.6A 画像采到峰值
    mgr.update_auto_stop("demo10u", {"enabled": True, "minutes": 0.05, "ports": ["c1"]})
    time.sleep(0.5)
    mgr.simulate_guard("demo10u", "c1", 20.0, 0.0, 10.0)
    msg = wait_note("充满自动停")
    assert msg.startswith("C1 口已充满（"), msg
    assert "已自动断电" in msg and "持续" in msg, msg
    assert "推测" not in msg and "device" not in msg.lower(), msg
    d = mgr.snapshot("demo10u")
    ev = d["auto_stop"]["events"][0]
    assert ev["port"] == "c1" and ev["ok"] is True, ev
    assert "device" not in ev, ev
    assert d["ports"]["c1"]["enabled"] is False, d["ports"]["c1"]
    print("1) 满电通知文案不再带设备推测 OK：", msg)
finally:
    try:
        mgr.shutdown()
    except Exception:  # noqa: BLE001
        pass
    shutil.rmtree(home, ignore_errors=True)

print("ALL AUTOSTOP NOTIFY TESTS PASSED")
