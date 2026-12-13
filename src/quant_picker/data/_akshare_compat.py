"""akshare 版本兼容层（兼容 1.20.65 接口变更，并保留老版本与腾讯兜底）。"""

from __future__ import annotations

import inspect
import logging
import threading
from datetime import datetime, timedelta
from typing import Any, Optional

from quant_picker.data._utils import norm_code, parse_float, prefixed_code

log = logging.getLogger(__name__)

# index_zh_daily_sina 内部使用 py_mini_racer.MiniRacer() 解密，多线程并发会破坏 V8 isolate
_INDEX_V8_LOCK = threading.Lock()

_HIST_EM_COLUMN_MAP = {
    "日期": "date",
    "开盘": "open",
    "最高": "high",
    "最低": "low",
    "收盘": "close",
    "成交量": "volume",
    "成交额": "amount",
    "换手率": "turn",
    "涨跌幅": "pct_chg",
}
_HIST_NUMERIC_COLS = ("open", "high", "low", "close", "volume", "amount", "turn", "pct_chg")


def fetch_financial_report_sina(symbol: str, indicator: str) -> Any:
    """新浪三大表兼容调用（1.20.65: symbol/indicator；1.20.1: stock/symbol）。"""
    import akshare as ak  # noqa: PLC0415

    fn = ak.stock_financial_report_sina
    target = prefixed_code(symbol) or str(symbol).strip()
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}

    if "indicator" in params:
        return fn(symbol=target, indicator=indicator)
    if "stock" in params:
        return fn(stock=target, symbol=indicator)

    try:
        return fn(symbol=target, indicator=indicator)
    except TypeError:
        return fn(stock=target, symbol=indicator)


def _normalize_hist_df(df: Any) -> Any:
    import pandas as pd  # noqa: PLC0415

    if df is None or getattr(df, "empty", True):
        return None
    out = df.copy()
    if "date" not in out.columns:
        return None
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    out = out.dropna(subset=["date"])
    if out.empty:
        return None
    for col in _HIST_NUMERIC_COLS:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.sort_values("date").reset_index(drop=True)
    if "pct_chg" not in out.columns and "close" in out.columns:
        out["pct_chg"] = out["close"].pct_change() * 100.0
    return out


def fetch_zh_a_hist(
    code: str,
    start_date: str = "",
    end_date: str = "",
    period: str = "daily",
    adjust: str = "qfq",
) -> Any:
    """A 股历史行情兼容调用：EM(1.20.65) / 旧版 stock_zh_a_hist -> 腾讯日线兜底。"""
    import akshare as ak  # noqa: PLC0415

    bare = norm_code(code) or str(code).strip()
    start_compact = start_date.replace("-", "").strip() if start_date else ""
    end_compact = end_date.replace("-", "").strip() if end_date else ""
    today_compact = datetime.now().strftime("%Y%m%d")

    em_fn = getattr(ak, "stock_zh_a_hist_em", None) or getattr(ak, "stock_zh_a_hist", None)
    if em_fn is not None:
        try:
            raw = em_fn(
                symbol=bare,
                period=period,
                start_date=start_compact or "19700101",
                end_date=end_compact or today_compact,
                adjust=adjust,
            )
            if raw is not None and not getattr(raw, "empty", True):
                normalized = _normalize_hist_df(raw.rename(columns=_HIST_EM_COLUMN_MAP))
                if normalized is not None:
                    return normalized
        except Exception as exc:  # noqa: BLE001
            log.debug("akshare 东财日线失败(%s): %s", bare, exc)

    if period != "daily":
        return None

    tx_fn = getattr(ak, "stock_zh_a_hist_tx", None)
    if tx_fn is None:
        return None

    tx_symbol = prefixed_code(bare) or str(code).strip()
    try:
        raw_tx = tx_fn(
            symbol=tx_symbol,
            start_date=start_compact or "19000101",
            end_date=end_compact or today_compact,
            adjust=adjust or "",
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("akshare 腾讯日线兜底失败(%s): %s", tx_symbol, exc)
        return None

    if raw_tx is None or getattr(raw_tx, "empty", True):
        return None
    import pandas as pd  # noqa: PLC0415

    tx_df = raw_tx.copy()
    if "turn" not in tx_df.columns and "turnover" in tx_df.columns:
        # 腾讯日线接口返回的 turnover 为小数比例，需换算为与东财一致的百分数换手率
        tx_df["turn"] = pd.to_numeric(tx_df["turnover"], errors="coerce") * 100.0
    return _normalize_hist_df(tx_df)


def fetch_latest_close_price(code: str, lookback_days: int = 30) -> Optional[float]:
    """用近 30 天日线最后有效收盘价兜底取现价（避免拉取全历史序列）。"""
    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=max(1, int(lookback_days)))
    hist = fetch_zh_a_hist(
        code=code,
        start_date=start_dt.strftime("%Y%m%d"),
        end_date=end_dt.strftime("%Y%m%d"),
        period="daily",
        adjust="qfq",
    )
    if hist is None or getattr(hist, "empty", True) or "close" not in hist.columns:
        return None
    closes = hist["close"].dropna()
    if closes.empty:
        return None
    price = parse_float(closes.iloc[-1])
    return price if price is not None and price > 0 else None


def _normalize_tx_spot_df(df: Any) -> Any:
    import pandas as pd  # noqa: PLC0415

    if df is None or getattr(df, "empty", True):
        return None
    if "code" not in df.columns:
        return None

    codes = df["code"].map(norm_code)
    out = pd.DataFrame({"代码": codes})
    if "name" in df.columns:
        out["名称"] = df["name"]
    if "zxj" in df.columns:
        out["最新价"] = pd.to_numeric(df["zxj"], errors="coerce")
    if "zdf" in df.columns:
        out["涨跌幅"] = pd.to_numeric(df["zdf"], errors="coerce")
    if "hsl" in df.columns:
        out["换手率"] = pd.to_numeric(df["hsl"], errors="coerce")
    if "volume" in df.columns:
        out["成交量"] = pd.to_numeric(df["volume"], errors="coerce")
    if "turnover" in df.columns:
        # 腾讯快照成交额单位为万元，统一折算为元
        out["成交额"] = pd.to_numeric(df["turnover"], errors="coerce") * 10_000.0
    if "zsz" in df.columns:
        # 腾讯快照总市值单位为亿元，统一折算为元
        out["总市值"] = pd.to_numeric(df["zsz"], errors="coerce") * 100_000_000.0
    if "ltsz" in df.columns:
        # 腾讯快照流通市值单位为亿元，统一折算为元
        out["流通市值"] = pd.to_numeric(df["ltsz"], errors="coerce") * 100_000_000.0
    if "pe_ttm" in df.columns:
        out["市盈率-动态"] = pd.to_numeric(df["pe_ttm"], errors="coerce")
    if "pn" in df.columns:
        out["市净率"] = pd.to_numeric(df["pn"], errors="coerce")

    out = out.dropna(subset=["代码"]).reset_index(drop=True)
    return out if not out.empty else None


def fetch_zh_a_spot_snapshot() -> Any:
    """全市场实时快照兼容调用：EM -> 腾讯(规范化列名与单位) -> 新浪/旧版。"""
    import akshare as ak  # noqa: PLC0415

    em_fn = getattr(ak, "stock_zh_a_spot_em", None)
    if em_fn is not None:
        try:
            df = em_fn()
            if df is not None and not getattr(df, "empty", True):
                return df
        except Exception as exc:  # noqa: BLE001
            log.warning("akshare stock_zh_a_spot_em 失败: %s", exc)

    tx_fn = getattr(ak, "stock_zh_a_spot_tx", None)
    if tx_fn is not None:
        try:
            raw_tx = tx_fn()
            norm_tx = _normalize_tx_spot_df(raw_tx)
            if norm_tx is not None and not getattr(norm_tx, "empty", True):
                return norm_tx
        except Exception as exc:  # noqa: BLE001
            log.warning("akshare stock_zh_a_spot_tx 失败: %s", exc)

    sina_fn = getattr(ak, "stock_zh_a_spot_sina", None) or getattr(ak, "stock_zh_a_spot", None)
    if sina_fn is not None:
        try:
            df = sina_fn()
            if df is not None and not getattr(df, "empty", True):
                return df
        except Exception as exc:  # noqa: BLE001
            log.warning("akshare 新浪全市场快照失败: %s", exc)

    return None


def fetch_individual_fund_flow(code: str, market: Optional[str] = None) -> Any:
    """个股主力资金流兼容调用：1.20.65 stock_fund_flow_individual_hist_em -> 旧版接口。"""
    import akshare as ak  # noqa: PLC0415

    bare = norm_code(code) or str(code).strip()
    mkt = market or ("sh" if bare.startswith(("6", "5")) else "sz")

    new_fn = getattr(ak, "stock_fund_flow_individual_hist_em", None)
    if new_fn is not None:
        return new_fn(symbol=bare, market=mkt)

    legacy_fn = getattr(ak, "stock_individual_fund_flow", None)
    if legacy_fn is not None:
        return legacy_fn(stock=bare, market=mkt)

    raise AttributeError("akshare 缺少个股资金流接口")


def fetch_zh_index_daily(symbol: str) -> Any:
    """指数日线兼容调用：锁保护新浪(index_zh_daily_sina/旧版) -> 腾讯兜底。"""
    import akshare as ak  # noqa: PLC0415
    import pandas as pd  # noqa: PLC0415

    target = str(symbol).strip()
    sina_fn = getattr(ak, "index_zh_daily_sina", None) or getattr(ak, "stock_zh_index_daily", None)
    df = None
    if sina_fn is not None:
        try:
            with _INDEX_V8_LOCK:
                df = sina_fn(symbol=target)
        except Exception as exc:  # noqa: BLE001
            log.debug("akshare 新浪指数日线失败(%s): %s", target, exc)
            df = None

    if df is None or getattr(df, "empty", True):
        tx_fn = getattr(ak, "index_zh_daily_tx", None)
        if tx_fn is not None:
            today_compact = datetime.now().strftime("%Y%m%d")
            try:
                df = tx_fn(symbol=target, start_date="20150101", end_date=today_compact)
            except Exception as exc:  # noqa: BLE001
                log.debug("akshare 腾讯指数日线失败(%s): %s", target, exc)
                df = None

    if df is None or getattr(df, "empty", True):
        return None
    if "date" not in df.columns or "close" not in df.columns:
        return None

    out = df[["date", "close"]].copy()
    out["date"] = out["date"].astype(str)
    out["close"] = pd.to_numeric(out["close"], errors="coerce")
    out = out.dropna(subset=["close"])
    if out.empty:
        return None
    return out.sort_values("date").reset_index(drop=True)


def fetch_bond_zh_us_rate(lookback_days: int = 90) -> Any:
    """中美国债收益率兼容调用：1.20.65 bond_zh_us_yield_em -> 旧版 bond_zh_us_rate。"""
    import akshare as ak  # noqa: PLC0415

    new_fn = getattr(ak, "bond_zh_us_yield_em", None)
    if new_fn is not None:
        start_dt = (datetime.now() - timedelta(days=max(1, int(lookback_days)))).strftime("%Y%m%d")
        return new_fn(start_date=start_dt)

    legacy_fn = getattr(ak, "bond_zh_us_rate", None)
    if legacy_fn is not None:
        return legacy_fn()

    raise AttributeError("akshare 缺少中美国债收益率接口")


__all__ = [
    "fetch_financial_report_sina",
    "fetch_zh_a_hist",
    "fetch_latest_close_price",
    "fetch_zh_a_spot_snapshot",
    "fetch_individual_fund_flow",
    "fetch_zh_index_daily",
    "fetch_bond_zh_us_rate",
]
