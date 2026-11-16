"""攻/防两套量化筛子测试（离线，纯函数）。

覆盖：
* Stage1 **打分权重**分攻/防两套（进攻偏成长，防守偏股息/低负债）；
* Stage1 **硬阈值**分攻/防两套（估值/财务/候选池）；
* Stage2 **宏观规则**分攻/防两套（us10y 乘数、地缘排除行业）；
* Stage3 **技术条件**分攻/防两套（站上均线 / 不追高 / 放量确认）；
* 攻/防两套漏斗产出的**名单不同**（不是只改了阈值数字）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.config import load_spec  # noqa: E402
from quant_picker.schemas import MacroSnapshot  # noqa: E402
from quant_picker.screener.stage1_quant import (  # noqa: E402
    FACTOR_DIRECTIONS,
    stage1_quant_filter,
)
from quant_picker.screener.stage2_macro import stage2_macro_filter  # noqa: E402
from quant_picker.screener.stage3_technical import stage3_technical_filter  # noqa: E402
from quant_picker.synthetic import (  # noqa: E402
    build_synthetic_histories,
    build_synthetic_universe,
)

STATES = ("OFFENSIVE", "CAUTIOUS_OFFENSIVE", "CAUTIOUS_DEFENSIVE", "DEFENSIVE")


@pytest.fixture(scope="module")
def spec():
    return load_spec()


@pytest.fixture(scope="module")
def universe(spec):
    return build_synthetic_universe(spec, n=120)


# ==========================================
# 规约层：两套筛子必须真的不同
# ==========================================
def test_scoring_weights_differ_between_offense_and_defense(spec):
    """进攻态看成长，防守态看股息与低负债 —— 权重表不能是一套。"""
    table = spec["screener_engine"]["scoring_weights_by_regime"]
    off = table["OFFENSIVE"]
    dfn = table["DEFENSIVE"]
    assert off["rev_growth"] > 0 and "rev_growth" not in dfn, "进攻态应有成长因子"
    assert dfn["dividend_yield"] > off["dividend_yield"], "防守态股息权重应更高"
    assert "low_debt_ratio" in dfn and "low_debt_ratio" not in off
    for state, weights in table.items():
        assert abs(sum(weights.values()) - 1.0) < 1e-6, f"{state} 权重和应为 1"


def test_all_scoring_factors_are_registered(spec):
    """规约里引用的每个因子都必须在代码的因子注册表里登记过。"""
    table = spec["screener_engine"]["scoring_weights_by_regime"]
    for state, weights in table.items():
        for factor in weights:
            assert factor in FACTOR_DIRECTIONS, f"{state} 的 {factor} 未登记"


def test_stage2_rules_differ_between_offense_and_defense(spec):
    table = spec["screener_engine"]["stage2_rules_by_regime"]
    off = table["OFFENSIVE"]
    dfn = table["DEFENSIVE"]
    # 防守态下利率高 → 更明显地抬红利、压科技
    assert dfn["us10y_dividend_multiplier"] > off["us10y_dividend_multiplier"]
    assert dfn["us10y_tech_multiplier"] < off["us10y_tech_multiplier"]
    # 防守态地缘风险排除的行业更多
    assert len(dfn["gpr_excluded_industries"]) > len(off["gpr_excluded_industries"])
    assert dfn["gpr_foreign_debt_high"] < off["gpr_foreign_debt_high"]


def test_stage3_rules_differ_between_offense_and_defense(spec):
    table = spec["screener_engine"]["thresholds_by_regime"]
    off = table["OFFENSIVE"]
    dfn = table["DEFENSIVE"]
    assert off["require_above_ma"] is False and dfn["require_above_ma"] is True
    assert off["require_volume_confirm"] is True and dfn["require_volume_confirm"] is False
    assert off["ma_extension_max"] > dfn["ma_extension_max"]


# ==========================================
# Stage1：两套权重真的改变排序
# ==========================================
def test_stage1_uses_regime_scoring_weights(spec, universe):
    notes_off, _ = stage1_quant_filter(universe, spec, top_n=120, regime_state="OFFENSIVE")
    out_off, notes_off = stage1_quant_filter(universe, spec, top_n=120, regime_state="OFFENSIVE")
    out_def, notes_def = stage1_quant_filter(universe, spec, top_n=120, regime_state="DEFENSIVE")
    assert any("攻/防权重" in n for n in notes_off)
    assert any("攻/防权重" in n for n in notes_def)
    # 两套权重下的排序必须不同
    codes_off = list(out_off["code"])
    codes_def = list(out_def["code"])
    assert codes_off != codes_def, "攻/防两套打分权重没有改变 Stage1 排序"


def test_stage1_offensive_prefers_growth(spec, universe):
    """进攻态：营收增速高的票排名应更靠前。"""
    out, _ = stage1_quant_filter(universe, spec, top_n=120, regime_state="OFFENSIVE")
    assert out["rev_growth"].notna().any()
    head = out.head(20)
    tail = out.tail(20)
    assert head["rev_growth"].mean() >= tail["rev_growth"].mean()


def test_stage1_defensive_prefers_dividend(spec, universe):
    """防守态：股息率高的票排名应更靠前。"""
    out, _ = stage1_quant_filter(universe, spec, top_n=120, regime_state="DEFENSIVE")
    head = out.head(20)
    tail = out.tail(20)
    assert head["dividend_yield"].mean() >= tail["dividend_yield"].mean()


def test_stage1_reports_used_factors(spec, universe):
    _, notes = stage1_quant_filter(universe, spec, top_n=120, regime_state="OFFENSIVE")
    joined = " ".join(notes)
    assert "Stage1 打分因子" in joined
    assert "rev_growth" in joined


# ==========================================
# Stage2：两套宏观规则真的改变结果
# ==========================================
def test_stage2_us10y_multipliers_follow_regime(spec, universe):
    s1, _ = stage1_quant_filter(universe, spec, top_n=120, regime_state="OFFENSIVE")
    macro = MacroSnapshot(us10y=0.06, gpr_percentile=10.0)
    out_off, notes_off = stage2_macro_filter(
        s1, macro, spec, top_n=200, regime_state="OFFENSIVE"
    )
    out_def, notes_def = stage2_macro_filter(
        s1, macro, spec, top_n=200, regime_state="DEFENSIVE"
    )
    assert any("攻/防口径" in n for n in notes_off)
    assert any("攻/防口径" in n for n in notes_def)

    def _rank(df, code):
        rows = df.loc[df["code"] == code]
        return float(rows["stage2_score"].iloc[0]) if len(rows) else None

    tech = out_off.loc[out_off["sw_l1"].isin(["电子", "计算机"]), "code"].tolist()
    if tech:
        code = tech[0]
        r_off, r_def = _rank(out_off, code), _rank(out_def, code)
        if r_off and r_def and r_off == r_def:
            pytest.fail("攻/防两套 us10y 乘数没有改变科技股得分")


def test_stage2_gpr_excludes_more_industries_in_defensive(spec, universe):
    """防守态地缘风险高时排除的行业更多。"""
    s1, _ = stage1_quant_filter(universe, spec, top_n=120, regime_state="DEFENSIVE")
    macro = MacroSnapshot(us10y=0.01, gpr_percentile=95.0)
    out_off, _ = stage2_macro_filter(s1, macro, spec, top_n=200, regime_state="OFFENSIVE")
    out_def, _ = stage2_macro_filter(s1, macro, spec, top_n=200, regime_state="DEFENSIVE")
    assert len(out_def) <= len(out_off), "防守态排除更多（只应更少）"


# ==========================================
# Stage3：两套技术条件真的改变名单
# ==========================================
def _stage3_candidates(spec, universe, regime):
    s1, _ = stage1_quant_filter(universe, spec, top_n=120, regime_state=regime)
    s2, _ = stage2_macro_filter(
        s1, MacroSnapshot(us10y=0.01, gpr_percentile=10.0), spec, top_n=200, regime_state=regime
    )
    return s2, build_synthetic_histories(s2["code"].tolist())


def test_stage3_defensive_requires_above_ma(spec, universe):
    """防守态：未站上均线的票必须出局。"""
    s2, histories = _stage3_candidates(spec, universe, "DEFENSIVE")
    out, notes = stage3_technical_filter(
        s2, histories, {}, spec, top_n=200, regime_state="DEFENSIVE"
    )
    dropped = " ".join(notes)
    assert "未站上MA" in dropped or out.empty, "防守态应出现「未站上MA」的剔除记录"


def test_stage3_defensive_drops_overextended(spec, universe):
    """防守态：距均线太远（追高）必须出局。"""
    s2, histories = _stage3_candidates(spec, universe, "DEFENSIVE")
    _, notes = stage3_technical_filter(
        s2, histories, {}, spec, top_n=200, regime_state="DEFENSIVE"
    )
    assert any("追高" in n for n in notes) or len(s2) == 0


def test_stage3_offensive_requires_volume_confirm(spec, universe):
    """进攻态：上攻无量必须出局。"""
    s2, histories = _stage3_candidates(spec, universe, "OFFENSIVE")
    _, notes = stage3_technical_filter(
        s2, histories, {}, spec, top_n=200, regime_state="OFFENSIVE"
    )
    assert any("上攻无量" in n for n in notes) or len(s2) == 0


def test_stage3_offensive_and_defensive_produce_different_lists(spec, universe):
    """攻/防两套技术条件 → 名单不同。"""
    s2_off, h_off = _stage3_candidates(spec, universe, "OFFENSIVE")
    out_off, _ = stage3_technical_filter(
        s2_off, h_off, {}, spec, top_n=200, regime_state="OFFENSIVE"
    )
    s2_def, h_def = _stage3_candidates(spec, universe, "DEFENSIVE")
    out_def, _ = stage3_technical_filter(
        s2_def, h_def, {}, spec, top_n=200, regime_state="DEFENSIVE"
    )
    assert set(out_off["code"]) != set(out_def["code"])
