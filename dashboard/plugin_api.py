"""/api/plugins/mflac-convert/* 路由。

真正的转换逻辑在 core/mflac_core.py（纯标准库 + numpy + C 版 RC4）。
"""
from __future__ import annotations

import os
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
    results = []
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
        results.append(item)
    ok_count = sum(1 for r in results if r.get("ok"))
    return {"ok": ok_count == len(results), "total": len(results),
            "ok_count": ok_count, "results": results}
