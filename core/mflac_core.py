#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QQ音乐加密文件（.mflac/.mgg）→ FLAC/OGG 核心库。

纯标准库 + numpy（可选）+ C 版 RC4（可选，core/bin/qmc_rc4.exe）。

密钥来源优先级（实测）：
  1. 本地密钥库（文件名 → ekey）          0 秒，不联网
  2. Hermes qq-music 插件的 musickey      0.3 秒，不开客户端
  3. QQMusic.exe -silent 读内存 cookie    2 秒（凭证坏了才走）
  4. 手工传入 ekey                         兜底
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.dirname(HERE), "data")
KEYSTORE = os.path.join(DATA_DIR, "keystore.json")
RC4_EXE = os.path.join(HERE, "bin", "qmc_rc4.exe")
QQMUSIC_CRED = os.path.expandvars(
    r"%LOCALAPPDATA%\hermes\plugins\qq-music\data\credential.json"
)
QQMUSIC_EXE_GLOBS = [
    r"C:\Program Files (x86)\Tencent\QQMusic",
    r"C:\Program Files\Tencent\QQMusic",
]

MUSICEX_TAIL = b"musicex\x00"

# --------------------------------------------------------------- TC-TEA ----
DELTA, ROUNDS, M32 = 0x9E3779B9, 16, 0xFFFFFFFF
SIMP = bytes([0x69, 0x56, 0x46, 0x38, 0x2B, 0x20, 0x15, 0x0B])
ENCV2 = b"QQMusic EncV2,Key:"
K1, K2 = b"386ZJY!@#*$%^&)(", b"**#!(#$%&^a1cZ,T"


def _rnd(v, t, k1, k2):
    return ((((v << 4) & M32) + k1) & M32) ^ ((t + v) & M32) ^ (((v >> 5) + k2) & M32)


def _tea_block(block, k):
    y, z = struct.unpack(">II", block)
    total = (DELTA * ROUNDS) & M32
    for _ in range(ROUNDS):
        z = (z - _rnd(y, total, k[2], k[3])) & M32
        y = (y - _rnd(z, total, k[0], k[1])) & M32
        total = (total - DELTA) & M32
    return struct.pack(">II", y, z)


def tea_decrypt(data: bytes, key: bytes):
    if len(key) < 16 or len(data) < 16 or len(data) % 8:
        return None
    k = list(struct.unpack(">IIII", key[:16]))
    buf = bytearray(data)
    n = len(buf)
    buf[0:8] = _tea_block(bytes(buf[0:8]), k)
    for i in range(8, n, 8):
        for j in range(8):
            buf[i + j] ^= buf[i - 8 + j]
        buf[i:i + 8] = _tea_block(bytes(buf[i:i + 8]), k)
    for i in range(8, n):
        buf[i] ^= data[i - 8]
    pad = buf[0] & 7
    start, end = 1 + pad + 2, n - 7
    if end <= start or any(buf[end:]):
        return None
    return bytes(buf[start:end])


def parse_ekey(ekey) -> bytes:
    """ekey(base64 字符串) → 主密钥原始字节。"""
    if isinstance(ekey, bytes):
        ekey = ekey.decode("ascii", "ignore")
    s = str(ekey).strip().strip("\x00")
    raw = base64.b64decode(s + "=" * ((-len(s)) % 4))
    if raw.startswith(ENCV2):
        st1 = tea_decrypt(raw[len(ENCV2):], K1)
        if st1 is None:
            raise ValueError("EncV2 第一层 TEA 失败")
        st2 = tea_decrypt(st1, K2)
        if st2 is None:
            raise ValueError("EncV2 第二层 TEA 失败")
        raw = base64.b64decode(st2.decode("latin-1"))
    if len(raw) < 8:
        raise ValueError("ekey 解码后太短")
    header, body = raw[:8], raw[8:]
    if not body:
        return header
    plain = tea_decrypt(body, bytes(
        b for pair in ((SIMP[i // 2], header[i // 2]) for i in range(0, 16, 2)) for b in pair
    ))
    return header + plain if plain is not None else raw


# ------------------------------------------------------------- 格式判定 ----
def detect(path: str) -> dict:
    size = os.path.getsize(path)
    out = {"path": path, "name": os.path.basename(path), "size": size, "kind": "unknown"}
    with open(path, "rb") as f:
        if size >= 8:
            f.seek(-8, os.SEEK_END)
            tail8 = f.read(8)
        else:
            tail8 = b""
        if tail8 == MUSICEX_TAIL:
            f.seek(-16, os.SEEK_END)
            footer_size = struct.unpack("<I", f.read(4))[0]
            out.update(kind="musicex", audio_len=size - footer_size)
            if 0 < footer_size <= 4096:
                f.seek(size - footer_size)
                meta = f.read(footer_size)
                out["songmid"] = _utf16(meta, 0x0C, 40)
                out["filename"] = _utf16(meta, 0x48, 68)
        elif size >= 4:
            f.seek(-4, os.SEEK_END)
            tail4 = f.read(4)
            if tail4 == b"QTag":
                f.seek(-8, os.SEEK_END)
                meta_len = struct.unpack(">I", f.read(4))[0]
                if 0 < meta_len < size:
                    f.seek(size - 8 - meta_len)
                    meta = f.read(meta_len)
                    ek, _, rest = meta.partition(b",")
                    out.update(kind="qtag", audio_len=size - 8 - meta_len,
                               ekey=ek.decode("ascii", "replace"))
            else:
                ks = struct.unpack("<I", tail4)[0]
                if 0 < ks <= 0x400 and ks < size:
                    f.seek(size - 4 - ks)
                    kb = f.read(ks)
                    out.update(kind="v1", audio_len=size - 4 - ks,
                               ekey=None, raw_key=base64.b64encode(kb).decode())
    return out


def _utf16(buf: bytes, offset: int, max_len: int) -> str:
    out, i = [], offset
    while i + 1 < min(offset + max_len, len(buf)):
        code = buf[i] | (buf[i + 1] << 8)
        if code == 0:
            break
        out.append(chr(code))
        i += 2
    return "".join(out)


# ------------------------------------------------------------- 密码器 ----
def _mask_at(key: bytes, offset: int) -> int:
    n = len(key)
    o = offset if offset <= 0x7FFF else offset % 0x7FFF
    idx = (o * o + 71214) % n
    rot = (idx + 4) & 7
    v = key[idx]
    return (((v << rot) & 0xFF) | (v >> rot)) & 0xFF


def _check_key(key: bytes, ct: bytes) -> bool:
    if len(key) > 300:
        return rc4_head_ok(key, ct)
    return bytes(ct[i] ^ _mask_at(key, i) for i in range(min(len(ct), 8)))[:4] == b"fLaC"


def decrypt_map(key: bytes, data: bytes) -> bytes:
    try:
        import numpy as np
    except ImportError:
        return bytes(b ^ _mask_at(key, i) for i, b in enumerate(data))
    arr = np.frombuffer(data, dtype=np.uint8).copy()
    k = np.frombuffer(key, dtype=np.uint8)
    o = np.arange(0x8000, dtype=np.int64)
    idx = (o * o + 71214) % len(key)
    rot = ((idx + 4) & 7).astype(np.uint16)
    wide = k[idx].astype(np.uint16)
    table = (((wide << rot) & 0xFF) | (wide >> rot)).astype(np.uint8)
    chunk = 1 << 22
    for start in range(0, arr.size, chunk):
        stop = min(start + chunk, arr.size)
        g = np.arange(start, stop, dtype=np.int64)
        sel = g % 0x7FFF
        if start <= 0x7FFF < stop:
            sel[0x7FFF - start] = 0x7FFF
        arr[start:stop] ^= table[sel]
    return arr.tobytes()


def _rc4_ready() -> bool:
    return os.path.exists(RC4_EXE)


def rc4_head_ok(key: bytes, ct: bytes) -> bool:
    """用 exe 解前 64 字节验证（过长 key 的判据）。"""
    if not _rc4_ready():
        return False
    with tempfile.TemporaryDirectory() as td:
        kp, ap, op = (os.path.join(td, x) for x in ("k.bin", "a.bin", "o.bin"))
        open(kp, "wb").write(key)
        open(ap, "wb").write(ct)
        try:
            subprocess.run([RC4_EXE, kp, ap, op], capture_output=True, timeout=30)
            return open(op, "rb").read(4) == b"fLaC"
        except Exception:
            return False


def decrypt_rc4(key: bytes, data: bytes) -> bytes:
    if not _rc4_ready():
        raise RuntimeError("缺少 qmc_rc4.exe（core/bin/qmc_rc4.exe）")
    with tempfile.TemporaryDirectory() as td:
        kp, ap, op = (os.path.join(td, x) for x in ("k.bin", "a.bin", "o.bin"))
        open(kp, "wb").write(key)
        open(ap, "wb").write(data)
        r = subprocess.run([RC4_EXE, kp, ap, op], capture_output=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"RC4 解密失败: {r.stderr[:200]!r}")
        return open(op, "rb").read()


# ------------------------------------------------------- 密钥来源 ①②③ ----
def keystore_load() -> dict:
    try:
        return json.loads(open(KEYSTORE, encoding="utf-8").read())
    except Exception:
        return {}


def keystore_save(d: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = KEYSTORE + ".tmp"
    open(tmp, "w", encoding="utf-8").write(json.dumps(d, ensure_ascii=False, indent=1))
    os.replace(tmp, KEYSTORE)


def keystore_put(name: str, ekey: str, extra: dict | None = None) -> None:
    d = keystore_load()
    d[name] = {"ekey": ekey, "ts": time.strftime("%Y-%m-%d %H:%M:%S"), **(extra or {})}
    keystore_save(d)


def plugin_cred() -> dict | None:
    """② qq-music 插件的 musickey（72h 有效）→ 当 cookie 用。"""
    try:
        d = json.loads(open(QQMUSIC_CRED, encoding="utf-8").read())
    except Exception:
        return None
    mk, mid = d.get("musickey"), d.get("musicid")
    if not mk or not mid:
        return None
    ct, exp = int(d.get("musickey_create_time") or 0), int(d.get("key_expires_in") or 0)
    if ct and exp and time.time() > ct + exp:
        return None
    return {"cookie": f"uin={int(mid) - 2 ** 60}; qqmusic_key={mk}; qqmusic_uin={mid}",
            "uin": str(int(mid) - 2 ** 60), "source": "插件凭证"}


# ---- ③ 客户端静默启动 + 读内存 cookie ----
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _MBI(ctypes.Structure):
    _fields_ = [("BaseAddress", ctypes.c_ulonglong), ("AllocationBase", ctypes.c_ulonglong),
                ("AllocationProtect", ctypes.c_ulong), ("PartitionId", ctypes.c_ushort),
                ("RegionSize", ctypes.c_ulonglong), ("State", ctypes.c_ulong),
                ("Protect", ctypes.c_ulong), ("Type", ctypes.c_ulong)]


def _procs(sub: str) -> list:
    psapi = ctypes.WinDLL("psapi")
    arr = (ctypes.c_ulong * 8192)()
    need = ctypes.c_ulong()
    psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(need))
    out = []
    for i in range(need.value // 4):
        pid = arr[i]
        if not pid:
            continue
        h = _k32.OpenProcess(0x0410, False, pid)
        if not h:
            continue
        buf = ctypes.create_unicode_buffer(320)
        if psapi.GetModuleBaseNameW(wt.HANDLE(h), None, buf, 320) and sub in buf.value.lower():
            out.append((pid, buf.value))
        _k32.CloseHandle(wt.HANDLE(h))
    return out


def _read_mem(pid: int, cap: int = 1_600_000_000) -> list:
    h = _k32.OpenProcess(0x0410, False, pid)
    if not h:
        return []
    chunks, addr, total, mbi = [], 0, 0, _MBI()
    while addr < 0x7FFFFFFF:
        if not _k32.VirtualQueryEx(wt.HANDLE(h), ctypes.c_void_p(addr), ctypes.byref(mbi),
                                   ctypes.sizeof(mbi)):
            break
        base, size = mbi.BaseAddress, mbi.RegionSize
        if not size:
            break
        if mbi.State == 0x1000 and not (mbi.Protect & 0x01) and not (mbi.Protect & 0x100):
            buf = ctypes.create_string_buffer(size)
            got = ctypes.c_size_t()
            if _k32.ReadProcessMemory(wt.HANDLE(h), ctypes.c_void_p(base), buf, size,
                                      ctypes.byref(got)) and got.value:
                chunks.append(buf.raw[:got.value])
                total += got.value
                if total > cap:
                    break
        addr = base + size
    _k32.CloseHandle(wt.HANDLE(h))
    return chunks


def find_qqmusic_exe() -> str | None:
    for root in QQMUSIC_EXE_GLOBS:
        if not os.path.isdir(root):
            continue
        for d in sorted(os.listdir(root), reverse=True):
            p = os.path.join(root, d, "QQMusic.exe")
            if os.path.exists(p):
                return p
    return None


def client_cookie(start: bool = True, wait: float = 15.0, status_cb=None) -> dict | None:
    """从客户端进程内存读登录 cookie；客户端没开则可选静默启动。"""
    procs = _procs("qqmusic")
    started_pid = None
    if not procs and start:
        exe = find_qqmusic_exe()
        if not exe:
            return None
        if status_cb:
            status_cb("启动 QQ音乐 客户端（静默）…")
        p = subprocess.Popen([exe, "-silent"], cwd=os.path.dirname(exe),
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        started_pid = p.pid
        t0 = time.time()
        while time.time() - t0 < wait:
            time.sleep(0.5)
            procs = _procs("qqmusic")
            if procs:
                break
    if not procs:
        return None
    cookie = None
    resume = [dict(c) for c in []]  # 占位，避免 linter 抱怨
    for _ in range(3):
        for pid, _name in procs:
            for data in _read_mem(pid):
                mk = re.search(rb"qqmusic_key=([A-Za-z0-9_\-]{20,})", data)
                mi = re.search(rb"qqmusic_uin=(\d{10,20})", data)
                gu = re.search(rb"qqmusic_guid=([0-9A-Fa-f]{32})", data)
                if mk and mi:
                    mid = mi.group(1).decode()
                    qq = str(int(mid) - 2 ** 60)
                    guid = gu.group(1).decode() if gu else ""
                    cookie = {"cookie": f"uin={qq}; qqmusic_guid={guid}; qqmusic_key="
                                        f"{mk.group(1).decode()}; qqmusic_uin={mid}",
                              "uin": qq, "source": "客户端内存", "started_pid": started_pid}
                    break
            if cookie:
                break
        if cookie:
            break
        time.sleep(1.0)
    return cookie


def stop_client_if_we_started(cookie: dict | None) -> None:
    pid = (cookie or {}).get("started_pid")
    if pid:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)


# ------------------------------------------------------------- 取 ekey ----
def _evkey(cookie: str, uin: str, songmids: list, filenames: list, guid: str = "") -> dict:
    req = {"comm": {"uin": uin, "format": "json", "ct": 24, "cv": 0, "platform": "yqq.json"},
           "req_0": {"module": "music.vkey.GetEVkey", "method": "CgiGetEVkey",
                     "param": {"guid": guid or "78A2A02C2108F5BBA6AD3688836E75DD",
                               "songmid": songmids, "filename": filenames,
                               "songtype": [0] * len(songmids), "uin": uin,
                               "loginflag": 1, "platform": "20"}}}
    url = ("https://u.y.qq.com/cgi-bin/musicu.fcg?format=json&data="
           + urllib.parse.quote(json.dumps(req)))
    r = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0", "Referer": "https://y.qq.com/", "Cookie": cookie})
    with urllib.request.urlopen(r, timeout=25) as resp:
        j = json.loads(resp.read().decode("utf-8", "replace"))
    rows = ((j.get("req_0") or {}).get("data") or {}).get("midurlinfo") or []
    out = {}
    for row in rows:
        out[row.get("filename")] = {"ekey": row.get("ekey") or "", "result": row.get("result")}
    return out


def get_ekey(songmid: str, filename: str, allow_client: bool = True,
             status_cb=None) -> tuple[str, str]:
    """返回 (ekey, 来源说明)。"""
    if not songmid or not filename:
        raise ValueError("缺少 songmid / filename（文件尾部元数据）")

    cred = plugin_cred()
    if cred:
        if status_cb:
            status_cb("用插件凭证取密钥…")
        try:
            got = _evkey(cred["cookie"], cred["uin"], [songmid], [filename])
            ek = (got.get(filename) or {}).get("ekey") or ""
            if ek:
                return ek, "插件凭证"
        except Exception:
            pass

    if allow_client:
        if status_cb:
            status_cb("客户端通道取密钥…")
        ck = client_cookie(status_cb=status_cb)
        if ck:
            try:
                got = _evkey(ck["cookie"], ck["uin"], [songmid], [filename])
                ek = (got.get(filename) or {}).get("ekey") or ""
                if ek:
                    return ek, ck["source"]
            finally:
                stop_client_if_we_started(ck)
    raise RuntimeError("取不到 ekey：插件凭证过期且客户端通道失败")


# ------------------------------------------------------------- 转换 ----
def convert(path: str, out_dir: str | None = None, overwrite: bool = False,
            allow_client: bool = True, status_cb=None) -> dict:
    t0 = time.time()
    info = detect(path)
    kind = info["kind"]
    if kind == "unknown":
        raise RuntimeError("无法识别的文件尾部（不是 musicex/QTag/V1 加密格式）")

    ekey, src = None, ""
    if kind == "musicex":
        store = keystore_load()
        hit = store.get(info["filename"])
        if hit and hit.get("ekey"):
            ekey, src = hit["ekey"], "密钥库"
        else:
            ekey, src = get_ekey(info["songmid"], info["filename"],
                                 allow_client=allow_client, status_cb=status_cb)
            keystore_put(info["filename"], ekey, {"songmid": info["songmid"]})
    else:
        ekey, src = info.get("ekey") or info.get("raw_key"), "文件内嵌"

    if not ekey:
        raise RuntimeError("没有可用密钥")

    key = parse_ekey(ekey)
    with open(path, "rb") as f:
        data = f.read(info["audio_len"])
    plain = decrypt_rc4(key, data) if len(key) > 300 else decrypt_map(key, data)
    head = plain[:4]
    if head == b"fLaC":
        ext = ".flac"
    elif head == b"OggS":
        ext = ".ogg"
    elif plain[4:8] == b"ftyp":
        ext = ".m4a"          # 全景声(.mmp4) 解出来是 MP4 容器
    else:
        raise RuntimeError(f"解密结果既不是 FLAC / Ogg / MP4（首 8 字节 {plain[:8]!r}），密钥可能不匹配")

    # 输出扩展名按**实际内容**定，不按源文件扩展名（.mgg 里其实是 Ogg Vorbis）
    base = os.path.splitext(path)[0]
    out = os.path.join(out_dir or os.path.dirname(path), os.path.basename(base) + ext)
    if os.path.exists(out) and not overwrite:
        i = 1
        while os.path.exists(f"{base} ({i}){ext}"):
            i += 1
        out = os.path.join(out_dir or os.path.dirname(path), f"{os.path.basename(base)} ({i}){ext}")
    # 防御：输出与源文件同路径（勾了「覆盖同名输出」时会出现）绝不能原地写——
    # 写完再按 source_action=delete 删源，唯一副本就没了。改写到同级 *.decoded<ext>。
    collided = os.path.abspath(out) == os.path.abspath(path)
    if collided:
        stem = os.path.join(os.path.dirname(path),
                            os.path.splitext(os.path.basename(path))[0] + ".decoded")
        out = stem + ext
        if os.path.exists(out) and not overwrite:
            i = 1
            while os.path.exists(f"{stem} ({i}){ext}"):
                i += 1
            out = f"{stem} ({i}){ext}"
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    # 先写 .part 再原子替换：中途失败不留下半截输出，也不会破坏已有文件
    tmp = out + ".part"
    try:
        with open(tmp, "wb") as f:
            f.write(plain)
        os.replace(tmp, out)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise

    res = {"ok": True, "out": out, "kind": kind, "key_source": src, "key_len": len(key),
           "cipher": "RC4" if len(key) > 300 else "Map",
           "bytes": len(plain), "elapsed": round(time.time() - t0, 1),
           "songmid": info.get("songmid"), "filename": info.get("filename")}
    if collided:
        res["out_collided_with_source"] = True
    return res


def verify(path: str) -> dict:
    """ffprobe + 全流解码校验。"""
    ffprobe = shutil.which("ffprobe")
    ffmpeg = shutil.which("ffmpeg")
    res = {"path": path, "probe_ok": False, "decode_ok": False, "info": "", "errors": ""}
    if ffprobe:
        try:
            r = subprocess.run([ffprobe, "-hide_banner", "-v", "error", "-show_entries",
                                "stream=sample_rate,channels,bits_per_raw_sample:format=duration",
                                path], capture_output=True, text=True, timeout=120)
            res["info"] = (r.stdout or "").strip().replace("\n", " ")
            res["probe_ok"] = r.returncode == 0 and "sample_rate" in res["info"]
        except Exception as e:
            res["errors"] = str(e)
    if ffmpeg:
        try:
            r = subprocess.run([ffmpeg, "-v", "error", "-i", path, "-f", "null", "-"],
                               capture_output=True, text=True, timeout=900)
            res["decode_ok"] = r.returncode == 0 and not (r.stderr or "").strip()
            res["errors"] = (res["errors"] + " " + (r.stderr or "")).strip()
        except Exception as e:
            res["errors"] = (res["errors"] + " " + str(e)).strip()
    return res


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "."
    if os.path.isdir(arg):
        for f in sorted(os.listdir(arg)):
            if f.lower().endswith((".mflac", ".mflac0", ".mgg", ".mgg1")):
                p = os.path.join(arg, f)
                d = detect(p)
                print(f"{f}\t{d['kind']}\t{d.get('songmid')}\t{d.get('filename')}")
    else:
        print(json.dumps(detect(arg), ensure_ascii=False, indent=1))
