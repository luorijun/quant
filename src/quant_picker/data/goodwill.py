"""逐股商誉 / 净资产（新浪资产负债表）。

通道：``ak.stock_financial_report_sina(stock="sh600519", symbol="资产负债表")``
- 「商誉」列：资产负债表的商誉科目
- 净资产列（沪深表头不同，需兼容），按优先级取第一个能解析出正数的：
    归属于母公司股东权益合计 -> 归属于母公司股东的权益 -> 所有者权益(或股东权益)合计
    -> 股东权益合计 -> 所有者权益 -> 股东权益

商誉为空的语义：该表恒带「商誉」科目，有商誉的公司返回具体数字（如 000001 为 7568000000.0），
空值表示「本期无商誉余额」，按 0 处理；商誉列整个缺失、报表取不到或净资产不可得时返回 None，
不编造数值。

缓存：进程内 dict + 可选磁盘 pickle（cache 目录，默认 24 小时）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from ._cache import (
    VersionedRecordCache,
    get_or_fetch_raw,
    load_versioned_pickle,
    save_versioned_pickle,
)
from ._utils import (
    cache_hours,
    call_timeout as _call_timeout,
    norm_code as _norm_code,
    parse_float as _num,
    prefixed_code as _prefixed,
)

log = logging.getLogger(__name__)

_DEFAULT_CACHE_HOURS = 24
# 磁盘缓存版本：字段结构变化时递增，旧缓存直接忽略重建
_GOODWILL_CACHE_VERSION = 2

# 净资产列优先级（取第一个能解析出正数的）
# 沪深表头不一致，且同一家公司不同期报表也可能换口径，故按「精确名 -> 模式」两级兜底。
_EQUITY_COLUMN_PRIORITY = (
    "归属于母公司股东权益合计",
    "归属于母公司的股东权益合计",
    "归属于母公司股东的权益",
    "归属于母公司所有者权益合计",
    "所有者权益(或股东权益)合计",
    "所有者权益合计",
    "股东权益合计",
    "所有者权益",
    "股东权益",
)

# 模式兜底：列名同时包含这些片段才算候选（顺序即优先级）
_EQUITY_COLUMN_PATTERNS = (
    "归属于母",
    "所有者权益合计",
    "股东权益合计",
)


def _equity_candidates(columns: Any) -> List[str]:
    """按优先级排出净资产候选列。"""
    names = [str(c).strip() for c in columns]
    out: List[str] = []
    for col in columns:
        if str(col).strip() in _EQUITY_COLUMN_PRIORITY and col not in out:
            out.append(col)
    for pattern in _EQUITY_COLUMN_PATTERNS:
        for col, name in zip(columns, names):
            if pattern in name and col not in out:
                out.append(col)
    return out


def _run(func: Any, timeout: int, label: str) -> Any:
    """带超时保护的调用（复用 providers.run_with_timeout，延迟导入避免循环依赖）。"""
    from .providers import run_with_timeout

    return run_with_timeout(func, timeout, label=label)


# ==========================================
# 磁盘缓存
# ==========================================
def _cache_path() -> Path:
    from ..config import cache_dir

    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "goodwill.pkl"


def _cache_hours() -> int:
    return cache_hours("QUANT_GOODWILL_CACHE_HOURS", _DEFAULT_CACHE_HOURS)


_CACHE = VersionedRecordCache(
    _cache_path,
    _GOODWILL_CACHE_VERSION,
    _cache_hours,
    label="商誉",
)


def _load_disk_cache(max_age_hours: int) -> Dict[str, Dict[str, Any]]:
    payload = load_versioned_pickle(
        _cache_path(),
        _GOODWILL_CACHE_VERSION,
        max_age_hours,
        label="商誉",
    )
    records = payload.get("__records__") if isinstance(payload, dict) else None
    return records if isinstance(records, dict) else {}


def _save_disk_cache(data: Dict[str, Dict[str, Any]]) -> None:
    save_versioned_pickle(
        _cache_path(),
        _GOODWILL_CACHE_VERSION,
        {"__records__": data},
        label="商誉",
    )


# ==========================================
# 取数
# ==========================================
def _fetch_balance_sheet(symbol: str) -> Any:
    norm = _norm_code(symbol) or str(symbol).strip()

    def _call() -> Any:
        from quant_picker.data._akshare_compat import fetch_financial_report_sina  # noqa: PLC0415

        return fetch_financial_report_sina(symbol, "资产负债表")

    return get_or_fetch_raw("statement:资产负债表", norm, _call)


def fetch_goodwill_detail(
    code: str,
    timeout: Optional[int] = None,
    use_cache: bool = True,
) -> Optional[Dict[str, Any]]:
    """取单只股票的商誉 / 净资产明细。

    返回 {"code","goodwill","equity","ratio","report_date","source"}；取不到返回 None。
    goodwill 为 0 表示该期报表无商誉余额（不是「未取到」的占位）。
    """
    norm = _norm_code(code)
    if not norm:
        return None
    symbol = _prefixed(norm)
    if symbol is None:
        log.debug("不支持的代码前缀，跳过商誉取数 %s", norm)
        return None

    if use_cache:
        hit = _CACHE.get(norm)
        if hit is not None:
            return hit

    timeout = timeout if timeout is not None else _call_timeout()
    try:
        df = _run(lambda: _fetch_balance_sheet(symbol), timeout, f"goodwill:{norm}")
    except Exception as exc:  # noqa: BLE001
        log.warning("商誉取数失败 %s: %s", norm, exc)
        return None

    if df is None or df.empty:
        log.warning("商誉取数失败 %s: 资产负债表为空", norm)
        return None

    row = None
    if "报告日" in df.columns:
        ordered = df.sort_values("报告日", ascending=False, kind="stable")
        row = ordered.iloc[0]
    else:
        row = df.iloc[0]

    equity: Optional[float] = None
    equity_col: Optional[str] = None
    for col in _equity_candidates(df.columns):
        value = _num(row.get(col))
        if value is not None and value > 0:
            equity = value
            equity_col = str(col).strip()
            break

    if equity is None:
        log.warning("商誉取数失败 %s: 净资产不可得", norm)
        return None

    if "商誉" not in df.columns:
        log.warning("商誉取数失败 %s: 报表无商誉科目", norm)
        return None

    raw_goodwill = row.get("商誉")
    goodwill = _num(raw_goodwill)
    if goodwill is None:
        # 科目存在但为空 = 该期无商誉余额
        goodwill = 0.0
        log.debug("%s 商誉科目为空（本期无商誉余额），按 0 处理", norm)

    detail: Dict[str, Any] = {
        "code": norm,
        "goodwill": goodwill,
        "equity": equity,
        "equity_column": equity_col,
        "ratio": goodwill / equity,
        "report_date": str(row.get("报告日")) if "报告日" in df.columns else None,
        "source": "sina_balance_sheet",
    }

    if use_cache:
        _CACHE.set(norm, detail)
    return detail


def get_goodwill_to_equity(code: str, timeout: Optional[int] = None) -> Optional[float]:
    """商誉 / 净资产（小数）。取不到返回 None。"""
    detail = fetch_goodwill_detail(code, timeout=timeout)
    if detail is None:
        return None
    ratio = detail.get("ratio")
    return float(ratio) if ratio is not None else None


def clear_cache() -> None:
    """清空进程内缓存（磁盘缓存保留）。"""
    _CACHE.clear_memory()


__all__ = [
    "fetch_goodwill_detail",
    "get_goodwill_to_equity",
    "clear_cache",
]
