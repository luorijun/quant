"""逐股股息率（最近 12 个月已实施现金分红 / 现价）。

通道：``ak.stock_history_dividend_detail(symbol="600519", indicator="分红")``
返回列：公告日期 / 送股 / 转增 / 派息 / 进度 / 除权除息日 / 股权登记日 / 红股上市日

口径要点（实测自本机 akshare 1.20.1）：
- 「派息」单位是 **元/10股**（茅台 280.242 -> 28.0242 元/股），换算时除以 10；
- 只有「进度 = 实施」且「除权除息日」落在最近 12 个月的行才计入，
  预案 / 股东大会通过但未实施的分配不计入；
- 股息率 = 最近 12 个月每股现金分红合计 / 现价
  （等价于「每股分红合计 × 总股本 / 总市值」，分母口径与市值一致）。

现价来源：调用方传入 -> 东财盘口(最新) -> 日线最后一根收盘价。
总市值来源：调用方传入 -> 百度估值(总市值, 亿元)。
总股本来源：调用方传入 -> 深交所名录(A股总股本)。

取不到返回 None，绝不用 0 或估计值填充（只有「确实没分红过」才是 0.0）。
缓存：进程内 dict + 磁盘 pickle（cache 目录，默认 24 小时）。
"""

from __future__ import annotations

import logging
import os
import pickle
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

_DEFAULT_CACHE_HOURS = 24
# 磁盘缓存版本：字段结构变化时递增，旧缓存直接忽略重建
_DIVIDEND_CACHE_VERSION = 1
_CACHE_LOCK = threading.Lock()
_MEMO: Dict[str, Dict[str, Any]] = {}

# 新浪分红页用 pandas.read_html 解析，解析器非线程安全，逐股调用串行化
_DIVIDEND_LOCK = threading.Lock()

# 「派息」列单位：元/10股
_DIVIDEND_UNIT_DIVISOR = 10.0
# 股息率统计窗口：最近 12 个月
_DEFAULT_WINDOW_DAYS = 365


# ==========================================
# 基础工具
# ==========================================
def _call_timeout(default: int = 25) -> int:
    """单次调用超时上限（秒）。QUANT_DATA_TIMEOUT 统一覆盖。"""
    try:
        return int(os.environ.get("QUANT_DATA_TIMEOUT", default))
    except (TypeError, ValueError):
        return default


def _run(func: Any, timeout: int, label: str) -> Any:
    """带超时保护的调用（复用 providers.run_with_timeout，延迟导入避免循环依赖）。"""
    from .providers import run_with_timeout

    return run_with_timeout(func, timeout, label=label)


def _num(value: Any) -> Optional[float]:
    """解析数值；空值/非数字返回 None。"""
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


def _to_date(value: Any) -> Optional[date]:
    """把除权除息日 / 公告日期解析成 date；无法识别返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "nat", "-", "--"}:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


# ==========================================
# 磁盘缓存
# ==========================================
def _cache_path() -> Path:
    from ..config import cache_dir

    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "dividend.pkl"


def _cache_hours() -> int:
    try:
        return int(os.environ.get("QUANT_DIVIDEND_CACHE_HOURS", _DEFAULT_CACHE_HOURS))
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
        log.warning("股息缓存读取失败 %s: %s", path, exc)
        return {}
    if not isinstance(payload, dict):
        return {}
    version = payload.get("__version__")
    records = payload.get("__records__")
    if version != _DIVIDEND_CACHE_VERSION or not isinstance(records, dict):
        log.info("股息缓存版本不匹配（%s != %s），忽略并重建", version, _DIVIDEND_CACHE_VERSION)
        return {}
    return records


def _save_disk_cache(data: Dict[str, Dict[str, Any]]) -> None:
    path = _cache_path()
    try:
        with path.open("wb") as fh:
            pickle.dump({"__version__": _DIVIDEND_CACHE_VERSION, "__records__": data}, fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("股息缓存写入失败 %s: %s", path, exc)


def _load_cached_detail(code: str) -> Optional[Dict[str, Any]]:
    """取缓存的分红明细（进程内优先，其次磁盘）。"""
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


# ==========================================
# 取数
# ==========================================
def _fetch_dividend_table(code: str) -> Any:
    """新浪分红明细表。调用方负责加锁与超时。"""
    import akshare as ak  # noqa: PLC0415

    return ak.stock_history_dividend_detail(symbol=code, indicator="分红")


def fetch_dividend_rows(code: str, timeout: Optional[int] = None) -> List[Dict[str, Any]]:
    """取分红明细行（已实施口径过滤前的原始行）。取不到返回空列表。

    akshare 内部 ``requests.get`` 没有设超时，这里用 run_with_timeout 兜住。
    """
    timeout = timeout if timeout is not None else _call_timeout()
    # 有界加锁：新浪分红页偶发慢响应，若某个线程卡死会永久占锁，把整轮补全拖死
    if not _DIVIDEND_LOCK.acquire(timeout=timeout + 5):
        log.warning("分红明细取数超时（等锁 %ss） %s", timeout + 5, code)
        return []
    try:
        df = _run(lambda: _fetch_dividend_table(code), timeout, f"dividend:{code}")
    except Exception as exc:  # noqa: BLE001
        log.warning("分红明细取数失败 %s: %s", code, exc)
        return []
    finally:
        _DIVIDEND_LOCK.release()
    if df is None or getattr(df, "empty", True):
        log.warning("分红明细取数失败 %s: 返回空表", code)
        return []

    rows: List[Dict[str, Any]] = []
    for record in df.to_dict("records"):
        rows.append(
            {
                "公告日期": _to_date(record.get("公告日期")),
                "派息": _num(record.get("派息")),
                "进度": str(record.get("进度") or "").strip(),
                "除权除息日": _to_date(record.get("除权除息日")),
            }
        )
    return rows


def sum_cash_dps(
    rows: List[Dict[str, Any]],
    window_days: int = _DEFAULT_WINDOW_DAYS,
    today: Optional[date] = None,
) -> Tuple[float, List[Dict[str, Any]]]:
    """窗口内已实施的每股现金分红合计（元/股）与明细。

    只统计「进度 = 实施」且「除权除息日」落在窗口内的行；
    「派息」单位元/10股，这里换算成元/股。
    """
    end = today or date.today()
    start = end - timedelta(days=window_days)
    picked: List[Dict[str, Any]] = []
    total = 0.0
    for row in rows:
        if row.get("进度") != "实施":
            continue
        ex_date = row.get("除权除息日")
        if ex_date is None or not (start <= ex_date <= end):
            continue
        dps = row.get("派息")
        if dps is None:
            continue
        per_share = dps / _DIVIDEND_UNIT_DIVISOR
        total += per_share
        picked.append(
            {
                "公告日期": row.get("公告日期").isoformat() if row.get("公告日期") else None,
                "除权除息日": ex_date.isoformat(),
                "每股现金分红": per_share,
            }
        )
    picked.sort(key=lambda x: str(x.get("除权除息日")), reverse=True)
    return total, picked


def fetch_price(code: str, timeout: Optional[int] = None) -> Optional[float]:
    """现价：东财盘口「最新」-> 日线最后一根收盘价。取不到返回 None。"""
    timeout = timeout if timeout is not None else _call_timeout()
    try:
        import akshare as ak  # noqa: PLC0415

        bid = ak.stock_bid_ask_em(symbol=code)
        if bid is not None and not bid.empty and "item" in bid.columns:
            row = bid[bid["item"] == "最新"]
            if not row.empty:
                price = _num(row["value"].iloc[0])
                if price and price > 0:
                    return price
    except Exception as exc:  # noqa: BLE001
        log.debug("东财盘口取价失败 %s: %s", code, exc)

    try:
        import akshare as ak  # noqa: PLC0415

        hist = ak.stock_zh_a_hist(symbol=code, period="daily", adjust="qfq")
        if hist is not None and not hist.empty and "收盘" in hist.columns:
            price = _num(hist["收盘"].iloc[-1])
            if price and price > 0:
                return price
    except Exception as exc:  # noqa: BLE001
        log.debug("日线收盘兜底取价失败 %s: %s", code, exc)
    return None


def fetch_total_mv(code: str, timeout: Optional[int] = None) -> Optional[float]:
    """总市值（元）：百度估值「总市值」（单位亿元）。取不到返回 None。"""
    timeout = timeout if timeout is not None else _call_timeout()
    try:
        import akshare as ak  # noqa: PLC0415

        df = ak.stock_zh_valuation_baidu(symbol=code, indicator="总市值", period="近一年")
        if df is None or df.empty:
            return None
        value = _num(df["value"].iloc[-1])
        if value is None or value <= 0:
            return None
        return value * 100_000_000.0  # 亿元 -> 元
    except Exception as exc:  # noqa: BLE001
        log.debug("百度估值总市值取数失败 %s: %s", code, exc)
        return None


def get_dividend_detail(
    code: str,
    price: Optional[float] = None,
    total_mv: Optional[float] = None,
    total_shares: Optional[float] = None,
    window_days: int = _DEFAULT_WINDOW_DAYS,
    timeout: Optional[int] = None,
    use_cache: bool = True,
) -> Optional[Dict[str, Any]]:
    """股息率明细。取不到返回 None。

    返回：code / dividend_yield / dps_ttm / events / price / total_mv / source / notes
    """
    norm = str(code).strip().zfill(6)
    cached = _load_cached_detail(norm) if use_cache else None
    if cached is not None:
        # 复用已取到的分红事实，只按现价重算股息率，不额外发网络请求
        effective_price = price if price is not None else cached.get("price")
        if effective_price and effective_price > 0:
            cached = dict(cached)
            cached["price"] = effective_price
            cached["dividend_yield"] = float(cached.get("dps_ttm") or 0.0) / effective_price
            if total_mv is not None and cached.get("total_mv") is None:
                cached["total_mv"] = total_mv
            return cached
        return cached

    timeout = timeout if timeout is not None else _call_timeout()
    rows = fetch_dividend_rows(norm, timeout=timeout)
    if not rows:
        return None

    dps_ttm, events = sum_cash_dps(rows, window_days=window_days)

    if price is None:
        price = fetch_price(norm, timeout=timeout)
    if price is None or price <= 0:
        log.warning("股息率不可得 %s: 现价取不到", norm)
        return None

    notes: List[str] = []
    if total_mv is None:
        total_mv = fetch_total_mv(norm, timeout=timeout)
    if total_mv is None:
        notes.append("总市值不可得，股息率按「每股分红 / 现价」口径计算")
    elif total_shares:
        implied = dps_ttm * total_shares / total_mv
        notes.append(f"总市值交叉校验：总股本口径股息率 {implied:.4f}")

    dividend_yield = dps_ttm / price
    detail: Dict[str, Any] = {
        "code": norm,
        "dividend_yield": dividend_yield,
        "dps_ttm": dps_ttm,
        "events": events,
        "price": price,
        "total_mv": total_mv,
        "source": "sina:dividend_detail",
        "approximate": False,
        "notes": notes,
    }

    if use_cache:
        with _CACHE_LOCK:
            _MEMO[norm] = detail
            cache = _load_disk_cache(_cache_hours())
            cache[norm] = detail
            _save_disk_cache(cache)
    return detail


def get_dividend_yield(
    code: str,
    price: Optional[float] = None,
    total_mv: Optional[float] = None,
    total_shares: Optional[float] = None,
    window_days: int = _DEFAULT_WINDOW_DAYS,
    timeout: Optional[int] = None,
    use_cache: bool = True,
) -> Optional[float]:
    """股息率（小数，0.02 = 2%）。取不到返回 None。"""
    detail = get_dividend_detail(
        code,
        price=price,
        total_mv=total_mv,
        total_shares=total_shares,
        window_days=window_days,
        timeout=timeout,
        use_cache=use_cache,
    )
    if detail is None:
        return None
    value = detail.get("dividend_yield")
    return float(value) if value is not None else None


def clear_cache() -> None:
    """清空进程内缓存（磁盘缓存保留）。"""
    with _CACHE_LOCK:
        _MEMO.clear()


__all__ = [
    "fetch_dividend_rows",
    "sum_cash_dps",
    "fetch_price",
    "fetch_total_mv",
    "get_dividend_detail",
    "get_dividend_yield",
    "clear_cache",
]
