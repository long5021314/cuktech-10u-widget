"""集成测试：演示模式下的过压防护全链路（HTTP API + ctl.py）。

用法（先起演示服务）：
  .venv\\Scripts\\python.exe app.py --demo --server-only --port 8794
  .venv\\Scripts\\python.exe tools/test_guard_demo.py
"""
import json
import subprocess
import sys
import time

import requests

BASE = "http://127.0.0.1:8794"


def call(method, path, body=None, expect=200):
    r = requests.request(method, BASE + path, json=body, timeout=15)
    data = r.json()
    if r.status_code != expect:
        raise AssertionError(f"{method} {path} -> {r.status_code}, want {expect}: {data}")
    return data


def get_dev():
    st = call("GET", "/api/state")
    assert st["demo"] is True
    return st["devices"][0]


# 等就绪
dev = None
for _ in range(40):
    dev = get_dev()
    if dev["phase"] == "ready":
        break
    time.sleep(0.3)
assert dev["phase"] == "ready", dev["phase"]

g = dev["guard"]
assert g["enabled"] is True and g["ports"] == ["c1", "c2"], g
assert g["voltage"] == 15.0 and g["current"] == 0.2 and g["hold"] == 1.0, g
assert g["enabled"] is True and g["strict"] is False, g
assert g["active"] is True and g["alive"] is True, g
assert g["trips"] == 0 and g["events"] == [], g
print("1) 默认防护配置 OK:", {k: g[k] for k in ("enabled", "strict", "ports", "voltage", "current", "hold", "active", "alive")})

# 非法配置
for bad in ({"voltage": 25}, {"current": 0.01}, {"hold": 0.1}, {"ports": ["c9"]},
            {"enabled": "yes"}, {"strict": "yes"}, {"foo": 1}, {}, {"ports": 123}):
    d = call("POST", f"/api/devices/{dev['id']}/guard", bad, expect=400)
    assert d["ok"] is False and d["error"], d
print("2) 非法防护配置全部 400 OK")

# 合法的部分更新
dev = call("POST", f"/api/devices/{dev['id']}/guard", {"hold": 1.0, "ports": "c1,c2"})["device"]
assert dev["guard"]["hold"] == 1.0 and dev["guard"]["ports"] == ["c1", "c2"], dev["guard"]
assert dev["guard"]["voltage"] == 15.0, dev["guard"]
print("3) 部分更新 OK")

# 模拟 20V / 0A 空载（电脑充满/待机）→ 不应触发（v0.4.4 起 0A 不算小电流）
call("POST", f"/api/devices/{dev['id']}/guard/simulate",
     {"port": "c2", "voltage": 20, "current": 0, "seconds": 3})
time.sleep(2.2)
dev = get_dev()
assert dev["guard"]["trips"] == 0 and dev["guard"]["seq"] == 0, dev["guard"]
assert dev["ports"]["c2"]["enabled"] is True, dev["ports"]["c2"]
time.sleep(1.2)   # 等 0A 注入过期，恢复正常读数
print("3b) 20V/0A 空载不触发（不误切电脑充满/待机）OK")

# 模拟注入 c2 20V/0.1A（非零小电流）→ 应在 ~1s+写入时间内自动切断
t0 = time.monotonic()
dev = call("POST", f"/api/devices/{dev['id']}/guard/simulate",
           {"port": "c2", "voltage": 20, "current": 0.1, "seconds": 8})["device"]
assert dev["ports"]["c2"]["enabled"] is True, dev["ports"]["c2"]
saw_pending = None
tripped = None
while time.monotonic() - t0 < 10:
    time.sleep(0.25)
    dev = get_dev()
    pend = dev["guard"].get("pending") or {}
    if pend.get("c2") is not None and saw_pending is None:
        saw_pending = pend["c2"]
    if dev["guard"]["trips"] >= 1:
        tripped = time.monotonic() - t0
        break
assert tripped is not None, dev["guard"]
assert dev["ports"]["c2"]["enabled"] is False, dev["ports"]["c2"]
g = dev["guard"]
assert g["seq"] == 1 and g["events"][0]["ok"] is True and g["events"][0]["port"] == "c2", g
assert g["events"][0]["voltage"] == 20.0 and g["events"][0]["current"] == 0.1, g["events"][0]
print(f"4) 注入 20V/0.1A → 自动切断 OK：触发用时 {tripped:.2f}s，曾观察到判定计时 {saw_pending}s，"
      f"事件 seq={g['seq']} {g['events'][0]}")

# 4b) 触发记录落盘：CSV + 快照 + 落盘查询接口
time.sleep(0.3)
dev = get_dev()
g = dev["guard"]
assert g["log_total"] >= 1, g
assert str(g["log_file"]).endswith("guard-events.csv"), g.get("log_file")
from pathlib import Path as _P
assert _P(g["log_file"]).exists(), "CSV 未落盘"
lg = call("GET", f"/api/devices/{dev['id']}/guard/log?limit=5")
assert lg["count"] >= 1 and lg["events"][0]["port"] == "c2" and lg["events"][0]["ok"] is True, lg
snap = lg["events"][0]["snapshot"]
assert snap["firmware"] == "2.1.2_0073-demo", snap
assert snap["ports"]["c2"]["voltage"] == 20.0 and snap["ports"]["c2"]["current"] == 0.1, snap
assert snap["guard"]["hold"] == 1.0 and isinstance(snap["ports_mask"], int), snap
assert snap["ports"]["c1"]["voltage"] >= 19.9, snap  # 当时 C1 是 20V 带载
for bad_limit in ("0", "abc", "9999"):
    d = call("GET", f"/api/devices/{dev['id']}/guard/log?limit={bad_limit}", expect=400)
    assert d["ok"] is False, d
print(f"4b) 触发记录落盘 + 读数快照 + /guard/log 查询 OK：{lg['count']} 条，文件 {g['log_file']}")

# 关掉后的端口不应再触发（再等 2s，trips 不变）
time.sleep(2.0)
dev = get_dev()
assert dev["guard"]["trips"] == 1 and dev["guard"]["seq"] == 1, dev["guard"]
print("5) 已切断端口不再重复触发 OK")

# 20V 带载（2.0A）→ 不应触发
t1 = time.monotonic()
call("POST", f"/api/devices/{dev['id']}/guard/simulate",
     {"port": "c2", "voltage": 20, "current": 2.0, "seconds": 5})
time.sleep(2.5)
dev = get_dev()
assert dev["guard"]["trips"] == 1 and dev["ports"]["c2"]["enabled"] is True, dev
print("6) 20V/2.0A 正常带载不误切 OK")

# 高压但电流 0.5A（阈值 0.2）→ 不触发
call("POST", f"/api/devices/{dev['id']}/guard/simulate",
     {"port": "c2", "voltage": 15.5, "current": 0.5, "seconds": 3})
time.sleep(2.0)
dev = get_dev()
assert dev["guard"]["trips"] == 1, dev["guard"]
print("7) 15.5V/0.5A（电流高于阈值）不触发 OK")

# 关掉总开关后，同样 20V/0.1A 小电流也不触发
call("POST", f"/api/devices/{dev['id']}/guard", {"enabled": False})
call("POST", f"/api/devices/{dev['id']}/guard/simulate",
     {"port": "c2", "voltage": 20, "current": 0.1, "seconds": 3})
time.sleep(1.8)
dev = get_dev()
assert dev["guard"]["trips"] == 1 and dev["guard"]["active"] is False, dev["guard"]
print("8) 关闭总开关后不再触发 OK")

# 断开设备（暂停）时：guard 不 active，但配置仍可改（纯本地）
call("POST", f"/api/devices/{dev['id']}/disconnect", {})
time.sleep(0.5)
dev = get_dev()
assert dev["guard"]["active"] is False, dev["guard"]
dev = call("POST", f"/api/devices/{dev['id']}/guard", {"enabled": True, "hold": 1.0, "strict": False})["device"]
assert dev["guard"]["enabled"] is True and dev["guard"]["hold"] == 1.0 and dev["guard"]["strict"] is False
d = call("POST", f"/api/devices/{dev['id']}/guard/simulate", {"port": "c2"}, expect=409)
assert d["ok"] is False
call("POST", f"/api/devices/{dev['id']}/connect", {})
for _ in range(40):
    time.sleep(0.3)
    if get_dev()["phase"] == "ready":
        break
assert get_dev()["phase"] == "ready"
print("9) 断开时可改配置 / 模拟返回 409 OK")

# 严格模式：只看电压，20V 带载（2.0A）也会切断
dev = call("POST", f"/api/devices/{dev['id']}/guard", {"strict": True})["device"]
assert dev["guard"]["strict"] is True, dev["guard"]
trips_before = dev["guard"]["trips"]
t2 = time.monotonic()
call("POST", f"/api/devices/{dev['id']}/guard/simulate", {"port": "c2", "voltage": 20, "current": 2.0, "seconds": 6})
tripped2 = None
while time.monotonic() - t2 < 6:
    time.sleep(0.25)
    dev = get_dev()
    if dev["guard"]["trips"] > trips_before:
        tripped2 = time.monotonic() - t2
        break
assert tripped2 is not None, dev["guard"]
# 快照先取端口位再看防护事件：trip 写入刚完成时同一份快照可能端口还是旧值，稍等重读
for _ in range(20):
    dev = get_dev()
    if dev["ports"]["c2"]["enabled"] is False:
        break
    time.sleep(0.15)
assert dev["ports"]["c2"]["enabled"] is False, dev["ports"]["c2"]
print(f"9b) 严格模式：20V/2.0A 带载也自动切断 OK（用时 {tripped2:.2f}s）")
dev = call("POST", f"/api/devices/{dev['id']}/guard", {"strict": False})["device"]
assert dev["guard"]["strict"] is False

# CLI ctl.py
py = sys.executable
for args in (["guard"], ["guard-log", "5"], ["guard-set", "voltage=16", "hold=1"],
             ["guard-set", "ports=c1,c2"], ["guard-sim", "c2", "20", "0.1", "3"]):
    r = subprocess.run([py, "tools/ctl.py", "--port", "8794"] + args, capture_output=True, text=True, encoding="utf-8")
    print(f"   ctl {' '.join(args)} -> rc={r.returncode}\n{r.stdout.strip()}")
    assert r.returncode == 0, r.stderr
time.sleep(2.5)
r = subprocess.run([py, "tools/ctl.py", "--port", "8794", "guard"], capture_output=True, text=True, encoding="utf-8")
print(r.stdout.strip())
assert r.returncode == 0
dev = get_dev()
assert dev["guard"]["trips"] >= 3 and dev["ports"]["c2"]["enabled"] is False, dev["guard"]
assert dev["guard"]["log_total"] >= dev["guard"]["trips"], dev["guard"]
r = subprocess.run([py, "tools/ctl.py", "--port", "8794", "status"], capture_output=True, text=True, encoding="utf-8")
print(r.stdout.strip())
assert r.returncode == 0 and "过压防护" in r.stdout
r = subprocess.run([py, "tools/ctl.py", "--port", "8794", "guard-log", "5"], capture_output=True, text=True, encoding="utf-8")
assert r.returncode == 0 and "快照" in r.stdout and "落盘防护触发记录" in r.stdout, (r.returncode, r.stdout, r.stderr)
print(r.stdout.strip())
r = subprocess.run([py, "tools/ctl.py", "--port", "8794", "guard-set", "voltage=99"], capture_output=True, text=True, encoding="utf-8")
assert r.returncode == 1 and "超出范围" in r.stderr, (r.returncode, r.stderr)
print("10) ctl.py guard 系列命令 OK")

print("ALL INTEGRATION TESTS PASSED")
