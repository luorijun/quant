"""结果落盘策略的回归测试（离线，不联网）。

背景：一次「股票池不可得（数据源失败）」的空运行，会把 ``last_run.json``
覆盖成空 payload，看板随之清零——用户看到的是「昨天还有数据，今天全没了」，
但真实原因只是数据源抖了一下。空结果不该覆盖上一次的有效结果。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QUANT_CACHE_DIR", tempfile.mkdtemp(prefix="qp_result_"))

from quant_picker.web.runner import resolve_result_payload  # noqa: E402


def _good_payload() -> dict:
    return {
        "task_id": "t-good",
        "screen": {"stage1": 200, "stage2": 25, "stage3": 10, "codes": ["601088"]},
        "reports": [{"ticker": "601088", "name": "中国神华"}],
        "allocations": [{"ticker": "601088", "weight": 1.0}],
        "summary": {"report_count": 1, "notes": []},
    }


def _empty_payload() -> dict:
    return {
        "task_id": "t-empty",
        "screen": {"stage1": 0, "stage2": 0, "stage3": 0, "codes": [], "notes": ["股票池不可得（数据源失败）"]},
        "reports": [],
        "allocations": [],
        "summary": {"report_count": 0, "notes": []},
    }


def test_empty_run_keeps_previous_result():
    payload, should_save = resolve_result_payload(_empty_payload(), _good_payload())
    assert should_save is False
    assert payload["reports"][0]["ticker"] == "601088"
    assert payload.get("stale") is True
    notes = payload["summary"]["notes"]
    assert any("没有产出结果" in n for n in notes)


def test_non_empty_run_overwrites_previous():
    payload, should_save = resolve_result_payload(_good_payload(), _good_payload())
    assert should_save is True
    assert payload.get("stale") is None
    assert payload["task_id"] == "t-good"


def test_empty_run_without_previous_is_saved():
    """没有历史结果时，空结果照常落盘（前端要能看到「跑过了但没选出票」）。"""
    payload, should_save = resolve_result_payload(_empty_payload(), None)
    assert should_save is True
    assert payload["reports"] == []


def test_empty_run_with_empty_previous_is_saved():
    payload, should_save = resolve_result_payload(_empty_payload(), _empty_payload())
    assert should_save is True
    assert payload.get("stale") is None


if __name__ == "__main__":  # pragma: no cover
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
