"""Minimal Xiaomi Mijia cloud API client used by the control service."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import locale
import random
import time
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any, Optional
from urllib import parse

import requests
import tzlocal
from Crypto.Cipher import ARC4
from qrcode import QRCode


def _gen_nonce() -> str:
    millis = int(round(time.time() * 1000))
    payload = (random.getrandbits(64) - 2**63).to_bytes(8, "big", signed=True)
    part2 = int(millis / 60000)
    payload += part2.to_bytes(((part2.bit_length() + 7) // 8), "big")
    return base64.b64encode(payload).decode("utf-8")


def _get_signed_nonce(ssecurity: str, nonce: str) -> str:
    sha = hashlib.sha256()
    sha.update(base64.b64decode(ssecurity.encode("utf-8")))
    sha.update(base64.b64decode(nonce.encode("utf-8")))
    return base64.b64encode(sha.digest()).decode("utf-8")


def _encrypt_rc4(password: str, payload: str) -> str:
    cipher = ARC4.new(base64.b64decode(password))
    cipher.encrypt(bytes(1024))
    return base64.b64encode(cipher.encrypt(payload.encode("utf-8"))).decode("utf-8")


def _decrypt_rc4(password: str, payload: str) -> bytes:
    cipher = ARC4.new(base64.b64decode(password))
    cipher.encrypt(bytes(1024))
    return cipher.encrypt(base64.b64decode(payload))


def _gen_enc_signature(uri: str, method: str, signed_nonce: str, params: dict[str, str]) -> str:
    signature_params = [method.upper(), uri]
    for key, value in params.items():
        signature_params.append(f"{key}={value}")
    signature_params.append(signed_nonce)
    raw = "&".join(signature_params)
    return base64.b64encode(hashlib.sha1(raw.encode("utf-8")).digest()).decode("utf-8")


def _generate_enc_params(uri: str, method: str, signed_nonce: str, nonce: str, params: dict[str, str], ssecurity: str):
    params["rc4_hash__"] = _gen_enc_signature(uri, method, signed_nonce, params)
    for key, value in list(params.items()):
        params[key] = _encrypt_rc4(signed_nonce, value)
    params.update(
        {
            "signature": _gen_enc_signature(uri, method, signed_nonce, params),
            "ssecurity": ssecurity,
            "_nonce": nonce,
        }
    )
    return params


def _decrypt_response(ssecurity: str, nonce: str, payload: str) -> str:
    decrypted = _decrypt_rc4(_get_signed_nonce(ssecurity, nonce), payload)
    try:
        return decrypted.decode("utf-8")
    except UnicodeDecodeError:
        compressed_file = BytesIO(decrypted)
        return gzip.GzipFile(fileobj=compressed_file, mode="rb").read().decode("utf-8")


class MijiaCloudError(RuntimeError):
    pass


class MijiaLoginError(MijiaCloudError):
    pass


class MijiaCloudAPI:
    def __init__(self, auth_path: str | Path):
        self.locale = locale.getlocale()[0] if locale.getlocale()[0] else "zh_CN"
        if "_" not in self.locale:
            self.locale = "zh_CN"

        self.api_base_url = "https://api.mijia.tech/app"
        self.login_url = "https://account.xiaomi.com/longPolling/loginUrl"
        self.service_login_url = (
            f"https://account.xiaomi.com/pass/serviceLogin?_json=true&sid=mijia&_locale={self.locale}"
        )
        self.auth_path = Path(auth_path)
        self.auth_path.parent.mkdir(parents=True, exist_ok=True)
        self.auth_data = {}
        self.session: Optional[requests.Session] = None
        self._available_cache: Optional[bool] = None
        self._available_cache_time = 0
        if self.auth_path.exists():
            with open(self.auth_path, "r", encoding="utf-8") as handle:
                self.auth_data = json.load(handle)
            self._init_session()

    @property
    def pass_o(self) -> str:
        if "pass_o" not in self.auth_data:
            self.auth_data["pass_o"] = "".join(random.choices("0123456789abcdef", k=16))
        return self.auth_data["pass_o"]

    @property
    def device_id(self) -> str:
        if "deviceId" not in self.auth_data:
            self.auth_data["deviceId"] = "".join(
                random.choices("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_-", k=16)
            )
        return self.auth_data["deviceId"]

    @property
    def user_agent(self) -> str:
        if "ua" not in self.auth_data:
            ua_id1 = "".join(random.choices("0123456789ABCDEF", k=40))
            ua_id2 = "".join(random.choices("0123456789ABCDEF", k=32))
            ua_id3 = "".join(random.choices("0123456789ABCDEF", k=32))
            ua_id4 = "".join(random.choices("0123456789ABCDEF", k=40))
            country = self.locale.split("_")[1] if self.locale else "CN"
            self.auth_data["ua"] = (
                "Android-15-11.0.701-Xiaomi-23046RP50C-OS2.0.212.0.VMYCNXM-"
                f"{ua_id1}-{country}-{ua_id3}-{ua_id2}-SmartHome-MI_APP_STORE-{ua_id1}|{ua_id4}|{self.pass_o}-64"
            )
        return self.auth_data["ua"]

    def _init_session(self):
        self.session = requests.Session()
        timezone_name = tzlocal.get_localzone_name()
        offset = datetime.now().astimezone().strftime("%z")
        headers = {
            "User-Agent": self.user_agent,
            "accept-encoding": "identity",
            "Content-Type": "application/x-www-form-urlencoded",
            "miot-accept-encoding": "GZIP",
            "miot-encrypt-algorithm": "ENCRYPT-RC4",
            "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
        }
        if self.auth_data.get("cUserId") and self.auth_data.get("serviceToken"):
            headers["Cookie"] = (
                f"cUserId={self.auth_data['cUserId']};"
                f"yetAnotherServiceToken={self.auth_data['serviceToken']};"
                f"serviceToken={self.auth_data['serviceToken']};"
                f"timezone_id={timezone_name};"
                f"timezone=GMT{offset[:3]}:{offset[3:]};"
                f"is_daylight={time.daylight};"
                f"dst_offset={time.localtime().tm_isdst * 60 * 60 * 1000};"
                "channel=MI_APP_STORE;"
                f"countryCode={self.locale.split('_')[1] if self.locale else 'CN'};"
                f"PassportDeviceId={self.device_id};"
                f"locale={self.locale}"
            )
        self.session.headers.update(headers)

    def _save_auth_data(self):
        self.auth_data["saveTime"] = int(time.time() * 1000)
        with open(self.auth_path, "w", encoding="utf-8") as handle:
            json.dump(self.auth_data, handle, indent=2, ensure_ascii=False)

    def _parse_service_ret(self, response: requests.Response) -> dict:
        return json.loads(response.text.replace("&&&START&&&", ""))

    def _handle_ret(self, response: requests.Response, verify_code: bool = True) -> dict:
        if response.status_code != 200:
            raise MijiaLoginError(f"HTTP {response.status_code}: {response.text}")
        payload = self._parse_service_ret(response)
        if verify_code and payload.get("code", 0) != 0:
            raise MijiaLoginError(f"code={payload['code']}, message={payload.get('desc', 'login failed')}")
        return payload

    def _get_location(self) -> dict:
        headers = {
            "User-Agent": self.user_agent,
            "Connection": "keep-alive",
            "Accept-Encoding": "gzip",
            "Content-Type": "application/x-www-form-urlencoded",
            "Cookie": (
                f"deviceId={self.device_id};"
                f"pass_o={self.pass_o};"
                f"passToken={self.auth_data.get('passToken', '')};"
                f"userId={self.auth_data.get('userId', '')};"
                f"cUserId={self.auth_data.get('cUserId', '')};"
                f"uLocale={self.locale};"
            ),
        }
        response = requests.get(self.service_login_url, headers=headers, timeout=10)
        payload = self._handle_ret(response, verify_code=False)
        location = payload["location"]
        if payload.get("code") == 0:
            assert self.session is not None
            ret = self.session.get(location, timeout=10)
            if ret.status_code == 200 and ret.text == "ok":
                self.auth_data.update(self.session.cookies.get_dict())
                self.auth_data["ssecurity"] = payload["ssecurity"]
                return {"code": 0, "message": "token refreshed"}
        location_data = parse.parse_qs(parse.urlparse(location).query)
        return {key: value[0] for key, value in location_data.items()}

    def refresh_token(self):
        if self.available:
            return self.auth_data
        if not self.session:
            self._init_session()
        location_data = self._get_location()
        if location_data.get("code") == 0 and location_data.get("message") == "token refreshed":
            self._save_auth_data()
            self._init_session()
            return self.auth_data
        raise MijiaLoginError("token refresh failed")

    def check_new_msg(self, begin_at: int = int(time.time()) - 3600, refresh_token: bool = True) -> dict:
        return self._request("/v2/message/v2/check_new_msg", {"begin_at": begin_at}, refresh_token=refresh_token)

    @property
    def available(self) -> bool:
        if not self.auth_data:
            return False
        required = {"ua", "ssecurity", "userId", "cUserId", "serviceToken"}
        if any(key not in self.auth_data for key in required):
            return False
        current_time = int(time.time())
        if current_time - self._available_cache_time < 60:
            return bool(self._available_cache)
        try:
            self.check_new_msg(refresh_token=False)
        except Exception:
            self._available_cache = None
            self._available_cache_time = 0
            return False
        self._available_cache = True
        self._available_cache_time = current_time
        return True

    def qr_start(self) -> dict:
        """Start a QR login: returns either a refreshed auth dict or {loginUrl, lp, qr, headers}.

        When the existing token can be refreshed silently, this writes the new auth file and
        returns {"refreshed": True, "auth": ...}. Otherwise it returns the raw login URL plus
        the long-poll URL the caller should hit to wait for scan completion.
        """
        if not self.session:
            self._init_session()
        location_data = self._get_location()
        if location_data.get("code") == 0 and location_data.get("message") == "token refreshed":
            self._save_auth_data()
            self._init_session()
            return {"refreshed": True, "auth": self.auth_data}

        location_data.update(
            {
                "theme": "",
                "bizDeviceType": "",
                "_hasLogo": "false",
                "_qrsize": "240",
                "_dc": str(int(time.time() * 1000)),
            }
        )
        url = self.login_url + "?" + parse.urlencode(location_data)
        headers = {
            "User-Agent": self.user_agent,
            "Accept-Encoding": "gzip",
            "Content-Type": "application/x-www-form-urlencoded",
            "Connection": "keep-alive",
        }
        login_ret = requests.get(url, headers=headers, timeout=10)
        login_data = self._handle_ret(login_ret)
        return {
            "refreshed": False,
            "loginUrl": login_data["loginUrl"],
            "lp": login_data["lp"],
            "qr": login_data.get("qr", ""),
            "headers": headers,
        }

    def qr_finish(self, lp_url: str, headers: dict, timeout: int = 120) -> dict:
        """Block on the long-poll URL returned by ``qr_start`` until the user scans the QR."""
        session = requests.Session()
        try:
            lp_ret = session.get(lp_url, headers=headers, timeout=timeout)
            lp_data = self._handle_ret(lp_ret)
        except requests.exceptions.Timeout as exc:
            raise MijiaLoginError("二维码登录超时") from exc

        auth_keys = ["psecurity", "nonce", "ssecurity", "passToken", "userId", "cUserId"]
        for key in auth_keys:
            self.auth_data[key] = lp_data[key]
        callback_url = lp_data["location"]
        session.get(callback_url, headers=headers, timeout=10)
        self.auth_data.update(session.cookies.get_dict())
        self.auth_data.update(
            {
                "expireTime": int((datetime.now() + timedelta(days=30)).timestamp() * 1000),
            }
        )
        self._save_auth_data()
        self._init_session()
        return self.auth_data

    def qr_login(self) -> dict:
        """Blocking helper kept for the CLI tool — prints a QR to stdout and waits."""
        started = self.qr_start()
        if started.get("refreshed"):
            return started["auth"]
        self._print_qr(started["loginUrl"])
        print(f"登录二维码 ID: {started['qr']}")
        return self.qr_finish(started["lp"], started["headers"])

    def _request(self, uri: str, data: dict, refresh_token: bool = True) -> dict:
        if refresh_token:
            self.refresh_token()
        if not self.session:
            self._init_session()
        params = {"data": json.dumps(data, separators=(",", ":"))}
        nonce = _gen_nonce()
        signed_nonce = _get_signed_nonce(self.auth_data["ssecurity"], nonce)
        params = _generate_enc_params(uri, "POST", signed_nonce, nonce, params, self.auth_data["ssecurity"])
        response = self.session.post(f"{self.api_base_url}{uri}", data=params, timeout=10)
        try:
            payload = json.loads(response.text)
        except json.JSONDecodeError:
            payload = json.loads(_decrypt_response(self.auth_data["ssecurity"], nonce, response.text))
        if payload.get("code", 0) != 0 or "result" not in payload:
            raise MijiaCloudError(payload.get("message", payload.get("desc", "cloud request failed")))
        return payload["result"]

    def get_devices_prop(self, data: list[dict] | dict) -> list[dict] | dict:
        params = [data] if isinstance(data, dict) else data
        result = self._request("/miotspec/prop/get", {"params": params, "datasource": 1})
        if isinstance(data, dict) and len(result) == 1:
            return result[0]
        return result

    def set_devices_prop(self, data: list[dict] | dict) -> list[dict] | dict:
        params = [data] if isinstance(data, dict) else data
        result = self._request("/miotspec/prop/set", {"params": params})
        for item in result:
            item.setdefault("message", "ok" if int(item.get("code", -1)) in (0, 1) else "failed")
        if isinstance(data, dict) and len(result) == 1:
            return result[0]
        return result

    def run_action(self, data: list[dict] | dict) -> list[dict] | dict:
        params = [data] if isinstance(data, dict) else data
        result = []
        for item in params:
            payload = self._request("/miotspec/action", {"params": item})
            payload.setdefault("message", "ok" if int(payload.get("code", -1)) in (0, 1) else "failed")
            result.append(payload)
        if isinstance(data, dict) and len(result) == 1:
            return result[0]
        return result

    @staticmethod
    def _print_qr(login_url: str, box_size: int = 10):
        qr = QRCode(border=1, box_size=box_size)
        qr.add_data(login_url)
        try:
            qr.print_ascii(invert=True, tty=True)
        except OSError:
            qr.print_ascii(invert=True, tty=False)
