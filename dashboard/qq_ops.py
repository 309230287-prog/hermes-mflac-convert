"""搜索 / 品质探测 / 建歌单 —— 一个进程内做完，避免每行歌名都起一个子进程。

用 runner 的 venv 跑（要 qqmusic_api）：
  <runner>/.venv/Scripts/python.exe -X utf8 dashboard/qq_ops.py --config cfg.json

config.json:
  {"op": "search",   "queries": ["歌名 - 歌手", ...], "top": 1}
  {"op": "probe",    "mids": ["00262GDA2fW2H3", ...]}
  {"op": "playlist", "mids": [...], "name": "20261222_20首"}

结果写到 config 里的 "out" 路径（没有就打印到 stdout）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

# ── 环境自净（同 archive_watch）──────────────────────────────────────────
for _k in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
    os.environ.pop(_k, None)
_BAD = ("\\hermes\\installs", "/hermes/installs", "hermes-agent\\.venv", "hermes-agent/.venv")
sys.path = [p for p in sys.path if not any(m in p for m in _BAD)]

ROOT = Path(__file__).resolve().parent.parent
RUNNER = Path(r"C:\Users\weis\AppData\Local\hermes\plugins\qq-music\runner")
sys.path.insert(0, str(RUNNER))


# ---------------------------------------------------------------- 匹配打分 ----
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
    ct = norm(cand.get("title") or cand.get("name") or "")
    ca = norm(cand.get("singer") or "")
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



def confident(cand: dict, title: str, artist: str) -> bool:
    """标题与歌手都对得上才算命中，避免"xyz"撞上"XY&Z"这种误配。"""
    ct = norm(cand.get("title") or cand.get("name") or "")
    ca = norm(cand.get("singer") or "")
    nt, na = norm(title), norm(artist)
    if not ct or not nt:
        return False
    first = norm(artist.split("/")[0].strip())
    same_title = (ct == nt)
    title_in = bool(nt) and (nt in ct or ct in nt) and min(len(nt), len(ct)) >= 4
    if not same_title and not title_in:
        return False
    if not na:                       # 用户只给了歌名 → 必须标题完全相同
        return same_title
    artist_ok = (first in ca) or (ca in first) or (na in ca) or (ca in na)
    return artist_ok

def row(it) -> dict:
    singers = getattr(it, "singer", None) or []
    try:
        names = " / ".join([getattr(x, "name", "") for x in singers if getattr(x, "name", "")])
    except Exception:
        names = getattr(it, "singer", "") or ""
    return {
        "mid": getattr(it, "mid", None),
        "id": getattr(it, "id", None),
        "title": getattr(it, "title", None) or getattr(it, "name", None),
        "singer": names or (getattr(it, "singer", "") or ""),
        "album": getattr(getattr(it, "album", None), "name", None) or "",
        "interval": getattr(it, "interval", 0) or 0,
    }



def bump(cfg: dict, done: int, total: int, message: str = "") -> None:
    """把进度写到 cfg["progress"]，前端轮询用。"""
    p = cfg.get("progress")
    if not p:
        return
    try:
        Path(p).write_text(json.dumps({"done": done, "total": total, "message": message},
                                      ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass

# ------------------------------------------------------------------- 三个操作 ----
async def do_search(c, cfg: dict) -> dict:
    queries = cfg.get("queries") or []
    top = int(cfg.get("top") or 1)
    out = []
    for i, q in enumerate(queries, 1):
        title, artist = split_line(q)
        kw = f"{title} {artist}".strip()
        try:
            r = await c.search.general_search(kw, page=1, num=max(10, top * 3))
            items = getattr(getattr(r, "song", None), "items", []) or []
            cands = [row(x) for x in items]
            cands.sort(key=lambda x: score(x, title, artist), reverse=True)
            best = cands[:top]
            top1 = best[0] if best else None
            ok = bool(top1) and confident(top1, title, artist)
            out.append({"line": q, "title": title, "artist": artist,
                        "found": ok, "candidates": best,
                        "mid": (top1["mid"] if ok else None),
                        "hit": (top1 if ok else None),
                        "guess": (top1 if (top1 and not ok) else None)})
        except Exception as e:
            out.append({"line": q, "title": title, "artist": artist, "found": False,
                        "error": f"{type(e).__name__}: {e}", "candidates": []})
        if i % 5 == 0 or i == len(queries):
            bump(cfg, i, len(queries), f"搜索中 {i}/{len(queries)}")
            print(f"  搜索进度 {i}/{len(queries)}", flush=True)
    return {"ok": True, "rows": out}


async def do_probe(c, cfg: dict) -> dict:
    from qqmusic_api.modules.song import SongFileInfo, SongFileType

    mids = cfg.get("mids") or []
    grades = [("master", SongFileType.MASTER), ("atmos", SongFileType.ATMOS_2), ("flac", SongFileType.FLAC)]
    out = {}
    for i, mid in enumerate(mids, 1):
        avail, best = [], None
        for q, ft in grades:
            try:
                r = await c.song.get_song_urls([SongFileInfo(mid=mid, file_type=ft)])
                data = getattr(r, "data", None) or getattr(r, "urls", None) or r
                ok = any((getattr(x, "purl", None) or getattr(x, "url", None)) for x in (data if isinstance(data, list) else []))
                if ok:
                    avail.append(q)
                    if best is None:
                        best = q
            except Exception:
                pass
        out[mid] = {"available": avail, "best": best}
        if i % 5 == 0 or i == len(mids):
            bump(cfg, i, len(mids), f"探测中 {i}/{len(mids)}")
            print(f"  探测进度 {i}/{len(mids)}", flush=True)
        await asyncio.sleep(0.3)
    return {"ok": True, "probe": out}


async def _find_by_name(c, name: str, prefer_dirid=None, prefer_tid=None):
    """按标题找 (dirid, tid)。

    优先取 create() 刚返回的 dirid/tid；否则不盲取第一个，而是取 songnum 最小
    （通常就是刚建的新歌单）的那个，避免读到同名旧歌单。
    """
    hits = []
    try:
        import api as R
        cred = R.load_cred()
        r = await c.user.get_created_songlist(int(cred.musicid), credential=cred)
        hits = [p for p in (getattr(r, "playlists", None) or [])
                if (getattr(p, "title", "") or "") == name]
    except Exception as e:
        print(f"  查歌单列表失败：{type(e).__name__}: {e}", flush=True)
        return None, None
    if not hits:
        return None, None
    for p in hits:
        d, t = getattr(p, "dirid", None), getattr(p, "id", None)
        if (prefer_dirid and d == prefer_dirid) or (prefer_tid and t == prefer_tid):
            return d, t

    def _songnum(p):
        v = getattr(p, "songnum", None)
        return v if isinstance(v, int) else 0

    # songnum 最小者优先；同样空时取 dirid 大的（更像后建的新项）
    p = sorted(hits, key=lambda x: (_songnum(x), -int(getattr(x, "dirid", 0) or 0)))[0]
    return getattr(p, "dirid", None), getattr(p, "id", None)


async def _read_songs(c, tid: int, dirid: int | None = None, num: int = 50, max_pages: int = 40):
    """翻页读完歌单，返回 (歌曲 id 列表, 服务端 total)；读失败返回 (None, -1)。

    get_detail 是分页接口（num=每页条数、page=页码）：只读一页会把 100 首的歌单
    永远读成 50 首，进而误判"没加完"并重发。
    """
    ids, total = [], -1
    try:
        for page in range(1, max_pages + 1):
            kw = {"num": num, "page": page}
            if dirid:
                kw["dirid"] = dirid
            d = await c.songlist.get_detail(tid, **kw)
            page_ids = [int(x.id) for x in (getattr(d, "songs", None) or [])
                        if getattr(x, "id", None) is not None]
            ids.extend(page_ids)
            t = getattr(d, "total", None)
            if isinstance(t, int) and t >= 0:
                total = t
            if len(page_ids) < num:
                break
            if total >= 0 and len(ids) >= total:
                break
        # 去重（按出现顺序），防止翻页期间服务端插入导致重复计数
        seen, uniq = set(), []
        for i in ids:
            if i not in seen:
                seen.add(i)
                uniq.append(i)
        return uniq, (total if total >= 0 else len(uniq))
    except Exception as e:
        print(f"  读回歌单失败：{type(e).__name__}: {e}", flush=True)
        return None, -1


async def do_playlist(c, cfg: dict) -> dict:
    # 注意：add_songs 要的是**数字歌曲 id**（不是 mid），传 mid 会静默失败
    ids = [int(x) for x in (cfg.get("ids") or []) if str(x).strip().isdigit()]
    name = (cfg.get("name") or time.strftime("%Y%m%d") + f"_{len(ids)}首").strip()
    if not ids:
        return {"ok": False, "error": "没有可加入的歌曲（ids 为空）"}

    # 同名歌单自动加 _2、_3 …（能查到列表时）
    existing = set()
    try:
        import api as R
        cred = R.load_cred()
        rr = await c.user.get_created_songlist(int(cred.musicid), credential=cred)
        for it in (getattr(rr, "playlists", None) or []):
            t = getattr(it, "title", None)
            if t:
                existing.add(t)
    except Exception as e:
        print(f"  读取现有歌单名失败（不影响建歌单）：{type(e).__name__}: {e}", flush=True)
    final = name
    n = 2
    while final in existing:
        final = f"{name}_{n}"
        n += 1

    r = await c.songlist.create(final)
    dirid = int(getattr(r, "dirid", 0) or 0)
    tid = int(getattr(r, "id", 0) or 0)
    print(f"  建歌单「{final}」→ dirid={dirid} tid={tid}", flush=True)
    if not dirid:
        return {"ok": False, "error": f"建歌单失败 retCode={getattr(r, 'retCode', '?')}"}

    # 以 create() 返回的 dirid/tid 为准，不再一建完就按名字回查（同名旧歌单会顶包）
    read_ids, _total = await _read_songs(c, tid, dirid or None)
    count_before = len(read_ids) if read_ids is not None else 0
    if read_ids is None:
        print("  建歌单后首轮读回失败：照常尝试加歌，加完再判定", flush=True)
        read_ids = []

    requested = len(ids)
    add_failed = False
    for attempt in range(3):
        have = set(read_ids)
        missing = [i for i in ids if i not in have]
        if not missing:
            break
        add_failed = False
        for i in range(0, len(missing), 100):
            chunk = [(x, 1) for x in missing[i:i + 100]]
            try:
                ok = await c.songlist.add_songs(dirid, chunk, tid=tid)
                if not ok:
                    add_failed = True
            except Exception as e:
                add_failed = True
                print(f"  加歌 {i + 1}-{i + len(chunk)} 异常：{type(e).__name__}: {e}", flush=True)
            await asyncio.sleep(1.0)
        before = len(read_ids)
        read_ids, _total = await _read_songs(c, tid, dirid or None)
        if read_ids is None:
            # 读回失败 ≠ 没加进去：不要因此再 add 一遍，直接带 error 返回
            return {"ok": False, "name": final, "dirid": dirid, "tid": tid,
                    "added": 0, "requested": requested, "added_now": 0,
                    "error": "加歌后读回歌单失败（网络/接口异常），未重试加歌，请稍后「核对服务端」"}
        print(f"  第 {attempt + 1} 轮补 {len(missing)} 首后读回 {len(read_ids)} 首（上轮 {before} 首）",
              flush=True)
        if len(read_ids) >= requested:
            break
        if add_failed or len(read_ids) <= before:
            # 数量不增：dirid 可能被回收，按名字重新定位（优先 create 的 dirid/tid）
            ld, lt = await _find_by_name(c, final, dirid, tid)
            if ld and (ld != dirid or (lt and lt != tid)):
                dirid, tid = ld, (lt or tid)
                again, _ = await _read_songs(c, tid, dirid or None)
                if again is not None:
                    read_ids = again
                print(f"  重新定位歌单 → dirid={dirid} tid={tid}", flush=True)
            await asyncio.sleep(2)

    added = len(read_ids)
    delta = added - count_before
    complete = added >= requested
    error = None
    if added <= 0:
        error = "歌加不进去（服务端读回 0 首），可能遇到 dirid 回收，建议重试一次"
    elif delta <= 0:
        error = f"服务端歌单里读到 {added} 首，但本次没有读回新增（加歌未生效），请核对歌单"
    return {"ok": added > 0 and delta > 0, "partial": 0 < added < requested,
            "complete": complete, "name": final, "dirid": dirid, "tid": tid,
            "added": added, "requested": requested, "added_now": delta,
            "count_before": count_before, "error": error}


async def do_check(c, cfg: dict) -> dict:
    """按歌单名查服务端：返回 dirid / tid / 真实歌曲数。前端「核对服务端」用。"""
    name = (cfg.get("name") or "").strip()
    import api as R
    cred = R.load_cred()
    r = await c.user.get_created_songlist(int(cred.musicid), credential=cred)
    hits = []
    for p in (getattr(r, "playlists", None) or []):
        t = getattr(p, "title", "") or ""
        if name and name not in t and not (cfg.get("all")):
            continue
        hits.append({"name": t, "dirid": getattr(p, "dirid", None),
                     "tid": getattr(p, "id", None), "songnum": getattr(p, "songnum", None)})
    exact = next((h for h in hits if h["name"] == name), None)
    return {"ok": True, "found": bool(exact), "exact": exact, "all": hits}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    args = ap.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    op = cfg.get("op")

    import api as R                      # noqa: E402  runner 的凭证读取
    from qqmusic_api import Client       # noqa: E402

    cred = R.load_cred()
    if cred is None:
        return _emit(cfg, {"ok": False, "error": "没有登录凭证，先去播放插件扫码登录"})

    async with Client(credential=cred) as c:
        if op == "search":
            res = await do_search(c, cfg)
        elif op == "probe":
            res = await do_probe(c, cfg)
        elif op == "playlist":
            res = await do_playlist(c, cfg)
        elif op == "check":
            res = await do_check(c, cfg)
        else:
            res = {"ok": False, "error": f"未知操作 {op}"}
    return _emit(cfg, res)


def _emit(cfg: dict, res: dict) -> int:
    out = cfg.get("out")
    text = json.dumps(res, ensure_ascii=False)
    if out:
        Path(out).write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
