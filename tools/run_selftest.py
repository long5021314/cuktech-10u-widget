"""开发用：用无头 Chrome（CDP）在真实时间里跑 web/_selftest.html 并取回结果。

用法（先起演示服务）：
  .venv\\Scripts\\python.exe app.py --demo --server-only --port 8794
  .venv\\Scripts\\python.exe tools/run_selftest.py [http://127.0.0.1:8794/static/_selftest.html]
退出码 0 = 全部 PASS，1 = 有 FAIL。
注意：自测假设演示服务处于初始状态，请对全新启动的演示服务运行（别先跑 test_guard_demo.py）。
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import aiohttp

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8794/static/_selftest.html"
PORT = 9333


def find_chrome() -> str:
    """找一个可用的 Chromium 内核浏览器：环境变量 CHROME_PATH → PATH → 常见安装位置（Chrome / Edge）。"""
    cands = [os.environ.get("CHROME_PATH", "")]
    cands += [shutil.which(n) or "" for n in ("chrome", "google-chrome", "chromium", "msedge")]
    cands += [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in cands:
        if c and Path(c).is_file():
            return c
    raise SystemExit("找不到 Chrome / Edge，可设置环境变量 CHROME_PATH 指向 chrome.exe")


CHROME = find_chrome()


async def main() -> int:
    prof = tempfile.mkdtemp(prefix="cuk_cdp_")
    proc = subprocess.Popen([
        CHROME, "--headless=new", "--disable-gpu", "--no-proxy-server", "--no-first-run", "--no-default-browser-check",
        f"--remote-debugging-port={PORT}", f"--user-data-dir={prof}", "--window-size=400,800", "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # 等 DevTools HTTP 接口就绪
        targets = None
        async with aiohttp.ClientSession() as s:
            for _ in range(60):
                try:
                    async with s.get(f"http://127.0.0.1:{PORT}/json") as r:
                        targets = await r.json()
                        if targets:
                            break
                except Exception:
                    pass
                await asyncio.sleep(0.25)
            if not targets:
                print("chrome devtools not ready")
                return 3
            page = next((t for t in targets if t.get("type") == "page"), targets[0])
            async with s.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                mid = 0

                async def cmd(method, params=None, timeout=20):
                    nonlocal mid
                    mid += 1
                    my = mid
                    await ws.send_json({"id": my, "method": method, "params": params or {}})
                    end = time.monotonic() + timeout
                    while time.monotonic() < end:
                        msg = await asyncio.wait_for(ws.receive_json(), timeout=timeout)
                        if msg.get("id") == my:
                            return msg
                    raise TimeoutError(method)

                await cmd("Page.enable")
                await cmd("Runtime.enable")
                await cmd("Page.navigate", {"url": URL})
                t0 = time.monotonic()
                text = ""
                while time.monotonic() - t0 < 150:
                    await asyncio.sleep(1.0)
                    r = await cmd("Runtime.evaluate", {
                        "expression": "(document.getElementById('result') ? document.getElementById('result').textContent : '') "
                                      "+ '\\n@@TITLE@@' + document.title",
                        "returnByValue": True,
                    })
                    val = r.get("result", {}).get("result", {}).get("value") or ""
                    text = val
                    if "@@TITLE@@ALLPASS" in val or "@@TITLE@@FAILED" in val:
                        break
                body = text.split("@@TITLE@@")[0]
                print(body)
                title = text.split("@@TITLE@@")[-1].strip()
                print(f"[title={title}] elapsed={time.monotonic()-t0:.1f}s")
                return 0 if title == "ALLPASS" else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
