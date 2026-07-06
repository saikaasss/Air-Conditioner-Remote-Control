"""List all devices under the logged-in Mijia account.

Useful for finding the ``did`` / ``model`` values to fill into ``acs.yaml``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import load_config
from app.mijia_client import get_mijia_client


def fetch_all_devices(api):
    devices = []
    start_did = ""
    while True:
        payload = {"limit": 200, "getVirtualModel": True, "getHuamiDevices": 0}
        if start_did:
            payload["startDid"] = start_did
        result = api._request("/v2/home/device_list_page", payload)
        page = result.get("list", []) if isinstance(result, dict) else []
        devices.extend(page)
        next_did = result.get("nextStartDid") if isinstance(result, dict) else None
        if not next_did or len(page) == 0:
            break
        start_did = next_did
    return devices


def main():
    parser = argparse.ArgumentParser(description="List Mijia devices")
    parser.add_argument("--ac-only", action="store_true", help="only show air conditioners")
    parser.add_argument("--json", action="store_true", help="dump full raw JSON")
    args = parser.parse_args()

    config = load_config()
    auth_path = config.mijia.resolve_auth_path()
    client = get_mijia_client(auth_path, config.mijia.resolve_spec_cache_dir())

    ready, msg = client.auth_ready()
    if not ready:
        print(f"NOT LOGGED IN: {msg}")
        raise SystemExit(2)

    api = client._get_api()
    try:
        devices = fetch_all_devices(api)
    except Exception as exc:
        print(f"API call failed: {exc}")
        raise SystemExit(1)

    if args.ac_only:
        devices = [d for d in devices if "aircondition" in (d.get("model") or "").lower() or "airconditioner" in (d.get("model") or "").lower()]

    if args.json:
        print(json.dumps(devices, ensure_ascii=False, indent=2))
        return

    if not devices:
        print("No devices found.")
        return

    rows = []
    for d in devices:
        rows.append({
            "did": d.get("did") or "",
            "model": d.get("model") or "",
            "name": d.get("name") or "",
            "online": "online" if d.get("isOnline") else "offline",
            "room": (d.get("home_owner_name") or "") or (d.get("rid") or ""),
        })

    w_did = max(20, max(len(r["did"]) for r in rows))
    w_model = max(28, max(len(r["model"]) for r in rows))
    w_name = max(16, max(len(r["name"]) for r in rows))

    header = f"{'DID':<{w_did}}  {'Model':<{w_model}}  {'Name':<{w_name}}  Online"
    print(header)
    print("-" * len(header))
    for r in rows:
        print(f"{r['did']:<{w_did}}  {r['model']:<{w_model}}  {r['name']:<{w_name}}  {r['online']}")
    print(f"\nTotal: {len(rows)} device(s)")


if __name__ == "__main__":
    main()
