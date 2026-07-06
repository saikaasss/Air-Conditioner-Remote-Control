"""
PC 主动探测器。

当前实现支持多信号判断：
- ping
- 多个 TCP 端口

判定规则：
- 任一探测成功即视为在线
- 所有探测失败后，超过宽限时间才判离线
"""

import asyncio
import logging
import sys
import time
from typing import Callable, Dict, List, Optional

from .config import ProberConfig
from .state import StateManager

logger = logging.getLogger("prober")

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class PCProber:
    def __init__(
        self,
        config: ProberConfig,
        state: StateManager,
        on_status: Callable,  # async (ip: str, online: bool) -> None
        loop: asyncio.AbstractEventLoop,
    ):
        self._cfg = config
        self._state = state
        self._on_status = on_status
        self._loop = loop
        self._task: Optional[asyncio.Task] = None
        self._stopping = asyncio.Event()
        self._sem = asyncio.Semaphore(max(1, config.concurrency))
        self._last_ok: Dict[str, float] = {}
        self._reported_offline: Dict[str, bool] = {}
        self._warned_no_signal = False

    def start(self):
        if self._task is not None:
            return
        self._task = self._loop.create_task(self._run())
        logger.info(
            "PC 探测器启动: method=%s interval=%ss timeout=%sms concurrency=%s "
            "grace=%ss ping=%s tcp_ports=%s",
            self._cfg.method,
            self._cfg.interval_seconds,
            self._cfg.timeout_ms,
            self._cfg.concurrency,
            self._cfg.offline_grace_seconds,
            self._use_ping(),
            self._tcp_ports(),
        )

    async def stop(self):
        self._stopping.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except asyncio.TimeoutError:
                self._task.cancel()
            self._task = None

    async def _run(self):
        while not self._stopping.is_set():
            started = time.monotonic()
            try:
                await self._sweep_once()
            except Exception as e:
                logger.exception("探测轮询异常: %s", e)
            elapsed = time.monotonic() - started
            remaining = max(0.5, self._cfg.interval_seconds - elapsed)
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                pass

    async def _sweep_once(self):
        targets = self._state.list_probe_targets()
        if not targets:
            return
        await asyncio.gather(*[self._probe_one(pc_id, ip) for pc_id, ip in targets])

    async def _probe_one(self, pc_id: str, ip: str):
        async with self._sem:
            ok = await self._probe(ip)

        now = time.monotonic()
        if ok:
            self._last_ok[ip] = now
            self._reported_offline[ip] = False
            await self._on_status(ip, True)
            return

        last_ok = self._last_ok.get(ip)
        grace = self._cfg.offline_grace_seconds
        if last_ok is None or (now - last_ok) >= grace:
            if not self._reported_offline.get(ip):
                self._reported_offline[ip] = True
                await self._on_status(ip, False)

    async def _probe(self, ip: str) -> bool:
        tasks = []
        if self._use_ping():
            tasks.append(asyncio.create_task(self._probe_ping(ip)))
        for port in self._tcp_ports():
            tasks.append(asyncio.create_task(self._probe_tcp(ip, port)))

        if not tasks:
            if not self._warned_no_signal:
                logger.warning("探测器未配置任何有效信号，所有主机都会被视为离线")
                self._warned_no_signal = True
            return False

        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        success = any(self._task_result(task) for task in done)
        if success:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            return True

        if pending:
            more_results = await asyncio.gather(*pending, return_exceptions=True)
            success = any(result is True for result in more_results)
        return success

    def _task_result(self, task: asyncio.Task) -> bool:
        try:
            return task.result() is True
        except Exception:
            return False

    def _use_ping(self) -> bool:
        method = (self._cfg.method or "multi").lower()
        if method == "ping":
            return True
        if method == "tcp":
            return False
        return bool(self._cfg.enable_ping)

    def _tcp_ports(self) -> List[int]:
        method = (self._cfg.method or "multi").lower()
        if method == "ping":
            return []

        ports = [int(p) for p in (self._cfg.tcp_ports or []) if int(p) > 0]
        if method == "tcp":
            return ports or [445]
        return ports

    async def _probe_ping(self, ip: str) -> bool:
        timeout_ms = self._cfg.timeout_ms
        if sys.platform == "win32":
            args = ["ping", "-n", "1", "-w", str(timeout_ms), ip]
        else:
            timeout_s = max(1, int(round(timeout_ms / 1000)))
            args = ["ping", "-c", "1", "-W", str(timeout_s), ip]

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
            )
        except FileNotFoundError:
            logger.error("未找到 ping 命令")
            return False
        except Exception as e:
            logger.error("执行 ping 失败 (%s): %s", ip, e)
            return False

        try:
            rc = await asyncio.wait_for(proc.wait(), timeout=(timeout_ms / 1000) + 2)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            return False

        return rc == 0

    async def _probe_tcp(self, ip: str, port: int) -> bool:
        timeout_s = self._cfg.timeout_ms / 1000
        try:
            fut = asyncio.open_connection(ip, port)
            reader, writer = await asyncio.wait_for(fut, timeout=timeout_s)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            return True
        except (asyncio.TimeoutError, OSError):
            return False
