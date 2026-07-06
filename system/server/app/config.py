"""Application configuration loading."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

_HERE = Path(__file__).resolve().parent.parent
CONFIG_DIR = _HERE / "config"
DATA_DIR = _HERE / "data"


@dataclass
class PCConfig:
    pc_id: str
    hostname: str
    seat_no: str
    area_code: str
    ip: str = ""
    enabled: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class AreaConfig:
    area_code: str
    area_name: str
    shutdown_delay_seconds: int = 600
    default_temperature: float = 26.0
    default_hvac_mode: str = "cool"
    default_fan_mode: str = "auto"
    default_swing_mode: str = "off"
    auto_control_enabled: bool = True
    has_pcs: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ACControllerConfig:
    type: str = "mijia_cloud"
    did: str = ""
    model: str = ""
    auth_path: str = ""
    mapping: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        data = asdict(self)
        if not self.did:
            data.pop("did", None)
        if not self.model:
            data.pop("model", None)
        if not self.auth_path:
            data.pop("auth_path", None)
        if not self.mapping:
            data.pop("mapping", None)
        return data


@dataclass
class ACConfig:
    ac_id: str
    area_code: str
    name: str
    enabled: bool = True
    controller: ACControllerConfig = field(default_factory=ACControllerConfig)

    def to_dict(self) -> dict:
        return {
            "ac_id": self.ac_id,
            "area_code": self.area_code,
            "name": self.name,
            "enabled": self.enabled,
            "controller": self.controller.to_dict(),
        }


@dataclass
class ServerConfig:
    host: str = "0.0.0.0"
    port: int = 8080
    admin_token: str = ""


@dataclass
class MijiaConfig:
    auth_path: str = "data/mijia/auth.json"
    spec_cache_dir: str = "data/mijia/spec_cache"
    poll_interval_seconds: int = 30

    def resolve_auth_path(self) -> Path:
        return _resolve_path(self.auth_path)

    def resolve_spec_cache_dir(self) -> Path:
        return _resolve_path(self.spec_cache_dir)


@dataclass
class ProberConfig:
    method: str = "multi"
    interval_seconds: int = 15
    timeout_ms: int = 1000
    concurrency: int = 32
    offline_grace_seconds: int = 60
    enable_ping: bool = True
    tcp_ports: List[int] = field(default_factory=lambda: [445, 135])


@dataclass
class AppConfig:
    server: ServerConfig
    mijia: MijiaConfig
    prober: ProberConfig
    pcs: List[PCConfig]
    areas: List[AreaConfig]
    acs: List[ACConfig]

    def get_area(self, area_code: str) -> Optional[AreaConfig]:
        return next((a for a in self.areas if a.area_code == area_code), None)

    def get_acs_for_area(self, area_code: str) -> List[ACConfig]:
        return [ac for ac in self.acs if ac.area_code == area_code and ac.enabled]

    def get_ac(self, ac_id: str) -> Optional[ACConfig]:
        return next((a for a in self.acs if a.ac_id == ac_id), None)

    def get_pc(self, pc_id: str) -> Optional[PCConfig]:
        return next((p for p in self.pcs if p.pc_id == pc_id), None)

    def get_pc_by_ip(self, ip: str) -> Optional[PCConfig]:
        if not ip:
            return None
        return next((p for p in self.pcs if p.ip == ip), None)


def _resolve_path(raw: str) -> Path:
    path = Path(raw)
    if path.is_absolute():
        return path
    return (_HERE / path).resolve()


def _filter_fields(data: dict, cls) -> dict:
    return {k: v for k, v in data.items() if k in cls.__dataclass_fields__}


def load_config() -> AppConfig:
    with open(CONFIG_DIR / "server.yaml", encoding="utf-8") as f:
        srv = yaml.safe_load(f) or {}
    with open(CONFIG_DIR / "pcs.yaml", encoding="utf-8") as f:
        pcs_raw = (yaml.safe_load(f) or {}).get("pcs", [])
    with open(CONFIG_DIR / "areas.yaml", encoding="utf-8") as f:
        areas_raw = (yaml.safe_load(f) or {}).get("areas", [])
    with open(CONFIG_DIR / "acs.yaml", encoding="utf-8") as f:
        acs_raw = (yaml.safe_load(f) or {}).get("acs", [])

    pcs = [
        PCConfig(
            pc_id=pc["pc_id"],
            hostname=pc.get("hostname", pc["pc_id"]),
            seat_no=pc.get("seat_no", ""),
            area_code=pc["area_code"],
            ip=pc.get("ip", ""),
            enabled=pc.get("enabled", True),
        )
        for pc in pcs_raw
    ]

    areas = [AreaConfig(**_filter_fields(area, AreaConfig)) for area in areas_raw]

    acs: List[ACConfig] = []
    for ac in acs_raw:
        ctrl_raw = ac.get("controller", {}) or {}
        ctrl = ACControllerConfig(**_filter_fields(ctrl_raw, ACControllerConfig))
        acs.append(
            ACConfig(
                ac_id=ac["ac_id"],
                area_code=ac["area_code"],
                name=ac["name"],
                enabled=ac.get("enabled", True),
                controller=ctrl,
            )
        )

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    srv_cfg = srv.get("server", {}) or {}
    mijia_cfg = srv.get("mijia", {}) or {}
    prober_cfg = srv.get("prober", {}) or {}

    return AppConfig(
        server=ServerConfig(**_filter_fields(srv_cfg, ServerConfig)),
        mijia=MijiaConfig(**_filter_fields(mijia_cfg, MijiaConfig)),
        prober=ProberConfig(**_filter_fields(prober_cfg, ProberConfig)),
        pcs=pcs,
        areas=areas,
        acs=acs,
    )
