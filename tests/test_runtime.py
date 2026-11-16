"""策略运行时（Strategy API V2 兼容内核）的回归测试。

覆盖最关键的三条：**无未来函数**、**目标单不叠加**、**沙箱不放行危险代码**。
全部使用合成行情，不联网、不调 LLM。
"""

from __future__ import annotations

import pandas as pd
import pytest

from quant_picker.app import runtime
from quant_picker.app.runtime import StrategyRuntimeError


def _frames(prices):
    """prices: {code: [收盘价序列]} -> {code: DataFrame[date, open, high, low, close, volume]}"""
    out = {}
    dates = pd.date_range("2026-01-01", periods=len(next(iter(prices.values()))), freq="D")
    for code, series in prices.items():
        closes = [float(x) for x in series]
        out[code] = pd.DataFrame(
            {
                "date": dates,
                "open": closes,
                "high": [c * 1.01 for c in closes],
                "low": [c * 0.99 for c in closes],
                "close": closes,
                "volume": [1e6] * len(closes),
            }
        )
    return out


# 10 根：先涨到 12 再跌回 10
UP_DOWN = [10.0, 11.0, 12.0, 13.0, 12.5, 12.0, 11.5, 11.0, 10.5, 10.0]
FLAT = [10.0] * 12


def test_strategy_runs_and_produces_trades():
    histories = _frames({"600519.SH": UP_DOWN})
    code = (
        "def initialize(context):\n"
        '    context.set_universe(["600519.SH"])\n'
        '    context.subscribe(frequency="1d", fields=["close"])\n'
        "\n"
        "\n"
        "def handle_data(context, data):\n"
        '    frames = data.history(["600519.SH"], 1, "close")\n'
        "    frame = frames['600519.SH']\n"
        "    price = float(frame['close'].iloc[-1])\n"
        "    if price > 11.5:\n"
        '        order_target_percent("600519.SH", 0.5, reason="up")\n'
        "    else:\n"
        '        order_target_percent("600519.SH", 0.0, reason="down")\n'
    )
    result = runtime.run_strategy_backtest(code, histories, initial_capital=1_000_000.0)
    assert result["resultStatus"] == "completed"
    assert result["barCount"] == 10
    assert result["trades"], "应当至少产生一笔交易"
    assert result["equityCurve"] and len(result["equityCurve"]) == 10
    assert result["metrics"]["observationDays"] == 10


def test_orders_fill_at_next_bar_open():
    """回归：第 T 根产生的订单必须在第 T+1 根开盘成交，不能当根成交。"""
    histories = _frames({"600519.SH": UP_DOWN})
    dates = list(histories["600519.SH"]["date"])
    code = (
        "def initialize(context):\n"
        '    context.set_universe(["600519.SH"])\n'
        "\n"
        "\n"
        "def handle_data(context, data):\n"
        '    order_target_percent("600519.SH", 0.5, reason="always")\n'
    )
    result = runtime.run_strategy_backtest(code, histories, initial_capital=1_000_000.0)
    assert result["trades"], "应当有成交"
    first = result["trades"][0]
    # 第一根 bar 收盘后才发出订单，所以最早在第二根 bar 成交
    assert str(first["entryDate"])[:10] == str(dates[1])[:10]
    # 成交价应等于第二根的 open（10 倍滑点）
    expected = float(histories["600519.SH"]["open"].iloc[1]) * (1 + 0.0005)
    assert first["entryPrice"] == pytest.approx(expected, rel=1e-6)


def test_target_orders_do_not_stack():
    """回归：连续两天的目标单不能叠成两笔建仓。"""
    histories = _frames({"600519.SH": UP_DOWN})
    code = (
        "def initialize(context):\n"
        '    context.set_universe(["600519.SH"])\n'
        "\n"
        "\n"
        "def handle_data(context, data):\n"
        '    order_target_percent("600519.SH", 0.5, reason="always")\n'
    )
    result = runtime.run_strategy_backtest(code, histories, initial_capital=1_000_000.0)
    # 目标一直是 50%，理论上只需建仓一次（后续差额小于阈值）
    assert len(result["trades"]) <= 2


def test_trade_pnl_is_a_ratio_not_an_amount():
    """回归：pnl 必须是收益率，不能是收益率×股数。"""
    histories = _frames({"600519.SH": UP_DOWN})
    code = (
        "def initialize(context):\n"
        '    context.set_universe(["600519.SH"])\n'
        "\n"
        "\n"
        "def handle_data(context, data):\n"
        '    order_target_percent("600519.SH", 0.5, reason="always")\n'
    )
    result = runtime.run_strategy_backtest(code, histories, initial_capital=1_000_000.0)
    for trade in result["trades"]:
        assert -1.5 < trade["pnl"] < 1.5, f"pnl 不应是金额：{trade}"
        assert trade["pnl"] == pytest.approx(trade["grossReturn"] - 0.001, abs=1e-4)


def test_equity_curve_reflects_cash_and_position():
    histories = _frames({"600519.SH": FLAT})
    code = (
        "def initialize(context):\n"
        '    context.set_universe(["600519.SH"])\n'
        "\n"
        "\n"
        "def handle_data(context, data):\n"
        '    order_target_percent("600519.SH", 0.5, reason="always")\n'
    )
    result = runtime.run_strategy_backtest(code, histories, initial_capital=1_000_000.0)
    curve = result["equityCurve"]
    assert curve[0] == pytest.approx(1_000_000.0, rel=1e-6)
    # 价平且有成本，净值应略低于本金
    assert curve[-1] < 1_000_000.0


def test_missing_market_data_gives_clear_error():
    histories = _frames({"600519.SH": UP_DOWN})
    code = (
        "def initialize(context):\n"
        '    context.set_universe(["000001.SZ"])\n'
        "\n"
        "\n"
        "def handle_data(context, data):\n"
        "    pass\n"
    )
    with pytest.raises(StrategyRuntimeError) as exc:
        runtime.run_strategy_backtest(code, histories)
    assert exc.value.code == "strategy_no_market_data"


def test_dangerous_code_is_rejected_by_sandbox():
    histories = _frames({"600519.SH": UP_DOWN})
    dangerous = (
        "def initialize(context):\n"
        '    context.set_universe(["600519.SH"])\n'
        '    data = open("/etc/passwd").read()\n'
        "\n"
        "\n"
        "def handle_data(context, data):\n"
        "    pass\n"
    )
    with pytest.raises(StrategyRuntimeError) as exc:
        runtime.run_strategy_backtest(dangerous, histories)
    assert "apiCallInvalid" in exc.value.code or "Unsafe" in exc.value.code


def test_manifest_is_returned():
    histories = _frames({"600519.SH": UP_DOWN})
    code = (
        "def initialize(context):\n"
        '    context.set_universe(["600519.SH"])\n'
        '    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])\n'
        "\n"
        "\n"
        "def handle_data(context, data):\n"
        "    pass\n"
    )
    result = runtime.run_strategy_backtest(code, histories)
    manifest = result["manifest"]
    assert manifest["apiVersion"] == 2
    assert manifest["universe"]["instruments"][0]["symbol"] == "600519.SH"
