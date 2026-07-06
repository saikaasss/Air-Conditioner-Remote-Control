"""REST API and WebSocket endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Dict, List, Optional, TYPE_CHECKING

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import config_store
from .config import ACConfig, ACControllerConfig, AreaConfig, PCConfig
from .mijia_client import get_default_client
from .spec_mapping import build_mapping_suggestion

if TYPE_CHECKING:
    from .ac_controller import ACManager
    from .automation import AutomationEngine
    from .config import AppConfig
    from .state import StateManager

logger = logging.getLogger("api")

STATIC_DIR = Path(__file__).parent.parent / "static"

router = APIRouter()

_state: StateManager = None
_automation: AutomationEngine = None
_config: AppConfig = None
_ac_manager: ACManager = None
_main_loop: Optional[asyncio.AbstractEventLoop] = None


def init(state, automation, config, ac_manager):
    global _state, _automation, _config, _ac_manager
    _state = state
    _automation = automation
    _config = config
    _ac_manager = ac_manager


def bind_loop(loop: asyncio.AbstractEventLoop):
    global _main_loop
    _main_loop = loop


def _full_snapshot() -> dict:
    return _state.snapshot()


class WSManager:
    def __init__(self):
        self._clients: List[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self._clients.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self._clients:
            self._clients.remove(ws)

    async def broadcast(self):
        if not self._clients or _state is None:
            return
        payload = json.dumps(_full_snapshot(), ensure_ascii=False)
        dead = []
        for ws in self._clients:
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


ws_manager = WSManager()


def notify_ws():
    loop = _main_loop
    if loop is None or not loop.is_running():
        return
    asyncio.run_coroutine_threadsafe(ws_manager.broadcast(), loop)


@router.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@router.get("/api/state")
async def get_state():
    return _full_snapshot()


@router.post("/api/zones/{area_code}/auto_control")
async def set_auto_control(area_code: str, enabled: bool):
    if area_code not in _state.zones:
        raise HTTPException(404, f"Unknown area: {area_code}")
    _state.set_zone_auto_control(area_code, enabled)
    _state.add_log("INFO", f"{_state.zones[area_code].area_name} auto control {'enabled' if enabled else 'disabled'}")
    if enabled:
        await _automation.reconcile_zone(area_code)
    return {"ok": True}


@router.post("/api/zones/{area_code}/manual_override")
async def set_manual_override(area_code: str, enabled: bool):
    if area_code not in _state.zones:
        raise HTTPException(404, f"Unknown area: {area_code}")
    _state.set_zone_manual_override(area_code, enabled)
    zone_name = _state.zones[area_code].area_name
    _state.add_log("INFO", f"{zone_name} manual override {'enabled' if enabled else 'disabled'}")
    if not enabled:
        await _automation.on_manual_override_off(area_code)
    return {"ok": True}


@router.post("/api/zones/{area_code}/ac/on")
async def zone_ac_on(area_code: str):
    if area_code not in _state.zones:
        raise HTTPException(404, f"Unknown area: {area_code}")
    await _automation.manual_turn_on(area_code)
    return {"ok": True}


@router.post("/api/zones/{area_code}/ac/off")
async def zone_ac_off(area_code: str):
    if area_code not in _state.zones:
        raise HTTPException(404, f"Unknown area: {area_code}")
    await _automation.manual_turn_off(area_code)
    return {"ok": True}


@router.post("/api/zones/{area_code}/swing")
async def zone_set_swing(area_code: str, mode: str):
    if area_code not in _state.zones:
        raise HTTPException(404, f"Unknown area: {area_code}")
    result = _ac_manager.set_zone_swing(area_code, mode)
    for ac in _state.acs.values():
        if ac.area_code == area_code:
            _state.set_ac_settings(ac.ac_id, swing_mode=mode)
    _state.add_log("INFO", f"{_state.zones[area_code].area_name} swing mode set to {mode}")
    return result.to_dict()


class ZoneSettingsPayload(BaseModel):
    mode: Optional[str] = None
    temperature: Optional[float] = None
    fan_mode: Optional[str] = None
    swing_mode: Optional[str] = None


@router.post("/api/zones/{area_code}/settings")
async def zone_set_settings(area_code: str, payload: ZoneSettingsPayload):
    if area_code not in _state.zones:
        raise HTTPException(404, f"Unknown area: {area_code}")
    area = _config.get_area(area_code)
    if area is None:
        raise HTTPException(404, f"Area missing from config: {area_code}")

    changed = []
    if payload.mode is not None:
        area.default_hvac_mode = payload.mode
        changed.append(f"mode={payload.mode}")
    if payload.temperature is not None:
        area.default_temperature = float(payload.temperature)
        changed.append(f"temperature={payload.temperature}")
    if payload.fan_mode is not None:
        area.default_fan_mode = payload.fan_mode
        changed.append(f"fan_mode={payload.fan_mode}")
    if payload.swing_mode is not None:
        area.default_swing_mode = payload.swing_mode
        changed.append(f"swing_mode={payload.swing_mode}")

    config_store.save_areas(_config.areas)
    _state.upsert_zone(area)

    ok = True
    for ac_state in list(_state.acs.values()):
        if ac_state.area_code != area_code:
            continue
        ctrl = _ac_manager.get(ac_state.ac_id)
        if ctrl is None:
            continue
        if payload.mode is not None:
            ok = ctrl.set_mode(payload.mode) and ok
        if payload.temperature is not None:
            ok = ctrl.set_temperature(payload.temperature) and ok
        if payload.fan_mode is not None:
            ok = ctrl.set_fan(payload.fan_mode) and ok
        if payload.swing_mode is not None:
            ok = ctrl.set_swing(payload.swing_mode) and ok
        _state.set_ac_settings(
            ac_state.ac_id,
            mode=payload.mode,
            temperature=payload.temperature,
            fan_mode=payload.fan_mode,
            swing_mode=payload.swing_mode,
        )

    if changed:
        _state.add_log("INFO", f"{area.area_name} settings updated: {', '.join(changed)}")
    return {"ok": ok}


class ACSettingsPayload(BaseModel):
    mode: Optional[str] = None
    temperature: Optional[float] = None
    fan_mode: Optional[str] = None
    swing_mode: Optional[str] = None


@router.post("/api/acs/{ac_id}/settings")
async def update_ac_settings(ac_id: str, payload: ACSettingsPayload):
    ctrl = _ac_manager.get(ac_id)
    if ctrl is None:
        raise HTTPException(404, f"Unknown AC: {ac_id}")
    ok = True
    if payload.mode is not None:
        ok = ok and ctrl.set_mode(payload.mode)
    if payload.temperature is not None:
        ok = ok and ctrl.set_temperature(payload.temperature)
    if payload.fan_mode is not None:
        ok = ok and ctrl.set_fan(payload.fan_mode)
    if payload.swing_mode is not None:
        ok = ok and ctrl.set_swing(payload.swing_mode)
    _state.set_ac_settings(
        ac_id,
        mode=payload.mode,
        temperature=payload.temperature,
        fan_mode=payload.fan_mode,
        swing_mode=payload.swing_mode,
    )
    return {"ok": ok}


class PCPayload(BaseModel):
    pc_id: str = Field(..., min_length=1)
    hostname: str = ""
    seat_no: str = ""
    area_code: str
    ip: str = ""
    enabled: bool = True


class PCUpdatePayload(BaseModel):
    hostname: Optional[str] = None
    seat_no: Optional[str] = None
    area_code: Optional[str] = None
    ip: Optional[str] = None
    enabled: Optional[bool] = None


@router.get("/api/pcs")
async def list_pcs():
    return [pc.to_dict() for pc in _config.pcs]


@router.post("/api/pcs")
async def create_pc(payload: PCPayload):
    if _config.get_pc(payload.pc_id):
        raise HTTPException(400, f"PC already exists: {payload.pc_id}")
    if payload.area_code not in _state.zones:
        raise HTTPException(400, f"Unknown area: {payload.area_code}")
    if payload.ip and _config.get_pc_by_ip(payload.ip):
        raise HTTPException(400, f"IP already assigned to another PC: {payload.ip}")

    pc = PCConfig(
        pc_id=payload.pc_id,
        hostname=payload.hostname or payload.pc_id,
        seat_no=payload.seat_no,
        area_code=payload.area_code,
        ip=payload.ip,
        enabled=payload.enabled,
    )
    _config.pcs.append(pc)
    config_store.save_pcs(_config.pcs)
    if pc.enabled:
        _state.upsert_pc(pc)
    _state.add_log("INFO", f"Added PC {pc.pc_id} ({pc.seat_no})")
    return pc.to_dict()


@router.put("/api/pcs/{pc_id}")
async def update_pc(pc_id: str, payload: PCUpdatePayload):
    pc = _config.get_pc(pc_id)
    if pc is None:
        raise HTTPException(404, f"Unknown PC: {pc_id}")

    if payload.hostname is not None:
        pc.hostname = payload.hostname
    if payload.seat_no is not None:
        pc.seat_no = payload.seat_no
    if payload.area_code is not None:
        if payload.area_code not in _state.zones:
            raise HTTPException(400, f"Unknown area: {payload.area_code}")
        pc.area_code = payload.area_code
    if payload.ip is not None:
        if payload.ip and any(other.ip == payload.ip and other.pc_id != pc_id for other in _config.pcs):
            raise HTTPException(400, f"IP already assigned to another PC: {payload.ip}")
        pc.ip = payload.ip
    if payload.enabled is not None:
        pc.enabled = payload.enabled

    config_store.save_pcs(_config.pcs)
    if pc.enabled:
        _state.upsert_pc(pc)
    else:
        _state.remove_pc(pc.pc_id)
    _state.add_log("INFO", f"Updated PC {pc.pc_id}")
    return pc.to_dict()


@router.delete("/api/pcs/{pc_id}")
async def delete_pc(pc_id: str):
    pc = _config.get_pc(pc_id)
    if pc is None:
        raise HTTPException(404, f"Unknown PC: {pc_id}")
    _config.pcs = [item for item in _config.pcs if item.pc_id != pc_id]
    config_store.save_pcs(_config.pcs)
    _state.remove_pc(pc_id)
    _state.add_log("WARN", f"Deleted PC {pc_id}")
    return {"ok": True}


class AreaPayload(BaseModel):
    area_code: str = Field(..., min_length=1)
    area_name: str
    shutdown_delay_seconds: int = 600
    default_temperature: float = 26.0
    default_hvac_mode: str = "cool"
    default_fan_mode: str = "auto"
    default_swing_mode: str = "off"
    auto_control_enabled: bool = True
    has_pcs: bool = True


class AreaUpdatePayload(BaseModel):
    area_name: Optional[str] = None
    shutdown_delay_seconds: Optional[int] = None
    default_temperature: Optional[float] = None
    default_hvac_mode: Optional[str] = None
    default_fan_mode: Optional[str] = None
    default_swing_mode: Optional[str] = None
    auto_control_enabled: Optional[bool] = None
    has_pcs: Optional[bool] = None


@router.get("/api/zones")
async def list_zones():
    return [area.to_dict() for area in _config.areas]


@router.post("/api/zones")
async def create_zone(payload: AreaPayload):
    if _config.get_area(payload.area_code):
        raise HTTPException(400, f"Area already exists: {payload.area_code}")
    area = AreaConfig(**payload.model_dump())
    _config.areas.append(area)
    config_store.save_areas(_config.areas)
    _state.upsert_zone(area)
    _state.add_log("INFO", f"Added area {area.area_name}")
    return area.to_dict()


@router.put("/api/zones/{area_code}")
async def update_zone(area_code: str, payload: AreaUpdatePayload):
    area = _config.get_area(area_code)
    if area is None:
        raise HTTPException(404, f"Unknown area: {area_code}")
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(area, key, value)
    config_store.save_areas(_config.areas)
    _state.upsert_zone(area)
    _state.add_log("INFO", f"Updated area {area.area_name}")
    return area.to_dict()


@router.delete("/api/zones/{area_code}")
async def delete_zone(area_code: str):
    area = _config.get_area(area_code)
    if area is None:
        raise HTTPException(404, f"Unknown area: {area_code}")
    if any(pc.area_code == area_code for pc in _config.pcs):
        raise HTTPException(400, "Cannot delete an area that still has PCs.")
    if any(ac.area_code == area_code for ac in _config.acs):
        raise HTTPException(400, "Cannot delete an area that still has ACs.")
    _config.areas = [item for item in _config.areas if item.area_code != area_code]
    config_store.save_areas(_config.areas)
    _state.remove_zone(area_code)
    _state.add_log("WARN", f"Deleted area {area.area_name}")
    return {"ok": True}


class ACControllerPayload(BaseModel):
    type: str = "mijia_cloud"
    did: str = ""
    model: str = ""
    auth_path: str = ""
    mapping: Dict[str, Dict[str, object]] = Field(default_factory=dict)


class ACPayload(BaseModel):
    ac_id: str = Field(..., min_length=1)
    area_code: str
    name: str
    enabled: bool = True
    controller: ACControllerPayload = Field(default_factory=ACControllerPayload)


class ACUpdatePayload(BaseModel):
    area_code: Optional[str] = None
    name: Optional[str] = None
    enabled: Optional[bool] = None
    controller: Optional[ACControllerPayload] = None


@router.get("/api/acs")
async def list_acs():
    return [ac.to_dict() for ac in _config.acs]


@router.post("/api/acs")
async def create_ac(payload: ACPayload):
    if _config.get_ac(payload.ac_id):
        raise HTTPException(400, f"AC already exists: {payload.ac_id}")
    if payload.area_code not in _state.zones:
        raise HTTPException(400, f"Unknown area: {payload.area_code}")
    controller = ACControllerConfig(**payload.controller.model_dump())
    ac = ACConfig(
        ac_id=payload.ac_id,
        area_code=payload.area_code,
        name=payload.name,
        enabled=payload.enabled,
        controller=controller,
    )
    _config.acs.append(ac)
    config_store.save_acs(_config.acs)
    if ac.enabled:
        _state.upsert_ac(ac)
        _ac_manager.add_ac(ac, _config)
    _state.add_log("INFO", f"Added AC {ac.name}")
    return ac.to_dict()


@router.put("/api/acs/{ac_id}")
async def update_ac(ac_id: str, payload: ACUpdatePayload):
    ac = _config.get_ac(ac_id)
    if ac is None:
        raise HTTPException(404, f"Unknown AC: {ac_id}")
    if payload.area_code is not None:
        if payload.area_code not in _state.zones:
            raise HTTPException(400, f"Unknown area: {payload.area_code}")
        ac.area_code = payload.area_code
    if payload.name is not None:
        ac.name = payload.name
    if payload.enabled is not None:
        ac.enabled = payload.enabled
    if payload.controller is not None:
        ac.controller = ACControllerConfig(**payload.controller.model_dump())
    config_store.save_acs(_config.acs)
    if ac.enabled:
        _state.upsert_ac(ac)
        _ac_manager.reload_ac(ac, _config)
    else:
        _state.remove_ac(ac.ac_id)
        _ac_manager.remove_ac(ac.ac_id)
    _state.add_log("INFO", f"Updated AC {ac.name}")
    return ac.to_dict()


@router.delete("/api/acs/{ac_id}")
async def delete_ac(ac_id: str):
    ac = _config.get_ac(ac_id)
    if ac is None:
        raise HTTPException(404, f"Unknown AC: {ac_id}")
    _config.acs = [item for item in _config.acs if item.ac_id != ac_id]
    config_store.save_acs(_config.acs)
    _state.remove_ac(ac_id)
    _ac_manager.remove_ac(ac_id)
    _state.add_log("WARN", f"Deleted AC {ac.name}")
    return {"ok": True}


@router.get("/api/mijia/status")
async def mijia_status():
    client = get_default_client(_config)
    return client.auth_status()


@router.post("/api/mijia/login/start")
async def mijia_login_start():
    client = get_default_client(_config)
    session = client.start_login_session()
    if session.get("status") == "success":
        _state.add_log("INFO", "Mijia login refreshed via existing token")
    elif session.get("status") == "waiting":
        _state.add_log("INFO", "Mijia QR login session started, waiting for scan")
    elif session.get("status") in ("failed", "expired"):
        _state.add_log("WARN", f"Mijia QR login start failed: {session.get('message')}")
    return session


@router.get("/api/mijia/login/poll")
async def mijia_login_poll():
    client = get_default_client(_config)
    session = client.login_session()
    if session is None:
        return {"status": "idle"}
    return {
        "token": session.get("token"),
        "status": session.get("status"),
        "message": session.get("message"),
        "login_url": session.get("login_url", ""),
        "expires_at": session.get("expires_at"),
    }


@router.get("/api/mijia/devices")
async def mijia_devices():
    client = get_default_client(_config)
    ready, msg = client.auth_ready()
    if not ready:
        raise HTTPException(400, msg)
    ok, devices, message = client.list_devices()
    if not ok:
        raise HTTPException(502, f"Failed to list devices: {message}")
    used_dids = {ac.controller.did for ac in _config.acs if ac.controller.did}
    out = []
    for d in devices:
        out.append({
            "did": str(d.get("did") or ""),
            "name": d.get("name") or "",
            "model": d.get("model") or "",
            "spec_type": d.get("spec_type") or "",
            "online": bool(d.get("isOnline")),
            "localip": d.get("localip") or "",
            "mac": d.get("mac") or "",
            "in_use": str(d.get("did") or "") in used_dids,
        })
    return out


@router.get("/api/mijia/spec_suggestion")
async def mijia_spec_suggestion(spec_type: str, model: str = ""):
    if not spec_type:
        raise HTTPException(400, "spec_type is required")
    client = get_default_client(_config)
    ok, spec, message = client.get_spec(spec_type)
    if not ok or not spec:
        raise HTTPException(502, f"Failed to fetch spec: {message}")
    suggestion = build_mapping_suggestion(spec)
    return {
        "spec_type": spec_type,
        "model": model,
        "mapping": suggestion["mapping"],
        "warnings": suggestion["warnings"],
        "services": suggestion["raw_services"],
    }


@router.post("/api/mijia/logout")
async def mijia_logout():
    client = get_default_client(_config)
    ok, message = client.logout()
    if ok:
        _state.add_log("WARN", "Mijia account logged out, auth file removed")
    else:
        _state.add_log("ERROR", f"Mijia logout failed: {message}")
    return {"ok": ok, "message": message}


def _ws_token_ok(ws: WebSocket) -> bool:
    expected = (_config.server.admin_token or "").strip() if _config else ""
    if not expected:
        return True
    header = ws.headers.get("authorization", "")
    if header == f"Bearer {expected}":
        return True
    return ws.query_params.get("token", "") == expected


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    if not _ws_token_ok(ws):
        await ws.close(code=1008)
        logger.warning("Rejected websocket client %s due to invalid token.", ws.client)
        return
    await ws_manager.connect(ws)
    await ws.send_text(json.dumps(_full_snapshot(), ensure_ascii=False))
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(ws)
