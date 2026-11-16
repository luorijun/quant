"""US10Y（美国 10 年期国债收益率）多通道取数。

取值顺序（见 macro/indicators.collect_macro_snapshot）::

    手动值 QUANT_US10Y_VALUE
        -> bond_zh_us_rate（akshare 中美国债收益率序列）
        -> FRED api（api.stlouisfed.org，需 32 位小写字母数字 api_key）
        -> FRED fredgraph.csv（免 Key）
        -> None（上层记告警并跳过该规则）

单位口径：各通道的 10Y 收益率都是**百分数**（如 4.94 表示 4.94%），
统一 /100 转成小数（0.0494），与规约里 us10y_high=0.05 的比较口径一致。

取不到就返回 None，绝不用 0 或默认值顶替。
"""

from __future__ import annotations

import csv
import io
import logging
import os
from typing import Any, List, Optional

log = logging.getLogger(__name__)

US10Y_SERIES = "DGS10"

# 需要从百分数换算成小数的指标后缀
_PERCENT_SUFFIXES = ("10y", "2y")

# 中美国债收益率序列里的列名（百分数）
_BOND_COLUMNS = {
    "us10y": "美国国债收益率10年",
    "us2y": "美国国债收益率2年",
}


def _call_timeout(default: int = 25) -> int:
    try:
        return int(os.environ.get("QUANT_DATA_TIMEOUT", default))
    except (TypeError, ValueError):
        return default


def to_decimal(indicator: str, value: Optional[float]) -> Optional[float]:
    """百分数转小数。"""
    if value is None:
        return None
    if indicator.endswith(_PERCENT_SUFFIXES):
        return value / 100.0
    return value


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value == value else None
    text = str(value).strip()
    if not text or text in {".", "-", "--"} or text.lower() in {"nan", "none"}:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if number == number else None


# ==========================================
# 通道 1：akshare 中美国债收益率序列
# ==========================================
def fetch_bond_rate(indicator: str, timeout: Optional[int] = None) -> Optional[float]:
    """ak.bond_zh_us_rate() 的中美国债收益率（百分数 -> 小数）。

    取最后一行（最新日期）。数据不可得返回 None。
    """
    col = _BOND_COLUMNS.get(indicator)
    if col is None:
        return None

    import akshare as ak  # noqa: PLC0415

    try:
        df = ak.bond_zh_us_rate()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond_zh_us_rate 取数失败: %s", exc)
        return None
    if df is None or df.empty:
        log.warning("bond_zh_us_rate 取数失败: 数据为空")
        return None

    if col not in df.columns:
        log.warning("bond_zh_us_rate 取数失败: 无「%s」列", col)
        return None

    if "日期" in df.columns:
        df = df.sort_values("日期", kind="stable")
    tail = df.tail(20)  # 末尾若干行里找最后一个有值的
    for value in reversed(tail[col].tolist()):
        number = _num(value)
        if number is not None:
            date_str = tail["日期"].iloc[-1] if "日期" in tail.columns else None
            log.info("US10Y 取自 bond_zh_us_rate：%s = %.2f%%", date_str, number)
            return number / 100.0
    log.warning("bond_zh_us_rate 取数失败: 「%s」列无有效值", col)
    return None


def fetch_bond_us10y(timeout: Optional[int] = None) -> Optional[float]:
    """US10Y 的 bond_zh_us_rate 通道（等价 fetch_bond_rate("us10y")）。"""
    return fetch_bond_rate("us10y", timeout=timeout)


# ==========================================
# 通道 2：FRED api（需 api_key）
# ==========================================
def fetch_fred_api(series_id: str, api_key: str, timeout: Optional[int] = None) -> Optional[float]:
    """FRED api.stlouisfed.org 取单个序列的最新值。缺 key 或请求失败返回 None。"""
    if not api_key:
        return None

    import requests  # noqa: PLC0415

    timeout = timeout if timeout is not None else _call_timeout()
    url = "https://api.stlouisfed.org/fred/series/observations"
    params = {"series_id": series_id, "file_type": "json", "api_key": api_key}
    try:
        resp = requests.get(
            url,
            params=params,
            timeout=timeout,
            headers={"User-Agent": "quant-picker/0.3"},
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("FRED api 取数失败 %s: %s", series_id, exc)
        return None

    observations = payload.get("observations") if isinstance(payload, dict) else None
    if not isinstance(observations, list):
        log.warning("FRED api 取数失败 %s: 响应结构异常", series_id)
        return None

    latest: Optional[float] = None
    latest_date: Optional[str] = None
    for item in observations:
        if not isinstance(item, dict):
            continue
        value = _num(item.get("value"))
        if value is None:
            continue
        latest = value
        latest_date = item.get("date")
    if latest is None:
        log.warning("FRED api 取数失败 %s: 无有效观测值", series_id)
        return None
    log.info("FRED api %s = %s（%s）", series_id, latest, latest_date)
    return latest


# ==========================================
# 通道 3：FRED fredgraph.csv（免 Key）
# ==========================================
def fetch_fred_graph(series_id: str, timeout: Optional[int] = None) -> Optional[float]:
    """FRED fredgraph.csv 取单个序列的最新值。"""
    import requests  # noqa: PLC0415

    timeout = timeout if timeout is not None else _call_timeout()
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    try:
        resp = requests.get(
            url,
            timeout=timeout,
            headers={"User-Agent": "quant-picker/0.3"},
        )
        resp.raise_for_status()
        reader = csv.reader(io.StringIO(resp.text))
        next(reader, None)  # 跳过表头 DATE, <SERIES>
        values: List[float] = []
        for row in reader:
            if len(row) < 2:
                continue
            value = _num(row[1])
            if value is not None:
                values.append(value)
    except Exception as exc:  # noqa: BLE001
        log.warning("FRED fredgraph 取数失败 %s: %s", series_id, exc)
        return None
    if not values:
        log.warning("FRED fredgraph 取数失败 %s: 无有效值", series_id)
        return None
    return values[-1]


# ==========================================
# 组合通道
# ==========================================
def fetch_us10y(
    manual: Optional[float] = None,
    api_key: str = "",
    timeout: Optional[int] = None,
) -> Optional[float]:
    """US10Y（小数）多通道取值。

    顺序：手动值 -> bond_zh_us_rate -> FRED api -> FRED fredgraph -> None。
    """
    if manual is not None:
        value = _num(manual)
        if value is not None:
            log.info("US10Y 取自手动值 %s", value)
            return value

    value = fetch_bond_us10y(timeout=timeout)
    if value is not None:
        return value

    if api_key:
        raw = fetch_fred_api(US10Y_SERIES, api_key, timeout=timeout)
        if raw is not None:
            return to_decimal("us10y", raw)

    raw = fetch_fred_graph(US10Y_SERIES, timeout=timeout)
    if raw is not None:
        return to_decimal("us10y", raw)

    log.warning("US10Y 全部通道不可得")
    return None


__all__ = [
    "US10Y_SERIES",
    "to_decimal",
    "fetch_bond_rate",
    "fetch_bond_us10y",
    "fetch_fred_api",
    "fetch_fred_graph",
    "fetch_us10y",
]
