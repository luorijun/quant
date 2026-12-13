"""员工人数与人员增速（公开直取源）。

来源：东方财富 F10「经营分析」接口 ``OperationsRequired/PageAjax`` 的 ``STAFF_NUM``
字段 —— 该字段是年报 / 半年报里披露的**在职员工总数**（标准披露口径），
取「最新有值的报告期」与「去年同期」相比即人员增速。

为什么不用代理口径：
    之前用「支付给职工以及为职工支付的现金」同比代替人员增速，那是替代口径
    （含工资涨幅、社保口径变化）。既然员工人数本身有公开披露值，就该走公开源，
    代理只作为员工人数拿不到时的兜底。

接口是网页版 F10 的公开数据，带 Referer 才能返回 JSON；取不到时返回 None，
绝不编造。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ._cache import (
    VersionedRecordCache,
    load_versioned_pickle,
    save_versioned_pickle,
)
from ._utils import cache_hours, call_timeout, norm_code as _norm_code

log = logging.getLogger(__name__)

_DEFAULT_CACHE_HOURS = 24
_STAFF_CACHE_VERSION = 1

_F10_BASE = "https://emweb.securities.eastmoney.com/PC_HSF10/OperationsRequired/PageAjax"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Referer": "https://emweb.securities.eastmoney.com/",
    "Accept": "application/json, text/plain, */*",
}


def _market_prefix(code: str) -> Optional[str]:
    if code.startswith(("6", "5", "9")):
        return "SH"
    if code.startswith(("0", "2", "3")):
        return "SZ"
    if code.startswith(("4", "8")):
        return "BJ"
    return None


def _call_timeout(default: int = 15) -> int:
    return call_timeout(default, env_var="QUANT_STAFF_TIMEOUT")


# ==========================================
# 磁盘缓存
# ==========================================
def _cache_path() -> Path:
    from ..config import cache_dir

    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "staff.pkl"


def _cache_hours() -> int:
    return cache_hours("QUANT_STAFF_CACHE_HOURS", _DEFAULT_CACHE_HOURS)


_CACHE = VersionedRecordCache(
    _cache_path,
    _STAFF_CACHE_VERSION,
    _cache_hours,
    label="员工人数",
)


def _load_disk_cache(max_age_hours: int) -> Dict[str, Dict[str, Any]]:
    payload = load_versioned_pickle(
        _cache_path(),
        _STAFF_CACHE_VERSION,
        max_age_hours,
        label="员工人数",
    )
    records = payload.get("__records__") if isinstance(payload, dict) else None
    return records if isinstance(records, dict) else {}


def _save_disk_cache(data: Dict[str, Dict[str, Any]]) -> None:
    save_versioned_pickle(
        _cache_path(),
        _STAFF_CACHE_VERSION,
        {"__records__": data},
        label="员工人数",
    )


# ==========================================
# 取数
# ==========================================
def _fetch_staff_series(code: str, timeout: int) -> List[Tuple[str, Optional[float]]]:
    """返回 [(报告期, 员工人数)]，只含员工人数非空的报告期。"""
    import requests

    norm = _norm_code(code)
    if not norm:
        return []
    prefix = _market_prefix(norm)
    if not prefix:
        return []
    resp = requests.get(
        f"{_F10_BASE}?code={prefix}{norm}",
        headers=_HEADERS,
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    rows = data.get("zyzb") or []
    series: List[Tuple[str, Optional[float]]] = []
    for row in rows:
        report_date = str(row.get("REPORT_DATE") or "")[:10]
        staff = row.get("STAFF_NUM")
        if not report_date:
            continue
        if staff in (None, "", "-"):
            continue
        try:
            series.append((report_date, float(staff)))
        except (TypeError, ValueError):
            continue
    return series


def _same_period_last_year(report_date: str) -> str:
    """2025-06-30 -> 2024-06-30"""
    try:
        return f"{int(report_date[:4]) - 1}{report_date[4:]}"
    except (TypeError, ValueError):
        return ""


def fetch_staff_detail(code: str, timeout: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """取员工人数与人员增速明细。取不到返回 None。"""
    norm = _norm_code(code)
    if not norm:
        return None
    timeout = timeout if timeout is not None else _call_timeout()
    try:
        series = _fetch_staff_series(norm, timeout)
    except Exception as exc:  # noqa: BLE001
        log.warning("员工人数取数失败 %s: %s", norm, exc)
        return None
    if not series:
        log.info("员工人数不可得 %s: F10 未披露该报告期", norm)
        return None

    series.sort(key=lambda x: x[0], reverse=True)
    latest_date, latest_num = series[0]
    prior_target = _same_period_last_year(latest_date)
    prior_num = None
    prior_date = ""
    for report_date, num in series[1:]:
        if report_date == prior_target:
            prior_num = num
            prior_date = report_date
            break

    growth = None
    if prior_num:
        growth = latest_num / prior_num - 1.0

    return {
        "code": norm,
        "staff_num": latest_num,
        "staff_report_date": latest_date,
        "staff_num_prior": prior_num,
        "staff_report_date_prior": prior_date,
        "headcount_growth": growth,
        "source": "eastmoney:F10_OperationsRequired(STAFF_NUM)",
        "approximate": False,
        "notes": [
            f"员工人数 {latest_num:.0f} 人（{latest_date} 报告期，年报/半年报披露）",
            (
                f"去年同期 {prior_num:.0f} 人（{prior_date}），人员增速 {growth:.2%}"
                if growth is not None
                else "去年同期员工人数未披露，人员增速不可得"
            ),
        ],
    }


def get_staff_detail(
    code: str, timeout: Optional[int] = None, use_cache: bool = True
) -> Optional[Dict[str, Any]]:
    """员工人数明细（带缓存）。取不到返回 None。"""
    norm = _norm_code(code)
    if not norm:
        return None
    if use_cache:
        hit = _CACHE.get(norm)
        if hit is not None:
            return hit

    detail = fetch_staff_detail(norm, timeout=timeout)
    if detail is not None and use_cache:
        _CACHE.set(norm, detail)
    return detail


def clear_cache() -> None:
    """清空进程内缓存（磁盘缓存保留）。"""
    _CACHE.clear_memory()


__all__ = ["fetch_staff_detail", "get_staff_detail", "clear_cache"]
