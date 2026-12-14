"""Regression tests for akshare 1.20.65 compatibility layer and rotating file logging."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import akshare as ak
import pandas as pd
import pytest

from quant_picker.analysis import regime
from quant_picker.config import PROJECT_ROOT
from quant_picker.data import _akshare_compat as compat
from quant_picker.data import dividend, macro_cn, providers, universe
from quant_picker.logging_setup import _NOISY_LOGGERS, configure_logging
from quant_picker.web import server as web_server


def test_financial_report_sina_supports_new_and_legacy_signatures(monkeypatch):
    seen = []

    def new_report(symbol: str = "sh600600", indicator: str = "资产负债表"):
        seen.append(("new", symbol, indicator))
        return pd.DataFrame([{"报告日": "20251231", "商誉": 0.0}])

    monkeypatch.setattr(ak, "stock_financial_report_sina", new_report)
    df_new = compat.fetch_financial_report_sina("000001", "资产负债表")
    assert len(df_new) == 1
    assert seen[-1] == ("new", "sz000001", "资产负债表")

    def legacy_report(stock: str, symbol: str):
        seen.append(("legacy", stock, symbol))
        return pd.DataFrame([{"报告日": "20251231", "商誉": 0.0}])

    monkeypatch.setattr(ak, "stock_financial_report_sina", legacy_report)
    df_old = compat.fetch_financial_report_sina("sh600519", "现金流量表")
    assert len(df_old) == 1
    assert seen[-1] == ("legacy", "sh600519", "现金流量表")


def test_zh_a_hist_falls_back_to_tencent_and_normalizes_columns(monkeypatch):
    def fail_em(**kwargs):
        raise RuntimeError("Push2RateLimitError: blocked")

    def fake_tx(symbol: str, start_date: str, end_date: str, adjust: str = ""):
        assert symbol == "sz000001"
        assert adjust == "qfq"
        return pd.DataFrame(
            [
                {
                    "date": "2026-04-02",
                    "open": 10.2,
                    "close": 10.5,
                    "high": 10.6,
                    "low": 10.1,
                    "volume": 2000.0,
                    "turnover": 0.015,
                    "amount": 2100000.0,
                },
                {
                    "date": "2026-04-01",
                    "open": 10.0,
                    "close": 10.0,
                    "high": 10.2,
                    "low": 9.9,
                    "volume": 1500.0,
                    "turnover": 0.012,
                    "amount": 1500000.0,
                },
            ]
        )

    monkeypatch.setattr(ak, "stock_zh_a_hist_em", fail_em, raising=False)
    monkeypatch.delattr(ak, "stock_zh_a_hist", raising=False)
    monkeypatch.setattr(ak, "stock_zh_a_hist_tx", fake_tx, raising=False)

    df = providers.AkshareHistoryProvider().fetch_history("000001", "2026-04-01", "2026-04-02")
    assert df is not None
    assert list(pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")) == [
        "2026-04-01",
        "2026-04-02",
    ]
    assert df["turn"].iloc[0] == pytest.approx(1.2)
    assert df["turn"].iloc[1] == pytest.approx(1.5)
    assert pd.isna(df["pct_chg"].iloc[0])
    assert df["pct_chg"].iloc[1] == pytest.approx(5.0)

    assert compat.fetch_latest_close_price("000001") == pytest.approx(10.5)

    monkeypatch.setattr(ak, "stock_bid_ask_em", fail_em, raising=False)
    monkeypatch.setattr(ak, "stock_zh_a_spot_em", fail_em, raising=False)
    quote = providers.AkshareRealtimeProvider().fetch_realtime("000001")
    assert quote is not None
    assert quote.price == pytest.approx(10.5)
    assert quote.source.endswith(":hist_last")


def test_zh_a_spot_snapshot_falls_back_to_tencent_with_unit_normalization(monkeypatch):
    def fail_em():
        raise RuntimeError("Push2RateLimitError")

    def fake_tx():
        return pd.DataFrame(
            [
                {
                    "code": "sh600519",
                    "name": "贵州茅台",
                    "zxj": 1500.0,
                    "zdf": 1.25,
                    "hsl": 0.32,
                    "volume": 30000.0,
                    "turnover": 450000.0,  # 万元 -> * 1e4 元
                    "zsz": 18800.0,       # 亿元 -> * 1e8 元
                    "ltsz": 18800.0,
                    "pe_ttm": 21.5,
                    "pn": 7.8,
                },
                {
                    "code": "invalid",
                    "name": "坏数据",
                    "zxj": 0.0,
                },
            ]
        )

    monkeypatch.setattr(ak, "stock_zh_a_spot_em", fail_em, raising=False)
    monkeypatch.setattr(ak, "stock_zh_a_spot_tx", fake_tx, raising=False)

    reg = providers.ProviderRegistry()
    snap = reg._snapshot_akshare()
    assert snap is not None
    assert len(snap) == 1
    row = snap.iloc[0]
    assert row["代码"] == "600519"
    assert row["最新价"] == pytest.approx(1500.0)
    assert row["成交额"] == pytest.approx(4_500_000_000.0)
    assert row["总市值"] == pytest.approx(1_880_000_000_000.0)
    assert row["市盈率-动态"] == pytest.approx(21.5)
    assert row["市净率"] == pytest.approx(7.8)


def test_individual_fund_flow_uses_new_and_legacy_interfaces(monkeypatch):
    seen = []

    def new_flow(symbol: str, market: str):
        seen.append(("new", symbol, market))
        return pd.DataFrame([{"日期": "2026-04-02", "主力净流入-净额": 12345.0}])

    monkeypatch.setattr(ak, "stock_fund_flow_individual_hist_em", new_flow, raising=False)
    df1 = compat.fetch_individual_fund_flow("600519")
    assert len(df1) == 1
    assert seen[-1] == ("new", "600519", "sh")

    def legacy_flow(stock: str, market: str):
        seen.append(("legacy", stock, market))
        return pd.DataFrame([{"日期": "2026-04-02", "主力净流入-净额": -5000.0, "成交额": 100000.0}])

    monkeypatch.delattr(ak, "stock_fund_flow_individual_hist_em", raising=False)
    monkeypatch.setattr(ak, "stock_individual_fund_flow", legacy_flow, raising=False)

    df2 = compat.fetch_individual_fund_flow("000001", market="sz")
    assert len(df2) == 1
    assert seen[-1] == ("legacy", "000001", "sz")

    hist = pd.DataFrame(
        {
            "close": [10.0, 9.9, 9.8, 9.7, 9.6, 9.5],
            "amount": [1e7, 1e7, 1e7, 1e7, 1e7, 1e7],
        }
    )

    class _Reg:
        @staticmethod
        def get_main_flow_detail(code, history=None):
            assert history is hist
            return {"outflow_ratio": 0.04, "source": "proxy:volume_direction"}

    flows = universe.enrich_main_flows(["000001"], histories={"000001": hist}, registry=_Reg())
    assert flows["000001"]["main_outflow_5d_ratio"] == pytest.approx(0.04)


def test_zh_index_daily_preserves_index_prefix_and_falls_back_to_tx(monkeypatch):
    seen = []

    def fake_sina(symbol: str):
        seen.append(("sina", symbol))
        return pd.DataFrame(
            [
                {"date": "2026-04-02", "close": 4100.5},
                {"date": "2026-04-01", "close": 4050.0},
            ]
        )

    monkeypatch.setattr(ak, "index_zh_daily_sina", fake_sina, raising=False)
    df = regime._fetch_index_daily("000906.SH")
    assert seen[-1] == ("sina", "sh000906")
    assert list(df["date"]) == ["2026-04-01", "2026-04-02"]

    def fail_sina(symbol: str):
        raise RuntimeError("mini_racer error")

    def fake_tx(symbol: str, start_date: str, end_date: str):
        seen.append(("tx", symbol))
        return pd.DataFrame([{"date": "2026-04-03", "close": 4120.0}])

    monkeypatch.setattr(ak, "index_zh_daily_sina", fail_sina, raising=False)
    monkeypatch.delattr(ak, "stock_zh_index_daily", raising=False)
    monkeypatch.setattr(ak, "index_zh_daily_tx", fake_tx, raising=False)

    df_tx = regime._fetch_index_daily("000906.SH")
    assert seen[-1] == ("tx", "sh000906")
    assert df_tx["close"].iloc[0] == pytest.approx(4120.0)


def test_bond_zh_us_rate_uses_recent_start_date_and_legacy_fallback(monkeypatch):
    captured = {}

    def fake_yield_em(start_date: str = "19901219"):
        captured["start_date"] = start_date
        return pd.DataFrame(
            [
                {"日期": "2026-04-02", "美国国债收益率10年": 4.25, "中国国债收益率10年": 1.80}
            ]
        )

    monkeypatch.setattr(ak, "bond_zh_us_yield_em", fake_yield_em, raising=False)
    val = macro_cn.fetch_bond_rate("us10y")
    assert val == pytest.approx(0.0425)
    assert captured["start_date"] > "20200101"

    def fake_legacy_rate():
        return pd.DataFrame([{"日期": "2026-04-01", "美国国债收益率10年": 4.10}])

    monkeypatch.delattr(ak, "bond_zh_us_yield_em", raising=False)
    monkeypatch.setattr(ak, "bond_zh_us_rate", fake_legacy_rate, raising=False)
    assert macro_cn.fetch_bond_rate("us10y") == pytest.approx(0.0410)


def test_configure_logging_opt_in_dev_mode_and_create_app(tmp_path, monkeypatch):
    root = logging.getLogger()
    orig_handlers = list(root.handlers)
    orig_level = root.level
    orig_noisy_levels = {name: logging.getLogger(name).level for name in _NOISY_LOGGERS}

    try:
        # 1) create_app() must not initialize file logging in workspace logs/
        default_logs_existed = (PROJECT_ROOT / "logs").exists()
        monkeypatch.setenv("QUANT_CACHE_DIR", str(tmp_path / "cache"))
        _app = web_server.create_app()
        assert _app is not None
        if not default_logs_existed:
            assert not (PROJECT_ROOT / "logs").exists()

        # 2) Default OFF when QUANT_DEV_LOG and QUANT_LOG_FILE are unset
        log_root = tmp_path / "logs"
        monkeypatch.setenv("QUANT_LOG_DIR", str(log_root))
        monkeypatch.delenv("QUANT_DEV_LOG", raising=False)
        monkeypatch.delenv("QUANT_LOG_FILE", raising=False)
        monkeypatch.delenv("QUANT_DEV_LOG_LEVEL", raising=False)

        path_off = configure_logging("web", level="INFO")
        assert path_off is None
        assert not log_root.exists()
        assert [h for h in root.handlers if getattr(h, "_quant_picker_file", None)] == []
        console_handlers = [h for h in root.handlers if getattr(h, "_quant_picker_console", False)]
        assert len(console_handlers) == 1
        assert getattr(console_handlers[0], "stream", None) is sys.stderr
        assert console_handlers[0].level == logging.INFO

        # 3) QUANT_DEV_LOG=1 enables idempotent dev file logging with split INFO/DEBUG & noisy clamp
        monkeypatch.setenv("QUANT_DEV_LOG", "1")
        path1 = configure_logging("web", level="INFO")
        expected_log = log_root / "dev-web.log"
        assert path1 == expected_log

        logging.getLogger("quant_picker.test").debug("quant-debug-msg")
        # Idempotent second call must keep the same single handler without truncating
        path2 = configure_logging("web", level="INFO")
        assert path2 == expected_log

        file_handlers = [h for h in root.handlers if getattr(h, "_quant_picker_file", None)]
        console_handlers = [h for h in root.handlers if getattr(h, "_quant_picker_console", False)]
        assert len(file_handlers) == 1
        assert len(console_handlers) == 1
        assert console_handlers[0].level == logging.INFO
        assert file_handlers[0].level == logging.DEBUG

        logging.getLogger("urllib3.test").debug("urllib3-noisy-debug")
        file_handlers[0].flush()
        content = expected_log.read_text(encoding="utf-8")
        assert "quant-debug-msg" in content
        assert "urllib3-noisy-debug" not in content

        # 4) Restart simulation (overwrite=True) moves prior file to .prev and starts fresh
        root.removeHandler(file_handlers[0])
        file_handlers[0].close()

        path_restart = configure_logging("web", level="INFO")
        assert path_restart == expected_log
        prev_path = log_root / "dev-web.log.prev"
        assert prev_path.exists()
        assert "quant-debug-msg" in prev_path.read_text(encoding="utf-8")

        restart_handlers = [h for h in root.handlers if getattr(h, "_quant_picker_file", None)]
        assert len(restart_handlers) == 1
        logging.getLogger("quant_picker.test").info("second-run-msg")
        restart_handlers[0].flush()
        fresh_content = expected_log.read_text(encoding="utf-8")
        assert "second-run-msg" in fresh_content
        assert "quant-debug-msg" not in fresh_content

        # 5) QUANT_LOG_FILE="" overrides QUANT_DEV_LOG=1 and disables file logging cleanly
        monkeypatch.setenv("QUANT_LOG_FILE", "")
        path_disabled = configure_logging("web", level="INFO")
        assert path_disabled is None
        assert [h for h in root.handlers if getattr(h, "_quant_picker_file", None)] == []
        assert root.level == logging.INFO
    finally:
        for h in list(root.handlers):
            if h not in orig_handlers:
                root.removeHandler(h)
                try:
                    h.close()
                except Exception:  # noqa: BLE001
                    pass
        root.setLevel(orig_level)
        for name, level in orig_noisy_levels.items():
            logging.getLogger(name).setLevel(level)
