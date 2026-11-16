"""确定性对冲选择器（方案 F13 配套）。

硬约束：**对冲比例与工具由规则算出来，LLM 不得修改**，只能解释。

输入：regime_state + 风险预算 + 可选的持仓结构；输出：``HedgePlan``。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from ..config import spec_get
from ..contracts.schemas import HedgePlan, RiskBudget

log = logging.getLogger(__name__)


def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if out != out:
        return default
    return out


def select(
    regime_state: str,
    budget: RiskBudget,
    spec: Optional[Dict[str, Any]] = None,
    market_state: Optional[Dict[str, Any]] = None,
) -> HedgePlan:
    """按 regime 选对冲工具与比例。

    规则（全部来自 config/agent_spec.yaml 的 ``hedge`` 段）：
        1. 目标比例 = min(风险预算里的 hedge_budget, 该 regime 的 max_hedge_ratio)；
        2. 期货贴水低于 ``futures_discount_gate`` → 不用期货（贴水数据不可得时同样不用，
           改成期权/现金，并如实写进 rationale）；
        3. 小盘暴露超过 ``smallcap_exposure_threshold`` → 复合对冲（IF + IM）；
        4. 期权权利金不超过 ``option_premium_budget``。
    """
    spec = spec or {}
    hedge_cfg = spec_get(spec, "hedge", {}) or {}
    allowed: List[str] = list(
        hedge_cfg.get("allowed_instruments") or ["IF", "IC", "IM", "MO_put", "cash"]
    )
    max_by_regime = hedge_cfg.get("max_hedge_ratio_by_regime", {}) or {}
    max_ratio = _f(max_by_regime.get(regime_state), 0.0)
    target = min(_f(budget.hedge_budget), max_ratio)

    discount_gate = _f(hedge_cfg.get("futures_discount_gate"), -0.08)
    premium_budget = _f(hedge_cfg.get("option_premium_budget"), 0.015)
    smallcap_gate = _f(hedge_cfg.get("smallcap_exposure_threshold"), 0.60)

    market_state = market_state or {}
    discount = market_state.get("futures_discount")
    smallcap_exposure = _f(market_state.get("smallcap_exposure"), 0.0)

    notes: List[str] = []
    gate_triggered = False

    # 贴水：拿不到数据时按最保守处理（不用期货）
    if discount is None:
        futures_ok = False
        notes.append("期货贴水数据不可得 → 不使用期货对冲")
    else:
        discount_value = _f(discount)
        futures_ok = discount_value >= discount_gate
        if not futures_ok:
            gate_triggered = True
            notes.append(
                f"期货贴水 {discount_value:.2%} 低于阈值 {discount_gate:.2%} → 不使用期货对冲"
            )

    instruments: List[str] = []
    estimated_cost = 0.0

    if target <= 0:
        instruments = ["cash"]
        rationale = f"{regime_state} 状态下对冲预算为 0，保持现金。"
        return HedgePlan(
            instruments=instruments,
            hedge_ratio=0.0,
            estimated_cost=0.0,
            gate_triggered=gate_triggered,
            rationale=rationale,
        )

    if futures_ok:
        instruments.append("IF")
        if smallcap_exposure > smallcap_gate:
            instruments.append("IM")
            notes.append(
                f"小盘暴露 {smallcap_exposure:.0%} 超过阈值 {smallcap_gate:.0%} → 复合对冲（IF+IM）"
            )
        # 期货对冲成本：贴水（负 carry）按贴水绝对值计入
        estimated_cost = abs(_f(discount)) * target
    else:
        if "MO_put" in allowed:
            instruments.append("MO_put")
            estimated_cost = premium_budget * target
            notes.append(f"期权权利金按预算上限 {premium_budget:.2%} 计入")
        else:
            instruments.append("cash")
            estimated_cost = 0.0

    if not instruments:
        instruments = ["cash"]

    rationale = (
        f"{regime_state}：对冲比例 {target:.0%}（预算 {budget.hedge_budget:.0%}，"
        f"上限 {max_ratio:.0%}），工具 {'+'.join(instruments)}。"
        + ("；".join(notes) if notes else "")
    )
    return HedgePlan(
        instruments=instruments,
        hedge_ratio=round(target, 4),
        estimated_cost=round(estimated_cost, 6),
        gate_triggered=gate_triggered,
        rationale=rationale,
    )


__all__ = ["select"]
