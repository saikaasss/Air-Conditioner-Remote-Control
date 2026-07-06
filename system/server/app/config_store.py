"""
配置文件回写模块
用于运行时增删改 PCs / ACs / Areas 后持久化到 YAML
写入采用 "写临时文件 + os.replace" 原子替换，避免写一半崩溃破坏配置
"""
from __future__ import annotations
import os
import threading
from pathlib import Path
from typing import List

import yaml

from .config import CONFIG_DIR, PCConfig, ACConfig, AreaConfig

_write_lock = threading.Lock()


def _atomic_write_yaml(target: Path, data: dict):
    tmp = target.with_suffix(target.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        yaml.safe_dump(
            data,
            f,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        )
    os.replace(tmp, target)


def save_pcs(pcs: List[PCConfig]):
    with _write_lock:
        _atomic_write_yaml(
            CONFIG_DIR / "pcs.yaml",
            {"pcs": [p.to_dict() for p in pcs]},
        )


def save_acs(acs: List[ACConfig]):
    with _write_lock:
        _atomic_write_yaml(
            CONFIG_DIR / "acs.yaml",
            {"acs": [a.to_dict() for a in acs]},
        )


def save_areas(areas: List[AreaConfig]):
    with _write_lock:
        _atomic_write_yaml(
            CONFIG_DIR / "areas.yaml",
            {"areas": [a.to_dict() for a in areas]},
        )
