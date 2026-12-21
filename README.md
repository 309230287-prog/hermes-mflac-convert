# hermes-mflac-convert

QQ 音乐加密文件（`.mflac` / `.mgg`）批量转成 FLAC / OGG 的 Hermes Desktop 插件。

密钥来源自动选择（本地密钥库 → 插件凭证 → 客户端静默启动 → 手工 ekey），转换后自动 ffprobe + 全流解码校验。

> ⚠️ 仅用于解密**你自己账号**下载到本机的文件，请勿用于分发他人版权内容。

## 功能

- 左侧导航页：**转换 / 密钥库 / 诊断**
- 拖入文件或文件夹，勾选要转的文件（不做“一键全自动”，自己挑）
- 输出同目录同名 `.flac` / `.ogg`，不覆盖原文件
- 密钥缓存：同一个文件的 ekey 恒定，缓存后可长期复用
- 转完自动校验：文件头 + ffprobe + 全流解码

## 支持的格式

| 格式 | 说明 |
|---|---|
| `.mflac` | QQ 音乐 FLAC 加密容器 → 输出 FLAC |
| `.mgg` | QQ 音乐 OGG 加密容器 → 输出 OGG |

（`.mflac0` / `.mgg1` 等变体同理）

## 安装

### 方式一：作为 Hermes Desktop 插件

1. 把本目录复制到 `%LOCALAPPDATA%\hermes\plugins\mflac-convert`
2. 把 `desktop/` 目录复制到 `%LOCALAPPDATA%\hermes\desktop-plugins\mflac-convert`
3. `hermes plugins enable mflac-convert`
4. 重启 Hermes Desktop

### 方式二：独立运行（不用 Hermes）

```bash
pip install fastapi uvicorn pydantic numpy
python server.py --port 8898
```

然后打开 `http://127.0.0.1:8898/docs` 可以直接调接口。

## 依赖

- Python 3.10+
- `fastapi` `uvicorn` `pydantic`
- `numpy`（可选，加速）
- `core/bin/qmc_rc4.exe`（已编译，Windows x64；源码在 `core/qmc_rc4.c`，可用 `gcc -O2 -o qmc_rc4 qmc_rc4.c` 重新编译）
- `ffprobe`（可选，缺了跳过校验步骤）

## 密钥从哪来

按优先级自动试，前一条不通就走下一条：

| 优先级 | 来源 | 耗时 | 条件 |
|---|---|---|---|
| 1 | 本地密钥库 `data/keystore.json` | 0 秒 | 之前解过的文件 |
| 2 | Hermes `qq-music` 插件的凭证（72h 有效） | 0.3 秒 | 插件已登录 |
| 3 | 静默启动 `QQMusic.exe` 读内存 cookie | 2 秒 | 客户端已安装且登录 |
| 4 | 手工传入 ekey | — | 兜底 |

密钥（ekey）与**文件本身**绑定，与登录会话无关，所以缓存可以长期复用。

## 目录结构

```
core/mflac_core.py        算法与密钥获取
core/qmc_rc4.c            RC4 变体解密（C 源码）
core/bin/qmc_rc4.exe      编译产物
dashboard/plugin_api.py   FastAPI 路由
dashboard/manifest.json   插件清单
desktop/plugin.js         页面（左侧导航 + 主区）
server.py                 独立服务入口
plugin.yaml / __init__.py 插件外壳
data/                     密钥库（已被 .gitignore 排除，不上传）
```

## 声明

- 本项目仅供学习与个人自用。
- 请遵守 QQ 音乐的用户协议与当地法律，不要用于传播盗版音乐。
