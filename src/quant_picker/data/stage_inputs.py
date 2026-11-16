"""产业阶段判定的输入字段（营收 / 资本开支 / 合同负债 / 人工成本）。

为什么需要这个通道：
    阶段规则要的输入（capex、revenue、backlog_months、subscription_rev_growth、
    rev_growth、headcount_growth、outcome_based_rev）在 A 股没有直接公开口径，
    旧实现全部拿不到 → 阶段判定永远兜底 Stage3、置信度 0.2。

通道：新浪三大报表（同一份财务摘要 + 现金流量表 + 资产负债表）
    - 财务摘要：「营业总收入」「营业总收入增长率」「净利润」「归母净利润」
    - 现金流量表：「购建固定资产、无形资产和其他长期资产所支付的现金」（资本开支）
                 「支付给职工以及为职工支付的现金」（人工成本支出）
                 「经营活动产生的现金流量净额」
    - 资产负债表：「合同负债」（已收未交付的订单/预收款）

口径纪律：
    1. 三张表**按同一个报告日对齐**（都取最新报告日），避免季报累计数与年报混算；
    2. 没有公开口径的字段一律用**显式代理**（approximate=True + proxy_source 标注），
       绝不把代理值当成实测值；
    3. 原始字段拿不到就返回 None，不编造。

缓存：进程内 dict + 磁盘 pickle（cache 目录，默认 24 小时）。
"""

from __future__ import annotations

import logging
import os
import pickle
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

_DEFAULT_CACHE_HOURS = 24
# 磁盘缓存版本：字段结构变化时递增，旧缓存直接忽略重建
# v1 = 营收/资本开支/合同负债/人工成本
# v2 = 增加员工人数与人员增速（东财 F10 STAFF_NUM，公开直取）
_STAGE_INPUTS_CACHE_VERSION = 2
_CACHE_LOCK = threading.Lock()
_MEMO: Dict[str, Dict[str, Any]] = {}

# 新浪报表里科目名的不同写法（各家模板有出入）
_CAPEX_COLUMNS = (
    "购建固定资产、无形资产和其他长期资产所支付的现金",
    "购建固定资产、无形资产和其他长期资产支付的现金",
    "购建固定资产、无形资产和其他长期资产支付的现金净额",
)
_LABOR_COLUMNS = (
    "支付给职工以及为职工支付的现金",
    "支付给职工及为职工支付的现金",
)
_OCF_COLUMNS = ("经营活动产生的现金流量净额",)
_PREPAID_COLUMNS = ("合同负债",)


# ==========================================
# 基础工具
# ==========================================
def _call_timeout(default: int = 25) -> int:
    try:
        return int(os.environ.get("QUANT_DATA_TIMEOUT", default))
    except (TypeError, ValueError):
        return default


def _run(func: Any, timeout: int, label: str) -> Any:
    from .providers import run_with_timeout

    return run_with_timeout(func, timeout, label=label)


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value == value else None
    text = str(value).strip().replace(",", "")
    if not text or text.lower() in {"nan", "none", "-", "--"}:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if number == number else None


def _norm_code(code: Any) -> Optional[str]:
    digits = "".join(ch for ch in str(code or "").strip() if ch.isdigit())
    if len(digits) > 6:
        digits = digits[-6:]
    return digits if len(digits) == 6 else None


def _prefixed(code: str) -> Optional[str]:
    norm = _norm_code(code)
    if not norm:
        return None
    if norm.startswith(("6", "5", "9")):
        return f"sh{norm}"
    if norm.startswith(("0", "2", "3")):
        return f"sz{norm}"
    return None


def _pick_column(columns: Any, candidates: Tuple[str, ...], keyword: Optional[str] = None) -> Optional[str]:
    names = {str(c).strip(): c for c in columns}
    for candidate in candidates:
        if candidate in names:
            return names[candidate]
    if keyword:
        for name, col in names.items():
            if keyword in name:
                return col
    return None


# ==========================================
# 磁盘缓存
# ==========================================
def _cache_path() -> Path:
    from ..config import cache_dir

    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "stage_inputs.pkl"


def _cache_hours() -> int:
    try:
        return int(os.environ.get("QUANT_STAGE_INPUTS_CACHE_HOURS", _DEFAULT_CACHE_HOURS))
    except (TypeError, ValueError):
        return _DEFAULT_CACHE_HOURS


def _load_disk_cache(max_age_hours: int) -> Dict[str, Dict[str, Any]]:
    path = _cache_path()
    if not path.exists():
        return {}
    age_h = (datetime.now().timestamp() - path.stat().st_mtime) / 3600.0
    if age_h > max_age_hours:
        return {}
    try:
        with path.open("rb") as fh:
            payload = pickle.load(fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("阶段输入缓存读取失败 %s: %s", path, exc)
        return {}
    if not isinstance(payload, dict):
        return {}
    if payload.get("__version__") != _STAGE_INPUTS_CACHE_VERSION:
        log.info("阶段输入缓存版本不匹配，忽略并重建")
        return {}
    records = payload.get("__records__")
    return records if isinstance(records, dict) else {}


def _save_disk_cache(data: Dict[str, Dict[str, Any]]) -> None:
    path = _cache_path()
    try:
        with path.open("wb") as fh:
            pickle.dump({"__version__": _STAGE_INPUTS_CACHE_VERSION, "__records__": data}, fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("阶段输入缓存写入失败 %s: %s", path, exc)


# ==========================================
# 取数
# ==========================================
def _fetch_abstract(symbol: str) -> Any:
    import akshare as ak  # noqa: PLC0415

    return ak.stock_financial_abstract(symbol=symbol)


def _fetch_statement(symbol: str, statement: str) -> Any:
    import akshare as ak  # noqa: PLC0415

    return ak.stock_financial_report_sina(stock=symbol, symbol=statement)


def _period_columns(df: Any) -> List[str]:
    if df is None or "指标" not in getattr(df, "columns", []):
        return []
    return sorted([str(c) for c in df.columns if str(c).isdigit()], reverse=True)


def _abstract_value(df: Any, indicator: str, period: str) -> Optional[float]:
    """财务摘要里某个指标在指定报告期的值。"""
    if df is None or df.empty or "指标" not in df.columns:
        return None
    hit = df[df["指标"].astype(str).str.strip() == indicator]
    if hit.empty or period not in df.columns:
        return None
    return _num(hit[period].iloc[0])


def _statement_row(df: Any) -> Optional[Any]:
    """报表里最新报告日那一行。"""
    if df is None or df.empty:
        return None
    if "报告日" in df.columns:
        return df.sort_values("报告日", ascending=False, kind="stable").iloc[0]
    return df.iloc[0]


def _statement_value(df: Any, row: Any, candidates: Tuple[str, ...], keyword: str) -> Optional[float]:
    if df is None or row is None:
        return None
    col = _pick_column(df.columns, candidates, keyword=keyword)
    if col is None:
        return None
    return _num(row.get(col))


def _prior_year_period(period: str) -> Optional[str]:
    """同报告日的去年同期（20260930 -> 20250930）。"""
    try:
        year = int(period[:4])
        return f"{year - 1}{period[4:]}"
    except (TypeError, ValueError):
        return None


def fetch_stage_inputs(code: str, timeout: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """取单只股票的产业阶段输入。

    返回示例字段：
        revenue / rev_growth / capex / capex_intensity / backlog_months /
        prepaid_growth / labor_cash / labor_cost_growth / ocf / net_profit /
        cash_conversion / report_period / source / proxy_fields / notes
    取不到任何报表返回 None。
    """
    norm = _norm_code(code)
    if not norm:
        return None
    symbol = _prefixed(norm)
    if symbol is None:
        return None

    timeout = timeout if timeout is not None else _call_timeout()
    notes: List[str] = []
    proxy_fields: List[str] = []

    # ---- 财务摘要：营收 / 营收增速 / 净利润 ----
    revenue = rev_growth = net_profit = None
    period: Optional[str] = None
    try:
        abstract = _run(lambda: _fetch_abstract(symbol), timeout, f"stage:abstract:{norm}")
    except Exception as exc:  # noqa: BLE001
        log.warning("阶段输入：财务摘要取数失败 %s: %s", norm, exc)
        abstract = None
    periods = _period_columns(abstract)
    if periods:
        for cand in periods[:4]:
            rev = _abstract_value(abstract, "营业总收入", cand)
            if rev is not None:
                period = cand
                revenue = rev
                net_profit = _abstract_value(abstract, "净利润", cand)
                raw_growth = _abstract_value(abstract, "营业总收入增长率", cand)
                if raw_growth is None:
                    raw_growth = _abstract_value(abstract, "营业总收入同比增长率", cand)
                if raw_growth is not None:
                    rev_growth = raw_growth / 100.0
                break
    else:
        log.warning("阶段输入：财务摘要无营业总收入 %s", norm)

    # ---- 现金流量表：资本开支 / 人工成本 / 经营现金流 ----
    capex = labor_cash = ocf = None
    labor_prev = None
    try:
        cash_flow = _run(
            lambda: _fetch_statement(symbol, "现金流量表"), timeout, f"stage:cashflow:{norm}"
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("阶段输入：现金流量表取数失败 %s: %s", norm, exc)
        cash_flow = None
    if cash_flow is not None and not cash_flow.empty:
        row = _statement_row(cash_flow)
        capex = _statement_value(cash_flow, row, _CAPEX_COLUMNS, "购建固定资产")
        labor_cash = _statement_value(cash_flow, row, _LABOR_COLUMNS, "支付给职工")
        ocf = _statement_value(cash_flow, row, _OCF_COLUMNS, "经营活动产生的现金流量净额")
        # 去年同期人工成本（用于人工成本同比）
        prior = _prior_year_period(period) if period else None
        if prior:
            prior_rows = cash_flow[cash_flow["报告日"].astype(str) == prior] if "报告日" in cash_flow.columns else None
            if prior_rows is not None and not prior_rows.empty:
                labor_prev = _statement_value(
                    cash_flow, prior_rows.iloc[0], _LABOR_COLUMNS, "支付给职工"
                )

    # ---- 资产负债表：合同负债 ----
    prepaid = None
    prepaid_prev = None
    try:
        balance = _run(
            lambda: _fetch_statement(symbol, "资产负债表"), timeout, f"stage:balance:{norm}"
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("阶段输入：资产负债表取数失败 %s: %s", norm, exc)
        balance = None
    if balance is not None and not balance.empty:
        row = _statement_row(balance)
        prepaid = _statement_value(balance, row, _PREPAID_COLUMNS, "合同负债")
        prior = _prior_year_period(period) if period else None
        if prior and "报告日" in balance.columns:
            prior_rows = balance[balance["报告日"].astype(str) == prior]
            if not prior_rows.empty:
                prepaid_prev = _statement_value(
                    balance, prior_rows.iloc[0], _PREPAID_COLUMNS, "合同负债"
                )

    if revenue is None and capex is None and prepaid is None:
        return None

    # ---- 派生指标（代理口径一律标注） ----
    capex_intensity = None
    if capex is not None and revenue:
        capex_intensity = capex / revenue
        notes.append(f"资本开支强度 = 资本开支 {capex/1e8:.2f} 亿 / 营业总收入 {revenue/1e8:.2f} 亿")

    backlog_months = None
    if prepaid is not None and revenue:
        backlog_months = prepaid / revenue * 12.0
        proxy_fields.append("backlog_months")
        notes.append(
            f"在手订单覆盖 {backlog_months:.1f} 个月 = 合同负债 {prepaid/1e8:.2f} 亿 / 营业总收入 × 12（代理口径）"
        )

    prepaid_growth = None
    if prepaid is not None and prepaid_prev:
        prepaid_growth = prepaid / prepaid_prev - 1.0
        proxy_fields.append("prepaid_growth")
        notes.append(
            f"预收/合同负债同比 {prepaid_growth:.1%}（代理口径，作为「订阅收入增速」的替代证据）"
        )

    labor_cost_growth = None
    if labor_cash is not None and labor_prev:
        labor_cost_growth = labor_cash / labor_prev - 1.0
        notes.append(f"人工成本同比 {labor_cost_growth:.1%}（兜底代理口径，仅在员工人数不可得时使用）")

    # 人员增速：优先公开直取（东财 F10 披露的员工人数），取不到才用人工成本同比兜底。
    headcount_growth = None
    staff_num = None
    staff_report_date = None
    staff_source = None
    try:
        from .staff import get_staff_detail

        staff_detail = get_staff_detail(norm, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.warning("员工人数取数失败 %s: %s", norm, exc)
        staff_detail = None
    if staff_detail and staff_detail.get("headcount_growth") is not None:
        headcount_growth = staff_detail.get("headcount_growth")
        staff_num = staff_detail.get("staff_num")
        staff_report_date = staff_detail.get("staff_report_date")
        staff_source = staff_detail.get("source")
        notes.append(
            f"人员增速 {headcount_growth:.1%}（公开披露员工人数 {staff_num:.0f} 人，"
            f"{staff_report_date} 报告期，来源 {staff_source}）"
        )
    elif labor_cost_growth is not None:
        headcount_growth = labor_cost_growth
        staff_source = "proxy:labor_cost"
        proxy_fields.append("headcount_growth")
        notes.append(
            f"人员增速 {headcount_growth:.1%}（代理口径：员工人数未披露，改用「支付给职工…的现金」同比）"
        )

    cash_conversion = None
    if ocf is not None and net_profit:
        cash_conversion = ocf / net_profit
        notes.append(f"现金兑现度 = 经营现金流净额 / 净利润 = {cash_conversion:.2f}")

    detail: Dict[str, Any] = {
        "code": norm,
        "report_period": period,
        "revenue": revenue,
        "rev_growth": rev_growth,
        "capex": capex,
        "capex_intensity": capex_intensity,
        "backlog_months": backlog_months,
        "prepaid_growth": prepaid_growth,
        "labor_cash": labor_cash,
        "labor_cost_growth": labor_cost_growth,
        "headcount_growth": headcount_growth,
        "staff_num": staff_num,
        "staff_report_date": staff_report_date,
        "headcount_source": staff_source,
        "ocf": ocf,
        "net_profit": net_profit,
        "cash_conversion": cash_conversion,
        "source": "sina:financial_abstract+cash_flow_statement+balance_sheet",
        "proxy_fields": proxy_fields,
        "notes": notes,
    }
    return detail


def get_stage_inputs(
    code: str, timeout: Optional[int] = None, use_cache: bool = True
) -> Optional[Dict[str, Any]]:
    """产业阶段输入明细（带缓存）。取不到返回 None。"""
    norm = _norm_code(code)
    if not norm:
        return None
    if use_cache:
        with _CACHE_LOCK:
            hit = _MEMO.get(norm)
        if hit is not None:
            return hit
        disk = _load_disk_cache(_cache_hours())
        hit = disk.get(norm)
        if hit is not None:
            with _CACHE_LOCK:
                _MEMO[norm] = hit
            return hit

    detail = fetch_stage_inputs(norm, timeout=timeout)
    if detail is not None and use_cache:
        with _CACHE_LOCK:
            _MEMO[norm] = detail
            cache = _load_disk_cache(_cache_hours())
            cache[norm] = detail
            _save_disk_cache(cache)
    return detail


def clear_cache() -> None:
    """清空进程内缓存（磁盘缓存保留）。"""
    with _CACHE_LOCK:
        _MEMO.clear()


__all__ = [
    "fetch_stage_inputs",
    "get_stage_inputs",
    "clear_cache",
]
