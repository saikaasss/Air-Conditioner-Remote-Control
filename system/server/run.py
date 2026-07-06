"""Run the CyberCafe AC control service."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import uvicorn

from app.config import load_config
from app.main import create_app


def main():
    parser = argparse.ArgumentParser(description="CyberCafe AC control service")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    cfg = load_config()
    host = args.host or cfg.server.host
    port = args.port or cfg.server.port

    print(f"\nCyberCafe AC control service starting on http://{host}:{port}\n")
    uvicorn.run(create_app(), host=host, port=port, log_config=None)


if __name__ == "__main__":
    main()
