"""F15 · 攻/防双包路由与问卷式投票机制测试（离线，纯函数）。

覆盖：
* 四个 regime 下**攻/防包权重**的映射（全攻/全守单包生效，两个谨慎态两包都跑）；
* 包成员固定：进攻包 = serenity/leopold/livermore，防守包 = buffett/munger/graham，
  共享席 = chanlun；
* 包权重为 0 的包不参与投票；
* 攻/防两套量化漏斗（thresholds_by_regime 覆盖 Stage1/2/3 的阈值）；
* 问卷式统计：中位数 / 均值 / 标准差 / IQR / CV；
* 共识度分级：强 CV<0.15 / 中 0.15≤CV<0.25 / 弱 ≥0.25；
* 弱共识自动进第 2 轮，回注材料必须**匿名**（不透露席主）；
* 三维加权（一致性 0.5 / 价格收敛度 0.3 / 轮次稳定度 0.2）；
* 分歧保留（±2σ 极端观点不被抹平）；
* 否决：缠论结构否决 + 多席强否决 → 强制 watch。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.analysis import seat_vote  # noqa: E402
from quant_picker.config import load_spec  # noqa: E402
from quant_picker.contracts.schemas import (  # noqa: E402
    PriceZone,
    SeatOpinion,
)

STATES = ("OFFENSIVE", "CAUTIOUS_OFFENSIVE", "CAUTIOUS_DEFENSIVE", "DEFENSIVE")
OFFENSIVE_SEATS = {"serenity", "leopold", "livermore"}
DEFENSIVE_SEATS = {"buffett", "munger", "graham"}
SHARED_SEATS = {"chanlun"}
SEATS = OFFENSIVE_SEATS | DEFENSIVE_SEATS | SHARED_SEATS

# 每个状态下的（进攻包权重, 防守包权重）
EXPECTED_PACK_WEIGHTS = {
    "OFFENSIVE": (1.0, 0.0),
    "CAUTIOUS_OFFENSIVE": (0.7, 0.3),
    "CAUTIOUS_DEFENSIVE": (0.3, 0.7),
    "DEFENSIVE": (0.0, 1.0),
}


@pytest.fixture(scope="module")
def spec():
    return load_spec()


def _opinion(seat_id="chanlun", **overrides) -> SeatOpinion:
    payload = {
        "seat_id": seat_id,
        "pack": "offensive",
        "round": 1,
        "dimension_scores": {
            "fundamental": 3,
            "industry": 3,
            "risk": 3,
            "valuation_tech": 3,
        },
        "score_reason": "测试",
        "direction": "watch",
        "confidence": 0.6,
        "buy_zone": PriceZone(low=10.0, high=11.0),
        "sell_zone": PriceZone(low=14.0, high=15.0),
        "stop_loss": 9.5,
        "invalidation": "跌破 9.5",
        "evidence_list": ["[结构] 中枢上方"],
        "catalysts": [],
        "dissent": "",
    }
    payload.update(overrides)
    return SeatOpinion(**payload)


# ==========================================
# 攻/防双包路由
# ==========================================
def test_every_state_declares_both_packs_and_shared(spec):
    for state in STATES:
        routing = spec["seat_routing"][state]
        assert set(routing["offensive"]["seats"]) == OFFENSIVE_SEATS
        assert set(routing["defensive"]["seats"]) == DEFENSIVE_SEATS
        assert list(routing["shared"]["seats"]) == ["chanlun"]


def test_pack_weights_switch_by_state(spec):
    """全攻/全守单包生效，两个谨慎态两包都跑。"""
    for state, (off_w, def_w) in EXPECTED_PACK_WEIGHTS.items():
        routing = spec["seat_routing"][state]
        assert float(routing["offensive"]["weight"]) == off_w, state
        assert float(routing["defensive"]["weight"]) == def_w, state
        assert float(routing["shared"]["weight"]) == 0.5, state


def test_seat_packs_declaration_matches_routing(spec):
    packs = spec["seat_routing"]["seat_packs"]
    assert set(packs["offensive"]) == OFFENSIVE_SEATS
    assert set(packs["defensive"]) == DEFENSIVE_SEATS
    assert set(packs["shared"]) == SHARED_SEATS
    for state in STATES:
        routing = spec["seat_routing"][state]
        assert set(routing["offensive"]["seats"]) == set(packs["offensive"])
        assert set(routing["defensive"]["seats"]) == set(packs["defensive"])


def test_all_seven_seat_files_exist():
    """七席都在编：攻三 + 防三 + 缠论。"""
    seats_dir = ROOT / "config" / "seats"
    for sid in sorted(SEATS):
        assert (seats_dir / f"{sid}.md").exists(), f"{sid}.md 必须在编"


def test_router_resolves_pack_weights(spec):
    """引擎侧的路由解析：权重为 0 的包不参与，且总权重归一化到 1。"""
    from quant_picker.analysis.delphi import DelphiEngine

    engine = DelphiEngine.__new__(DelphiEngine)
    engine.spec = spec

    offensive = engine._seat_routing("OFFENSIVE")
    assert set(offensive["seats"]) == OFFENSIVE_SEATS | SHARED_SEATS
    assert offensive["packs"]["defensive"]["active"] is False
    assert abs(sum(offensive["seat_weight"].values()) - 1.0) < 1e-4

    defensive = engine._seat_routing("DEFENSIVE")
    assert set(defensive["seats"]) == DEFENSIVE_SEATS | SHARED_SEATS
    assert defensive["packs"]["offensive"]["active"] is False

    cautious = engine._seat_routing("CAUTIOUS_OFFENSIVE")
    assert set(cautious["seats"]) == SEATS
    assert cautious["packs"]["offensive"]["active"] is True
    assert cautious["packs"]["defensive"]["active"] is True


def test_route_referencing_unknown_seat_raises(spec):
    """路由里引用不存在的席位 → 直接报错，不静默少投一票。"""
    from quant_picker.analysis.delphi import DelphiEngine

    engine = DelphiEngine.__new__(DelphiEngine)
    engine.spec = {
        "seat_routing": {
            "DEFENSIVE": {
                "offensive": {"seats": ["chanlun", "not_a_seat"], "weight": 1.0},
                "defensive": {"seats": [], "weight": 0.0},
                "shared": {"seats": [], "weight": 0.0},
            }
        }
    }
    with pytest.raises(KeyError) as excinfo:
        engine._seat_routing("DEFENSIVE")
    assert "not_a_seat" in str(excinfo.value)


# ==========================================
# 攻/防两套量化漏斗
# ==========================================
def test_thresholds_by_regime_covers_whole_funnel(spec):
    """攻/防两套漏斗必须覆盖 Stage1 / Stage2 / Stage3 的关键阈值。"""
    by_regime = spec["screener_engine"]["thresholds_by_regime"]
    for state in STATES:
        overlay = by_regime[state]
        # Stage1
        for key in ("pe_vs_median", "debt_ratio_max", "goodwill_equity_max", "ipo_min_days"):
            assert key in overlay, f"{state} 缺 Stage1 阈值 {key}"
        # Stage2
        for key in ("max_per_industry", "us10y_high", "gpr_high_percentile", "growth_boost"):
            assert key in overlay, f"{state} 缺 Stage2 阈值 {key}"
        # Stage3
        for key in ("ma_window", "volume_spike_ratio", "garch_vol_max"):
            assert key in overlay, f"{state} 缺 Stage3 阈值 {key}"


def test_offensive_funnel_is_looser_than_defensive(spec):
    """进攻态漏斗更宽（估值/财务/行业/候选池），防守态更严。"""
    by_regime = spec["screener_engine"]["thresholds_by_regime"]
    off = by_regime["OFFENSIVE"]
    dfn = by_regime["DEFENSIVE"]
    assert off["pe_vs_median"] > dfn["pe_vs_median"]
    assert off["debt_ratio_max"] > dfn["debt_ratio_max"]
    assert off["goodwill_equity_max"] > dfn["goodwill_equity_max"]
    assert off["ipo_min_days"] < dfn["ipo_min_days"]
    assert off["max_per_industry"] >= dfn["max_per_industry"]
    assert off["stage1_output"] > dfn["stage1_output"]
    assert off["ma_window"] < dfn["ma_window"]
    assert off["garch_vol_max"] > dfn["garch_vol_max"]
    # 攻/防倾斜方向相反
    assert off["growth_boost"] > dfn["growth_boost"]
    assert off["dividend_boost"] < dfn["dividend_boost"]


def test_stage1_applies_regime_overlay():
    """Stage1 读 regime 覆盖（PE 阈值系数随状态变化）。"""
    import pandas as pd

    from quant_picker.config import load_spec
    from quant_picker.screener.stage1_quant import stage1_quant_filter

    spec = load_spec()
    df = pd.DataFrame(
        {
            "code": ["A", "B", "C", "D", "E", "F"],
            "name": list("ABCDEF"),
            "is_st": [False] * 6,
            "list_days": [2000] * 6,
            "suspended": [False] * 6,
            "debt_ratio": [0.30] * 6,
            "goodwill_to_equity": [0.10] * 6,
            "pe_ttm": [5.0, 8.0, 12.0, 16.0, 20.0, 30.0],
            "dividend_yield": [0.02] * 6,
            "roe_3yr": [0.15] * 6,
            "fcf": [1e8] * 6,
            "total_mv": [1e9] * 6,
        }
    )
    _, notes_off = stage1_quant_filter(df, spec, top_n=10, regime_state="OFFENSIVE")
    _, notes_def = stage1_quant_filter(df, spec, top_n=10, regime_state="DEFENSIVE")
    assert any("OFFENSIVE" in n for n in notes_off)
    assert any("DEFENSIVE" in n for n in notes_def)
    # 防守态 PE 阈值更严 → 通过数更少
    def _kept(notes):
        for n in notes:
            if "Stage1 输出 Top" in n:
                return int(n.split("Top")[-1].strip())
        return None

    assert _kept(notes_def) < _kept(notes_off)


def test_veto_rules_registered(spec):
    veto = spec["synthesis"]["veto"]
    assert veto["chanlun_structure"]["forced_direction"] == "watch"
    assert veto["multi_seat_avoid"]["min_seats"] == 2
    assert veto["multi_seat_avoid"]["min_confidence"] == 0.8


def test_cross_pack_aggregation_registered(spec):
    assert spec["synthesis"]["intra_pack"]["direction"] == "weighted_majority"
    assert spec["synthesis"]["cross_pack"]["direction"] == "weighted_vote"
    assert spec["synthesis"]["pack_aggregation"]["order"][0] == "intra_pack"


def test_rounds_and_consensus_weights_registered(spec):
    assert spec["synthesis"]["rounds"]["max"] == 2
    weights = spec["synthesis"]["consensus"]["weights"]
    assert weights["consistency"] == 0.5
    assert weights["price_convergence"] == 0.3
    assert weights["round_stability"] == 0.2


# ==========================================
# 维度统计
# ==========================================
def test_dimension_stats_computes_questionnaire_metrics():
    st = seat_vote.dimension_stats("fundamental", [3, 3, 4, 4, 5])
    assert st.n == 5
    assert st.median == 4
    assert st.mean == pytest.approx(3.8)
    assert st.iqr == pytest.approx(1.0)
    assert st.cv > 0
    assert st.consensus in ("strong", "medium", "weak")


def test_consensus_grades_follow_questionnaire_thresholds():
    assert seat_vote.consensus_grade(0.10, 4) == "strong"
    assert seat_vote.consensus_grade(0.20, 4) == "medium"
    assert seat_vote.consensus_grade(0.30, 4) == "weak"
    assert seat_vote.consensus_grade(0.0, 2) == "insufficient"


def test_agreement_rate_is_median_plus_minus_one():
    scores = [3, 3, 4, 4, 5]
    assert seat_vote.agreement_rate(scores) == pytest.approx(1.0)
    # 中位数 3，1 与 5 都超出 ±1 → 无一命中
    assert seat_vote.agreement_rate([1, 1, 5, 5]) == pytest.approx(0.0)
    assert seat_vote.agreement_rate([2, 3, 3, 4]) == pytest.approx(1.0)


def test_price_convergence_higher_when_zones_agree():
    tight = [
        _opinion("a", buy_zone=PriceZone(low=10.0, high=11.0)),
        _opinion("b", buy_zone=PriceZone(low=10.1, high=11.1)),
    ]
    wide = [
        _opinion("a", buy_zone=PriceZone(low=5.0, high=6.0)),
        _opinion("b", buy_zone=PriceZone(low=20.0, high=21.0)),
    ]
    assert seat_vote.price_convergence(tight) > seat_vote.price_convergence(wide)


# ==========================================
# 轮次与收敛
# ==========================================
def test_weak_consensus_triggers_second_round():
    opinions = [
        _opinion("chanlun", dimension_scores={"fundamental": 1, "industry": 1, "risk": 1, "valuation_tech": 1}),
        _opinion("serenity", dimension_scores={"fundamental": 5, "industry": 5, "risk": 5, "valuation_tech": 5}),
        _opinion("leopold", dimension_scores={"fundamental": 1, "industry": 5, "risk": 1, "valuation_tech": 5}),
        _opinion("livermore", dimension_scores={"fundamental": 5, "industry": 1, "risk": 5, "valuation_tech": 1}),
    ]
    stats = seat_vote.summarize_round(1, opinions)
    assert seat_vote.needs_second_round(stats) is True


def test_strong_consensus_does_not_trigger_second_round():
    opinions = [
        _opinion(sid, dimension_scores={"fundamental": 4, "industry": 4, "risk": 4, "valuation_tech": 4})
        for sid in SEATS
    ]
    stats = seat_vote.summarize_round(1, opinions)
    assert seat_vote.needs_second_round(stats) is False


def test_feedback_is_anonymous():
    opinions = [
        _opinion("chanlun", direction="long", confidence=0.9, dissent="我认为结构不成立"),
        _opinion("serenity", direction="watch"),
        _opinion("leopold", direction="watch"),
        _opinion("livermore", direction="watch"),
    ]
    stats = seat_vote.summarize_round(1, opinions)
    feedback = seat_vote.build_feedback(stats, opinions)
    assert "中位数" in feedback
    for sid in SEATS:
        assert sid not in feedback, f"回注材料不得暴露席主 {sid}"


def test_second_round_stability_uses_direction_changes():
    r1 = [
        _opinion("chanlun", direction="long"),
        _opinion("serenity", direction="watch"),
    ]
    stats1 = seat_vote.summarize_round(1, r1)
    r2 = [
        _opinion("chanlun", direction="long"),
        _opinion("serenity", direction="long"),
    ]
    stats2 = seat_vote.summarize_round(2, r2, previous=stats1)
    assert stats2.stability == pytest.approx(0.5)


# ==========================================
# 方向、置信度、分歧
# ==========================================
def test_direction_majority_and_tie_to_watch():
    assert seat_vote.decide_direction([_opinion("a", direction="long"), _opinion("b", direction="long")]) == "long"
    assert seat_vote.decide_direction([_opinion("a", direction="avoid"), _opinion("b", direction="avoid")]) == "avoid"
    assert seat_vote.decide_direction([_opinion("a", direction="long"), _opinion("b", direction="avoid")]) == "watch"


def test_confidence_is_discounted_by_agreement():
    tight = seat_vote.blended_confidence([_opinion("a", confidence=0.8)] * 1, agreement=1.0)
    loose = seat_vote.blended_confidence([_opinion("a", confidence=0.8)] * 1, agreement=0.0)
    assert tight > loose


def test_extreme_opinion_is_kept_not_smoothed():
    opinions = [
        _opinion("chanlun", dimension_scores={"fundamental": 1}),
        _opinion("serenity", dimension_scores={"fundamental": 3}),
        _opinion("leopold", dimension_scores={"fundamental": 3}),
        _opinion("livermore", dimension_scores={"fundamental": 3}),
    ]
    stats = seat_vote.summarize_round(1, opinions)
    assert stats.conflicts, "极端观点必须保留（不抹平分歧）"
    assert stats.dimensions[0].scores[0] == 1.0


# ==========================================
# 否决
# ==========================================
def test_chanlun_structure_veto_forces_watch():
    opinions = [
        _opinion("chanlun", direction="long", confidence=0.8),
        _opinion("serenity", direction="long", confidence=0.7),
        _opinion("leopold", direction="long", confidence=0.7),
    ]
    stats = seat_vote.summarize_round(1, opinions, chanlun_structure_ok=False)
    assert stats.veto is not None
    assert stats.veto.rule == "chanlun_structure"
    assert stats.direction == "watch"


def test_multi_seat_avoid_veto():
    opinions = [
        _opinion("serenity", direction="avoid", confidence=0.9),
        _opinion("leopold", direction="avoid", confidence=0.9),
        _opinion("livermore", direction="long", confidence=0.6),
    ]
    stats = seat_vote.summarize_round(1, opinions)
    assert stats.veto is not None
    assert stats.veto.rule == "multi_seat_avoid"
    assert stats.direction == "watch"


def test_no_veto_when_undecided_structure():
    opinions = [
        _opinion("chanlun", direction="long", confidence=0.8),
        _opinion("serenity", direction="long", confidence=0.7),
    ]
    stats = seat_vote.summarize_round(1, opinions, chanlun_structure_ok=None)
    assert stats.veto is None
    assert stats.direction == "long"


def test_round_view_exposes_dimension_table():
    opinions = [_opinion(sid) for sid in SEATS]
    stats = seat_vote.summarize_round(1, opinions)
    view = seat_vote.round_view(stats)
    assert len(view["dimensions"]) == 4
    assert view["dimensions"][0]["name"] == "基本面"
    assert "consensus_grade" in view
    assert view["seat_directions"].keys() == set(SEATS)
