"""公开宏观源：GPR 地缘政治风险指数 / 欧元区长端利差 / DOUGHCON 哨兵代理。

1) GPR（Caldara & Iacoviello 官方月度导出）
   源：``https://matteoiacoviello.com/gpr_files/data_gpr_export.xls``
   解析：``pandas.read_excel`` -> 列 month / GPR / GPRT / GPRA / GPRH / GPRHT ...
   分位：GPR 列在全部历史中的百分位（0~100），供规约 ``gpr_high_percentile: 60`` 判定
   缓存：cache 目录 ``macro_gpr.pkl``（默认 24 小时），避免每次都下 xls

2) 欧元区长端利差
   源：ECB Data API 的 IRS 数据集「Long-term interest rate for convergence purposes」
       series key = ``IRS.M.<国家>.L.L40.CI.0000.EUR.N.Z``
       DE / FR / IT 分别是德国 / 法国 / 意大利的 10Y 国债收益率（%，月频）
   输出 ``eu_spread_bp`` = (FR - DE) × 100（bp），即 OAT-Bund 利差
   FR 取不到时回落到 IT - DE（BTP-Bund 代理），notes 明确标注代理口径
   缓存：cache 目录 ``macro_ecb.pkl``（默认 24 小时）

3) DOUGHCON 哨兵（极端事件早期预警）
   无公开源，用 GPR 跳升做**可解释代理**：
       ``pizzint_level``  = GPR 本月水平
       ``pizzint_jumped`` = (GPR 本月 - 前 3 月均值) / 前 3 月均值 > 0.15
   代理口径必须在 notes 里标明。

取不到一律返回 None，由上层记 missing 并跳过相关规则，绝不编造数值。
"""

from __future__ import annotations

import csv
import io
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
_MACRO_CACHE_VERSION = 1
_CACHE_LOCK = threading.Lock()

# GPR 官方导出文件
_GPR_URL = "https://matteoiacoviello.com/gpr_files/data_gpr_export.xls"
_GPR_TIMEOUT = 60
# ECB Data API 基础地址与数据集
_ECB_BASE = "https://data-api.ecb.europa.eu/service/data"
_ECB_TIMEOUT = 30
# ECB 长端利率（convergence purposes）series key 模板：国别 + 10Y 欧元
_ECB_LONG_RATE_KEY = "IRS/M.{country}.L.L40.CI.0000.EUR.N.Z"
# DOUGHCON 代理：GPR 相对前 3 月均值的跳升阈值
_PIZZINT_JUMP_THRESHOLD = 0.15
_PIZZINT_LOOKBACK = 3


# ==========================================
# 基础工具
# ==========================================
def _cache_hours(default: int = _DEFAULT_CACHE_HOURS) -> int:
    try:
        return int(os.environ.get("QUANT_MACRO_CACHE_HOURS", default))
    except (TypeError, ValueError):
        return default


def _cache_path(name: str) -> Path:
    from ..config import cache_dir

    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / name


def _load_disk_cache(name: str, max_age_hours: int) -> Optional[Dict[str, Any]]:
    path = _cache_path(name)
    if not path.exists():
        return None
    age_h = (datetime.now().timestamp() - path.stat().st_mtime) / 3600.0
    if age_h > max_age_hours:
        return None
    try:
        with path.open("rb") as fh:
            payload = pickle.load(fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("宏观缓存读取失败 %s: %s", path, exc)
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("__version__") != _MACRO_CACHE_VERSION:
        log.info("宏观缓存 %s 版本不匹配，忽略并重建", name)
        return None
    return payload


def _save_disk_cache(name: str, payload: Dict[str, Any]) -> None:
    path = _cache_path(name)
    try:
        with path.open("wb") as fh:
            pickle.dump({"__version__": _MACRO_CACHE_VERSION, **payload}, fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("宏观缓存写入失败 %s: %s", path, exc)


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
# GPR
# ==========================================
def _download_gpr(timeout: int) -> Optional[Any]:
    import requests  # noqa: PLC0415

    resp = requests.get(
        _GPR_URL,
        timeout=timeout,
        headers={"User-Agent": "Mozilla/5.0 (quant-picker)"},
    )
    resp.raise_for_status()
    return resp.content


def fetch_gpr_series(use_cache: bool = True) -> Optional[Any]:
    """GPR 月度序列 DataFrame（含 month / GPR 列）。取不到返回 None。"""
    cache_name = "macro_gpr.pkl"
    if use_cache:
        cached = _load_disk_cache(cache_name, _cache_hours())
        if cached is not None and cached.get("series") is not None:
            return cached["series"]

    try:
        import pandas as pd  # noqa: PLC0415

        raw = _download_gpr(_GPR_TIMEOUT)
        df = pd.read_excel(io.BytesIO(raw))
    except Exception as exc:  # noqa: BLE001
        log.warning("GPR 数据下载/解析失败: %s", exc)
        return None

    if df is None or df.empty or "GPR" not in df.columns:
        log.warning("GPR 数据解析失败: 缺少 GPR 列")
        return None
    df = df.copy()
    if "month" in df.columns:
        df["month"] = pd.to_datetime(df["month"], errors="coerce")
        df = df.dropna(subset=["month"]).sort_values("month").reset_index(drop=True)

    if use_cache:
        _save_disk_cache(cache_name, {"series": df})
    log.info("GPR 序列已取回：%d 行，末月 %s", len(df), df["month"].iloc[-1].date() if len(df) else "-")
    return df


def get_gpr_snapshot(use_cache: bool = True) -> Optional[Dict[str, Any]]:
    """GPR 快照：水平值 / 历史分位 / 跳升代理。取不到返回 None。"""
    df = fetch_gpr_series(use_cache=use_cache)
    if df is None or df.empty:
        return None

    series = df["GPR"].dropna()
    if series.empty:
        return None
    level = float(series.iloc[-1])
    percentile = float(series.rank(pct=True).iloc[-1] * 100.0)
    month = None
    if "month" in df.columns:
        month = str(df["month"].iloc[-1].date())

    jumped: Optional[bool] = None
    jump_ratio: Optional[float] = None
    if len(series) > _PIZZINT_LOOKBACK:
        base = float(series.iloc[-(1 + _PIZZINT_LOOKBACK) : -1].mean())
        if base > 0:
            jump_ratio = (level - base) / base
            jumped = bool(jump_ratio > _PIZZINT_JUMP_THRESHOLD)

    return {
        "index": level,
        "percentile": percentile,
        "month": month,
        "samples": int(len(series)),
        "jumped": jumped,
        "jump_ratio": jump_ratio,
        "source": "caldara_iacoviello",
        "approximate": False,
    }


def get_gpr_percentile(use_cache: bool = True) -> Optional[float]:
    """GPR 历史分位（0~100）。取不到返回 None。"""
    snapshot = get_gpr_snapshot(use_cache=use_cache)
    if snapshot is None:
        return None
    value = snapshot.get("percentile")
    return float(value) if value is not None else None


def get_gpr_index(use_cache: bool = True) -> Optional[float]:
    """GPR 水平值。取不到返回 None。"""
    snapshot = get_gpr_snapshot(use_cache=use_cache)
    if snapshot is None:
        return None
    value = snapshot.get("index")
    return float(value) if value is not None else None


# ==========================================
# ECB 欧元区长端利差
# ==========================================
def _ecb_request(url: str, timeout: int) -> Optional[float]:
    import requests  # noqa: PLC0415

    resp = requests.get(
        url,
        timeout=timeout,
        headers={"User-Agent": "Mozilla/5.0 (quant-picker)"},
    )
    if resp.status_code != 200:
        log.warning("ECB 接口不可得 %s -> HTTP %s", url, resp.status_code)
        return None
    text = resp.text
    lines = [ln for ln in text.splitlines() if ln.strip()]
    start = next((i for i, ln in enumerate(lines) if ln.startswith("KEY,")), None)
    if start is None:
        log.warning("ECB 响应格式异常：缺少表头")
        return None
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])))
    for row in reader:
        value = _num(row.get("OBS_VALUE"))
        if value is not None:
            return value
    return None


def fetch_ecb_long_rate(country: str, timeout: int = _ECB_TIMEOUT) -> Optional[float]:
    """ECB 长端利率（convergence purposes，10Y 国债收益率，%）。取不到返回 None。"""
    key = _ECB_LONG_RATE_KEY.format(country=country)
    url = f"{_ECB_BASE}/{key}?format=csvdata&lastNObservations=1"
    return _ecb_request(url, timeout)


def get_eu_spread_detail(use_cache: bool = True) -> Optional[Dict[str, Any]]:
    """欧元区长端利差明细。取不到返回 None。

    主口径：法国 10Y - 德国 10Y（OAT-Bund）
    回退口径：意大利 10Y - 德国 10Y（BTP-Bund 代理，notes 标注）
    """
    cache_name = "macro_ecb.pkl"
    if use_cache:
        cached = _load_disk_cache(cache_name, _cache_hours())
        if cached is not None and cached.get("eu_spread") is not None:
            return cached["eu_spread"]

    notes: List[str] = []
    de = fetch_ecb_long_rate("DE")
    if de is None:
        log.warning("欧元区利差不可得：德国 10Y 缺失")
        return None

    fr = fetch_ecb_long_rate("FR")
    source_country = "FR"
    label = "OAT-Bund（法国10Y - 德国10Y）"
    if fr is None:
        it = fetch_ecb_long_rate("IT")
        if it is None:
            log.warning("欧元区利差不可得：法国与意大利 10Y 均缺失")
            return None
        spread = (it - de) * 100.0
        source_country = "IT"
        label = "BTP-Bund（意大利10Y - 德国10Y）"
        notes.append("法国 10Y 取不到，改用意大利 10Y 作为欧元区尾部风险代理（BTP-Bund）")
    else:
        spread = (fr - de) * 100.0

    detail: Dict[str, Any] = {
        "spread_bp": spread,
        "de_10y": de,
        "fr_10y": fr,
        "reference_country": source_country,
        "label": label,
        "source": "ecb:irs_convergence_10y",
        "approximate": source_country != "FR",
        "notes": notes,
    }
    if use_cache:
        _save_disk_cache(cache_name, {"eu_spread": detail})
    return detail


def get_eu_spread_bp(use_cache: bool = True) -> Optional[float]:
    """欧元区长端利差（bp）。取不到返回 None。"""
    detail = get_eu_spread_detail(use_cache=use_cache)
    if detail is None:
        return None
    value = detail.get("spread_bp")
    return float(value) if value is not None else None


# ==========================================
# DOUGHCON 哨兵（代理口径）
# ==========================================
def get_pizzint(use_cache: bool = True) -> Optional[Dict[str, Any]]:
    """DOUGHCON 哨兵代理（GPR 跳升）。取不到返回 None。

    ``level``  = GPR 本月水平
    ``jumped`` = (GPR 本月 - 前 3 月均值) / 前 3 月均值 > 0.15
    """
    snapshot = get_gpr_snapshot(use_cache=use_cache)
    if snapshot is None:
        return None

    level = snapshot.get("index")
    if level is None:
        return None
    jumped = snapshot.get("jumped")
    jump_ratio = snapshot.get("jump_ratio")

    notes: List[str] = [
        "DOUGHCON 无公开数据源，此处为代理口径：level=GPR 本月水平，"
        f"jumped=(GPR 本月 - 前 {_PIZZINT_LOOKBACK} 月均值)/前 {_PIZZINT_LOOKBACK} 月均值 "
        f"> {_PIZZINT_JUMP_THRESHOLD}"
    ]
    if jump_ratio is not None:
        notes.append(f"本月相对前 {_PIZZINT_LOOKBACK} 月均值的变动 {jump_ratio * 100:.1f}%")

    return {
        "level": level,
        "jumped": jumped,
        "jump_ratio": jump_ratio,
        "source": "proxy:gpr_jump",
        "approximate": True,
        "notes": notes,
    }


__all__ = [
    "fetch_gpr_series",
    "get_gpr_snapshot",
    "get_gpr_percentile",
    "get_gpr_index",
    "fetch_ecb_long_rate",
    "get_eu_spread_detail",
    "get_eu_spread_bp",
    "get_pizzint",
]
