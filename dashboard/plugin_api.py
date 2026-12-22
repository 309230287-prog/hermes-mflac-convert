"""/api/plugins/mflac-convert/* 路由。

真正的转换逻辑在 core/mflac_core.py（纯标准库 + numpy + C 版 RC4）。
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "core"))

import mflac_core as C  # noqa: E402

router = APIRouter()

AUDIO_EXT = (".mflac", ".mflac0", ".mflach", ".mgg", ".mgg1", ".mggl", ".qmcflac", ".qmcogg")


class ScanIn(BaseModel):
    path: str | None = None
    paths: list[str] | None = None


class PickIn(BaseModel):
    initial: str | None = None


class OpenIn(BaseModel):
    path: str
    select: bool = False


# ---- 原生选择框（PowerShell + WinForms，返回真实路径，不依赖 Electron preload） ----
# 关键：把对话框挂到 Hermes 主窗口句柄上（IWin32Window 包装），否则窗口会弹到应用后面。
_PS_HEAD = (
    "$ErrorActionPreference='Stop';\n"
    "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;\n"
    "Add-Type -AssemblyName System.Windows.Forms | Out-Null;\n"
    "Add-Type -AssemblyName System.Drawing | Out-Null;\n"
    "Add-Type -TypeDefinition @'\n"
    "using System;\n"
    "using System.Windows.Forms;\n"
    "public class MfcOwner : IWin32Window {\n"
    "  private IntPtr h;\n"
    "  public MfcOwner(IntPtr handle) { h = handle; }\n"
    "  public IntPtr Handle { get { return h; } }\n"
    "}\n"
    "'@ -ReferencedAssemblies System.Windows.Forms;\n"
    "$mfcHwnd = [IntPtr]::Zero;\n"
    "if ($env:MFC_HWND) { try { $mfcHwnd = [IntPtr][int64]$env:MFC_HWND } catch { } };\n"
    "if ($mfcHwnd -eq [IntPtr]::Zero) {\n"
    "  foreach ($p in (Get-Process -Name Hermes -ErrorAction SilentlyContinue)) "
    "{ if ($p.MainWindowHandle -ne 0) { $mfcHwnd = $p.MainWindowHandle; break } };\n"
    "}\n"
    "if ($mfcHwnd -ne [IntPtr]::Zero) {\n"
    "  $owner = New-Object MfcOwner($mfcHwnd);\n"
    "} else {\n"
    "  $owner = New-Object System.Windows.Forms.Form;\n"
    "  $owner.TopMost = $true; $owner.ShowInTaskbar = $false;\n"
    "  $owner.Width = 1; $owner.Height = 1; $owner.StartPosition = 'Manual';\n"
    "  $owner.Location = New-Object System.Drawing.Point(-3000, -3000);\n"
    "  $owner.Show();\n"
    "}\n"
)

_PS_PICK_DIR = _PS_HEAD + (
    "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog;\n"
    "$dlg.Description = '选择目录';\n"
    "$dlg.ShowNewFolderButton = $true;\n"
    "if ($env:MFC_INITIAL -and (Test-Path -LiteralPath $env:MFC_INITIAL)) "
    "{ $dlg.SelectedPath = $env:MFC_INITIAL };\n"
    "if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) "
    "{ Write-Output $dlg.SelectedPath }\n"
)

_PS_PICK_FILE = _PS_HEAD + (
    "$dlg = New-Object System.Windows.Forms.OpenFileDialog;\n"
    "$dlg.Title = '选择加密音乐文件';\n"
    "$dlg.Multiselect = $true;\n"
    "$dlg.Filter = 'QQ音乐加密音频|*.mflac;*.mflac0;*.mflach;*.mgg;*.mgg1;*.mggl;"
    "*.qmcflac;*.qmcogg|所有文件|*.*';\n"
    "if ($env:MFC_INITIAL -and (Test-Path -LiteralPath $env:MFC_INITIAL)) "
    "{ $dlg.InitialDirectory = $env:MFC_INITIAL };\n"
    "if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) "
    "{ $dlg.FileNames -join \"`n\" }\n"
)


def _foreground_hwnd() -> int:
    try:
        import ctypes
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _run_powershell(script: str, initial: str, hwnd: int | None = None) -> tuple[str, str]:
    env = dict(os.environ)
    if initial:
        env["MFC_INITIAL"] = initial
    env["MFC_HWND"] = str(hwnd if hwnd is not None else _foreground_hwnd())
    p = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script],
                       capture_output=True, encoding="utf-8", errors="replace",
                       env=env, timeout=900)
    return (p.stdout or "").strip(), (p.stderr or "").strip()


@router.post("/pick-dir")
def pick_dir(body: PickIn):
    out, err = _run_powershell(_PS_PICK_DIR, (body.initial or "").strip() or _default_dir())
    if out:
        return {"ok": True, "path": out.splitlines()[0].strip()}
    return {"ok": False, "cancelled": True, "error": err[:300]}


@router.post("/pick-file")
def pick_file(body: PickIn):
    out, err = _run_powershell(_PS_PICK_FILE, (body.initial or "").strip() or _default_dir())
    if out:
        return {"ok": True, "paths": [ln.strip() for ln in out.splitlines() if ln.strip()]}
    return {"ok": False, "cancelled": True, "error": err[:300]}


@router.post("/open-path")
def open_path(body: OpenIn):
    """在资源管理器里打开目录，或定位到某个文件。"""
    p = (body.path or "").strip().strip('"')
    if not p:
        return {"ok": False, "error": "路径为空"}
    p = os.path.expanduser(os.path.expandvars(p))
    if not os.path.exists(p):
        return {"ok": False, "error": f"路径不存在：{p}"}
    try:
        if os.path.isdir(p):
            os.startfile(p)  # noqa: S606 — Windows 打开目录
        else:
            subprocess.run(["explorer", "/select,", os.path.normpath(p)], check=False)
        return {"ok": True, "path": p}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


class ConvertIn(BaseModel):
    paths: list[str]
    out_dir: str | None = None
    overwrite: bool = False
    allow_client: bool = True
    verify: bool = True
    source_action: str = "keep"  # keep / archive / delete


# ---- 解码成功后处理源文件：保留 / 归档 / 直接删除（永久删除，不进回收站） ----
SOURCE_ACTIONS = ("keep", "archive", "delete")


def _archive_dir_for(src: Path) -> Path:
    """归档目录：data/archive/config.json 有 orig_dir 且源文件在 watch_dir 之下
    → 用该 orig_dir；否则用 <源文件所在目录>\\加密原件。"""
    cfg = {}
    try:
        cfg_path = ROOT / "data" / "archive" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8")) or {}
    except Exception:
        cfg = {}
    orig = str(cfg.get("orig_dir") or "").strip()
    watch = str(cfg.get("watch_dir") or "").strip()
    if orig and watch:
        try:
            Path(src).resolve().relative_to(Path(watch).resolve())
            return Path(orig)
        except Exception:
            pass
    return Path(src).parent / "加密原件"


def _archive_source(src: Path) -> Path:
    """把源文件移动到归档目录；同名已存在时加 (1) 后缀，绝不覆盖。"""
    dest_dir = _archive_dir_for(src)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.resolve() == src.resolve():
        return src  # 归档目录就是源文件所在目录，无需移动
    if dest.exists():
        n = 1
        while True:
            cand = dest_dir / f"{src.stem} ({n}){src.suffix}"
            if not cand.exists():
                dest = cand
                break
            n += 1
    shutil.move(str(src), str(dest))
    return dest


def _apply_source_action(path, action: str, item: dict | None = None) -> str:
    """执行源文件动作，返回 kept / archived / deleted；失败抛异常。

    可脱离 HTTP 层单独调用（测试用）。`item` 可选，用于回填 source_dest。
    """
    src = Path(path)
    if action == "keep":
        return "kept"
    if action not in SOURCE_ACTIONS:
        raise ValueError(f"未知的源文件处理方式：{action}")
    if not src.is_file():
        raise FileNotFoundError(f"源文件不存在：{src}")
    if action == "archive":
        dest = _archive_source(src)
        if item is not None:
            item["source_dest"] = str(dest)
        return "archived"
    # delete：直接删除，不进回收站、不可恢复。
    # 防御：输出与源是同一路径时，删掉的就是唯一副本（先被覆盖成明文），必须拒绝。
    out = (item or {}).get("out")
    if out and Path(out).resolve() == src.resolve():
        if item is not None:
            item["source_error"] = "输出与源同路径，已拒绝删除源文件"
            item["source"] = "kept"
        return "kept"
    os.remove(src)
    return "deleted"


def _handle_source(src: Path, action: str, item: dict) -> str:
    """解码成功后按用户选择处理源文件；处理失败只记 source_error，返回 kept。"""
    if action == "keep":
        return "kept"
    try:
        return _apply_source_action(src, action, item)
    except Exception as e:
        item["source_error"] = f"{type(e).__name__}: {e}"
        return "kept"


def _default_dir() -> str:
    p = os.path.join(os.path.expanduser("~"), "Music", "VipSongsDownload")
    return p if os.path.isdir(p) else os.path.expanduser("~")


@router.get("/health")
def health():
    running = bool(C._procs("qqmusic"))
    cred = C.plugin_cred()
    store = C.keystore_load()
    return {"ok": True, "client_running": running,
            "plugin_cred": bool(cred),
            "keystore_count": len(store),
            "rc4_exe": os.path.exists(C.RC4_EXE),
            "default_dir": _default_dir()}


@router.get("/keystore")
def keystore():
    store = C.keystore_load()
    rows = [{"filename": k, "ts": v.get("ts"), "songmid": v.get("songmid"),
             "ekey_len": len(v.get("ekey") or "")} for k, v in store.items()]
    rows.sort(key=lambda r: r.get("ts") or "", reverse=True)
    return {"ok": True, "count": len(rows), "rows": rows}


@router.post("/keystore/clear")
def keystore_clear():
    C.keystore_save({})
    return {"ok": True}


@router.post("/scan")
def scan(body: ScanIn):
    """给文件、目录或一组文件路径，列出可转换的加密音频文件及判定结果。"""
    if body.paths:
        targets, base = [], ""
        for raw in body.paths:
            q = os.path.expanduser(os.path.expandvars((raw or "").strip().strip('"')))
            if os.path.isfile(q) and q.lower().endswith(AUDIO_EXT):
                targets.append(q)
                base = base or os.path.dirname(q)
        if not targets:
            return {"ok": False, "error": "选中的文件里没有可转换的加密音频"}
        files = []
        store = C.keystore_load()
        for f in targets:
            try:
                info = C.detect(f)
            except Exception as e:
                files.append({"path": f, "name": os.path.basename(f), "error": str(e)})
                continue
            files.append({
                "path": f, "name": os.path.basename(f), "size": info.get("size"),
                "kind": info.get("kind"), "songmid": info.get("songmid"),
                "filename": info.get("filename"),
                "cached": bool(store.get(info.get("filename") or "", {}).get("ekey")),
            })
        return {"ok": True, "dir": base, "count": len(files), "files": files}

    p = (body.path or "").strip().strip('"')
    if not p:
        return {"ok": False, "error": "路径为空"}
    p = os.path.expanduser(os.path.expandvars(p))
    if not os.path.exists(p):
        return {"ok": False, "error": f"路径不存在：{p}"}
    files = []
    if os.path.isfile(p):
        targets = [p]
        base = os.path.dirname(p)
    else:
        base = p
        targets = [os.path.join(p, f) for f in sorted(os.listdir(p))
                   if f.lower().endswith(AUDIO_EXT)]
    store = C.keystore_load()
    for f in targets:
        try:
            info = C.detect(f)
        except Exception as e:
            files.append({"path": f, "name": os.path.basename(f), "error": str(e)})
            continue
        files.append({
            "path": f, "name": os.path.basename(f), "size": info.get("size"),
            "kind": info.get("kind"), "songmid": info.get("songmid"),
            "filename": info.get("filename"),
            "cached": bool(store.get(info.get("filename") or "", {}).get("ekey")),
        })
    return {"ok": True, "dir": base, "count": len(files), "files": files}


@router.post("/convert")
def convert(body: ConvertIn):
    action = (body.source_action or "keep").strip().lower()
    invalid = action not in SOURCE_ACTIONS
    if invalid:
        action = "keep"  # 非法值按 keep 处理，并如实回报
    results = []
    summary = {"archived": 0, "deleted": 0, "kept": 0}
    for path in body.paths:
        item = {"path": path, "name": os.path.basename(path)}
        try:
            r = C.convert(path, out_dir=body.out_dir, overwrite=body.overwrite,
                          allow_client=body.allow_client)
            item.update(r)
            if body.verify:
                v = C.verify(r["out"])
                item["verify"] = v
                item["ok"] = bool(v["probe_ok"] and v["decode_ok"])
                if not item["ok"]:
                    item["error"] = "解码校验未通过：" + (v.get("errors") or "")[:300]
        except Exception as e:
            item.update(ok=False, error=f"{type(e).__name__}: {e}")
        # 只有解码成功（verify 为真时以校验结果为准）才处理源文件；失败一律不动
        if item.get("ok"):
            src = _handle_source(Path(path), action, item)
            item["source"] = src
            summary[src] = summary.get(src, 0) + 1
        else:
            # 失败只标记为 kept，不计入汇总（没有真正处理过源文件）
            item["source"] = "kept"
        results.append(item)
    ok_count = sum(1 for r in results if r.get("ok"))
    out = {"ok": ok_count == len(results), "total": len(results),
           "ok_count": ok_count, "results": results, "source_summary": summary}
    if invalid:
        out["source_action_invalid"] = True
    return out


# ============================ 批量下载 ============================
# 内核：dashboard/batch_dl.py（独立进程，跑完即退，不占端口）。
# 取歌依赖 qq-music 插件的 runner（credential + qqmusic_api），本插件不重复实现登录。
# 状态/逐首结果落在 data/batch/，Hermes 重启不丢进度。

import json as _json
import time as _time

BATCH_DIR = ROOT / "data" / "batch"
BATCH_STATE = BATCH_DIR / "state.json"
BATCH_ITEMS = BATCH_DIR / "items.jsonl"
BATCH_CONTROL = BATCH_DIR / "control.json"
BATCH_CONFIG = BATCH_DIR / "config.json"
BATCH_LOG = BATCH_DIR / "run.log"
BATCH_LOCK = BATCH_DIR / "run.lock"
BATCH_SCRIPT = ROOT / "dashboard" / "batch_dl.py"
DEFAULT_OUT = r"D:\Users\weis\Music\VipSongsDownload"
QQ_RUNNER = Path(r"C:\Users\weis\AppData\Local\hermes\plugins\qq-music\runner")
_CREATE_NEW_CONSOLE = 0x00000010


def _qq_python() -> Path:
    """用 qq-music 的 runner venv（那边装了 qqmusic_api），没有就用 Hermes 自己的。"""
    p = QQ_RUNNER / ".venv" / "Scripts" / "python.exe"
    if p.exists():
        return p
    alt = Path(r"D:\Users\weis\Desktop\项目\qq-music-plugin\runner\.venv\Scripts\python.exe")
    return alt if alt.exists() else Path(sys.executable)


def _clean_env() -> dict:
    """拉子进程必须剥掉网关注入的 PYTHONPATH/PYTHONHOME。
    否则 qq-music 的 venv 会被 Hermes 的 site-packages 顶掉，
    报 `ImportError: cannot import name 'ArgsKwargs' from pydantic_core`。"""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.pop("VIRTUAL_ENV", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _hidden_startup():
    """关键：不能用 DETACHED_PROCESS —— 那样子进程没有 console，
    它再去拉命令行就会各自新建**可见**窗口（满屏黑窗）。"""
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return si


def _read_json(p: Path, d=None):
    try:
        return _json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return d if d is not None else {}


# ---- 进程判活 / 命令行校验 / 单实例锁（batch_dl.py、archive_watch.py、qq_ops.py 共用） ----
def _pid_alive(pid) -> bool:
    """精确判活：解析 tasklist /FO CSV 里的 PID 列做整数比较。

    旧写法 `str(pid) in out` 是子串匹配，PID 123 会命中 1234，误判后会去杀无关进程。
    """
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                           capture_output=True, timeout=20)
        raw = r.stdout.decode("gbk", "replace")
    except Exception:
        return False
    for row in csv.reader(io.StringIO(raw)):
        for cell in row:
            cell = (cell or "").strip()
            if cell.isdigit() and int(cell) == pid:
                return True
    # tasklist 不可用（被安全软件/受限环境挡住）时退回 Get-Process -Id 判活
    try:
        ps = (f"$p=Get-Process -Id {pid} -ErrorAction SilentlyContinue;"
              "if ($p) { 'True' } else { 'False' }")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=20)
        return "true" in (r.stdout or b"").decode("utf-8", "replace").lower()
    except Exception:
        return False


def _proc_cmdline(pid) -> str:
    """取进程命令行：确认该 PID 真的是我们的脚本，而不是被系统复用的无关进程。"""
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    script = ("$ErrorActionPreference='SilentlyContinue';"
              f"$p=Get-CimInstance Win32_Process -Filter \"ProcessId={pid}\";"
              "if ($p) { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
              "Write-Output $p.CommandLine }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, timeout=25)
        cmd = (r.stdout or b"").decode("utf-8", "replace").strip()
    except Exception:
        cmd = ""
    if cmd:
        return cmd
    # 个别环境禁用了 CIM/WMI，再试 PowerShell 7 的 Get-Process CommandLine
    try:
        ps2 = (f"$p=Get-Process -Id {pid} -ErrorAction SilentlyContinue;"
               "if ($p -and $p.CommandLine) { Write-Output $p.CommandLine }")
        r2 = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps2],
                            capture_output=True, timeout=20)
        return (r2.stdout or b"").decode("utf-8", "replace").strip()
    except Exception:
        return ""


def _pid_matches(pid, script_name: str) -> bool:
    cmd = _proc_cmdline(pid)
    return bool(cmd) and script_name.lower() in cmd.lower()


def _kill_pid(pid, script_name: str) -> bool:
    """先校验命令行再杀；PID 已死或命令行不匹配一律不杀（只允许清状态）。"""
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if not _pid_alive(pid) or not _pid_matches(pid, script_name):
        return False
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10)
    except Exception:
        return False
    return True


def _wait_pid_gone(pid: int, timeout: float = 5.0) -> bool:
    end = _time.time() + max(0.0, timeout)
    while _time.time() < end:
        if not _pid_alive(pid):
            return True
        _time.sleep(0.2)
    return not _pid_alive(pid)


def _lock_owner(lock: Path) -> tuple[int, float]:
    """锁文件里的 PID + 锁年龄（秒）。pid=0 表示"正在启动"的占位锁。"""
    d = _read_json(lock, {}) or {}
    try:
        pid = int(d.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    try:
        age = max(0.0, _time.time() - lock.stat().st_mtime)
    except Exception:
        age = 1e9
    return pid, age


def _try_lock(lock: Path, pid: int, script: str) -> bool:
    """O_CREAT|O_EXCL 原子建锁；已存在返回 False（不覆盖别人的锁）。"""
    lock.parent.mkdir(parents=True, exist_ok=True)
    payload = _json.dumps({"pid": int(pid), "script": script,
                           "ts": _time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False)
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError:
        return False
    try:
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)
    return True


def _rewrite_lock(lock: Path, pid: int, script: str) -> None:
    """把占位锁（pid=0）换成真实子进程 PID，原子替换。"""
    payload = _json.dumps({"pid": int(pid), "script": script,
                           "ts": _time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False)
    tmp = lock.parent / (lock.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, lock)


def _batch_alive() -> bool:
    pid = (_read_json(BATCH_STATE, {}) or {}).get("pid")
    return _pid_alive(pid)


@router.get("/batch/defaults")
async def batch_defaults():
    return {"ok": True, "out_dir": DEFAULT_OUT,
            "chain": ["master", "atmos", "flac"], "delay_s": 2.5, "min_free_gb": 5,
            "quality_labels": {"master": "臻品母带", "atmos": "臻品全景声",
                               "flac": "无损FLAC", "320": "320k MP3"}}


@router.get("/batch/state")
async def batch_state():
    st = _read_json(BATCH_STATE, {}) if BATCH_STATE.exists() else {}
    alive = _batch_alive()
    if st and not alive and st.get("phase") in ("planning", "downloading", "paused"):
        st["phase"] = "interrupted"
        st["message"] = (st.get("message") or "") + "（进程已退出）"
    tail = ""
    if BATCH_LOG.exists():
        try:
            tail = "\n".join(BATCH_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-10:])
        except Exception:
            tail = ""
    return {"ok": True, "alive": alive, "state": st,
            "has_items": BATCH_ITEMS.exists(), "log_tail": tail}


@router.get("/batch/items")
async def batch_items(status: str = "", offset: int = 0, limit: int = 100):
    rows = []
    if BATCH_ITEMS.exists():
        for line in BATCH_ITEMS.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(_json.loads(line))
            except Exception:
                continue
    total = len(rows)
    if status:
        rows = [r for r in rows if r.get("status") == status]
    rows.reverse()
    return {"ok": True, "total": total, "matched": len(rows), "items": rows[offset:offset + limit]}


class BatchStartIn(BaseModel):
    list_text: str | None = None
    list_path: str | None = None
    out_dir: str | None = None
    chain: list[str] | None = None
    delay_s: float | None = None
    min_free_gb: float | None = None
    limit: int | None = 0
    fresh: bool = False
    restart: bool = False


@router.post("/batch/start")
def batch_start(body: BatchStartIn):
    text = (body.list_text or "").strip()
    path = (body.list_path or "").strip()
    if not text and not path:
        return {"ok": False, "error": "清单为空：粘贴内容或指定 txt 路径"}

    chain = [q for q in (body.chain or ["master", "atmos", "flac"])
             if q in ("master", "atmos", "atmos51", "atmos71", "flac", "320", "128")]
    if not chain:
        return {"ok": False, "error": "至少选一个音质档位"}

    out_dir = (body.out_dir or DEFAULT_OUT).strip()
    cfg = {"list_text": text, "list_path": path, "out_dir": out_dir, "chain": chain,
           "delay_s": float(body.delay_s or 2.5), "min_free_gb": float(body.min_free_gb or 5),
           "limit": int(body.limit or 0)}
    BATCH_DIR.mkdir(parents=True, exist_ok=True)

    # 单实例：锁文件 + 状态文件里的 PID 都查；只有"精确判活 + 命令行是 batch_dl.py"才算在跑。
    cur = _read_json(BATCH_STATE, {}) or {}
    old = int(cur.get("pid") or 0)
    lpid, lage = _lock_owner(BATCH_LOCK)
    busy = 0
    for cand in (lpid, old):
        if cand and _pid_alive(cand) and _pid_matches(cand, "batch_dl.py"):
            busy = cand
            break
    if busy and not body.restart:
        return {"ok": True, "already": True, "pid": busy,
                "message": "批量下载已在运行，未重复启动"}
    if busy:
        _kill_pid(busy, "batch_dl.py")
        _wait_pid_gone(busy, 5.0)
        if _pid_alive(busy):
            return {"ok": False, "error": "旧的批量下载进程仍在运行（命令行校验或结束失败），未重复启动"}
    if lpid == 0 and lage < 20 and BATCH_LOCK.exists():
        return {"ok": True, "already": True, "starting": True,
                "message": "批量下载正在启动，未重复启动"}
    BATCH_LOCK.unlink(missing_ok=True)

    Path(out_dir).mkdir(parents=True, exist_ok=True)
    BATCH_CONFIG.write_text(_json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    BATCH_CONTROL.write_text("{}", encoding="utf-8")
    if body.fresh:
        BATCH_ITEMS.unlink(missing_ok=True)
        BATCH_STATE.unlink(missing_ok=True)

    if not _try_lock(BATCH_LOCK, 0, "batch_dl.py"):
        return {"ok": True, "already": True, "starting": True,
                "message": "批量下载正在启动，未重复启动"}

    f = open(BATCH_LOG, "ab")
    f.write(f"\n===== {_time.strftime('%Y-%m-%d %H:%M:%S')} start =====\n".encode())
    f.flush()
    try:
        p = subprocess.Popen([str(_qq_python()), "-X", "utf8", str(BATCH_SCRIPT),
                              "--config", str(BATCH_CONFIG)],
                             cwd=str(ROOT), stdout=f, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL,
                             creationflags=_CREATE_NEW_CONSOLE, startupinfo=_hidden_startup(),
                             env=_clean_env())
    except Exception as e:
        BATCH_LOCK.unlink(missing_ok=True)
        return {"ok": False, "error": f"启动失败：{type(e).__name__}: {e}"}
    _rewrite_lock(BATCH_LOCK, p.pid, "batch_dl.py")
    st = _read_json(BATCH_STATE, {}) or {}
    st.update({"pid": p.pid, "phase": "planning", "message": "已启动",
               "out_dir": out_dir, "chain": chain,
               "updated": _time.strftime("%Y-%m-%d %H:%M:%S")})
    BATCH_STATE.write_text(_json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "pid": p.pid, "out_dir": out_dir, "chain": chain}


def _batch_ctl(action: str):
    BATCH_DIR.mkdir(parents=True, exist_ok=True)
    BATCH_CONTROL.write_text(_json.dumps({"action": action}), encoding="utf-8")
    return {"ok": True, "action": action}


@router.post("/batch/pause")
def batch_pause():
    return _batch_ctl("pause")


@router.post("/batch/resume")
def batch_resume():
    return _batch_ctl("resume")


@router.post("/batch/stop")
def batch_stop():
    return _batch_ctl("stop")


@router.get("/batch/account")
def batch_account():
    """登录状态直接读 qq-music 的 credential.json（和播放插件同一份），
    会员状态再问一次 API；子进程一律用干净环境，避免 pydantic 冲突。"""
    cred_path = QQ_RUNNER.parent / "data" / "credential.json"
    if not cred_path.exists():
        return {"ok": False, "error": f"找不到凭证文件：{cred_path}"}

    cred = _read_json(cred_path, {}) or {}
    logged_in = bool(cred.get("musicid") and cred.get("musickey"))
    expired_at = int(cred.get("expired_at") or 0)

    svip, vip_end, vip_err = False, "", ""
    api = QQ_RUNNER / "api.py"
    if logged_in and api.exists():
        try:
            r = subprocess.run([str(_qq_python()), "-X", "utf8", str(api), "vip"],
                               capture_output=True, timeout=90, env=_clean_env())
            raw = r.stdout.decode("utf-8", "replace")
            svip = "svip=1" in raw
            if "huge_vip_end=" in raw:
                tail = raw.split("huge_vip_end=", 1)[1]
                vip_end = tail.split(",")[0].split(")")[0].strip().strip("'\"")
            if '"ok": false' in raw.replace(" ", "") and not raw.strip():
                vip_err = "vip 接口无返回"
        except Exception as e:
            vip_err = f"{type(e).__name__}: {e}"

    return {"ok": True, "logged_in": logged_in, "musicid": cred.get("musicid"),
            "expired_at": expired_at, "svip": svip, "vip_end": vip_end, "vip_err": vip_err}

# ------------------------------------------------- 唤起 QQ 音乐客户端 ----
def _qqmusic_exe() -> str | None:
    """优先从注册表文件关联里取真实 exe 路径（客户端装在带版本号的子目录）。"""
    try:
        import re
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"QQMusic.mflac\shell\open\command") as k:
            cmd = winreg.QueryValueEx(k, "")[0]
        m = re.search(r'"([^"]+\.exe)"', cmd)
        if m and Path(m.group(1)).exists():
            return m.group(1)
    except Exception:
        pass
    for p in (r"C:\Program Files (x86)\Tencent\QQMusic\QQMusic.exe",
              r"C:\Program Files\Tencent\QQMusic\QQMusic.exe"):
        if Path(p).exists():
            return p
    # 进程路径兜底（装在有版本号的子目录里）
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "(Get-Process QQMusic -ErrorAction SilentlyContinue | "
                            "Select-Object -First 1).Path"],
                           capture_output=True, timeout=20)
        p = r.stdout.decode("utf-8", "replace").strip()
        if p and Path(p).exists():
            return p
    except Exception:
        pass
    return None


def _qqmusic_pids() -> list[int]:
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "(Get-Process QQMusic -ErrorAction SilentlyContinue).Id"],
                           capture_output=True, timeout=20)
        return [int(x) for x in r.stdout.decode("utf-8", "replace").split() if x.strip().isdigit()]
    except Exception:
        return []


def _bring_to_front(pid: int) -> bool:
    """把某进程的主窗口还原并置顶（ctypes，不依赖额外库）。"""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _):
            wpid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value == pid and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
            return True

        user32.EnumWindows(_cb, 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)          # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _set_clipboard(text: str) -> bool:
    """64 位下必须显式声明 argtypes/restype，否则句柄被截断成 32 位（写不进去）。"""
    try:
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.OpenClipboard.argtypes = [wintypes.HWND]
        u32.OpenClipboard.restype = wintypes.BOOL
        u32.EmptyClipboard.restype = wintypes.BOOL
        u32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        u32.SetClipboardData.restype = ctypes.c_void_p
        u32.CloseClipboard.restype = wintypes.BOOL
        k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]

        buf = ctypes.create_unicode_buffer(text)
        if not u32.OpenClipboard(None):
            return False
        try:
            u32.EmptyClipboard()
            h = k32.GlobalAlloc(0x0042, ctypes.sizeof(buf))   # MOVEABLE|ZEROINIT
            if not h:
                return False
            p = k32.GlobalLock(h)
            if not p:
                return False
            ctypes.memmove(p, buf, ctypes.sizeof(buf))
            k32.GlobalUnlock(h)
            return bool(u32.SetClipboardData(13, h))          # CF_UNICODETEXT
        finally:
            u32.CloseClipboard()
    except Exception:
        return False


class ClientOpenIn(BaseModel):
    name: str | None = None      # 歌单名：唤起后复制到剪贴板，方便直接搜索/定位


@router.post("/client/open")
def client_open(body: ClientOpenIn):
    """唤起 QQ 音乐客户端到前台；有歌单名时同时复制到剪贴板。"""
    exe = _qqmusic_exe()
    pids = _qqmusic_pids()
    started = False
    if not pids:
        if not exe:
            return {"ok": False, "error": "找不到 QQMusic.exe，可能没安装客户端"}
        try:
            subprocess.Popen([exe], close_fds=True)
            started = True
        except Exception as e:
            return {"ok": False, "error": f"启动失败：{e}"}
        import time as _t
        for _ in range(20):
            _t.sleep(0.5)
            pids = _qqmusic_pids()
            if pids:
                break
    front = False
    for pid in pids:
        if _bring_to_front(pid):
            front = True
            break
    copied = _set_clipboard(body.name.strip()) if (body.name or "").strip() else False
    msg = []
    if started:
        msg.append("已启动客户端")
    elif front:
        msg.append("已把客户端切到前台")
    elif pids:
        msg.append("客户端在运行，但窗口在托盘/无法置顶，请手动点任务栏")
    if copied:
        msg.append(f"歌单名「{body.name.strip()}」已复制到剪贴板")
    msg.append("客户端 → 我创建的歌单 → 找到该歌单 → 全选 → 右键下载")
    return {"ok": True, "exe": exe, "running": bool(pids), "started": started,
            "front": front, "copied": copied, "message": "；".join(msg)}

# ------------------------------------------------- 客户端下载 → 自动归档 ----
ARCH_DIR = ROOT / "data" / "archive"
ARCH_SCRIPT = ROOT / "dashboard" / "archive_watch.py"
ARCH_STATE = ARCH_DIR / "state.json"
ARCH_ITEMS = ARCH_DIR / "items.jsonl"
ARCH_CONFIG = ARCH_DIR / "config.json"
ARCH_STOP = ARCH_DIR / "STOP"
ARCH_LOCK = ARCH_DIR / "watch.lock"


class ArchiveIn(BaseModel):
    watch_dir: str | None = None
    decode_dir: str | None = None
    orig_dir: str | None = None
    overwrite: bool | None = None
    total: int | None = None
    interval: float | None = None
    restart: bool = False      # 显式要求重启才杀旧实例；默认只保证单实例、不杀


def _arch_cfg() -> dict:
    cfg = _read_json(ARCH_CONFIG, {}) or {}
    w = cfg.get("watch_dir") or r"D:\Users\weis\Music\VipSongsDownload"
    cfg["watch_dir"] = w
    cfg.setdefault("decode_dir", str(Path(w) / "解码"))
    cfg.setdefault("orig_dir", str(Path(w) / "加密原件"))
    cfg.setdefault("overwrite", False)
    cfg.setdefault("interval", 15)
    cfg.setdefault("total", 0)
    cfg.pop("out_root", None)
    return cfg


def _archive_alive() -> bool:
    """自动解码是否真的活着：running 标记 + 精确 PID 存活 + 心跳新鲜度。

    心跳用 state.json 的 updated_at（watcher 每轮循环都会刷新），
    超过 max(60, 3×interval) 秒没更新就视为已停——强杀/断电后不会永远显示"进行中"。
    """
    st = _read_json(ARCH_STATE, {}) or {}
    if not st.get("running"):
        return False
    try:
        pid = int(st.get("watch_pid") or st.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    if not _pid_alive(pid):
        return False
    try:
        interval = float((_read_json(ARCH_CONFIG, {}) or {}).get("interval") or 15)
    except (TypeError, ValueError):
        interval = 15.0
    max_age = max(60.0, 3.0 * interval)
    raw = str(st.get("updated_at") or st.get("heartbeat") or "")
    try:
        age = max(0.0, _time.time() - _time.mktime(_time.strptime(raw, "%Y-%m-%d %H:%M:%S")))
    except Exception:
        try:
            age = max(0.0, _time.time() - ARCH_STATE.stat().st_mtime)
        except Exception:
            age = 1e9
    return age <= max_age


@router.get("/archive/status")
def archive_status():
    st = _read_json(ARCH_STATE, {}) or {}
    cfg = _arch_cfg()
    alive = _archive_alive()
    st.setdefault("running", False)
    if st.get("running") and not alive:
        st["running"] = False
        st["message"] = "进程已退出或心跳超时（判活为已停）"
    return {"ok": True, "state": st, "config": cfg, "alive": alive}


@router.get("/archive/items")
def archive_items(limit: int = 60):
    rows = []
    try:
        if ARCH_ITEMS.exists():
            for line in ARCH_ITEMS.read_text(encoding="utf-8").splitlines()[-max(1, limit):]:
                try:
                    rows.append(_json.loads(line))
                except Exception:
                    pass
    except Exception as e:
        return {"ok": False, "error": str(e), "items": []}
    return {"ok": True, "items": list(reversed(rows))}


@router.post("/archive/start")
def archive_start(body: ArchiveIn):
    cfg = _arch_cfg()
    if body.watch_dir:
        cfg["watch_dir"] = body.watch_dir.strip()
    if body.decode_dir:
        cfg["decode_dir"] = body.decode_dir.strip()
    if body.orig_dir:
        cfg["orig_dir"] = body.orig_dir.strip()
    if body.overwrite is not None:
        cfg["overwrite"] = bool(body.overwrite)
    if body.total:
        cfg["total"] = int(body.total)
    if body.interval:
        cfg["interval"] = float(body.interval)
    ARCH_DIR.mkdir(parents=True, exist_ok=True)
    # 收到 start 就撤销尚未被消费的 STOP（快速"关→开"时不要让旧指令把新实例停掉）
    ARCH_STOP.unlink(missing_ok=True)

    # 单实例：锁文件 + 状态文件里的 PID 都查；精确判活且命令行含 archive_watch.py 才算在跑。
    cur = _read_json(ARCH_STATE, {}) or {}
    old = int(cur.get("watch_pid") or cur.get("pid") or 0)
    lpid, lage = _lock_owner(ARCH_LOCK)
    busy = 0
    for cand in (lpid, old):
        if cand and _pid_alive(cand) and _pid_matches(cand, "archive_watch.py"):
            busy = cand
            break
    if busy and not body.restart:
        # 默认"已在运行"直接返回，绝不先杀旧再起新
        return {"ok": True, "already": True, "pid": busy,
                "message": "自动解码已在运行，未重复启动", "config": _arch_cfg()}
    if busy:
        _kill_pid(busy, "archive_watch.py")
        _wait_pid_gone(busy, 5.0)
        if _pid_alive(busy):
            return {"ok": False,
                    "error": "旧的自动解码进程仍在运行（命令行校验或结束失败），未重复启动"}
    if lpid == 0 and lage < 20 and ARCH_LOCK.exists():
        return {"ok": True, "already": True, "starting": True,
                "message": "自动解码正在启动，未重复启动", "config": _arch_cfg()}
    ARCH_LOCK.unlink(missing_ok=True)

    if not Path(cfg["watch_dir"]).exists():
        return {"ok": False, "error": f"监视目录不存在：{cfg['watch_dir']}"}
    Path(cfg["decode_dir"]).mkdir(parents=True, exist_ok=True)
    Path(cfg["orig_dir"]).mkdir(parents=True, exist_ok=True)
    ARCH_CONFIG.write_text(_json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")

    if not _try_lock(ARCH_LOCK, 0, "archive_watch.py"):
        return {"ok": True, "already": True, "starting": True,
                "message": "自动解码正在启动，未重复启动", "config": cfg}

    f = open(ARCH_DIR / "watch.out", "ab")
    try:
        p = subprocess.Popen([str(_qq_python()), "-X", "utf8", str(ARCH_SCRIPT),
                              "--config", str(ARCH_CONFIG)],
                             cwd=str(ROOT), stdout=f, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL,
                             creationflags=_CREATE_NEW_CONSOLE, startupinfo=_hidden_startup(),
                             env=_clean_env())
    except Exception as e:
        ARCH_LOCK.unlink(missing_ok=True)
        return {"ok": False, "error": f"启动失败：{type(e).__name__}: {e}"}
    _rewrite_lock(ARCH_LOCK, p.pid, "archive_watch.py")
    st = _read_json(ARCH_STATE, {}) or {}
    st.update({"pid": p.pid, "watch_pid": p.pid, "running": True,
               "updated_at": _time.strftime("%Y-%m-%d %H:%M:%S")})
    ARCH_STATE.write_text(_json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "pid": p.pid, "config": cfg}


@router.post("/archive/stop")
def archive_stop():
    ARCH_DIR.mkdir(parents=True, exist_ok=True)
    ARCH_STOP.write_text("stop", encoding="utf-8")
    st = _read_json(ARCH_STATE, {}) or {}
    pid = int(st.get("watch_pid") or st.get("pid") or 0)
    killed = False
    if pid and _pid_alive(pid) and _pid_matches(pid, "archive_watch.py"):
        killed = _kill_pid(pid, "archive_watch.py")
    lpid, _ = _lock_owner(ARCH_LOCK)
    # 只有确实没有别的存活 watcher 持锁时才清锁（避免误删刚重启的新实例的锁）
    if not (lpid and lpid != pid and _pid_alive(lpid) and _pid_matches(lpid, "archive_watch.py")):
        ARCH_LOCK.unlink(missing_ok=True)
    st.update({"running": False, "watch_pid": 0})
    ARCH_STATE.write_text(_json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "pid": pid, "killed": killed}

# --------------------------------------------- 五步流程：搜索 → 探测 → 建歌单 ----
FLOW_DIR = ROOT / "data" / "flow"
OPS_SCRIPT = ROOT / "dashboard" / "qq_ops.py"
FLOW_JOB = FLOW_DIR / "job.json"
FLOW_OUT = FLOW_DIR / "out.json"
FLOW_PROG = FLOW_DIR / "progress.json"
FLOW_CFG = FLOW_DIR / "cfg.json"
FLOW_LOG = FLOW_DIR / "ops.log"
FLOW_UI_STATE = FLOW_DIR / "ui_state.json"
UI_STATE_ROW_FIELDS = ("line", "title", "artist", "found", "mid", "hit", "id", "guess")


TASK_FILE = ROOT / "data" / "flow" / "task.json"
ARCH_ENC_EXTS = {
    ".mflac", ".mflac0", ".mflac1", ".mflaca", ".mflach", ".mflacl", ".mflacm",
    ".mgg", ".mgg0", ".mgg1", ".mgga", ".mggh", ".mggl", ".mggm",
    ".mmp4", ".qmcflac", ".qmcogg", ".qmc0", ".qmc3",
}
SKIP_SUBDIRS = {"解码", "加密原件", "归档"}


@router.get("/landed/status")
def landed_status():
    """批量页用：轻量数一数"客户端下了多少、还差多少"，不解密、不起进程。"""
    cfg = _arch_cfg()
    w = Path(cfg["watch_dir"])
    dec = Path(cfg["decode_dir"])
    pending_files = []
    if w.exists():
        for dirpath, dirnames, filenames in os.walk(w):
            dirnames[:] = [d for d in dirnames if d not in SKIP_SUBDIRS]
            for fn in filenames:
                if Path(fn).suffix.lower() in ARCH_ENC_EXTS:
                    pending_files.append(fn)
    task = _read_json(TASK_FILE, {}) or {}
    total = int(task.get("total") or 0)
    songs = task.get("songs") or []

    def _norm(x) -> str:
        x = re.sub(r"[._\-\s]+", "", str(x or ""))
        x = re.sub(r"_(EM|EG|SQ|HQ|FQ)$", "", x, flags=re.I)
        return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", x.lower())

    # 只认「本批建歌单之后」落地的文件，避免把上一批的旧文件算进来
    cut = None
    if task.get("ts"):
        try:
            cut = _time.mktime(_time.strptime(task["ts"], "%Y-%m-%d %H:%M:%S")) - 60
        except Exception:
            cut = None

    def _mt(pth):
        try:
            return pth.stat().st_mtime
        except Exception:
            return 0

    dec_list = [q for q in dec.iterdir() if q.is_file() and q.suffix.lower() in (".flac", ".ogg", ".m4a")] if dec.exists() else []
    new_dec = [q for q in dec_list if (cut is None or _mt(q) >= cut)]
    # 加密文件的新旧按目录内 mtime 判断
    pend_paths = []
    if w.exists():
        for dirpath, dirnames, filenames in os.walk(w):
            dirnames[:] = [d for d in dirnames if d not in SKIP_SUBDIRS]
            for fn in filenames:
                if Path(fn).suffix.lower() in ARCH_ENC_EXTS:
                    pend_paths.append(Path(dirpath) / fn)
    new_pend = [q for q in pend_paths if (cut is None or _mt(q) >= cut)]

    # 只按本批时间区间的目录原始计数：没有歌名时用于如实说明口径，不参与 landed
    raw_pending = len(new_pend)
    raw_decoded = len(new_dec)

    matched = bool(songs)
    pending_n = decoded_n = landed = 0
    if matched:
        want = []
        for x in songs:
            if not isinstance(x, dict):
                continue
            t = _norm(x.get("title"))
            if t:
                want.append(t)
        pend_names = [_norm(q.name) for q in new_pend]
        dec_names = [_norm(q.name) for q in new_dec]
        # 互斥三态：每首歌先看加密件（pending），没命中才看解码件（decoded），只落一态
        for name in want:
            if any(name in n for n in pend_names):
                pending_n += 1
            elif any(name in n for n in dec_names):
                decoded_n += 1
        landed = pending_n + decoded_n
        if total:
            landed = min(landed, total)
            overflow = pending_n + decoded_n - landed
            if overflow > 0:
                # 截断时优先扣 decoded、再扣 pending，保证 pending + decoded == landed
                take_dec = min(decoded_n, overflow)
                decoded_n -= take_dec
                pending_n = landed - decoded_n
    arch_st = _read_json(ARCH_STATE, {}) or {}
    # 不能只信状态文件里的 running：watcher 被强杀/崩溃后该字段会永远停在 true。
    # 这里要求 running + 精确 PID 存活 + 心跳新鲜，三者同时成立才算"解码进行中"。
    decoding = bool(arch_st.get("running")) and _archive_alive()
    return {"ok": True, "task": task, "total": total, "landed": landed,
            "pending": pending_n, "decoded": decoded_n,
            "raw_pending": raw_pending, "raw_decoded": raw_decoded,
            "matched": matched,
            "in_client": max(0, total - landed) if (total and matched) else 0,
            "decoding": decoding,
            "pending_files": sorted(pending_files)[:50],
            "watch_dir": cfg["watch_dir"], "decode_dir": cfg["decode_dir"]}


class SearchIn(BaseModel):
    text: str | None = None
    lines: list[str] | None = None
    list_path: str | None = None
    top: int = 1


class ProbeIn(BaseModel):
    mids: list[str]


class PlaylistIn(BaseModel):
    ids: list[int]
    songs: list[dict] = []
    date: str | None = None
    count: int | None = None


def _flow_lines(body: "SearchIn") -> list[str]:
    raw = []
    if body.lines:
        raw.extend(body.lines)
    if body.text:
        raw.extend(body.text.splitlines())
    if not raw and body.list_path:
        try:
            raw.extend(Path(body.list_path).read_text(encoding="utf-8", errors="replace").splitlines())
        except Exception as e:
            raise RuntimeError(f"读清单失败：{e}")
    out, seen = [], set()
    for ln in raw:
        ln = (ln or "").strip().lstrip("\ufeff")
        if not ln or ln.startswith("#"):
            continue
        key = ln.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(ln)
    return out


def _flow_job() -> dict:
    return _read_json(FLOW_JOB, {}) or {}


def _flow_alive(pid: int) -> bool:
    return _pid_alive(pid)


def _spawn_ops(payload: dict, op: str) -> dict:
    FLOW_DIR.mkdir(parents=True, exist_ok=True)
    FLOW_OUT.unlink(missing_ok=True)
    FLOW_PROG.write_text('{"done":0,"total":0,"message":"启动中"}', encoding="utf-8")
    payload = dict(payload)
    payload["op"] = op
    payload["out"] = str(FLOW_OUT)
    payload["progress"] = str(FLOW_PROG)
    FLOW_CFG.write_text(_json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    old = int(_flow_job().get("pid") or 0)
    if old and _flow_alive(old):
        # 先确认命令行是 qq_ops.py 再杀，避免 PID 被系统复用后误杀无关进程
        _kill_pid(old, "qq_ops.py")

    fh = open(FLOW_LOG, "ab")
    p = subprocess.Popen([str(_qq_python()), "-X", "utf8", str(OPS_SCRIPT), "--config", str(FLOW_CFG)],
                         cwd=str(ROOT), stdout=fh, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL,
                         creationflags=_CREATE_NEW_CONSOLE, startupinfo=_hidden_startup(),
                         env=_clean_env())
    job = {"op": op, "pid": p.pid, "started": _time.strftime("%Y-%m-%d %H:%M:%S")}
    FLOW_JOB.write_text(_json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
    return job


@router.post("/flow/search")
def flow_search(body: SearchIn):
    try:
        lines = _flow_lines(body)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if not lines:
        return {"ok": False, "error": "清单为空"}
    job = _spawn_ops({"queries": lines, "top": max(1, min(3, int(body.top or 1)))}, "search")
    return {"ok": True, "job": job, "count": len(lines)}


@router.post("/flow/probe")
def flow_probe(body: ProbeIn):
    mids = [m for m in (body.mids or []) if m]
    if not mids:
        return {"ok": False, "error": "没有勾选歌曲"}
    job = _spawn_ops({"mids": mids}, "probe")
    return {"ok": True, "job": job, "count": len(mids)}


@router.get("/flow/ui_state")
def flow_ui_state_get():
    """批量页 ②③④ 的界面状态：Reload 插件后从这里恢复，避免步骤整块消失。"""
    return _read_json(FLOW_UI_STATE, {}) or {}


@router.post("/flow/ui_state")
def flow_ui_state_set(body: dict):
    """存 rows/sel/plName。只留必要字段并截断上限，原子写，失败不影响前台。"""
    raw_rows = body.get("rows")
    rows = []
    if isinstance(raw_rows, list):
        for it in raw_rows[:500]:
            if isinstance(it, dict):
                rows.append({k: it[k] for k in UI_STATE_ROW_FIELDS if k in it})
    raw_sel = body.get("sel")
    sel = []
    if isinstance(raw_sel, list):
        for x in raw_sel[:500]:
            if isinstance(x, (str, int, float)) and not isinstance(x, bool):
                sel.append(str(x))
    raw_name = body.get("plName")
    pl_name = str(raw_name).strip()[:200] if isinstance(raw_name, (str, int, float)) else ""
    data = {"rows": rows, "sel": sel[:500], "plName": pl_name}
    try:
        FLOW_DIR.mkdir(parents=True, exist_ok=True)
        tmp = FLOW_UI_STATE.parent / (FLOW_UI_STATE.name + ".tmp")
        tmp.write_text(_json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, FLOW_UI_STATE)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": True, "rows": len(rows), "sel": len(sel), "plName": pl_name}


@router.get("/flow/job")
def flow_job():
    job = _flow_job()
    alive = _flow_alive(int(job.get("pid") or 0))
    prog = _read_json(FLOW_PROG, {}) or {}
    result = None
    if not alive and FLOW_OUT.exists():
        try:
            result = _json.loads(FLOW_OUT.read_text(encoding="utf-8"))
        except Exception:
            result = {"ok": False, "error": "结果文件解析失败"}
    return {"ok": True, "job": job, "running": alive, "progress": prog, "result": result}


@router.get("/flow/playlist/check")
def flow_playlist_check(name: str = ""):
    """核对服务端：这个歌单到底有几首歌（客户端显示 0 首时用它判真假）。"""
    FLOW_DIR.mkdir(parents=True, exist_ok=True)
    cfg = {"op": "check", "name": name, "out": str(FLOW_DIR / "check_out.json")}
    cfgp = FLOW_DIR / "check.json"
    outp = FLOW_DIR / "check_out.json"
    outp.unlink(missing_ok=True)
    cfgp.write_text(_json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    try:
        subprocess.run([str(_qq_python()), "-X", "utf8", str(OPS_SCRIPT), "--config", str(cfgp)],
                       cwd=str(ROOT), capture_output=True, timeout=180, env=_clean_env())
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "查询超时"}
    if outp.exists():
        return _json.loads(outp.read_text(encoding="utf-8"))
    return {"ok": False, "error": "查询无结果"}


@router.post("/flow/playlist")
def flow_playlist(body: PlaylistIn):
    ids = [int(x) for x in (body.ids or []) if str(x).isdigit()]
    songs_meta = []
    for it in (body.songs or []):
        if not isinstance(it, dict):
            print(f"[flow_playlist] 跳过非对象 songs 项：{it!r}", file=sys.stderr)
            continue
        title = str(it.get("title") or "").strip()
        sid = 0
        raw_id = it.get("id")
        if raw_id not in (None, ""):
            try:
                sid = int(raw_id)
            except Exception as e:
                print(f"[flow_playlist] songs.id 非法，按 0 处理：{raw_id!r} "
                      f"({type(e).__name__}: {e})", file=sys.stderr)
        if not title and not sid:
            print(f"[flow_playlist] 跳过既无 id 也无 title 的 songs 项：{it!r}", file=sys.stderr)
            continue
        songs_meta.append({"id": sid, "title": title,
                           "singer": str(it.get("singer") or "").strip()})
    if not ids:
        return {"ok": False, "error": "没有勾选歌曲（或缺少数字 id）"}
    date = (body.date or _time.strftime("%Y%m%d")).strip()
    name = f"{date}_{int(body.count or len(ids))}首"
    FLOW_DIR.mkdir(parents=True, exist_ok=True)
    cfg = {"op": "playlist", "ids": ids, "name": name}
    cfgp = FLOW_DIR / "playlist.json"
    outp = FLOW_DIR / "playlist_out.json"
    outp.unlink(missing_ok=True)
    cfg["out"] = str(outp)
    cfgp.write_text(_json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    try:
        r = subprocess.run([str(_qq_python()), "-X", "utf8", str(OPS_SCRIPT), "--config", str(cfgp)],
                           cwd=str(ROOT), capture_output=True, timeout=600, env=_clean_env())
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "建歌单超时（10 分钟）"}
    if outp.exists():
        res = _json.loads(outp.read_text(encoding="utf-8"))
        res["requested_name"] = name
        if res.get("ok"):
            requested = int(res.get("requested") or body.count or len(ids))
            added = int(res.get("added") or 0)
            TASK_FILE.write_text(_json.dumps({
                "name": res.get("name") or name, "total": added or requested,
                "requested": requested, "added": added,
                "ids": ids, "dirid": res.get("dirid"), "tid": res.get("tid"),
                "songs": songs_meta[:2000],
                "ts": _time.strftime("%Y-%m-%d %H:%M:%S"),
            }, ensure_ascii=False, indent=1), encoding="utf-8")
        return res
    return {"ok": False, "error": (r.stderr.decode("utf-8", "replace")[-300:] or "无输出")}
