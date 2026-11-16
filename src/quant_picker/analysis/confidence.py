"""数据完整度评估与置信度折减。

用户的核心质疑：数据缺一块，结论的置信度就该打折，而不是照旧给一个漂亮的分数。
这里的做法是把"结论依赖的关键字段"列成清单，按权重算完整度，
再把折减系数乘进最终置信度，并把折算过程原样写进报告，让置信度可复核。

权重来源：
- Stage1 打分因子权重（股息率 0.3 / ROE 0.3 / FCF 0.2 / PE 分位 0.2）
- 关键规则输入（硬排除、行业限额、Stage3 剔除）按影响面折算
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

# 关键字段：key -> (中文名, 权重, 分组)
# 权重合计 1.5，完整度按权重归一
FIELD_SPECS: Dict[str, Tuple[str, float, str]] = {
    "roe_3yr": ("3年ROE", 0.30, "Stage1 打分因子"),
    "pe_ttm": ("PE(TTM)", 0.20, "Stage1 打分因子"),
    "dividend_yield": ("股息率", 0.30, "Stage1 打分因子"),
    "fcf": ("自由现金流FCF", 0.20, "Stage1 打分因子"),
    "debt_ratio": ("资产负债率", 0.15, "Stage1 硬排除"),
    "goodwill_to_equity": ("商誉/净资产", 0.10, "Stage1 硬排除"),
    "list_date": ("上市时间", 0.05, "Stage1 硬排除"),
    "industry": ("行业分类", 0.05, "Stage2 行业限额"),
    "main_outflow_5d_ratio": ("主力资金流", 0.05, "Stage3 剔除"),
    "garch_vol_forecast": ("GARCH波动率", 0.05, "Stage3 剔除"),
    # 产业阶段判定输入（规则引擎 Stage1/2/3）：拿不到时阶段判定只能兜底，结论要打折
    "revenue": ("营业总收入", 0.05, "Stage4 阶段判定"),
    "rev_growth": ("营收增速", 0.05, "Stage4 阶段判定"),
    "capex": ("资本开支", 0.03, "Stage4 阶段判定"),
    "backlog_months": ("在手订单覆盖", 0.02, "Stage4 阶段判定"),
    "headcount_growth": ("人员增速", 0.02, "Stage4 阶段判定"),
}

# 宏观校准指标：缺失时该校准被跳过，买卖区间偏乐观，给一个温和的折减
MACRO_SPECS: Dict[str, Tuple[str, float]] = {
    "us10y": ("US10Y", 0.4),
    "gpr_percentile": ("GPR地缘风险", 0.25),
    "eu_spread_bp": ("欧元区利差", 0.2),
    "pizzint_jumped": ("DOUGHCON哨兵", 0.15),
}

# 代理口径字段（值来自替代口径而非实测）：在 config/agent_spec.yaml 的
# data_provenance.proxy_fields 里登记，这里读取并按半权重计入
PROXY_HALF_WEIGHT = 0.5

# 字段别名：规约字段取不到时用代理字段顶上（例如「人员增速」用「人工成本同比」）
FIELD_ALIASES: Dict[str, str] = {
    "headcount_growth": "labor_cost_growth",
    "subscription_rev_growth": "prepaid_growth",
    "outcome_based_rev": "cash_conversion",
}


def _is_present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, float) and value != value:  # NaN
        return False
    text = str(value).strip()
    return text not in {"", "nan", "NaN", "None", "<NA>", "NaT"}


def assess_data_quality(
    metrics: Optional[Dict[str, Any]],
    macro_missing: Optional[List[str]] = None,
    proxy_fields: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """评估一份报告的数据完整度。

    返回：完整度、缺失/降级清单、各组扣分明细、宏观覆盖率。
    """
    metrics = metrics or {}
    macro_missing = list(macro_missing or [])
    proxy_fields = proxy_fields or {}

    total_weight = sum(weight for _, weight, _ in FIELD_SPECS.values())
    missing: List[Dict[str, Any]] = []
    degraded: List[Dict[str, Any]] = []
    groups: Dict[str, Dict[str, float]] = {}

    for key, (name, weight, group) in FIELD_SPECS.items():
        value = metrics.get(key)
        alias_key = FIELD_ALIASES.get(key)
        if not _is_present(value) and alias_key:
            # 主口径没有就用代理口径顶上（代理字段本身在 proxy_fields 里，按半权重计）
            value = metrics.get(alias_key)
        bucket = groups.setdefault(group, {"total": 0.0, "earned": 0.0})
        bucket["total"] += weight
        if not _is_present(value):
            missing.append({"key": key, "name": name, "weight": weight, "group": group})
            continue
        if key in proxy_fields or (alias_key and alias_key in proxy_fields):
            bucket["earned"] += weight * PROXY_HALF_WEIGHT
            degraded.append(
                {
                    "key": key,
                    "name": name,
                    "weight": weight,
                    "group": group,
                    "note": proxy_fields.get(key)
                    or proxy_fields.get(alias_key or "")
                    or "替代口径",
                }
            )
        else:
            bucket["earned"] += weight

    completeness = (
        sum(bucket["earned"] for bucket in groups.values()) / total_weight
        if total_weight
        else 1.0
    )

    macro_total = sum(weight for _, weight in MACRO_SPECS.values())
    # 缺失清单里的键可能与 MACRO_SPECS 不完全一致（例如缺失的是 pizzint_level，
    # 评估用的是 pizzint_jumped），做一层等价映射
    missing_alias = {"pizzint_level": "pizzint_jumped"}
    missing_keys = {missing_alias.get(key, key) for key in macro_missing}
    macro_earned = macro_total - sum(
        MACRO_SPECS.get(key, (key, 0.0))[1] for key in missing_keys if key in MACRO_SPECS
    )
    macro_coverage = macro_earned / macro_total if macro_total else 1.0

    return {
        "completeness": round(completeness, 4),
        "macro_coverage": round(macro_coverage, 4),
        "missing": missing,
        "degraded": degraded,
        "groups": {
            name: {
                "earned": round(bucket["earned"], 4),
                "total": round(bucket["total"], 4),
                "ratio": round(bucket["earned"] / bucket["total"], 4) if bucket["total"] else 1.0,
            }
            for name, bucket in groups.items()
        },
        "macro_missing": macro_missing,
    }


def confidence_factor(quality: Dict[str, Any]) -> float:
    """置信度折减系数。

    - 数据完整度直接作为主折减（缺一半关键字段，置信度就减一半）
    - 宏观校准缺失再按覆盖率做最多 10% 的温和折减
    - 下限 0.25，避免完全无数据的报告被当作"零置信度"而失去参考价值
    """
    completeness = float(quality.get("completeness", 1.0))
    macro_coverage = float(quality.get("macro_coverage", 1.0))
    factor = completeness * (1.0 - 0.10 * (1.0 - macro_coverage))
    return round(max(0.25, min(1.0, factor)), 4)


def apply_confidence(
    base_confidence: float,
    quality: Dict[str, Any],
) -> Tuple[float, float]:
    """返回 (折减后置信度, 折减系数)。"""
    factor = confidence_factor(quality)
    return round(max(0.0, min(1.0, base_confidence * factor)), 4), factor


__all__ = [
    "FIELD_SPECS",
    "MACRO_SPECS",
    "assess_data_quality",
    "confidence_factor",
    "apply_confidence",
]
