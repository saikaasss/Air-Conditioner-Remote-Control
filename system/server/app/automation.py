"""
自动化引擎
实现 project.md 中定义的五条规则 (A-E)
运行在 asyncio 事件循环中，通过 asyncio.Task 管理延时定时器
"""
from __future__ import annotations
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Dict, TYPE_CHECKING

if TYPE_CHECKING:
    from .state import StateManager
    from .ac_controller import ACManager

logger = logging.getLogger("automation")


class AutomationEngine:
    def __init__(self, config, state: StateManager, ac_manager: ACManager):
        self._config = config
        self._state = state
        self._ac = ac_manager
        # area_code -> asyncio.Task
        self._timers: Dict[str, asyncio.Task] = {}

    # ------------------------------------------------------------------
    # 核心入口：PC 状态变化时调用
    # ------------------------------------------------------------------

    async def on_pc_status_changed(self, area_code: str, old_count: int, new_count: int):
        zone = self._state.zones.get(area_code)
        if zone is None:
            return

        logger.info(f"[{area_code}] 在线人数变化: {old_count} -> {new_count}")

        if new_count > 0 and old_count == 0:
            # 规则 A / D：有人上线（可能是从 0 恢复）
            await self._cancel_timer(area_code)
            if zone.auto_control and not zone.manual_override:
                await self._turn_on_zone(area_code)

        elif new_count == 0 and old_count > 0:
            # 规则 B：最后一台下线，启动延时
            if zone.auto_control and not zone.manual_override:
                await self._start_timer(area_code)

    # ------------------------------------------------------------------
    # 规则 E：手动接管关闭后恢复自动
    # ------------------------------------------------------------------

    async def on_manual_override_off(self, area_code: str):
        zone = self._state.zones.get(area_code)
        if zone is None or not zone.auto_control:
            return

        await self._cancel_timer(area_code)

        if zone.online_count > 0:
            await self._turn_on_zone(area_code)
        else:
            await self._start_timer(area_code)

    # ------------------------------------------------------------------
    # 收敛：把某区域立刻拉到与当前在线人数一致的状态。
    # 调用场景：管理员把 auto_control 从 false → true 时
    # ------------------------------------------------------------------

    async def reconcile_zone(self, area_code: str):
        zone = self._state.zones.get(area_code)
        if zone is None:
            return
        if zone.manual_override:
            logger.info(f"[{area_code}] reconcile 跳过：处于 manual_override")
            return
        if not zone.auto_control:
            return
        await self._cancel_timer(area_code)
        if zone.online_count > 0:
            await self._turn_on_zone(area_code)
        else:
            await self._start_timer(area_code)

    # ------------------------------------------------------------------
    # 手动控制（前台操作）
    # ------------------------------------------------------------------

    async def manual_turn_on(self, area_code: str):
        await self._cancel_timer(area_code)
        await self._turn_on_zone(area_code)

    async def manual_turn_off(self, area_code: str):
        await self._cancel_timer(area_code)
        await self._turn_off_zone(area_code)

    # ------------------------------------------------------------------
    # 内部：开关空调
    # ------------------------------------------------------------------

    async def _turn_on_zone(self, area_code: str):
        area_cfg = self._config.get_area(area_code)
        if area_cfg is None:
            return
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None,
            lambda: self._ac.turn_on_zone(
                area_code,
                area_cfg.default_hvac_mode,
                area_cfg.default_temperature,
                area_cfg.default_fan_mode,
            ),
        )
        zone_name = self._state.zones[area_code].area_name
        if result.any_ok:
            # 至少有一台成功就标记区域开（HA 回读上线后会被真实状态替换）
            self._state.set_zone_ac_on(area_code, True)
        if result.all_ok:
            self._state.add_log("INFO", f"{zone_name} 空调已开启")
        elif result.any_ok:
            self._state.add_log(
                "WARN",
                f"{zone_name} 空调部分开启失败 ({result.failure_count}/{result.success_count + result.failure_count})",
            )
        elif result.failure_count > 0:
            self._state.add_log("ERROR", f"{zone_name} 空调全部开启失败")

    async def _turn_off_zone(self, area_code: str):
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, lambda: self._ac.turn_off_zone(area_code))
        zone_name = self._state.zones[area_code].area_name
        if result.all_ok:
            self._state.set_zone_ac_on(area_code, False)
            self._state.add_log("INFO", f"{zone_name} 空调已关闭")
        elif result.any_ok:
            self._state.add_log(
                "WARN",
                f"{zone_name} 空调部分关闭失败 ({result.failure_count}/{result.success_count + result.failure_count})",
            )
        elif result.failure_count > 0:
            self._state.add_log("ERROR", f"{zone_name} 空调全部关闭失败")

    # ------------------------------------------------------------------
    # 内部：定时器管理
    # ------------------------------------------------------------------

    async def _start_timer(self, area_code: str):
        zone = self._state.zones.get(area_code)
        if zone is None:
            return
        delay = zone.shutdown_delay_seconds

        await self._cancel_timer(area_code)

        end_time = datetime.now() + timedelta(seconds=delay)
        self._state.set_zone_timer(area_code, end_time)

        task = asyncio.create_task(self._timer_task(area_code, delay))
        self._timers[area_code] = task

        zone_name = zone.area_name
        self._state.add_log("INFO", f"{zone_name} 无人在线，{delay // 60} 分钟后关闭空调")

    async def _cancel_timer(self, area_code: str):
        task = self._timers.pop(area_code, None)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._state.set_zone_timer(area_code, None)

    async def _timer_task(self, area_code: str, delay: int):
        """规则 C：延时到期后关空调"""
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return

        zone = self._state.zones.get(area_code)
        if zone is None:
            return

        self._state.set_zone_timer(area_code, None)
        self._timers.pop(area_code, None)

        # 再次确认仍无人且未被手动接管
        if zone.online_count == 0 and zone.auto_control and not zone.manual_override:
            await self._turn_off_zone(area_code)
        else:
            logger.info(f"[{area_code}] 定时器到期但条件不满足，跳过关空调")
