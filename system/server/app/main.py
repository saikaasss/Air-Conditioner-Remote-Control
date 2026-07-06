"""FastAPI application bootstrap."""

from __future__ import annotations

import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import api as api_module
from .ac_controller import ACManager
from .automation import AutomationEngine
from .config import load_config
from .mijia_poller import MijiaPoller
from .pc_prober import PCProber
from .state import StateManager


def _log_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "logs"
    return Path(__file__).parent.parent / "logs"


LOG_DIR = _log_dir()


def setup_logging(level: str = "INFO"):
    LOG_DIR.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    file_handler = RotatingFileHandler(
        LOG_DIR / "server.log",
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(fmt)

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.addHandler(file_handler)
    root.addHandler(console_handler)


def _validate_prober_config(config):
    if not any((pc.ip or "").strip() for pc in config.pcs if pc.enabled):
        raise RuntimeError("pcs.yaml must contain at least one enabled PC with an IP address.")
    if not config.prober.enable_ping and not config.prober.tcp_ports:
        raise RuntimeError("prober.enable_ping and prober.tcp_ports cannot both be empty.")


def create_app() -> FastAPI:
    setup_logging()
    logger = logging.getLogger("main")

    config = load_config()
    logger.info(
        "Loaded config: %s PCs, %s areas, %s ACs",
        len(config.pcs),
        len(config.areas),
        len(config.acs),
    )
    _validate_prober_config(config)

    state = StateManager(config)
    ac_manager = ACManager(config)
    automation = AutomationEngine(config, state, ac_manager)

    app = FastAPI(title="CyberCafe AC Control Center", version="2.0.0")

    admin_token = (config.server.admin_token or "").strip()
    if admin_token:

        @app.middleware("http")
        async def auth_middleware(request: Request, call_next):
            if request.url.path.startswith("/api/"):
                header = request.headers.get("authorization", "")
                if header != f"Bearer {admin_token}":
                    return JSONResponse({"detail": "unauthorized"}, status_code=401)
            return await call_next(request)

        logger.info("Admin token auth enabled for /api/*.")

    api_module.init(state, automation, config, ac_manager)
    state.add_listener(api_module.notify_ws)

    @app.on_event("startup")
    async def startup():
        loop = asyncio.get_running_loop()
        api_module.bind_loop(loop)

        async def on_status(ip: str, online: bool):
            pc_id = state.find_pc_by_ip(ip)
            if pc_id is None:
                logger.warning("Unknown IP reported by prober: %s", ip)
                state.add_log("WARN", f"Unknown PC IP reported by prober: {ip}")
                return

            result = state.set_pc_online(pc_id, online)
            if result:
                area_code, old_count, new_count = result
                await automation.on_pc_status_changed(area_code, old_count, new_count)
                zone = state.zones.get(area_code)
                zone_name = zone.area_name if zone else area_code
                state.add_log(
                    "INFO",
                    f"{pc_id} in {zone_name} is now {'online' if online else 'offline'}",
                )

        prober = PCProber(config.prober, state, on_status, loop)
        prober.start()
        app.state.prober = prober
        state.add_log("INFO", "PC multi-signal prober started.")

        poller = MijiaPoller(config.mijia.poll_interval_seconds, state, ac_manager)
        poller.start()
        app.state.mijia_poller = poller
        state.add_log("INFO", "Mijia AC state poller started.")

        logger.info("Application startup complete.")
        state.add_log("INFO", "Service started.")

    @app.on_event("shutdown")
    async def shutdown():
        prober = getattr(app.state, "prober", None)
        if prober:
            await prober.stop()
        poller = getattr(app.state, "mijia_poller", None)
        if poller:
            await poller.stop()

    app.include_router(api_module.router)
    return app
