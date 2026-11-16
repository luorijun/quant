"""流水线元数据清洗的回归测试（离线，不联网）。

背景：真实股票池里，「未做基本面补全」的标的在 merge 之后
``stage_proxy_fields`` 是 NaN，而 ``NaN or []`` 仍会得到 NaN，
``list(NaN)`` 会抛 ``TypeError: 'float' object is not iterable``，
整个选股任务直接挂掉（Stage1 阶段崩，无结果）。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QUANT_CACHE_DIR", tempfile.mkdtemp(prefix="qp_meta_"))

from quant_picker.pipeline import _clean_list  # noqa: E402


def test_clean_list_handles_nan():
    """回归：NaN 不能被当成可迭代对象（这是真实选股任务崩掉的直接原因）。"""
    assert _clean_list(float("nan")) == []
    assert _clean_list(None) == []


def test_clean_list_keeps_real_lists():
    assert _clean_list(["backlog_months", "labor_cost_growth"]) == [
        "backlog_months",
        "labor_cost_growth",
    ]
    assert _clean_list([]) == []
    assert _clean_list(("a", "b")) == ["a", "b"]


def test_clean_list_handles_scalar_and_text():
    assert _clean_list("backlog_months") == ["backlog_months"]
    assert _clean_list("a, b") == ["a", "b"]
    assert _clean_list("nan") == []
    assert _clean_list("") == []
    assert _clean_list(3.5) == ["3.5"]


def test_clean_list_never_raises_on_nan():
    """不变量：任何输入都不能让清洗函数抛异常。"""
    for value in (float("nan"), None, "", "nan", [], {}, 0, -1.0):
        out = _clean_list(value)
        assert isinstance(out, list)
        assert all(isinstance(item, str) for item in out)


def test_stage_proxy_fields_column_survives_unenriched_rows():
    """端到端一点：pandas 行里的 NaN 列表字段也要能安全落地。"""
    import pandas as pd

    frame = pd.DataFrame(
        {
            "code": ["000568", "600690"],
            "stage_proxy_fields": [["backlog_months"], float("nan")],
        }
    )
    out = [_clean_list(row.get("stage_proxy_fields")) for _, row in frame.iterrows()]
    assert out == [["backlog_months"], []]
    assert all(isinstance(item, str) for row in out for item in row)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
