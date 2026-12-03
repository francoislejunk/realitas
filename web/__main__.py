"""Serve the web story window: python3 -m web

Listens on $REALITAS_WEB_HOST:$REALITAS_WEB_PORT (default 127.0.0.1:3001) with one
worker, so there is one Bridge and at most one simulation. nginx forwards to it.
"""
import os

import uvicorn

from .app import create_app_from_env


def main() -> None:
    host = os.environ.get("REALITAS_WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("REALITAS_WEB_PORT", "3001"))
    uvicorn.run(create_app_from_env(), host=host, port=port, workers=1, access_log=False,
                server_header=False, proxy_headers=False)


if __name__ == "__main__":
    main()
