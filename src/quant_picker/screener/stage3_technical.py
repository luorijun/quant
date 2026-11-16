"""Stage 3 — 技术过滤（Top 50 -> Top 10）。

规约：
    - exclude IF close_price < MA_200 AND volume_spike
    - exclude IF main_capital_net_outflow_5d > threshold
    - exclude IF garch_volatility_forecast > 0.05 # 防暴雷
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from ..config import spec_get

log = logging.getLogger(__name__)


def garch_volatility_forecast(close_series: Any, min_points: int = 60) -> Optional[float]:
    """GARCH(1,1) 一步日波动率预测。

    优先使用 ``arch`` 包；缺失或拟合失败时退回 20 日滚动标准差，并返回 None 表示不可得。
    阈值语义：0.05 = 5% 日波动率，超过即视为「暴雷风险」。
    """
    import numpy as np

    if close_series is None:
        return None
    series = close_series.dropna()
    if len(series) < min_points:
        return None

    returns = np.log(series).diff().dropna()
    if len(returns) < 30 or float(np.nanstd(returns)) == 0.0:
        return None

    try:
        import warnings

        from arch import arch_model

        with warnings.catch_warnings():
            # 日收益率量级很小，arch 的 rescale 检查会告警；结果已自动还原到原始量纲
            warnings.simplefilter("ignore")
            model = arch_model(returns, vol="GARCH", p=1, q=1, mean="Zero")
            fit = model.fit(disp="off", show_warning=False)
            variance = fit.forecast(horizon=1, reindex=False).variance
        value = float(np.asarray(variance)[-1][0])
        if np.isfinite(value) and value > 0:
            return float(np.sqrt(value))
    except Exception as exc:  # noqa: BLE001
        log.debug("GARCH 拟合失败，退回滚动标准差: %s", exc)

    fallback = float(np.nanstd(returns.tail(20)))
    return fallback if np.isfinite(fallback) else None


def _moving_average(close_series: Any, window: int, min_points: int) -> Optional[float]:
    series = close_series.dropna()
    if len(series) < min_points:
        return None
    return float(series.tail(window).mean())


def _window_return(close_series: Any, window: int) -> Optional[float]:
    """窗口涨幅：close[-1] / close[-window-1] - 1（需要 window+1 根）。"""
    series = close_series.dropna()
    if len(series) < window + 1:
        return None
    base = float(series.iloc[-(window + 1)])
    if base <= 0:
        return None
    return float(series.iloc[-1]) / base - 1.0


def _volume_ratio(volume_series: Any, window: int = 20) -> Optional[float]:
    """当日成交量 / 近 window 日均量（放量突破的确定性口径）。"""
    if volume_series is None:
        return None
    series = volume_series.dropna()
    if len(series) < window + 1:
        return None
    base = float(series.tail(window).mean())
    if base <= 0:
        return None
    return float(series.iloc[-1]) / base


def stage3_technical_filter(
    candidates: Any,
    histories: Dict[str, Any],
    flows: Optional[Dict[str, float]] = None,
    spec: Optional[Dict[str, Any]] = None,
    top_n: Optional[int] = None,
    turnover_pct_map: Optional[Dict[str, float]] = None,
    regime_state: Optional[str] = None,
) -> Tuple[Any, List[str]]:
    """返回 (通过筛选的 DataFrame, 备注列表)。

    histories: {code: DataFrame[date, close, volume]}
    flows:     {code: 主力资金 5 日净流出占比}
    turnover_pct_map: {code: 换手率在**全市场股票池**中的分位（0~100）}，
        由 pipeline 用全市场快照算好后传入，用于拥挤度规则。
    regime_state: 攻防火控状态；存在时用 screener_engine.thresholds_by_regime 覆盖阈值
        （方案 F13：进攻态用进攻阈值、CAUTIOUS_DEFENSIVE/DEFENSIVE 用防守阈值）。
    """
    import pandas as pd

    from ..config import load_spec

    spec = spec if spec is not None else load_spec()
    thresholds = dict(spec_get(spec, "screener_engine.thresholds", {}) or {})
    if regime_state:
        overlay = spec_get(
            spec, f"screener_engine.thresholds_by_regime.{regime_state}", None
        )
        if overlay:
            thresholds.update(overlay)
    top_n = int(top_n or thresholds.get("stage3_output", 10))
    flows = flows or {}
    turnover_pct_map = turnover_pct_map or {}

    notes: List[str] = []
    df = candidates.copy()
    if df is None or df.empty:
        return df, ["Stage3 输入为空"]

    ma_window = int(thresholds.get("ma_window", 200))
    vol_ratio = float(thresholds.get("volume_spike_ratio", 2.0))
    outflow_threshold = float(thresholds.get("main_outflow_5d_ratio", 0.05))
    garch_max = float(thresholds.get("garch_vol_max", 0.05))
    # 攻/防两套技术条件（写在 thresholds_by_regime）：
    #   require_above_ma      —— 防守态必须站上均线；进攻态允许在 MA 附近启动
    #   ma_extension_max      —— 现价高于均线的最大幅度（超过即「追高」出局）
    #   require_volume_confirm—— 进攻态要求放量确认（突破要有量）
    require_above_ma = bool(thresholds.get("require_above_ma", False))
    ma_extension_max = float(thresholds.get("ma_extension_max", 0.60))
    require_volume_confirm = bool(thresholds.get("require_volume_confirm", False))

    keep: List[str] = []
    drop_detail: Dict[str, str] = {}

    for _, row in df.iterrows():
        code = str(row["code"])
        hist = histories.get(code)
        if hist is None or len(hist) == 0:
            drop_detail[code] = "历史行情缺失"
            continue

        close = hist["close"] if "close" in hist.columns else None
        volume = hist["volume"] if "volume" in hist.columns else None
        if close is None or close.dropna().empty:
            drop_detail[code] = "收盘价序列为空"
            continue

        last_close = float(close.dropna().iloc[-1])
        ma = _moving_average(close, ma_window, min_points=60)
        if ma is None:
            ma = _moving_average(close, ma_window, min_points=30)
            ma_note = "MA 数据不足，用近似值"
        else:
            ma_note = ""

        # 规则 1: 均线关系（攻/防两套）
        #   防守态：必须站上 MA（跌破即出局），且距 MA 太远也不追高；
        #   进攻态：允许在 MA 附近启动，但「跌破 MA 且放量」仍出局（放量破位）。
        vol_base = None
        last_vol = None
        if volume is not None and not volume.dropna().empty:
            vol_base = volume.dropna().tail(20).mean()
            last_vol = float(volume.dropna().iloc[-1])

        if ma is not None:
            extension = (last_close - ma) / ma if ma else 0.0
            if require_above_ma and last_close < ma:
                drop_detail[code] = f"未站上MA{ma_window}（现价 {last_close:.2f} < MA {ma:.2f}）"
                continue
            if extension > ma_extension_max:
                drop_detail[code] = f"距MA{ma_window}偏离 {extension:.0%} > {ma_extension_max:.0%}（追高）"
                continue
            if require_volume_confirm and last_close >= ma:
                # 向上突破要有量（缩量上攻不算确认）；跌破情形由「放量破位」规则处理
                if vol_base and last_vol is not None and last_vol < vol_ratio * vol_base:
                    drop_detail[code] = f"上攻无量（{last_vol:.0f} < {vol_ratio}x{vol_base:.0f}）"
                    continue

        # 规则 1b: 跌破 MA 且放量（放量破位，两套口径都排除）
        if ma is not None and last_close < ma:
            if vol_base and last_vol is not None and last_vol > vol_ratio * vol_base:
                drop_detail[code] = f"跌破MA{ma_window}且放量({last_vol:.0f}>{vol_ratio}x{vol_base:.0f})"
                continue

        # 规则 2: 主力资金 5 日净流出
        outflow = flows.get(code)
        if outflow is not None and outflow > outflow_threshold:
            drop_detail[code] = f"5日主力净流出占比 {outflow:.1%} > {outflow_threshold:.0%}"
            continue

        # 规则 3: GARCH 波动率防暴雷
        garch_vol = garch_volatility_forecast(close)
        if garch_vol is not None and garch_vol > garch_max:
            drop_detail[code] = f"GARCH日波动率预测 {garch_vol:.2%} > {garch_max:.0%}"
            continue

        df.loc[df["code"] == code, "ma200"] = ma
        df.loc[df["code"] == code, "garch_vol_forecast"] = garch_vol
        df.loc[df["code"] == code, "main_outflow_5d_ratio"] = outflow
        # 进攻席位需要的确定性技术事实（全部用已下载的日线，零额外请求）：
        #   ret_60d / ret_20d —— 动量与拥挤度（铁律：60 日涨幅 > 100% 需降权）
        #   vol_ratio_20 —— 放量突破口径
        #   turnover_pct —— 换手率在���市场股票池中的分位（铁律：> 95% 需降权）
        df.loc[df["code"] == code, "ret_60d"] = _window_return(close, 60)
        df.loc[df["code"] == code, "ret_20d"] = _window_return(close, 20)
        df.loc[df["code"] == code, "vol_ratio_20"] = _volume_ratio(volume, 20)
        df.loc[df["code"] == code, "turnover_pct"] = turnover_pct_map.get(code)
        if ma_note:
            notes.append(f"{code}: {ma_note}")
        keep.append(code)

    df = df.loc[df["code"].isin(keep)].copy()
    notes.append(f"Stage3 剔除 {len(drop_detail)} 只：{drop_detail}")
    if df.empty:
        return df, notes

    sort_col = "stage2_score" if "stage2_score" in df.columns else "score"
    df = df.sort_values(sort_col, ascending=False).head(top_n).reset_index(drop=True)
    notes.append(f"Stage3 输出 Top {len(df)}")
    return df, notes


__all__ = ["stage3_technical_filter", "garch_volatility_forecast"]
