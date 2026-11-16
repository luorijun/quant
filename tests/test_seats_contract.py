"""F14 · 席位契约测试（离线，不联网、不依赖 LLM 凭据）。

覆盖攻/防双包结构：
* 七个在编席位全部可解析、状态覆盖完整：
  进攻包 = serenity / leopold / livermore
  防守包 = buffett / munger / graham
  共享席 = chanlun（两包都在场，持一票否决权）
* 契约硬约束（long 必须带 invalidation + stop_loss；风险预算必须和为 1）；
* 状态契约（方向白名单、置信上限、证据类别）；
* 包权重语义：包权重为 0 的状态，该包只能 watch / avoid。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.analysis import seats as seat_loader  # noqa: E402
from quant_picker.analysis.delphi import (  # noqa: E402
    FACTS_WHITELIST,
    STAGE_METRIC_PRIORITY,
)
from quant_picker.contracts.schemas import (  # noqa: E402
    RiskBudget,
    SeatOutput,
)

OFFENSIVE_SEATS = {"serenity", "leopold", "livermore"}
DEFENSIVE_SEATS = {"buffett", "munger", "graham"}
SHARED_SEATS = {"chanlun"}
ACTIVE_SEATS = OFFENSIVE_SEATS | DEFENSIVE_SEATS | SHARED_SEATS
REGIMES = {"OFFENSIVE", "CAUTIOUS_OFFENSIVE", "CAUTIOUS_DEFENSIVE", "DEFENSIVE"}
STATES = ("OFFENSIVE", "CAUTIOUS_OFFENSIVE", "CAUTIOUS_DEFENSIVE", "DEFENSIVE")
SEATS_DIR = ROOT / "config" / "seats"


def _seat_out(**overrides) -> SeatOutput:
    payload = {
        "seat_id": "chanlun",
        "pack": "shared",
        "score": 0.8,
        "confidence": 0.9,
        "direction": "long",
        "stop_loss": 10.0,
        "target": 15.0,
        "horizon": "weeks",
        "invalidation": "跌破关键点 12.0",
        "evidence_list": [
            "[结构] 价格在中枢上沿之上",
            "[买点] 三买候选成立",
            "[证伪] 跌破 12.0 失效",
        ],
    }
    payload.update(overrides)
    return SeatOutput(**payload)


# ==========================================
# 席位文件
# ==========================================
def test_all_seats_parse():
    seats = seat_loader.load_all()
    assert set(seats) == ACTIVE_SEATS


def test_all_seats_cover_all_regimes():
    for seat in seat_loader.load_all().values():
        assert set(seat.regime_constraints) == REGIMES


def test_pack_assignment_is_three_packs():
    """攻/防双包 + 共享席：防守三席**在编**，不再是「退席」。"""
    by_pack = seat_loader.seats_by_pack()
    assert set(by_pack["offensive"]) == OFFENSIVE_SEATS
    assert set(by_pack["defensive"]) == DEFENSIVE_SEATS
    assert set(by_pack["shared"]) == SHARED_SEATS


def test_every_seat_has_four_state_contracts():
    for seat in seat_loader.load_all().values():
        for state in REGIMES:
            assert seat.regime_constraints[state]["allow_direction"]


def test_chanlun_has_veto_power():
    assert seat_loader.get("chanlun").meta.get("veto_power") is True


# ==========================================
# 包权重语义：包权重越高 → 该包能给的置信上限越高
# ==========================================
def test_offensive_pack_caps_descend_with_state():
    """进攻包：全攻时权限最高，全守时降到最低（且只能 watch/avoid）。"""
    for sid in OFFENSIVE_SEATS:
        seat = seat_loader.get(sid)
        caps = [float(seat.regime_constraints[s]["confidence_cap"]) for s in STATES]
        assert caps == sorted(caps, reverse=True), caps
        assert caps[0] == 1.0
        # 全守态进攻包权重为 0 → 只能保守
        assert seat.regime_constraints["DEFENSIVE"]["allow_direction"] == ["watch", "avoid"]


def test_defensive_pack_caps_ascend_with_state():
    """防守包：全守时权限最高，全攻时降到最低（且只能 watch/avoid）。"""
    for sid in DEFENSIVE_SEATS:
        seat = seat_loader.get(sid)
        caps = [float(seat.regime_constraints[s]["confidence_cap"]) for s in STATES]
        assert caps == sorted(caps), caps
        assert caps[-1] == 1.0
        assert seat.regime_constraints["OFFENSIVE"]["allow_direction"] == ["watch", "avoid"]


def test_shared_seat_present_in_every_state():
    """缠论是共享席：四态都在场，全守态唯一只能 watch/avoid。"""
    seat = seat_loader.get("chanlun")
    caps = [float(seat.regime_constraints[s]["confidence_cap"]) for s in STATES]
    assert caps == sorted(caps, reverse=True), caps
    assert seat.regime_constraints["DEFENSIVE"]["allow_direction"] == ["watch", "avoid"]
    for state in ("OFFENSIVE", "CAUTIOUS_OFFENSIVE", "CAUTIOUS_DEFENSIVE"):
        assert "long" in seat.regime_constraints[state]["allow_direction"]


def test_defensive_pack_can_go_long_in_defensive_states():
    """防守态下价值三席可以给 long（这是防守包存在的意义）。"""
    for sid in DEFENSIVE_SEATS:
        seat = seat_loader.get(sid)
        for state in ("CAUTIOUS_DEFENSIVE", "DEFENSIVE"):
            assert "long" in seat.regime_constraints[state]["allow_direction"]


# ==========================================
# 契约硬约束
# ==========================================
def test_seat_output_rejects_empty_invalidation():
    with pytest.raises(ValidationError):
        _seat_out(invalidation="")


def test_seat_output_requires_stop_loss_for_long():
    with pytest.raises(ValidationError):
        _seat_out(stop_loss=None)


def test_seat_output_rejects_non_positive_price():
    with pytest.raises(ValidationError):
        _seat_out(stop_loss=0)


def test_risk_budget_must_sum_to_one():
    with pytest.raises(ValidationError):
        RiskBudget(equity_risk=0.5, bond_cash_risk=0.3, hedge_budget=0.3)


def test_risk_budget_accepts_valid_split():
    budget = RiskBudget(equity_risk=0.65, bond_cash_risk=0.25, hedge_budget=0.10)
    assert abs(budget.equity_risk + budget.bond_cash_risk + budget.hedge_budget - 1.0) < 1e-9


# ==========================================
# 状态契约
# ==========================================
def test_validate_rejects_disallowed_direction():
    """全守态下缠论只能 watch/avoid → 给 long 必须被拒。"""
    seat = seat_loader.get("chanlun")
    out = _seat_out(direction="long", confidence=0.9)
    with pytest.raises(ValueError):
        seat.validate(out, "DEFENSIVE")


def test_validate_caps_confidence():
    seat = seat_loader.get("chanlun")
    out = _seat_out(direction="watch", stop_loss=None)
    capped = seat.validate(out, "CAUTIOUS_OFFENSIVE")
    assert capped.confidence <= 0.8


def test_validate_requires_evidence_category():
    seat = seat_loader.get("chanlun")
    out = _seat_out(direction="watch", evidence_list=["没有类别前缀的证据"], stop_loss=None)
    with pytest.raises(ValueError):
        seat.validate(out, "OFFENSIVE")


def test_validate_rejects_seat_id_mismatch():
    seat = seat_loader.get("chanlun")
    out = _seat_out(seat_id="serenity")
    with pytest.raises(ValueError):
        seat.validate(out, "OFFENSIVE")


def test_validate_rejects_pack_mismatch():
    seat = seat_loader.get("chanlun")
    out = _seat_out(pack="defensive")
    with pytest.raises(ValueError):
        seat.validate(out, "OFFENSIVE")


def test_defensive_seat_requires_its_evidence_categories():
    """防守三席的证据类别必须齐（基本面/风险/估值/证伪）。"""
    seat = seat_loader.get("buffett")
    out = _seat_out(
        seat_id="buffett",
        pack="defensive",
        direction="watch",
        stop_loss=None,
        evidence_list=["[基本面] ROE 稳定"],
    )
    with pytest.raises(ValueError):
        seat.validate(out, "DEFENSIVE")


# ==========================================
# 附录 A：阶段指标必须真实存在
# ==========================================
def test_stage_metric_priority_is_subset_of_facts_whitelist():
    for stage, metrics in STAGE_METRIC_PRIORITY.items():
        for metric in metrics:
            assert metric in FACTS_WHITELIST, f"stage={stage} 的 {metric} 不在事实白名单内"


def test_no_hallucinated_metric_names():
    banned = {
        "capex_to_rev",
        "roic",
        "cash_runway",
        "nrr",
        "order_coverage",
        "supply_demand",
        "agent_evidence",
        "outcome_based_rev",
        "payout_ratio",
    }
    for metrics in STAGE_METRIC_PRIORITY.values():
        assert not (set(metrics) & banned), set(metrics) & banned
