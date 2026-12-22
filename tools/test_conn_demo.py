"""集成测试（进程内）：蓝牙断线 / 重连 / 认证失败 的托盘通知。

跑在演示模式（DeviceManager(demo=True)），不碰真实蓝牙。
运行：
  .venv\\Scripts\\python.exe tools/test_conn_demo.py
"""
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.manager import DeviceManager  # noqa: E402


notes: list[tuple[float, str, str]] = []
home = Path(tempfile.mkdtemp(prefix="cuktech-conn-"))
mgr = DeviceManager(home=home, demo=True)
mgr.set_notifier(lambda title, msg: notes.append((time.monotonic(), title, msg)))
mgr.start()


def wait_phase(pred, timeout=8.0):
    t0 = time.monotonic()
    d = None
    while time.monotonic() - t0 < timeout:
        d = mgr.snapshot("demo10u")
        if pred(d["phase"]):
            return d
        time.sleep(0.1)
    raise AssertionError(f"等待 phase 超时，当前 {d['phase'] if d else '?'}")


def wait_title(title, timeout=4.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if any(t == title for _, t, _ in notes):
            return True
        time.sleep(0.1)
    return False


try:
    d = wait_phase(lambda p: p == "ready")
    assert d["connected"] is True and d["id"] == "demo10u"
    time.sleep(1.0)
    assert notes == [], f"首次启动不应发连接通知：{notes}"
    print("1) 首次连接成功不发通知 OK")

    # 模拟蓝牙掉线（DemoSession.request_reconnect → 1.2s 的 reconnecting）
    sess = mgr.sessions["demo10u"]
    sess.request_reconnect()
    wait_phase(lambda p: p == "reconnecting")
    assert wait_title("过压防护离线"), f"掉线未通知：{notes}"
    titles = [t for _, t, _ in notes]
    assert titles == ["过压防护离线"], titles
    assert "正在自动重连" in notes[0][2] and "自动断电保护已暂停" in notes[0][2], notes
    assert "demo10u" not in notes[0][2], notes

    # 恢复
    d = wait_phase(lambda p: p == "ready", timeout=8.0)
    assert wait_title("过压防护已恢复"), f"恢复未通知：{notes}"
    titles = [t for _, t, _ in notes]
    assert titles == ["过压防护离线", "过压防护已恢复"], titles
    assert "已恢复" in notes[1][2] and "自动断电保护已生效" in notes[1][2], notes
    c = d["conn"]
    t0 = time.monotonic()
    while time.monotonic() - t0 < 3.0 and not (c["drops"] == 1 and c["reconnects"] == 1 and c["down"] is False):
        time.sleep(0.1)   # 等待巡检线程完成 ready 边沿统计（每 0.2s 一轮）
        c = mgr.snapshot("demo10u")["conn"]
    assert c["drops"] == 1 and c["reconnects"] == 1 and c["down"] is False, c
    assert c["ever_ready"] is True and c["last_drop_ts"] and c["last_ready_ts"] >= c["last_drop_ts"], c
    print("2) 开着防护掉线 → 过压防护离线通知；恢复 → 过压防护已恢复通知 OK：", titles)
    print("   连接统计:", {k: c[k] for k in ("drops", "reconnects", "last_drop_ts", "last_ready_ts", "last_detail")})

    # 主动断开：不通知；再次连接成功也不应误报「已重新连接」
    before = len(notes)
    mgr.disconnect("demo10u")
    time.sleep(1.8)
    assert len(notes) == before, f"主动断开误发通知：{notes[before:]}"
    assert mgr.snapshot("demo10u")["phase"] == "paused"
    c = mgr.snapshot("demo10u")["conn"]
    assert c["drops"] == 1 and c["reconnects"] == 1 and c["down"] is False, c
    mgr.connect("demo10u")
    wait_phase(lambda p: p == "ready", timeout=8.0)
    time.sleep(0.6)
    assert len(notes) == before, f"主动重连误发通知：{notes[before:]}"
    c = mgr.snapshot("demo10u")["conn"]
    assert c["drops"] == 1 and c["reconnects"] == 1, f"主动连接不应累计断线/恢复：{c}"
    print("3) 用户主动断开 / 连接成功不误发通知，也不误计断线 OK")

    # 认证失败（token 失效）边沿：直接驱动状态机（无法在演示里造真认证失败）
    notes.clear()
    mgr2 = DeviceManager(home=home, demo=True)
    mgr2.set_notifier(lambda title, msg: notes.append((time.monotonic(), title, msg)))
    for phase, detail in (("connecting", ""), ("authenticating", ""), ("ready", ""),
                          ("reconnecting", "认证失败"), ("auth_failed", "token 可能已失效"),
                          ("ready", "")):
        mgr2._track_connection("demo10u", phase, detail)
    titles = [t for _, t, _ in notes]
    assert titles == ["过压防护离线", "过压防护离线", "过压防护已恢复"], titles
    assert "认证失败" in notes[1][2] and "自动断电保护不可用" in notes[1][2], notes
    c = mgr2._conn_view("demo10u")
    assert c["drops"] == 1 and c["auth_failures"] == 1 and c["reconnects"] == 1, c
    print("4) 认证失败单独通知一次（不重复刷断线） OK：", titles)

    # 4b) 关掉过压防护后：通知标题回到通用的「连接断开 / 已重新连接」
    mgr2.update_guard("demo10u", {"enabled": False})
    notes.clear()
    for phase, detail in (("reconnecting", "模拟掉线"), ("ready", "")):
        mgr2._track_connection("demo10u", phase, detail)
    titles = [t for _, t, _ in notes]
    assert titles == ["连接断开", "已重新连接"], titles
    print("4b) 防护关闭时沿用通用连接通知 OK：", titles)

    # 5) 连接统计持久化（data/conn.json）：非演示 manager 写盘 → 新 manager 读回
    import json
    home2 = Path(tempfile.mkdtemp(prefix="cuktech-conn-p-"))
    try:
        m1 = DeviceManager(home=home2, demo=False)
        notes2: list[tuple[float, str, str]] = []
        m1.set_notifier(lambda title, msg: notes2.append((time.monotonic(), title, msg)))
        for ph, dt in (("ready", ""), ("reconnecting", "模拟掉线"), ("ready", "")):
            m1._track_connection("devX", ph, dt)
        titles = [t for _, t, _ in notes2]
        assert titles == ["连接断开", "已重新连接"], titles
        f = home2 / "data" / "conn.json"
        assert f.exists(), "conn.json 未写入"
        raw = json.loads(f.read_text(encoding="utf-8"))["devices"]["devX"]
        assert raw["drops"] == 1 and raw["reconnects"] == 1 and raw["ever_ready"] is True, raw
        m2 = DeviceManager(home=home2, demo=False)
        notes3: list[tuple[float, str, str]] = []
        m2.set_notifier(lambda title, msg: notes3.append((time.monotonic(), title, msg)))
        c2 = m2._conn_view("devX")
        assert c2["drops"] == 1 and c2["reconnects"] == 1 and c2["ever_ready"] is True, c2
        m2._track_connection("devX", "reconnecting", "重启后掉线")
        titles3 = [t for _, t, _ in notes3]
        assert titles3 == ["连接断开"], titles3
        c2 = m2._conn_view("devX")
        assert c2["drops"] == 2, c2
        print("5) 连接统计持久化 + 重启后仍提示断线 OK：", titles3)
    finally:
        shutil.rmtree(home2, ignore_errors=True)
finally:
    try:
        mgr.shutdown()
    except Exception:  # noqa: BLE001
        pass
    shutil.rmtree(home, ignore_errors=True)

print("ALL CONN NOTIFY TESTS PASSED")
