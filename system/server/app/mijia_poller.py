"""Periodic polling for Xiaomi cloud AC state."""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("mijia_poller")


class MijiaPoller:
    def __init__(self, interval_seconds: int, state, ac_manager):
        self._interval_seconds = max(5, int(interval_seconds))
        self._state = state
        self._ac_manager = ac_manager
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def start(self):
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="mijia-poller")

    async def stop(self):
        self._stop.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run(self):
        while not self._stop.is_set():
            try:
                states = await asyncio.to_thread(self._ac_manager.refresh_all_states)
                for ac_id, payload in states.items():
                    self._state.update_ac_from_provider(ac_id, payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Mijia poller iteration failed: %s", exc)
                self._state.add_log("ERROR", f"Mijia poller failed: {exc}")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval_seconds)
            except asyncio.TimeoutError:
                continue
