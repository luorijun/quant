"""P0 + P1 数据基础设施与超时治理离线单元测试。"""

from __future__ import annotations

import asyncio
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.analysis.delphi import DelphiEngine  # noqa: E402
from quant_picker.config import Settings, load_spec  # noqa: E402
from quant_picker.data import _cache, cashflow, goodwill, staff, stage_inputs  # noqa: E402
from quant_picker.data.providers import (  # noqa: E402
    AkshareFundamentalsProvider,
    BaostockHistoryProvider,
    DataTimeout,
    _DaemonWorkerPool,
    run_with_timeout,
)


def _clear_data_caches() -> None:
    _cache.clear_raw_statement_cache()
    cashflow.clear_cache()
    goodwill.clear_cache()
    stage_inputs.clear_cache()
    staff.clear_cache()


# ==========================================
# 1. 原始财务报表短 TTL 去重
# ==========================================
def test_raw_statement_cache_deduplicates_across_modules(tmp_path, monkeypatch):
    import akshare as ak

    monkeypatch.setenv("QUANT_CACHE_DIR", str(tmp_path))
    _clear_data_caches()

    calls = {"abstract": 0, "balance": 0, "cashflow": 0}

    abstract_df = pd.DataFrame(
        {
            "指标": [
                "资产负债率",
                "营业总收入",
                "归母净利润",
                "净利润",
                "净资产收益率(ROE)",
                "营业总收入同比增长率",
                "每股企业自由现金流量",
            ],
            "20260930": [40.0, 1_000_000_000.0, 200_000_000.0, 210_000_000.0, 15.0, 12.5, 1.2],
            "20251231": [42.0, 900_000_000.0, 180_000_000.0, 190_000_000.0, 14.0, 10.0, 1.0],
            "20241231": [43.0, 800_000_000.0, 160_000_000.0, 170_000_000.0, 13.0, 8.0, 0.9],
            "20231231": [44.0, 700_000_000.0, 140_000_000.0, 150_000_000.0, 12.0, 7.0, 0.8],
        }
    )
    balance_df = pd.DataFrame(
        {
            "报告日": ["20260930", "20250930"],
            "商誉": [50_000_000.0, 50_000_000.0],
            "归属于母公司股东权益合计": [1_000_000_000.0, 900_000_000.0],
            "合同负债": [100_000_000.0, 80_000_000.0],
        }
    )
    cashflow_df = pd.DataFrame(
        {
            "报告日": ["20260930", "20250930"],
            "经营活动产生的现金流量净额": [300_000_000.0, 250_000_000.0],
            "购建固定资产、无形资产和其他长期资产所支付的现金": [50_000_000.0, 40_000_000.0],
            "支付给职工以及为职工支付的现金": [110_000_000.0, 100_000_000.0],
        }
    )

    def fake_abstract(symbol):
        calls["abstract"] += 1
        assert symbol == "000001"
        return abstract_df

    def fake_sina(stock, symbol):
        assert stock == "sz000001"
        if symbol == "资产负债表":
            calls["balance"] += 1
            return balance_df
        if symbol == "现金流量表":
            calls["cashflow"] += 1
            return cashflow_df
        raise AssertionError(f"未预期报表类型: {symbol}")

    monkeypatch.setattr(ak, "stock_financial_abstract", fake_abstract)
    monkeypatch.setattr(ak, "stock_financial_report_sina", fake_sina)
    monkeypatch.setattr(staff, "get_staff_detail", lambda code, timeout=None: None)

    try:
        fin = AkshareFundamentalsProvider()._fetch_financials("000001")
        per_share, period, _ = cashflow.fetch_per_share_fcf("000001")
        stmt_fcf, _ = cashflow.fetch_statement_fcf("000001")
        stage_data = stage_inputs.fetch_stage_inputs("000001")
        gw = goodwill.fetch_goodwill_detail("000001")

        assert fin["debt_ratio"] == pytest.approx(0.4)
        assert per_share == pytest.approx(1.2)
        assert period == "20260930"
        assert stmt_fcf == pytest.approx(250_000_000.0)
        assert stage_data is not None and stage_data["capex"] == pytest.approx(50_000_000.0)
        assert gw is not None and gw["ratio"] == pytest.approx(0.05)

        assert calls == {"abstract": 1, "balance": 1, "cashflow": 1}
    finally:
        _clear_data_caches()


# ==========================================
# 2. goodwill.pkl 磁盘缓存命中（修复只写不读）
# ==========================================
def test_goodwill_reads_disk_cache_after_clear_memory(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANT_CACHE_DIR", str(tmp_path))
    _clear_data_caches()

    balance_df = pd.DataFrame(
        {
            "报告日": ["20260930"],
            "商誉": [20_000_000.0],
            "归属于母公司股东权益合计": [400_000_000.0],
        }
    )
    fetch_count = 0

    def fake_fetch(symbol):
        nonlocal fetch_count
        fetch_count += 1
        assert symbol == "sh600519"
        return balance_df

    monkeypatch.setattr(goodwill, "_fetch_balance_sheet", fake_fetch)

    try:
        first = goodwill.fetch_goodwill_detail("600519")
        assert first is not None
        assert first["ratio"] == pytest.approx(0.05)
        assert fetch_count == 1
        assert (tmp_path / "goodwill.pkl").exists()

        # 模拟进程重启：清空内存镜像与原始报表缓存
        goodwill.clear_cache()
        _cache.clear_raw_statement_cache()
        monkeypatch.setattr(
            goodwill,
            "_fetch_balance_sheet",
            lambda symbol: (_ for _ in ()).throw(AssertionError("命中磁盘缓存不应再回源")),
        )

        second = goodwill.fetch_goodwill_detail("600519")
        assert second == first
    finally:
        _clear_data_caches()


# ==========================================
# 3. 统一缓存并发安全、批量刷盘与目录隔离
# ==========================================
def test_versioned_record_cache_concurrency_batching_and_dir_switch(tmp_path, monkeypatch):
    from quant_picker.config import cache_dir

    dir1 = tmp_path / "cache1"
    dir2 = tmp_path / "cache2"
    monkeypatch.setenv("QUANT_CACHE_DIR", str(dir1))

    test_cache = _cache.VersionedRecordCache(
        lambda: cache_dir() / "unit_test_rec.pkl",
        version=1,
        hours_fn=lambda: 24,
        label="单测",
    )

    try:
        # A) 8 线程并发读写无异常、磁盘文件可完整反序列化
        errors = []

        def worker(tid: int) -> None:
            try:
                for i in range(25):
                    key = f"t{tid}_{i}"
                    test_cache.set(key, {"tid": tid, "idx": i})
                    assert test_cache.get(key) == {"tid": tid, "idx": i}
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        assert not errors
        assert len(test_cache.load_all()) == 200
        test_cache.clear_memory()
        reloaded = test_cache.load_all()
        assert len(reloaded) == 200

        # B) 批处理阈值刷盘 + 异常退出仍刷盘
        monkeypatch.setenv("QUANT_CACHE_DIR", str(dir2))
        dump_calls = 0
        orig_dump = _cache.atomic_pickle_dump

        def spy_dump(path, payload):
            nonlocal dump_calls
            if path.name == "unit_test_rec.pkl":
                dump_calls += 1
            return orig_dump(path, payload)

        monkeypatch.setattr(_cache, "atomic_pickle_dump", spy_dump)

        with pytest.raises(RuntimeError, match="boom"):
            with _cache.batch_cache_writes(flush_every=5):
                for idx in range(3):
                    test_cache.set(f"b_{idx}", idx)
                assert dump_calls == 0

                for idx in range(3, 5):
                    test_cache.set(f"b_{idx}", idx)
                assert dump_calls == 1

                test_cache.set("b_5", 5)
                raise RuntimeError("boom")

        assert dump_calls == 2
        test_cache.clear_memory()
        assert test_cache.get("b_5") == 5

        # C) 切换 QUANT_CACHE_DIR 自动重载不串数据
        monkeypatch.setenv("QUANT_CACHE_DIR", str(dir1))
        assert test_cache.get("b_5") is None
        assert test_cache.get("t0_0") == {"tid": 0, "idx": 0}
        monkeypatch.setenv("QUANT_CACHE_DIR", str(dir2))
        assert test_cache.get("t0_0") is None
        assert test_cache.get("b_5") == 5
    finally:
        with _cache._REGISTRY_LOCK:
            if test_cache in _cache._RECORD_CACHES:
                _cache._RECORD_CACHES.remove(test_cache)


# ==========================================
# 4. run_with_timeout 线程池复用与嵌套防死锁
# ==========================================
def test_daemon_pool_reuse_timeout_and_nested_no_deadlock():
    pool = _DaemonWorkerPool(max_workers=8)
    for i in range(40):
        assert run_with_timeout(lambda v=i: v * 2, timeout=2.0, pool=pool) == i * 2
    assert len(pool._workers) == 1
    assert pool._workers[0].daemon is True

    with pytest.raises(DataTimeout):
        run_with_timeout(lambda: time.sleep(0.5), timeout=0.05, label="slow", pool=pool)

    # 仅 1 个 worker 的极小线程池内发生嵌套调用时绝不死锁
    tiny_pool = _DaemonWorkerPool(max_workers=1)

    def outer_same_budget():
        return run_with_timeout(lambda: "ok-inline", timeout=2.0, pool=tiny_pool)

    assert run_with_timeout(outer_same_budget, timeout=2.0, pool=tiny_pool) == "ok-inline"

    def outer_shorter_inner():
        with pytest.raises(DataTimeout):
            run_with_timeout(lambda: time.sleep(0.3), timeout=0.05, label="inner", pool=tiny_pool)
        return "outer-survived"

    assert run_with_timeout(outer_shorter_inner, timeout=3.0, pool=tiny_pool) == "outer-survived"


# ==========================================
# 5. Baostock 全局 socket 超时隔离
# ==========================================
def test_baostock_socket_timeout_only_mutated_in_fetch_worker(monkeypatch):
    observed_timeouts = []

    class _FakeRS:
        error_code = "0"

        def __init__(self):
            self._rows = [
                ["2026-01-02", "10.0", "10.5", "9.8", "10.2", "1000", "10200", "0.5", "1.0"]
            ]
            self._idx = -1

        def next(self):
            self._idx += 1
            return self._idx < len(self._rows)

        def get_row_data(self):
            return self._rows[self._idx]

    fake_bs = SimpleNamespace(
        login=lambda: SimpleNamespace(error_code="0"),
        query_history_k_data_plus=lambda *args, **kwargs: (
            observed_timeouts.append(socket.getdefaulttimeout()) or _FakeRS()
        ),
        logout=lambda: None,
    )
    monkeypatch.setitem(sys.modules, "baostock", fake_bs)

    prev = socket.getdefaulttimeout()
    socket.setdefaulttimeout(20.0)
    try:
        provider = BaostockHistoryProvider()

        monkeypatch.delenv("QUANT_IS_FETCH_WORKER", raising=False)
        df1 = provider.fetch_history("600519", "2026-01-01", "2026-01-10")
        assert df1 is not None and len(df1) == 1
        assert observed_timeouts[-1] == pytest.approx(20.0)
        assert socket.getdefaulttimeout() == pytest.approx(20.0)

        monkeypatch.setenv("QUANT_IS_FETCH_WORKER", "1")
        monkeypatch.setenv("QUANT_BAOSTOCK_TIMEOUT", "3")
        df2 = provider.fetch_history("600519", "2026-01-01", "2026-01-10")
        assert df2 is not None and len(df2) == 1
        assert observed_timeouts[-1] == pytest.approx(3.0)
        assert socket.getdefaulttimeout() == pytest.approx(20.0)
    finally:
        socket.setdefaulttimeout(prev)


# ==========================================
# 6. Delphi 超时透传兼容新旧 Router
# ==========================================
def test_delphi_passes_timeout_when_supported_and_keeps_legacy_router_compatible():
    recorded = []

    class _TimeoutRouter:
        def complete_json(
            self,
            messages,
            tier="research_agents",
            max_tokens=4096,
            temperature=0.3,
            timeout=None,
        ):
            recorded.append((tier, timeout))
            system = messages[0]["content"]
            if "研究 agent" in system:
                return {"score": 0.6, "confidence": 0.5, "evidence_list": ["[需求] 测试"]}, None
            if "投票 agent" in system:
                return {
                    "buy_low": 9.0,
                    "buy_high": 10.0,
                    "sell_low": 12.0,
                    "sell_high": 13.0,
                    "stop_loss": 8.0,
                    "judgment": "undervalued",
                    "confidence": 0.7,
                    "rationale": "测试",
                }, None
            return {
                "dimension_scores": {"fundamental": 3, "industry": 3, "risk": 3, "valuation_tech": 3},
                "score_reason": "测试",
                "direction": "watch",
                "confidence": 0.6,
                "buy_zone": {"low": 9.0, "high": 10.0},
                "sell_zone": {"low": 12.0, "high": 13.0},
                "stop_loss": 8.0,
                "invalidation": "跌破 8.0",
                "evidence_list": ["[结构] 中枢上方", "[买点] 三买", "[证伪] 跌破 8.0"],
                "catalysts": [],
            }, None

    settings = Settings(agent_timeout=42, seat_timeout=99, max_concurrency=4)
    spec = load_spec()
    engine = DelphiEngine(settings=settings, spec=spec, router=_TimeoutRouter())

    res_classic = asyncio.run(
        engine.run("600519", stage_context=1, fundamentals={"price": 10.0}, price=10.0)
    )
    assert res_classic.votes
    assert ("research_agents", 42) in recorded
    assert ("voting_agents", 42) in recorded

    recorded.clear()
    res_seats = asyncio.run(
        engine.run_seats(
            "600519",
            stage_context=1,
            regime_state="OFFENSIVE",
            fundamentals={"price": 10.0},
            price=10.0,
        )
    )
    assert res_seats["seat_outputs"]
    assert ("research_agents", 42) in recorded
    assert ("voting_agents", 99) in recorded

    class _LegacyFourArgRouter:
        def complete_json(self, messages, tier="research_agents", max_tokens=4096, temperature=0.3):
            return {
                "score": 0.5,
                "confidence": 0.5,
                "evidence_list": ["[需求] 兼容"],
            }, None

    legacy_engine = DelphiEngine(settings=settings, spec=spec, router=_LegacyFourArgRouter())
    out = asyncio.run(legacy_engine._run_research("600519", 1, {"price": 10.0}, 10.0))
    assert len(out) == 15
