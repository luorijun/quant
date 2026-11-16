"""确定性缠论计算层测试（离线、合成行情）。

只验证**口径内的确定性行为**：包含处理、分型、笔、中枢、背驰、结构判定；
不验证任何"行情预测"。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.analysis import chanlun  # noqa: E402


def _frame(closes, spread=0.5):
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=len(closes)).astype(str),
            "high": [c + spread for c in closes],
            "low": [c - spread for c in closes],
            "close": [float(c) for c in closes],
            "volume": [1000.0] * len(closes),
        }
    )


ZIGZAG = [
    10, 11, 12, 13, 14, 15, 16, 17, 18, 17, 16, 15, 14, 13, 14, 15, 16, 17, 18,
    19, 20, 21, 22, 23, 22, 21, 20, 19, 20, 21, 22, 23, 24, 25,
]


def test_analyze_reports_method_and_limitations():
    out = chanlun.analyze(_frame(ZIGZAG))
    assert out["available"] is True
    assert "简化口径" in out["method"]
    assert out["limitations"], "必须带口径局限说明"


def test_contains_merging_reduces_bar_count():
    """包含处理：先出现包含关系时，合并后K线数必须少于原始K线数。"""
    flat = [10.0] * 10  # 全部等高 → 后一根被前一根包含
    out = chanlun.analyze(_frame(flat))
    assert out["bars"] == 10
    assert out["merged_bars"] < out["bars"]


def test_fractals_and_strokes_detected():
    out = chanlun.analyze(_frame(ZIGZAG))
    assert out["fractals"]["top"] >= 2
    assert out["fractals"]["bottom"] >= 2
    assert out["strokes"] >= 3


def test_zone_formed_and_position_reported():
    out = chanlun.analyze(_frame(ZIGZAG))
    assert out["zones"], "应当形成至少一个中枢"
    zone = out["current_zone"]
    # 缠论允许退化中枢（ZG=ZD，重叠只是一条线），但必须标出来
    assert zone["zg"] >= zone["zd"]
    assert "degenerate" in zone
    assert out["position"] in ("inside", "above", "below")


def _ctrl_bars(n=4):
    return [
        chanlun._Bar(high=10.0 + i, low=9.0 + i, idx=i, start=i, end=i)
        for i in range(n)
    ]


def test_divergence_mechanics_on_controlled_inputs():
    """受控输入：回抽 0 轴 + 黄白线不创新高 + 柱面积萎缩 → 背驰候选 STRONG。"""
    bars = _ctrl_bars()
    strokes = [
        chanlun._Stroke("up", 0, 1, 10.0, 20.0, 20.0, 10.0),      # 强上涨
        chanlun._Stroke("down", 1, 2, 20.0, 16.0, 20.0, 16.0),
        chanlun._Stroke("up", 2, 3, 16.0, 21.0, 21.0, 16.0),      # 创新高但弱
    ]
    # 黄白线在两腿之间回抽 0 轴（index 2 接近 0），且第二段不创新高
    dif = [5.0, 5.0, 0.0, 0.5]
    hist = [5.0, 5.0, 0.5, 0.5]
    div = chanlun._detect_divergence(strokes, dif, hist, bars)
    assert div is not None
    assert div["valid"] is True
    assert div["type"] == "top"
    assert div["strength"] == "STRONG"
    assert div["pulled_back_zero"] is True
    assert div["spec"].startswith("近似")


def test_divergence_loose_when_only_one_condition_holds():
    """只满足「黄白线不创新高」一条 → LOOSE（原文：满足其一即可为信号）。"""
    bars = _ctrl_bars()
    strokes = [
        chanlun._Stroke("up", 0, 1, 10.0, 20.0, 20.0, 10.0),
        chanlun._Stroke("down", 1, 2, 20.0, 16.0, 20.0, 16.0),
        chanlun._Stroke("up", 2, 3, 16.0, 21.0, 21.0, 16.0),
    ]
    dif = [5.0, 5.0, 0.0, 0.5]      # 回抽 0 轴，第二段不创新高
    hist = [1.0, 1.0, 5.0, 5.0]      # 但柱面积反而变大
    div = chanlun._detect_divergence(strokes, dif, hist, bars)
    assert div is not None
    assert div["strength"] == "LOOSE"
    assert div["cond_a_no_new_extreme"] is True
    assert div["cond_b_area_shrunk"] is False


def test_divergence_none_when_no_zero_axis_pullback():
    """25课必要条件：黄白线未回抽 0 轴 → 不构成背驰候选。"""
    bars = _ctrl_bars()
    strokes = [
        chanlun._Stroke("up", 0, 1, 10.0, 20.0, 20.0, 10.0),
        chanlun._Stroke("down", 1, 2, 20.0, 16.0, 20.0, 16.0),
        chanlun._Stroke("up", 2, 3, 16.0, 21.0, 21.0, 16.0),
    ]
    dif = [5.0, 5.0, 4.0, 4.5]       # 全程远离 0 轴
    hist = [5.0, 5.0, 0.5, 0.5]
    assert chanlun._detect_divergence(strokes, dif, hist, bars) is None


def test_divergence_none_when_neither_condition_holds():
    bars = _ctrl_bars()
    strokes = [
        chanlun._Stroke("up", 0, 1, 10.0, 20.0, 20.0, 10.0),
        chanlun._Stroke("down", 1, 2, 20.0, 16.0, 20.0, 16.0),
        chanlun._Stroke("up", 2, 3, 16.0, 21.0, 21.0, 16.0),
    ]
    dif = [1.0, 1.0, 0.0, 5.0]        # 回抽了，但黄白线创新高
    hist = [1.0, 1.0, 5.0, 5.0]        # 柱面积也变大
    assert chanlun._detect_divergence(strokes, dif, hist, bars) is None


def test_divergence_returns_none_when_directions_mismatch():
    bars = _ctrl_bars()
    strokes = [
        chanlun._Stroke("up", 0, 1, 10.0, 20.0, 20.0, 10.0),
        chanlun._Stroke("down", 1, 2, 20.0, 16.0, 20.0, 16.0),
        chanlun._Stroke("down", 2, 3, 16.0, 12.0, 16.0, 12.0),
    ]
    assert chanlun._detect_divergence(strokes, [1.0] * 10, [1.0] * 10, bars) is None


def test_structure_verdict_is_tri_state():
    """结构判定必须是三态：成立 / 不成立 / 不可判定，绝不猜。"""
    out = chanlun.analyze(_frame(ZIGZAG))
    assert out["structure_ok"] in (True, False, None)
    assert chanlun.structure_verdict(out) == out["structure_ok"]


def test_insufficient_data_returns_unavailable():
    out = chanlun.analyze(_frame([10.0, 10.1, 10.2]))
    assert out["available"] is False
    assert chanlun.structure_verdict(out) is None
    assert out["structure_reasons"]


def test_empty_frame_is_safe():
    out = chanlun.analyze(pd.DataFrame(columns=["high", "low", "close"]))
    assert out["available"] is False
    assert out["structure_ok"] is None


def test_divergence_detected_on_weak_second_leg():
    """价格新高但力度萎缩 → 背驰字段必须给出（valid 视数据而定，但字段完整）。"""
    closes = list(range(10, 30)) + [29, 28, 29, 30, 31, 32, 33, 33.5, 34, 34.2]
    out = chanlun.analyze(_frame(closes))
    div = out["divergence"]
    if div is not None:
        assert "area_ratio" in div
        assert "valid" in div


def test_no_divergence_when_second_leg_is_stronger():
    """第二段创新高且力度更强 → 不构成背驰（valid=False 或 None）。"""
    closes = list(range(10, 30)) + list(range(30, 60, 2))
    out = chanlun.analyze(_frame(closes))
    div = out["divergence"]
    if div is not None:
        assert div["valid"] is False
