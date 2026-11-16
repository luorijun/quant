"""Stage 2 — 宏观过滤（Top 200 -> Top 50）。

规约：
    - IF macro.us10y > 5.0% THEN weight_down(stage_2_tech_stocks) OR weight_up(dividend_stocks)
    - IF macro.gpr_index > 60_percentile THEN exclude(aviation, tourism, high_foreign_debt)
    - MAX_ONE_STOCK_PER_SW_LEVEL_1_INDUSTRY
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from ..config import spec_get
from ..schemas import MacroSnapshot

log = logging.getLogger(__name__)


def stage2_macro_filter(
    candidates: Any,
    macro: Optional[MacroSnapshot],
    spec: Optional[Dict[str, Any]] = None,
    top_n: Optional[int] = None,
    regime_state: Optional[str] = None,
) -> Tuple[Any, List[str]]:
    """返回 (通过筛选的 DataFrame, 备注列表)。

    ``regime_state`` 非空时用 ``screener_engine.thresholds_by_regime.<state>``
    覆盖基础阈值，并启用攻/防倾斜（进攻态抬成长股、防守态抬红利股）。
    """
    from ..config import load_spec

    spec = spec if spec is not None else load_spec()
    notes: List[str] = []
    thresholds = dict(spec_get(spec, "screener_engine.thresholds", {}) or {})
    # 阈值优先级：regime 攻/防覆盖 > 环境变量 > 规约基础值（与 Stage1 一致）。
    env_industry_limit = os.environ.get("QUANT_MAX_PER_INDUSTRY")
    if env_industry_limit:
        thresholds["max_per_industry"] = int(env_industry_limit)
    regime_overrode_industry = False
    if regime_state:
        overlay = spec_get(
            spec, f"screener_engine.thresholds_by_regime.{regime_state}", None
        )
        if overlay:
            thresholds.update(overlay)
            regime_overrode_industry = "max_per_industry" in overlay
    top_n = int(top_n or thresholds.get("stage2_output", 50))

    # 攻/防两套宏观规则（us10y 乘数 / 地缘排除行业），无 regime 时用规约基础值
    rules = dict(spec_get(spec, "screener_engine.stage2_rules", {}) or {})
    if regime_state:
        rule_overlay = spec_get(
            spec, f"screener_engine.stage2_rules_by_regime.{regime_state}", None
        )
        if rule_overlay:
            rules.update(rule_overlay)
            notes.append(f"Stage2 宏观规则套用 regime_state={regime_state} 的攻/防口径")
    tech_multiplier = float(rules.get("us10y_tech_multiplier", 0.85))
    dividend_multiplier = float(rules.get("us10y_dividend_multiplier", 1.15))
    gpr_excluded = list(rules.get("gpr_excluded_industries") or [])
    gpr_foreign_debt = float(rules.get("gpr_foreign_debt_high", thresholds.get("foreign_debt_high", 0.50)))

    if regime_state:
        notes.append(f"Stage2 阈值套用 regime_state={regime_state} 的攻/防覆盖")
    df = candidates.copy()
    if df is None or df.empty:
        return df, ["Stage2 输入为空"]

    df["stage2_score"] = df["score"] if "score" in df.columns else 1.0

    # ---------- 攻/防倾斜（regime 驱动的成长/红利偏好）----------
    growth_boost = float(thresholds.get("growth_boost", 1.0) or 1.0)
    dividend_boost = float(thresholds.get("dividend_boost", 1.0) or 1.0)
    if growth_boost != 1.0 or dividend_boost != 1.0:
        tech_list = list(thresholds.get("tech_industries", []) or [])
        tech_col = "sw_l1" if "sw_l1" in df.columns else "industry"
        is_growth = (
            df[tech_col].isin(tech_list)
            if tech_col in df.columns
            else pd.Series(False, index=df.index)
        )
        is_dividend = (
            df["dividend_yield"] >= df["dividend_yield"].quantile(
                float(thresholds.get("dividend_high_quartile", 0.75))
            )
            if "dividend_yield" in df.columns and df["dividend_yield"].notna().any()
            else pd.Series(False, index=df.index)
        )
        df.loc[is_growth, "stage2_score"] = df.loc[is_growth, "stage2_score"] * growth_boost
        df.loc[is_dividend, "stage2_score"] = df.loc[is_dividend, "stage2_score"] * dividend_boost
        notes.append(
            f"攻/防倾斜：成长 ×{growth_boost:.2f}（{int(is_growth.sum())} 只），"
            f"红利 ×{dividend_boost:.2f}（{int(is_dividend.sum())} 只）"
        )

    # ---------- 规则 1: 美债 10Y ----------
    us10y_high = float(thresholds.get("us10y_high", 0.05))
    if macro and macro.us10y is not None and macro.us10y > us10y_high:
        notes.append(f"US10Y {macro.us10y:.2%} > {us10y_high:.0%}：上调股息股权重、下调科技股权重")
        if "dividend_yield" in df.columns and df["dividend_yield"].notna().any():
            div_cut = df["dividend_yield"].quantile(
                float(thresholds.get("dividend_high_quartile", 0.75))
            )
            high_div = df["dividend_yield"] >= div_cut
        else:
            high_div = pd.Series(False, index=df.index)
            notes.append("股息率数据不可得，跳过高股息加权")

        tech_list = list(thresholds.get("tech_industries", []) or [])
        tech_col = "sw_l1" if "sw_l1" in df.columns else "industry"
        is_tech = df[tech_col].isin(tech_list) if tech_col in df.columns else pd.Series(False, index=df.index)

        df.loc[high_div, "stage2_score"] = df.loc[high_div, "stage2_score"] * dividend_multiplier
        df.loc[is_tech, "stage2_score"] = df.loc[is_tech, "stage2_score"] * tech_multiplier
    elif macro and macro.us10y is not None:
        notes.append(f"US10Y {macro.us10y:.2%} 处于阈值以下，宏观调整不触发")
    else:
        notes.append("US10Y 数据不可得，跳过该项宏观调整")

    # ---------- 规则 2: 地缘政治风险 ----------
    gpr_high = float(thresholds.get("gpr_high_percentile", 60))
    if macro and macro.gpr_percentile is not None and macro.gpr_percentile > gpr_high:
        excluded = gpr_excluded or list(thresholds.get("excluded_gpr_industries", []) or [])
        mask = pd.Series(False, index=df.index)
        for col in ("industry", "sw_l1"):
            if col in df.columns:
                mask = mask | df[col].isin(excluded)
        if "foreign_debt_ratio" in df.columns:
            mask = mask | (df["foreign_debt_ratio"] > gpr_foreign_debt)
        dropped = int(mask.sum())
        df = df.loc[~mask].copy()
        notes.append(
            f"GPR 分位 {macro.gpr_percentile:.0f} > {gpr_high:.0f}：排除行业 {len(excluded)} 类 / "
            f"外债>{gpr_foreign_debt:.0%}，共 {dropped} 只"
        )
    elif macro and macro.gpr_percentile is not None:
        notes.append(f"GPR 分位 {macro.gpr_percentile:.0f} 未超阈值，排除规则不触发")
    else:
        notes.append("GPR 数据不可得，跳过该项排除规则")

    # ---------- 规则 3: 申万一级行业限额 ----------
    industry_col = "sw_l1" if "sw_l1" in df.columns else None
    industry_known = False
    if industry_col:
        known_ratio = float((df[industry_col] != "未知").mean()) if len(df) else 0.0
        industry_known = known_ratio >= 0.5
    explicit_limit = os.environ.get("QUANT_MAX_PER_INDUSTRY")
    max_per_industry = int(thresholds.get("max_per_industry", 1))
    target = int(top_n or thresholds.get("stage2_output", 50))

    # 候选池相对目标偏小时自动放宽行业限额。
    # 仅在「限额来自规约基础值」时自动放宽：regime 明确指定的行业限额是确定性状态决策，
    # 不得被启发式覆盖；环境变量显式设置时同样以用户值为准。
    if (
        industry_col
        and industry_known
        and not explicit_limit
        and not regime_overrode_industry
        and max_per_industry == 1
        and len(df) < target * 0.6
    ):
        max_per_industry = 2
        notes.append(
            f"候选池仅 {len(df)} 只（目标 {target}），行业限额自动放宽为每行业 2 只"
        )

    if industry_col and industry_known and max_per_industry > 0:
        df = df.sort_values("stage2_score", ascending=False)
        df = df.groupby(industry_col, sort=False).head(max_per_industry).reset_index(drop=True)
    elif industry_col:
        # 行业字段缺失时若照常限 1 只，整个名单会被压成 1 只——此时跳过该规则
        notes.append("行业字段缺失（多数为未知），跳过申万一级行业限额（保留重复行业）")
    else:
        notes.append("缺少申万一级行业字段，跳过行业限额（保留重复行业）")

    df = df.head(top_n).reset_index(drop=True)
    notes.append(f"Stage2 输出 Top {len(df)}")
    return df, notes


import pandas as pd  # noqa: E402  (放在函数外，避免循环导入时的初始化顺序问题)

__all__ = ["stage2_macro_filter"]
