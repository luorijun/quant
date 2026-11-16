"""主力资金流方向代理（成交额方向代理，**非**主力资金流实测）。

背景：东方财富 moneyflow 接口在本机不可达，主力资金流 5 日净流出比取不到。
这里用日线做**方向代理**：

    方向代理 = 近 N 日 Σ(sign(收盘价日变化) × 当日成交额) / 近 N 日 Σ(成交额) ∈ [-1, 1]
    正值代表净流入、负值代表净流出
    净流出比 = max(0, -方向代理)   ->  规约的 main_outflow_5d_ratio

口径限制（必须随数据一起标注）：
- 这是「成交额方向代理」，**不是**主力资金流实测；
- 权重用成交额，收盘价取复权序列（Baostock 后复权 / akshare 前复权），
  除权除息日的价格跳变会被计入方向，属已知偏差；
- 不区分主力/散户，只刻画「放量上涨 vs 放量下跌」的成交额结构。

日线来源复用 ``ProviderRegistry.get_history(code)``（带磁盘缓存）。
取不到返回 None，由上层记 missing 并跳过相关规则，绝不编造数值。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

# 默认窗口：近 5 个交易日
_DEFAULT_WINDOW = 5


def compute_direction(history: Any, window: int = _DEFAULT_WINDOW) -> Tuple[Optional[float], List[Dict[str, Any]]]:
    """从日线算出成交额方向代理。

    返回 (方向值, 逐日明细)。数据不足或缺列时返回 (None, [])。
    """
    if history is None or getattr(history, "empty", True):
        return None, []
    columns = {str(c) for c in history.columns}
    if "close" not in columns or "amount" not in columns:
        log.debug("资金流代理不可算：日线缺 close/amount 列（现有列 %s）", sorted(columns))
        return None, []

    import pandas as pd  # noqa: PLC0415

    tail = history.tail(window + 1)
    closes = pd.to_numeric(tail["close"], errors="coerce")
    amounts = pd.to_numeric(tail["amount"], errors="coerce")
    diff = closes.diff()
    stamps = tail["date"] if "date" in tail.columns else pd.Series([None] * len(tail), index=tail.index)
    frame = pd.DataFrame(
        {
            "date": stamps,
            "close": closes,
            "amount": amounts,
            "chg": diff,
        }
    ).dropna(subset=["chg", "amount"])
    if frame.empty:
        return None, []

    signs = frame["chg"].apply(lambda v: 1.0 if v > 0 else (-1.0 if v < 0 else 0.0))
    denominator = float(frame["amount"].sum())
    if denominator <= 0:
        return None, []
    numerator = float((signs * frame["amount"]).sum())
    direction = max(-1.0, min(1.0, numerator / denominator))

    details: List[Dict[str, Any]] = []
    for sign, amount, stamp in zip(
        signs.tolist(), frame["amount"].tolist(), frame["date"].tolist()
    ):
        details.append(
            {
                "date": str(stamp) if stamp is not None else None,
                "sign": sign,
                "amount": float(amount),
            }
        )
    return direction, details


def get_flow_direction(
    code: str,
    window: int = _DEFAULT_WINDOW,
    history: Any = None,
) -> Optional[float]:
    """成交额方向代理 ∈ [-1, 1]。取不到返回 None。

    ``history`` 为空时由调用方（ProviderRegistry）用 get_history(code) 提供。
    """
    if history is None:
        from .providers import ProviderRegistry

        history = ProviderRegistry().get_history(code)
    direction, _ = compute_direction(history, window=window)
    if direction is None:
        log.warning("资金流方向代理不可得 %s: 日线数据不足或缺成交额列", code)
    return direction


def get_main_outflow_5d_ratio(
    code: str,
    window: int = _DEFAULT_WINDOW,
    history: Any = None,
) -> Optional[float]:
    """近 N 日主力净流出比（净流出额 / 成交额），取 max(0, -方向代理)。

    这是**代理口径**：成交额方向代理，非主力资金流实测。取不到返回 None。
    """
    direction = get_flow_direction(code, window=window, history=history)
    if direction is None:
        return None
    return max(0.0, -float(direction))


def get_flow_detail(
    code: str,
    window: int = _DEFAULT_WINDOW,
    history: Any = None,
) -> Optional[Dict[str, Any]]:
    """成交额方向代理明细（含口径说明与逐日明细）。取不到返回 None。"""
    if history is None:
        from .providers import ProviderRegistry

        history = ProviderRegistry().get_history(code)
    direction, details = compute_direction(history, window=window)
    if direction is None:
        return None
    return {
        "code": str(code).strip().zfill(6),
        "direction": direction,
        "outflow_ratio": max(0.0, -float(direction)),
        "window": window,
        "source": "proxy:amount_direction",
        "approximate": True,
        "notes": [
            "成交额方向代理，非主力资金流实测："
            f"方向 = Σ(sign(收盘价日变化) × 成交额) / Σ成交额（近 {window} 个交易日，取值 [-1, 1]）"
        ],
        "details": details,
    }


__all__ = [
    "compute_direction",
    "get_flow_direction",
    "get_main_outflow_5d_ratio",
    "get_flow_detail",
]
