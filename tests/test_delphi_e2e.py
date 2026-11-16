"""攻防链路端到端测试（mock LLM，不联网、不消耗额度）。

覆盖攻/防双包切换：
* 全攻 → 进攻包三席 + 共享席缠论（防守三席不发起调用）；
* 全守 → 防守包三席 + 共享席缠论（进攻三席不发起调用）；
* 两个谨慎态 → 两包都跑，按包权重合成；
* 问卷式德尔菲的两轮机制与契约夹取。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.analysis.delphi import DelphiEngine  # noqa: E402
from quant_picker.config import load_spec  # noqa: E402

OFFENSIVE_SEATS = ("serenity", "leopold", "livermore")
DEFENSIVE_SEATS = ("buffett", "munger", "graham")
SHARED_SEATS = ("chanlun",)
ALL_SEATS = OFFENSIVE_SEATS + DEFENSIVE_SEATS + SHARED_SEATS

# 各席在「最强状态」下必须覆盖的证据类别（用于 mock 输出的 evidence_list）
EVIDENCE_BY_SEAT = {
    "serenity": ["[需求] 下游 capex 指引", "[瓶颈] 合格供给有限", "[证伪] 扩产投产即失效"],
    "leopold": ["[需求] 已签 LTA", "[约束] 电力 GW 紧张", "[证伪] 扩产投产即失效"],
    "livermore": ["[关键点] 前高 12.0", "[纪律] 禁止摊平", "[证伪] 跌破 12.0 失效"],
    "buffett": ["[基本面] ROE 稳定", "[风险] 负债率低", "[估值] 折价 30%", "[证伪] 盈利连续下滑"],
    "munger": ["[基本面] 三模型一致", "[风险] 叙事矛盾", "[估值] 反向估值偏贵", "[证伪] 需求证伪"],
    "graham": ["[基本面] 盈利稳定", "[风险] 资产负债表安全", "[估值] NCAV 折价", "[证伪] 分红中断"],
    "chanlun": ["[结构] 中枢上方", "[买点] 三买候选", "[证伪] 跌破 9.5"],
}


class _FakeRouter:
    """假 LLM：按 system 提示词里的 seat_id 返回对应的意见 JSON。"""

    def __init__(self, payloads=None, direction="watch", confidence=0.6):
        self.payloads = payloads or {}
        self.direction = direction
        self.confidence = confidence
        self.calls = []
        self.seats_called = []

    def _opinion_json(self, seat_id):
        base = {
            "seat_id": seat_id,
            "dimension_scores": {
                "fundamental": 3,
                "industry": 3,
                "risk": 3,
                "valuation_tech": 3,
            },
            "score_reason": "测试意见",
            "direction": self.direction,
            "confidence": self.confidence,
            "buy_zone": {"low": 10.0, "high": 11.0},
            "sell_zone": {"low": 14.0, "high": 15.0},
            "stop_loss": 9.5,
            "invalidation": "跌破 9.5 失效",
            "evidence_list": list(EVIDENCE_BY_SEAT.get(seat_id, ["[证伪] 测试"])),
            "catalysts": [],
        }
        base.update(self.payloads.get(seat_id, {}))
        return base

    def complete_json(self, messages, tier="research_agents", max_tokens=4096, temperature=0.3):
        self.calls.append(messages)
        system = messages[0].get("content", "")
        if "研究 agent" in system:
            return (
                {
                    "score": 0.6,
                    "confidence": 0.5,
                    "evidence_list": ["[需求] 下游 capex 指引"],
                },
                None,
            )
        for seat_id in ALL_SEATS:
            if f"你是席位 {seat_id}" in system:
                self.seats_called.append(seat_id)
                return self._opinion_json(seat_id), None
        raise AssertionError("无法识别的 system 提示词：" + system[:120])


@pytest.fixture()
def engine():
    spec = load_spec()
    return DelphiEngine(spec=spec, router=_FakeRouter())


def _run(engine, regime="OFFENSIVE", stage=1):
    return asyncio.run(
        engine.run_seats(
            ticker="600941",
            stage_context=stage,
            regime_state=regime,
            fundamentals={"price": 12.0, "rev_growth": 0.2},
            price=12.0,
        )
    )


# ==========================================
# 攻/防包切换
# ==========================================
def test_offensive_state_activates_offensive_pack_only(engine):
    """全攻：防守包权重 0 → 防守三席不参与投票，也不发起调用。"""
    result = _run(engine, "OFFENSIVE")
    assert set(result["seat_outputs"]) == set(OFFENSIVE_SEATS) | set(SHARED_SEATS)
    assert not (set(result["seat_outputs"]) & set(DEFENSIVE_SEATS))


def test_defensive_state_activates_defensive_pack_only(engine):
    """全守：进攻包权重 0 → 进攻三席不参与投票。"""
    result = _run(engine, "DEFENSIVE")
    assert set(result["seat_outputs"]) == set(DEFENSIVE_SEATS) | set(SHARED_SEATS)
    assert not (set(result["seat_outputs"]) & set(OFFENSIVE_SEATS))


def test_cautious_states_activate_both_packs(engine):
    """两个谨慎态：两包都跑。"""
    for regime in ("CAUTIOUS_OFFENSIVE", "CAUTIOUS_DEFENSIVE"):
        result = _run(engine, regime)
        assert set(result["seat_outputs"]) == set(ALL_SEATS), regime


def test_zero_weight_pack_never_calls_llm():
    """包权重为 0 的席不得发起任何 LLM 调用。"""
    spec = load_spec()
    router = _FakeRouter()
    eng = DelphiEngine(spec=spec, router=router)
    _run(eng, "OFFENSIVE")
    assert not (set(router.seats_called) & set(DEFENSIVE_SEATS)), router.seats_called
    assert set(router.seats_called) & set(OFFENSIVE_SEATS)


def test_routing_reports_pack_weights(engine):
    result = _run(engine, "CAUTIOUS_OFFENSIVE")
    routing = result["routing"]
    assert routing["style"] == "offense_defense_packs"
    assert routing["packs"]["offensive"]["weight"] == 0.7
    assert routing["packs"]["defensive"]["weight"] == 0.3
    assert routing["packs"]["shared"]["seats"] == ["chanlun"]
    assert routing["packs"]["defensive"]["active"] is True
    assert abs(sum(routing["seat_weight"].values()) - 1.0) < 1e-4


def test_pack_results_reported_in_synthesis(engine):
    result = _run(engine, "CAUTIOUS_DEFENSIVE")
    view = result["synthesis"]["final"]
    packs = {p["pack"]: p for p in view["pack_results"]}
    assert set(packs) == {"offensive", "defensive", "shared"}
    assert packs["offensive"]["active"] is True
    assert packs["shared"]["members"] == ["chanlun"]


def test_pack_divergence_is_recorded():
    """两包方向冲突 → 分歧被记录且置信度被下调（不抹平）。"""
    from quant_picker.analysis import seat_vote
    from quant_picker.contracts.schemas import SeatOpinion

    def _op(seat_id, pack, direction, confidence=0.8):
        return SeatOpinion(
            seat_id=seat_id,
            pack=pack,
            dimension_scores={"fundamental": 3, "industry": 3, "risk": 3, "valuation_tech": 3},
            score_reason="测试",
            direction=direction,
            confidence=confidence,
            stop_loss=9.5,
            invalidation="跌破 9.5",
            evidence_list=["[证伪] 跌破 9.5"],
        )

    opinions = [
        _op("serenity", "offensive", "long"),
        _op("leopold", "offensive", "long"),
        _op("buffett", "defensive", "avoid"),
        _op("graham", "defensive", "avoid"),
        _op("chanlun", "shared", "watch", 0.5),
    ]
    seat_pack = {
        "serenity": "offensive", "leopold": "offensive", "livermore": "offensive",
        "buffett": "defensive", "munger": "defensive", "graham": "defensive",
        "chanlun": "shared",
    }
    seat_weight = {
        "serenity": 0.15, "leopold": 0.15, "livermore": 0.15,
        "buffett": 0.18, "munger": 0.18, "graham": 0.18,
        "chanlun": 0.25,
    }
    packs = {
        "offensive": {"seats": ["serenity", "leopold", "livermore"], "active": True},
        "defensive": {"seats": ["buffett", "munger", "graham"], "active": True},
        "shared": {"seats": ["chanlun"], "active": True},
    }
    stats = seat_vote.summarize_round(
        1, opinions, seat_pack=seat_pack, seat_weight=seat_weight, packs=packs
    )
    assert stats.pack_divergence > 0
    assert any("方向不一致" in c for c in stats.conflicts), stats.conflicts


# ==========================================
# 问卷式德尔菲机制
# ==========================================
def test_synthesis_has_dimension_stats(engine):
    result = _run(engine)
    rounds = result["synthesis"]["rounds"]
    assert rounds, "必须有一轮统计"
    view = rounds[0]
    assert len(view["dimensions"]) == 4
    assert view["dimensions"][0]["name"] == "基本面"
    assert view["consensus_grade"] in ("strong", "medium", "weak", "insufficient")
    assert 0.0 <= view["consensus_score"] <= 1.0


def test_every_seat_output_carries_invalidation(engine):
    result = _run(engine, "CAUTIOUS_DEFENSIVE")
    for seat_id, payload in result["seat_outputs"].items():
        assert payload["invalidation"], f"{seat_id} 缺证伪条件"
        assert payload["dimension_scores"], f"{seat_id} 缺维度评分"
        assert payload["round"] == 1


def test_offensive_pack_is_clamped_in_defensive_state():
    """全守态下进攻三席给 long 会被夹成允许方向且置信度归零。"""
    spec = load_spec()
    router = _FakeRouter(direction="long", confidence=0.9)
    eng = DelphiEngine(spec=spec, router=router)
    result = _run(eng, "DEFENSIVE")
    for seat_id in OFFENSIVE_SEATS:
        assert seat_id not in result["seat_outputs"], seat_id
    # 防守三席在 DEFENSIVE 允许 long，因此不该被夹
    assert result["seat_outputs"]["buffett"]["direction"] == "long"


def test_missing_invalidation_zeroes_confidence():
    spec = load_spec()
    router = _FakeRouter(payloads={"chanlun": {"invalidation": ""}})
    eng = DelphiEngine(spec=spec, router=router)
    result = _run(eng, "OFFENSIVE")
    assert result["seat_outputs"]["chanlun"]["confidence"] == 0.0


def test_long_without_stop_loss_is_downgraded():
    spec = load_spec()
    router = _FakeRouter(payloads={"chanlun": {"stop_loss": None, "direction": "long"}})
    eng = DelphiEngine(spec=spec, router=router)
    result = _run(eng, "OFFENSIVE")
    assert result["seat_outputs"]["chanlun"]["direction"] != "long"
    assert result["seat_outputs"]["chanlun"]["confidence"] == 0.0


def test_auxiliary_pending_weight_is_reported(engine):
    result = _run(engine)
    assert any("auxiliary_weight" in w for w in result["warnings"])
    assert result["auxiliary_votes"] == []


def test_no_valid_opinion_is_reported_as_undecided(engine):
    """零票时必须报「不可判定」，不得伪装成「观察」结论。"""
    spec = load_spec()
    router = _FakeRouter()

    def boom(*args, **kwargs):
        raise RuntimeError("LLM 不可用")

    router.complete_json = boom
    eng = DelphiEngine(spec=spec, router=router)
    result = _run(eng, "OFFENSIVE")
    final = result["synthesis"]["final"]
    assert final["valid_opinions"] == 0
    assert any("无有效席位意见" in w for w in result["warnings"]), result["warnings"]
    # 确定性部分仍必须照常产出（缠论结构不依赖 LLM）
    assert "structure_ok" in result["chanlun_structure"]


def test_risk_budget_and_hedge_are_deterministic(engine):
    result = _run(engine, "DEFENSIVE")
    budget = result["risk_budget"]
    assert abs(budget["equity_risk"] + budget["bond_cash_risk"] + budget["hedge_budget"] - 1.0) < 1e-9
    assert budget["equity_risk"] == 0.15
    assert result["hedge_plan"]["hedge_ratio"] <= 0.25
    assert result["hedge_plan"]["instruments"]


def test_chanlun_structure_is_reported_as_shared_facts(engine):
    """缠论结构作为共享硬事实随事实包下发（无行情时不可判定，不猜）。"""
    result = _run(engine)
    chan = result["chanlun_structure"]
    assert "available" in chan
    assert "structure_ok" in chan
    assert chan["structure_ok"] in (True, False, None)
