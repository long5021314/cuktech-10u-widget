"""打包版本归档：把某个版本的 exe 存进 dist/archive/，并维护索引入口。

用法：
  .venv\\Scripts\\python.exe tools/archive_release.py --version v0.8.4 --src dist\\CuktechWidget.exe \\
      --note "本次版本的一句话说明"
  .venv\\Scripts\\python.exe tools/archive_release.py --list
  .venv\\Scripts\\python.exe tools/archive_release.py --prune 5

规则：
- 每个版本一个目录 dist/archive/<version>/：exe（保留中文名）+ release.json（md5/字节/时间/备注）；
- dist/archive/INDEX.md 每次重建，按版本号倒序列出；
- --prune N 只保留最近 N 个版本目录（默认 5），删除前会打印将删除的目录让输出可追溯；
  不会碰归档目录以外的任何文件。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARCHIVE = ROOT / "dist" / "archive"
EXE_NAME = "CuktechWidget.exe"


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ver_key(name: str) -> tuple:
    m = re.match(r"^v?(\d+(?:\.\d+)*)", name)
    if not m:
        return (0,)
    return tuple(int(x) for x in m.group(1).split("."))


def load_releases() -> list[dict]:
    out: list[dict] = []
    if not ARCHIVE.exists():
        return out
    for d in sorted(ARCHIVE.iterdir(), key=lambda p: p.name):
        if not d.is_dir():
            continue
        meta = d / "release.json"
        info = {}
        if meta.exists():
            try:
                info = json.loads(meta.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                info = {}
        exe = d / EXE_NAME
        if not exe.exists():
            cands = [p for p in d.iterdir() if p.suffix.lower() == ".exe"]
            exe = cands[0] if cands else None
        if exe is None or not exe.exists():
            continue
        out.append({
            "dir": d,
            "version": info.get("version") or d.name,
            "md5": info.get("md5") or md5_of(exe),
            "bytes": info.get("bytes") or exe.stat().st_size,
            "archived_at": info.get("archived_at") or int(exe.stat().st_mtime),
            "note": info.get("note") or "",
            "name": exe.name,
        })
    return out


def rebuild_index(releases: list[dict]) -> None:
    lines = [
        "# 历史版本归档",
        "",
        "打包产物回退点：每次发布新 exe 前把上一个版本（或当前版本）归档到这里，保留最近 5 个版本。",
        "目录结构：`dist/archive/<version>/CuktechWidget.exe`，同名 `release.json` 记录 md5 / 字节 / 备注。",
        "",
    ]
    if not releases:
        lines.append("（还没有归档版本）")
    else:
        lines += [
            "| 版本 | 时间 | 大小（字节） | md5 | 说明 |",
            "|---|---|---|---|---|",
        ]
        for r in sorted(releases, key=lambda x: (ver_key(x["version"]), x["archived_at"]), reverse=True):
            t = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["archived_at"]))
            note = str(r["note"]).replace("|", "／")
            lines.append(f"| {r['version']} | {t} | {r['bytes']:,} | `{r['md5']}` | {note} |")
    (ARCHIVE / "INDEX.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def archive(version: str, src: Path, note: str) -> Path:
    version = version.strip()
    if not re.match(r"^v?\d+(?:\.\d+)*$", version):
        raise SystemExit(f"版本号格式应类似 v0.7.0（收到 {version!r}）")
    if not src.exists():
        raise SystemExit(f"找不到源文件：{src}")
    if not src.resolve().is_relative_to(ROOT.resolve()):
        raise SystemExit(f"只归档项目目录内的文件（收到 {src}）")
    dst_dir = ARCHIVE / version
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / EXE_NAME
    if dst.resolve() == src.resolve():
        pass
    else:
        shutil.copy2(src, dst)
    meta = {
        "version": version,
        "md5": md5_of(dst),
        "bytes": dst.stat().st_size,
        "archived_at": int(time.time()),
        "note": note,
        "source": src.name,
    }
    (dst_dir / "release.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dst_dir


def prune(keep: int) -> None:
    releases = load_releases()
    if keep < 1:
        raise SystemExit("--prune 至少保留 1 个版本")
    releases.sort(key=lambda r: (ver_key(r["version"]), r["archived_at"]), reverse=True)
    for r in releases[keep:]:
        d = r["dir"].resolve()
        if ARCHIVE.resolve() not in d.parents:
            continue  # 安全兜底：只删归档目录内的子目录
        print(f"删除旧归档：{d}")
        shutil.rmtree(d, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="酷态科 10U 悬浮窗版本归档")
    ap.add_argument("--version", help="版本号，如 v0.7.0")
    ap.add_argument("--src", default=str(ROOT / "dist" / "CuktechWidget.exe"), help="要归档的 exe 路径")
    ap.add_argument("--note", default="", help="一句话说明")
    ap.add_argument("--keep", type=int, default=5, help="归档后保留最近几个版本（默认 5）")
    ap.add_argument("--list", action="store_true", help="列出已归档版本")
    ap.add_argument("--prune", type=int, metavar="N", help="只裁剪到最近 N 个版本")
    args = ap.parse_args()

    if args.list:
        for r in load_releases():
            t = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["archived_at"]))
            print(f"{r['version']:<8} {t}  {r['bytes']:>12,}  {r['md5']}  {r['note']}")
        return 0
    if args.prune is not None:
        prune(args.prune)
        rebuild_index(load_releases())
        print("已裁剪")
        return 0
    if not args.version:
        ap.print_help()
        return 2
    dst_dir = archive(args.version, Path(args.src), args.note)
    meta = json.loads((dst_dir / "release.json").read_text(encoding="utf-8"))
    print(f"已归档 {args.version} → {dst_dir}  ({meta['bytes']:,} 字节, md5 {meta['md5']})")
    prune(args.keep)
    rebuild_index(load_releases())
    return 0


if __name__ == "__main__":
    sys.exit(main())
