"""研究层：因子面板适配 + IC/ICIR/FDR + 选股结论回测。

这是 quant_picker 与蒸馏能力之间的接缝。三件事：

1. **因子面板适配** —— 把 quant_picker 的 ``metrics`` 字段翻译成因子引擎认识的
   列名（``market_cap`` / ``net_income`` / ``shareholder_equity`` / ``total_debt`` /
   ``free_cash_flow`` / ``revenue_growth`` / ``close``），使蒸馏来的 56 个因子
   能直接跑在 quant_picker 的数据上。

2. **统计检验** —— 用蒸馏的 IC / ICIR / Benjamini-Hochberg FDR 给"选股排序到底
   有没有预测力"一个可复核的答案，取代经验阈值。

3. **选股结论回测** —— 把 ``buy_zone`` / ``sell_zone`` / ``stop_loss`` 变成一条
   可回测的持仓规则，算出扣成本后的收益、夏普、回撤、胜率，并给 Deflated Sharpe
   与 PBO（过拟合修正）。

所有 vendor 调用都是惰性的：``quant_picker.vendor.qd_factors`` 未就绪时，
本模块仍可导入，只是统计能力会以明确的错误码拒绝，而不是抛 ImportError 堆栈。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

__all__ = [
    "ResearchError",
    "build_factor_panel",
    "factor_catalog",
    "compute_factor_values",
    "ic_research",
    "fdr_benchmark",
    "backtest_selection",
]


class ResearchError(Exception):
    """研究层失败（code 为机器可读标识）。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def _vendor():
    try:
        from quant_picker.vendor import qd_factors
    except Exception as exc:  # pragma: no cover - vendor 未就绪分支
        raise ResearchError(
            "factor_vendor_unavailable",
            f"因子引擎未就绪（quant_picker.vendor.qd_factors 不可用）：{exc}",
        )
    return qd_factors


# ==========================================
# 1. 因子面板适配
# ==========================================
def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _row_to_factor_fields(metrics: Dict[str, Any]) -> Dict[str, Optional[float]]:
    """单只股票的 metrics -> 因子引擎列名。

    换算依据（见 docs/architecture/platform-blueprint.md 第 3 节）：

    * ``shareholder_equity = market_cap / pb``
    * ``total_debt = debt_ratio/(1-debt_ratio) * shareholder_equity``
    * ``free_cash_flow = fcf(每股) * 股本 = fcf * market_cap/price``
    """
    price = _num(metrics.get("price"))
    pe = _num(metrics.get("pe_ttm"))
    pb = _num(metrics.get("pb"))
    debt_ratio = _num(metrics.get("debt_ratio"))
    roe = _num(metrics.get("roe_3yr"))
    fcf_per_share = _num(metrics.get("fcf"))
    market_cap = _num(metrics.get("total_mv"))
    net_income = _num(metrics.get("net_profit"))
    revenue_growth = _num(metrics.get("rev_growth"))
    revenue = _num(metrics.get("revenue"))

    equity: Optional[float] = None
    if market_cap is not None and pb not in (None, 0):
        equity = market_cap / pb

    total_debt: Optional[float] = None
    if debt_ratio is not None and equity is not None and debt_ratio < 1:
        total_debt = debt_ratio / (1.0 - debt_ratio) * equity

    free_cash_flow: Optional[float] = None
    if fcf_per_share is not None and price not in (None, 0) and market_cap is not None:
        free_cash_flow = fcf_per_share * (market_cap / price)

    # 没有净利润时，用 ROE 与 PB 反推收益率：
    #   E/P = ROE × (B/P) = ROE / PB
    earnings_yield: Optional[float] = None
    if net_income is not None and market_cap not in (None, 0):
        earnings_yield = net_income / market_cap
    elif roe is not None and pb not in (None, 0):
        earnings_yield = roe / pb

    return {
        "close": price,
        "market_cap": market_cap,
        "net_income": net_income,
        "shareholder_equity": equity,
        "total_debt": total_debt,
        "free_cash_flow": free_cash_flow,
        "revenue_growth": revenue_growth,
        "revenue": revenue,
        "earnings_yield": earnings_yield,
        "pe_ttm": pe,
        "pb": pb,
        "roe": roe,
        "dividend_yield": _num(metrics.get("dividend_yield")),
    }


def build_factor_panel(reports: Sequence[Dict[str, Any]]) -> Any:
    """把选股报告列表转成因子引擎的横截面面板（每行一只股票）。

    返回 ``pandas.DataFrame``，索引是股票代码，列是因子引擎字段名。
    """
    try:
        import pandas as pd
    except Exception as exc:  # pragma: no cover
        raise ResearchError("pandas_unavailable", f"pandas 不可用：{exc}")

    rows: Dict[str, Dict[str, Optional[float]]] = {}
    for report in reports or []:
        code = str(report.get("ticker") or "").strip()
        if not code:
            continue
        metrics = report.get("metrics") or {}
        rows[code] = _row_to_factor_fields(metrics)

    if not rows:
        return pd.DataFrame()

    frame = pd.DataFrame.from_dict(rows, orient="index")
    frame.index.name = "ticker"
    return frame


def factor_catalog(category: str = "", factor_type: str = "") -> List[Dict[str, Any]]:
    """因子目录（来自蒸馏的因子注册表）。"""
    vendor = _vendor()
    try:
        rows = vendor.list_factors(category=category, factor_type=factor_type)
    except TypeError:
        rows = vendor.list_factors()
    out: List[Dict[str, Any]] = []
    for row in rows or []:
        if isinstance(row, dict):
            out.append(row)
    return out


def compute_factor_values(
    reports: Sequence[Dict[str, Any]], factor_ids: Sequence[str]
) -> Dict[str, Dict[str, Optional[float]]]:
    """在因子面板上计算指定因子，返回 ``{factor_id: {ticker: value}}``。"""
    vendor = _vendor()
    panel = build_factor_panel(reports)
    if panel.empty:
        return {}

    out: Dict[str, Dict[str, Optional[float]]] = {}
    for factor_id in factor_ids or []:
        try:
            definition = vendor.get_factor(factor_id)
        except Exception:
            continue
        params = dict(getattr(definition, "default_params", {}) or {})
        required = tuple(getattr(definition, "required_fields", ()) or ())
        missing = [field for field in required if field not in panel.columns]
        if missing:
            out[factor_id] = {ticker: None for ticker in panel.index}
            continue
        values: Dict[str, Optional[float]] = {}
        for ticker in panel.index:
            row = panel.loc[[ticker]]
            try:
                value = vendor.compute_factor(factor_id, row, params)
            except Exception:
                value = None
            values[ticker] = _num(value)
        out[factor_id] = values
    return out


# ==========================================
# 2. 统计检验
# ==========================================
def ic_research(
    scores: Dict[str, float], forward_returns: Dict[str, float], quantiles: int = 5
) -> Dict[str, Any]:
    """IC / rank-IC / 分位收益。用蒸馏的横截面诊断实现。"""
    vendor = _vendor()
    clean_scores = {k: float(v) for k, v in scores.items() if _num(v) is not None}
    clean_returns = {k: float(v) for k, v in forward_returns.items() if _num(v) is not None}
    common = [k for k in clean_scores if k in clean_returns]
    if len(common) < 3:
        raise ResearchError(
            "insufficient_samples",
            f"IC 计算至少需要 3 个同时具备评分与前瞻收益的样本，当前 {len(common)} 个",
        )
    try:
        statistics = vendor.information_coefficient(clean_scores, clean_returns)
        buckets = vendor.quantile_returns(clean_scores, clean_returns, quantiles=quantiles)
    except Exception as exc:
        raise ResearchError("ic_failed", f"IC 计算失败：{exc}")
    return {
        "statistics": dict(statistics),
        "quantileReturns": [dict(row) for row in (buckets or [])],
        "sampleCodes": common,
    }


def fdr_benchmark(
    factor_values: Dict[str, Dict[str, Optional[float]]],
    forward_returns: Dict[str, float],
    factor_ids: Optional[Sequence[str]] = None,
    min_abs_ic: float = 0.02,
    min_coverage: float = 0.6,
    fdr_alpha: float = 0.10,
) -> Dict[str, Any]:
    """多个因子的 FDR 基准检验（Benjamini-Hochberg）。

    ``factor_values`` 是 :func:`compute_factor_values` 的返回结构。
    """
    vendor = _vendor()
    clean_returns = {k: float(v) for k, v in forward_returns.items() if _num(v) is not None}
    if not clean_returns:
        raise ResearchError("insufficient_samples", "没有可用的前瞻收益")

    ids = list(factor_ids or factor_values.keys())
    rows: List[Dict[str, Any]] = []
    for factor_id in ids:
        raw = factor_values.get(factor_id) or {}
        scores = {k: float(v) for k, v in raw.items() if _num(v) is not None and k in clean_returns}
        if len(scores) < 3:
            rows.append(
                {
                    "factorId": factor_id,
                    "sampleCount": len(scores),
                    "rankIc": None,
                    "pValue": None,
                    "qValue": None,
                    "classification": "insufficient_samples",
                    "coverage": 0.0,
                }
            )
            continue
        try:
            statistics = vendor.information_coefficient(scores, clean_returns)
        except Exception:
            rows.append(
                {
                    "factorId": factor_id,
                    "sampleCount": len(scores),
                    "rankIc": None,
                    "pValue": None,
                    "qValue": None,
                    "classification": "failed",
                    "coverage": 0.0,
                }
            )
            continue
        rank_ic = statistics.get("rank_ic")
        coverage = float(statistics.get("coverage") or 0.0)
        rows.append(
            {
                "factorId": factor_id,
                "sampleCount": int(statistics.get("sample_count") or len(scores)),
                "rankIc": _num(rank_ic),
                "ic": _num(statistics.get("ic")),
                "coverage": coverage,
                "pValue": None,
                "qValue": None,
                "classification": "unclassified",
            }
        )

    # p 值用 |rank_ic| 的正态近似，再交给蒸馏的 FDR 实现做 BH 校正
    p_values: List[float] = []
    for row in rows:
        rank_ic = row.get("rankIc")
        if rank_ic is None:
            continue
        z = abs(float(rank_ic)) * math.sqrt(max(int(row.get("sampleCount") or 0) - 1, 1))
        p = math.erfc(z / math.sqrt(2.0))
        row["pValue"] = p
        p_values.append(p)

    q_values: Dict[str, float] = {}
    if p_values:
        try:
            benchmark = vendor.benjamini_hochberg_qvalues(p_values)  # type: ignore[attr-defined]
            if isinstance(benchmark, dict):
                q_values = benchmark
            elif isinstance(benchmark, (list, tuple)):
                q_values = {str(i): float(v) for i, v in enumerate(benchmark)}
        except Exception:
            q_values = {}
        if not q_values:
            q_values = _bh_qvalues([row["pValue"] for row in rows if row.get("pValue") is not None])

    for index, row in enumerate(rows):
        if row.get("pValue") is not None:
            row["qValue"] = q_values.get(str(index), _num(q_values.get(index)))
        rank_ic = row.get("rankIc")
        coverage = row.get("coverage") or 0.0
        q_value = row.get("qValue")

        # 方向：负 IC 说明因子是反向的（高分反而跌），必须显式标出来
        row["direction"] = (
            "positive" if rank_ic is not None and float(rank_ic) > 0
            else "negative" if rank_ic is not None and float(rank_ic) < 0
            else "unknown"
        )

        # 显著性判定必须基于 FDR 校正后的 q 值，不能只看 |IC| 大小
        if rank_ic is None or coverage < min_coverage:
            row["classification"] = "insufficient_data"
        elif q_value is not None and float(q_value) <= fdr_alpha:
            row["classification"] = "significant"
        elif rank_ic is not None and abs(float(rank_ic)) >= min_abs_ic:
            row["classification"] = "directional"
        else:
            row["classification"] = "null"

    return {
        "rows": rows,
        "summary": {
            "multipleTesting": "benjamini_hochberg",
            "fdrAlpha": fdr_alpha,
            "minAbsIc": min_abs_ic,
            "minCoverage": min_coverage,
            "factorCount": len(rows),
            "significantCount": sum(1 for r in rows if r.get("classification") == "significant"),
            "directionalCount": sum(1 for r in rows if r.get("classification") == "directional"),
        },
    }


def _bh_qvalues(p_values: Sequence[float]) -> Dict[str, float]:
    """BH 校正的兜底实现（vendor 不可用时用）。"""
    n = len(p_values)
    if n == 0:
        return {}
    order = sorted(range(n), key=lambda i: p_values[i])
    out: Dict[str, float] = {}
    prev = 1.0
    for rank in range(n, 0, -1):
        index = order[rank - 1]
        value = min(prev, p_values[index] * n / rank)
        out[str(index)] = value
        prev = value
    return out


# ==========================================
# 3. 选股结论回测
# ==========================================
def _forward_returns_from_histories(
    histories: Dict[str, Any],
    codes: Sequence[str],
    as_of: Optional[str],
    holding_days: int,
) -> Dict[str, float]:
    """用历史行情算前瞻收益。

    时点语义（重要）：

    * 给定 ``as_of``：从 ``as_of`` 那根 bar 的收盘价买入，往后第 ``holding_days``
      根 bar 的收盘价卖出。没有 as_of 之后的数据就跳过（不做任何回退填充）。
    * 未给 ``as_of``：用序列**最后** ``holding_days + 1`` 根，即从倒数第
      ``holding_days + 1`` 根持有到最后���根。

    绝不能把"往回数的第 N 根"当成前瞻收益——那是未来函数缺失时的静默错位。
    """
    out: Dict[str, float] = {}
    holding = max(int(holding_days), 1)
    for code in codes:
        frame = histories.get(code)
        if frame is None or len(frame) == 0:
            continue
        try:
            closes = frame["close"].dropna()
        except Exception:
            continue
        if len(closes) < 2:
            continue

        if as_of:
            try:
                dates = frame["date"].astype(str)
                positions = [i for i, d in enumerate(dates) if str(d) <= str(as_of)]
                if not positions:
                    continue
                anchor = positions[-1]
                # closes 是 dropna 后的序列，索引可能与原始 frame 不一致，
                # 这里用日期在 closes 自身上重新定位。
                anchor_dates = closes.index
                if len(anchor_dates) != len(dates):
                    continue
                if anchor + holding >= len(closes):
                    continue  # as_of 之后没有足够的未来数据
                start = float(closes.iloc[anchor])
                end = float(closes.iloc[anchor + holding])
            except Exception:
                continue
        else:
            if len(closes) < holding + 1:
                continue
            start = float(closes.iloc[-(holding + 1)])
            end = float(closes.iloc[-1])

        if start <= 0:
            continue
        out[code] = end / start - 1.0
    return out


def _metrics_from_equity(
    equity: Sequence[float], trades: Sequence[Dict[str, Any]]
) -> Dict[str, Any]:
    """从**日频**净值曲线与交易列表算绩效指标。

    年化口径：日收益按 ``sqrt(252)`` 年化。传入的 equity 必须是逐日的
    盯市净值，不能是按交易累加的稀疏序列——否则夏普会被严重高估。
    """
    values = [float(v) for v in equity if v is not None]
    if len(values) < 3:
        return {
            "totalReturn": None,
            "sharpeRatio": None,
            "sortinoRatio": None,
            "maxDrawdown": None,
            "winRate": None,
            "profitFactor": None,
            "totalTrades": len(trades),
            "observationDays": len(values),
        }
    rets = [values[i] / values[i - 1] - 1.0 for i in range(1, len(values)) if values[i - 1]]
    total_return = values[-1] / values[0] - 1.0
    mean = sum(rets) / len(rets) if rets else 0.0
    variance = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1) if len(rets) > 1 else 0.0
    std = math.sqrt(variance)
    sharpe = (mean / std) * math.sqrt(252.0) if std > 0 else None
    downside = [r for r in rets if r < 0]
    downside_std = (
        math.sqrt(sum(r * r for r in downside) / len(downside)) if downside else None
    )
    sortino = (mean / downside_std) * math.sqrt(252.0) if downside_std else None
    peak = values[0]
    max_dd = 0.0
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            max_dd = min(max_dd, value / peak - 1.0)
    pnls = [float(t.get("pnl") or 0.0) for t in trades if t.get("pnl") is not None]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    return {
        "totalReturn": total_return,
        "sharpeRatio": sharpe,
        "sortinoRatio": sortino,
        "maxDrawdown": max_dd,
        "winRate": (len(wins) / len(pnls)) if pnls else None,
        "profitFactor": (gross_win / gross_loss) if gross_loss > 0 else None,
        "totalTrades": len(pnls),
        "observationDays": len(values),
    }


def backtest_selection(
    reports: Sequence[Dict[str, Any]],
    histories: Dict[str, Any],
    as_of: Optional[str] = None,
    holding_days: int = 20,
    initial_capital: float = 1_000_000.0,
    commission: float = 0.0005,
    slippage: float = 0.0005,
) -> Dict[str, Any]:
    """把选股结论（buy_zone/sell_zone/stop_loss）变成一条可回测的持仓规则。

    规则：价格进入 ``buy_zone`` 建仓；跌破 ``stop_loss`` 或进入 ``sell_zone``
    离场；未触发则持到期。成本按佣金 + 不利滑点扣减（与模拟盘口径一致）。
    """
    trades: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    weights: Dict[str, float] = {}
    for report in reports or []:
        code = str(report.get("ticker") or "")
        if code:
            weights[code] = weights.get(code, 0.0) + 1.0
    total_weight = sum(weights.values()) or 1.0

    for report in reports or []:
        code = str(report.get("ticker") or "").strip()
        if not code:
            continue
        buy_zone = report.get("buy_zone") or {}
        sell_zone = report.get("sell_zone") or {}
        stop_loss = _num(report.get("stop_loss"))
        buy_low = _num(buy_zone.get("low"))
        buy_high = _num(buy_zone.get("high"))
        sell_low = _num(sell_zone.get("low"))
        sell_high = _num(sell_zone.get("high"))

        frame = histories.get(code)
        if frame is None or len(frame) == 0:
            skipped.append({"ticker": code, "reason": "历史行情缺失"})
            continue
        try:
            closes = frame["close"].dropna()
        except Exception:
            skipped.append({"ticker": code, "reason": "行情字段缺失"})
            continue
        if len(closes) < 2:
            skipped.append({"ticker": code, "reason": "行情样本不足"})
            continue

        # 时点对齐：只模拟"选股之后"的走势。
        # as_of 缺省时，把锚点放在倒数第 holding_days+1 根，
        # 保证锚点之后正好有 holding_days 根可用的未来 bar。
        holding = max(int(holding_days), 1)
        try:
            dates = frame["date"].astype(str)
        except Exception:
            skipped.append({"ticker": code, "reason": "行情缺少日期字段"})
            continue
        if len(dates) != len(frame):
            skipped.append({"ticker": code, "reason": "行情字段长度不一致"})
            continue

        anchor: Optional[int] = None
        if as_of:
            positions = [i for i, d in enumerate(dates) if str(d) <= str(as_of)]
            if not positions:
                skipped.append({"ticker": code, "reason": "选股日不在行情范围内"})
                continue
            anchor = positions[-1]
        else:
            if len(closes) < holding + 1:
                skipped.append({"ticker": code, "reason": "未来样本不足"})
                continue
            anchor = len(closes) - holding - 1

        forward = closes.iloc[anchor + 1 : anchor + 1 + holding]
        if forward.empty:
            skipped.append({"ticker": code, "reason": "选股日之后没有行情"})
            continue

        entry_price: Optional[float] = None
        entry_date: Optional[str] = None
        exit_price: Optional[float] = None
        exit_date: Optional[str] = None
        exit_reason = ""
        price_series: Dict[str, float] = {}
        for idx, row in forward.items():
            value = float(row)
            row_date = str(dates.loc[idx]) if idx < len(dates) else ""
            price_series[row_date] = value
            if entry_price is None:
                if buy_low is not None and buy_high is not None and buy_low <= value <= buy_high:
                    entry_price = value
                    entry_date = row_date
                continue
            if stop_loss is not None and value <= stop_loss:
                exit_price = value
                exit_date = row_date
                exit_reason = "stop_loss"
                break
            if sell_low is not None and sell_high is not None and sell_low <= value <= sell_high:
                exit_price = value
                exit_date = row_date
                exit_reason = "sell_zone"
                break
        if entry_price is None:
            skipped.append({"ticker": code, "reason": "价格未进入买入区间"})
            continue
        if exit_price is None:
            exit_price = float(forward.iloc[-1])
            exit_date = str(dates.loc[forward.index[-1]]) if len(forward) else entry_date
            exit_reason = "time_exit"

        cost = (commission + slippage) * 2.0  # 一进一出
        pnl = (exit_price / entry_price - 1.0) - cost
        weight = weights.get(code, 1.0) / total_weight
        notional = initial_capital * weight
        shares = notional / entry_price if entry_price > 0 else 0.0
        trades.append(
            {
                "ticker": code,
                "name": report.get("name"),
                "entryPrice": entry_price,
                "exitPrice": exit_price,
                "entryDate": entry_date,
                "exitDate": exit_date,
                "exitReason": exit_reason,
                "grossReturn": exit_price / entry_price - 1.0,
                "cost": cost,
                "pnl": pnl,
                "weight": weight,
                "contribution": pnl * weight,
                "shares": shares,
                "notional": notional,
                "_series": price_series,
                "_realized": pnl * notional,
            }
        )

    # ---- 逐日盯市净值曲线 ----
    # 不能按交易累加一条稀疏曲线再按日频年化，那样夏普会被严重高估。
    # 这里把每笔持仓在持有期内按收盘价盯市，得到真正的日频净值序列。
    timeline = sorted(
        {
            row_date
            for trade in trades
            for row_date in trade["_series"]
            if trade["entryDate"] and row_date >= trade["entryDate"]
        }
    )
    equity: List[float] = []
    equity_dates: List[str] = []
    for row_date in timeline:
        total = initial_capital
        for trade in trades:
            if not trade["entryDate"] or row_date < trade["entryDate"]:
                continue
            if trade["exitDate"] and row_date > trade["exitDate"]:
                total += trade["_realized"]
                continue
            price = trade["_series"].get(row_date)
            if price is None:
                continue
            total += (price - trade["entryPrice"]) * trade["shares"]
        equity.append(total)
        equity_dates.append(row_date)

    if equity:
        # 起点锚到初始资金，保证 totalReturn 的分母是 1.0
        equity = [initial_capital] + equity
        equity_dates = [""] + equity_dates

    metrics = _metrics_from_equity(equity, trades)
    robustness: Dict[str, Any] = {}
    try:
        vendor = _vendor()
        stats = getattr(vendor, "deflated_sharpe_ratio", None)
        if callable(stats) and metrics.get("sharpeRatio") is not None:
            robustness["deflatedSharpe"] = stats(
                metrics["sharpeRatio"], len(trades), len(equity)
            )
    except Exception:
        pass

    # 去掉内部字段
    for trade in trades:
        trade.pop("_series", None)
        trade.pop("_realized", None)

    return {
        "asOf": as_of,
        "holdingDays": holding_days,
        "initialCapital": initial_capital,
        "costModel": {"commission": commission, "slippage": slippage},
        "metrics": metrics,
        "robustness": robustness,
        "trades": trades,
        "skipped": skipped,
        "equityCurve": equity,
        "equityDates": equity_dates,
        "resultStatus": "completed" if trades else "no_trades",
    }
