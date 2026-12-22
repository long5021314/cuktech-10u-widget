"""AI / 命令行控制小工具：包装本地 HTTP API（http://127.0.0.1:8765）。

用法（在项目目录下）：
  .venv\\Scripts\\python.exe tools/ctl.py status
  .venv\\Scripts\\python.exe tools/ctl.py devices
  .venv\\Scripts\\python.exe tools/ctl.py port c1 off
  .venv\\Scripts\\python.exe tools/ctl.py countdown c1 60
  .venv\\Scripts\\python.exe tools/ctl.py mode balance
  .venv\\Scripts\\python.exe tools/ctl.py settings screen_timeout=4 language=0 idle_screen=0
  .venv\\Scripts\\python.exe tools/ctl.py set 19 1
  .venv\\Scripts\\python.exe tools/ctl.py connect|disconnect|reconnect [dev_id]
  .venv\\Scripts\\python.exe tools/ctl.py guard                      # 查看过压防护状态
  .venv\\Scripts\\python.exe tools/ctl.py guard-log 20               # 读取落盘的触发记录（默认 20 条）
  .venv\\Scripts\\python.exe tools/ctl.py guard-set enabled=false ports=c1,c2 voltage=15 hold=2
  .venv\\Scripts\\python.exe tools/ctl.py guard-sim c2 20 0.1       # 仅演示模式：注入 20V 小电流
  .venv\\Scripts\\python.exe tools/ctl.py raw GET /api/help

端口默认从 data/runtime.json 读取（悬浮窗正在运行时写入），也可用 --port 指定。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent


def _runtime_files():
    """运行时信息位置：源码方式在项目 data/，exe 方式在 %LOCALAPPDATA%\\CuktechWidget\\data\\。"""
    yield ROOT / "data" / "runtime.json"
    local = os.environ.get("LOCALAPPDATA")
    if local:
        yield Path(local) / "CuktechWidget" / "data" / "runtime.json"


def base_url(args) -> str:
    if args.api_port:
        return f"http://127.0.0.1:{args.api_port}"
    fallback = None
    for rt in _runtime_files():
        if not rt.exists():
            continue
        try:
            info = json.loads(rt.read_text(encoding="utf-8"))
            port = info.get("port")
            if not port:
                continue
            url = f"http://127.0.0.1:{port}"
            fallback = fallback or url
            # 优先选真正在响应的那个（旧 runtime.json 可能是强制结束残留）
            try:
                if requests.get(url + "/api/health", timeout=0.6).ok:
                    return url
            except requests.RequestException:
                pass
        except Exception:  # noqa: BLE001
            pass
    return fallback or "http://127.0.0.1:8765"


def call(args, method: str, path: str, body=None):
    url = base_url(args) + path
    try:
        r = requests.request(method, url, json=body, timeout=30)
    except requests.RequestException as exc:
        print(f"✗ 连不上本地服务 {url}：{exc}\n  请先运行 run.bat 启动悬浮窗（或 --server-only）。", file=sys.stderr)
        raise SystemExit(2)
    try:
        data = r.json()
    except ValueError:
        print(f"✗ 非 JSON 响应（HTTP {r.status_code}）", file=sys.stderr)
        raise SystemExit(2)
    if not r.ok or data.get("ok") is False:
        print(f"✗ {data.get('error') or r.reason}（HTTP {r.status_code}）", file=sys.stderr)
        if args.verbose:
            print(json.dumps(data, ensure_ascii=False, indent=2), file=sys.stderr)
        raise SystemExit(1)
    return data


def pick_device(args, data) -> dict:
    devs = data.get("devices") or []
    if not devs:
        print("✗ 还没有设备，请先在悬浮窗里用米家扫码添加设备。", file=sys.stderr)
        raise SystemExit(1)
    if args.id:
        for d in devs:
            if d["id"] == args.id:
                return d
        print(f"✗ 没有 id={args.id} 的设备", file=sys.stderr)
        raise SystemExit(1)
    return devs[0]


def print_status(dev: dict, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(dev, ensure_ascii=False, indent=2))
        return
    phase = dev.get("phase")
    fw = dev.get("firmware") or "—"
    print(f"■ {dev.get('name')}  [{dev.get('id')}]")
    print(f"  状态: {phase}  固件: {fw}  型号: {dev.get('model') or '—'}")
    if dev.get("detail"):
        print(f"  说明: {dev['detail']}")
    print(f"  总功率: {dev.get('total_power', 0):.1f} W")
    for k in ("c1", "c2", "c3", "a"):
        p = (dev.get("ports") or {}).get(k) or {}
        en = "开" if p.get("enabled") else "关"
        proto = p.get("protocol") if p.get("active") else "idle"
        cd = f"  倒计时 {p.get('countdown')} 分" if p.get("countdown") else ""
        print(f"  {k.upper():>2}: {en}  {p.get('power', 0):6.1f} W  "
              f"{p.get('voltage', 0):5.1f} V  {p.get('current', 0):5.1f} A  {proto}{cd}")
    s = dev.get("settings") or {}
    print(f"  场景: {s.get('scene_label') or s.get('scene')}  息屏: {s.get('screen_timeout_label') or s.get('screen_timeout')}"
          f"  语言: {'中文' if s.get('language') == 1 else 'EN'}")
    print(f"  空闲息屏: {'开' if s.get('idle_screen') else '关'}  方向锁: {'开' if s.get('orientation_lock') else '关'}"
          f"  USB-A 小电流: {'开' if s.get('usb_a_low_current') else '关'}")
    g = dev.get("guard") or {}
    if g:
        gst = "关" if not g.get("enabled") else ("监控中" if g.get("active") else "等待连接")
        gports = ",".join(p.upper() for p in (g.get("ports") or [])) or "—"
        print(f"  过压防护: {gst}  端口 {gports}  ≥{g.get('voltage')}V 且 0<电流≤{g.get('current')}A 持续 {g.get('hold')}s（0A 空载不切）"
              f"  已触发 {g.get('trips', 0)} 次")
    a = dev.get("auto_stop") or {}
    if a:
        ast = "关" if not a.get("enabled") else ("监控中" if a.get("active") else "等待连接")
        aports = ",".join(p.upper() for p in (a.get("ports") or [])) or "—"
        pend = ",".join(f"{k.upper()} {float(v):.0f}s" for k, v in (a.get("pending") or {}).items())
        extra = f"  计时: {pend}" if pend else ""
        print(f"  充满自动停: {ast}  端口 {aports}  ≥{a.get('voltage')}V 且 0A 空载持续 {a.get('minutes')} 分钟 → 自动断电"
              f"  已触发 {a.get('trips', 0)} 次{extra}")
    c = dev.get("conn") or {}
    if c:
        last_drop = time.strftime("%m-%d %H:%M:%S", time.localtime(c["last_drop_ts"])) if c.get("last_drop_ts") else "从未"
        print(f"  连接统计: 累计断线 {c.get('drops', 0)} 次（已恢复 {c.get('reconnects', 0)} 次）"
              f"  上次断线 {last_drop}")


def print_guard(dev: dict, as_json: bool = False) -> None:
    g = dev.get("guard") or {}
    if as_json:
        print(json.dumps(g, ensure_ascii=False, indent=2))
        return
    if not g.get("enabled"):
        state = "关"
    elif g.get("active") and g.get("alive") is False:
        state = "防护巡检异常（看门狗心跳停止，请重启悬浮窗）"
    elif g.get("active"):
        state = "监控中"
    else:
        state = "防护离线（未连接充电器 / 蓝牙未就绪）"
    ports = ", ".join(p.upper() for p in (g.get("ports") or [])) or "（未选端口）"
    print(f"■ 过压防护  [{dev.get('name')}]")
    print(f"  状态: {state}")
    print(f"  监控端口: {ports}")
    rule = (f"电压 ≥ {g.get('voltage')} V（严格模式：不看电流）" if g.get("strict")
            else f"电压 ≥ {g.get('voltage')} V 且 0 < 电流 ≤ {g.get('current')} A（0A 空载不切）")
    print(f"  规则: {rule}，持续 {g.get('hold')} 秒 → 自动切断该端口")
    print(f"  严格模式: {'开' if g.get('strict') else '关'}")
    for p, sec in (g.get("pending") or {}).items():
        print(f"  判定中: {p.upper()} 已满足 {sec}s / {g.get('hold')}s")
    print(f"  已自动断电: {g.get('trips', 0)} 次")
    evs = g.get("events") or []
    if not evs:
        print("  触发记录: 无")
    for e in evs:
        res = "已切断" if e.get("ok") else f"切断失败：{e.get('error')}"
        t = time.strftime("%m-%d %H:%M:%S", time.localtime(e.get("ts", 0)))
        print(f"  - [{t}] {str(e.get('port', '')).upper()} {e.get('voltage')}V / {e.get('current')}A"
              f"（持续 {e.get('elapsed')}s）→ {res}")
    if g.get("log_total"):
        print(f"  落盘记录: {g.get('log_total')} 条 → {g.get('log_file')}")


def print_guard_log(data: dict, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    evs = data.get("events") or []
    print(f"■ 落盘防护触发记录（{data.get('count', len(evs))} 条，新的在前）")
    if not evs:
        print("  （暂无记录）")
        return
    for e in evs:
        res = "已切断" if e.get("ok") else f"切断失败：{e.get('error') or '设备无响应'}"
        t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.get("ts", 0)))
        print(f"  - [{t}] seq={e.get('seq')} {str(e.get('port', '')).upper()} "
              f"{e.get('voltage')}V / {e.get('current')}A（持续 {e.get('elapsed')}s）→ {res}")
        snap = e.get("snapshot")
        if isinstance(snap, dict):
            fw = snap.get("firmware") or "—"
            ports = snap.get("ports") or {}
            txt = "  ".join(
                f"{k.upper()} {p.get('voltage')}V/{p.get('current')}A/{p.get('power')}W"
                f"{'' if p.get('enabled') else '(关)'}"
                for k, p in ports.items() if isinstance(p, dict))
            print(f"      快照: 固件 {fw}  端口掩码 {snap.get('ports_mask')}  {txt}")


def parse_kv(items: list[str]) -> dict:
    out = {}
    for it in items:
        if "=" not in it:
            raise SystemExit(f"✗ 参数格式应为 key=value：{it}")
        k, v = it.split("=", 1)
        if v.lower() in ("true", "false"):
            v = v.lower() == "true"
        elif v.lstrip("-").isdigit():
            v = int(v)
        out[k.strip()] = v
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="酷态科 10U 悬浮窗命令行控制")
    ap.add_argument("--port", dest="api_port", type=int, default=None, help="API 端口（默认读 runtime.json / 8765）")
    ap.add_argument("--id", default=None, help="设备 id（默认第一台）")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")
    ap.add_argument("--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="查看设备状态")
    sub.add_parser("devices", help="列出全部设备")
    p = sub.add_parser("port", help="端口开关：port c1 on|off")
    p.add_argument("port", choices=["c1", "c2", "c3", "a"])
    p.add_argument("state", choices=["on", "off"])
    p = sub.add_parser("countdown", help="每口倒计时断电（分钟，0=关闭）")
    p.add_argument("port", choices=["c1", "c2", "c3", "a"])
    p.add_argument("minutes", type=int)
    p = sub.add_parser("mode", help="场景模式：ai / digital / single / balance")
    p.add_argument("mode")
    p = sub.add_parser("settings", help="设置：key=value ...（screen_timeout/language/idle_screen/orientation_lock/usb_a_low_current/scene）")
    p.add_argument("pairs", nargs="+")
    p = sub.add_parser("set", help="按 PIID 写属性：set <piid> <value>")
    p.add_argument("piid", type=int)
    p.add_argument("value", type=int)
    sub.add_parser("guard", help="查看过压防护配置与最近触发记录")
    p = sub.add_parser("guard-log", help="读取落盘的防护触发记录（含读数快照）guard-log [条数]")
    p.add_argument("limit", nargs="?", type=int, default=20)
    p = sub.add_parser("guard-set", help="改过压防护：guard-set enabled=false ports=c1,c2 voltage=15 current=0.2 hold=2")
    p.add_argument("pairs", nargs="+")
    p = sub.add_parser("guard-sim", help="仅演示模式：注入模拟读数演练防护 guard-sim c2 [voltage] [current] [seconds]")
    p.add_argument("port", choices=["c1", "c2", "c3", "a"])
    p.add_argument("voltage", nargs="?", type=float, default=20.0)
    p.add_argument("current", nargs="?", type=float, default=0.0)
    p.add_argument("seconds", nargs="?", type=float, default=8.0)
    for name in ("connect", "disconnect", "reconnect"):
        sub.add_parser(name, help=f"{name} 设备")
    p = sub.add_parser("raw", help="直接调 API：raw GET /api/help")
    p.add_argument("method")
    p.add_argument("path")
    p.add_argument("body", nargs="?", default=None)
    p = sub.add_parser("login-status", help="查看扫码登录状态")
    args = ap.parse_args()

    if args.cmd == "raw":
        body = json.loads(args.body) if args.body else None
        data = call(args, args.method.upper(), args.path, body)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "login-status":
        data = call(args, "GET", "/api/login/status")
        print(json.dumps(data.get("login"), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "devices":
        data = call(args, "GET", "/api/state")
        for d in data.get("devices", []):
            print(f"- {d['id']}  {d['name']}  phase={d['phase']}  {d.get('total_power', 0):.1f}W")
        if data.get("demo"):
            print("(演示模式)")
        return 0

    st = call(args, "GET", "/api/state")
    dev = pick_device(args, st)
    dev_id = dev["id"]
    if args.cmd == "status":
        print_status(dev, args.json)
        return 0
    if args.cmd == "guard":
        print_guard(dev, args.json)
        return 0
    if args.cmd == "guard-log":
        data = call(args, "GET", f"/api/devices/{dev_id}/guard/log?limit={max(1, min(2000, args.limit))}")
        print_guard_log(data, args.json)
        return 0

    if args.cmd == "port":
        data = call(args, "POST", f"/api/devices/{dev_id}/ports/{args.port}", {"on": args.state == "on"})
    elif args.cmd == "countdown":
        data = call(args, "POST", f"/api/devices/{dev_id}/ports/{args.port}/countdown", {"minutes": args.minutes})
    elif args.cmd == "mode":
        data = call(args, "POST", f"/api/devices/{dev_id}/mode", {"mode": args.mode})
    elif args.cmd == "settings":
        data = call(args, "POST", f"/api/devices/{dev_id}/settings", parse_kv(args.pairs))
    elif args.cmd == "set":
        data = call(args, "POST", f"/api/devices/{dev_id}/props/{args.piid}", {"value": args.value})
    elif args.cmd == "guard-set":
        data = call(args, "POST", f"/api/devices/{dev_id}/guard", parse_kv(args.pairs))
    elif args.cmd == "guard-sim":
        data = call(args, "POST", f"/api/devices/{dev_id}/guard/simulate", {
            "port": args.port, "voltage": args.voltage, "current": args.current, "seconds": args.seconds,
        })
    elif args.cmd in ("connect", "disconnect", "reconnect"):
        data = call(args, "POST", f"/api/devices/{dev_id}/{args.cmd}", {})
    else:
        return 2

    new_dev = data.get("device") or {}
    if args.json:
        print(json.dumps(new_dev, ensure_ascii=False, indent=2))
    elif args.cmd in ("disconnect",):
        print(f"✔ 已断开 {new_dev.get('name')}")
    elif args.cmd in ("connect", "reconnect"):
        print(f"✔ 已请求{'连接' if args.cmd == 'connect' else '重连'}：{new_dev.get('name')}（当前 {new_dev.get('phase')}）")
    elif args.cmd == "guard-sim":
        print(f"✔ 已注入模拟读数：{args.port.upper()} {args.voltage}V / {args.current}A，持续 {args.seconds}s"
              f"（约 {new_dev.get('guard', {}).get('hold', 2)} 秒后触发切断）")
    elif args.cmd == "guard-set":
        print("✔ 防护设置已更新")
        print_guard(new_dev, False)
    else:
        print(f"✔ 已完成：{new_dev.get('name')}")
        print_status(new_dev, False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
