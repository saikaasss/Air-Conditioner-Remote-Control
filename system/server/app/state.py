"""In-memory state store for PCs, zones and AC devices."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

from .config import ACConfig, AppConfig, AreaConfig, PCConfig

logger = logging.getLogger("state")


@dataclass
class PCState:
    pc_id: str
    hostname: str
    seat_no: str
    area_code: str
    online: bool = False
    last_seen: Optional[datetime] = None
    last_event: Optional[str] = None
    ip: str = ""


@dataclass
class ZoneState:
    area_code: str
    area_name: str
    shutdown_delay_seconds: int
    default_temperature: float
    default_hvac_mode: str
    default_fan_mode: str
    default_swing_mode: str = "off"
    auto_control: bool = True
    manual_override: bool = False
    ac_on: bool = False
    timer_end: Optional[datetime] = None
    has_pcs: bool = True
    _online_pcs: set = field(default_factory=set, repr=False)

    @property
    def online_count(self) -> int:
        return len(self._online_pcs)

    @property
    def timer_remaining(self) -> Optional[int]:
        if self.timer_end is None:
            return None
        remaining = int((self.timer_end - datetime.now()).total_seconds())
        return max(0, remaining)


@dataclass
class ACState:
    ac_id: str
    area_code: str
    name: str
    on: bool = False
    mode: str = "cool"
    temperature: float = 26.0
    fan_mode: str = "auto"
    swing_mode: str = "off"
    provider_state: Optional[str] = None
    provider_current_temp: Optional[float] = None
    provider_hvac_action: Optional[str] = None
    provider_last_updated: Optional[str] = None
    provider_available: bool = False
    provider_error: str = ""


@dataclass
class LogEntry:
    ts: str
    level: str
    msg: str


class StateManager:
    MAX_LOGS = 200

    def __init__(self, config: AppConfig):
        self._lock = threading.Lock()
        self._listeners: List[Callable] = []
        self.pcs: Dict[str, PCState] = {}
        self.zones: Dict[str, ZoneState] = {}
        self.acs: Dict[str, ACState] = {}
        self.logs: List[LogEntry] = []
        self._init_from_config(config)

    def _init_from_config(self, config: AppConfig):
        for area in config.areas:
            self._upsert_zone(area)
        for pc in config.pcs:
            if pc.enabled:
                self._upsert_pc(pc)
        for ac in config.acs:
            if ac.enabled:
                self._upsert_ac(ac)

    def add_listener(self, fn: Callable):
        self._listeners.append(fn)

    def _notify(self):
        for fn in self._listeners:
            try:
                fn()
            except Exception as exc:
                logger.error("State listener failed: %s", exc)

    def _upsert_zone(self, area: AreaConfig):
        existing = self.zones.get(area.area_code)
        if existing:
            existing.area_name = area.area_name
            existing.shutdown_delay_seconds = area.shutdown_delay_seconds
            existing.default_temperature = area.default_temperature
            existing.default_hvac_mode = area.default_hvac_mode
            existing.default_fan_mode = area.default_fan_mode
            existing.default_swing_mode = area.default_swing_mode
            existing.auto_control = area.auto_control_enabled
            existing.has_pcs = area.has_pcs
        else:
            self.zones[area.area_code] = ZoneState(
                area_code=area.area_code,
                area_name=area.area_name,
                shutdown_delay_seconds=area.shutdown_delay_seconds,
                default_temperature=area.default_temperature,
                default_hvac_mode=area.default_hvac_mode,
                default_fan_mode=area.default_fan_mode,
                default_swing_mode=area.default_swing_mode,
                auto_control=area.auto_control_enabled,
                has_pcs=area.has_pcs,
            )

    def upsert_zone(self, area: AreaConfig):
        with self._lock:
            self._upsert_zone(area)
        self._notify()

    def remove_zone(self, area_code: str):
        with self._lock:
            self.zones.pop(area_code, None)
        self._notify()

    def _upsert_pc(self, pc: PCConfig):
        existing = self.pcs.get(pc.pc_id)
        if existing:
            old_area = existing.area_code
            existing.hostname = pc.hostname
            existing.seat_no = pc.seat_no
            existing.area_code = pc.area_code
            existing.ip = pc.ip
            if old_area != pc.area_code and existing.online:
                if old_area in self.zones:
                    self.zones[old_area]._online_pcs.discard(pc.pc_id)
                if pc.area_code in self.zones:
                    self.zones[pc.area_code]._online_pcs.add(pc.pc_id)
        else:
            self.pcs[pc.pc_id] = PCState(
                pc_id=pc.pc_id,
                hostname=pc.hostname,
                seat_no=pc.seat_no,
                area_code=pc.area_code,
                ip=pc.ip,
            )

    def upsert_pc(self, pc: PCConfig):
        with self._lock:
            self._upsert_pc(pc)
        self._notify()

    def remove_pc(self, pc_id: str):
        with self._lock:
            pc = self.pcs.pop(pc_id, None)
            if pc and pc.area_code in self.zones:
                self.zones[pc.area_code]._online_pcs.discard(pc_id)
        self._notify()

    def _upsert_ac(self, ac: ACConfig):
        existing = self.acs.get(ac.ac_id)
        if existing:
            existing.area_code = ac.area_code
            existing.name = ac.name
        else:
            self.acs[ac.ac_id] = ACState(
                ac_id=ac.ac_id,
                area_code=ac.area_code,
                name=ac.name,
            )

    def upsert_ac(self, ac: ACConfig):
        with self._lock:
            self._upsert_ac(ac)
        self._notify()

    def remove_ac(self, ac_id: str):
        with self._lock:
            self.acs.pop(ac_id, None)
        self._notify()

    def set_ac_settings(self, ac_id: str, mode=None, temperature=None, fan_mode=None, swing_mode=None):
        with self._lock:
            ac = self.acs.get(ac_id)
            if not ac:
                return
            if mode is not None:
                ac.mode = mode
            if temperature is not None:
                ac.temperature = float(temperature)
            if fan_mode is not None:
                ac.fan_mode = fan_mode
            if swing_mode is not None:
                ac.swing_mode = swing_mode
        self._notify()

    def update_ac_from_provider(self, ac_id: str, payload: Optional[dict]):
        with self._lock:
            ac = self.acs.get(ac_id)
            if not ac:
                return
            if not payload:
                ac.provider_available = False
                ac.provider_state = None
                ac.provider_current_temp = None
                ac.provider_hvac_action = None
                ac.provider_last_updated = datetime.now().isoformat(timespec="seconds")
                ac.provider_error = "empty state payload"
            else:
                ac.provider_available = bool(payload.get("available", False))
                ac.provider_state = payload.get("state")
                ac.provider_current_temp = payload.get("current_temperature")
                ac.provider_hvac_action = payload.get("hvac_action")
                ac.provider_last_updated = payload.get("last_updated")
                ac.provider_error = payload.get("error", "")
                if ac.provider_available:
                    ac.on = bool(payload.get("on", ac.on))
                    if payload.get("mode") is not None:
                        ac.mode = payload["mode"]
                    if payload.get("temperature") is not None:
                        ac.temperature = float(payload["temperature"])
                    if payload.get("fan_mode") is not None:
                        ac.fan_mode = payload["fan_mode"]
                    if payload.get("swing_mode") is not None:
                        ac.swing_mode = payload["swing_mode"]
        self._notify()

    def set_pc_online(self, pc_id: str, online: bool) -> Optional[Tuple[str, int, int]]:
        with self._lock:
            pc = self.pcs.get(pc_id)
            if pc is None:
                logger.warning("Unknown PC: %s", pc_id)
                return None
            pc.last_seen = datetime.now()
            if pc.online == online:
                return None

            pc.online = online
            zone = self.zones.get(pc.area_code)
            if zone is None:
                return None

            old_count = zone.online_count
            if online:
                zone._online_pcs.add(pc_id)
            else:
                zone._online_pcs.discard(pc_id)
            new_count = zone.online_count

        self._notify()
        return pc.area_code, old_count, new_count

    def set_pc_event(self, pc_id: str, event_type: str, ip: str = ""):
        with self._lock:
            pc = self.pcs.get(pc_id)
            if pc is None:
                return
            pc.last_event = event_type
            pc.last_seen = datetime.now()
            if ip:
                pc.ip = ip
        self._notify()

    def find_pc_by_ip(self, ip: str) -> Optional[str]:
        if not ip:
            return None
        with self._lock:
            for pc in self.pcs.values():
                if pc.ip == ip:
                    return pc.pc_id
        return None

    def list_probe_targets(self) -> List[Tuple[str, str]]:
        with self._lock:
            return [(pc.pc_id, pc.ip) for pc in self.pcs.values() if pc.ip]

    def set_zone_auto_control(self, area_code: str, enabled: bool):
        with self._lock:
            zone = self.zones.get(area_code)
            if zone:
                zone.auto_control = enabled
        self._notify()

    def set_zone_manual_override(self, area_code: str, enabled: bool):
        with self._lock:
            zone = self.zones.get(area_code)
            if zone:
                zone.manual_override = enabled
        self._notify()

    def set_zone_ac_on(self, area_code: str, on: bool):
        with self._lock:
            zone = self.zones.get(area_code)
            if zone:
                zone.ac_on = on
            for ac in self.acs.values():
                if ac.area_code == area_code:
                    ac.on = on
        self._notify()

    def set_zone_timer(self, area_code: str, end: Optional[datetime]):
        with self._lock:
            zone = self.zones.get(area_code)
            if zone:
                zone.timer_end = end
        self._notify()

    def add_log(self, level: str, msg: str):
        entry = LogEntry(
            ts=datetime.now().strftime("%H:%M:%S"),
            level=level,
            msg=msg,
        )
        with self._lock:
            self.logs.append(entry)
            if len(self.logs) > self.MAX_LOGS:
                self.logs = self.logs[-self.MAX_LOGS :]
        self._notify()

    def snapshot(self) -> dict:
        with self._lock:
            zones = [
                {
                    "area_code": z.area_code,
                    "area_name": z.area_name,
                    "online_count": z.online_count,
                    "auto_control": z.auto_control,
                    "manual_override": z.manual_override,
                    "ac_on": z.ac_on,
                    "timer_remaining": z.timer_remaining,
                    "shutdown_delay_seconds": z.shutdown_delay_seconds,
                    "default_temperature": z.default_temperature,
                    "default_hvac_mode": z.default_hvac_mode,
                    "default_fan_mode": z.default_fan_mode,
                    "default_swing_mode": z.default_swing_mode,
                    "has_pcs": z.has_pcs,
                }
                for z in self.zones.values()
            ]

            pcs = [
                {
                    "pc_id": p.pc_id,
                    "hostname": p.hostname,
                    "seat_no": p.seat_no,
                    "area_code": p.area_code,
                    "ip": p.ip,
                    "online": p.online,
                    "last_event": p.last_event,
                    "last_seen": p.last_seen.strftime("%H:%M:%S") if p.last_seen else None,
                }
                for p in self.pcs.values()
            ]

            acs = [
                {
                    "ac_id": a.ac_id,
                    "area_code": a.area_code,
                    "name": a.name,
                    "on": a.on,
                    "mode": a.mode,
                    "temperature": a.temperature,
                    "fan_mode": a.fan_mode,
                    "swing_mode": a.swing_mode,
                    "provider_state": a.provider_state,
                    "provider_current_temp": a.provider_current_temp,
                    "provider_hvac_action": a.provider_hvac_action,
                    "provider_last_updated": a.provider_last_updated,
                    "provider_available": a.provider_available,
                    "provider_error": a.provider_error,
                }
                for a in self.acs.values()
            ]

            logs = [{"ts": l.ts, "level": l.level, "msg": l.msg} for l in reversed(self.logs[-50:])]

        total_online = sum(1 for p in pcs if p["online"])
        active_zones = sum(1 for z in zones if z["online_count"] > 0)
        return {
            "summary": {
                "total_pcs": len(pcs),
                "online_pcs": total_online,
                "active_zones": active_zones,
            },
            "zones": zones,
            "pcs": pcs,
            "acs": acs,
            "logs": logs,
        }
