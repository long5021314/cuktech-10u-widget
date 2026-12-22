"""进程内测试：过压防护触发记录落盘 / 重启恢复 / 心跳离线时段（guard_gap）。

不碰真实蓝牙：
  1) GuardLog 单元（追加、读取、BOM、快照、计数、跨实例读取）
  2) GuardMonitor restore + seq 续编
  3) 演示 DeviceManager 触发 → CSV 落盘 → 重启恢复 → 再触发 seq 连续
  4) 心跳文件 → guard_gap / guard_armed（含关闭防护不算离线）

运行：
  .venv\\Scripts\\python.exe tools/test_guard_persist.py
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import backend.guard as guard_mod  # noqa: E402
from backend.guard import GuardLog, GuardMonitor, csv_safe  # noqa: E402
from backend.manager import DeviceManager  # noqa: E402

# ---------------------------------------------------------------- 1) GuardLog 单元
tmp = Path(tempfile.mkdtemp(prefix="cuktech-glog-"))
try:
    log = GuardLog(tmp / "data" / "guard-events.csv")
    assert log.count("devA") == 0 and log.read_all() == []
    snap = {
        "firmware": "2.1.2_0073", "guard": {"hold": 1.0}, "ports_mask": 15,
        "ports": {"c1": {"voltage": 20.0, "current": 0.0, "power": 0.0, "protocol": "idle", "enabled": True}},
    }
    ev1 = {"seq": 1, "ts": time.time() - 10, "port": "c1", "voltage": 20.0,
           "current": 0.1, "elapsed": 1.0, "ok": True, "error": ""}
    log.append(ev1, device_id="devA", device="测试头", firmware="2.1.2_0073", snapshot=snap)
    ev2 = {"seq": 2, "ts": time.time(), "port": "c2", "voltage": 15.2,
           "current": 0.1, "elapsed": 1.2, "ok": False, "error": "超时"}
    log.append(ev2, device_id="devA", device="测试头", firmware="2.1.2_0073")
    log.append({**ev1, "seq": 1}, device_id="devB", device="第二台")

    assert log.count("devA") == 2 and log.count("devB") == 1
    raw = (tmp / "data" / "guard-events.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "CSV 应以 UTF-8 BOM 开头（Excel 直接打开不乱码）"
    assert raw.count(b"\xef\xbb\xbf") == 1, "BOM 只应出现在文件开头一次"
    rows = log.read_all()
    assert len(rows) == 3 and rows[0]["snapshot"]["ports"]["c1"]["voltage"] == 20.0
    assert rows[1]["ok"] is False and rows[1]["error"] == "超时"
    recent = log.recent("devA", 5)
    assert [r["seq"] for r in recent] == [2, 1] and recent[0]["ok"] is False
    assert "device_id" not in recent[0] and recent[1]["snapshot"]["firmware"] == "2.1.2_0073"
    # 新实例从文件读回
    log2 = GuardLog(tmp / "data" / "guard-events.csv")
    assert log2.count("devA") == 2 and len(log2.recent("devA")) == 2
    print("1) GuardLog 追加/读取/BOM/快照/计数 OK")

    # 1b) P1-01 回归：裁剪按 CSV 记录而不是物理行（字段含换行也不破坏文件）
    old_limit = guard_mod.MAX_LOG_ROWS
    try:
        guard_mod.MAX_LOG_ROWS = 3
        tlog = GuardLog(tmp / "data" / "trim.csv")
        base = {"ts": time.time() - 100, "voltage": 20.0, "current": 0.1, "elapsed": 1.0, "ok": True, "error": ""}
        tlog.append({**base, "seq": 1, "port": "c1"}, device_id="devM", device="设备一")
        tlog.append({**base, "seq": 2, "port": "c2", "ok": False,
                     "error": "第一行\n第二行,带逗号\n第三行"}, device_id="devM", device="多行\n设备名")
        tlog.append({**base, "seq": 3, "port": "c1"}, device_id="devM", device="设备一")
        tlog.append({**base, "seq": 4, "port": "c2"}, device_id="devM", device="设备一")
        tlog.append({**base, "seq": 5, "port": "c1"}, device_id="devM", device="设备一")  # 超过上限 3 → 触发裁剪
        rows = tlog.read_all()
        assert len(rows) == 3, f"裁剪后应剩 3 条，实际 {len(rows)}"
        assert [r["seq"] for r in rows] == [3, 4, 5], [r["seq"] for r in rows]
        # 保留的 3 条里含多行 error 的那条已被裁掉；再单独造一次「多行字段正好落在保留区」
        home_m = tmp / "data" / "trim2.csv"
        tlog2 = GuardLog(home_m)
        for i in range(1, 5):
            err = "多行错误\n详情 A\n详情 B" if i == 4 else ""
            tlog2.append({**base, "seq": i, "port": "c1", "ok": not err, "error": err},
                         device_id="devM", device="设备\n多行名" if i == 4 else "设备一")
        rows2 = tlog2.read_all()
        assert len(rows2) == 3, f"裁剪后应剩 3 条，实际 {len(rows2)}"
        assert rows2[-1]["seq"] == 4 and rows2[-1]["error"] == "多行错误\n详情 A\n详情 B", rows2[-1]
        assert rows2[-1]["device"] == "设备\n多行名", rows2[-1]
        assert tlog2.count("devM") == 3, tlog2.count("devM")
        raw2 = home_m.read_bytes()
        assert raw2.startswith(b"\xef\xbb\xbf") and raw2.count(b"\xef\xbb\xbf") == 1, "裁剪后 BOM 应只有文件头一个"
        assert len(tlog2.recent("devM", 10)) == 3
    finally:
        guard_mod.MAX_LOG_ROWS = old_limit
    print("1b) CSV 裁剪兼容多行字段（P1-01 回归）OK")

    # 1c) P2-03：CSV 公式注入字段前置单引号中和
    flog = GuardLog(tmp / "data" / "formula.csv")
    flog.append({**ev1, "seq": 1, "port": "c1", "error": "@SUM(1+1)"},
                device_id="devF", device='=HYPERLINK("http://example.com")', firmware="+1+1")
    frows = flog.read_all()
    assert frows[0]["device"].startswith("'=HYPERLINK"), frows[0]["device"]
    assert frows[0]["error"] == "'@SUM(1+1)", frows[0]["error"]
    assert frows[0]["firmware"] == "'+1+1", frows[0]["firmware"]
    raw_f = (tmp / "data" / "formula.csv").read_text(encoding="utf-8-sig")
    assert "\"'=HYPERLINK(" in raw_f and "'@SUM(1+1)" in raw_f and "'+1+1" in raw_f, raw_f
    # v0.8.4：前导空白/制表符/全角空格绕过（检查第一个非空白字符），普通文本原样保留
    for bad in ("=1+1", " =1+1", "  =1+1", "\t=1+1", " \t=1+1", "\u3000=1+1", "+1+1",
                "@SUM(1+1)", "-1+1", "\n=1+1", "\r=1+1"):
        out = csv_safe(bad)
        assert out == "'" + bad, f"csv_safe({bad!r}) -> {out!r}"
    for ok in ("正常文本", "  正常文本", "warn: 20V", "device-1", "", "  hello"):
        assert csv_safe(ok) == ok, f"csv_safe({ok!r}) -> {csv_safe(ok)!r}"
    flog.append({**ev1, "seq": 2, "port": "c1", "error": " =1+1"},
                device_id="devF", device="   =HYPERLINK(\"x\")", firmware="2.1.2_0079")
    frows2 = flog.read_all()
    assert frows2[-1]["device"].startswith("'   =HYPERLINK"), frows2[-1]["device"]
    assert frows2[-1]["error"] == "' =1+1", frows2[-1]["error"]
    assert frows2[-1]["firmware"] == "2.1.2_0079", frows2[-1]["firmware"]
    print("1c) CSV 公式注入防护（P2-03 + v0.8.4 前导空白）OK")

    # 1d) P2-02：写盘顺序与 seq 不一致时，recent 按 (ts, seq) 排序
    olog = GuardLog(tmp / "data" / "order.csv")
    now_o = time.time()
    olog.append({**ev1, "seq": 2, "ts": now_o, "port": "c2"}, device_id="devO")      # seq=2 先写
    olog.append({**ev1, "seq": 1, "ts": now_o - 5, "port": "c1"}, device_id="devO")  # seq=1 后写
    orecent = olog.recent("devO", 10)
    assert [r["seq"] for r in orecent] == [2, 1], [r["seq"] for r in orecent]
    assert [r["seq"] for r in olog.recent("devO", 1)] == [2], olog.recent("devO", 1)
    print("1d) 落盘顺序乱序时查询仍按 ts/seq 正确排序（P2-02）OK")

    # ---------------------------------------------------------------- 2) GuardMonitor restore
    mon = GuardMonitor()
    mon.restore("devA", recent, trips=1, seq=2)
    v = mon.view("devA", {"enabled": True}, "ready")
    assert v["trips"] == 1 and v["seq"] == 2 and v["events"][0]["port"] == "c2", v
    ev3 = mon.finish_trip("devA", "c1", True, "", 20.0, 0.1, 1.0, snapshot=snap)
    assert ev3["seq"] == 3 and ev3["snapshot"]["firmware"] == "2.1.2_0073"
    print("2) GuardMonitor restore + seq 续编 OK")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ---------------------------------------------------------------- 3) 演示 manager 全链路
home = Path(tempfile.mkdtemp(prefix="cuktech-gpersist-"))


def wait_ready(mgr_, dev_id="demo10u", timeout=8.0):
    t0 = time.monotonic()
    d = mgr_.snapshot(dev_id)
    while time.monotonic() - t0 < timeout:
        d = mgr_.snapshot(dev_id)
        if d["phase"] == "ready":
            return d
        time.sleep(0.1)
    raise AssertionError(f"等待 ready 超时：{d['phase']}")


def wait_trips(mgr_, n, dev_id="demo10u", timeout=10.0):
    t0 = time.monotonic()
    d = mgr_.snapshot(dev_id)
    while time.monotonic() - t0 < timeout:
        d = mgr_.snapshot(dev_id)
        if d["guard"]["trips"] >= n:
            return d
        time.sleep(0.2)
    raise AssertionError(f"等待 trips>={n} 超时：{d['guard']}")


mgr = DeviceManager(home=home, demo=True)
try:
    mgr.start()
    wait_ready(mgr)
    mgr.simulate_guard("demo10u", "c2", 20, 0.1, 8)
    dev = wait_trips(mgr, 1)
    g = dev["guard"]
    assert g["trips"] == 1 and g["seq"] == 1, g
    assert g["log_total"] == 1 and g["log_file"].endswith("guard-events.csv"), g
    csv_path = Path(g["log_file"])
    assert csv_path.exists() and csv_path.parent.name == "data", csv_path
    runs = mgr.guard_log("demo10u", 5)
    assert len(runs) == 1 and runs[0]["ok"] is True and runs[0]["port"] == "c2", runs
    assert runs[0]["snapshot"]["firmware"] == "2.1.2_0073-demo", runs[0]["snapshot"]
    assert runs[0]["snapshot"]["ports"]["c2"]["voltage"] == 20.0, runs[0]["snapshot"]
    assert runs[0]["snapshot"]["ports"]["c2"]["enabled"] is True, runs[0]["snapshot"]
    assert runs[0]["snapshot"]["guard"]["hold"] == 1.0, runs[0]["snapshot"]
    mgr.shutdown()

    # 重启（同一 home）：历史 / 累计次数 / seq 恢复
    mgr2 = DeviceManager(home=home, demo=True)
    d2 = mgr2.snapshot("demo10u")
    g2 = d2["guard"]
    assert g2["trips"] == 1 and g2["seq"] == 1 and g2["log_total"] == 1, g2
    assert g2["events"] and g2["events"][0]["port"] == "c2" and g2["events"][0]["ok"] is True, g2["events"]
    assert g2["events"][0]["snapshot"]["firmware"] == "2.1.2_0073-demo", g2["events"][0]
    mgr2.start()
    wait_ready(mgr2)
    mgr2.simulate_guard("demo10u", "c2", 20, 0.1, 8)
    d3 = wait_trips(mgr2, 2)
    assert d3["guard"]["seq"] == 2 and d3["guard"]["trips"] == 2 and d3["guard"]["log_total"] == 2, d3["guard"]
    rows = mgr2.guard_log("demo10u", 10)
    assert [r["seq"] for r in rows] == [2, 1], [r["seq"] for r in rows]
    mgr2.shutdown()
    print("3) 演示 manager 触发 → 落盘 → 重启恢复（历史/计数/seq/快照）→ 再触发 seq=2 OK")
finally:
    try:
        mgr.shutdown()
    except Exception:  # noqa: BLE001
        pass
    shutil.rmtree(home, ignore_errors=True)

# ---------------------------------------------------------------- 4) 心跳离线时段
home2 = Path(tempfile.mkdtemp(prefix="cuktech-gap-"))
try:
    cfg = {
        "version": 1, "ui": {},
        "devices": [{
            "id": "devtest", "name": "测试头", "model": "njcuk.fitting.ad1204",
            "mac": "AA:BB:CC:DD:EE:FF", "token": "0" * 24, "ble_key": "0" * 32, "did": "blt.3.test",
        }],
    }
    (home2 / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    hb = home2 / "data" / "guard-heartbeat.json"
    hb.parent.mkdir(parents=True, exist_ok=True)

    # 没有心跳文件 → 首次运行不算离线
    m0 = DeviceManager(home=home2, demo=False)
    assert m0.guard_gap() is None and m0.guard_armed() is True
    # 新鲜心跳 → 无 gap
    hb.write_text(json.dumps({"ts": time.time() - 5}), encoding="utf-8")
    m = DeviceManager(home=home2, demo=False)
    assert m.guard_gap() is None and m.guard_armed() is True
    # 陈旧心跳（1 小时前）→ gap ≈ 3600，且出现在 overview
    hb.write_text(json.dumps({"ts": time.time() - 3600}), encoding="utf-8")
    m2 = DeviceManager(home=home2, demo=False)
    gap = m2.guard_gap()
    assert gap and 3590 <= gap["seconds"] <= 3610 and gap["from_ts"] < gap["to_ts"], gap
    st = m2.overview()
    assert st["guard_gap"] == gap, st.get("guard_gap")
    # 4b) P2-01：运行中循环停摆（电脑休眠/系统挂起）→ 记运行期离线时段并托盘提醒
    hb.write_text(json.dumps({"ts": time.time() - 5}), encoding="utf-8")
    m4 = DeviceManager(home=home2, demo=False)
    notes4: list[tuple[str, str]] = []
    m4.set_notifier(lambda t, msg: notes4.append((t, msg)))
    assert m4.guard_gap() is None
    now4 = time.time()
    m4._handle_loop_gap(now4 - 3600, now4)
    gap4 = m4.guard_gap()
    assert gap4 and gap4.get("during") == "runtime" and 3590 <= gap4["seconds"] <= 3610, gap4
    assert notes4 and notes4[0][0] == "过压防护离线提醒" and "看门狗巡检中断" in notes4[0][1], notes4
    assert "1.0 小时" in notes4[0][1], notes4[0][1]
    # 短于阈值（< 90s）的间隔不算离线
    m5 = DeviceManager(home=home2, demo=False)
    m5._handle_loop_gap(now4 - 30, now4)
    assert m5.guard_gap() is None
    # v0.8.4：demo 模式 / 过压防护全关时，即使长时间中断也不误报离线
    dm = DeviceManager(home=home2, demo=True)
    dnotes: list[tuple[str, str]] = []
    dm.set_notifier(lambda t, msg: dnotes.append((t, msg)))
    dm._handle_loop_gap(now4 - 3600, now4)
    assert dm.guard_gap() is None and dnotes == [], (dm.guard_gap(), dnotes)
    cfg_off = json.loads((home2 / "config.json").read_text(encoding="utf-8"))
    cfg_off["devices"][0]["guard"] = {"enabled": False}
    (home2 / "config.json").write_text(json.dumps(cfg_off, ensure_ascii=False), encoding="utf-8")
    hb.write_text(json.dumps({"ts": time.time() - 5}), encoding="utf-8")
    m6 = DeviceManager(home=home2, demo=False)
    onotes: list[tuple[str, str]] = []
    m6.set_notifier(lambda t, msg: onotes.append((t, msg)))
    m6._handle_loop_gap(now4 - 3600, now4)
    assert m6.guard_gap() is None and onotes == [], (m6.guard_gap(), onotes)
    # 恢复配置
    cfg_off["devices"][0]["guard"] = {"enabled": True}
    (home2 / "config.json").write_text(json.dumps(cfg_off, ensure_ascii=False), encoding="utf-8")
    print("4b) 运行期巡检中断（休眠/挂起）→ guard_gap.during=runtime + 托盘提醒；demo/防护全关不误报 OK")

    # 关闭防护 → 不算离线
    cfg["devices"][0]["guard"] = {"enabled": False}
    (home2 / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    m3 = DeviceManager(home=home2, demo=False)
    assert m3.guard_armed() is False and m3.guard_gap() is None
    # 演示模式：guard_armed 恒为 False（不弹退出确认/不报离线）
    assert DeviceManager(home=home2, demo=True).guard_armed() is False
    print("4) 心跳离线时段（guard_gap）与 guard_armed 判断 OK")
finally:
    shutil.rmtree(home2, ignore_errors=True)

print("ALL GUARD PERSIST TESTS PASSED")
