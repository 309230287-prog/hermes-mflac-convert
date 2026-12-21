"""独立运行 mflac-convert 的 API（不经 gateway，便于先跑通/调试）。

启动：python server.py --port 8898
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from dashboard.plugin_api import router  # noqa: E402

app = FastAPI(title="mflac-convert standalone")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.include_router(router, prefix="/api/plugins/mflac-convert")


@app.get("/health")
def root_health():
    return {"ok": True, "service": "mflac-convert-standalone"}


if __name__ == "__main__":
    import uvicorn

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8898)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
