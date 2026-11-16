"""应用层单元测试：存储 / 鉴权 / 因子面板适配 / 回测。

与 ``tests/test_core.py`` 一起构成离线测试套件（不联网、不调用 LLM）。
"""

from __future__ import annotations

import os
import tempfile

import pandas as pd
import pytest

os.environ.setdefault("QUANT_CACHE_DIR", tempfile.mkdtemp(prefix="qp_app_tests_"))

from quant_picker.app import auth, research, storage  # noqa: E402


# ==========================================
# fixtures
# ==========================================
@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANT_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("QUANT_PLATFORM_DB", str(tmp_path / "platform.db"))
    storage._INITIALISED.clear()
    storage.init_schema()
    return storage


@pytest.fixture()
def reports():
    return [
        {
            "ticker": "600096",
            "name": "云天化",
            "metrics": {
                "price": 25.01,
                "pe_ttm": 10.98,
                "pb": 1.8,
                "debt_ratio": 0.476,
                "roe_3yr": 0.2457,
                "fcf": 1.2,
                "rev_growth": 0.08,
                "revenue": 1.0e9,
                "total_mv": 4.0e9,
                "net_profit": 3.6e8,
            },
        },
        {
            "ticker": "600066",
            "name": "宇通客车",
            "metrics": {
                "price": 24.5,
                "pe_ttm": 15.0,
                "pb": 2.2,
                "debt_ratio": 0.40,
                "roe_3yr": 0.12,
                "fcf": 0.8,
                "rev_growth": 0.03,
                "revenue": 8.0e8,
                "total_mv": 6.0e9,
                "net_profit": 4.0e8,
            },
        },
    ]


# ==========================================
# 存储
# ==========================================
def test_create_and_get_user(store):
    user_id = store.create_user("alice", auth.hash_password("secret123"), "a@b.c")
    assert user_id > 0
    user = store.get_user_by_username("alice")
    assert user is not None
    assert user["email"] == "a@b.c"
    assert user["role"] == "user"
    assert user["token_version"] == 1


def test_username_is_unique(store):
    store.create_user("bob", auth.hash_password("secret123"))
    with pytest.raises(Exception):
        store.create_user("bob", auth.hash_password("secret123"))


def test_bump_token_version(store):
    user_id = store.create_user("carol", auth.hash_password("secret123"))
    assert store.bump_token_version(user_id) == 2


def test_strategy_lifecycle(store):
    store.create_user("dave", auth.hash_password("secret123"))
    strategy_id = store.create_strategy(
        owner_id=1,
        name="我的策略",
        code="def initialize(context):\n    pass\n",
        manifest={"apiVersion": "2"},
    )
    row = store.get_strategy(strategy_id)
    assert row is not None
    assert row["manifest"] == {"apiVersion": "2"}
    assert len(store.list_strategy_versions(strategy_id)) == 1

    store.update_strategy(strategy_id, owner_id=1, code="def initialize(context):\n    pass\n# v2\n")
    versions = store.list_strategy_versions(strategy_id)
    assert len(versions) == 2
    assert versions[0]["version_no"] == 2


def test_strategy_slug_uniqueness(store):
    store.create_user("erin", auth.hash_password("secret123"))
    store.create_strategy(owner_id=1, name="同名", code="x")
    store.create_strategy(owner_id=1, name="同名", code="x")
    slugs = [s["slug"] for s in store.list_strategies(owner_id=1)]
    assert len(set(slugs)) == 2


def test_public_strategy_visible_to_others(store):
    store.create_user("f1", auth.hash_password("secret123"))
    store.create_user("f2", auth.hash_password("secret123"))
    store.create_strategy(owner_id=1, name="公开的", code="x", visibility="public")
    store.create_strategy(owner_id=1, name="私有的", code="x", visibility="private")
    visible = store.list_strategies(owner_id=2, include_public=True)
    names = {s["name"] for s in visible}
    assert "公开的" in names
    assert "私有的" not in names


def test_run_lifecycle(store):
    store.create_user("gina", auth.hash_password("secret123"))
    run_id = store.create_run("backtest", owner_id=1, params={"a": 1})
    assert store.get_run(run_id)["status"] == "queued"
    store.update_run(run_id, status="done", result={"x": 1})
    row = store.get_run(run_id)
    assert row["status"] == "done"
    assert row["result"] == {"x": 1}
    assert row["finished_at"] is not None


# ==========================================
# 鉴权
# ==========================================
def test_password_roundtrip():
    stored = auth.hash_password("secret123")
    assert auth.verify_password("secret123", stored) is True
    assert auth.verify_password("wrong", stored) is False


def test_password_hash_is_salted():
    assert auth.hash_password("secret123") != auth.hash_password("secret123")


def test_password_too_short():
    with pytest.raises(ValueError):
        auth.hash_password("123")


def test_verify_rejects_garbage():
    assert auth.verify_password("secret123", "not-a-hash") is False
    assert auth.verify_password("secret123", None) is False
    assert auth.verify_password("secret123", "pbkdf2_sha256$x$y$z") is False


def test_token_roundtrip():
    token = auth.issue_token(7, "alice", "admin", 3)
    payload = auth.decode_token(token)
    assert payload["sub"] == "7"
    assert payload["username"] == "alice"
    assert payload["role"] == "admin"
    assert payload["tv"] == 3


def test_token_rejects_tampered_signature():
    token = auth.issue_token(7, "alice", "admin", 1)
    with pytest.raises(auth.AuthError):
        auth.decode_token(token[:-2] + "xy")


def test_token_rejects_malformed():
    with pytest.raises(auth.AuthError):
        auth.decode_token("a.b")
    with pytest.raises(auth.AuthError):
        auth.decode_token("")


def test_expired_token_rejected():
    token = auth.issue_token(7, "alice", "admin", 1, ttl_seconds=-10)
    with pytest.raises(auth.AuthError):
        auth.decode_token(token)


def test_bearer_parsing():
    assert auth.bearer_from_header("Bearer abc123") == "abc123"
    assert auth.bearer_from_header("bearer abc123") == "abc123"
    assert auth.bearer_from_header("Basic abc") is None
    assert auth.bearer_from_header(None) is None


# ==========================================
# 因子面板适配
# ==========================================
def test_build_factor_panel_shape(reports):
    panel = research.build_factor_panel(reports)
    assert list(panel.index) == ["600096", "600066"]
    assert panel.shape[0] == 2
    assert "shareholder_equity" in panel.columns


def test_shareholder_equity_derived_from_pb(reports):
    panel = research.build_factor_panel(reports)
    expected = 4.0e9 / 1.8
    assert float(panel.loc["600096", "shareholder_equity"]) == pytest.approx(expected, rel=1e-9)


def test_total_debt_derived_from_debt_ratio(reports):
    panel = research.build_factor_panel(reports)
    equity = 4.0e9 / 1.8
    expected = 0.476 / (1 - 0.476) * equity
    assert float(panel.loc["600096", "total_debt"]) == pytest.approx(expected, rel=1e-9)


def test_free_cash_flow_scales_by_shares(reports):
    panel = research.build_factor_panel(reports)
    shares = 4.0e9 / 25.01
    assert float(panel.loc["600096", "free_cash_flow"]) == pytest.approx(1.2 * shares, rel=1e-9)


def test_earnings_yield_prefers_net_profit_over_market_cap(reports):
    panel = research.build_factor_panel(reports)
    # 有净利润时直接用 net_profit / total_mv = 3.6e8 / 4.0e9 = 0.09
    assert float(panel.loc["600096", "earnings_yield"]) == pytest.approx(0.09, rel=1e-6)


def test_earnings_yield_falls_back_to_roe_over_pb_without_profit():
    panel = research.build_factor_panel(
        [
            {
                "ticker": "X",
                "metrics": {"roe_3yr": 0.2, "pb": 2.0, "total_mv": None, "net_profit": None},
            }
        ]
    )
    assert float(panel.loc["X", "earnings_yield"]) == pytest.approx(0.1, rel=1e-9)


def test_missing_metrics_do_not_crash():
    panel = research.build_factor_panel([{"ticker": "X", "metrics": {}}])
    assert pd.isna(panel.loc["X", "close"])
    assert pd.isna(panel.loc["X", "shareholder_equity"])


def test_empty_reports_give_empty_panel():
    assert research.build_factor_panel([]).empty


# ==========================================
# 回测
# ==========================================
@pytest.fixture()
def histories():
    dates = pd.date_range("2026-01-01", periods=40, freq="D").strftime("%Y-%m-%d").tolist()
    return {
        "600096": pd.DataFrame(
            {"date": dates, "close": [20 + i * 0.15 for i in range(40)], "volume": [1e6] * 40}
        ),
        "600066": pd.DataFrame(
            {"date": dates, "close": [30 - i * 0.20 for i in range(40)], "volume": [1e6] * 40}
        ),
    }


def test_backtest_enters_and_exits_on_sell_zone(histories):
    dates = histories["600096"]["date"].tolist()
    # 600096 收盘价 20.0 起、每根 +0.15；as_of 锚在第 10 根（21.5），
    # 之后的前瞻 bar 是 21.65, 21.80, 21.95 ...
    result = research.backtest_selection(
        [
            {
                "ticker": "600096",
                "buy_zone": {"low": 21.0, "high": 23.0},
                "sell_zone": {"low": 21.6, "high": 21.9},
                "stop_loss": 20.5,
            }
        ],
        histories,
        as_of=dates[10],
        holding_days=20,
    )
    assert result["resultStatus"] == "completed"
    assert len(result["trades"]) == 1
    trade = result["trades"][0]
    assert trade["exitReason"] == "sell_zone"
    assert trade["entryPrice"] == pytest.approx(21.65, abs=0.01)
    assert trade["exitPrice"] == pytest.approx(21.80, abs=0.01)


def test_backtest_uses_future_bars_not_past_ones(histories):
    """回归：回测只能看选股日之后的走势，不能用之前的历史冒充。"""
    dates = histories["600096"]["date"].tolist()
    result = research.backtest_selection(
        [
            {
                "ticker": "600096",
                "buy_zone": {"low": 21.0, "high": 23.0},
                "sell_zone": {"low": 99.0, "high": 100.0},
                "stop_loss": 20.5,
            }
        ],
        histories,
        as_of=dates[10],
        holding_days=20,
    )
    trade = result["trades"][0]
    # 锚点当天收盘 21.5，第一根前瞻 bar 是 21.65 —— 不是 21.5 也不是更早
    assert trade["entryPrice"] > 21.5
    assert trade["entryPrice"] == pytest.approx(21.65, abs=0.01)


def test_backtest_stop_loss_triggers(histories):
    dates = histories["600066"]["date"].tolist()
    # 600066 收盘价 30.0 起、每根 -0.2；as_of 锚在第 10 根（28.0），
    # 之后前瞻 bar 是 27.8, 27.6, 27.4, 27.2, 27.0 ...
    result = research.backtest_selection(
        [
            {
                "ticker": "600066",
                "buy_zone": {"low": 27.5, "high": 28.5},
                "sell_zone": {"low": 90.0, "high": 95.0},
                "stop_loss": 27.0,
            }
        ],
        histories,
        as_of=dates[10],
        holding_days=20,
    )
    assert result["trades"][0]["exitReason"] == "stop_loss"
    assert result["trades"][0]["exitPrice"] == pytest.approx(27.0, abs=0.01)


def test_backtest_skips_when_price_outside_buy_zone(histories):
    dates = histories["600066"]["date"].tolist()
    result = research.backtest_selection(
        [
            {
                "ticker": "600066",
                "buy_zone": {"low": 1.0, "high": 2.0},
                "sell_zone": {"low": 3.0, "high": 4.0},
                "stop_loss": 0.5,
            }
        ],
        histories,
        as_of=dates[10],
        holding_days=20,
    )
    assert result["resultStatus"] == "no_trades"
    assert result["skipped"][0]["reason"] == "价格未进入买入区间"


def test_backtest_missing_history_is_skipped(histories):
    result = research.backtest_selection(
        [{"ticker": "999999", "buy_zone": {"low": 1, "high": 2}, "sell_zone": {}, "stop_loss": 0.5}],
        histories,
    )
    assert result["skipped"][0]["reason"] == "历史行情缺失"


def test_backtest_metrics_shape(histories):
    dates = histories["600096"]["date"].tolist()
    result = research.backtest_selection(
        [
            {
                "ticker": "600096",
                "buy_zone": {"low": 21.0, "high": 23.0},
                "sell_zone": {"low": 21.6, "high": 21.9},
                "stop_loss": 20.5,
            }
        ],
        histories,
        as_of=dates[10],
        holding_days=20,
    )
    metrics = result["metrics"]
    for key in ("totalReturn", "sharpeRatio", "maxDrawdown", "winRate", "profitFactor", "totalTrades"):
        assert key in metrics
    assert result["costModel"] == {"commission": 0.0005, "slippage": 0.0005}


# ==========================================
# 前瞻收益的时点方向（回归）
# ==========================================
def test_forward_returns_look_forward_not_backward():
    """回归：前瞻收益必须从锚点往后取，往回数是未来函数缺失时的静默错位。"""
    dates = pd.date_range("2026-01-01", periods=10, freq="D").strftime("%Y-%m-%d").tolist()
    frame = pd.DataFrame({"date": dates, "close": [10.0, 11.0, 12.0, 13.0, 14.0,
                                                    15.0, 16.0, 17.0, 18.0, 19.0]})
    histories = {"X": frame}
    # as_of = 第 4 根（收盘 14.0），持有 3 天 -> 17.0/14.0 - 1
    out = research._forward_returns_from_histories(histories, ["X"], dates[4], 3)
    assert out["X"] == pytest.approx(17.0 / 14.0 - 1.0, rel=1e-9)


def test_forward_returns_without_as_of_uses_last_window():
    dates = pd.date_range("2026-01-01", periods=10, freq="D").strftime("%Y-%m-%d").tolist()
    frame = pd.DataFrame({"date": dates, "close": [10.0, 11.0, 12.0, 13.0, 14.0,
                                                    15.0, 16.0, 17.0, 18.0, 19.0]})
    out = research._forward_returns_from_histories({"X": frame}, ["X"], None, 3)
    # 最后 4 根：16.0 -> 19.0
    assert out["X"] == pytest.approx(19.0 / 16.0 - 1.0, rel=1e-9)


def test_forward_returns_skips_when_no_future_data():
    dates = pd.date_range("2026-01-01", periods=5, freq="D").strftime("%Y-%m-%d").tolist()
    frame = pd.DataFrame({"date": dates, "close": [1.0, 2.0, 3.0, 4.0, 5.0]})
    out = research._forward_returns_from_histories({"X": frame}, ["X"], dates[4], 20)
    assert out == {}
