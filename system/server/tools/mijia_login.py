"""Interactive Xiaomi QR login helper for the local control service."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import load_config
from app.mijia_client import get_mijia_client


def main():
    config = load_config()
    auth_path = config.mijia.resolve_auth_path()
    client = get_mijia_client(auth_path, config.mijia.resolve_spec_cache_dir())
    ok, message = client.qr_login()
    if not ok:
        print(f"Login failed: {message}")
        raise SystemExit(1)
    print(f"Login succeeded. Auth saved to: {auth_path}")


if __name__ == "__main__":
    main()
