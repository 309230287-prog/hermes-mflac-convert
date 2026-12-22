"""批量下载内核（解密插件侧）。取歌走 qq-music 插件的 runner，落盘与状态归本插件。

由一个 JSON 配置文件驱动：
  data/batch/config.json
    {
      "list_text": "歌名 - 歌手\\n...",   // 或 list_path 指向 txt
      "list_path": "",
      "out_dir": "D:\\\\Users\\\\weis\\\\Music\\\\VipSongsDownload",
      "chain": ["master", "atmos", "flac"],   // 音质优先顺序
      "delay_s": 2.5,                          // 每首之间间隔（风控保护）
      "min_free_gb": 5,
      "limit": 0
    }

运行期状态：
  data/batch/state.json    阶段/计数/当前曲目（前端轮询）
  data/batch/items.jsonl   逐首结果（断点续跑依据）
  data/batch/control.json  {"action": "pause"|"resume"|"stop"}（运行中每首检查一次）

用法：
  python batch_dl.py --config <config.json>
  python batch_dl.py --config <config.json> --dry-run     # 只解析清单，不搜索不下载
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

# ── 环境自净（本文件每次运行都重新加载，改这里不需要重启网关）─────────────
# 网关进程常带 PYTHONPATH 指向 Hermes 自己的 site-packages，解释器启动时会把它
# 排到 venv 之前，导致 qqmusic_api 拿错 pydantic（ArgsKwargs ImportError）。
_polluted = os.environ.get("PYTHONPATH", "")
for _k in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
    os.environ.pop(_k, None)
_BAD_MARKS = ("\\hermes\\installs", "/hermes/installs", "hermes-agent\\.venv", "hermes-agent/.venv")
sys.path = [p for p in sys.path if not any(m in p for m in _BAD_MARKS)]

# 取歌依赖 qq-music 插件的 runner（credential.json + qqmusic_api 都在那边），
# 本插件只负责“批量下载 + 归档”，不重复实现登录。
QQ_RUNNER = Path(r"C:\Users\weis\AppData\Local\hermes\plugins\qq-music\runner")
if not QQ_RUNNER.exists():
    QQ_RUNNER = Path(r"D:\Users\weis\Desktop\项目\qq-music-plugin\runner")
sys.path.insert(0, str(QQ_RUNNER))

import api as R  # noqa: E402  load_cred / song_row
from qqmusic_api import Client  # noqa: E402
from qqmusic_api.modules.song import SongFileInfo, SongFileType  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "data" / "batch"
STATE = DATA / "state.json"
ITEMS = DATA / "items.jsonl"
CONTROL = DATA / "control.json"
CONFIG = DATA / "config.json"

QTYPE = {
    "master": SongFileType.MASTER,
    "atmos": SongFileType.ATMOS_2,
    "atmos51": SongFileType.ATMOS_51,
    "atmos71": SongFileType.ATMOS_71,
    "flac": SongFileType.FLAC,
    "320": SongFileType.MP3_320,
    "128": SongFileType.MP3_128,
}
QNAME = {"master": "臻品母带", "atmos": "臻品全景声", "atmos51": "全景声5.1",
         "atmos71": "全景声7.1", "flac": "无损", "320": "320k", "128": "128k"}
QDIR = {"master": "01_臻品母带", "atmos": "02_臻品全景声", "atmos51": "02_臻品全景声",
        "atmos71": "02_臻品全景声", "flac": "03_无损FLAC", "320": "04_MP3_320", "128": "05_MP3_128"}
CDN = "https://ws.stream.qqmusic.qq.com/"
BAD = re.compile(r'[\\/:*?"<>|\r\n\t]')


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def norm(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[（(【\[].*?[）)】\]]", "", s)
    return re.sub(r"[\s\-_'’\"·,，.。!！?？&+/]", "", s)


def split_line(line: str):
    if " - " in line:
        t, a = line.split(" - ", 1)
    elif "-" in line:
        t, a = line.rsplit("-", 1)
    else:
        t, a = line, ""
    return t.strip(), a.strip()


def score(cand: dict, title: str, artist: str) -> float:
    ct, ca = norm(cand.get("title") or cand.get("name") or ""), norm(cand.get("singer") or "")
    nt, na = norm(title), norm(artist)
    s = 0.0
    if ct == nt:
        s += 10
    elif nt and (nt in ct or ct in nt):
        s += 6
    elif norm(cand.get("name") or "") == nt:
        s += 8
    else:
        s += 4 * len(set(nt) & set(ct)) / max(1, len(nt))
    first = norm(artist.split("/")[0].strip())
    if first and ca:
        s += 6 if (first in ca or ca in first) else 3 * len(set(first) & set(ca)) / max(1, len(first))
    return s


def write_state(**kw) -> None:
    cur = {"updated": now()}
    if STATE.exists():
        try:
            cur.update(json.loads(STATE.read_text(encoding="utf-8")))
        except Exception:
            pass
    cur.update(kw)
    cur["updated"] = now()
    DATA.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")


def read_control() -> dict:
    try:
        return json.loads(CONTROL.read_text(encoding="utf-8"))
    except Exception:
        return {}


def load_done() -> dict:
    done = {}
    if ITEMS.exists():
        for line in ITEMS.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            done[row.get("line", "")] = row
    return done


def find_existing(out: Path, name: str):
    for sub in set(QDIR.values()):
        p = out / sub / name
        if p.exists():
            return p
    p = out / name
    return p if p.exists() else None


def free_gb(p: Path) -> float:
    try:
        return shutil.disk_usage(p).free / 1073741824
    except Exception:
        return 999.0


async def resolve(c, mid: str, chain: list[str]):
    tried = []
    for q in chain:
        ft = QTYPE.get(q)
        if ft is None:
            continue
        try:
            r = await c.song.get_song_urls([SongFileInfo(mid=mid, file_type=ft)])
        except Exception as e:
            tried.append(f"{q}:err({type(e).__name__})")
            continue
        data = getattr(r, "data", None) or getattr(r, "urls", None) or r
        pick = None
        for x in (data if isinstance(data, list) else []):
            purl = getattr(x, "purl", None) or getattr(x, "url", None) or ""
            vkey = getattr(x, "vkey", None) or ""
            if purl:
                pick = purl + vkey if purl.startswith("http") else CDN + purl.lstrip("/") + vkey
                break
        tried.append(f"{q}:{'ok' if pick else 'no'}")
        if pick:
            return q, pick, tried
    return None, None, tried


async def fetch(url: str, dest: Path, tries: int = 3) -> int:
    import urllib.request
    last = None
    for attempt in range(1, tries + 1):
        part = dest.with_suffix(dest.suffix + ".part")
        n = 0
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) QQMusic/9.0",
                "Referer": "https://y.qq.com/"})
            with urllib.request.urlopen(req, timeout=900) as r, open(part, "wb") as f:
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
                    n += len(b)
            if n < 50_000:
                raise RuntimeError(f"文件过小 {n}B")
            head = open(part, "rb").read(4)
            if head != b"fLaC" and not head.startswith(b"ID3"):
                raise RuntimeError(f"非音频头 {head!r}")
            part.replace(dest)
            return n
        except Exception as e:
            last = e
            part.unlink(missing_ok=True)
            if attempt < tries:
                time.sleep(2.0 * attempt)
    raise last if last else RuntimeError("下载失败")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(CONFIG))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    out = Path(cfg.get("out_dir") or r"D:\Users\weis\Music\VipSongsDownload")
    chain = [q for q in (cfg.get("chain") or ["master", "atmos", "flac"]) if q in QTYPE]
    delay = float(cfg.get("delay_s") or 2.5)
    min_free = float(cfg.get("min_free_gb") or 5)
    limit = int(cfg.get("limit") or 0)

    text = cfg.get("list_text") or ""
    if not text and cfg.get("list_path"):
        text = Path(cfg["list_path"]).read_text(encoding="utf-8-sig", errors="replace")
    lines = [l.strip().lstrip("\ufeff") for l in text.splitlines() if l.strip()]
    if limit:
        lines = lines[:limit]

    DATA.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    CONTROL.write_text("{}", encoding="utf-8")

    if args.dry_run:
        print(json.dumps({"ok": True, "lines": len(lines), "sample": lines[:3],
                          "out_dir": str(out), "chain": chain}, ensure_ascii=False))
        return 0

    done = load_done()
    write_state(phase="planning", total=len(lines), done=0, ok=0, miss=0, err=0,
                skip=0, current="", out_dir=str(out), chain=chain,
                started=now(), message=f"开始：{len(lines)} 首")

    ok = miss = err = skip = 0
    nbytes = 0
    cred = R.load_cred()

    async with Client(credential=cred) as c:
        for i, line in enumerate(lines, 1):
            ctrl = read_control().get("action")
            if ctrl == "stop":
                write_state(phase="stopped", message="已停止")
                break
            while ctrl == "pause":
                write_state(phase="paused", message="已暂停")
                time.sleep(1.5)
                ctrl = read_control().get("action")
                if ctrl in ("resume", None):
                    write_state(phase="downloading", message="继续")
                    break
                if ctrl == "stop":
                    break

            prev = done.get(line)
            if prev and prev.get("status") == "ok" and find_existing(out, prev.get("file") or ""):
                skip += 1
                write_state(done=i, ok=ok, miss=miss, err=err, skip=skip, current=line)
                continue

            if free_gb(out) < min_free:
                write_state(phase="stopped", message=f"磁盘剩余 {free_gb(out):.1f}GB 低于保护线，已停")
                break

            title, artist = split_line(line)
            row = {"i": i, "line": line, "title": "", "singer": "", "mid": "",
                   "quality": "", "file": "", "bytes": 0, "status": "", "note": "", "at": now()}
            try:
                sr = await c.search.general_search(f"{title} {artist.split('/')[0].strip()}".strip(),
                                                   page=1, num=8)
                items = [R.song_row(x) for x in ((getattr(getattr(sr, "song", None), "items", None)) or [])]
                if not items:
                    raise RuntimeError("搜不到")
                items.sort(key=lambda x: -score(x, title, artist))
                best = items[0]
                row.update(title=best.get("title") or best.get("name") or "",
                           singer=best.get("singer") or "", mid=best.get("mid") or "")
                q, url, tried = await resolve(c, row["mid"], chain)
                if not url:
                    row.update(status="miss", note="无可用音质：" + ",".join(tried))
                    miss += 1
                else:
                    safe = BAD.sub("_", f"{i:03d}_{row['title']} - {row['singer']}")[:120]
                    qdir = out / QDIR.get(q, "09_其他")
                    qdir.mkdir(parents=True, exist_ok=True)
                    dest = qdir / f"{safe}.flac"
                    if dest.exists():
                        row.update(quality=q, file=dest.name, bytes=dest.stat().st_size,
                                   status="ok", note="已存在")
                    else:
                        n = await fetch(url, dest)
                        row.update(quality=q, file=dest.name, bytes=n, status="ok")
                        nbytes += n
                    ok += 1
            except Exception as e:
                msg = str(e)[:150]
                row.update(status="miss" if "搜不到" in msg else "err", note=msg)
                (miss := miss) if "搜不到" in msg else None
                if row["status"] == "miss":
                    miss += 1
                else:
                    err += 1

            with open(ITEMS, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            write_state(done=i, ok=ok, miss=miss, err=err, skip=skip,
                        current=f"{row['title']} - {row['singer']}" if row["title"] else line,
                        quality=row.get("quality") or "",
                        bytes=nbytes, message=f"#{i} {row['status']} {QNAME.get(row.get('quality'), '')}")
            time.sleep(delay)

    write_state(phase="done", ok=ok, miss=miss, err=err, skip=skip, bytes=nbytes,
                message=f"结束：成功 {ok}，无音源 {miss}，失败 {err}，跳过 {skip}")
    return 0


if __name__ == "__main__":
    import asyncio
    sys.exit(asyncio.run(main()))
