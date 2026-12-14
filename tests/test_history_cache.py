"""历史行情缓存的回归测试（离线，不联网）。

背景：``<cache>/history/_batch.pkl`` 是跨多次运行共享的行情聚合文件。
原来的写法是「整份覆盖」——这一批没抓到就把之前抓到的全部清空，
一次网络抖动就等于清缓存（实测：一次选股运行后缓存从 28 只变成 0 只）。
"""

from __future__ import annotations

import os
import pickle
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QUANT_CACHE_DIR", tempfile.mkdtemp(prefix="qp_hist_"))

from quant_picker.data import fetch_worker  # noqa: E402


def _write_batch(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        pickle.dump(data, fh)


def _read_batch(path: Path) -> dict:
    with path.open("rb") as fh:
        return pickle.load(fh)


def test_fetch_worker_keeps_old_entries(tmp_path, monkeypatch):
    """回归：抓取只覆盖自己那几只，不能把别的标的行情清掉。"""
    out = tmp_path / "history" / "_batch.pkl"
    _write_batch(out, {"600519": "old-frame"})

    monkeypatch.setattr(
        fetch_worker, "fetch_many", lambda codes, timeout=None: {"000001": "new-frame"}
    )
    assert fetch_worker.main(["--codes", "000001", "--out", str(out)]) == 0

    data = _read_batch(out)
    assert data["600519"] == "old-frame"
    assert data["000001"] == "new-frame"


def test_fetch_worker_does_not_wipe_cache_on_empty_result(tmp_path, monkeypatch):
    """回归：整批抓取失败时不能把已有缓存写成空。"""
    out = tmp_path / "history" / "_batch.pkl"
    _write_batch(out, {"600519": "old-frame", "000001": "old-frame-2"})

    monkeypatch.setattr(fetch_worker, "fetch_many", lambda codes, timeout=None: {})
    assert fetch_worker.main(["--codes", "000001,000002", "--out", str(out)]) == 0

    data = _read_batch(out)
    assert set(data) == {"600519", "000001"}


def test_fetch_worker_drops_stale_entries(tmp_path, monkeypatch):
    """逐股缓存明确过期的条目要丢掉，避免上层拿到陈旧行情。"""
    out = tmp_path / "history" / "_batch.pkl"
    _write_batch(out, {"600519": "fresh-frame", "000001": "stale-frame"})

    # 造一个「2 天前」的逐股缓存
    stale_file = out.parent / "000001.pkl"
    stale_file.write_bytes(b"x")
    old = time.time() - 48 * 3600
    os.utime(stale_file, (old, old))

    monkeypatch.setattr(fetch_worker, "fetch_many", lambda codes, timeout=None: {})
    assert fetch_worker.main(["--codes", "600519", "--out", str(out)]) == 0

    data = _read_batch(out)
    assert "000001" not in data
    assert data["600519"] == "fresh-frame"


def test_fetch_worker_creates_file_when_absent(tmp_path, monkeypatch):
    out = tmp_path / "history" / "_batch.pkl"
    monkeypatch.setattr(
        fetch_worker, "fetch_many", lambda codes, timeout=None: {"000001": "new-frame"}
    )
    assert fetch_worker.main(["--codes", "000001", "--out", str(out)]) == 0
    assert _read_batch(out) == {"000001": "new-frame"}


def test_fetch_worker_picks_up_fresh_per_code_caches(tmp_path, monkeypatch):
    """逐股缓存里没被本轮请求、但仍在有效期内的标的，也要进聚合文件。

    聚合文件是「可回测标的列表」的来源，只装本轮抓到的那几只会让列表空掉。
    """
    out = tmp_path / "history" / "_batch.pkl"
    out.parent.mkdir(parents=True, exist_ok=True)
    (out.parent / "600519.pkl").write_bytes(pickle.dumps("frame-600519"))
    (out.parent / "600690.pkl").write_bytes(pickle.dumps("frame-600690"))

    monkeypatch.setattr(fetch_worker, "fetch_many", lambda codes, timeout=None: {})
    assert fetch_worker.main(["--codes", "000001", "--out", str(out)]) == 0

    data = _read_batch(out)
    assert data["600519"] == "frame-600519"
    assert data["600690"] == "frame-600690"


def test_pipeline_load_histories_reads_subprocess_batch(tmp_path, monkeypatch):
    """pipeline._load_histories 仅读取子进程写出的聚合文件（不再维护进程内/逐股二次兜底）。"""
    import subprocess
    from types import SimpleNamespace

    import pandas as pd

    from quant_picker.pipeline import QuantPickerPipeline

    monkeypatch.setenv("QUANT_CACHE_DIR", str(tmp_path))
    pipeline = QuantPickerPipeline()
    frame = pd.DataFrame({"date": ["2026-01-01"], "close": [10.0]})

    def fake_run(*args, **kwargs):
        out = tmp_path / "history" / "_batch.pkl"
        _write_batch(out, {"600519": frame})
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = pipeline._load_histories(["600519", "000001"])
    assert list(out) == ["600519"]
    assert out["600519"].equals(frame)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
