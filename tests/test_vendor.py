"""蒸馏能力（vendor）的回归测试。

覆盖两件事：
1. 因子引擎（qd_factors）可用——目录、IC、因子计算；
2. 策略契约层与沙箱（qd_strategy）可用——编译、manifest、**危险代码必须被拦**。

沙箱强度是安全属性，这里逐条钉住，回归时不允许放宽。
"""

from __future__ import annotations

import pytest

from quant_picker.vendor import qd_factors, qd_strategy  # noqa: F401


# ==========================================
# qd_factors
# ==========================================
def test_factor_catalog_populated():
    factors = qd_factors.list_factors()
    assert len(factors) >= 56
    ids = {row["factor_id"] for row in factors}
    for expected in ("momentum", "realized_volatility", "earnings_yield", "free_cash_flow_yield"):
        assert expected in ids


def test_factor_catalog_filtering():
    technical = qd_factors.list_factors(factor_type="technical")
    fundamental = qd_factors.list_factors(factor_type="fundamental")
    assert len(technical) > 0
    assert len(fundamental) > 0
    assert not set(row["factor_id"] for row in technical) & set(
        row["factor_id"] for row in fundamental
    )


def test_information_coefficient_shape():
    result = qd_factors.information_coefficient(
        {"a": 1.0, "b": 2.0, "c": 3.0}, {"a": 0.1, "b": 0.0, "c": -0.1}
    )
    for key in ("ic", "rank_ic", "coverage", "sample_count"):
        assert key in result
    assert result["sample_count"] == 3


def test_compute_factor_on_series():
    import numpy as np
    import pandas as pd

    frame = pd.DataFrame({"close": np.linspace(10.0, 20.0, 120)})
    value = qd_factors.compute_factor("momentum", frame, {"period": 20})
    assert isinstance(value, float)
    assert value == value  # not NaN


def test_technical_indicators_available():
    assert hasattr(qd_factors, "calculate_indicators") or hasattr(
        qd_factors, "calculate_rsi"
    )


def test_robustness_statistics_available():
    for name in ("deflated_sharpe", "probability_of_backtest_overfitting"):
        assert hasattr(qd_factors, name), f"缺少稳健性统计函数: {name}"


def test_walk_forward_plan_available():
    assert hasattr(qd_factors, "build_walk_forward_plan")


# ==========================================
# qd_strategy
# ==========================================
GOOD_STRATEGY = '''
def initialize(context):
    context.set_universe(["600519.SH"])
    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])


def handle_data(context, data):
    pass
'''


def test_strategy_compiles():
    program = qd_strategy.compile_strategy_v2(GOOD_STRATEGY)
    manifest = program.manifest
    payload = manifest.metadata() if hasattr(manifest, "metadata") else dict(manifest)
    assert payload["apiVersion"]
    assert payload["strategyType"] in ("cta", "portfolio")
    assert payload["universe"]
    assert payload["subscriptions"]


def test_strategy_manifest_has_expected_keys():
    program = qd_strategy.compile_strategy_v2(GOOD_STRATEGY)
    payload = program.manifest.metadata()
    for key in (
        "apiVersion",
        "codeHash",
        "strategyType",
        "universe",
        "subscriptions",
        "schedules",
        "warmupBars",
        "maxLeverage",
        "directionMode",
    ):
        assert key in payload, f"manifest 缺少 {key}"


def test_strategy_requires_initialize():
    with pytest.raises(qd_strategy.StrategyV2ContractError) as exc:
        qd_strategy.compile_strategy_v2("def handle_data(context, data):\n    pass\n")
    assert "initialize" in str(exc.value)


def test_strategy_requires_handler():
    with pytest.raises(qd_strategy.StrategyV2ContractError):
        qd_strategy.compile_strategy_v2("def initialize(context):\n    pass\n")


@pytest.mark.parametrize(
    "code",
    [
        pytest.param('def initialize(context):\n    open("/etc/passwd").read()\n', id="open"),
        pytest.param('def initialize(context):\n    eval("1+1")\n', id="eval"),
        pytest.param('def initialize(context):\n    exec("x=1")\n', id="exec"),
        pytest.param(
            'def initialize(context):\n    os = __import__("os")\n    os.system("id")\n',
            id="dunder_import",
        ),
        pytest.param(
            'def initialize(context):\n    import subprocess\n    subprocess.run(["id"])\n',
            id="subprocess",
        ),
        pytest.param(
            'def initialize(context):\n    import socket\n    socket.socket()\n', id="socket"
        ),
        pytest.param(
            'def initialize(context):\n    x = type(object).__subclasses__()\n', id="dunder_escape"
        ),
    ],
)
def test_sandbox_blocks_dangerous_code(code):
    """沙箱强度回归：任何一条被放开都算失败。"""
    with pytest.raises(qd_strategy.StrategyV2ContractError):
        qd_strategy.compile_strategy_v2(code)


def test_sandbox_allows_whitelisted_numpy():
    code = (
        "import numpy as np\n\n\n"
        "def initialize(context):\n"
        "    context.set_universe([\"600519.SH\"])\n\n\n"
        "def handle_data(context, data):\n"
        "    arr = np.linspace(0, 1, 10)\n"
    )
    program = qd_strategy.compile_strategy_v2(code)
    assert program.manifest is not None


def test_signals_module_exposes_canonical_actions():
    payload = qd_strategy.signals.__dict__ if hasattr(qd_strategy, "signals") else {}
    assert payload or hasattr(qd_strategy, "StrategySignal")
