"""Air-conditioner control adapters."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .mijia_client import get_mijia_client

logger = logging.getLogger("ac")


@dataclass
class ACOpResult:
    ac_id: str
    ok: bool
    message: str = ""

    def to_dict(self) -> dict:
        return {"ac_id": self.ac_id, "ok": self.ok, "message": self.message}


@dataclass
class ZoneOpResult:
    area_code: str
    success_count: int = 0
    failure_count: int = 0
    results: List[ACOpResult] = field(default_factory=list)

    @property
    def all_ok(self) -> bool:
        return self.failure_count == 0 and self.success_count > 0

    @property
    def any_ok(self) -> bool:
        return self.success_count > 0

    def to_dict(self) -> dict:
        return {
            "ok": self.failure_count == 0,
            "area_code": self.area_code,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "results": [item.to_dict() for item in self.results],
        }


class ACController(ABC):
    def __init__(self, ac_config):
        self.ac_id = ac_config.ac_id
        self.name = ac_config.name
        self.last_error = ""

    @abstractmethod
    def turn_on(self, mode: str, temperature: float, fan_mode: str) -> bool:
        ...

    @abstractmethod
    def turn_off(self) -> bool:
        ...

    def set_swing(self, swing_mode: str) -> bool:
        return True

    def set_temperature(self, temperature: float) -> bool:
        return True

    def set_fan(self, fan_mode: str) -> bool:
        return True

    def set_mode(self, hvac_mode: str) -> bool:
        return True

    def get_state(self) -> Optional[dict]:
        return None


class MijiaCloudACController(ACController):
    def __init__(self, ac_config, app_config):
        super().__init__(ac_config)
        self._did = (ac_config.controller.did or "").strip()
        self._model = (ac_config.controller.model or "").strip()
        self._mapping = dict(ac_config.controller.mapping or {})
        auth_raw = ac_config.controller.auth_path or app_config.mijia.auth_path
        auth_path = Path(auth_raw)
        if not auth_path.is_absolute():
            auth_path = app_config.mijia.resolve_auth_path() if auth_raw == app_config.mijia.auth_path else (Path(__file__).resolve().parents[1] / auth_path).resolve()
        self._client = get_mijia_client(auth_path, app_config.mijia.resolve_spec_cache_dir())

    def _fail(self, message: str) -> bool:
        self.last_error = message
        logger.error("%s: %s", self.name, message)
        return False

    def _mapping_entry(self, key: str) -> Optional[dict]:
        value = self._mapping.get(key)
        if isinstance(value, dict):
            return value
        return None

    def _map_write_value(self, entry: dict, value: Any) -> Any:
        if key_map := entry.get("values"):
            return key_map.get(str(value), key_map.get(value, value))
        return value

    def _map_read_value(self, entry: dict, value: Any) -> Any:
        if isinstance(entry.get("values"), dict):
            inverse = {str(v): k for k, v in entry["values"].items()}
            return inverse.get(str(value), value)
        if "on_value" in entry and "off_value" in entry:
            if value == entry["on_value"]:
                return True
            if value == entry["off_value"]:
                return False
        return value

    def _apply(self, entry: Optional[dict], value: Any) -> bool:
        if entry is None:
            return True
        kind = entry.get("kind", "property")
        if kind == "property":
            ok, msg = self._client.set_property(
                self._did,
                int(entry["siid"]),
                int(entry["piid"]),
                self._map_write_value(entry, value),
            )
        elif kind == "action":
            payload = self._map_write_value(entry, value)
            if payload is None:
                payload = entry.get("value")
            if payload is not None and not isinstance(payload, list):
                payload = [payload]
            ok, msg = self._client.run_action(
                self._did,
                int(entry["siid"]),
                int(entry["aiid"]),
                payload,
            )
        else:
            return self._fail(f"unsupported mapping kind: {kind}")
        if not ok:
            return self._fail(msg)
        self.last_error = ""
        return True

    def _read(self, entry: Optional[dict]) -> tuple[bool, Any, str]:
        if entry is None:
            return False, None, "mapping missing"
        if entry.get("read") is False:
            return True, None, "skip"
        kind = entry.get("kind", "property")
        if kind != "property":
            return False, None, "read only supports property mappings"
        ok, value, message = self._client.get_property(self._did, int(entry["siid"]), int(entry["piid"]))
        if not ok:
            return False, None, message
        return True, self._map_read_value(entry, value), "ok"

    def turn_on(self, mode: str, temperature: float, fan_mode: str) -> bool:
        power_entry = self._mapping_entry("power")
        if power_entry is None:
            return self._fail("power mapping is required")
        ok = self._apply(power_entry, power_entry.get("on_value", True))
        ok = self._apply(self._mapping_entry("mode"), mode) and ok
        ok = self._apply(self._mapping_entry("temperature"), temperature) and ok
        ok = self._apply(self._mapping_entry("fan_mode"), fan_mode) and ok
        return ok

    def turn_off(self) -> bool:
        power_entry = self._mapping_entry("power")
        if power_entry is None:
            return self._fail("power mapping is required")
        return self._apply(power_entry, power_entry.get("off_value", False))

    def set_swing(self, swing_mode: str) -> bool:
        return self._apply(self._mapping_entry("swing_mode"), swing_mode)

    def set_temperature(self, temperature: float) -> bool:
        return self._apply(self._mapping_entry("temperature"), temperature)

    def set_fan(self, fan_mode: str) -> bool:
        return self._apply(self._mapping_entry("fan_mode"), fan_mode)

    def set_mode(self, hvac_mode: str) -> bool:
        return self._apply(self._mapping_entry("mode"), hvac_mode)

    def get_state(self) -> Optional[dict]:
        ready, ready_msg = self._client.auth_ready()
        if not ready:
            self.last_error = ready_msg
            return {
                "available": False,
                "state": None,
                "current_temperature": None,
                "hvac_action": None,
                "on": False,
                "mode": None,
                "temperature": None,
                "fan_mode": None,
                "swing_mode": None,
                "last_updated": self._client.timestamp(),
                "error": ready_msg,
            }

        power_entry = self._mapping_entry("power")
        power_ok, power_value, power_msg = self._read(power_entry) if power_entry else (False, None, "power mapping missing")
        mode_ok, mode_value, mode_msg = self._read(self._mapping_entry("mode")) if self._mapping_entry("mode") else (True, None, "skip")
        temp_ok, temp_value, temp_msg = self._read(self._mapping_entry("temperature")) if self._mapping_entry("temperature") else (True, None, "skip")
        current_ok, current_value, current_msg = self._read(self._mapping_entry("current_temperature")) if self._mapping_entry("current_temperature") else (True, None, "skip")
        fan_ok, fan_value, fan_msg = self._read(self._mapping_entry("fan_mode")) if self._mapping_entry("fan_mode") else (True, None, "skip")
        swing_ok, swing_value, swing_msg = self._read(self._mapping_entry("swing_mode")) if self._mapping_entry("swing_mode") else (True, None, "skip")

        # `power` is the only must-have read for availability; secondary props (mode/fan/swing/etc.)
        # may legitimately fail on devices like IR blasters that accept writes but reject reads.
        available = power_ok
        secondary_errors = [
            msg for ok, msg in (
                (mode_ok, mode_msg),
                (temp_ok, temp_msg),
                (current_ok, current_msg),
                (fan_ok, fan_msg),
                (swing_ok, swing_msg),
            ) if not ok
        ]
        on = bool(power_value) if power_ok else False
        mode = mode_value if mode_ok and mode_value is not None else ("off" if not on else None)
        hvac_action = "off" if not on else "running"

        if not power_ok:
            self.last_error = power_msg or "power read failed"
        elif secondary_errors:
            self.last_error = "; ".join(secondary_errors)
        else:
            self.last_error = ""

        return {
            "available": available,
            "state": mode if mode else ("off" if not on else None),
            "current_temperature": current_value if current_ok else None,
            "hvac_action": hvac_action,
            "on": on,
            "mode": mode,
            "temperature": temp_value if temp_ok else None,
            "fan_mode": fan_value if fan_ok else None,
            "swing_mode": swing_value if swing_ok else None,
            "last_updated": self._client.timestamp(),
            "error": self.last_error,
            "did": self._did,
            "model": self._model,
        }


def create_controller(ac_config, app_config) -> ACController:
    ctrl_type = ac_config.controller.type
    if ctrl_type == "mijia_cloud":
        return MijiaCloudACController(ac_config, app_config)
    raise ValueError(f"Unsupported AC controller type: {ctrl_type!r}")


class ACManager:
    def __init__(self, app_config):
        self._app_config = app_config
        self._by_id: Dict[str, ACController] = {}
        self._by_area: Dict[str, List[ACController]] = {}
        for ac in app_config.acs:
            if ac.enabled:
                self._add_controller(ac, app_config)

    def _add_controller(self, ac_config, app_config):
        ctrl = create_controller(ac_config, app_config)
        self._by_id[ac_config.ac_id] = ctrl
        self._by_area.setdefault(ac_config.area_code, []).append(ctrl)

    def add_ac(self, ac_config, app_config):
        if not ac_config.enabled:
            return
        self.remove_ac(ac_config.ac_id)
        self._add_controller(ac_config, app_config)

    def remove_ac(self, ac_id: str):
        ctrl = self._by_id.pop(ac_id, None)
        if ctrl is None:
            return
        for ctrls in self._by_area.values():
            if ctrl in ctrls:
                ctrls.remove(ctrl)

    def reload_ac(self, ac_config, app_config):
        self.add_ac(ac_config, app_config)

    def _run_zone(self, area_code: str, op) -> ZoneOpResult:
        result = ZoneOpResult(area_code=area_code)
        ctrls = self._by_area.get(area_code, [])
        if not ctrls:
            logger.warning("Area %s has no enabled AC controllers.", area_code)
            return result
        for ctrl in ctrls:
            try:
                ok = op(ctrl)
                msg = "applied" if ok else (ctrl.last_error or "failed")
            except Exception as exc:
                ok = False
                msg = str(exc)
                logger.exception("%s operation failed: %s", ctrl.name, exc)
            if ok:
                result.success_count += 1
            else:
                result.failure_count += 1
            result.results.append(ACOpResult(ac_id=ctrl.ac_id, ok=ok, message=msg))
        return result

    def turn_on_zone(self, area_code: str, mode: str, temperature: float, fan_mode: str) -> ZoneOpResult:
        return self._run_zone(area_code, lambda ctrl: ctrl.turn_on(mode, temperature, fan_mode))

    def turn_off_zone(self, area_code: str) -> ZoneOpResult:
        return self._run_zone(area_code, lambda ctrl: ctrl.turn_off())

    def set_zone_swing(self, area_code: str, swing_mode: str) -> ZoneOpResult:
        return self._run_zone(area_code, lambda ctrl: ctrl.set_swing(swing_mode))

    def get(self, ac_id: str):
        return self._by_id.get(ac_id)

    def refresh_all_states(self) -> Dict[str, dict]:
        results: Dict[str, dict] = {}
        for ac_id, ctrl in self._by_id.items():
            try:
                results[ac_id] = ctrl.get_state() or {
                    "available": False,
                    "error": ctrl.last_error or "state polling not implemented",
                }
            except Exception as exc:
                logger.exception("Failed to refresh AC %s: %s", ac_id, exc)
                results[ac_id] = {
                    "available": False,
                    "error": str(exc),
                }
        return results
