"""逐股自由现金流 FCF（元）。

通道 1（主）：``ak.stock_financial_abstract(symbol="600519")`` 的指标行
              「每股企业自由现金流量」（缺失时用「每股股东自由现金流量」）
              FCF(元) = 每股企业自由现金流量 × 总股本
通道 2（回退）：``ak.stock_financial_report_sina(stock="sh600519", symbol="现金流量表")``
              FCF(元) = 经营活动产生的现金流量净额
                        - 购建固定资产、无形资产和其他长期资产所支付的现金

期数口径：财务摘要按报告期倒序排列，逐股取**最近一个非空的报告期**，
明细里记录 report_period（不同股票的期数可能不同，属已知口径限制，明细会标注）。

总股本来源：调用方传入 -> 深交所名录(A股总股本) -> 总市值 / 现价 推导。

银行等无资本开支口径的公司两条通道都会取不到，返回 None（不编造数值）。
缓存：进程内 dict + 磁盘 pickle（cache 目录，默认 24 小时）。
"""

from __future__ import annotations

import logging
import os
import pickle
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

log = logging.getLogger(__name__)

_DEFAULT_CACHE_HOURS = 24
# 磁盘缓存版本：字段结构变化时递增，旧缓存直接忽略重建
# v2 = 补上 fcf_indicator / total_shares_source（缓存命中时就地重算）
# v3 = 总股本口径改为「同源总市值/现价 -> 东财总股本 -> 深市名录」，并加金融行业口径保护
_CASHFLOW_CACHE_VERSION = 3
_CACHE_LOCK = threading.Lock()
_MEMO: Dict[str, Dict[str, Any]] = {}

# 财务摘要里优先使用「每股企业自由现金流量」，其次「每股股东自由现金流量」
_FCF_INDICATORS = ("每股企业自由现金流量", "每股股东自由现金流量")
# 最多回看多少个报告期找非空值
_MAX_PERIOD_SCAN = 6
# 现金流量表科目列名（各家模板有「所支付」/「支付」两种写法，用模式匹配兜底）
_OCF_COLUMN_CANDIDATES = ("经营活动产生的现金流量净额",)
_CAPEX_COLUMN_CANDIDATES = (
    "购建固定资产、无形资产和其他长期资产所支付的现金",
    "购建固定资产、无形资产和其他长期资产支付的现金",
    "购建固定资产、无形资产和其他长期资产支付的现金净额",
)
# 金融行业的经营活动现金流以资产负债表流量为主（存款/贷款/交易资产），
# 「OCF - 资本开支」与实业公司的 FCF 不可比；新浪财务摘要对金融股同样不给 FCF，
# 这里保持一致：金融股不套用现金流量表口径，FCF 返回 None。
_FINANCIAL_INDUSTRY_KEYWORDS = (
    "货币金融服务",
    "资本市场服务",
    "保险业",
    "其他金融业",
    "金融信托",
    "金融租赁",
)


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


# ==========================================
# 磁盘缓存
# ==========================================
def _cache_path() -> Path:
    from ..config import cache_dir

    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "cashflow.pkl"


def _cache_hours() -> int:
    try:
        return int(os.environ.get("QUANT_CASHFLOW_CACHE_HOURS", _DEFAULT_CACHE_HOURS))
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
        log.warning("FCF 缓存读取失败 %s: %s", path, exc)
        return {}
    if not isinstance(payload, dict):
        return {}
    version = payload.get("__version__")
    records = payload.get("__records__")
    if version != _CASHFLOW_CACHE_VERSION or not isinstance(records, dict):
        log.info("FCF 缓存版本不匹配（%s != %s），忽略并重建", version, _CASHFLOW_CACHE_VERSION)
        return {}
    return records


def _save_disk_cache(data: Dict[str, Dict[str, Any]]) -> None:
    path = _cache_path()
    try:
        with path.open("wb") as fh:
            pickle.dump({"__version__": _CASHFLOW_CACHE_VERSION, "__records__": data}, fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("FCF 缓存写入失败 %s: %s", path, exc)


# ==========================================
# 取数
# ==========================================
def _fetch_em_total_shares(code: str) -> Optional[float]:
    """东财个股信息里的总股本（含 H 股，与财务摘要每股指标口径一致）。"""
    import akshare as ak  # noqa: PLC0415

    df = ak.stock_individual_info_em(symbol=code)
    if df is None or df.empty:
        return None
    for row in df.to_dict("records"):
        if str(row.get("item")).strip() == "总股本":
            return _num(row.get("value"))
    return None


def resolve_total_shares(
    code: str,
    total_shares: Optional[float] = None,
    price: Optional[float] = None,
    total_mv: Optional[float] = None,
) -> Tuple[Optional[float], str]:
    """解析总股本（股）。返回 (总股本, 来源说明)。取不到返回 (None, 原因)。

    口径优先级（越靠前越准）：
    1. 调用方传入；
    2. 总市值 / 现价（两者同源时相除即总股本，与每股财务指标同口径）；
    3. 东财个股信息的「总股本」（含 H 股）；
    4. 深交所名录「A股总股本」（只有 A 股口径，A+H 公司会低估）。
    """
    if total_shares is not None and total_shares > 0:
        return float(total_shares), "caller"
    if price and total_mv and price > 0 and total_mv > 0:
        return float(total_mv) / float(price), "derived:total_mv/price"
    try:
        value = _fetch_em_total_shares(code)
        if value and value > 0:
            return value, "akshare:stock_individual_info_em"
    except Exception as exc:  # noqa: BLE001
        log.debug("东财总股本取数失败 %s: %s", code, exc)
    try:
        from .listing import get_listing

        info = get_listing(code)
        if info is not None and info.total_shares and info.total_shares > 0:
            return float(info.total_shares), "listing:sz_name_code(A股口径)"
    except Exception as exc:  # noqa: BLE001
        log.debug("名录总股本查询失败 %s: %s", code, exc)
    return None, "unavailable"


def _fetch_abstract(code: str) -> Any:
    import akshare as ak  # noqa: PLC0415

    return ak.stock_financial_abstract(symbol=code)


def fetch_per_share_fcf(code: str, timeout: Optional[int] = None) -> Tuple[Optional[float], Optional[str], Optional[str]]:
    """每股自由现金流（元/股）、报告期、指标名。取不到返回 (None, None, None)。"""
    timeout = timeout if timeout is not None else _call_timeout()
    try:
        df = _run(lambda: _fetch_abstract(code), timeout, f"fcf:abstract:{code}")
    except Exception as exc:  # noqa: BLE001
        log.warning("财务摘要取数失败 %s: %s", code, exc)
        return None, None, None
    if df is None or df.empty or "指标" not in df.columns:
        return None, None, None

    period_cols = sorted(
        [str(c) for c in df.columns if str(c).isdigit()],
        reverse=True,
    )
    if not period_cols:
        return None, None, None

    for indicator in _FCF_INDICATORS:
        hit = df[df["指标"].astype(str).str.strip() == indicator]
        if hit.empty:
            continue
        for period in period_cols[:_MAX_PERIOD_SCAN]:
            value = _num(hit[period].iloc[0])
            if value is not None:
                return value, period, indicator
    return None, None, None


def _fetch_cash_flow_statement(code: str) -> Any:
    import akshare as ak  # noqa: PLC0415

    norm = str(code).strip().zfill(6)
    market = "sh" if norm.startswith(("6", "5", "9")) else "sz"
    return ak.stock_financial_report_sina(stock=f"{market}{norm}", symbol="现金流量表")


def _pick_column(columns: Any, candidates: Tuple[str, ...], keyword: Optional[str] = None) -> Optional[str]:
    """按候选名精确匹配，再按关键词模式兜底（不同公司的报表模板列名有出入）。"""
    names = {str(c).strip(): c for c in columns}
    for candidate in candidates:
        if candidate in names:
            return names[candidate]
    if keyword:
        for name, col in names.items():
            if keyword in name:
                return col
    return None


def is_financial(code: str) -> bool:
    """是否金融行业（银行/证券/保险等）。名录里没有行业时返回 False。"""
    try:
        from .listing import get_listing

        info = get_listing(code)
    except Exception as exc:  # noqa: BLE001
        log.debug("行业查询失败 %s: %s", code, exc)
        return False
    if info is None or not info.industry:
        return False
    return any(keyword in str(info.industry) for keyword in _FINANCIAL_INDUSTRY_KEYWORDS)


def fetch_statement_fcf(code: str, timeout: Optional[int] = None) -> Tuple[Optional[float], Optional[str]]:
    """现金流量表口径 FCF（元）、报告期。取不到返回 (None, None)。"""
    timeout = timeout if timeout is not None else _call_timeout()
    try:
        df = _run(lambda: _fetch_cash_flow_statement(code), timeout, f"fcf:sina:{code}")
    except Exception as exc:  # noqa: BLE001
        log.warning("现金流量表取数失败 %s: %s", code, exc)
        return None, None
    if df is None or df.empty:
        return None, None

    row = None
    if "报告日" in df.columns:
        row = df.sort_values("报告日", ascending=False, kind="stable").iloc[0]
    else:
        row = df.iloc[0]

    ocf_col = _pick_column(df.columns, _OCF_COLUMN_CANDIDATES, keyword="经营活动产生的现金流量净额")
    capex_col = _pick_column(df.columns, _CAPEX_COLUMN_CANDIDATES, keyword="购建固定资产")
    report_date = str(row.get("报告日")) if "报告日" in df.columns else None
    if ocf_col is None or capex_col is None:
        return None, report_date
    ocf = _num(row.get(ocf_col))
    capex = _num(row.get(capex_col))
    if ocf is None or capex is None:
        return None, report_date
    return ocf - capex, report_date


def _load_cached_detail(code: str) -> Optional[Dict[str, Any]]:
    """取缓存的 FCF 明细（进程内优先，其次磁盘）。"""
    with _CACHE_LOCK:
        hit = _MEMO.get(code)
    if hit is not None:
        return hit
    disk = _load_disk_cache(_cache_hours())
    hit = disk.get(code)
    if hit is not None:
        with _CACHE_LOCK:
            _MEMO[code] = hit
    return hit


def get_free_cash_flow_detail(
    code: str,
    total_shares: Optional[float] = None,
    price: Optional[float] = None,
    total_mv: Optional[float] = None,
    timeout: Optional[int] = None,
    use_cache: bool = True,
) -> Optional[Dict[str, Any]]:
    """FCF 明细。取不到返回 None。

    返回：code / fcf / fcf_per_share / report_period / total_shares / source / notes
    """
    norm = str(code).strip().zfill(6)
    timeout = timeout if timeout is not None else _call_timeout()

    cached = _load_cached_detail(norm) if use_cache else None
    if cached is not None:
        # 缓存命中：只用缓存里的原料就地重算，不发网络请求
        per_share = cached.get("fcf_per_share")
        period = cached.get("report_period")
        indicator = cached.get("fcf_indicator")
        if total_shares is not None and total_shares > 0:
            shares: Optional[float] = float(total_shares)
            shares_source = "caller"
        elif price and total_mv and price > 0 and total_mv > 0:
            # 快照同源时相除即总股本（免费且与每股口径一致），优先于缓存里的旧股本
            shares = float(total_mv) / float(price)
            shares_source = "derived:total_mv/price"
        else:
            shares = cached.get("total_shares")
            shares_source = cached.get("total_shares_source") or "cached"
            if shares is None:
                shares, shares_source = resolve_total_shares(
                    norm, total_shares=total_shares, price=price, total_mv=total_mv
                )
        if per_share is not None and shares:
            notes = [
                f"每股企业自由现金流量口径：{indicator}={per_share:.4f} 元/股 × 总股本 {shares:.0f}"
            ]
            if period:
                notes.append(f"报告期 {period}（逐股取最近一个非空报告期，期数可能不一致）")
            if shares_source != "caller":
                notes.append(f"总股本来源：{shares_source}")
            detail = dict(cached)
            detail.update(
                {
                    "fcf": per_share * shares,
                    "report_period": period,
                    "total_shares": shares,
                    "source": "akshare:financial_abstract",
                    "approximate": False,
                    "notes": notes,
                }
            )
            return detail
        if cached.get("fcf") is not None:
            return cached

    per_share, period, indicator = fetch_per_share_fcf(norm, timeout=timeout)
    shares, shares_source = resolve_total_shares(
        norm, total_shares=total_shares, price=price, total_mv=total_mv
    )

    notes: List[str] = []
    fcf: Optional[float] = None
    source = ""
    report_period = period
    if per_share is not None and shares:
        fcf = per_share * shares
        source = "akshare:financial_abstract"
        notes.append(f"每股企业自由现金流量口径：{indicator}={per_share:.4f} 元/股 × 总股本 {shares:.0f}")
        if period:
            notes.append(f"报告期 {period}（逐股取最近一个非空报告期，期数可能不一致）")
        if shares_source != "caller":
            notes.append(f"总股本来源：{shares_source}")
    else:
        if per_share is None:
            notes.append("财务摘要无「每股企业自由现金流量」，回落到新浪现金流量表口径")
        else:
            notes.append("总股本不可得，回落到新浪现金流量表口径")
        if is_financial(norm):
            # 金融股不套用现金流量表口径：OCF 以资产负债表流量为主，与实业 FCF 不可比
            log.info("FCF 不可得 %s: 金融行业不适用 OCF-资本开支 口径", norm)
            notes.append("金融行业（银行/证券/保险）的经营活动现金流以资产负债表流量为主，FCF 口径不适用")
            return None
        value, report_date = fetch_statement_fcf(norm, timeout=timeout)
        if value is not None:
            fcf = value
            source = "sina:cash_flow_statement"
            report_period = report_date
            notes.append("FCF = 经营活动产生的现金流量净额 - 购建固定资产等支付的现金")
            if report_date:
                notes.append(f"报告期 {report_date}")
        else:
            log.warning("FCF 不可得 %s: 两条通道均无数据", norm)
            return None

    detail: Dict[str, Any] = {
        "code": norm,
        "fcf": fcf,
        "fcf_per_share": per_share,
        "fcf_indicator": indicator,
        "report_period": report_period,
        "total_shares": shares,
        "total_shares_source": shares_source,
        "source": source,
        "approximate": source == "sina:cash_flow_statement",
        "notes": notes,
    }

    if use_cache:
        with _CACHE_LOCK:
            _MEMO[norm] = detail
            cache = _load_disk_cache(_cache_hours())
            cache[norm] = detail
            _save_disk_cache(cache)
    return detail


def get_free_cash_flow(
    code: str,
    total_shares: Optional[float] = None,
    price: Optional[float] = None,
    total_mv: Optional[float] = None,
    timeout: Optional[int] = None,
    use_cache: bool = True,
) -> Optional[float]:
    """自由现金流（元）。取不到返回 None。"""
    detail = get_free_cash_flow_detail(
        code,
        total_shares=total_shares,
        price=price,
        total_mv=total_mv,
        timeout=timeout,
        use_cache=use_cache,
    )
    if detail is None:
        return None
    value = detail.get("fcf")
    return float(value) if value is not None else None


def clear_cache() -> None:
    """清空进程内缓存（磁盘缓存保留）。"""
    with _CACHE_LOCK:
        _MEMO.clear()


__all__ = [
    "resolve_total_shares",
    "fetch_per_share_fcf",
    "fetch_statement_fcf",
    "get_free_cash_flow_detail",
    "get_free_cash_flow",
    "clear_cache",
]
