"""用户策略作为选股流水线第 4 道关卡的集成测试（离线，不联网）。"""

from __future__ import annotations

import os
import tempfile

import pandas as pd
import pytest

os.environ.setdefault("QUANT_CACHE_DIR", tempfile.mkdtemp(prefix="qp_gate_"))

from quant_picker.pipeline import QuantPickerPipeline  # noqa: E402
from quant_picker.schemas import MacroSnapshot  # noqa: E402

# Stage1 的动态 PE 门槛是「PE < 中位数 × 0.8」，中位数自身永远过不了。
# 所以要用 6 只（3 只便宜 3 只贵）造出中位数，让 3 只便宜的通过；
# 且这 3 只分属不同行业，避免 Stage2 的「每行业限额」把它们砍掉。
SURVIVORS = ["000568", "600690", "601088"]
CHEAP = ["000568", "600690", "601088"]
EXPENSIVE = ["600519", "000001", "600036"]
CODES = SURVIVORS + EXPENSIVE

INDUSTRIES = {
    "000568": "化学原料和化学制品制造业",
    "600690": "专用设备制造业",
    "601088": "煤炭开采和洗选业",
    "600519": "酒、饮料和精制茶制造业",
    "000001": "货币金融服务",
    "600036": "货币金融服务",
}

# 策略：只在 000568 上买入（其它票不碰）-> 过滤后应只剩 000568
STRATEGY_BUY_000568 = """
def initialize(context):
    context.set_universe(["000568.SZ"])
    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])
    context.set_warmup(20)


def handle_data(context, data):
    order_target_percent("000568.SZ", 0.6, reason="user strategy buys 000568")
"""

# 策略：全买
STRATEGY_BUY_ALL = """
def initialize(context):
    context.set_universe(["000568.SZ", "600690.SH", "601088.SH"])
    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])


def handle_data(context, data):
    for code in ("000568.SZ", "600690.SH", "601088.SH"):
        order_target_percent(code, 0.3, reason="user strategy buys all")
"""


def _universe() -> pd.DataFrame:
    rows = []
    for index, code in enumerate(CODES):
        cheap = code in CHEAP
        rows.append(
            {
                "code": code,
                "name": f"标的{code}",
                "industry": INDUSTRIES[code],
                "sw_l1": INDUSTRIES[code],
                "price": 20.0 + index,
                # 便宜的 3 只 PE=1，贵的 3 只 PE=10 -> 中位数 5.5，阈值 4.4
                "pe_ttm": 1.0 if cheap else 10.0,
                "pb": 1.5,
                "roe_3yr": 0.18,
                "debt_ratio": 0.40,
                "goodwill_to_equity": 0.02,
                "dividend_yield": 0.02,
                "fcf": 1.0,
                "total_mv": 1.0e10,
                "list_date": "20000101",
                "list_days": 9000,
                "is_st": False,
                "suspended": False,
                "main_outflow_5d_ratio": 0.001,
                "foreign_debt_ratio": 0.05,
                "score": 1.0 + index,
            }
        )
    return pd.DataFrame(rows)


def _histories() -> dict:
    dates = pd.date_range("2024-01-01", periods=260, freq="D")
    out = {}
    for index, code in enumerate(CODES):
        base = 20.0 + index
        closes = [base + i * 0.05 for i in range(len(dates))]
        out[code] = pd.DataFrame(
            {
                "date": dates,
                "open": closes,
                "high": [c * 1.01 for c in closes],
                "low": [c * 0.99 for c in closes],
                "close": closes,
                "volume": [1_000_000] * len(closes),
            }
        )
    return out


def _macro() -> MacroSnapshot:
    return MacroSnapshot(
        us10y=0.04,
        gpr_index=100.0,
        gpr_percentile=40.0,
        eu_spread_bp=80.0,
        pizzint_level=0,
        pizzint_jumped=False,
        huaqiangbei_divergence=False,
        industry="",
        missing=[],
    )


def _pipeline() -> QuantPickerPipeline:
    pipeline = QuantPickerPipeline()
    pipeline.universe = _universe()
    pipeline.histories_override = _histories()
    pipeline.macro_override = _macro()
    return pipeline


# ==========================================
def test_screen_without_user_strategy_has_no_stage4():
    screen = _pipeline().screen(enrich_limit=50)
    stage4 = screen.get("stage4") or {}
    assert stage4.get("enabled") is False
    assert list(screen.get("codes") or []) == SURVIVORS


def test_user_strategy_filter_keeps_only_strategy_held_codes():
    screen = _pipeline().screen(
        enrich_limit=50,
        user_strategy_code=STRATEGY_BUY_000568,
        user_strategy_mode="filter",
        user_strategy_name="只买 000568",
    )
    stage4 = screen["stage4"]
    assert stage4["enabled"] is True
    assert stage4["mode"] == "filter"
    assert stage4["universe"] == ["000568.SZ"]
    assert screen["codes"] == ["000568"]
    assert stage4["dropped"]
    assert "000568" in stage4["selected"]
    # 策略权重应被记录
    assert stage4["weights"]["000568.SZ"] > 0


def test_user_strategy_weight_mode_keeps_all_codes():
    screen = _pipeline().screen(
        enrich_limit=50,
        user_strategy_code=STRATEGY_BUY_ALL,
        user_strategy_mode="weight",
        user_strategy_name="全买",
    )
    stage4 = screen["stage4"]
    assert stage4["enabled"] is True
    # weight 模式不剔除候选
    assert list(screen["codes"]) == SURVIVORS
    assert stage4["dropped"] == []
    assert len(stage4["weights"]) == 3


def test_broken_user_strategy_does_not_break_screening():
    screen = _pipeline().screen(
        enrich_limit=50,
        user_strategy_code="def initialize(context):\n    open('/etc/passwd').read()\n",
        user_strategy_mode="filter",
        user_strategy_name="坏策略",
    )
    stage4 = screen["stage4"]
    # 沙箱拦住危险代码 -> 回退到原逻辑，候选不丢
    assert stage4["enabled"] is False
    assert list(screen["codes"]) == SURVIVORS
    assert any("用户策略" in note for note in screen["notes"])


def test_strategy_signal_evaluation_reports_weights():
    from quant_picker.app import runtime as app_runtime

    evaluated = app_runtime.evaluate_strategy_signals(
        STRATEGY_BUY_000568, _histories()
    )
    signals = evaluated["signals"]
    assert "000568.SZ" in signals
    assert signals["000568.SZ"]["action"] == "buy"
    assert signals["000568.SZ"]["weight"] > 0
    assert signals["000568.SZ"]["reason"] == "user strategy buys 000568"


def test_strategy_universe_is_readable():
    from quant_picker.app import runtime as app_runtime

    assert app_runtime.strategy_universe(STRATEGY_BUY_000568) == ["000568.SZ"]
    assert app_runtime.has_history(_histories(), "000568.SZ") is True
    assert app_runtime.has_history(_histories(), "999999.SH") is False


# ==========================================
# 符号归一化（回归）
# ==========================================
def test_normalize_symbol_strips_exchange_suffix():
    """策略按 000568.SZ 报持仓，内核按 000568 报候选，对账前必须归一化。"""
    from quant_picker.app import runtime as app_runtime

    assert app_runtime.normalize_symbol("000568.SZ") == "000568"
    assert app_runtime.normalize_symbol("600690.SH") == "600690"
    assert app_runtime.normalize_symbol("000568") == "000568"
    assert app_runtime.normalize_symbol("") == ""


class _Alloc:
    """最小 allocation 替身（runner 只用到 ticker / weight）。"""

    def __init__(self, ticker: str, weight: float) -> None:
        self.ticker = ticker
        self.weight = weight
        self.expected_volatility = 0.2
        self.risk_parity_contribution = 0.5


def test_strategy_weights_override_allocations_by_bare_code():
    """回归：策略权重键是规范符号，配置项是纯代码，命中不了就等于没生效。"""
    from quant_picker.web import runner

    allocations = [_Alloc("000568", 0.5), _Alloc("600690", 0.5)]
    out = runner._apply_strategy_weights(allocations, {"000568.SZ": 0.6, "600690.SH": 0.4})
    assert out[0].weight == pytest.approx(0.6)
    assert out[1].weight == pytest.approx(0.4)


def test_strategy_weights_ignore_uncovered_allocations():
    from quant_picker.web import runner

    allocations = [_Alloc("000568", 0.5), _Alloc("600690", 0.5)]
    out = runner._apply_strategy_weights(allocations, {"000568.SZ": 1.0})
    assert out[0].weight == pytest.approx(1.0)
    assert out[1].weight == pytest.approx(0.0)


def test_strategy_weights_without_match_keep_original():
    from quant_picker.web import runner

    allocations = [_Alloc("000568", 0.5)]
    out = runner._apply_strategy_weights(allocations, {"999999.SZ": 1.0})
    assert out[0].weight == pytest.approx(0.5)


# ==========================================
# API 契约
# ==========================================
def test_api_rejects_unknown_strategy_mode(monkeypatch):
    import json

    from quant_picker.web import api

    monkeypatch.setattr(api.runner, "start_run", lambda params: "task-x")
    resp = api.create_run(api.RunRequest(strategy_id=1, strategy_mode="bogus"))
    assert resp.status_code == 400
    body = json.loads(resp.body.decode("utf-8"))
    assert body["error"]["code"] == "invalid_params"


def test_api_rejects_strategy_with_mode_off(monkeypatch):
    import json

    from quant_picker.web import api

    monkeypatch.setattr(api.runner, "start_run", lambda params: "task-x")
    resp = api.create_run(api.RunRequest(strategy_id=1, strategy_mode="off"))
    assert resp.status_code == 400
    body = json.loads(resp.body.decode("utf-8"))
    assert body["error"]["code"] == "invalid_params"


def test_api_passes_strategy_params_to_runner(monkeypatch):
    from quant_picker.web import api

    captured = {}

    def fake_start(params):
        captured["params"] = params
        return "task-x"

    monkeypatch.setattr(api.runner, "start_run", fake_start)
    resp = api.create_run(api.RunRequest(strategy_id=7, strategy_mode="weight"))
    assert resp.status_code == 202
    assert captured["params"].strategy_id == 7
    assert captured["params"].strategy_mode == "weight"


# ==========================================
# 前端接线（静态契约）
# ==========================================
def test_frontend_exposes_strategy_gate_controls():
    """策略把关控件属于「AI 策略平台」这个 app，页面是 platform.html。"""
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "src" / "quant_picker" / "web" / "static"
    html = (static / "platform.html").read_text(encoding="utf-8")
    js = (static / "platform.js").read_text(encoding="utf-8")

    assert 'id="screen-strategy"' in html
    assert 'id="screen-mode"' in html
    assert 'id="view-screener"' in html
    assert "strategy_id" in js
    assert "strategy_mode" in js
    # 平台页自己发请求跑策略选股，不经过防守型的运行台
    assert "apiFull('/api/run'" in js


def test_defensive_app_has_no_strategy_gate():
    """防守型看板不接用户策略：控件与提交参数都不该出现。"""
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "src" / "quant_picker" / "web" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")

    assert "run-strategy" not in html
    assert "strategy_mode" not in js
    assert "strategy_id" not in js
    assert "Stage4 用户策略把关" not in js
    assert "strategyWeight" not in js

