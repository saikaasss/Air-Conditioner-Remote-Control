"""Thread-safe Xiaomi cloud adapter used by the control service."""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

import requests

from .mijia_cloud_api import MijiaCloudAPI

SPEC_REPO_URL = "https://miot-spec.org/miot-spec-v2/instance?type={urn}"

logger = logging.getLogger("mijia")

_CLIENT_CACHE: Dict[str, "MijiaClient"] = {}
_CACHE_LOCK = Lock()

LOGIN_TIMEOUT_SECONDS = 120


class MijiaClient:
    def __init__(self, auth_path: Path, spec_cache_dir: Optional[Path] = None):
        self.auth_path = auth_path
        self.spec_cache_dir = spec_cache_dir
        self._api: Optional[MijiaCloudAPI] = None
        self._lock = Lock()

        self._session_lock = Lock()
        self._session: Optional[Dict[str, Any]] = None

    def _get_api(self) -> MijiaCloudAPI:
        with self._lock:
            if self._api is None:
                self._api = MijiaCloudAPI(self.auth_path)
            return self._api

    def _reset_api(self):
        with self._lock:
            self._api = None

    def auth_ready(self) -> Tuple[bool, str]:
        if not self.auth_path.exists():
            return False, f"missing auth file: {self.auth_path}"
        try:
            api = self._get_api()
        except Exception as exc:
            return False, f"init failed: {exc}"
        if not api.available:
            return False, "auth file exists but login is invalid or expired"
        return True, "ok"

    def auth_status(self) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "logged_in": False,
            "auth_file": str(self.auth_path),
            "user_id": None,
            "save_time": None,
        }
        if not self.auth_path.exists():
            info["message"] = "auth file not found"
            return info
        try:
            api = self._get_api()
        except Exception as exc:
            info["message"] = f"init failed: {exc}"
            return info
        info["user_id"] = api.auth_data.get("userId") or api.auth_data.get("cUserId")
        save_time = api.auth_data.get("saveTime")
        if isinstance(save_time, (int, float)) and save_time > 0:
            info["save_time"] = datetime.fromtimestamp(save_time / 1000).isoformat(timespec="seconds")
        info["logged_in"] = bool(api.available)
        if not info["logged_in"]:
            info["message"] = "login expired or invalid"
        return info

    def qr_login(self) -> Tuple[bool, str]:
        try:
            api = self._get_api()
            api.qr_login()
            return True, "login success"
        except Exception as exc:
            return False, str(exc)

    def login_session(self) -> Optional[Dict[str, Any]]:
        with self._session_lock:
            return None if self._session is None else dict(self._session)

    def start_login_session(self) -> Dict[str, Any]:
        """Start a non-blocking QR login. Reuses the previous session if still pending."""
        with self._session_lock:
            current = self._session
            if current and current.get("status") == "waiting":
                if time.time() < current.get("expires_at", 0):
                    return self._public_session(current)
                current["status"] = "expired"
                current["message"] = "previous QR session expired"

            self._reset_api()
            try:
                api = self._get_api()
                started = api.qr_start()
            except Exception as exc:
                logger.exception("qr_start failed")
                self._session = {
                    "token": secrets.token_urlsafe(16),
                    "status": "failed",
                    "message": str(exc),
                    "login_url": "",
                    "created_at": time.time(),
                    "expires_at": time.time(),
                }
                return self._public_session(self._session)

            if started.get("refreshed"):
                self._session = {
                    "token": secrets.token_urlsafe(16),
                    "status": "success",
                    "message": "token refreshed",
                    "login_url": "",
                    "created_at": time.time(),
                    "expires_at": time.time() + LOGIN_TIMEOUT_SECONDS,
                }
                return self._public_session(self._session)

            session = {
                "token": secrets.token_urlsafe(16),
                "status": "waiting",
                "message": "waiting for QR scan",
                "login_url": started["loginUrl"],
                "qr": started.get("qr", ""),
                "created_at": time.time(),
                "expires_at": time.time() + LOGIN_TIMEOUT_SECONDS,
                "_lp": started["lp"],
                "_headers": started["headers"],
            }
            self._session = session

        thread = threading.Thread(
            target=self._run_login_session,
            args=(session["token"],),
            name="mijia-qr-login",
            daemon=True,
        )
        thread.start()
        return self._public_session(session)

    def _run_login_session(self, token: str):
        with self._session_lock:
            session = self._session
            if not session or session.get("token") != token:
                return
            lp_url = session["_lp"]
            headers = session["_headers"]
        try:
            api = self._get_api()
            api.qr_finish(lp_url, headers, timeout=LOGIN_TIMEOUT_SECONDS)
            with self._session_lock:
                if self._session and self._session.get("token") == token:
                    self._session["status"] = "success"
                    self._session["message"] = "login success"
        except Exception as exc:
            logger.warning("QR login failed: %s", exc)
            with self._session_lock:
                if self._session and self._session.get("token") == token:
                    msg = str(exc) or "login failed"
                    self._session["status"] = "expired" if "超时" in msg or "timeout" in msg.lower() else "failed"
                    self._session["message"] = msg

    @staticmethod
    def _public_session(session: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "token": session.get("token"),
            "status": session.get("status"),
            "message": session.get("message"),
            "login_url": session.get("login_url", ""),
            "expires_at": session.get("expires_at"),
        }

    def logout(self) -> Tuple[bool, str]:
        with self._session_lock:
            self._session = None
        self._reset_api()
        try:
            if self.auth_path.exists():
                self.auth_path.unlink()
        except Exception as exc:
            return False, f"failed to delete auth file: {exc}"
        return True, "logged out"

    def set_property(self, did: str, siid: int, piid: int, value: Any) -> Tuple[bool, str]:
        try:
            api = self._get_api()
            result = api.set_devices_prop({"did": did, "siid": siid, "piid": piid, "value": value})
            code = int(result.get("code", -1))
            if code in (0, 1):
                return True, result.get("message", "ok")
            return False, result.get("message", f"set failed with code {code}")
        except Exception as exc:
            return False, str(exc)

    def run_action(self, did: str, siid: int, aiid: int, value: Optional[list] = None) -> Tuple[bool, str]:
        payload = {"did": did, "siid": siid, "aiid": aiid}
        if value is not None:
            payload["value"] = value
        try:
            api = self._get_api()
            result = api.run_action(payload)
            code = int(result.get("code", -1))
            if code in (0, 1):
                return True, result.get("message", "ok")
            return False, result.get("message", f"action failed with code {code}")
        except Exception as exc:
            return False, str(exc)

    def list_devices(self) -> Tuple[bool, List[Dict[str, Any]], str]:
        try:
            api = self._get_api()
        except Exception as exc:
            return False, [], str(exc)
        devices: List[Dict[str, Any]] = []
        start_did = ""
        try:
            while True:
                payload: Dict[str, Any] = {"limit": 200, "getVirtualModel": True, "getHuamiDevices": 0}
                if start_did:
                    payload["startDid"] = start_did
                result = api._request("/v2/home/device_list_page", payload)
                page = result.get("list", []) if isinstance(result, dict) else []
                devices.extend(page)
                next_did = result.get("nextStartDid") if isinstance(result, dict) else None
                if not next_did or not page:
                    break
                start_did = next_did
        except Exception as exc:
            return False, devices, str(exc)
        return True, devices, "ok"

    def get_spec(self, urn: str) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        cache_path = self._spec_cache_path(urn)
        if cache_path and cache_path.exists():
            try:
                with open(cache_path, "r", encoding="utf-8") as fh:
                    return True, json.load(fh), "cached"
            except Exception:
                pass
        try:
            response = requests.get(SPEC_REPO_URL.format(urn=urn), timeout=15)
            response.raise_for_status()
            spec = response.json()
        except Exception as exc:
            return False, None, str(exc)
        if cache_path:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                with open(cache_path, "w", encoding="utf-8") as fh:
                    json.dump(spec, fh, ensure_ascii=False, indent=2)
            except Exception as exc:
                logger.warning("failed to write spec cache %s: %s", cache_path, exc)
        return True, spec, "ok"

    def _spec_cache_path(self, urn: str) -> Optional[Path]:
        if not self.spec_cache_dir:
            return None
        safe = urn.replace(":", "_").replace("/", "_")
        return self.spec_cache_dir / f"{safe}.json"

    def get_property(self, did: str, siid: int, piid: int) -> Tuple[bool, Any, str]:
        try:
            api = self._get_api()
            result = api.get_devices_prop({"did": did, "siid": siid, "piid": piid})
            code = int(result.get("code", -1))
            if code == 0:
                return True, result.get("value"), "ok"
            return False, None, result.get("message", f"get failed with code {code}")
        except Exception as exc:
            return False, None, str(exc)

    def timestamp(self) -> str:
        return datetime.now().isoformat(timespec="seconds")


def get_mijia_client(auth_path: Path, spec_cache_dir: Optional[Path] = None) -> MijiaClient:
    key = str(auth_path.resolve())
    with _CACHE_LOCK:
        client = _CLIENT_CACHE.get(key)
        if client is None:
            logger.info("Creating mijia client for %s", auth_path)
            client = MijiaClient(auth_path=auth_path, spec_cache_dir=spec_cache_dir)
            _CLIENT_CACHE[key] = client
        return client


def get_default_client(app_config) -> MijiaClient:
    return get_mijia_client(
        app_config.mijia.resolve_auth_path(),
        app_config.mijia.resolve_spec_cache_dir(),
    )
