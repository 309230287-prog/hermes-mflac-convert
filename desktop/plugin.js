// mflac-convert · Hermes Desktop 插件页
// 左侧导航（转换 / 密钥库 / 诊断）+ 右侧内容；源文件路径可手填或按目录扫描。
// 规则：无 JSX 语法（用 jsx()），只 import @hermes/plugin-sdk 与 react，颜色一律走主题变量。
import { host, PALETTE_AREA, ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { jsx } from 'react/jsx-runtime'

const ID = 'mflac-convert'
const ROUTE = '/mflac'
const STORE_KEY = 'mflac.settings.v1'
const API = '/api/plugins/mflac-convert'
const STANDALONE = 'http://127.0.0.1:8898/api/plugins/mflac-convert'

const CSS = `
.mfc-root { display: flex; height: 100%; min-height: 0; font-size: 14px; line-height: 1.55; }
.mfc-nav { width: 176px; flex: none; border-right: 1px solid var(--ui-stroke-tertiary, rgba(128,128,128,0.18)); padding: 12px 10px; display: flex; flex-direction: column; gap: 3px; }
.mfc-nav-item { display: flex; align-items: center; gap: 9px; padding: 8px 11px; border-radius: 6px; cursor: pointer; font-size: 13.5px; font-weight: 500; color: var(--ui-text-secondary, #555); }
.mfc-nav-item:hover { background: rgba(128,128,128,0.12); }
.mfc-nav-on { background: color-mix(in srgb, var(--ui-accent, #5b6cf9) 14%, transparent); color: var(--ui-text, #111); font-weight: 600; }
.mfc-main { flex: 1; min-width: 0; overflow-y: auto; padding: 18px 24px 28px; }
.mfc-h1 { font-size: 17px; font-weight: 650; margin: 0 0 4px; }
.mfc-sub { font-size: 13px; color: var(--ui-text-secondary, #555); margin-bottom: 16px; }
.mfc-row { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.mfc-row > .mfc-grow { flex: 1; min-width: 0; }
.mfc-label { font-size: 13px; font-weight: 500; color: var(--ui-text-secondary, #555); margin-bottom: 6px; display: block; }
.mfc-input { width: 100%; box-sizing: border-box; padding: 8px 11px; border-radius: 6px; font-size: 13.5px;
  background: transparent; color: var(--ui-text, #111); font-family: inherit;
  border: 1px solid var(--ui-stroke-secondary, rgba(128,128,128,0.45)); }
.mfc-input:focus { outline: none; border-color: var(--ui-accent, #5b6cf9); }
.mfc-btn { padding: 8px 14px; border-radius: 6px; font-size: 13px; font-weight: 500; cursor: pointer; white-space: nowrap;
  background: transparent; color: var(--ui-text, #111);
  border: 1px solid var(--ui-stroke-secondary, rgba(128,128,128,0.45)); }
.mfc-btn:hover:not(:disabled) { background: rgba(128,128,128,0.14); }
.mfc-btn:disabled { opacity: .5; cursor: default; }
.mfc-btn-primary { background: var(--ui-accent, #5b6cf9); color: #fff; border-color: transparent; }
.mfc-btn-primary:hover:not(:disabled) { filter: brightness(1.08); }
.mfc-card { border: 1px solid var(--ui-stroke-tertiary, rgba(128,128,128,0.18)); border-radius: 8px; overflow: hidden; }
.mfc-th, .mfc-tr { display: grid; grid-template-columns: 26px minmax(0, 1fr) 92px 92px 92px; gap: 10px; align-items: center; padding: 9px 12px; }
.mfc-th { font-size: 12.5px; font-weight: 600; color: var(--ui-text-secondary, #555); border-bottom: 1px solid var(--ui-stroke-tertiary, rgba(128,128,128,0.18)); }
.mfc-tr { font-size: 13.5px; border-bottom: 1px solid var(--ui-stroke-tertiary, rgba(128,128,128,0.08)); }
.mfc-tr:last-child { border-bottom: none; }
.mfc-tr:hover { background: rgba(128,128,128,0.07); }
.mfc-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mfc-dim { color: var(--ui-text-secondary, #555); }
.mfc-ok { color: #1a7f37; }
.mfc-bad { color: #cf222e; }
.mfc-warn { color: #8a5b00; }
.mfc-badge { display: inline-block; padding: 1px 9px; border-radius: 999px; font-size: 12.5px; font-weight: 600; }
.mfc-badge-ok { background: rgba(26,127,55,0.13); color: #1a7f37; }
.mfc-badge-warn { background: rgba(154,103,0,0.15); color: #8a5b00; }
.mfc-bar { height: 3px; border-radius: 3px; background: rgba(128,128,128,0.2); overflow: hidden; margin: 10px 0; }
.mfc-bar-in { height: 100%; background: var(--ui-accent, #5b6cf9); transition: width .2s ease; }
.mfc-empty { padding: 24px 8px; text-align: center; color: var(--ui-text-secondary, #555); font-size: 13px; }
.mfc-log { font-family: ui-monospace, Consolas, monospace; font-size: 12.5px; line-height: 1.75;
  color: var(--ui-text-secondary, #555); white-space: pre-wrap; word-break: break-all; }
.mfc-chip { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; padding: 3px 10px; border-radius: 999px;
  border: 1px solid var(--ui-stroke-tertiary, rgba(128,128,128,0.28)); color: var(--ui-text-secondary, #555); }
.mfc-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.mfc-check { accent-color: var(--ui-accent, #5b6cf9); width: 14px; height: 14px; }
.mfc-drop { border: 1px dashed var(--ui-stroke-secondary, rgba(128,128,128,0.45)); border-radius: 8px; padding: 12px; }
.mfc-drop-hot { border-color: var(--ui-accent, #5b6cf9); background: rgba(128,128,128,0.08); }
.mfc-hidden { display: none; }
`

// ------------------------------------------------------------------ 调用 ----
async function call(ctx, path, opts) {
  try {
    const data = await ctx.rest(path, opts)
    if (data && typeof data === 'object' && !data.__html) return data
  } catch (e) { /* 落到独立服务 */ }
  const res = await fetch(STANDALONE + path, {
    method: (opts && opts.method) || 'GET',
    headers: { 'Content-Type': 'application/json' },
    body: opts && opts.body ? JSON.stringify(opts.body) : undefined,
  })
  return res.json()
}

function fmtSize(n) {
  if (!n && n !== 0) return '-'
  if (n > 1 << 30) return (n / (1 << 30)).toFixed(2) + ' GB'
  if (n > 1 << 20) return (n / (1 << 20)).toFixed(1) + ' MB'
  return Math.max(1, Math.round(n / 1024)) + ' KB'
}

// Electron preload 暴露的 getPathForFile 才是真路径（File.path 在新版 Electron 已移除）
function pathOf(file) {
  try {
    const d = typeof window !== 'undefined' ? window.hermesDesktop : null
    if (d && typeof d.getPathForFile === 'function') {
      const p = d.getPathForFile(file)
      if (p) return p
    }
  } catch (e) { /* 忽略 */ }
  return (file && file.path) || ''
}

function dirOf(p) {
  if (!p) return ''
  const i = Math.max(p.lastIndexOf('\\'), p.lastIndexOf('/'))
  return i > 0 ? p.slice(0, i) : p
}

function Nav(props) {
  const items = [['convert', '转换', 'M4 5h16M4 12h16M4 19h10'], ['keys', '密钥库', 'M15 7a4 4 0 1 0-3.5 4L4 18v3h3l1-1v-2h2v-2h2l1.5-1.5A4 4 0 0 0 15 7z'], ['diag', '诊断', 'M12 8v8m0-11v.01M4.9 19.1a10 10 0 1 1 14.2 0']]
  return jsx('div', {
    className: 'mfc-nav',
    children: items.map(([key, label, d]) => jsx('div', {
      key,
      className: 'mfc-nav-item' + (props.tab === key ? ' mfc-nav-on' : ''),
      onClick: () => props.onTab(key),
      children: [
        jsx('svg', { key: 'i', width: 14, height: 14, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.8, strokeLinecap: 'round', strokeLinejoin: 'round', children: jsx('path', { d }) }),
        jsx('span', { key: 't', children: label }),
      ],
    })),
  })
}

// ------------------------------------------------------------- 转换页 ----
function Convert(props) {
  const { ctx } = props
  const [srcPath, setSrcPath] = useState('')
  const [outDir, setOutDir] = useState('')
  const [files, setFiles] = useState([])
  const [picked, setPicked] = useState({})
  const [scanning, setScanning] = useState(false)
  const [running, setRunning] = useState(false)
  const [progress, setProgress] = useState({ done: 0, total: 0 })
  const [results, setResults] = useState([])
  const [note, setNote] = useState('')
  const [overwrite, setOverwrite] = useState(false)
  const [allowClient, setAllowClient] = useState(true)
  const [loaded, setLoaded] = useState(false)
  const [dropHot, setDropHot] = useState(false)
  const fileRef = useRef(null)
  const dirRef = useRef(null)
  const outDirRef = useRef(null)

  const doScanRef = useRef(() => {})

  const takePaths = useCallback((list, fromFolder) => {
    const arr = Array.from(list || [])
    if (!arr.length) return
    const paths = arr.map(pathOf).filter(Boolean)
    if (!paths.length) { setNote('拿不到文件路径（可手动粘贴到输入框）'); return }
    const folderPick = !!fromFolder || !!(arr[0] && arr[0].webkitRelativePath)
    if (folderPick) {
      const dir = dirOf(paths[0])
      setSrcPath(dir); doScanRef.current({ path: dir })
    } else if (paths.length === 1) {
      setSrcPath(paths[0]); doScanRef.current({ path: paths[0] })
    } else {
      setSrcPath(dirOf(paths[0]) + ' · ' + paths.length + ' 个文件')
      doScanRef.current({ paths })
    }
  }, [])

  // 记忆：上次用的源路径 / 输出目录 / 选项，下次打开自动带出来（并自动扫描）
  useEffect(() => {
    let saved = null
    try { saved = ctx.storage.get(STORE_KEY, null) } catch (e) { saved = null }
    if (saved && typeof saved === 'object') {
      if (saved.srcPath) setSrcPath(saved.srcPath)
      if (saved.outDir) setOutDir(saved.outDir)
      if (typeof saved.overwrite === 'boolean') setOverwrite(saved.overwrite)
      if (typeof saved.allowClient === 'boolean') setAllowClient(saved.allowClient)
      if (saved.srcPath) setTimeout(() => { doScanRef.current({ path: saved.srcPath }) }, 60)
    } else {
      call(ctx, '/health')
        .then(h => { if (h && h.default_dir) setSrcPath(prev => prev || h.default_dir) })
        .catch(() => {})
    }
    setLoaded(true)
  }, [])

  useEffect(() => {
    if (!loaded) return
    const t = setTimeout(() => {
      try { ctx.storage.set(STORE_KEY, { srcPath, outDir, overwrite, allowClient }) } catch (e) { /* 忽略 */ }
    }, 400)
    return () => clearTimeout(t)
  }, [loaded, srcPath, outDir, overwrite, allowClient])

  const doScan = useCallback(async (opts) => {
    const o = opts && typeof opts === 'object' ? opts : { path: opts }
    const paths = Array.isArray(o.paths) && o.paths.length ? o.paths : null
    const p = String(o.path != null ? o.path : srcPath || '').trim().replace(/^"+|"+$/g, '')
    if (!p && !paths) { setNote('请先选择文件或文件夹'); return }
    setScanning(true); setNote(''); setResults([])
    try {
      const r = await call(ctx, '/scan', { method: 'POST', body: paths ? { paths } : { path: p }, timeoutMs: 30000 })
      if (!r || !r.ok) { setNote((r && r.error) || '读取失败'); setFiles([]); return }
      setFiles(r.files || [])
      const next = {}
      for (const f of r.files || []) if (!f.error) next[f.path] = true
      setPicked(next)
      setNote(`读取到 ${(r.files || []).length} 个加密文件`)
    } catch (e) {
      setNote('读取失败：' + String(e && e.message || e))
    } finally { setScanning(false) }
  }, [ctx, srcPath])

  doScanRef.current = doScan

  const takePathList = useCallback((paths) => {
    if (!paths || !paths.length) return
    if (paths.length === 1) { setSrcPath(paths[0]); doScanRef.current({ path: paths[0] }) }
    else { setSrcPath(dirOf(paths[0]) + ' · ' + paths.length + ' 个文件'); doScanRef.current({ paths }) }
  }, [])

  const pickFiles = useCallback(async () => {
    setNote('已打开选择框，请看弹出的窗口…')
    try {
      const r = await call(ctx, '/pick-file', { method: 'POST', body: { initial: srcPath }, timeoutMs: 600000 })
      if (r && r.ok && r.paths && r.paths.length) { setNote(''); takePathList(r.paths) }
      else setNote(r && r.error ? '选择框出错：' + r.error : '')
    } catch (e) { setNote('选择框调用失败：' + String((e && e.message) || e)) }
  }, [ctx, srcPath, takePathList])

  const pickDir = useCallback(async () => {
    setNote('已打开选择框，请看弹出的窗口…')
    try {
      const r = await call(ctx, '/pick-dir', { method: 'POST', body: { initial: srcPath }, timeoutMs: 600000 })
      if (r && r.ok && r.path) { setNote(''); setSrcPath(r.path); doScanRef.current({ path: r.path }) }
      else setNote(r && r.error ? '选择框出错：' + r.error : '')
    } catch (e) { setNote('选择框调用失败：' + String((e && e.message) || e)) }
  }, [ctx, srcPath])

  const pickOutDir = useCallback(async () => {
    setNote('已打开选择框，请看弹出的窗口…')
    try {
      const r = await call(ctx, '/pick-dir', { method: 'POST', body: { initial: outDir || srcPath }, timeoutMs: 600000 })
      if (r && r.ok && r.path) { setNote(''); setOutDir(r.path) }
      else setNote(r && r.error ? '选择框出错：' + r.error : '')
    } catch (e) { setNote('选择框调用失败：' + String((e && e.message) || e)) }
  }, [ctx, outDir, srcPath])

  const openPath = useCallback(async (p) => {
    if (!p) return
    try {
      const r = await call(ctx, '/open-path', { method: 'POST', body: { path: p }, timeoutMs: 30000 })
      if (r && !r.ok) setNote('打开失败：' + (r.error || '未知错误'))
    } catch (e) { setNote('打开失败：' + String((e && e.message) || e)) }
  }, [ctx])

  const chosen = useMemo(() => files.filter(f => picked[f.path] && !f.error).map(f => f.path), [files, picked])

  const outFolder = useMemo(() => {
    const okRows = results.filter(r => r.ok && r.out)
    const explicit = outDir.trim()
    if (explicit) return explicit
    if (okRows.length) return dirOf(okRows[okRows.length - 1].out)
    return files.length ? dirOf(files[0].path) : ''
  }, [results, outDir, files])

  const run = useCallback(async () => {
    if (!chosen.length) { setNote('没有选中文件'); return }
    setRunning(true); setResults([]); setNote('')
    setProgress({ done: 0, total: chosen.length })
    for (let i = 0; i < chosen.length; i++) {
      const path = chosen[i]
      setNote(`正在转换 ${i + 1}/${chosen.length}：${path.split(/[\\/]/).pop()}`)
      try {
        const r = await call(ctx, '/convert', {
          method: 'POST', timeoutMs: 1800000,
          body: { paths: [path], out_dir: outDir.trim() || null, overwrite, allow_client: allowClient, verify: true },
        })
        const item = (r && r.results && r.results[0]) || { path, ok: false, error: '无返回' }
        setResults(prev => [...prev, item])
        if (item.ok && item.filename) {
          const fn = item.filename
          setFiles(prev => prev.map(f => (f.filename === fn ? { ...f, cached: true } : f)))
        }
      } catch (e) {
        setResults(prev => [...prev, { path, name: path.split(/[\\/]/).pop(), ok: false, error: String(e && e.message || e) }])
      }
      setProgress({ done: i + 1, total: chosen.length })
    }
    setRunning(false)
    setNote('全部完成')
  }, [chosen, ctx, outDir, overwrite, allowClient])

  const allOn = files.length > 0 && files.every(f => f.error || picked[f.path])

  return jsx('div', {
    className: 'mfc-main',
    children: [
      jsx('div', { key: 'h', className: 'mfc-h1', children: '加密音乐转换' }),
      jsx('div', { key: 's', className: 'mfc-sub', children: 'QQ音乐 .mflac / .mgg → FLAC / OGG。密钥按「密钥库 → 插件凭证 → 客户端 → 手工」自动选择。' }),

      jsx('div', {
        key: 'src',
        children: [
          jsx('label', { key: 'l', className: 'mfc-label', children: '源文件 / 文件夹' }),
          jsx('div', {
            key: 'r',
            className: 'mfc-drop' + (dropHot ? ' mfc-drop-hot' : ''),
            onDragOver: e => { e.preventDefault(); setDropHot(true) },
            onDragLeave: () => setDropHot(false),
            onDrop: e => {
              e.preventDefault(); setDropHot(false)
              const dt = e.dataTransfer
              if (dt && dt.files && dt.files.length) takePaths(dt.files, false)
            },
            children: [
              jsx('div', {
                key: 'row', className: 'mfc-row', style: { marginBottom: '0' },
                children: [
                  jsx('input', {
                    key: 'i', className: 'mfc-input mfc-grow', placeholder: '选择文件/文件夹，或直接把文件拖到这里',
                    value: srcPath, onChange: e => setSrcPath(e.target.value),
                    onKeyDown: e => { if (e.key === 'Enter') doScan() },
                  }),
                  jsx('button', { key: 'f', className: 'mfc-btn', onClick: pickFiles, children: '选文件…' }),
                  jsx('button', { key: 'd', className: 'mfc-btn', onClick: pickDir, children: '选文件夹…' }),
                  jsx('button', { key: 'b', className: 'mfc-btn mfc-btn-primary', disabled: scanning, onClick: () => doScan(), children: scanning ? '读取中…' : '读取' }),
                ],
              }),
              jsx('input', {
                key: 'fi', ref: fileRef, type: 'file', multiple: true, className: 'mfc-hidden',
                accept: '.mflac,.mflac0,.mflach,.mgg,.mgg1,.mggl,.qmcflac,.qmcogg',
                onChange: e => { takePaths(e.target.files, false); e.target.value = '' },
              }),
              jsx('input', {
                key: 'di', ref: dirRef, type: 'file', webkitdirectory: 'true', directory: 'true', multiple: true, className: 'mfc-hidden',
                onChange: e => { takePaths(e.target.files, true); e.target.value = '' },
              }),
            ],
          }),
          jsx('div', {
            key: 'o',
            style: { marginTop: '10px' },
            children: [
              jsx('label', { key: 'l', className: 'mfc-label', children: '输出目录（留空 = 与源文件同目录）' }),
              jsx('div', { key: 'r', className: 'mfc-row', style: { marginBottom: '0' }, children: [
                jsx('input', { key: 'i', className: 'mfc-input mfc-grow', placeholder: '留空则写在源文件旁边', value: outDir, onChange: e => setOutDir(e.target.value) }),
                jsx('button', { key: 'b', className: 'mfc-btn', onClick: pickOutDir, children: '选文件夹…' }),
              ] }),
              jsx('input', {
                key: 'di', ref: outDirRef, type: 'file', webkitdirectory: 'true', directory: 'true', multiple: true, className: 'mfc-hidden',
                onChange: e => {
                  const f = e.target.files && e.target.files[0]
                  const p = f ? pathOf(f) : ''
                  if (p) setOutDir(dirOf(p))
                  e.target.value = ''
                },
              }),
            ],
          }),
          jsx('div', {
            key: 'opt', className: 'mfc-row', style: { marginTop: '10px', gap: '16px', flexWrap: 'wrap' },
            children: [
              jsx('label', { key: 'a', style: { display: 'flex', alignItems: 'center', gap: '7px', fontSize: '13px', cursor: 'pointer' },
                children: [
                  jsx('input', { type: 'checkbox', className: 'mfc-check', checked: overwrite, onChange: e => setOverwrite(e.target.checked) }),
                  jsx('span', { children: '覆盖同名输出' }),
                ] }),
              jsx('label', { key: 'b', style: { display: 'flex', alignItems: 'center', gap: '7px', fontSize: '13px', cursor: 'pointer' },
                children: [
                  jsx('input', { type: 'checkbox', className: 'mfc-check', checked: allowClient, onChange: e => setAllowClient(e.target.checked) }),
                  jsx('span', { children: '允许静默启动 QQ音乐 取密钥（插件凭证失效时）' }),
                ] }),
            ],
          }),
        ],
      }),

      note ? jsx('div', { key: 'note', className: 'mfc-sub', style: { marginTop: '10px' }, children: note }) : null,
      progress.total ? jsx('div', { key: 'bar', className: 'mfc-bar', children: jsx('div', { className: 'mfc-bar-in', style: { width: Math.round(progress.done / progress.total * 100) + '%' } }) }) : null,

      files.length ? jsx('div', { key: 'list', className: 'mfc-card', style: { marginTop: '12px' },
        children: [
          jsx('div', { key: 'th', className: 'mfc-th', children: [
            jsx('input', { key: 'c', type: 'checkbox', className: 'mfc-check', checked: allOn,
              onChange: e => { const on = e.target.checked; const next = {}; for (const f of files) if (!f.error) next[f.path] = on; setPicked(next) } }),
            jsx('span', { key: 'n', children: '文件' }),
            jsx('span', { key: 'k', children: '类型' }),
            jsx('span', { key: 'z', children: '大小' }),
            jsx('span', { key: 'm', children: '密钥' }),
          ] }),
          ...files.map(f => jsx('div', { key: f.path, className: 'mfc-tr', children: [
            jsx('input', { key: 'c', type: 'checkbox', className: 'mfc-check', disabled: !!f.error,
              checked: !!picked[f.path], onChange: e => setPicked(p => ({ ...p, [f.path]: e.target.checked })) }),
            jsx('span', { key: 'n', className: 'mfc-name', title: f.path, children: f.name }),
            jsx('span', { key: 'k', className: f.error ? 'mfc-bad' : 'mfc-dim', children: f.error ? '不支持' : (f.kind || '-') }),
            jsx('span', { key: 'z', className: 'mfc-dim', children: fmtSize(f.size) }),
            jsx('span', { key: 'm', children: jsx('span', {
              className: 'mfc-badge ' + (f.cached ? 'mfc-badge-ok' : 'mfc-badge-warn'),
              children: f.cached ? '已缓存' : '需获取',
            }) }),
          ] })),
        ],
      }) : null,

      jsx('div', { key: 'act', className: 'mfc-row', style: { marginTop: '12px' },
        children: [
          jsx('button', { key: 'go', className: 'mfc-btn mfc-btn-primary', disabled: running || !chosen.length, onClick: run,
            children: running ? `转换中 ${progress.done}/${progress.total}` : `开始转换${chosen.length ? '（' + chosen.length + '）' : ''}` }),
          jsx('span', { key: 'c', className: 'mfc-dim', style: { fontSize: '13px' }, children: chosen.length ? `已选 ${chosen.length} 个文件` : '勾选要转换的文件' }),
        ],
      }),

      results.length ? jsx('div', { key: 'resbox', style: { marginTop: '14px' }, children: [
        jsx('div', { key: 'head', className: 'mfc-row', style: { marginBottom: '8px' }, children: [
          jsx('span', { key: 't', className: 'mfc-label', style: { margin: 0, fontSize: '13px' },
            children: `转换结果：${results.filter(r => r.ok).length} / ${results.length} 成功` }),
          jsx('span', { key: 'g', style: { flex: 1 } }),
          jsx('button', { key: 'open', className: 'mfc-btn mfc-btn-primary', onClick: () => openPath(outFolder),
            children: '打开成果文件夹' }),
        ] }),
        jsx('div', { key: 'card', className: 'mfc-card', children: results.map((r, i) => jsx('div', {
          key: i, className: 'mfc-tr', style: { gridTemplateColumns: '20px minmax(0, 1fr) 96px 62px' }, children: [
            jsx('span', { key: 's', className: r.ok ? 'mfc-ok' : 'mfc-bad', style: { fontWeight: 700 }, children: r.ok ? '✓' : '✕' }),
            jsx('div', { key: 'd', style: { minWidth: 0 }, children: [
              jsx('div', {
                key: 'n', className: 'mfc-name', title: (r.out || r.path) + '（点击打开所在文件夹）',
                style: { cursor: r.ok ? 'pointer' : 'default' },
                onClick: () => { if (r.ok && r.out) openPath(r.out) },
                children: (r.out || r.name || r.path),
              }),
              jsx('div', { key: 'e', className: r.ok ? 'mfc-dim' : 'mfc-bad', style: { fontSize: '12.5px', overflow: 'hidden', textOverflow: 'ellipsis' },
                children: r.ok ? `${r.key_source} · ${r.cipher} · ${r.elapsed}s · 校验 ${((r.verify || {}).decode_ok ? '通过' : '未通过')}` : (r.error || '失败') }),
            ] }),
            jsx('span', { key: 't', className: 'mfc-dim', style: { fontSize: '12.5px', textAlign: 'right' },
              children: r.ok ? fmtSize(r.bytes) : '' }),
            jsx('button', {
              key: 'b', className: 'mfc-btn', style: { padding: '4px 9px', fontSize: '12.5px' },
              disabled: !(r.ok && r.out), onClick: () => { if (r.ok && r.out) openPath(r.out) },
              children: '打开',
            }),
          ],
        })) }),
      ] }) : null,
    ],
  })
}

// ------------------------------------------------------------ 密钥库页 ----
function Keys(props) {
  const { ctx } = props
  const [data, setData] = useState({ count: 0, rows: [] })
  const [busy, setBusy] = useState(false)
  const load = useCallback(async () => {
    try { const r = await call(ctx, '/keystore'); if (r && r.ok) setData(r) } catch (e) { /* ignore */ }
  }, [ctx])
  useEffect(() => { load() }, [load])
  const clear = useCallback(async () => {
    setBusy(true)
    try { await call(ctx, '/keystore/clear', { method: 'POST' }); await load() } finally { setBusy(false) }
  }, [ctx, load])
  return jsx('div', { className: 'mfc-main', children: [
    jsx('div', { key: 'h', className: 'mfc-h1', children: '密钥库' }),
    jsx('div', { key: 's', className: 'mfc-sub', children: `已缓存 ${data.count} 个文件的 ekey。命中密钥库时 0 秒转换、不联网、不开客户端。` }),
    jsx('div', { key: 'act', className: 'mfc-row', children: [
      jsx('button', { key: 'r', className: 'mfc-btn', onClick: load, children: '刷新' }),
      jsx('button', { key: 'c', className: 'mfc-btn', disabled: busy || !data.count, onClick: clear, children: '清空' }),
    ] }),
    data.rows.length ? jsx('div', { key: 'l', className: 'mfc-card', children: [
      jsx('div', { key: 'th', className: 'mfc-th', style: { gridTemplateColumns: '1fr 150px 90px' }, children: [
        jsx('span', { key: 'a', children: '文件名' }), jsx('span', { key: 'b', children: '缓存时间' }), jsx('span', { key: 'c', children: 'ekey' }),
      ] }),
      ...data.rows.map(r => jsx('div', { key: r.filename, className: 'mfc-tr', style: { gridTemplateColumns: '1fr 150px 90px' }, children: [
        jsx('span', { key: 'a', className: 'mfc-name', title: r.filename, children: r.filename }),
        jsx('span', { key: 'b', className: 'mfc-dim', children: r.ts || '-' }),
        jsx('span', { key: 'c', className: 'mfc-dim', children: r.ekey_len + ' 字符' }),
      ] })),
    ] }) : jsx('div', { key: 'e', className: 'mfc-empty', children: '还没有缓存的密钥' }),
  ] })
}

// -------------------------------------------------------------- 诊断页 ----
function Diag(props) {
  const { ctx } = props
  const [h, setH] = useState(null)
  const [err, setErr] = useState('')
  const load = useCallback(async () => {
    setErr('')
    try { setH(await call(ctx, '/health')) } catch (e) { setErr(String(e && e.message || e)) }
  }, [ctx])
  useEffect(() => { load() }, [load])
  const chip = (label, on) => jsx('span', { className: 'mfc-chip', style: { color: on ? '#3fb950' : 'var(--ui-text-quaternary, #888)' }, children: [
    jsx('span', { key: 'd', className: 'mfc-dot' }), jsx('span', { key: 't', children: label }),
  ] })
  return jsx('div', { className: 'mfc-main', children: [
    jsx('div', { key: 'h', className: 'mfc-h1', children: '诊断' }),
    jsx('div', { key: 's', className: 'mfc-sub', children: '密钥通道与运行环境状态' }),
    jsx('div', { key: 'act', className: 'mfc-row', children: jsx('button', { className: 'mfc-btn', onClick: load, children: '重新检测' }) }),
    err ? jsx('div', { key: 'e', className: 'mfc-bad', children: err }) : null,
    h ? jsx('div', { key: 'b', className: 'mfc-row', style: { gap: '10px', flexWrap: 'wrap' }, children: [
      chip('插件凭证 ' + (h.plugin_cred ? '可用' : '已过期'), !!h.plugin_cred),
      chip('QQ音乐客户端 ' + (h.client_running ? '运行中' : '未运行'), !!h.client_running),
      chip('RC4 组件 ' + (h.rc4_exe ? '就绪' : '缺失'), !!h.rc4_exe),
      chip('密钥库 ' + h.keystore_count + ' 条', h.keystore_count > 0),
    ] }) : null,
    h ? jsx('div', { key: 'd', className: 'mfc-log', style: { marginTop: '14px' }, children:
      `默认目录：${h.default_dir}\n` +
      `密钥来源优先级：密钥库 → 插件凭证（72h）→ 客户端静默启动读 cookie → 手工 ekey\n` +
      `插件凭证过期后：在 QQ音乐 插件里扫码登录一次（或直接用客户端通道）` }) : null,
  ] })
}

// -------------------------------------------------------------- 页面 ----
function Page(props) {
  const { ctx } = props
  const [tab, setTab] = useState('convert')
  return jsx('div', { className: 'mfc-root', children: [
    jsx('style', { key: 'css', children: CSS }),
    jsx(Nav, { key: 'nav', tab, onTab: setTab }),
    tab === 'convert' ? jsx(Convert, { key: 'c', ctx }) : null,
    tab === 'keys' ? jsx(Keys, { key: 'k', ctx }) : null,
    tab === 'diag' ? jsx(Diag, { key: 'd', ctx }) : null,
  ] })
}

export default {
  id: ID,
  name: '加密音乐转换',
  defaultEnabled: true,
  register(ctx) {
    ctx.register({ id: 'mfc-page', area: ROUTES_AREA, data: { path: ROUTE }, render: () => jsx(Page, { ctx }) })
    ctx.register({ id: 'mfc-nav', area: SIDEBAR_NAV_AREA, data: { path: ROUTE, label: '加密音乐转换', codicon: 'library' } })
    ctx.register({
      id: 'mfc-cmd', area: PALETTE_AREA,
      data: { id: 'mflac-convert.open', title: '加密音乐转换：打开转换页', run: () => host.navigate(ROUTE) },
    })
  },
}
