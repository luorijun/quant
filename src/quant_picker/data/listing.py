"""全市场基础信息名录：代码 -> 上市日期 / 行业 / 总股本。

本机东方财富系接口不可达，这里只走「批量名录」通道——一次调用取回全市场，绝不逐股请求：

- 深交所名录 ``ak.stock_info_sz_name_code(symbol="A股列表")``
  上市日期 + 证监会门类行业 + 总股本/流通股本（约 2900 只）
- 上交所名录 ``ak.stock_info_sh_name_code(symbol="主板A股" / "科创板")``
  上市日期（约 2300 只；该名录**没有**行业字段）
- Baostock 行业名录 ``bs.query_stock_industry()``
  证监会行业分类，沪深全覆盖且比门类更细（补上交所行业）
- 巨潮 ``ak.stock_profile_cninfo``：逐股兜底，依赖 py_mini_racer/V8，**非线程安全，必须串行加锁**

行业字段统一存「去掉分类代码前缀」的名称（如 "C15酒、饮料和精制茶制造业" -> "酒、饮料和精制茶制造业"），
与 universe.SW_L1_MAP 的键口径一致。

缓存：进程内 dict + 可选磁盘 pickle（cache 目录，默认 24 小时，可用 QUANT_LISTING_CACHE_HOURS 调整）。
取不到的数据一律留 None，绝不用 0 或占位行业名填充。
"""

from __future__ import annotations

import logging
import os
import pickle
import re
import threading
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)

# 证监会行业分类代码前缀："C15酒、饮料和精制茶制造业" / "J 金融业" / "J66货币金融服务"
_INDUSTRY_PREFIX_RE = re.compile(r"^[A-Za-z]\s*\d*\s*")

_DEFAULT_CACHE_HOURS = 24
# 磁盘缓存版本：字段结构变化时递增，旧缓存直接忽略重建
_LISTING_CACHE_VERSION = 2
_TABLE_LOCK = threading.Lock()
_TABLE: Optional[Dict[str, "ListingInfo"]] = None
_MEMO: Dict[str, "ListingInfo"] = {}


@dataclass(frozen=True)
class ListingInfo:
    """单只股票的基础信息。字段不可得时为 None（不填充占位值）。"""

    code: str
    name: Optional[str] = None
    list_date: Optional[str] = None  # YYYY-MM-DD
    industry: Optional[str] = None  # 证监会行业（已去分类代码前缀）
    total_shares: Optional[float] = None
    float_shares: Optional[float] = None
    board: Optional[str] = None
    source: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "list_date": self.list_date,
            "industry": self.industry,
            "total_shares": self.total_shares,
            "float_shares": self.float_shares,
            "board": self.board,
            "source": self.source,
        }


# ==========================================
# 解析辅助
# ==========================================
def _norm_code(value: Any) -> Optional[str]:
    """把 "sh600519" / "600519.SH" / "600519" 统一成 6 位数字代码。"""
    if value is None:
        return None
    digits = "".join(ch for ch in str(value).strip() if ch.isdigit())
    if len(digits) > 6:
        digits = digits[-6:]
    if len(digits) != 6:
        return None
    return digits


def normalize_industry(value: Any) -> Optional[str]:
    """去掉证监会分类代码前缀；空值返回 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "-", "--"}:
        return None
    text = _INDUSTRY_PREFIX_RE.sub("", text).strip()
    if not text:
        return None
    return text


def normalize_date(value: Any) -> Optional[str]:
    """上市日期统一成 YYYY-MM-DD；无法识别返回 None。"""
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "-", "--"}:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _norm_shares(value: Any) -> Optional[float]:
    """总股本/流通股本：带千分位的字符串或数字。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value == value else None
    text = str(value).strip().replace(",", "").replace("，", "")
    if not text or text.lower() in {"nan", "none", "-", "--"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _call_timeout(default: int = 25) -> int:
    """单次调用超时上限（秒）。QUANT_DATA_TIMEOUT 统一覆盖，未设置时用通道默认值。"""
    try:
        return int(os.environ.get("QUANT_DATA_TIMEOUT", default))
    except (TypeError, ValueError):
        return default


def _bulk_timeout(default: int = 90) -> int:
    """批量名录调用的超时预算（秒）。

    批量名录是一次抓回全市场（Baostock 行业名录实测 15~30 秒），比逐股调用慢，
    因此单独给预算：QUANT_LISTING_TIMEOUT 可覆盖。
    """
    try:
        return int(os.environ.get("QUANT_LISTING_TIMEOUT", default))
    except (TypeError, ValueError):
        return default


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
    return directory / "listing.pkl"


def _cache_hours() -> int:
    try:
        return int(os.environ.get("QUANT_LISTING_CACHE_HOURS", _DEFAULT_CACHE_HOURS))
    except (TypeError, ValueError):
        return _DEFAULT_CACHE_HOURS


def _load_disk_cache(max_age_hours: int) -> Optional[Dict[str, ListingInfo]]:
    path = _cache_path()
    if not path.exists():
        return None
    age_h = (datetime.now().timestamp() - path.stat().st_mtime) / 3600.0
    if age_h > max_age_hours:
        return None
    try:
        with path.open("rb") as fh:
            payload = pickle.load(fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("名录缓存读取失败 %s: %s", path, exc)
        return None
    if not isinstance(payload, dict):
        return None
    version = payload.get("__version__")
    records = payload.get("__records__")
    if version != _LISTING_CACHE_VERSION or not isinstance(records, dict):
        log.info("名录缓存版本不匹配（%s != %s），忽略并重建", version, _LISTING_CACHE_VERSION)
        return None
    return {str(k): v for k, v in records.items() if isinstance(v, ListingInfo)}


def _save_disk_cache(table: Dict[str, ListingInfo]) -> None:
    path = _cache_path()
    try:
        with path.open("wb") as fh:
            pickle.dump({"__version__": _LISTING_CACHE_VERSION, "__records__": table}, fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("名录缓存写入失败 %s: %s", path, exc)


# ==========================================
# 各名录通道
# ==========================================
def _fetch_sz_listing() -> Dict[str, Dict[str, Any]]:
    """深交所 A 股名录：上市日期 + 证监会门类行业 + 总/流通股本。"""
    import akshare as ak  # noqa: PLC0415

    df = ak.stock_info_sz_name_code(symbol="A股列表")
    out: Dict[str, Dict[str, Any]] = {}
    if df is None or df.empty:
        return out
    for row in df.to_dict("records"):
        code = _norm_code(row.get("A股代码"))
        if not code:
            continue
        out[code] = {
            "name": str(row.get("A股简称")).strip() if row.get("A股简称") else None,
            "list_date": normalize_date(row.get("A股上市日期")),
            "industry": normalize_industry(row.get("所属行业")),
            "total_shares": _norm_shares(row.get("A股总股本")),
            "float_shares": _norm_shares(row.get("A股流通股本")),
            "board": str(row.get("板块")).strip() if row.get("板块") else None,
        }
    return out


def _fetch_sh_listing() -> Dict[str, Dict[str, Any]]:
    """上交所名录（主板 + 科创板）：上市日期。该名录无行业字段。"""
    import akshare as ak  # noqa: PLC0415

    out: Dict[str, Dict[str, Any]] = {}
    for symbol in ("主板A股", "科创板"):
        try:
            df = ak.stock_info_sh_name_code(symbol=symbol)
        except Exception as exc:  # noqa: BLE001
            log.warning("上交所名录获取失败(%s): %s", symbol, exc)
            continue
        if df is None or df.empty:
            continue
        for row in df.to_dict("records"):
            code = _norm_code(row.get("证券代码"))
            if not code:
                continue
            out[code] = {
                "name": str(row.get("证券简称")).strip() if row.get("证券简称") else None,
                "list_date": normalize_date(row.get("上市日期")),
                "industry": None,
                "total_shares": None,
                "float_shares": None,
                "board": "科创板" if symbol == "科创板" else "主板",
            }
    return out


def _fetch_baostock_industry() -> Dict[str, str]:
    """Baostock 全市场行业名录：证监会行业分类，沪深全覆盖。"""
    import baostock as bs  # noqa: PLC0415

    out: Dict[str, str] = {}
    try:
        lg = bs.login()
        if lg is not None and getattr(lg, "error_code", "0") != "0":
            log.warning("baostock 登录失败: %s", getattr(lg, "error_msg", ""))
            return out
        rs = bs.query_stock_industry()
        if rs is None or getattr(rs, "error_code", "0") != "0":
            log.warning("baostock 行业名录失败: %s", getattr(rs, "error_msg", ""))
            return out
        while rs.next():
            row = dict(zip(rs.fields, rs.get_row_data()))
            code = _norm_code(row.get("code"))
            industry = normalize_industry(row.get("industry"))
            if code and industry:
                out[code] = industry
    except Exception as exc:  # noqa: BLE001
        log.warning("baostock 行业名录异常: %s", exc)
    finally:
        try:
            bs.logout()
        except Exception:  # noqa: BLE001  # pragma: no cover
            pass
    return out


# ==========================================
# 名录汇总
# ==========================================
def _build_table() -> tuple[Dict[str, ListingInfo], bool]:
    """合并各批量名录，构造全市场名录表。

    返回 (名录表, 是否完整)。完整=上市日期与行业两个来源都尝试成功；
    不完整的名录不写磁盘缓存，避免把「缺行业」的半成品缓存住。
    """
    records: Dict[str, Dict[str, Any]] = {}
    complete = True

    def _merge(rows: Dict[str, Dict[str, Any]], overwrite_industry: bool = False) -> None:
        for code, values in rows.items():
            rec = records.setdefault(code, {})
            for key, value in values.items():
                if value is None:
                    continue
                if key == "industry" and not overwrite_industry and rec.get("industry"):
                    continue
                rec[key] = value

    timeout = _bulk_timeout()
    try:
        sz = _run(_fetch_sz_listing, timeout, "listing:sz")
        _merge(sz)
        log.info("深交所名录 %d 只", len(sz))
    except Exception as exc:  # noqa: BLE001
        complete = False
        log.warning("深交所名录不可得: %s", exc)

    try:
        sh = _run(_fetch_sh_listing, timeout, "listing:sh")
        _merge(sh)
        log.info("上交所名录 %d 只", len(sh))
    except Exception as exc:  # noqa: BLE001
        complete = False
        log.warning("上交所名录不可得: %s", exc)

    # Baostock 行业更细（证监会行业分类），覆盖深交所名录的门类行业
    try:
        industries = _run(_fetch_baostock_industry, _bulk_timeout(), "listing:baostock")
        if industries:
            for code, industry in industries.items():
                rec = records.setdefault(code, {})
                rec["industry"] = industry
                rec.setdefault("source", "baostock")
            log.info("Baostock 行业名录 %d 只", len(industries))
        else:
            complete = False
    except Exception as exc:  # noqa: BLE001
        complete = False
        log.warning("Baostock 行业名录不可得: %s", exc)

    table: Dict[str, ListingInfo] = {}
    for code, rec in records.items():
        sources = []
        if rec.get("list_date"):
            sources.append("sina_listing")
        if rec.get("industry"):
            sources.append("industry")
        table[code] = ListingInfo(
            code=code,
            name=rec.get("name"),
            list_date=rec.get("list_date"),
            industry=rec.get("industry"),
            total_shares=rec.get("total_shares"),
            float_shares=rec.get("float_shares"),
            board=rec.get("board"),
            source="+".join(sorted(set(sources))),
        )
    return table, complete


def load_listing_table(use_cache: bool = True) -> Dict[str, ListingInfo]:
    """全市场名录表（代码 -> ListingInfo）。进程内与磁盘均缓存。"""
    global _TABLE

    if _TABLE is not None:
        return _TABLE

    with _TABLE_LOCK:
        if _TABLE is not None:
            return _TABLE

        if use_cache:
            cached = _load_disk_cache(_cache_hours())
            if cached is not None:
                log.info("名录磁盘缓存命中 %d 只", len(cached))
                _TABLE = cached
                _MEMO.update(cached)
                return _TABLE

        table, complete = _build_table()
        log.info("名录构建完成 %d 只（完整=%s）", len(table), complete)
        # 只缓存完整的名录，避免把「缺行业」的半成品当成可用数据
        if use_cache and table and complete:
            _save_disk_cache(table)
        _TABLE = table
        _MEMO.update(table)
        return _TABLE


def get_listing(code: str) -> Optional[ListingInfo]:
    """按代码取基础信息（上市日期 / 行业 / 总股本）。取不到返回 None。"""
    norm = _norm_code(code)
    if not norm:
        return None
    hit = _MEMO.get(norm)
    if hit is not None:
        return hit
    table = load_listing_table()
    return table.get(norm)


def get_listing_table(use_cache: bool = True) -> Dict[str, ListingInfo]:
    """全市场名录表。"""
    return load_listing_table(use_cache=use_cache)


def get_listing_dict(code: str) -> Optional[Dict[str, Any]]:
    """按代码取基础信息（字典形式）。取不到返回 None。"""
    info = get_listing(code)
    return info.to_dict() if info is not None else None


def clear_cache() -> None:
    """清空进程内缓存（磁盘缓存保留）。"""
    global _TABLE
    with _TABLE_LOCK:
        _TABLE = None
        _MEMO.clear()


__all__ = [
    "ListingInfo",
    "normalize_date",
    "normalize_industry",
    "get_listing",
    "get_listing_dict",
    "get_listing_table",
    "load_listing_table",
    "clear_cache",
]
