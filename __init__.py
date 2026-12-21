"""mflac-convert — QQ音乐加密文件转 FLAC/OGG（Hermes 插件）。

功能全部在 dashboard 扩展里（``dashboard/plugin_api.py`` 提供
``/api/plugins/mflac-convert/*`` 路由，转换核心在 ``core/mflac_core.py``）。
``register()`` 的存在只是为了让引擎有标准加载入口；它不注册任何工具或钩子。
"""

from __future__ import annotations


def register(ctx) -> None:  # noqa: ARG001 — dashboard-only plugin
    return None
