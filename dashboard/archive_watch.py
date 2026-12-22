"""客户端下载 → 自动解密：只处理"需要解密的"，解完把原件收走。

规则（与用户确认）：
  * 扫到 .mflac / .mgg / .mmp4 才解密，已经解好的 .flac 不碰；
  * 解出来的文件放到   <下载目录>\\解码\\   同名 .flac / .ogg / .m4a；
  * 原加密文件移到     <下载目录>\\加密原件\\  保留不删；
  * overwrite=True 时同名直接覆盖，否则自动加 (1)(2)。

用法：
  python dashboard/archive_watch.py --config cfg.json [--once]
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import shutil
import sys
import time
from pathlib import Path

# ── 环境自净：本文件每次运行都重新加载，改这里不需要重启网关 ──────────────
_polluted = os.environ.get("PYTHONPATH", "")
for _k in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
    os.environ.pop(_k, None)
_BAD_MARKS = ("\\hermes\\installs", "/hermes/installs", "hermes-agent\\.venv", "hermes-agent/.venv")
sys.path = [p for p in sys.path if not any(m in p for m in _BAD_MARKS)]

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import mflac_core as C  # noqa: E402

DATA = ROOT / "data" / "archive"
STATE = DATA / "state.json"
ITEMS = DATA / "items.jsonl"
SEEN = DATA / "seen.json"
LOG = DATA / "watch.log"
LOCK = DATA / "watch.lock"   # 由 plugin_api /archive/start 写入；watcher 退出时删掉自己的锁

# 客户端会下的加密扩展名
ENC_EXTS = {
    ".mflac", ".mflac0", ".mflac1", ".mflaca", ".mflach", ".mflacl", ".mflacm",
    ".mgg", ".mgg0", ".mgg1", ".mgga", ".mggh", ".mggl", ".mggm",
    ".mmp4", ".qmcflac", ".qmcogg", ".qmc0", ".qmc3",
}
# 这些子目录不扫（避免把刚解出来的、和收起来的原件又处理一遍）
SKIP_DIRS = {"解码", "加密原件", "归档"}


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def cleanup_lock() -> None:
    """退出（正常/异常/被 STOP）时删锁；只删属于自己的锁，避免干掉刚重启的新实例。"""
    try:
        d = json.loads(LOCK.read_text(encoding="utf-8"))
        if int(d.get("pid") or 0) != os.getpid():
            return
    except Exception:
        return
    try:
        LOCK.unlink()
    except OSError:
        pass


def read_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_state(**kw) -> None:
    st = read_state()
    st.update(kw)
    st["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def load_seen() -> dict:
    try:
        return json.loads(SEEN.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_seen(d: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = SEEN.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    tmp.replace(SEEN)


def append_item(item: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with open(ITEMS, "a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")


def scan(root: Path) -> list[Path]:
    """只找需要解密的加密文件，跳过 解码/加密原件/归档。"""
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            p = Path(dirpath) / fn
            if p.suffix.lower() in ENC_EXTS:
                hits.append(p)
    return sorted(hits, key=lambda x: x.stat().st_mtime)


def process_one(path: Path, decode_dir: Path, orig_dir: Path, overwrite: bool) -> dict:
    info = C.detect(str(path))
    res = C.convert(str(path), out_dir=str(decode_dir), overwrite=overwrite, allow_client=True)
    out = Path(res["out"])
    probe = C.verify(str(out))

    # 原件收进 加密原件（不删）
    dest_src = orig_dir / path.name
    if dest_src.exists():
        dest_src = orig_dir / f"{path.stem}_{int(time.time()) % 100000}{path.suffix}"
    shutil.move(str(path), str(dest_src))

    return {
        "src": path.name, "status": "ok" if probe.get("probe_ok", True) else "warn",
        "format": out.suffix.lstrip(".").upper() or "?", "out": str(out),
        "orig": str(dest_src), "bytes": res.get("bytes", 0),
        "key_source": res.get("key_source", ""), "probe": probe.get("info", ""),
        "verify_ok": bool(probe.get("decode_ok")), "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--settle", type=float, default=5.0, help="文件静置多少秒才处理")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    watch = Path(cfg["watch_dir"])
    decode_dir = Path(cfg.get("decode_dir") or (watch / "解码"))
    orig_dir = Path(cfg.get("orig_dir") or (watch / "加密原件"))
    overwrite = bool(cfg.get("overwrite", False))
    interval = float(cfg.get("interval", 15))
    total = int(cfg.get("total", 0))
    decode_dir.mkdir(parents=True, exist_ok=True)
    orig_dir.mkdir(parents=True, exist_ok=True)

    log(f"启动：{watch} → 解码到 {decode_dir}（原件收进 {orig_dir}，覆盖={overwrite}）")
    atexit.register(cleanup_lock)   # 正常退出/异常退出/收到 STOP 都删自己的锁
    seen = load_seen()
    hist: dict[str, int] = {}
    retry: dict[str, int] = {}
    retry_size: dict[str, int] = {}   # retry 计数对应的文件大小；重新下载后从 0 重新计
    done = sum(1 for v in seen.values() if v.get("status") == "ok")
    # failed = 唯一失败文件数（同一文件重复失败只算 1）
    failed_keys = {k for k, v in seen.items() if v.get("status") == "err"}
    failed = len(failed_keys)
    pending0 = len(scan(watch))
    write_state(running=True, pid=os.getpid(), watch_pid=os.getpid(),
                watch_dir=str(watch), decode_dir=str(decode_dir),
                orig_dir=str(orig_dir), overwrite=overwrite, total=total, done=done,
                pending=pending0, landed=done + pending0,
                failed=failed, remaining=max(0, total - (done + pending0)), current="",
                started_at=time.strftime("%Y-%m-%d %H:%M:%S"), message="监视中")

    settle_s = args.settle
    stop_flag = DATA / "STOP"

    while True:
        if stop_flag.exists():
            stop_flag.unlink(missing_ok=True)
            log("收到停止指令，退出")
            write_state(running=False, current="", message="已停止")
            return 0
        try:
            files = scan(watch)
            # 实时计数：pending=已落地但还没解密；landed=已落地总数；remaining=客户端还没下完的
            pending_n = len(files)
            landed = done + pending_n
            write_state(pending=pending_n, landed=landed,
                        remaining=max(0, total - landed) if total else 0)
            for f in files:
                key = str(f)
                if not f.exists():
                    continue
                try:
                    size = f.stat().st_size
                    mt = f.stat().st_mtime
                except OSError:
                    continue
                prev = seen.get(key)
                if prev and prev.get("size") == size and prev.get("status") in ("ok", "err"):
                    # 成功过 / 已放弃（终态）且文件没变：直接跳过。
                    # err 终态尤其重要：以前这里只跳过 ok，失败文件会每 interval 重试一次，
                    # items.jsonl 无限追加、failed 无限增长。
                    continue
                if time.time() - mt < settle_s:      # 还在写
                    continue
                if not args.once and hist.get(key) != size:
                    hist[key] = size
                    continue
                hist[key] = size

                write_state(current=f.name, message="解密中")
                try:
                    item = process_one(f, decode_dir, orig_dir, overwrite)
                    item["size"] = size
                    append_item(item)
                    seen[key] = {"size": size, "status": "ok", "format": item["format"],
                                 "out": item["out"], "orig": item["orig"], "ts": item["ts"]}
                    save_seen(seen)
                    done += 1
                    failed_keys.discard(key)
                    failed = len(failed_keys)
                    log(f"✓ {item['src']} → 解码/{Path(item['out']).name} "
                        f"({item['bytes'] / 1048576:.1f}MB, 密钥={item['key_source']})")
                    pending_left = len(scan(watch))
                    write_state(done=done, failed=failed, pending=pending_left,
                                landed=done + pending_left,
                                remaining=max(0, total - (done + pending_left)) if total else 0,
                                current="")
                except Exception as e:
                    if retry_size.get(key) != size:
                        # 文件大小变了（客户端重新下载）→ 这个大小的重试从 0 开始
                        retry_size[key] = size
                        retry[key] = 0
                    retry[key] = retry.get(key, 0) + 1
                    msg = f"{type(e).__name__}: {e}"
                    log(f"✗ {f.name} 失败({retry[key]}): {msg}")
                    if retry[key] >= 3:
                        seen[key] = {"size": size, "status": "err", "error": msg,
                                     "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
                        failed_keys.add(key)
                        failed = len(failed_keys)
                        save_seen(seen)
                        write_state(failed=failed, current="")
                        append_item({"src": f.name, "status": "err", "error": msg,
                                     "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
                        log(f"已放弃（终态）：{f.name}（失败 {retry[key]} 次；"
                            f"文件大小不变就不再重试，客户端重新下载后会自动再试）")
                    else:
                        hist.pop(key, None)
                        save_seen(seen)
                        write_state(current="")
        except Exception as e:
            log(f"扫描异常: {type(e).__name__}: {e}")
            write_state(current="", message=f"扫描异常：{type(e).__name__}: {e}")

        if args.once:
            write_state(running=False, current="", message="单轮扫描完成")
            log(f"单轮完成：成功累计 {done}，失败 {failed}")
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
