"""离线单元测试（不联网、不依赖 LLM 凭据）。

运行::

    py -3 -m pytest tests -q
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.analysis.stage_classifier import classify_stage  # noqa: E402
from quant_picker.config import load_spec, resolve_llm_routing  # noqa: E402
from quant_picker.errors import QuantPickerError  # noqa: E402
from quant_picker.llm.router import parse_json_response  # noqa: E402
from quant_picker.macro.calibration import calibrate  # noqa: E402
from quant_picker.schemas import FinalJudgment, FinalReportSchema, MacroSnapshot, Zone  # noqa: E402
from quant_picker.screener.stage1_quant import stage1_quant_filter  # noqa: E402
from quant_picker.screener.stage2_macro import stage2_macro_filter  # noqa: E402
from quant_picker.screener.stage3_technical import garch_volatility_forecast, stage3_technical_filter  # noqa: E402
from quant_picker.synthetic import build_synthetic_histories, build_synthetic_universe  # noqa: E402


# ==========================================
# 规约与路由
# ==========================================
def test_spec_contains_all_modules():
    spec = load_spec()
    for key in (
        "system_meta",
        "infrastructure_config",
        "screener_engine",
        "core_pipeline",
        "macro_calibration",
        "schemas",
        "error_handling",
        # 攻防自适应改造新增（MODULE 7）
        "seat_routing",
        "synthesis",
        "regime",
        "hedge",
        "cppi",
    ):
        assert key in spec, f"规约缺少 {key}"
    assert spec["screener_engine"]["stage_1_quant_filter"]["output"] == "Top 200"
    assert spec["core_pipeline"]["step_2_research_and_voting"]["agents"] == (
        "15 Research + 6 Seats (offensive/defensive packs chosen by regime routing) "
        "+ 6 Auxiliary + Chair"
    )


def test_config_copies_are_in_sync():
    """仓库根 config/ 与包内副本必须一致（真相源唯一性）。

    包内副本是 wheel 的 package-data 来源；两边漂移 = 运行时读到的规约
    和仓库里改的不是同一份。改完 config/ 请跑 ``scripts/build_package.py``。
    """
    import hashlib

    root_config = Path(__file__).resolve().parents[1] / "config"
    pkg_config = Path(__file__).resolve().parents[1] / "src" / "quant_picker" / "config"
    names = ["agent_spec.yaml", "system_prompt.md", "regime.yaml"]
    for name in names:
        root_file = root_config / name
        pkg_file = pkg_config / name
        assert root_file.exists(), f"缺少 {root_file}"
        assert pkg_file.exists(), f"缺少 {pkg_file}"
        assert hashlib.md5(root_file.read_bytes()).hexdigest() == hashlib.md5(
            pkg_file.read_bytes()
        ).hexdigest(), f"{name} 与包内副本不一致，先跑 scripts/build_package.py"

    root_seats = root_config / "seats"
    pkg_seats = pkg_config / "seats"
    if root_seats.exists():
        for md in sorted(root_seats.glob("*.md")):
            twin = pkg_seats / md.name
            assert twin.exists(), f"缺少 {twin}"
            assert hashlib.md5(md.read_bytes()).hexdigest() == hashlib.md5(
                twin.read_bytes()
            ).hexdigest(), f"席位文件 {md.name} 与包内副本不一致"


def test_routing_exact_match_wins_over_regex():
    """精确 model_id 命中优先于正则：M3.1-Flash 保持 thinking=enabled。"""
    spec = load_spec()
    decision = resolve_llm_routing(spec, "MiniMax-M3.1-Flash", "research_agents", thinking_mode=None)
    assert decision.thinking.get("type") == "enabled"
    assert decision.matched_rule.startswith("exact:")


def test_routing_regex_branch_for_other_m3_variants():
    spec = load_spec()
    decision = resolve_llm_routing(spec, "MiniMax-M3", "research_agents", thinking_mode=None)
    assert decision.thinking.get("type") == "disabled"
    assert decision.matched_rule.startswith("regex:")


def test_routing_env_override():
    spec = load_spec()
    decision = resolve_llm_routing(
        spec, "MiniMax-M3.1-Flash", "research_agents", thinking_mode="disabled"
    )
    assert decision.thinking.get("type") == "disabled"


def test_routing_effort_per_tier():
    spec = load_spec()
    research = resolve_llm_routing(spec, "MiniMax-M3.1-Flash", "research_agents", thinking_mode=None)
    voting = resolve_llm_routing(spec, "MiniMax-M3.1-Flash", "voting_agents", thinking_mode=None)
    assert research.output_config.get("effort") == "low"
    assert voting.output_config.get("effort") == "medium"


def test_parse_json_response_variants():
    assert parse_json_response('{"a": 1}') == {"a": 1}
    assert parse_json_response('```json\n{"a": 2}\n```') == {"a": 2}
    assert parse_json_response('好的，结果如下：{"a": 3} 完毕') == {"a": 3}


# ==========================================
# Stage 1
# ==========================================
def test_stage1_excludes_st_new_listing_high_debt_high_goodwill():
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=60)
    out, notes = stage1_quant_filter(uni, spec, top_n=500)
    assert not out.empty
    assert not out["is_st"].any(), "ST 股必须被排除"
    assert (out["list_days"] >= 365).all(), "上市不足一年必须被排除"
    assert (out["debt_ratio"] <= 0.60).all(), "负债率 >60% 必须被排除"
    assert (out["goodwill_to_equity"] <= 0.30).all(), "商誉/净资产 >30% 必须被排除"
    assert (out["score"].between(0, 1)).all()
    assert any("硬排除" in note for note in notes)


def test_stage1_excludes_loss_making_and_unknown_pe():
    """负 PE（亏损股）与 PE 不可得者不得进入价值池——否则会因"最便宜"而霸占榜单。"""
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=60)
    uni.loc[uni.index[:5], "pe_ttm"] = [-78.0, -120.0, -5.0, -0.5, float("nan")]
    out, notes = stage1_quant_filter(uni, spec, top_n=500)
    assert not out.empty
    assert (out["pe_ttm"] > 0).all(), "非正 PE 必须被排除"
    assert out["pe_ttm"].notna().all(), "PE 不可得者必须被排除"
    assert any("仅统计正 PE" in note for note in notes)


def test_stage1_respects_top_n():
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=60)
    out, _ = stage1_quant_filter(uni, spec, top_n=7)
    assert len(out) <= 7


def test_stage1_skips_rules_when_field_missing():
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=20).drop(columns=["debt_ratio", "goodwill_to_equity"])
    out, notes = stage1_quant_filter(uni, spec, top_n=50)
    assert not out.empty
    assert any("资产负债率数据不可得" in note for note in notes)
    assert any("商誉数据不可得" in note for note in notes)


# ==========================================
# Stage 2
# ==========================================
def test_stage2_high_us10y_upweights_dividend_downweights_tech():
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=60)
    s1, _ = stage1_quant_filter(uni, spec, top_n=60)

    macro = MacroSnapshot(us10y=0.055, gpr_percentile=10.0)
    out, notes = stage2_macro_filter(s1, macro, spec, top_n=100)
    assert any("US10Y" in note for note in notes)

    baseline, _ = stage2_macro_filter(s1, MacroSnapshot(us10y=0.01), spec, top_n=100)
    tech_codes = set(baseline.loc[baseline["sw_l1"].isin(["电子", "计算机"]), "code"])
    if tech_codes:
        base_scores = dict(zip(baseline["code"], baseline["stage2_score"]))
        adj_scores = dict(zip(out["code"], out["stage2_score"]))
        compared = [c for c in tech_codes if c in base_scores and c in adj_scores]
        assert compared, "缺少可比样本"
        assert all(adj_scores[c] < base_scores[c] for c in compared)


def test_stage2_gpr_excludes_aviation_and_tourism():
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=60)
    s1, _ = stage1_quant_filter(uni, spec, top_n=60)
    macro = MacroSnapshot(us10y=0.01, gpr_percentile=85.0)
    out, notes = stage2_macro_filter(s1, macro, spec, top_n=100)
    assert any("GPR" in note for note in notes)
    assert "航空机场" not in set(out.get("sw_l1", []))
    assert "社会服务" not in set(out.get("sw_l1", []))


def test_stage2_max_one_stock_per_industry(monkeypatch):
    """默认每个申万一级行业只留 1 只（候选充足时）。"""
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=60)
    s1, _ = stage1_quant_filter(uni, spec, top_n=60)
    monkeypatch.setenv("QUANT_MAX_PER_INDUSTRY", "1")
    out, notes = stage2_macro_filter(
        s1, MacroSnapshot(us10y=0.01, gpr_percentile=10.0), spec, top_n=100
    )
    assert out["sw_l1"].is_unique, "同一申万一级行业最多保留一只"


def test_stage2_relaxes_industry_cap_when_pool_is_small(monkeypatch):
    """候选池相对目标偏小时自动放宽行业限额，并记录放宽原因。"""
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=60)
    s1, _ = stage1_quant_filter(uni, spec, top_n=60)
    monkeypatch.delenv("QUANT_MAX_PER_INDUSTRY", raising=False)
    out, notes = stage2_macro_filter(
        s1, MacroSnapshot(us10y=0.01, gpr_percentile=10.0), spec, top_n=100
    )
    if len(s1) < 30:
        assert any("行业限额自动放宽" in note for note in notes)
        assert not out["sw_l1"].is_unique
    else:
        assert out["sw_l1"].is_unique


# ==========================================
# Stage 3
# ==========================================
def test_garch_forecast_on_stable_series():
    import pandas as pd

    close = pd.Series([100.0 * (1.001**i) for i in range(120)])
    vol = garch_volatility_forecast(close)
    assert vol is None or 0 <= vol < 0.2


def test_garch_forecast_insufficient_data_returns_none():
    import pandas as pd

    assert garch_volatility_forecast(pd.Series([1.0, 2.0, 3.0])) is None


def test_stage3_excludes_breakdown_with_volume_spike():
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=40)
    s1, _ = stage1_quant_filter(uni, spec, top_n=40)
    s2, _ = stage2_macro_filter(s1, MacroSnapshot(us10y=0.01), spec, top_n=40)
    histories = build_synthetic_histories(s2["code"].tolist())
    out, notes = stage3_technical_filter(s2, histories, {}, spec, top_n=100)
    assert len(out) <= 10
    assert any("Stage3" in note for note in notes)


def test_stage3_drops_codes_without_history():
    spec = load_spec()
    uni = build_synthetic_universe(spec, n=20)
    s1, _ = stage1_quant_filter(uni, spec, top_n=20)
    s2, _ = stage2_macro_filter(s1, MacroSnapshot(us10y=0.01), spec, top_n=20)
    out, _ = stage3_technical_filter(s2, {}, {}, spec, top_n=10)
    assert out.empty


# ==========================================
# 阶段分类
# ==========================================
def test_stage_classifier_scarcity():
    result = classify_stage({"capex": 300, "revenue": 1000}, industry="半导体")
    assert result["stage_id"] == 1
    assert result["confidence"] > 0


def test_stage_classifier_trust():
    result = classify_stage(
        {
            "subscription_rev_growth": 0.35,
            "fcf": -50,
            "revenue": 1000,
            "rev_growth": 0.2,
            "headcount_growth": 0.1,
            "outcome_based_rev": 10,
        },
        notes_text="公司推出 Agent 产品线",
        industry="软件开发",
    )
    assert result["stage_id"] == 2


def test_stage_classifier_convergence():
    result = classify_stage(
        {"rev_growth": 0.25, "headcount_growth": 0.10, "outcome_based_rev": 88, "revenue": 1000}
    )
    assert result["stage_id"] == 3


def test_stage_classifier_fallback_is_low_confidence():
    result = classify_stage({"revenue": 1000})
    assert result["stage_id"] == 3
    assert result["confidence"] <= 0.3


# ==========================================
# 宏观校准
# ==========================================
def _report() -> FinalReportSchema:
    return FinalReportSchema(
        ticker="600000",
        final_judgment=FinalJudgment.UNDERVALUED,
        final_confidence=0.8,
        buy_zone=Zone(low=10.0, high=12.0),
        sell_zone=Zone(low=15.0, high=18.0),
        stop_loss=8.0,
        macro_warnings=[],
        stage_id=2,
    )


def test_calibration_never_changes_judgment_direction():
    macro = MacroSnapshot(us10y=0.06, gpr_percentile=90.0, eu_spread_bp=200.0, pizzint_jumped=True)
    outcome = calibrate(_report(), macro)
    assert outcome.report.final_judgment == FinalJudgment.UNDERVALUED


def test_calibration_applies_us10y_and_gpr_multipliers():
    macro = MacroSnapshot(us10y=0.06, gpr_percentile=90.0)
    outcome = calibrate(_report(), macro)
    assert outcome.multipliers.get("buy_zone") is not None
    assert outcome.report.buy_zone.high < 12.0, "买入区应被下移"
    assert outcome.report.stop_loss < 8.0, "止损应被收紧"


def test_calibration_respects_max_drawdown_limit():
    """即使多条规则叠加，总乘数也不得低于 0.85。"""
    spec = load_spec()
    macro = MacroSnapshot(us10y=0.06, gpr_percentile=99.0)
    outcome = calibrate(_report(), macro, spec)
    assert outcome.multipliers.get("buy_zone", 1.0) >= 0.85
    assert outcome.multipliers.get("stop_loss", 1.0) >= 0.85


def test_calibration_skips_missing_indicators():
    outcome = calibrate(_report(), MacroSnapshot())
    assert outcome.multipliers == {}
    assert any("不可用" in item for item in outcome.skipped)


def test_calibration_boundary_check_restores_zone():
    report = _report()
    macro = MacroSnapshot(us10y=0.06, gpr_percentile=90.0)
    outcome = calibrate(report, macro)
    assert outcome.report.buy_zone.high >= outcome.report.buy_zone.low


# ==========================================
# 数据完整度 / 置信度折减
# ==========================================
def _full_metrics():
    return {
        "roe_3yr": 0.25,
        "pe_ttm": 11.0,
        "dividend_yield": 0.025,
        "fcf": 8.1e9,
        "debt_ratio": 0.45,
        "goodwill_to_equity": 0.01,
        "list_date": "2001-08-27",
        "industry": "食品饮料",
        "main_outflow_5d_ratio": 0.01,
        "garch_vol_forecast": 0.02,
        # 产业阶段判定输入（Stage4）
        "revenue": 120e8,
        "rev_growth": 0.08,
        "capex": 5e8,
        "backlog_months": 3.0,
        "headcount_growth": 0.03,
    }


def test_completeness_full_when_all_key_fields_present():
    from quant_picker.analysis.confidence import assess_data_quality, confidence_factor

    quality = assess_data_quality(_full_metrics(), macro_missing=[])
    assert quality["completeness"] == 1.0
    assert quality["missing"] == []
    assert confidence_factor(quality) == 1.0


def test_completeness_drops_when_scoring_factors_missing():
    from quant_picker.analysis.confidence import assess_data_quality

    metrics = _full_metrics()
    del metrics["dividend_yield"]
    del metrics["fcf"]
    quality = assess_data_quality(metrics, macro_missing=[])
    assert quality["completeness"] < 0.75
    names = {x["name"] for x in quality["missing"]}
    assert "股息率" in names and "自由现金流FCF" in names


def test_proxy_fields_count_as_degraded_not_missing():
    from quant_picker.analysis.confidence import assess_data_quality

    quality = assess_data_quality(
        _full_metrics(),
        macro_missing=[],
        proxy_fields={"main_outflow_5d_ratio": "成交额方向代理"},
    )
    assert [x["name"] for x in quality["degraded"]] == ["主力资金流"]
    assert all(x["key"] != "main_outflow_5d_ratio" for x in quality["missing"])
    assert 0.9 < quality["completeness"] < 1.0


def test_confidence_is_discounted_by_missing_data():
    from quant_picker.analysis.confidence import apply_confidence, assess_data_quality

    metrics = _full_metrics()
    del metrics["dividend_yield"]
    quality = assess_data_quality(metrics, macro_missing=["gpr_percentile"])
    final, factor = apply_confidence(0.85, quality)
    assert factor < 1.0
    assert final < 0.85
    assert final == round(0.85 * factor, 4)


def test_confidence_factor_has_floor():
    from quant_picker.analysis.confidence import apply_confidence, assess_data_quality

    quality = assess_data_quality({}, macro_missing=["us10y", "gpr_percentile", "eu_spread_bp", "pizzint_jumped"])
    final, factor = apply_confidence(0.9, quality)
    assert factor >= 0.25
    assert 0 <= final <= 0.9


# ==========================================
# MCP 工具契约
# ==========================================
def test_mcp_tools_expose_expected_signatures():
    import inspect

    from quant_picker.tools import server

    # 方案 F13：新增可选参数 regime_state（向后兼容，原有调用方式不变）
    assert list(inspect.signature(server.quant_screener).parameters) == [
        "market",
        "regime_state",
    ]
    assert list(inspect.signature(server.classify_stage).parameters) == ["stock_code"]
    assert list(inspect.signature(server.run_delphi_analyze).parameters) == [
        "stock_code",
        "stage_context",
        "regime_state",
    ]
    assert "Top 10" in (server.quant_screener.__doc__ or "")
    assert "阶段" in (server.classify_stage.__doc__ or "")
    assert "买卖区间" in (server.run_delphi_analyze.__doc__ or "")
    # 新参数必须是可选的（不传时保持原行为）
    for fn in (server.quant_screener, server.run_delphi_analyze):
        params = inspect.signature(fn).parameters
        assert params["regime_state"].default is None


# ==========================================
# 德尔菲（LLM 不可用时的兜底路径）
# ==========================================
class _BrokenRouter:
    def complete_json(self, *args, **kwargs):
        raise QuantPickerError("模拟 LLM 不可用")


def test_delphi_falls_back_when_llm_unavailable():
    from quant_picker.analysis.delphi import DelphiEngine

    engine = DelphiEngine(router=_BrokenRouter())
    result = asyncio.run(
        engine.run(
            ticker="600000",
            stage_context=3,
            fundamentals={"price": 20.0, "pe_ttm": 10.0, "dividend_yield": 0.05},
            price=20.0,
        )
    )
    assert result.source == "fallback"
    assert result.buy_zone.low <= result.buy_zone.high
    assert result.confidence <= 0.3
    assert result.judgment == FinalJudgment.UNDERVALUED


def test_delphi_uses_consensus_and_median_zones():
    from quant_picker.analysis.delphi import DelphiEngine
    from quant_picker.schemas import VoteOutput

    votes = [
        VoteOutput(voter_id="V01", buy_low=9.0, buy_high=11.0, sell_low=15, sell_high=18, stop_loss=8, judgment=FinalJudgment.UNDERVALUED, confidence=0.8),
        VoteOutput(voter_id="V02", buy_low=10.0, buy_high=12.0, sell_low=16, sell_high=19, stop_loss=8.5, judgment=FinalJudgment.UNDERVALUED, confidence=0.7),
        VoteOutput(voter_id="V03", buy_low=9.5, buy_high=11.5, sell_low=15.5, sell_high=18.5, stop_loss=8.2, judgment=FinalJudgment.FAIRLY_VALUED, confidence=0.6),
    ]
    consensus = DelphiEngine._consensus(votes)
    assert 0.0 <= consensus <= 1.0
    judgment = DelphiEngine._aggregate_judgment(votes)
    assert judgment == FinalJudgment.UNDERVALUED


# ==========================================
# Hengsheng（同花顺/恒生）连接器适配
# ==========================================
def test_symbol_mapping():
    from quant_picker.data.hengsheng import to_symbol

    assert to_symbol("600519") == "600519.SH"
    assert to_symbol("000001") == "000001.SZ"
    assert to_symbol("300750") == "300750.SZ"
    assert to_symbol("688981") == "688981.SH"
    assert to_symbol("830799") == "830799.BJ"


def test_client_parses_mcp_text_envelope():
    import json

    from quant_picker.data.hengsheng import HengshengClient

    inner = {"status": "ok", "quote": {"price": 1330.75}, "dataDate": "2026-10-28"}
    stdout = json.dumps([{"type": "text", "text": json.dumps(inner, ensure_ascii=False)}])
    parsed = HengshengClient._parse(stdout)
    assert parsed["quote"]["price"] == 1330.75
    assert parsed["dataDate"] == "2026-10-28"


def test_client_parses_raw_json():
    import json

    from quant_picker.data.hengsheng import HengshengClient

    parsed = HengshengClient._parse(json.dumps({"status": "ok", "quote": {"price": 10.0}}))
    assert parsed["quote"]["price"] == 10.0


def test_bars_to_dataframe_conversion():
    from quant_picker.data.hengsheng import bars_to_dataframe

    payload = {
        "items": [
            {
                "date": "2026-10-27",
                "open": 1343.88,
                "high": 1357.0,
                "low": 1338.01,
                "close": 1355.9,
                "previousClose": 1349.98,
                "volume": 3866900,
                "amount": 5226798700,
            },
            {
                "date": "2026-10-28",
                "open": 1354.98,
                "high": 1354.98,
                "low": 1322.6,
                "close": 1330.75,
                "previousClose": 1355.9,
                "volume": 3880500,
                "amount": 5187324600,
            },
        ]
    }
    df = bars_to_dataframe(payload)
    assert df is not None and len(df) == 2
    assert list(df.columns[:5]) == ["date", "open", "high", "low", "close"]
    assert df["close"].iloc[-1] == 1330.75
    assert df["pct_chg"].iloc[-1] < 0


def test_registry_prioritises_hengsheng():
    """实时行情首选同花顺连接器；历史行情首选纯 HTTP 的 akshare。

    连接器需要 CLI 子进程拿鉴权租约，从 MCode 自身派生的进程里调用会静默失败
    （rc=3 空输出）甚至长时间挂住，所以历史链把 akshare 放在前面（实测 0.7 秒/只），
    连接器只当兜底；Baostock 兜在 akshare 之后（它对个别代码要卡满 socket 超时）。
    """
    from quant_picker.data.providers import ProviderRegistry

    reg = ProviderRegistry()
    assert reg.REALTIME_ORDER[0] == "Hengsheng"
    assert reg.HISTORY_ORDER[0] == "akshare"
    assert "Baostock" in reg.HISTORY_ORDER
    assert "Hengsheng" in reg.HISTORY_ORDER
    assert reg.LISTING_ORDER[0] == "SinaListing"
    assert reg.GOODWILL_ORDER[0] == "SinaGoodwill"


def test_provider_circuit_breaker_opens_after_repeated_timeouts():
    """连续超时后熔断该数据源，避免每只股票都白烧满 timeout 秒。

    实测：一个卡死的数据源会让整批 20 只历史行情跑到近一小时（每只 8 分钟）。
    """
    from quant_picker.data.providers import DataTimeout, ProviderRegistry

    ProviderRegistry._fail_strikes.clear()

    class _SlowProvider:
        name = "SlowSource"

        def __init__(self):
            self.calls = 0

        def is_available(self):
            return True

        def fetch_history(self, code, start, end):
            import time

            self.calls += 1
            time.sleep(5)

    class _ExplodingProvider:
        """熔断后如果还被调用就直接炸，用来证明它确实没被调用。"""

        name = "SlowSource"

        def is_available(self):
            return True

        def fetch_history(self, code, start, end):
            raise AssertionError("熔断后不应再调用该数据源")

    reg = ProviderRegistry()
    reg._history["SlowSource"] = _SlowProvider()
    reg.HISTORY_ORDER = ["SlowSource"]
    # 绕开磁盘缓存，保证每次都真的走到 provider
    reg._load_history_cache = lambda code: None  # type: ignore[assignment]

    slow = reg._history["SlowSource"]

    # 第一次：超时，记 1 次 strikes，尚未熔断
    assert reg.get_history("000001", timeout=0.2) is None
    assert slow.calls == 1
    assert ProviderRegistry._fail_strikes.get("SlowSource") == 1
    assert not ProviderRegistry._circuit_open("SlowSource")

    # 第二次：再记 1 次，达到阈值 → 熔断
    assert reg.get_history("000002", timeout=0.2) is None
    assert slow.calls == 2
    assert ProviderRegistry._circuit_open("SlowSource")

    # 熔断后不再调用该源
    reg._history["SlowSource"] = _ExplodingProvider()
    assert reg.get_history("000003", timeout=0.2) is None

    ProviderRegistry._fail_strikes.clear()
    assert isinstance(DataTimeout("x"), TimeoutError)


def test_circuit_breaker_ignores_code_specific_failures():
    """个别代码取不到数（新股/退市）不能把好源熔断掉。"""
    from quant_picker.data.providers import ProviderRegistry

    ProviderRegistry._fail_strikes.clear()

    class _BadSymbol:
        name = "GoodSource"

        def is_available(self):
            return True

        def fetch_history(self, code, start, end):
            raise ValueError(f"{code} 没有历史数据")

    reg = ProviderRegistry()
    reg._history["GoodSource"] = _BadSymbol()
    reg.HISTORY_ORDER = ["GoodSource"]
    reg._load_history_cache = lambda code: None  # type: ignore[assignment]

    for _ in range(5):
        assert reg.get_history("000001", timeout=5) is None
    assert not ProviderRegistry._circuit_open("GoodSource")
    assert ProviderRegistry._fail_strikes.get("GoodSource", 0) == 0
    ProviderRegistry._fail_strikes.clear()


def test_rate_limit_error_does_not_abort_provider_chain():
    """某个源报限流时不能中断整条链——后面的通道（如 akshare）仍能拿到数据。

    实测：旧逻辑在错误文本里看到 "limit" 就直接 raise，
    导致 Stage3 直接报「历史行情缺失」，后面的 akshare 根本没被试。
    """
    import pandas as pd

    from quant_picker.data.providers import ProviderRegistry

    class _RateLimited:
        name = "RateLimited"

        def is_available(self):
            return True

        def fetch_history(self, code, start, end):
            raise RuntimeError("请求频率超限 limit exceeded")

    class _Working:
        name = "Working"

        def is_available(self):
            return True

        def fetch_history(self, code, start, end):
            return pd.DataFrame({"date": pd.to_datetime(["2026-01-02"]), "close": [10.0]})

    reg = ProviderRegistry()
    reg._history = {"RateLimited": _RateLimited(), "Working": _Working()}
    reg.HISTORY_ORDER = ["RateLimited", "Working"]
    reg._load_history_cache = lambda code: None  # type: ignore[assignment]

    df = reg.get_history("600519", timeout=5)
    assert df is not None and not df.empty
    assert float(df["close"].iloc[0]) == 10.0


# ==========================================
# 取数通道（离线：只测纯函数与注册表装配，不联网）
# ==========================================
def test_listing_normalizes_date_and_industry():
    """名录的日期/行业归一化：去分类代码前缀，日期统一 YYYY-MM-DD。"""
    import datetime

    from quant_picker.data.listing import normalize_date, normalize_industry

    assert normalize_date("2001-08-27") == "2001-08-27"
    assert normalize_date("20010827") == "2001-08-27"
    assert normalize_date(datetime.date(2001, 8, 27)) == "2001-08-27"
    assert normalize_date("") is None
    assert normalize_date("nan") is None
    assert normalize_date("不是日期") is None

    assert normalize_industry("C15酒、饮料和精制茶制造业") == "酒、饮料和精制茶制造业"
    assert normalize_industry("J66货币金融服务") == "货币金融服务"
    assert normalize_industry("J 金融业") == "金融业"
    assert normalize_industry("综合") == "综合"
    assert normalize_industry("") is None
    assert normalize_industry("nan") is None


def test_macro_cn_converts_percent_to_decimal():
    """US10Y 各通道都是百分数，必须 /100 才是小数口径。"""
    from quant_picker.data.macro_cn import to_decimal

    assert to_decimal("us10y", 4.94) == pytest.approx(0.0494)
    assert to_decimal("us2y", 4.68) == pytest.approx(0.0468)
    # 非百分比指标保持原值
    assert to_decimal("fed_funds", 4.75) == 4.75
    assert to_decimal("us10y", None) is None


def test_registry_wires_new_provider_kinds():
    """新增 listing / goodwill / macro 三类 provider 与对应取数方法。"""
    from quant_picker.data.providers import ProviderRegistry

    reg = ProviderRegistry()
    assert reg.LISTING_ORDER[0] == "SinaListing"
    assert reg.GOODWILL_ORDER[0] == "SinaGoodwill"
    # US10Y 取值顺序：bond_zh_us_rate -> FRED api -> FRED fredgraph
    assert reg.MACRO_ORDER[:3] == ["akshare-bond", "fred-api", "fred"]
    for name in ("get_listing", "get_goodwill_to_equity", "get_us10y"):
        assert callable(getattr(reg, name))


def test_settings_expose_new_screening_env_items(monkeypatch):
    """Settings 新增 pe_ratio / max_per_industry / enrich_limit 三项环境变量。"""
    from quant_picker.config import Settings

    monkeypatch.setenv("QUANT_PE_RATIO", "0.5")
    monkeypatch.setenv("QUANT_MAX_PER_INDUSTRY", "3")
    monkeypatch.setenv("QUANT_ENRICH_LIMIT", "42")
    settings = Settings.from_env()
    assert settings.pe_ratio == 0.5
    assert settings.max_per_industry == 3
    assert settings.enrich_limit == 42

    default = Settings()
    assert default.pe_ratio == 0.8
    assert default.max_per_industry == 1
    assert default.enrich_limit == 500


def test_goodwill_returns_none_for_unsupported_code():
    """不支持的代码前缀直接返回 None，不编造数值（不联网）。"""
    from quant_picker.data.goodwill import get_goodwill_to_equity

    assert get_goodwill_to_equity("400001") is None
    assert get_goodwill_to_equity("abc") is None


def test_universe_maps_csrc_industry_to_sw_l1():
    """证监会行业名（含 Baostock 全市场行业名录口径）能映射到申万一级。"""
    from quant_picker.data.universe import sw_l1

    assert sw_l1("酒、饮料和精制茶制造业") == "食品饮料"
    assert sw_l1("货币金融服务") == "银行"
    assert sw_l1("计算机、通信和其他电子设备制造业") == "电子"
    assert sw_l1("铁路、船舶、航空航天和其他运输设备制造业") == "国防军工"
    assert sw_l1("橡胶和塑料制品业") == "基础化工"
    assert sw_l1(None) == "未知"


# ==========================================
# 产业阶段判定（规则引擎）
# ==========================================
def test_stage1_hits_on_capex_intensity():
    """资本开支强度 > 20% 命中 Stage1（稀缺期）。"""
    from quant_picker.analysis.stage_classifier import classify_stage

    r = classify_stage(
        fundamentals={"capex": 30e8, "revenue": 100e8, "capex_intensity": 0.30},
        industry="专用设备制造业",
    )
    assert r["stage_id"] == 1
    assert any("capex/rev" in e for e in r["evidence"])


def test_stage1_hits_on_scarcity_industry_keyword():
    """行业关键词（包含匹配，不要求全等）能命中 Stage1。"""
    from quant_picker.analysis.stage_classifier import classify_stage

    r = classify_stage(fundamentals={}, industry="有色金属矿采选业")
    assert r["stage_id"] == 1
    assert any("稀缺赛道" in e for e in r["evidence"])


def test_stage1_not_triggered_by_electrical_equipment():
    """申万「电力设备」= 电气机械（家电等），不能被当成稀缺赛道。

    关键词只写「电力」会误判海尔智家这类家电公司，改为证监会门类全称「电力、热力」。
    """
    from quant_picker.analysis.stage_classifier import classify_stage

    r = classify_stage(
        fundamentals={"rev_growth": 0.01, "labor_cost_growth": 0.05},
        industry="电气机械和器材制造业",
        # 申万一级「电力设备」也会一起参与匹配
        notes_text="海尔智家电气机械和器材制造业 电力设备",
    )
    assert not any("稀缺赛道" in e for e in r["evidence"])
    assert r["stage_id"] == 3
    assert r["confidence"] == 0.2


def test_stage3_hits_with_proxy_fields():
    """代理口径下 Stage3 能真的命中（营收增速跑赢人工成本 + 兑现证据）。"""
    from quant_picker.analysis.stage_classifier import classify_stage

    r = classify_stage(
        fundamentals={
            "rev_growth": 0.12,
            "labor_cost_growth": 0.05,
            "net_profit": 20e8,
            "ocf": 25e8,
            "cash_conversion": 1.25,
        },
        industry="通用设备制造业",
    )
    assert r["stage_id"] == 3
    assert r["confidence"] > 0.2
    # 用了代理口径要标出来
    assert r["inputs_degraded"]["headcount_growth"] is True
    assert r["inputs_degraded"]["outcome_based_rev"] is True


def test_stage_reports_checked_conditions_when_nothing_hits():
    """没命中时也要留下「已评估但未命中」的过程，不能只给一句没命中。"""
    from quant_picker.analysis.stage_classifier import classify_stage

    r = classify_stage(
        fundamentals={
            "capex": 1e8,
            "revenue": 100e8,
            "capex_intensity": 0.01,
            "rev_growth": 0.02,
            "labor_cost_growth": 0.05,
            "net_profit": 10e8,
            "ocf": 8e8,
            "fcf": 5e8,
        },
        industry="酒、饮料和精制茶制造业",
    )
    assert r["stage_id"] == 3
    assert r["confidence"] == 0.2
    assert r["checked_conditions"], "应记录未命中条件"
    assert any("capex/rev" in c for c in r["checked_conditions"])
    assert any("营收增速" in c for c in r["checked_conditions"])


def test_stage_inputs_availability_counts_proxy_as_available():
    """代理证据可判定时，outcome_based_rev 不应再显示为纯缺失。"""
    from quant_picker.analysis.stage_classifier import classify_stage

    r = classify_stage(
        fundamentals={"net_profit": 10e8, "ocf": 12e8, "fcf": 1e8},
        industry="通用设备制造业",
    )
    assert r["inputs_available"]["outcome_based_rev"] is True


def test_stage_inputs_channel_reads_sina_statements():
    """stage_inputs 通道：从新浪三大报表取营收/资本开支/合同负债/人工成本。"""
    from quant_picker.data import stage_inputs

    assert hasattr(stage_inputs, "fetch_stage_inputs")
    assert hasattr(stage_inputs, "get_stage_inputs")
    # 纯函数：报告期对齐与去年同期推算
    assert stage_inputs._prior_year_period("20260930") == "20250930"
    assert stage_inputs._prior_year_period("坏数据") is None
    assert stage_inputs._prefixed("600519") == "sh600519"
    assert stage_inputs._prefixed("000001") == "sz000001"
    assert stage_inputs._prefixed("400001") is None


def test_staff_channel_reads_public_employee_count():
    """员工人数通道：东财 F10「经营分析」STAFF_NUM（年报/半年报披露值）。"""
    from quant_picker.data import staff

    assert hasattr(staff, "fetch_staff_detail")
    assert hasattr(staff, "get_staff_detail")
    # 纯函数：去年同期换算与市场前缀
    assert staff._same_period_last_year("2025-12-31") == "2024-12-31"
    assert staff._same_period_last_year("2026-06-30") == "2025-06-30"
    assert staff._market_prefix("600519") == "SH"
    assert staff._market_prefix("000001") == "SZ"
    assert staff._market_prefix("400001") == "BJ"
    assert staff._norm_code("600519") == "600519"


def test_stage_headcount_prefers_public_source_over_proxy():
    """人员增速有公开披露值时，不应标成代理口径。"""
    from quant_picker.analysis.stage_classifier import classify_stage

    measured = classify_stage(
        fundamentals={
            "rev_growth": 0.05,
            "headcount_growth": 0.01,
            "headcount_source": "eastmoney:F10_OperationsRequired(STAFF_NUM)",
            "labor_cost_growth": 0.09,
            "net_profit": 10e8,
            "ocf": 12e8,
        },
        industry="通用设备制造业",
    )
    assert measured["inputs_degraded"]["headcount_growth"] is False
    assert any("人员增速" in e for e in measured["evidence"])

    proxied = classify_stage(
        fundamentals={
            "rev_growth": 0.05,
            "headcount_growth": 0.09,
            "headcount_source": "proxy:labor_cost",
            "net_profit": 10e8,
            "ocf": 12e8,
        },
        industry="通用设备制造业",
    )
    assert proxied["inputs_degraded"]["headcount_growth"] is True


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
