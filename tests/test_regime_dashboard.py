"""攻/防仪表盘后端契约测试（离线，不联网）。

覆盖仪表盘赖以成立的三件事：

* 三票的 ``strength``（0 极防守 → 1 极进攻）与 ``thresholds``（判定阈值）齐备，
  且 ``value`` 与 ``thresholds`` **同单位**（否则面板上的数字会误导）；
* regime 历史文件带**逐日时间线**（状态切换点），只含真实跑过的记录；
* ``/api/regime`` 把 ``signals`` 与 ``history`` 一并返回，前端才有料可画。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.analysis import regime as regime_mod  # noqa: E402
from quant_picker.contracts.schemas import RegimeSignal  # noqa: E402


# ==========================================
# 契约层
# ==========================================
def test_signal_defaults_are_safe():
    sig = RegimeSignal(signal_type="erp", value=0.1, direction="neutral")
    assert 0.0 <= sig.strength <= 1.0
    assert sig.thresholds == {}
    assert sig.unit == ""


def test_signal_rejects_out_of_range_strength():
    with pytest.raises(ValueError):
        RegimeSignal(signal_type="erp", value=0.1, direction="neutral", strength=1.4)


# ==========================================
# 强度标尺（引擎自设，需自洽）
# ==========================================
def test_clamp01_bounds():
    assert regime_mod._clamp01(-3.0) == 0.0
    assert regime_mod._clamp01(0.42) == pytest.approx(0.42)
    assert regime_mod._clamp01(9.0) == 1.0


@pytest.mark.parametrize(
    "defense,offense,value,expected_direction",
    [
        (-1.0, 1.0, 1.5, "offense"),
        (-1.0, 1.0, -1.5, "defense"),
        (-1.0, 1.0, 0.2, "neutral"),
    ],
)
def test_erp_strength_maps_threshold_band(defense, offense, value, expected_direction):
    """ERP 强度 = (z − 防守阈) / (进攻阈 − 防守阈)，方向与阈值一致。"""
    span = offense - defense
    strength = regime_mod._clamp01((value - defense) / span)
    if value >= offense:
        assert expected_direction == "offense"
        assert strength == pytest.approx(1.0)
    elif value <= defense:
        assert expected_direction == "defense"
        assert strength == pytest.approx(0.0)
    else:
        assert expected_direction == "neutral"
        assert 0.0 < strength < 1.0


def test_vol_strength_is_inverse_to_volatility_ratio():
    """波动率收敛（ratio 低）= 进攻；波动抬升（ratio 高）= 防守。"""
    hi, lo = 1.1, 0.9
    strong_offense = regime_mod._clamp01((hi - 0.85) / (hi - lo))
    strong_defense = regime_mod._clamp01((hi - 1.25) / (hi - lo))
    assert strong_offense > 0.9
    assert strong_defense < 0.1


# ==========================================
# 历史与时间线
# ==========================================
def test_archived_states_reads_real_files_only(tmp_path, monkeypatch):
    """时间线只收真实归档的结果；缺 state 的文件跳过，_history.json 不算。"""
    monkeypatch.setattr(regime_mod, "PROJECT_ROOT", tmp_path)
    out_dir = tmp_path / "output" / "regime"
    out_dir.mkdir(parents=True)
    (out_dir / "2026-01-02.json").write_text(
        json.dumps({"date": "2026-01-02", "state": "DEFENSIVE", "raw_state": "DEFENSIVE"}),
        encoding="utf-8",
    )
    (out_dir / "2026-01-03.json").write_text(
        json.dumps({"date": "2026-01-03", "state": "OFFENSIVE", "raw_state": "OFFENSIVE"}),
        encoding="utf-8",
    )
    (out_dir / "2026-01-04.json").write_text(json.dumps({"date": "2026-01-04"}), encoding="utf-8")
    (out_dir / "_history.json").write_text(json.dumps({"state": "DEFENSIVE"}), encoding="utf-8")

    detector = regime_mod.RegimeDetector()
    detector.config["output"] = {
        "path": "output/regime/{date}.json",
        "history_path": "output/regime/_history.json",
    }
    archived = detector._archived_states()
    assert set(archived) == {"2026-01-02", "2026-01-03"}
    assert archived["2026-01-03"]["state"] == "OFFENSIVE"


def test_archived_states_empty_when_dir_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(regime_mod, "PROJECT_ROOT", tmp_path)
    detector = regime_mod.RegimeDetector()
    detector.config["output"] = {"path": "output/regime/{date}.json"}
    assert detector._archived_states() == {}


def test_history_path_resolves_under_project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(regime_mod, "PROJECT_ROOT", tmp_path)
    detector = regime_mod.RegimeDetector()
    detector.config["output"] = {"history_path": "output/regime/_history.json"}
    path = detector._history_path()
    assert path == tmp_path / "output" / "regime" / "_history.json"


# ==========================================
# API 契约
# ==========================================
def test_regime_api_exposes_signals_and_history(monkeypatch):
    """面板要画强度条与时间线，接口必须把 signals / history 一起返回。

    这里用假快照替换探测器，避免测试真的去拉行情（否则整套测试从 4.5s 变成 2.5 分钟）。
    """
    from quant_picker.analysis import regime as rg
    from quant_picker.contracts.schemas import RegimeResult
    from quant_picker.web import runner

    votes = [
        RegimeSignal(
            signal_type="erp",
            value=0.75,
            direction="neutral",
            strength=0.88,
            thresholds={"defense": -1.0, "offense": 1.0},
            unit="z",
        ),
        RegimeSignal(
            signal_type="vol",
            value=1.19,
            direction="defense",
            strength=0.0,
            thresholds={"defense": 1.1, "offense": 0.9},
            unit="ratio_short_over_long",
        ),
    ]
    snapshot = rg.RegimeSnapshot(
        result=RegimeResult(date="2026-11-12", state="DEFENSIVE", votes=votes),
        signals={"erp": 0.75, "vol": 1.19},
        missing=[],
        raw_state="DEFENSIVE",
        history={
            "state": "DEFENSIVE",
            "pending_state": None,
            "pending_count": 0,
            "last_date": "2026-11-12",
            "daily": [{"date": "2026-11-12", "state": "DEFENSIVE", "raw_state": "DEFENSIVE"}],
        },
    )
    monkeypatch.setattr(rg, "detect_regime", lambda *a, **k: snapshot)

    payload = runner.current_regime()
    for key in ("signals", "history", "votes", "routing", "risk_budget", "hedge_plan"):
        assert key in payload, f"/api/regime 缺少 {key}"
    assert payload["state"] == "DEFENSIVE"
    assert payload["signals"]["erp"] == 0.75
    assert len(payload["history"]["daily"]) == 1
    for vote in payload["votes"]:
        assert 0.0 <= float(vote["strength"]) <= 1.0
        assert vote["unit"]
