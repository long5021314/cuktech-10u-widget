"""真机回归测试（加固）：起真实实例 → 逐个验证写操作并还原 → 生成报告。

用法（先确保没有别的悬浮窗实例在跑；脚本会自己启动 app.py 并在结束时关掉）：
  .venv\\Scripts\\python.exe tools/test_real_regression.py

覆盖：
  1. 只读接口 / 状态字段
  2. 非法输入被拒（不碰设备）
  3. 各项设置写入+回读+还原来验证控制链路（息屏时间/语言/USB-A小电流/空闲息屏/方向锁）
  4. 场景模式 4 种（/mode 别名 + /settings 数值）
  5. 端口开关（只碰空闲口：C2/C3/A，不动正在充电的 C1）
  6. 每口倒计时
  7. 过压防护配置修改与还原、非法配置被拒、非演示模式禁止 simulate
  8. 真机触发一次过压防护自动断电（用 C1 当前 5V 充电态 + 临时把阈值调到 5.0V/≤2A/1s，
     验证真实自动切断链路；随后恢复配置并重新打开 C1）
  9. 断开 → 写入返回 409 → 重新连接就绪
 10. 全部还原并与基线逐项比对

安全感：所有写入在 finally 里按基线还原；端口只操作空闲口；C1 仅在防护触发测试中被短暂
切断（约 2~4 秒）后立刻恢复。报告写到 docs/真机回归报告-YYYYMMDD.md 与 data/real_regression.json，
不记录 token/ble_key。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
PID = None  # 设备 id，就绪后填

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

RESULTS: list[dict] = []


def check(name: str, cond: bool, detail: str = "", *, skip: bool = False) -> bool:
    status = "SKIP" if skip else ("PASS" if cond else "FAIL")
    RESULTS.append({"name": name, "status": status, "detail": str(detail)[:600]})
    mark = {"PASS": "[PASS]", "FAIL": "[FAIL]", "SKIP": "[SKIP]"}[status]
    print(f"{mark} {name}" + (f" :: {detail}" if detail else ""), flush=True)
    return cond


def api(method: str, path: str, body=None, expect: int = 200, timeout: float = 40.0):
    r = requests.request(method, BASE + path, json=body, timeout=timeout)
    try:
        data = r.json()
    except ValueError:
        data = {"raw": r.text}
    if expect is not None and r.status_code != expect:
        raise AssertionError(f"{method} {path} -> HTTP {r.status_code} (want {expect}): {data}")
    return r.status_code, data


def state():
    return api("GET", "/api/state")[1]


def dev_state():
    return state()["devices"][0]


_NEED_INT_SETTINGS = ("scene", "screen_timeout", "language", "usb_a_low_current",
                      "idle_screen", "orientation_lock", "ports_mask")


def props_loaded(d: dict) -> bool:
    """ready 之后固件还要异步读全部属性；读到全部关键设置才算真正就绪。"""
    s = d.get("settings") or {}
    ports = d.get("ports") or {}
    return (all(isinstance(s.get(k), int) for k in _NEED_INT_SETTINGS)
            and len(d.get("props") or {}) >= 12
            and all(k in ports for k in ("c1", "c2", "c3", "a")))


def wait_ready(timeout: float = 45.0, full: bool = True) -> dict:
    t0 = time.monotonic()
    last = {}
    while time.monotonic() - t0 < timeout:
        try:
            last = dev_state()
            if last.get("phase") == "ready" and (not full or props_loaded(last)):
                return last
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.3)
    return last


def post(path: str, body=None, expect: int = 200):
    return api("POST", path, body, expect=expect)[1]


def expect_reject(name: str, method: str, path: str, body=None, want_status: int = 400):
    try:
        r = requests.request(method, BASE + path, json=body, timeout=15)
        ok = r.status_code == want_status
        detail = f"HTTP {r.status_code} {r.text[:160]}"
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, str(exc)
    return check(name, ok, detail)


def main() -> int:
    global PID
    # 端口必须空闲（否则不是我们起的实例，可能影响真机）
    try:
        requests.get(BASE + "/api/health", timeout=1.5)
        print("8765 上已有服务在跑，请先退出正在运行的悬浮窗再执行本脚本。")
        return 2
    except Exception:  # noqa: BLE001
        pass

    env = dict(os.environ)
    env.pop("CUKTECH_WIDGET_HOME", None)
    env.pop("CUKTECH_WIDGET_DEMO", None)
    log_path = ROOT / "data" / "_regression_console.log"
    logf = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "Scripts" / "python.exe"), str(ROOT / "app.py"), "--port", str(PORT)],
        cwd=str(ROOT), env=env, stdout=logf, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    t_start = time.time()
    dev_id = None
    base = None
    orig_settings = {}
    orig_mask = None
    orig_guard = {}
    orig_countdowns = {}
    restored_ok = False
    tests_ok = True
    try:
        print("启动真实实例，等待蓝牙连接就绪（最长 50s）…", flush=True)
        dev = wait_ready(50)
        if dev.get("phase") != "ready":
            print("启动失败/蓝牙未就绪:", json.dumps({k: dev.get(k) for k in ("phase", "detail", "name")}, ensure_ascii=False))
            return 3
        dev_id = dev["id"]
        print(f"已就绪: {dev['name']} ({dev_id}) 固件 {dev.get('firmware')} 耗时 {time.time()-t_start:.1f}s", flush=True)

        # ---------- 1. 只读 / 基线 ----------
        hc = api("GET", "/api/help")[1]
        check("GET /api/help 版本", hc.get("version") == "0.4.0", str(hc.get("version")))
        hl = api("GET", "/api/health")[1]
        check("GET /api/health ok & 非演示", hl.get("ok") is True and hl.get("demo") is False, json.dumps(hl, ensure_ascii=False))
        ui = api("GET", "/api/ui")[1]["ui"]
        check("GET /api/ui 字段", all(k in ui for k in ("always_on_top", "auto_start", "background", "dock_ball")), json.dumps(ui, ensure_ascii=False))
        udi = api("GET", f"/api/devices/{dev_id}")[1]["device"]
        check("GET /api/devices/{id} 与 state 一致", udi["phase"] == "ready" and udi["total_power"] == dev["total_power"],
              f"total={udi['total_power']}")
        check("快照字段完整", all(k in dev for k in ("ports", "settings", "guard", "props", "firmware", "model")),
              f"model={dev.get('model')}")
        check("防护看门狗在线 alive=True", dev["guard"].get("alive") is True and dev["guard"].get("active") is True,
              json.dumps({k: dev["guard"].get(k) for k in ("enabled", "ports", "voltage", "current", "hold", "alive")}, ensure_ascii=False))

        base = dev
        orig_settings = {k: dev["settings"][k] for k in
                         ("scene", "screen_timeout", "language", "usb_a_low_current", "idle_screen", "orientation_lock")}
        orig_mask = int(dev["settings"]["ports_mask"])
        orig_guard = {k: dev["guard"][k] for k in ("enabled", "strict", "ports", "voltage", "current", "hold")}
        orig_countdowns = {p: dev["ports"][p]["countdown"] for p in ("c1", "c2", "c3", "a")}
        c1 = dev["ports"]["c1"]
        print("基线:", json.dumps({
            "settings": orig_settings, "mask": orig_mask, "guard": orig_guard, "countdowns": orig_countdowns,
            "c1": {"enabled": c1["enabled"], "v": c1["voltage"], "a": c1["current"], "p": c1["power"]},
        }, ensure_ascii=False), flush=True)
        if any(v is None for v in orig_settings.values()) or orig_mask is None:
            print("基线属性未读全（settings 有空值），中止以免写错还原值。")
            return 3

        # ---------- 2. 非法输入（不碰设备） ----------
        expect_reject("端口名非法 → 400", "POST", f"/api/devices/{dev_id}/ports/c9", {"on": True}, 400)
        expect_reject("端口 on 非 bool → 400", "POST", f"/api/devices/{dev_id}/ports/c2", {"on": "yes"}, 400)
        expect_reject("倒计时 1441 超范围 → 400", "POST", f"/api/devices/{dev_id}/ports/c2/countdown", {"minutes": 1441}, 400)
        expect_reject("写受保护 PIID 1（端口数据）→ 400", "POST", f"/api/devices/{dev_id}/props/1", {"value": 5}, 400)
        expect_reject("写未知 PIID 99 → 400", "POST", f"/api/devices/{dev_id}/props/99", {"value": 1}, 400)
        expect_reject("设置未知键 → 400", "POST", f"/api/devices/{dev_id}/settings", {"foo": 1}, 400)
        expect_reject("非法场景 → 400", "POST", f"/api/devices/{dev_id}/mode", {"mode": "turbo"}, 400)
        expect_reject("防护电压 25 超范围 → 400", "POST", f"/api/devices/{dev_id}/guard", {"voltage": 25}, 400)
        expect_reject("防护端口非法 → 400", "POST", f"/api/devices/{dev_id}/guard", {"ports": ["c9"]}, 400)
        expect_reject("非演示模式 guard simulate → 400", "POST", f"/api/devices/{dev_id}/guard/simulate", {"port": "c2"}, 400)
        expect_reject("非法 ui background → 400", "POST", "/api/ui", {"background": "neon"}, 400)
        check("非法输入后设备仍 ready", dev_state()["phase"] == "ready")

        # ---------- 3. 设置写入 → 回读 → 还原 ----------
        def set_and_check(key: str, target: int, label: str):
            nonlocal tests_ok
            t0 = time.monotonic()
            d = post(f"/api/devices/{dev_id}/settings", {key: target})["device"]
            ok = isinstance(d, dict) and d["settings"].get(key) == target
            check(f"设置 {label} → {target}", ok, f"回读={d['settings'].get(key) if isinstance(d, dict) else d} 用时 {time.monotonic()-t0:.2f}s")
            tests_ok = tests_ok and ok
            return ok

        try:
            set_and_check("screen_timeout", 2, "息屏时间(2=10分钟)")
            set_and_check("screen_timeout", orig_settings["screen_timeout"], "息屏时间还原")
            set_and_check("language", 0, "屏幕语言(0=English)")
            set_and_check("language", orig_settings["language"], "屏幕语言还原")
            set_and_check("usb_a_low_current", 1, "USB-A 小电流开")
            set_and_check("usb_a_low_current", orig_settings["usb_a_low_current"], "USB-A 小电流还原")
            set_and_check("idle_screen", 0, "空闲息屏关")
            set_and_check("idle_screen", orig_settings["idle_screen"], "空闲息屏还原")
            set_and_check("orientation_lock", 0, "方向锁关")
            set_and_check("orientation_lock", orig_settings["orientation_lock"], "方向锁还原")
            # 一次写多个键
            d = post(f"/api/devices/{dev_id}/settings",
                     {"idle_screen": 0 if orig_settings["idle_screen"] else 1,
                      "orientation_lock": 0 if orig_settings["orientation_lock"] else 1})["device"]
            ok = (d["settings"]["idle_screen"] != orig_settings["idle_screen"]
                  and d["settings"]["orientation_lock"] != orig_settings["orientation_lock"])
            check("批量写 2 个设置项", ok, f"idle={d['settings']['idle_screen']} lock={d['settings']['orientation_lock']}")
            post(f"/api/devices/{dev_id}/settings", {"idle_screen": orig_settings["idle_screen"],
                                                     "orientation_lock": orig_settings["orientation_lock"]})
        except Exception as exc:  # noqa: BLE001
            check("设置写入流程异常", False, str(exc))
            tests_ok = False

        # ---------- 4. 场景模式 ----------
        try:
            for mode, val, label in (("digital", 2, "数码生态"), ("single", 3, "单口"), ("balance", 4, "均衡")):
                d = post(f"/api/devices/{dev_id}/mode", {"mode": mode})["device"]
                ok = d["settings"]["scene"] == val
                check(f"场景 /mode {mode} → {val} {label}", ok, f"回读 scene={d['settings']['scene']} label={d['settings']['scene_label']}")
                tests_ok = tests_ok and ok
            # 用数值/别名写回原场景
            d = post(f"/api/devices/{dev_id}/mode", {"mode": orig_settings["scene"]})["device"]
            check("场景还原", d["settings"]["scene"] == orig_settings["scene"], f"scene={d['settings']['scene']}")
        except Exception as exc:  # noqa: BLE001
            check("场景模式流程异常", False, str(exc))
            tests_ok = False

        # ---------- 5. 端口开关（只碰空闲口） ----------
        try:
            for port in ("c2", "c3", "a"):
                p = dev_state()["ports"][port]
                active = bool(p["active"]) or p["current"] > 0.05
                if active:
                    check(f"端口 {port.upper()} 开关", False, skip=True, detail="该口正在带载，跳过以免断电")
                    continue
                bit = {"c1": 1, "c2": 2, "c3": 4, "a": 8}[port]
                cur_on = bool(orig_mask & bit)
                # 先切到相反状态
                d = post(f"/api/devices/{dev_id}/ports/{port}", {"on": not cur_on})["device"]
                ok1 = d["ports"][port]["enabled"] == (not cur_on) and bool(d["settings"]["ports_mask"] & bit) == (not cur_on)
                check(f"端口 {port.upper()} 切到{'关' if cur_on else '开'}", ok1,
                      f"enabled={d['ports'][port]['enabled']} mask={d['settings']['ports_mask']}")
                # 再切回原状态
                d = post(f"/api/devices/{dev_id}/ports/{port}", {"on": cur_on})["device"]
                ok2 = d["ports"][port]["enabled"] == cur_on and bool(d["settings"]["ports_mask"] & bit) == cur_on
                check(f"端口 {port.upper()} 还原", ok2,
                      f"enabled={d['ports'][port]['enabled']} mask={d['settings']['ports_mask']}")
                tests_ok = tests_ok and ok1 and ok2
            if base["ports"]["c1"]["active"]:
                check("端口 C1 开关", False, skip=True, detail="C1 正在带载充电，跳过开关测试（由防护触发测试覆盖自动切断）")
        except Exception as exc:  # noqa: BLE001
            check("端口开关流程异常", False, str(exc))
            tests_ok = False

        # ---------- 6. 每口倒计时 ----------
        try:
            d = post(f"/api/devices/{dev_id}/ports/c2/countdown", {"minutes": 15})["device"]
            ok1 = d["ports"]["c2"]["countdown"] == 15
            check("C2 倒计时设为 15 分", ok1, f"回读={d['ports']['c2']['countdown']}")
            d = post(f"/api/devices/{dev_id}/ports/c2/countdown", {"minutes": orig_countdowns["c2"]})["device"]
            ok2 = d["ports"]["c2"]["countdown"] == orig_countdowns["c2"]
            check("C2 倒计时还原", ok2, f"回读={d['ports']['c2']['countdown']}")
            d = post(f"/api/devices/{dev_id}/ports/a/countdown", {"minutes": 30})["device"]
            ok3 = d["ports"]["a"]["countdown"] == 30
            check("A 倒计时设为 30 分", ok3, f"回读={d['ports']['a']['countdown']}")
            d = post(f"/api/devices/{dev_id}/ports/a/countdown", {"minutes": orig_countdowns["a"]})["device"]
            ok4 = d["ports"]["a"]["countdown"] == orig_countdowns["a"]
            check("A 倒计时还原", ok4, f"回读={d['ports']['a']['countdown']}")
            tests_ok = tests_ok and ok1 and ok2 and ok3 and ok4
        except Exception as exc:  # noqa: BLE001
            check("倒计时流程异常", False, str(exc))
            tests_ok = False

        # ---------- 7. 过压防护配置 ----------
        try:
            d = post(f"/api/devices/{dev_id}/guard", {"strict": True})["device"]
            ok1 = d["guard"]["strict"] is True
            check("防护配置 strict → True", ok1, str(d["guard"]["strict"]))
            d = post(f"/api/devices/{dev_id}/guard", {"voltage": 18, "current": 0.5, "hold": 2})["device"]
            ok2 = d["guard"]["voltage"] == 18.0 and d["guard"]["current"] == 0.5 and d["guard"]["hold"] == 2.0
            check("防护配置 voltage/current/hold 修改", ok2,
                  f"v={d['guard']['voltage']} a={d['guard']['current']} hold={d['guard']['hold']}")
            d = post(f"/api/devices/{dev_id}/guard", {"ports": ["c1", "c2", "a"], "enabled": False})["device"]
            ok3 = d["guard"]["ports"] == ["c1", "c2", "a"] and d["guard"]["enabled"] is False
            check("防护配置 ports/enabled 修改", ok3, f"ports={d['guard']['ports']} enabled={d['guard']['enabled']}")
            d = post(f"/api/devices/{dev_id}/guard", orig_guard)["device"]
            g = d["guard"]
            ok4 = all(g[k] == orig_guard[k] for k in orig_guard if k != "voltage" and k != "current")
            ok4 = ok4 and abs(g["voltage"] - orig_guard["voltage"]) < 1e-6 and abs(g["current"] - orig_guard["current"]) < 1e-6
            check("防护配置还原为基线", ok4, json.dumps({k: g[k] for k in orig_guard}, ensure_ascii=False))
            tests_ok = tests_ok and ok1 and ok2 and ok3 and ok4
        except Exception as exc:  # noqa: BLE001
            check("防护配置流程异常", False, str(exc))
            tests_ok = False

        # ---------- 8. 真机触发一次过压防护（真实自动切断） ----------
        try:
            d0 = dev_state()
            c1 = d0["ports"]["c1"]
            trips0 = int(d0["guard"]["trips"])
            eligible = (c1["enabled"] and 5.05 <= c1["voltage"] <= 5.6 and 0.3 <= c1["current"] <= 2.0)
            if not eligible:
                check("真机触发过压防护（C1 5V 充电态）", False, skip=True,
                      detail=f"C1 当前 enabled={c1['enabled']} {c1['voltage']}V/{c1['current']}A，不满足安全测试条件")
            else:
                vth = max(5.0, round((c1["voltage"] - 0.3) * 10) / 10)
                ath = min(5.0, max(0.5, round((c1["current"] + 0.6) * 10) / 10))
                test_cfg = {"enabled": True, "strict": False, "ports": ["c1"],
                            "voltage": vth, "current": ath, "hold": 1.0}
                print(f"触发测试配置: {test_cfg}（C1 实测 {c1['voltage']}V/{c1['current']}A）", flush=True)
                t0 = time.monotonic()
                post(f"/api/devices/{dev_id}/guard", test_cfg)
                tripped = None
                saw_pending = False
                while time.monotonic() - t0 < 9.0:
                    time.sleep(0.2)
                    d = dev_state()
                    if (d["guard"].get("pending") or {}).get("c1") is not None:
                        saw_pending = True
                    if int(d["guard"]["trips"]) > trips0:
                        tripped = time.monotonic() - t0
                        break
                check("防护真实触发：trips 递增", tripped is not None,
                      f"耗时 {tripped:.2f}s pending观察到={saw_pending}" if tripped else f"9s 内未触发 guard={d['guard']}")
                if tripped is not None:
                    ok_ev = False
                    for _ in range(20):
                        d = dev_state()
                        evs = d["guard"].get("events") or []
                        ev = next((e for e in evs if e.get("seq") == d["guard"]["seq"]), None)
                        if ev and ev.get("port") == "c1" and ev.get("ok") is True and not d["ports"]["c1"]["enabled"]:
                            ok_ev = True
                            break
                        time.sleep(0.15)
                    ev = (d["guard"].get("events") or [{}])[0]
                    check("防护真实触发：C1 被自动切断且事件记录 ok", ok_ev,
                          f"event={json.dumps(ev, ensure_ascii=False)} enabled={d['ports']['c1']['enabled']} mask={d['settings']['ports_mask']}")
                    # 还原防护配置与 C1
                    post(f"/api/devices/{dev_id}/guard", orig_guard)
                    if base["ports"]["c1"]["enabled"]:
                        t1 = time.monotonic()
                        d = post(f"/api/devices/{dev_id}/ports/c1", {"on": True})["device"]
                        check("C1 重新打开（恢复充电）", d["ports"]["c1"]["enabled"] is True,
                              f"enabled={d['ports']['c1']['enabled']} 用时 {time.monotonic()-t1:.2f}s")
                        time.sleep(1.5)
                        c1b = dev_state()["ports"]["c1"]
                        print(f"  C1 恢复后读数: {c1b['voltage']}V / {c1b['current']}A / {c1b['power']}W", flush=True)
                    tests_ok = tests_ok and ok_ev
        except Exception as exc:  # noqa: BLE001
            check("真机触发过压防护流程异常", False, str(exc))
            tests_ok = False
            try:
                post(f"/api/devices/{dev_id}/guard", orig_guard)
                post(f"/api/devices/{dev_id}/ports/c1", {"on": True})
            except Exception:  # noqa: BLE001
                pass

        # ---------- 9. 断开 → 409 → 重连 ----------
        try:
            t0 = time.monotonic()
            post(f"/api/devices/{dev_id}/disconnect", {})
            time.sleep(0.6)
            d = dev_state()
            check("断开后 phase != ready", d["phase"] != "ready", f"phase={d['phase']} detail={d.get('detail')}")
            code, body = api("POST", f"/api/devices/{dev_id}/settings", {"language": 1}, expect=None)
            check("断开时写操作 → 409", code == 409, f"HTTP {code} {str(body)[:120]}")
            post(f"/api/devices/{dev_id}/connect", {})
            t1 = time.monotonic()
            d = wait_ready(40)
            check("重新连接回到 ready", d.get("phase") == "ready" and props_loaded(d),
                  f"phase={d.get('phase')} props={len(d.get('props') or {})} 重连耗时 {time.monotonic()-t1:.1f}s")
            if d.get("phase") == "ready":
                d2 = dev_state()
                check("重连后读数恢复", d2["ports"]["c1"]["enabled"] == base["ports"]["c1"]["enabled"],
                      f"C1 enabled={d2['ports']['c1']['enabled']} V={d2['ports']['c1']['voltage']}")
        except Exception as exc:  # noqa: BLE001
            check("重连流程异常", False, str(exc))
            tests_ok = False

        # ---------- 10. 还原并核对基线 ----------
        time.sleep(1.0)
        d = dev_state()
        if d.get("phase") != "ready" or not props_loaded(d):
            d = wait_ready(20)
        checks = []
        try:
            post(f"/api/devices/{dev_id}/settings", orig_settings)
            post(f"/api/devices/{dev_id}/guard", orig_guard)
            for p, mins in orig_countdowns.items():
                if dev_state()["ports"][p]["countdown"] != mins:
                    post(f"/api/devices/{dev_id}/ports/{p}/countdown", {"minutes": mins})
            if dev_state()["settings"]["ports_mask"] != orig_mask:
                post(f"/api/devices/{dev_id}/props/16", {"value": orig_mask})
            time.sleep(0.6)
            d = dev_state()
            got_s = {k: d["settings"][k] for k in orig_settings}
            got_cd = {p: d["ports"][p]["countdown"] for p in ("c1", "c2", "c3", "a")}
            g = d["guard"]
            got_g = {k: g[k] for k in orig_guard}
            ok_s = got_s == orig_settings
            ok_m = int(d["settings"]["ports_mask"]) == orig_mask
            ok_cd = got_cd == orig_countdowns
            ok_g = (all(got_g[k] == orig_guard[k] for k in orig_guard if k not in ("voltage", "current"))
                    and abs(got_g["voltage"] - orig_guard["voltage"]) < 1e-6
                    and abs(got_g["current"] - orig_guard["current"]) < 1e-6)
            ok_c1 = d["ports"]["c1"]["enabled"] == base["ports"]["c1"]["enabled"]
            restored_ok = ok_s and ok_m and ok_cd and ok_g and ok_c1
            check("最终设置与基线一致", ok_s, f"基线={orig_settings} 现在={got_s}")
            check("最终端口位图与基线一致", ok_m, f"基线={orig_mask} 现在={d['settings']['ports_mask']}")
            check("最终倒计时与基线一致", ok_cd, f"基线={orig_countdowns} 现在={got_cd}")
            check("最终防护配置与基线一致", ok_g, f"基线={orig_guard} 现在={got_g}")
            check("最终 C1 开关与基线一致", ok_c1, f"enabled={d['ports']['c1']['enabled']}")
            c1f = d["ports"]["c1"]
            print(f"最终读数: 总功率 {d['total_power']}W | C1 {c1f['voltage']}V/{c1f['current']}A/{c1f['power']}W enabled={c1f['enabled']}", flush=True)
        except Exception as exc:  # noqa: BLE001
            check("最终还原核对异常", False, str(exc))
            restored_ok = False
    finally:
        if dev_id and not restored_ok:
            print("尝试兜底还原…", flush=True)
            try:
                if orig_settings:
                    post(f"/api/devices/{dev_id}/settings", orig_settings)
                if orig_guard:
                    post(f"/api/devices/{dev_id}/guard", orig_guard)
                if orig_mask is not None:
                    post(f"/api/devices/{dev_id}/props/16", {"value": orig_mask})
                for p, mins in orig_countdowns.items():
                    post(f"/api/devices/{dev_id}/ports/{p}/countdown", {"minutes": mins})
                time.sleep(0.5)
                d = dev_state()
                print("兜底还原后端口位图/防护:", d["settings"]["ports_mask"], {k: d["guard"][k] for k in ("enabled", "strict", "ports", "voltage", "current", "hold")}, flush=True)
            except Exception as exc:  # noqa: BLE001
                print("兜底还原失败:", exc, flush=True)
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            pass
        try:
            logf.close()
        except Exception:  # noqa: BLE001
            pass

    # ---------- 报告 ----------
    counts = {"PASS": 0, "FAIL": 0, "SKIP": 0}
    for r in RESULTS:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    elapsed = time.time() - t_start
    ok_all = counts["FAIL"] == 0 and restored_ok
    summary = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "elapsed_sec": round(elapsed, 1),
               "version": "0.4.0", "counts": counts, "restored_ok": restored_ok, "results": RESULTS}
    (ROOT / "data" / "real_regression.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [f"# 真机回归测试报告（{time.strftime('%Y-%m-%d %H:%M')}）", "",
          f"- 设备：酷态科 10 号 Ultra（`{base['model'] if base else '—'}`），固件 `{base.get('firmware') if base else '—'}`",
          f"- 版本：v0.4.0，共 {len(RESULTS)} 项：**PASS {counts['PASS']} / FAIL {counts['FAIL']} / SKIP {counts['SKIP']}**，耗时 {elapsed:.0f}s",
          f"- 结束时状态还原：{'是' if restored_ok else '否（需人工检查）'}", "",
          "| 结果 | 检查项 | 详情 |", "|---|---|---|"]
    for r in RESULTS:
        detail = str(r["detail"]).replace("|", "\\|").replace("\n", " ")
        md.append(f"| {r['status']} | {r['name']} | {detail} |")
    md += ["", "> 说明：本报告不包含 token / ble_key；真实防护触发测试用临时调低的阈值（5V 档）验证自动切断链路，结束后配置与端口均已还原。"]
    (ROOT / "docs" / f"真机回归报告-{time.strftime('%Y%m%d')}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\n结果：PASS {counts['PASS']} / FAIL {counts['FAIL']} / SKIP {counts['SKIP']}，还原={'OK' if restored_ok else 'FAIL'}，耗时 {elapsed:.0f}s")
    print("报告：docs/真机回归报告-%s.md" % time.strftime("%Y%m%d"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
