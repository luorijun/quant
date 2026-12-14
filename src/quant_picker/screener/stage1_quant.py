"""Stage 1 — 量化硬筛（全市场 -> Top 200）。

规约：
    hard_exclude: ["ST", "IPO<1yr", "Suspended", "Debt_Ratio>60%", "Goodwill/Equity>30%"]
    scoring_weights: { dividend_yield: 0.3, ROE_3yr: 0.3, FCF: 0.2, PE_percentile: 0.2 }
    threshold_logic: "Dynamic: PE < (Market_Median_PE * 0.8)"

未知数据策略（防守型默认）：
    - 字段整列缺失 -> 跳过该条硬排除规则并告警（数据源不可用，不做假装）
    - 个股字段缺失 -> 不触发排除，但该指标在打分中按 0 分处理（缺数据不占便宜）
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from ..config import spec_get
from ..errors import QuantPickerError

log = logging.getLogger(__name__)


def _pct_rank(series: Any) -> Any:
    """百分位排名（0~1）。NaN 记 0，表示「没有证据不给分」。"""
    import pandas as pd

    if series is None:
        return series
    ranked = series.rank(pct=True, na_option="keep")
    return ranked.fillna(0.0)


def _field_available(df: Any, column: str) -> bool:
    return column in df.columns and df[column].notna().sum() > 0


# ==========================================
# 打分因子注册表
# ==========================================
# 方向：
#   higher_better —— 数值越大越好（百分位排名直接用）
#   lower_better  —— 数值越小越好（百分位排名取反）
# 攻/防两套权重表（scoring_weights_by_regime）只能引用这里登记的因子名，
# 权重本身写在规约里，代码不写死任何具体权重。
FACTOR_DIRECTIONS: Dict[str, str] = {
    "dividend_yield": "higher_better",
    "ROE_3yr": "higher_better",
    "FCF": "higher_better",          # 口径：FCF / 总市值（FCF 收益率）
    "rev_growth": "higher_better",
    "PE_percentile": "lower_better",
    "PB_percentile": "lower_better",
    "low_debt_ratio": "lower_better",
}

# 规约缺失时的兜底权重（防守型基准口径）；规约是唯一真相源，这里只做容错。
DEFAULT_SCORING_WEIGHTS: Dict[str, float] = {
    "dividend_yield": 0.3,
    "ROE_3yr": 0.3,
    "FCF": 0.2,
    "PE_percentile": 0.2,
}


def _column(df: Any, name: str) -> Any:
    """取单列。列名重复时取第一列（避免 df[name] 返回 DataFrame 导致后续判断失效）。"""
    if name not in df.columns:
        return None
    series = df[name]
    if hasattr(series, "columns"):  # 重复列名 → DataFrame
        series = series.iloc[:, 0]
    return series


def _factor_scores(df: Any, factor: str) -> Any:
    """单个因子的 0~1 分（统一「越大越好」）。列不可得时返回 None。"""
    import pandas as pd

    if factor == "FCF":
        fcf = _column(df, "fcf")
        total_mv = _column(df, "total_mv")
        if fcf is None or total_mv is None:
            return None
        if not total_mv.notna().any():
            return None
        raw = fcf / total_mv.replace(0, pd.NA)
        series = _pct_rank(raw)
    elif factor == "PE_percentile":
        pe = _column(df, "pe_ttm")
        if pe is None:
            return None
        series = _pct_rank(pe.where(pe > 0))
    elif factor == "PB_percentile":
        pb = _column(df, "pb")
        if pb is None:
            return None
        series = _pct_rank(pb.where(pb > 0))
    elif factor == "low_debt_ratio":
        debt = _column(df, "debt_ratio")
        if debt is None:
            return None
        series = _pct_rank(debt)
    elif factor == "dividend_yield":
        series = _pct_rank(_column(df, "dividend_yield"))
    elif factor == "ROE_3yr":
        series = _pct_rank(_column(df, "roe_3yr"))
    elif factor == "rev_growth":
        series = _pct_rank(_column(df, "rev_growth"))
    else:
        return None

    if series is None or len(series) == 0 or series.notna().sum() == 0:
        return None
    if FACTOR_DIRECTIONS.get(factor) == "lower_better":
        series = 1.0 - series
    return series.fillna(0.0)


def stage1_quant_filter(
    universe: Any,
    spec: Optional[Dict[str, Any]] = None,
    top_n: Optional[int] = None,
    regime_state: Optional[str] = None,
) -> Tuple[Any, List[str]]:
    """返回 (通过筛选的 DataFrame, 备注列表)。

    DataFrame 需包含 code/name/is_st/list_days/suspended/pe_ttm 等列（见 data/universe.CANONICAL_COLUMNS）。

    ``regime_state`` 非空时用 ``screener_engine.thresholds_by_regime.<state>``
    覆盖基础阈值（方案 F13 的攻/防两套漏斗：进攻态放宽、防守态收紧）。
    """
    import pandas as pd

    from ..config import load_spec

    spec = spec if spec is not None else load_spec()
    notes: List[str] = []
    thresholds = dict(spec_get(spec, "screener_engine.thresholds", {}) or {})
    # 阈值优先级：regime 攻/防覆盖 > 环境变量 > 规约基础值。
    # 攻/防漏斗由**确定性状态**驱动，比静态环境变量更实时，因此 env 只在无 regime 时生效。
    env_pe_ratio = os.environ.get("QUANT_PE_RATIO")
    if env_pe_ratio:
        thresholds["pe_vs_median"] = float(env_pe_ratio)
    if regime_state:
        overlay = spec_get(
            spec, f"screener_engine.thresholds_by_regime.{regime_state}", None
        )
        if overlay:
            thresholds.update(overlay)
    # 打分权重：规约里写在 stage_1_quant_filter.rules.scoring_weights；
    # 读不到时用基准口径兜底（防守型：股息 / ROE / FCF / 低 PE）。
    weights = dict(
        spec_get(spec, "screener_engine.stage_1_quant_filter.rules.scoring_weights", None)
        or DEFAULT_SCORING_WEIGHTS
    )
    if regime_state:
        weight_overlay = spec_get(
            spec, f"screener_engine.scoring_weights_by_regime.{regime_state}", None
        )
        if weight_overlay:
            weights.update(weight_overlay)
            notes.append(f"Stage1 打分权重套用 regime_state={regime_state} 的攻/防权重")
    top_n = int(top_n or thresholds.get("stage1_output", 200))

    if regime_state:
        notes.append(f"Stage1 阈值套用 regime_state={regime_state} 的攻/防覆盖")
    df = universe.copy()
    if df is None or df.empty:
        return df, ["股票池为空"]

    total = len(df)

    # ---------- 动态 PE 阈值 ----------
    # 只在「正 PE」上计算中位数：负 PE = 亏损股，若不剔除会被当成"最便宜"而霸占价值池。
    # 若快照级粗筛已把全市场正 PE 中位数写入 universe.attrs，直接沿用，避免对便宜子集二次算中位数。
    pe_ratio = float(thresholds.get("pe_vs_median", 0.8))
    valid_pe = df["pe_ttm"].where(df["pe_ttm"] > 0) if "pe_ttm" in df.columns else None
    attr_median = getattr(universe, "attrs", {}).get("market_median_pe")
    if attr_median is not None and float(attr_median) > 0 and valid_pe is not None:
        market_median_pe = float(attr_median)
        pe_cut = market_median_pe * pe_ratio
        notes.append(
            f"沿用全市场正 PE 中位数 {market_median_pe:.2f}，PE 阈值 {pe_cut:.2f} (中位数×{pe_ratio})"
        )
    elif valid_pe is not None and valid_pe.notna().any():
        market_median_pe = float(valid_pe.median())
        pe_cut = market_median_pe * pe_ratio
        notes.append(
            f"市场 PE 中位数 {market_median_pe:.2f}（仅统计正 PE），PE 阈值 {pe_cut:.2f} (中位数×{pe_ratio})"
        )
    else:
        raise QuantPickerError("Stage1 缺少有效 PE 数据，无法执行动态 PE 阈值筛选")

    # ---------- 硬排除 ----------
    drop_reasons: Dict[str, List[str]] = {}

    def _mark(mask: Any, reason: str) -> None:
        for code in df.loc[mask, "code"].tolist():
            drop_reasons.setdefault(code, []).append(reason)

    if "is_st" in df.columns:
        _mark(df["is_st"].fillna(False).astype(bool), "ST")

    if not _field_available(df, "list_days"):
        raise QuantPickerError("Stage1 缺少上市天数数据，无法执行上市不足一年硬排除")
    ipo_min = int(thresholds.get("ipo_min_days", 365))
    _mark(df["list_days"].fillna(99999) < ipo_min, f"上市不足{ipo_min}天")

    if "suspended" in df.columns:
        _mark(df["suspended"].fillna(False).astype(bool), "停牌")

    if not _field_available(df, "debt_ratio"):
        raise QuantPickerError("Stage1 缺少资产负债率数据，无法执行负债率硬排除")
    debt_max = float(thresholds.get("debt_ratio_max", 0.60))
    _mark(df["debt_ratio"] > debt_max, f"资产负债率>{debt_max:.0%}")

    if not _field_available(df, "goodwill_to_equity"):
        raise QuantPickerError("Stage1 缺少商誉数据，无法执行商誉硬排除")
    gw_max = float(thresholds.get("goodwill_equity_max", 0.30))
    _mark(df["goodwill_to_equity"] > gw_max, f"商誉/净资产>{gw_max:.0%}")

    # PE 不可得或为负（亏损）= 无法证明其便宜，不进入价值池
    _mark(valid_pe.isna(), "PE 不可得或非正（无法证明便宜）")
    _mark(df["pe_ttm"] > pe_cut, f"PE>{pe_cut:.2f}")

    if drop_reasons:
        drop_mask = df["code"].isin(list(drop_reasons.keys()))
        df = df.loc[~drop_mask].copy()
    notes.append(f"硬排除 {total - len(df)} 只，剩余 {len(df)} 只")

    if df.empty:
        return df, notes

    # ---------- 打分（攻/防两套权重）----------
    df = df.copy()
    # PE 百分位只在正 PE 上计算（亏损股已在上一步排除）
    df["pe_percentile"] = (
        _pct_rank(df["pe_ttm"].where(df["pe_ttm"] > 0)) if "pe_ttm" in df.columns else 0.0
    )

    score = pd.Series(0.0, index=df.index)
    applied = 0.0
    used: List[str] = []
    skipped: List[str] = []
    for factor, raw_weight in (weights or {}).items():
        try:
            weight = float(raw_weight)
        except (TypeError, ValueError):
            notes.append(f"打分权重 {factor} 非法（{raw_weight}），已忽略")
            continue
        if weight <= 0:
            continue
        if factor not in FACTOR_DIRECTIONS:
            notes.append(f"打分权重含未登记因子 {factor}，已忽略")
            continue
        series = _factor_scores(df, factor)
        if series is None:
            skipped.append(factor)
            continue
        score = score + weight * series
        applied += weight
        used.append(f"{factor}×{weight:g}")

    if applied <= 0:
        raise QuantPickerError("Stage1 无任何可用打分因子，无法对股票池排序")
    score = score / applied  # 缺失因子不稀释权重，归一化后仍在 0~1
    notes.append(
        "Stage1 打分因子: " + (", ".join(used) if used else "（无可用因子）")
        + (f"；数据不可得未参与: {', '.join(skipped)}" if skipped else "")
    )

    df["score"] = score
    df = df.sort_values("score", ascending=False).head(top_n).reset_index(drop=True)
    notes.append(f"Stage1 输出 Top {len(df)}")
    return df, notes


__all__ = ["stage1_quant_filter", "FACTOR_DIRECTIONS"]
