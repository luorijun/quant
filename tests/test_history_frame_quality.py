"""历史行情缓存完整性校验的回归测试（离线）。

背景：实测逐股缓存里混进过「只有 1 根 K 线、只有 date/close 两列」的残帧
（来源不明，但足以让 MA200 / GARCH 算出荒唐结论且看不出来）。
不合格的缓存必须被当成「没有缓存」重新去取数。
"""

from __future__ import annotations

import os
import pickle
import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QUANT_CACHE_DIR", tempfile.mkdtemp(prefix="qp_histq_"))

from quant_picker.data import providers  # noqa: E402


def _good_frame(rows: int = 300) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.date_range("2025-01-01", periods=rows, freq="D"),
            "open": [10.0] * rows,
            "high": [10.5] * rows,
            "low": [9.5] * rows,
            "close": [10.2] * rows,
            "volume": [1000] * rows,
        }
    )


def test_good_frame_is_usable():
    assert providers._history_frame_usable(_good_frame()) is True


def test_one_row_frame_is_rejected():
    """实测出现过的残帧：1 根 K 线 + 只有 date/close。"""
    bad = pd.DataFrame({"date": ["2026-01-02"], "close": [10.0]})
    assert providers._history_frame_usable(bad) is False


def test_missing_close_column_is_rejected():
    bad = pd.DataFrame({"date": pd.date_range("2025-01-01", periods=300), "vol": [1] * 300})
    assert providers._history_frame_usable(bad) is False


def test_too_few_rows_is_rejected():
    assert providers._history_frame_usable(_good_frame(rows=10)) is False


def test_empty_and_none_are_rejected():
    assert providers._history_frame_usable(None) is False
    assert providers._history_frame_usable(pd.DataFrame()) is False


def test_registry_ignores_broken_cache(monkeypatch, tmp_path):
    """缓存里是残帧时，读取应当返回 None（视作没有缓存），而不是把残帧喂给内核。"""
    cache_dir = tmp_path / "history"
    cache_dir.mkdir(parents=True)
    bad = cache_dir / "600519.pkl"
    with bad.open("wb") as fh:
        pickle.dump(pd.DataFrame({"date": ["2026-01-02"], "close": [10.0]}), fh)

    registry = providers.ProviderRegistry()
    monkeypatch.setattr(registry, "_history_cache_file", lambda code: cache_dir / f"{code}.pkl")
    assert registry._load_history_cache("600519") is None


def test_registry_accepts_good_cache(monkeypatch, tmp_path):
    cache_dir = tmp_path / "history"
    cache_dir.mkdir(parents=True)
    good = cache_dir / "600519.pkl"
    with good.open("wb") as fh:
        pickle.dump(_good_frame(), fh)

    registry = providers.ProviderRegistry()
    monkeypatch.setattr(registry, "_history_cache_file", lambda code: cache_dir / f"{code}.pkl")
    frame = registry._load_history_cache("600519")
    assert frame is not None
    assert len(frame) == 300


if __name__ == "__main__":  # pragma: no cover
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
