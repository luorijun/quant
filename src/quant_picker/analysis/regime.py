"""MODULE 3+: 市场状态（regime）检测器 —— 确定性计算，LLM 不得覆盖。

三票投票（ERP + 趋势 + 波动率）→ 四状态（OFFENSIVE / CAUTIOUS_OFFENSIVE /
CAUTIOUS_DEFENSIVE / DEFENSIVE），外加否决升级与滞回。

硬约束（与 contracts/schemas.py 一致）：
    * 本模块输出 ``RegimeResult``，任何 LLM 判断都不能改写它；
    * 数据缺��时**不出票**（不猜、不用默认值顶替），并在 ``missing`` 里登记。

数据通道（2026-11-11 本机实测，详见 config/regime.yaml 头部注释）：
    * 指数日线：ak.stock_zh_index_daily("sh000906") —— 中证800，2005 年起；
    * 指数 PE：ak.stock_index_pe_lg("中证800") —— 月度，含「滚动市盈率」= PE_TTM；
    * 中债 10Y：ak.bond_china_yield() —— 单次跨度必须 < 1 年，需按年分段拼接。
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from ..config import PROJECT_ROOT, REGIME_CONFIG_PATH, cache_dir
from ..contracts.schemas import RegimeResult, RegimeSignal

log = logging.getLogger(__name__)


# ==========================================
# 配置
# ==========================================
def load_regime_config(path: Optional[Path] = None) -> Dict[str, Any]:
    """读取 config/regime.yaml（regime 阈值的唯一真相源）。"""
    target = Path(path) if path else REGIME_CONFIG_PATH
    if not target.exists():
        raise FileNotFoundError(f"regime 配置不存在: {target}")
    with target.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


# ==========================================
# 数据层（带磁盘缓存）
# ==========================================
def _cache_path(name: str) -> Path:
    directory = cache_dir() / "regime"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{name}.pkl"


def _cached_frame(name: str, fetch, ttl_hours: float):
    """磁盘缓存的 DataFrame 取用：命中且未过期直接返回，否则重取。"""
    import pandas as pd  # noqa: PLC0415

    path = _cache_path(name)
    if path.exists():
        age_hours = (time.time() - path.stat().st_mtime) / 3600.0
        if age_hours <= ttl_hours:
            try:
                import pickle  # noqa: PLC0415

                with path.open("rb") as fh:
                    frame = pickle.load(fh)
                if frame is not None and not frame.empty:
                    log.info(
                        "regime 缓存命中: %s（%.1f 小时前写入，TTL %.0fh）",
                        name,
                        age_hours,
                        ttl_hours,
                    )
                    return frame
                log.warning("regime 缓存内容为空，重新取数: %s", name)
            except Exception as exc:  # noqa: BLE001
                log.warning("regime 缓存读取失败 %s: %s", name, exc)
        else:
            log.info(
                "regime 缓存已过期（%.1f 小时 > TTL %.0fh），重新取数: %s",
                age_hours,
                ttl_hours,
                name,
            )
    frame = fetch()
    if frame is None or getattr(frame, "empty", True):
        return None
    try:
        from ..data._cache import atomic_pickle_dump  # noqa: PLC0415

        atomic_pickle_dump(path, frame)
        log.info("regime 缓存已写入: %s", path)
    except Exception as exc:  # noqa: BLE001
        log.warning("regime 缓存写入失败 %s: %s", name, exc)
    return frame


def _sina_index_symbol(symbol: str) -> str:
    """把中证代码规范成新浪日线接口的写法。

    ``000906.SH`` -> ``sh000906``；``399001.SZ`` -> ``sz399001``；
    已经带前缀的（``sh000906``）原样返回。
    """
    text = str(symbol).strip().lower()
    if text.startswith(("sh", "sz")) and "." not in text:
        return text
    if "." in text:
        code, _, market = text.partition(".")
        market = market.strip()
        if market in {"sh", "ss"}:
            return f"sh{code}"
        if market in {"sz"}:
            return f"sz{code}"
        if market in {"bj"}:
            return f"bj{code}"
    return text


def _fetch_index_daily(symbol: str):
    """中证指数日线（新浪源，ak.stock_zh_index_daily）。"""
    import akshare as ak  # noqa: PLC0415

    df = ak.stock_zh_index_daily(symbol=_sina_index_symbol(symbol))
    if df is None or df.empty:
        return None
    df = df[["date", "close"]].copy()
    df["date"] = df["date"].astype(str)
    df["close"] = df["close"].astype(float)
    return df.sort_values("date").reset_index(drop=True)


def _fetch_index_pe(index_name: str):
    """指数 PE 历史（乐咕乐股，月度）。"""
    import akshare as ak  # noqa: PLC0415

    df = ak.stock_index_pe_lg(symbol=index_name)
    if df is None or df.empty:
        return None
    df = df[["日期", "滚动市盈率"]].copy()
    df["日期"] = df["日期"].astype(str)
    df["滚动市盈率"] = pd_numeric(df["滚动市盈率"])
    return df.sort_values("日期").reset_index(drop=True)


def pd_numeric(series):
    """安全转数值（无法转的置 NaN）。"""
    import pandas as pd  # noqa: PLC0415

    return pd.to_numeric(series, errors="coerce")


def _fetch_cn_bond(start: str, end: str, chunk_months: int = 12):
    """中债国债收益率曲线 10 年期，按 chunk_months 个月分段拼接。

    官方接口单次跨度必须 < 1 年，超出区间会**静默返回空表**（已实测），
    因此必须分段拉取再拼接。
    """
    import akshare as ak  # noqa: PLC0415
    import pandas as pd  # noqa: PLC0415

    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    frames: List[Any] = []
    cursor = start_ts
    while cursor <= end_ts:
        stop = cursor + pd.DateOffset(months=chunk_months) - pd.Timedelta(days=1)
        if stop > end_ts:
            stop = end_ts
        try:
            part = ak.bond_china_yield(
                start_date=cursor.strftime("%Y%m%d"),
                end_date=stop.strftime("%Y%m%d"),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("中债收益率拉取失败 %s..%s: %s", cursor.date(), stop.date(), exc)
            part = None
        if part is not None and not part.empty:
            frames.append(part)
        cursor = stop + pd.Timedelta(days=1)
    if not frames:
        return None
    raw = pd.concat(frames, ignore_index=True)
    raw["日期"] = raw["日期"].astype(str)
    raw["10年"] = pd_numeric(raw["10年"])
    curve = raw[raw["曲线名称"] == "中债国债收益率曲线"]
    if curve.empty:
        return None
    curve = curve[["日期", "10年"]].dropna()
    return curve.sort_values("日期").drop_duplicates("日期").reset_index(drop=True)


def _clamp01(value: float) -> float:
    """把强度夹到 0~1（0 = 极防守，1 = 极进攻）。"""
    return max(0.0, min(1.0, float(value)))


# ==========================================
# 检测器
# ==========================================
@dataclass
class RegimeSnapshot:
    """一次检测的完整结果（含内部诊断，不进 pydantic 契约）。"""

    result: RegimeResult
    signals: Dict[str, float] = field(default_factory=dict)
    missing: List[str] = field(default_factory=list)
    index_1d_return: Optional[float] = None
    raw_state: Optional[str] = None
    # 滞回状态机 + 逐日时间线（供前端画状态切换点）
    history: Dict[str, Any] = field(default_factory=dict)


class RegimeDetector:
    """确定性 regime 检测器。"""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[Path] = None,
    ) -> None:
        self.config = config if config is not None else load_regime_config(config_path)
        data_cfg = self.config.get("data", {}) or {}
        self.ttl_hours = float(data_cfg.get("cache_ttl_hours", 12))
        self._frames: Dict[str, Any] = {}

    # -- 数据 ---------------------------------------------------------
    def _index(self, symbol: str) -> Optional[Any]:
        if symbol not in self._frames:
            self._frames[symbol] = _cached_frame(
                f"index_{symbol}", lambda: _fetch_index_daily(symbol), self.ttl_hours
            )
        return self._frames[symbol]

    def _pe(self, index_name: str) -> Optional[Any]:
        key = f"pe_{index_name}"
        if key not in self._frames:
            self._frames[key] = _cached_frame(
                key, lambda: _fetch_index_pe(index_name), self.ttl_hours
            )
        return self._frames[key]

    def _bond(self) -> Optional[Any]:
        if "bond" not in self._frames:
            bond_cfg = (self.config.get("data", {}) or {}).get("bond", {}) or {}
            start = bond_cfg.get("history_start", "2015-01-01")
            chunk = int(bond_cfg.get("fetch_chunk_months", 12))
            end = time.strftime("%Y-%m-%d")
            self._frames["bond"] = _cached_frame(
                "bond_cn10y", lambda: _fetch_cn_bond(start, end, chunk), self.ttl_hours
            )
        return self._frames["bond"]

    # -- 单票 ---------------------------------------------------------
    def _erp_vote(self) -> Tuple[Optional[RegimeSignal], Optional[float], List[str]]:
        """ERP 票：1/PE_TTM − 中债10Y 的滚动 z-score。"""
        import pandas as pd  # noqa: PLC0415

        cfg = (self.config.get("signals", {}) or {}).get("erp", {}) or {}
        missing: List[str] = []
        pe = self._pe(cfg.get("index_name_cn", "中证800"))
        bond = self._bond()
        if pe is None:
            missing.append("erp:index_pe")
        if bond is None:
            missing.append("erp:cn10y")
        if missing:
            return None, None, missing

        pe_s = pe.copy()
        pe_s["日期"] = pe_s["日期"].astype(str)
        pe_s = pe_s.dropna(subset=["滚动市盈率"])
        # 月度化：同月取最后一个观测（乐咕序列含月末 + 当日两个点）
        pe_s["ym"] = pe_s["日期"].str.slice(0, 7)
        pe_s = pe_s.groupby("ym", as_index=False).tail(1)

        bond_s = bond.copy()
        bond_s["ym"] = bond_s["日期"].str.slice(0, 7)
        bond_s = bond_s.groupby("ym", as_index=False).tail(1)

        merged = pe_s.merge(bond_s[["ym", "10年"]], on="ym", how="inner")
        if merged.empty:
            return None, None, ["erp:no_overlap"]

        merged = merged.sort_values("日期").reset_index(drop=True)
        merged["erp"] = 1.0 / merged["滚动市盈率"] - merged["10年"] / 100.0
        series = merged["erp"].astype(float)

        window = int(cfg.get("window", 120))
        min_samples = int(cfg.get("min_samples", 60))
        if len(series) < min_samples:
            return None, None, [f"erp:insufficient({len(series)}<{min_samples})"]

        tail = series.tail(window)
        mean = float(tail.mean())
        std = float(tail.std(ddof=1))
        if not math.isfinite(std) or std <= 0:
            return None, None, ["erp:zero_std"]
        z = (float(series.iloc[-1]) - mean) / std

        offense_at = float(cfg.get("offense_threshold", 1.0))
        defense_at = float(cfg.get("defense_threshold", -1.0))
        if z >= offense_at:
            direction = "offense"
        elif z <= defense_at:
            direction = "defense"
        else:
            direction = "neutral"
        span = offense_at - defense_at
        strength = _clamp01((z - defense_at) / span) if span else 0.5
        signal = RegimeSignal(
            signal_type="erp",
            value=round(z, 6),
            direction=direction,
            strength=round(strength, 4),
            thresholds={"defense": defense_at, "offense": offense_at},
            unit="z",
        )
        return signal, z, []

    def _trend_vote(self) -> Tuple[Optional[RegimeSignal], Optional[float], List[str]]:
        """趋势票：指数收盘价 vs 快慢均线结构。"""
        import pandas as pd  # noqa: PLC0415

        cfg = (self.config.get("signals", {}) or {}).get("trend", {}) or {}
        df = self._index(cfg.get("index", "000906.SH"))
        if df is None or df.empty:
            return None, None, ["trend:index_daily"]

        fast = int(cfg.get("fast_ma", 100))
        slow = int(cfg.get("slow_ma", 200))
        min_bars = int(cfg.get("min_bars", 260))
        if len(df) < max(min_bars, slow + 2):
            return None, None, [f"trend:insufficient({len(df)})"]

        close = df["close"].astype(float)
        ma_fast = close.rolling(fast).mean()
        ma_slow = close.rolling(slow).mean()
        last_close = float(close.iloc[-1])
        last_fast = float(ma_fast.iloc[-1])
        last_slow = float(ma_slow.iloc[-1])
        prev_fast = float(ma_fast.iloc[-2]) if len(ma_fast) > 1 else last_fast
        rising = last_fast > prev_fast

        if last_close > last_slow and rising:
            direction = "offense"
        elif last_close < last_slow and not rising:
            direction = "defense"
        else:
            direction = "neutral"
        value = (last_close - last_slow) / last_slow if last_slow else 0.0
        # 强度带宽（引擎自设）：偏离慢均线 ±band 记满档。
        band = float(cfg.get("offense_band", 0.05))
        strength = _clamp01(0.5 + (value / (2.0 * band)) if band else 0.5)
        signal = RegimeSignal(
            signal_type="trend",
            value=round(value, 6),
            direction=direction,
            strength=round(strength, 4),
            thresholds={"band": band},
            unit="relative_to_slow_ma",
        )
        return signal, value, []

    def _vol_vote(self) -> Tuple[Optional[RegimeSignal], Optional[float], List[str]]:
        """波动率票：短周期已实现波动率 vs 长周期。"""
        cfg = (self.config.get("signals", {}) or {}).get("vol", {}) or {}
        df = self._index(cfg.get("index", "000906.SH"))
        if df is None or df.empty:
            return None, None, ["vol:index_daily"]

        short = int(cfg.get("short", 20))
        long = int(cfg.get("long", 60))
        annualize = float(cfg.get("annualize", 252))
        if len(df) < long + 5:
            return None, None, [f"vol:insufficient({len(df)})"]

        close = df["close"].astype(float)
        returns = close.pct_change()
        rv_short = returns.rolling(short).std(ddof=1) * math.sqrt(annualize)
        rv_long = returns.rolling(long).std(ddof=1) * math.sqrt(annualize)
        s_val = float(rv_short.iloc[-1])
        l_val = float(rv_long.iloc[-1])
        if not math.isfinite(s_val) or not math.isfinite(l_val) or l_val <= 0:
            return None, None, ["vol:nan"]

        rising_at = float(cfg.get("rising_threshold", 0.10))
        falling_at = float(cfg.get("falling_threshold", 0.10))
        ratio = s_val / l_val if l_val else None
        if s_val > l_val * (1.0 + rising_at):
            direction = "defense"
        elif s_val < l_val * (1.0 - falling_at):
            direction = "offense"
        else:
            direction = "neutral"
        # 强度：波动收敛（ratio 低）= 进攻，波动抬升（ratio 高）= 防守
        hi = 1.0 + rising_at
        lo = 1.0 - falling_at
        span = hi - lo
        strength = _clamp01((hi - ratio) / span) if (span and ratio is not None) else 0.5
        signal = RegimeSignal(
            signal_type="vol",
            # value 用**比值**（短/长），与阈值同口径，便于面板直接对照
            value=round(ratio, 6) if ratio is not None else 0.0,
            direction=direction,
            strength=round(strength, 4),
            thresholds={"defense": round(hi, 4), "offense": round(lo, 4)},
            unit="ratio_short_over_long",
        )
        return signal, ratio, []

    def _index_1d_return(self) -> Optional[float]:
        trend_cfg = (self.config.get("signals", {}) or {}).get("trend", {}) or {}
        df = self._index(trend_cfg.get("index", "000906.SH"))
        if df is None or len(df) < 2:
            return None
        prev = float(df["close"].iloc[-2])
        if prev <= 0:
            return None
        return float(df["close"].iloc[-1]) / prev - 1.0

    # -- 投票 ---------------------------------------------------------
    def _raw_state(
        self,
        votes: List[RegimeSignal],
        index_1d_return: Optional[float],
    ) -> Tuple[str, bool]:
        """净票差 → 四状态；否决升级直接判全守。"""
        offense_n = sum(1 for v in votes if v.direction == "offense")
        defense_n = sum(1 for v in votes if v.direction == "defense")
        net = offense_n - defense_n

        voting = self.config.get("voting", {}) or {}
        mapping = voting.get("score_mapping", {}) or {}
        thresholds = [
            (int(mapping.get("OFFENSIVE", 2)), "OFFENSIVE"),
            (int(mapping.get("CAUTIOUS_OFFENSIVE", 1)), "CAUTIOUS_OFFENSIVE"),
            (int(mapping.get("CAUTIOUS_DEFENSIVE", -1)), "CAUTIOUS_DEFENSIVE"),
            (int(mapping.get("DEFENSIVE", -2)), "DEFENSIVE"),
        ]
        state = "CAUTIOUS_DEFENSIVE"
        for threshold, name in thresholds:
            if net >= threshold:
                state = name
                break

        veto = False
        veto_cfg = (voting.get("veto_condition", {}) or {}) if voting.get("veto_upgrade") else {}
        if veto_cfg:
            vol_defense = any(
                v.signal_type == "vol" and v.direction == "defense" for v in votes
            )
            limit = veto_cfg.get("index_1d_return_lt")
            limit = float(limit) if limit is not None else None
            if (
                vol_defense
                and limit is not None
                and index_1d_return is not None
                and index_1d_return < limit
            ):
                state = "DEFENSIVE"
                veto = True
        return state, veto

    # -- 滞回 ---------------------------------------------------------
    def _history_path(self) -> Path:
        out_cfg = self.config.get("output", {}) or {}
        raw = out_cfg.get("history_path", "output/regime/_history.json")
        path = Path(raw)
        return path if path.is_absolute() else PROJECT_ROOT / path

    def _read_history(self) -> Dict[str, Any]:
        """读滞回状态机 + 逐日时间线（读不到就返回空，不猜）。"""
        path = self._history_path()
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # noqa: BLE001
            log.warning("regime 滞回历史读取失败: %s", exc)
            return {}

    def _archived_states(self) -> Dict[str, Dict[str, Any]]:
        """扫描 ``output/regime/{date}.json`` 里已归档的真实状态记录。

        只用**真实跑过的结果**，不做任何模拟或外推；读不到就返回空。
        """
        out_cfg = self.config.get("output", {}) or {}
        raw = str(out_cfg.get("path", "output/regime/{date}.json"))
        if "{date}" not in raw:
            return {}
        # 取 {date} 之前的部分作为目录（直接 replace 会把 ".json" 留在目录名后面）
        directory = Path(raw.split("{date}")[0])
        if not directory.is_absolute():
            directory = PROJECT_ROOT / directory
        if not directory.exists():
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        for path in sorted(directory.glob("*.json")):
            if path.name.startswith("_"):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            date = str(data.get("date") or path.stem)
            if not data.get("state"):
                continue
            out[date] = {
                "date": date,
                "state": data["state"],
                "raw_state": data.get("raw_state"),
                "veto": bool(data.get("veto_triggered")),
            }
        return out

    def _apply_hysteresis(
        self, raw_state: str, veto: bool, today: str
    ) -> Tuple[str, bool]:
        """状态滞回：连续 hysteresis_days 日给出同一候选状态才确认切换。

        否决升级（急跌）不受滞回限制，直接确认。
        """
        days = int((self.config.get("voting", {}) or {}).get("hysteresis_days", 2))
        path = self._history_path()
        history: Dict[str, Any] = {}
        if path.exists():
            try:
                history = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                log.warning("regime 滞回历史读取失败: %s", exc)
                history = {}

        confirmed = history.get("state")
        pending_state = history.get("pending_state")
        pending_count = int(history.get("pending_count", 0) or 0)

        if confirmed is None:
            new_state, pending = raw_state, False
        elif veto or raw_state == confirmed:
            new_state, pending = raw_state, False
        elif pending_state == raw_state:
            pending_count += 1
            if pending_count >= days:
                new_state, pending = raw_state, False
            else:
                new_state, pending = confirmed, True
        else:
            pending_state, pending_count = raw_state, 1
            new_state = confirmed if pending_count < days else raw_state
            pending = pending_count < days

        if new_state != confirmed:
            pending_state, pending_count = None, 0
        elif pending_state == new_state:
            pending_state, pending_count = None, 0

        # 逐日状态时间线（给前端画「状态切换点」用）
        # 来源：① 已归档的真实结果 output/regime/{date}.json  ② 滞回历史里的 daily
        # 同一天只保留最后一条；只写真实跑过的状态，不做模拟外推。
        merged: Dict[str, Dict[str, Any]] = self._archived_states()
        for row in (history.get("daily") or []):
            if isinstance(row, dict) and row.get("date"):
                merged[str(row["date"])] = row
        keep = int((self.config.get("output", {}) or {}).get("history_keep_days", 180))
        daily = [merged[k] for k in sorted(merged)][-keep:]

        history.update(
            {
                "state": new_state,
                "pending_state": pending_state,
                "pending_count": pending_count,
                "last_date": today,
                "daily": daily,
            }
        )
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("regime 滞回历史写入失败: %s", exc)
        return new_state, pending

    # -- 对外 ---------------------------------------------------------
    def compute(self, date: Optional[str] = None, persist: bool = True) -> RegimeSnapshot:
        """执行一次完整检测，返回 ``RegimeSnapshot``。"""
        today = date or time.strftime("%Y-%m-%d")
        missing: List[str] = []
        votes: List[RegimeSignal] = []
        diagnostics: Dict[str, float] = {}

        for name, fn in (
            ("erp", self._erp_vote),
            ("trend", self._trend_vote),
            ("vol", self._vol_vote),
        ):
            signal, value, miss = fn()
            missing.extend(miss)
            if signal is not None:
                votes.append(signal)
                if value is not None:
                    diagnostics[name] = float(value)

        index_1d_return = self._index_1d_return()
        raw_state, veto = self._raw_state(votes, index_1d_return)
        state, pending = self._apply_hysteresis(raw_state, veto, today)
        history = self._read_history()

        result = RegimeResult(
            date=today,
            state=state,  # type: ignore[arg-type]
            votes=votes,
            veto_triggered=veto,
            hysteresis_pending=pending,
        )
        snapshot = RegimeSnapshot(
            result=result,
            signals=diagnostics,
            missing=missing,
            index_1d_return=index_1d_return,
            raw_state=raw_state,
            history=history,
        )
        if persist:
            self._persist(snapshot)
        return snapshot

    def _persist(self, snapshot: RegimeSnapshot) -> None:
        out_cfg = self.config.get("output", {}) or {}
        raw = str(out_cfg.get("path", "output/regime/{date}.json"))
        path = Path(raw.replace("{date}", snapshot.result.date))
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        payload = {
            "date": snapshot.result.date,
            "state": snapshot.result.state,
            "raw_state": snapshot.raw_state,
            "veto_triggered": snapshot.result.veto_triggered,
            "hysteresis_pending": snapshot.result.hysteresis_pending,
            "votes": [v.model_dump(mode="json") for v in snapshot.result.votes],
            "diagnostics": snapshot.signals,
            "index_1d_return": snapshot.index_1d_return,
            "missing": snapshot.missing,
            "computed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("regime 结果写入失败 %s: %s", path, exc)


# ==========================================
# 便捷入口
# ==========================================
def detect_regime(
    config: Optional[Dict[str, Any]] = None,
    config_path: Optional[Path] = None,
    date: Optional[str] = None,
    persist: bool = True,
) -> RegimeSnapshot:
    """一次性检测（带进程内缓存，避免同一次运行里重复拉数据）。"""
    return RegimeDetector(config=config, config_path=config_path).compute(
        date=date, persist=persist
    )


def current_state(
    config: Optional[Dict[str, Any]] = None,
    config_path: Optional[Path] = None,
) -> str:
    """只要状态字符串（失败时回退到最保守的 DEFENSIVE，不猜进攻）。"""
    try:
        snapshot = detect_regime(config=config, config_path=config_path)
        return snapshot.result.state
    except Exception as exc:  # noqa: BLE001
        log.warning("regime 检测失败，回退 DEFENSIVE: %s", exc)
        return "DEFENSIVE"


__all__ = [
    "RegimeDetector",
    "RegimeSnapshot",
    "load_regime_config",
    "detect_regime",
    "current_state",
]
