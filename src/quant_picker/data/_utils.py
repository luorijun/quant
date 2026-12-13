"""数据层共享基础工具（数值解析 / 代码规范化 / 超时与缓存配置 / 列名选择）。"""

from __future__ import annotations

import math
import os
from typing import Any, Optional, Tuple


def parse_float(value: Any) -> Optional[float]:
    """安全解析浮点数；空值、非数字及 NaN/Inf 统一返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = str(value).strip().replace(",", "").replace("，", "")
    if not text or text.lower() in {"nan", "none", "-", "--", "."}:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def norm_code(value: Any) -> Optional[str]:
    """把 ``sh600519`` / ``600519.SH`` / ``600519`` 统一成 6 位数字代码。"""
    if value is None:
        return None
    digits = "".join(ch for ch in str(value).strip() if ch.isdigit())
    if len(digits) > 6:
        digits = digits[-6:]
    return digits if len(digits) == 6 else None


def prefixed_code(code: Any) -> Optional[str]:
    """6 位代码 -> 新浪市场前缀（``sh600519`` / ``sz000001``）；不支持返回 None。"""
    norm = norm_code(code)
    if not norm:
        return None
    if norm.startswith(("6", "5", "9")):
        return f"sh{norm}"
    if norm.startswith(("0", "2", "3")):
        return f"sz{norm}"
    return None


def call_timeout(default: int = 25, env_var: str = "QUANT_DATA_TIMEOUT") -> int:
    """读取单次数据调用超时（秒）；环境变量非法或缺失时回退 default。"""
    try:
        return int(os.environ.get(env_var, default))
    except (TypeError, ValueError):
        return default


def cache_hours(env_var: str, default: int = 24) -> int:
    """读取磁盘缓存有效时长（小时）；环境变量非法或缺失时回退 default。"""
    try:
        return int(os.environ.get(env_var, default))
    except (TypeError, ValueError):
        return default


def pick_column(
    columns: Any,
    candidates: Tuple[str, ...],
    keyword: Optional[str] = None,
) -> Optional[str]:
    """按候选名精确匹配，再按关键词模式兜底（兼容不同公司报表列名差异）。"""
    names = {str(col).strip(): col for col in columns}
    for candidate in candidates:
        if candidate in names:
            return names[candidate]
    if keyword:
        for name, col in names.items():
            if keyword in name:
                return col
    return None


__all__ = [
    "parse_float",
    "norm_code",
    "prefixed_code",
    "call_timeout",
    "cache_hours",
    "pick_column",
]
