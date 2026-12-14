"""MODULE 4: 宏观校准引擎（POST-VOTING）。

铁律（不可违反）：
1. 校准只允许调整区间（buy/sell/stop_loss）与置信度，
   **不得改变 final_judgment 的方向**——代码层面显式校验。
2. 总乘数不得低于 max_drawdown_limit（0.85）。
3. 边界校验：若 buy_high < buy_low，用德尔菲中位数区间重算。
4. 指标不可用时跳过该条并写入 macro_warnings，不做假设性调整。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..config import load_spec, spec_get
from ..schemas import FinalReportSchema, MacroSnapshot, Zone

log = logging.getLogger(__name__)


@dataclass
class CalibrationOutcome:
    """校准结果与调整明细。"""

    report: FinalReportSchema
    applied: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    multipliers: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "report": self.report.model_dump(mode="json"),
            "applied": self.applied,
            "skipped": self.skipped,
            "multipliers": self.multipliers,
        }


def _clamp_multiplier(cumulative: float, limit: float) -> float:
    """总乘数不得低于 limit（0.85）。"""
    return max(limit, cumulative)


def calibrate(
    report: FinalReportSchema,
    macro: Optional[MacroSnapshot],
    spec: Optional[Dict[str, Any]] = None,
    base_zones: Optional[Tuple[Optional[Zone], Optional[Zone], Optional[float]]] = None,
) -> CalibrationOutcome:
    """对单只股票的报告执行宏观校准。

    base_zones: (buy_zone, sell_zone, stop_loss) 的校准前原始值，
                用于边界校验失败时回退重算。默认使用 report 现有值。
    """
    spec = spec if spec is not None else load_spec()
    limit = float(spec_get(spec, "macro_calibration.conflict_resolution.max_drawdown_limit", 0.85))
    indicators = spec_get(spec, "macro_calibration.indicators", {}) or {}

    out = report.model_copy(deep=True)
    base_judgment = report.final_judgment
    applied: List[str] = []
    skipped: List[str] = []
    multipliers: Dict[str, float] = {}

    orig_buy, orig_sell, orig_stop = base_zones or (report.buy_zone, report.sell_zone, report.stop_loss)

    buy_mult = 1.0
    stop_mult = 1.0
    conf_mult = 1.0

    # ---------- US10Y ----------
    us_rule = indicators.get("us_treasury", {}) or {}
    action = us_rule.get("action", {}) or {}
    cond_us10y = float(spec_get(spec, "screener_engine.thresholds.us10y_high", 0.05))
    if macro and macro.us10y is not None:
        if macro.us10y > cond_us10y and out.stage_id == 2:
            buy_mult *= float(action.get("buy_zone_multiplier", 0.95))
            stop_mult *= float(action.get("stop_loss_multiplier", 0.95))
            applied.append(f"US10Y折现率压制（{macro.us10y:.2%}）")
        else:
            skipped.append(f"US10Y 条件未满足（{macro.us10y:.2%}, stage_id={out.stage_id}）")
    else:
        skipped.append("US10Y 数据不可用，跳过折现率调整")

    # ---------- 欧元区利差（已前移至 Delphi 合意路由层直接乘到防守派权重） ----------
    if macro and macro.eu_spread_bp is not None:
        if macro.eu_spread_bp > 150:
            applied.append(
                f"欧元区尾部风险预警（法德利差 {macro.eu_spread_bp:.0f}bp）：已于德尔菲合意阶段上调防守派席位权重"
            )
        else:
            skipped.append(f"法德利差 {macro.eu_spread_bp:.0f}bp 未超阈值")
    else:
        skipped.append("法德利差数据不可用，跳过")

    # ---------- 地缘风险 GPR ----------
    gpr_rule = indicators.get("geopolitical_gpr", {}) or {}
    gpr_action = gpr_rule.get("action", {}) or {}
    gpr_high = float(spec_get(spec, "screener_engine.thresholds.gpr_high_percentile", 60))
    if macro and macro.gpr_percentile is not None:
        if macro.gpr_percentile > gpr_high:
            stop_mult *= float(gpr_action.get("stop_loss_multiplier", 0.90))
            buy_mult *= float(gpr_action.get("buy_high_multiplier", 0.95))
            applied.append(f"地缘风险风控收紧（GPR 分位 {macro.gpr_percentile:.0f}）")
        else:
            skipped.append(f"GPR 分位 {macro.gpr_percentile:.0f} 未超阈值")
    else:
        skipped.append("GPR 数据不可用，跳过地缘风控调整")

    # ---------- 应用到报告 ----------
    if buy_mult != 1.0 and orig_buy is not None:
        buy_mult = _clamp_multiplier(buy_mult, limit)
        out.buy_zone = Zone(
            low=round(orig_buy.low * buy_mult, 4),
            high=round(orig_buy.high * buy_mult, 4),
        )
        multipliers["buy_zone"] = buy_mult
    if stop_mult != 1.0 and orig_stop is not None:
        stop_mult = _clamp_multiplier(stop_mult, limit)
        out.stop_loss = round(orig_stop * stop_mult, 4)
        multipliers["stop_loss"] = stop_mult
    if conf_mult != 1.0:
        out.final_confidence = round(max(0.0, min(1.0, out.final_confidence * conf_mult)), 4)
        multipliers["confidence"] = conf_mult

    # ---------- 边界校验 ----------
    if out.buy_zone is not None and out.buy_zone.high < out.buy_zone.low:
        log.warning("buy 区间越界，回退到德尔菲中位数区间")
        out.buy_zone = orig_buy
        out.macro_warnings.append("买入区间越界，已回退至德尔菲原始区间")
        applied.append("边界校验：重算买入区间")
    if out.sell_zone is not None and out.sell_zone.high < out.sell_zone.low:
        out.sell_zone = orig_sell
        out.macro_warnings.append("卖出区间越界，已回退至德尔菲原始区间")

    # ---------- 铁律校验：方向不可变 ----------
    if out.final_judgment != base_judgment:
        out.final_judgment = base_judgment
        log.error("宏观校准试图改变 final_judgment 方向，已强制回滚")
        out.macro_warnings.append("宏观校准未改变估值方向（铁律）")

    out.macro_warnings.extend(applied)
    out.macro_warnings.extend(f"未触发：{item}" for item in skipped)
    return CalibrationOutcome(report=out, applied=applied, skipped=skipped, multipliers=multipliers)


__all__ = ["calibrate", "CalibrationOutcome"]
