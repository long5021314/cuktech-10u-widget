"""集成测试：演示模式下的「充满自动停」（分口独立开关）。

用法（先起演示服务）：
  .venv\\Scripts\\python.exe app.py --demo --server-only --port 8794
  .venv\\Scripts\\python.exe tools/test_autostop_demo.py
"""
import sys
import time

import requests

BASE = "http://127.0.0.1:8794"
S = requests.Session()
S.trust_env = False


def call(method, path, body=None, expect=200):
    r = S.request(method, BASE + path, json=body, timeout=15)
    data = r.json()
    if r.status_code != expect:
        raise AssertionError(f"{method} {path} -> {r.status_code}, want {expect}: {data}")
    return data


def get_dev():
    st = call("GET", "/api/state")
    assert st["demo"] is True
    return st["devices"][0]


def wait_ready():
    for _ in range(40):
        d = get_dev()
        if d["phase"] == "ready":
            return d
        time.sleep(0.3)
    raise AssertionError("demo service not ready")


def wait_trip(trips_before, port, timeout=8.0):
    t0 = time.monotonic()
    saw_pending = False
    d = get_dev()
    while time.monotonic() - t0 < timeout:
        time.sleep(0.25)
        d = get_dev()
        a = d["auto_stop"]
        if (a.get("pending") or {}).get(port) is not None:
            saw_pending = True
        if a["trips"] > trips_before:
            return time.monotonic() - t0, saw_pending, d
    return None, saw_pending, d


def ensure_port(dev_id, port, on=True):
    d = get_dev()
    if bool(d["ports"][port]["enabled"]) != on:
        call("POST", f"/api/devices/{dev_id}/ports/{port}", {"on": on})
        time.sleep(0.2)
    return get_dev()


dev = wait_ready()
did = dev["id"]
a = dev["auto_stop"]
assert a["enabled"] is True and a["minutes"] == 10.0 and a["voltage"] == 15.0, a
assert a["ports"] == ["c1", "c2", "c3", "a"], a
assert a["active"] is True and a["alive"] is True, a
assert a["trips"] == 0 and a["events"] == [], a
print("1) 默认自动停配置 OK:", {k: a[k] for k in ("enabled", "minutes", "voltage", "ports", "active", "alive")})

# 演示 C1 正常在充电（20V / 2.62A / PD ≈ 52W）；给画像一点采样时间
time.sleep(2.5)

bad_cases = ({"minutes": 999}, {"minutes": 0}, {"voltage": 30}, {"voltage": 1},
             {"enabled": "yes"}, {"foo": 1}, {},
             {"ports": "c9"}, {"ports": [1]}, {"ports": 5}, {"ports": None}, {"ports": ["c1", "x"]})
for bad in bad_cases:
    d = call("POST", f"/api/devices/{did}/auto_stop", bad, expect=400)
    assert d["ok"] is False and d["error"], d
print("2) 非法配置全部 400（含非法 ports） OK")

# -- 分口独立：只勾 C2；C3 模拟 20V/0A 不应计时/断电 --
d = call("POST", f"/api/devices/{did}/auto_stop",
         {"enabled": True, "minutes": 0.05, "ports": ["c2"]})["device"]
assert d["auto_stop"]["ports"] == ["c2"], d["auto_stop"]
ensure_port(did, "c2", True)
ensure_port(did, "c3", True)
call("POST", f"/api/devices/{did}/guard/simulate", {"port": "c3", "voltage": 20, "current": 0, "seconds": 8})
time.sleep(4.2)
d = get_dev()
assert d["auto_stop"]["trips"] == 0 and d["ports"]["c3"]["enabled"] is True, d["auto_stop"]
assert "c3" not in (d["auto_stop"].get("pending") or {}), d["auto_stop"]
print("3) 未勾选的口（C3）20V/0A 不计时、不触发 OK")

# C2 在勾选列表里：20V/0A 3 秒 → 自动断电
call("POST", f"/api/devices/{did}/guard/simulate", {"port": "c2", "voltage": 20, "current": 0, "seconds": 10})
elapsed, saw_pending, d = wait_trip(0, "c2")
assert elapsed is not None, d["auto_stop"]
assert saw_pending, "未观察到 pending 计时"
a = d["auto_stop"]
assert d["ports"]["c2"]["enabled"] is False, d["ports"]["c2"]
assert a["trips"] == 1 and a["events"][0]["port"] == "c2" and a["events"][0]["ok"] is True, a
ev = a["events"][0]
assert ev["voltage"] == 20.0 and ev["current"] == 0.0, ev
assert "device" not in ev, ev   # v0.8.0 起移除设备类型推测，事件里不再有 device 字段
assert d["guard"]["trips"] == 0, d["guard"]  # 0A 不会被过压防护误切
print(f"4) 勾选的 C2 20V/0A 3 秒 → 自动断电 OK（用时 {elapsed:.2f}s）")

# -- 只勾选 C1：同样自动断电 --
d = call("POST", f"/api/devices/{did}/auto_stop",
         {"ports": ["c1"], "minutes": 0.05})["device"]
assert d["auto_stop"]["ports"] == ["c1"]
ensure_port(did, "c1", True)
call("POST", f"/api/devices/{did}/guard/simulate", {"port": "c1", "voltage": 20, "current": 0, "seconds": 10})
elapsed, saw_pending, d = wait_trip(1, "c1")
assert elapsed is not None, d["auto_stop"]
ev = d["auto_stop"]["events"][0]
assert ev["port"] == "c1" and ev["ok"] is True and "device" not in ev, ev
print(f"5) C1 满电 → 自动断电 OK（用时 {elapsed:.2f}s）")

# -- 只勾选 C3：第三次触发 --
d = call("POST", f"/api/devices/{did}/auto_stop",
         {"ports": ["c3"], "minutes": 0.05})["device"]
ensure_port(did, "c3", True)
time.sleep(1.2)
call("POST", f"/api/devices/{did}/guard/simulate", {"port": "c3", "voltage": 20, "current": 0, "seconds": 10})
elapsed, saw_pending, d = wait_trip(2, "c3")
assert elapsed is not None, d["auto_stop"]
ev = d["auto_stop"]["events"][0]
assert ev["port"] == "c3" and ev["ok"] is True and "device" not in ev, ev
print(f"6) C3 满电 → 自动断电 OK（用时 {elapsed:.2f}s）")

# -- 总开关关闭：所有口都不计时/不触发 --
d = call("POST", f"/api/devices/{did}/auto_stop",
         {"enabled": False, "ports": ["c1", "c2", "c3", "a"], "minutes": 0.05})["device"]
assert d["auto_stop"]["enabled"] is False and d["auto_stop"]["active"] is False
ensure_port(did, "c2", True)
# 注入时长略长于 2.8s 观察窗即可：关掉总开关期间不触发；恢复开关前模拟已过期，避免和后面的 3s 计时重叠
call("POST", f"/api/devices/{did}/guard/simulate", {"port": "c2", "voltage": 20, "current": 0, "seconds": 3.6})
time.sleep(2.8)
d = get_dev()
assert d["auto_stop"]["trips"] == 3 and d["ports"]["c2"]["enabled"] is True, d["auto_stop"]
print("7) 关闭总开关后 20V/0A 不触发 OK")

# -- 5V/0A 低压空载不计时 --
d = call("POST", f"/api/devices/{did}/auto_stop",
         {"enabled": True, "ports": ["c1", "c2", "c3", "a"], "minutes": 0.05})["device"]
time.sleep(0.5)
ensure_port(did, "c3", True)
call("POST", f"/api/devices/{did}/guard/simulate", {"port": "c3", "voltage": 5.0, "current": 0, "seconds": 8})
time.sleep(4.0)
d = get_dev()
assert d["auto_stop"]["trips"] == 3 and d["ports"]["c3"]["enabled"] is True, d["auto_stop"]
assert "c3" not in (d["auto_stop"].get("pending") or {}), d["auto_stop"]
print("8) 5V/0A 低压空载不计时 OK")

# -- 20V / 0.1A 非零电流不归充满自动停 --
time.sleep(2.5)
ensure_port(did, "c3", True)
call("POST", f"/api/devices/{did}/guard/simulate", {"port": "c3", "voltage": 20.0, "current": 0.1, "seconds": 8})
time.sleep(4.0)
d = get_dev()
assert d["auto_stop"]["trips"] == 3 and d["ports"]["c3"]["enabled"] is True, d["auto_stop"]
assert "c3" not in (d["auto_stop"].get("pending") or {}), d["auto_stop"]
print("9) 20V/0.1A 非零小电流不触发充满自动停 OK")

# -- 配置可随时修改（纯本地、不依赖蓝牙），改回默认 --
d = call("POST", f"/api/devices/{did}/auto_stop",
         {"enabled": True, "minutes": 10, "ports": ["c1", "c2", "c3", "a"]})["device"]
assert d["auto_stop"]["minutes"] == 10.0 and d["auto_stop"]["ports"] == ["c1", "c2", "c3", "a"]
assert d["auto_stop"]["trips"] == 3 and len(d["auto_stop"]["events"]) == 3
print("10) 配置可随时修改并保留事件记录 OK")

print("ALL AUTOSTOP DEMO TESTS PASSED")
