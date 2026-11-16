"""Strategy API V2 兼容的策略运行时（回测内核）。

上游 QuantDinger 的 ``strategy_v2/runtime.py`` 有 129KB，耦合了数据适配、因子服务、
订单网关、组合风控与事件总线一整套。这里只蒸馏"把一个用户策略真正跑起来"所需的
最小内核：

    沙箱编译 -> 构建 context/data -> 逐 bar 驱动 -> 次日开盘成交 -> 逐日盯市 -> 绩效

与上游一致的原则：

* **无未来函数**：第 T 根 bar 产生的订单在第 T+1 根 bar 的**开盘价**成交；
  止损/止盈用当根 bar 的 low/high 判定，不看未来。
* **成本显式**：佣金与不利滑点单边计，计入成交价与手续费。
* **沙箱执行**：用户代码由 ``qd_strategy`` 的 ``safe_exec`` 在隔离子进程中编译，
  导入白名单与危险内建函数拦截与上游同等强度。

行情来自 quant_picker 内核缓存的 ``{code: DataFrame[date, open, high, low, close, volume, ...]}``。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

__all__ = ["StrategyRuntimeError", "run_strategy_backtest"]


class StrategyRuntimeError(Exception):
    """策略运行时失败（code 为机器可读标识）。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


# ==========================================
# 合约
# ==========================================
@dataclass
class Position:
    symbol: str
    amount: float = 0.0          # 持股数量（正数=多头）
    avg_cost: float = 0.0        # 持仓均价
    last_price: float = 0.0      # 最新价
    stop_price: Optional[float] = None
    target_price: Optional[float] = None

    @property
    def market_value(self) -> float:
        return self.amount * self.last_price

    def as_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "amount": self.amount,
            "avg_cost": self.avg_cost,
            "last_price": self.last_price,
            "market_value": self.market_value,
            "position_side": "long" if self.amount > 0 else ("short" if self.amount < 0 else "flat"),
        }


@dataclass
class Order:
    symbol: str
    kind: str                    # order / order_value / order_target / order_target_value / order_target_percent
    value: float
    reason: str = ""
    stop_loss_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None
    trailing_stop_pct: Optional[float] = None
    submitted_at: Any = None


@dataclass
class Fill:
    symbol: str
    date: Any
    price: float
    amount: float
    commission: float
    reason: str = ""
    kind: str = ""


@dataclass
class Portfolio:
    starting_cash: float
    cash: float
    positions: Dict[str, Position] = field(default_factory=dict)

    @property
    def total_value(self) -> float:
        return self.cash + sum(p.market_value for p in self.positions.values())


# ==========================================
# 符号与行情
# ==========================================
def _bare(symbol: str) -> str:
    """600519.SH -> 600519"""
    text = str(symbol or "").strip()
    for sep in (".",):
        if sep in text:
            head = text.split(sep)[0]
            if head.isdigit():
                return head
    return text


def normalize_symbol(symbol: Any) -> str:
    """把任意写法的标的代码归一化成纯代码（600519.SH -> 600519）。

    用户策略用规范符号（带交易所后缀），选股内核用纯代码；
    两边对账必须先归一化，否则交集恒为空。
    """
    return _bare(symbol)


def _match_frame(histories: Dict[str, Any], symbol: str) -> Optional[Any]:
    """在缓存里按 规范符号 -> 纯代码 -> 前缀 依次匹配。"""
    if symbol in histories:
        return histories[symbol]
    bare = _bare(symbol)
    if bare in histories:
        return histories[bare]
    for key, frame in histories.items():
        if _bare(key) == bare:
            return frame
    return None


class MarketData:
    """按 bar 切片的数据视图。``i`` 为当前 bar 序号。"""

    def __init__(self, histories: Dict[str, Any], timeline: List[Any], index: int) -> None:
        self._histories = histories
        self._timeline = timeline
        self._index = index
        self._cache: Dict[str, Any] = {}

    # -- 内部：取某标的截至当前 bar 的切片 --
    def _slice(self, symbol: str) -> Optional[Any]:
        if symbol in self._cache:
            return self._cache[symbol]
        frame = _match_frame(self._histories, symbol)
        if frame is None:
            self._cache[symbol] = None
            return None
        try:
            dates = frame["date"]
        except Exception:
            self._cache[symbol] = None
            return None
        current = self._timeline[self._index]
        mask = dates <= current
        sliced = frame[mask.to_numpy()]
        self._cache[symbol] = sliced
        return sliced

    def history(self, symbols: Any, count: int = 20, fields: Any = "close", frequency: str = "1d") -> Any:
        """``data.history(symbols, count, fields, frequency=)``

        单个标的返回 DataFrame，多个返回 ``{symbol: DataFrame}``。
        """
        if isinstance(symbols, str):
            sliced = self._slice(symbols)
            if sliced is None:
                return None
            frame = sliced.tail(int(count or 1))
            return self._select_fields(frame, fields)
        result: Dict[str, Any] = {}
        for symbol in list(symbols or []):
            sliced = self._slice(symbol)
            if sliced is None:
                continue
            result[symbol] = self._select_fields(sliced.tail(int(count or 1)), fields)
        return result

    @staticmethod
    def _select_fields(frame: Any, fields: Any) -> Any:
        if fields in (None, "", "close"):
            return frame
        if isinstance(fields, str):
            wanted = [fields]
        else:
            wanted = [str(f) for f in fields]
        available = [c for c in wanted if c in frame.columns]
        return frame[available] if available else frame

    def current(self, symbol: str, field: str = "close", frequency: str = "1d") -> Optional[float]:
        sliced = self._slice(symbol)
        if sliced is None or len(sliced) == 0:
            return None
        if field not in sliced.columns:
            return None
        value = sliced[field].iloc[-1]
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return None if (math.isnan(value) or math.isinf(value)) else value

    def __getitem__(self, symbol: str) -> Any:
        return self._slice(symbol)


class Context:
    """策略上下文。方法名与上游 Strategy API V2 一致。"""

    def __init__(self, params: Optional[Dict[str, Any]] = None) -> None:
        self.params: Dict[str, Any] = dict(params or {})
        self.universe: List[str] = []
        self.subscriptions: List[Dict[str, Any]] = []
        self.benchmark: Optional[str] = None
        self.warmup_bars: int = 0
        self.leverage_allowed: bool = False
        self.max_leverage: float = 1.0
        self.direction_mode: str = "long_only"
        self.metadata: Dict[str, Any] = {}
        self.current_dt: Any = None
        self.previous_trading_date: Any = None
        self.portfolio: Optional[Portfolio] = None
        self._default_protection: Dict[str, Any] = {}

    # -- 声明式 API --
    def set_universe(self, instruments: Any = None, index: Optional[str] = None, pool: Optional[str] = None) -> None:
        if index:
            self.universe = [str(index)]
        elif pool:
            self.universe = [f"pool:{pool}"]
        else:
            self.universe = [str(s) for s in (instruments or [])]

    def subscribe(self, frequency: str = "1d", fields: Any = "close") -> None:
        self.subscriptions.append({"frequency": frequency, "fields": fields})

    def set_warmup(self, bars: int) -> None:
        self.warmup_bars = int(bars or 0)

    def set_benchmark(self, symbol: str) -> None:
        self.benchmark = str(symbol)

    def allow_leverage(self, max_leverage: float = 1.0) -> None:
        self.leverage_allowed = float(max_leverage) > 1.0
        self.max_leverage = float(max_leverage)

    def set_metadata(self, direction_mode: Optional[str] = None, **extra: Any) -> None:
        if direction_mode:
            self.direction_mode = str(direction_mode)
        self.metadata.update(extra)

    def set_default_protection(self, stop_loss_pct: Optional[float] = None, take_profit_pct: Optional[float] = None) -> None:
        if stop_loss_pct is not None:
            self._default_protection["stop_loss_pct"] = float(stop_loss_pct)
        if take_profit_pct is not None:
            self._default_protection["take_profit_pct"] = float(take_profit_pct)

    def get_position(self, symbol: str, position_side: Optional[str] = None) -> Any:
        from types import SimpleNamespace

        if self.portfolio is None:
            return SimpleNamespace(amount=0.0, avg_cost=0.0, last_price=0.0, market_value=0.0, symbol=symbol, position_side="flat")
        pos = self.portfolio.positions.get(symbol)
        if pos is None:
            return SimpleNamespace(amount=0.0, avg_cost=0.0, last_price=0.0, market_value=0.0, symbol=symbol, position_side="flat")
        return SimpleNamespace(**pos.as_dict())

    def get_positions(self) -> Dict[str, Any]:
        from types import SimpleNamespace

        if self.portfolio is None:
            return {}
        return {
            symbol: SimpleNamespace(**pos.as_dict())
            for symbol, pos in self.portfolio.positions.items()
            if pos.amount != 0
        }


# ==========================================
# 主循环
# ==========================================
def _build_timeline(histories: Dict[str, Any], symbols: Sequence[str], start: Any = None, end: Any = None) -> List[Any]:
    dates = set()
    for symbol in symbols:
        frame = _match_frame(histories, symbol)
        if frame is None:
            continue
        try:
            for value in frame["date"]:
                dates.add(value)
        except Exception:
            continue
    timeline = sorted(dates)
    if start is not None:
        timeline = [d for d in timeline if d >= start]
    if end is not None:
        timeline = [d for d in timeline if d <= end]
    return timeline


def _bar(frame: Any, date: Any, field: str) -> Optional[float]:
    try:
        mask = frame["date"] == date
        rows = frame[mask.to_numpy()]
        if len(rows) == 0 or field not in rows.columns:
            return None
        value = rows[field].iloc[0]
        value = float(value)
    except Exception:
        return None
    return None if (math.isnan(value) or math.isinf(value)) else value


def run_strategy_backtest(
    code: str,
    histories: Dict[str, Any],
    initial_capital: float = 1_000_000.0,
    commission: float = 0.0005,
    slippage: float = 0.0005,
    params: Optional[Dict[str, Any]] = None,
    start: Any = None,
    end: Any = None,
    universe: Optional[Sequence[str]] = None,
    max_bars: int = 1200,
) -> Dict[str, Any]:
    """在沙箱里跑一个用户策略并给出回测结果。"""
    try:
        from quant_picker.vendor import qd_strategy
    except Exception as exc:  # pragma: no cover
        raise StrategyRuntimeError("strategy_vendor_unavailable", f"契约层不可用：{exc}")

    try:
        program = qd_strategy.compile_strategy_v2(code)
    except qd_strategy.StrategyV2ContractError as exc:
        raise StrategyRuntimeError(str(getattr(exc, "code", exc)), f"策略契约校验失败：{exc}") from exc
    except Exception as exc:
        raise StrategyRuntimeError("strategy_compile_failed", f"策略编译失败：{exc}") from exc

    namespace = program.namespace
    manifest = program.manifest
    payload = manifest.metadata() if hasattr(manifest, "metadata") else dict(manifest)

    # ---- 标的集合 ----
    symbols: List[str] = []
    for item in (payload.get("universe") or {}).get("instruments") or []:
        symbol = item.get("symbol") if isinstance(item, dict) else str(item)
        if symbol:
            symbols.append(str(symbol))
    if universe:
        symbols = [str(s) for s in universe]
    if not symbols:
        raise StrategyRuntimeError("strategy_universe_empty", "策略没有声明任何标的")

    timeline = _build_timeline(histories, symbols, start, end)
    if len(timeline) < 2:
        raise StrategyRuntimeError(
            "strategy_no_market_data",
            f"缓存里找不到这些标的的行情：{', '.join(symbols[:5])}",
        )
    if len(timeline) > max_bars:
        timeline = timeline[-max_bars:]

    context = Context(params=params)
    portfolio = Portfolio(starting_cash=float(initial_capital), cash=float(initial_capital))
    context.portfolio = portfolio

    pending: List[Order] = []
    fills: List[Fill] = []
    logs: List[str] = []
    # 每只标的最后一次下单的理由（用于回答"策略为什么买它"）
    order_reasons: Dict[str, str] = {}

    # ---- 把真实实现注入编译产物的 namespace ----
    TARGET_KINDS = ("order_target", "order_target_value", "order_target_percent")

    def _queue_order(kind: str, symbol: Any, value: Any, **kwargs: Any) -> None:
        order = Order(
            symbol=str(symbol),
            kind=kind,
            value=float(value or 0.0),
            reason=str(kwargs.get("reason") or ""),
            stop_loss_pct=kwargs.get("stop_loss_pct", context._default_protection.get("stop_loss_pct")),
            take_profit_pct=kwargs.get("take_profit_pct", context._default_protection.get("take_profit_pct")),
            trailing_stop_pct=kwargs.get("trailing_stop_pct"),
            submitted_at=timeline[index] if index < len(timeline) else None,
        )
        if order.reason:
            order_reasons[order.symbol] = order.reason
        if kind in TARGET_KINDS:
            # 同一标的的目标单只保留最新一条：目标语义在成交时才算差额，
            # 若不替换而是叠加，会导致连续两天重复建仓。
            pending[:] = [
                o for o in pending if not (o.symbol == order.symbol and o.kind in TARGET_KINDS)
            ]
        pending.append(order)

    def _price_now(symbol: str) -> Optional[float]:
        frame = _match_frame(histories, symbol)
        if frame is None:
            return None
        return _bar(frame, timeline[index], "close") if index < len(timeline) else None

    def _order_target_percent(symbol: Any, percent: Any, **kwargs: Any) -> None:
        # 只记目标比例，差额在成交时按当时的净值与持仓计算
        _queue_order("order_target_percent", symbol, float(percent or 0.0), **kwargs)

    def _order(symbol: Any, amount: Any, **kwargs: Any) -> None:
        _queue_order("order", symbol, amount, **kwargs)

    def _order_value(symbol: Any, value: Any, **kwargs: Any) -> None:
        _queue_order("order_value", symbol, float(value or 0.0), **kwargs)

    def _order_target(symbol: Any, amount: Any, **kwargs: Any) -> None:
        _queue_order("order_target", symbol, amount, **kwargs)

    def _order_target_value(symbol: Any, value: Any, **kwargs: Any) -> None:
        _queue_order("order_target_value", symbol, float(value or 0.0), **kwargs)

    def _get_position(symbol: Any, position_side: Optional[str] = None) -> Any:
        return context.get_position(str(symbol), position_side)

    def _get_positions() -> Dict[str, Any]:
        return context.get_positions()

    def _get_universe_stocks(*_args: Any, **_kwargs: Any) -> List[str]:
        return list(symbols)

    def _get_index_stocks(*_args: Any, **_kwargs: Any) -> List[str]:
        return list(symbols)

    def _log(*args: Any) -> None:
        logs.append(" ".join(str(a) for a in args))

    def _get_history(symbols_: Any, count: int = 20, fields: Any = "close", frequency: str = "1d") -> Any:
        return MarketData.history(MarketData(histories, timeline, index), symbols_, count, fields, frequency)

    def _history(symbols_: Any, count: int = 20, fields: Any = "close", frequency: str = "1d") -> Any:
        return _get_history(symbols_, count, fields, frequency)

    def _is_trade(*_args: Any, **_kwargs: Any) -> bool:
        return False

    def _get_order_status(*_args: Any, **_kwargs: Any) -> Dict[str, Any]:
        return {"status": "filled", "filled_quantity": 0.0, "filled_notional": 0.0}

    def _cancel_order(*_args: Any, **_kwargs: Any) -> None:
        return None

    def _consume_last_exit_reason(*_args: Any, **_kwargs: Any) -> Optional[str]:
        return None

    runtime_globals = {
        "order": _order,
        "order_value": _order_value,
        "order_target": _order_target,
        "order_target_value": _order_target_value,
        "order_target_percent": _order_target_percent,
        "get_position": _get_position,
        "get_positions": _get_positions,
        "get_universe_stocks": _get_universe_stocks,
        "get_index_stocks": _get_index_stocks,
        "get_history": _get_history,
        "history": _history,
        "log": _log,
        "is_trade": _is_trade,
        "get_order_status": _get_order_status,
        "cancel_order": _cancel_order,
        "consume_last_exit_reason": _consume_last_exit_reason,
    }
    namespace.update(runtime_globals)

    initialize = namespace.get("initialize")
    handle_data = namespace.get("handle_data")
    if initialize is None:
        raise StrategyRuntimeError("strategy_initialize_required", "策略缺少 initialize()")
    if handle_data is None:
        raise StrategyRuntimeError("strategy_handler_required", "策略缺少 handle_data()")

    # ---- initialize ----
    try:
        initialize(context)
    except StrategyRuntimeError:
        raise
    except Exception as exc:
        raise StrategyRuntimeError("strategy_initialize_failed", f"initialize 执行失败：{exc}") from exc

    # initialize 之后可能又声明了 universe
    if universe is None:
        symbols = []
        for item in (context.universe or []):
            symbols.append(str(item))
        if not symbols:
            for item in (payload.get("universe") or {}).get("instruments") or []:
                symbols.append(str(item.get("symbol")))
        timeline = _build_timeline(histories, symbols, start, end)
        if len(timeline) < 2:
            raise StrategyRuntimeError("strategy_no_market_data", "策略声明的标的没有可用行情")

    # ---- 逐 bar 驱动 ----
    equity_curve: List[float] = []
    equity_dates: List[Any] = []
    index = 0

    def _apply_protection(date: Any) -> List[Fill]:
        """止损/止盈：只用当根 bar 的 low/high，不看未来。"""
        out: List[Fill] = []
        for symbol, pos in list(portfolio.positions.items()):
            if pos.amount <= 0:
                continue
            frame = _match_frame(histories, symbol)
            if frame is None:
                continue
            low = _bar(frame, date, "low")
            high = _bar(frame, date, "high")
            exit_price = None
            exit_reason = ""
            if pos.stop_price is not None and low is not None and low <= pos.stop_price:
                exit_price = pos.stop_price
                exit_reason = "stop_loss"
            elif pos.target_price is not None and high is not None and high >= pos.target_price:
                exit_price = pos.target_price
                exit_reason = "take_profit"
            if exit_price is None:
                continue
            amount = pos.amount
            gross = exit_price * amount
            fee = gross * commission
            portfolio.cash += gross - fee
            pos.amount = 0.0
            pos.avg_cost = 0.0
            pos.stop_price = None
            pos.target_price = None
            out.append(
                Fill(
                    symbol=symbol,
                    date=date,
                    price=exit_price,
                    amount=-amount,
                    commission=fee,
                    reason=exit_reason,
                    kind="protection",
                )
            )
        return out

    for index, date in enumerate(timeline):
        # 1) 用上一根 bar 挂起的订单在本根开盘成交（无未来函数）
        if pending:
            for order in list(pending):
                frame = _match_frame(histories, order.symbol)
                if frame is None:
                    continue
                open_price = _bar(frame, date, "open")
                if not open_price:
                    continue
                pos = portfolio.positions.get(order.symbol)
                current = pos.amount if pos else 0.0

                # 目标类订单在成交时按"当时的净值与持仓"算差额
                if order.kind == "order_target_percent":
                    delta = (portfolio.total_value * order.value) / open_price - current
                elif order.kind == "order_target_value":
                    delta = order.value / open_price - current
                elif order.kind == "order_target":
                    delta = order.value - current
                elif order.kind == "order_value":
                    delta = order.value / open_price
                else:  # order：绝对股数增减
                    delta = order.value

                if abs(delta) < 1e-9:
                    continue
                direction = 1.0 if delta >= 0 else -1.0
                fill_price = open_price * (1.0 + direction * slippage)
                amount = abs(delta)
                gross = fill_price * amount
                fee = gross * commission
                if pos is None:
                    pos = Position(symbol=order.symbol)
                    portfolio.positions[order.symbol] = pos
                signed = direction * amount
                new_amount = pos.amount + signed
                if new_amount == 0:
                    portfolio.cash -= signed * fill_price - fee
                    pos.amount = 0.0
                    pos.avg_cost = 0.0
                    pos.stop_price = None
                    pos.target_price = None
                else:
                    if pos.amount == 0 or (pos.amount > 0) == (signed > 0):
                        total_cost = pos.avg_cost * pos.amount + signed * fill_price
                        pos.avg_cost = total_cost / new_amount if new_amount else 0.0
                    else:
                        # 反手：先平掉旧仓再开新仓，按均价近似处理
                        pos.avg_cost = fill_price
                    portfolio.cash -= signed * fill_price + fee
                    pos.amount = new_amount
                    if order.stop_loss_pct:
                        pos.stop_price = fill_price * (1.0 - float(order.stop_loss_pct))
                    if order.take_profit_pct:
                        pos.target_price = fill_price * (1.0 + float(order.take_profit_pct))
                fills.append(
                    Fill(
                        symbol=order.symbol,
                        date=date,
                        price=fill_price,
                        amount=signed,
                        commission=fee,
                        reason=order.reason,
                        kind=order.kind,
                    )
                )
            pending.clear()

        # 2) 止损/止盈先于策略信号判定
        protection_fills = _apply_protection(date)

        # 3) 驱动策略
        context.current_dt = date
        context.previous_trading_date = timeline[index - 1] if index > 0 else None
        snapshot = MarketData(histories, timeline, index)
        try:
            handle_data(context, snapshot)
        except Exception as exc:
            raise StrategyRuntimeError(
                "strategy_handler_failed",
                f"handle_data 在 {date} 执行失败：{type(exc).__name__}: {exc}",
            ) from exc

        # 4) 盯市
        for symbol, pos in portfolio.positions.items():
            frame = _match_frame(histories, symbol)
            price = _bar(frame, date, "close") if frame is not None else None
            if price is not None:
                pos.last_price = price
        equity_curve.append(portfolio.total_value)
        equity_dates.append(date)

    # ---- 汇总 ----
    trades = _summarize(fills, portfolio)
    metrics = _metrics(equity_curve, trades)
    total_value = portfolio.total_value or 1.0
    # 最终持仓权重：回答"策略现在想买什么、买多少"
    signals: Dict[str, Dict[str, Any]] = {}
    for symbol, pos in portfolio.positions.items():
        if pos.amount <= 0:
            continue
        signals[symbol] = {
            "action": "buy",
            "weight": round(pos.market_value / total_value, 6),
            "amount": pos.amount,
            "avgCost": round(pos.avg_cost, 6),
            "lastPrice": round(pos.last_price, 6),
            "reason": order_reasons.get(symbol, ""),
        }
    for symbol, reason in order_reasons.items():
        if symbol not in signals:
            signals[symbol] = {
                "action": "none",
                "weight": 0.0,
                "amount": 0.0,
                "avgCost": None,
                "lastPrice": None,
                "reason": reason,
            }
    return {
        "manifest": payload,
        "symbols": symbols,
        "metrics": metrics,
        "trades": trades,
        "signals": signals,
        "equityCurve": equity_curve,
        "equityDates": [str(d) for d in equity_dates],
        "logs": logs[-50:],
        "resultStatus": "completed" if trades else "no_trades",
        "barCount": len(timeline),
        "startDate": str(timeline[0]) if timeline else None,
        "endDate": str(timeline[-1]) if timeline else None,
        "costModel": {"commission": commission, "slippage": slippage},
        "initialCapital": initial_capital,
    }


def strategy_universe(code_source: str) -> List[str]:
    """读出策略自己声明的股票池（编译后的 manifest.universe）。"""
    from .strategies import compile_strategy

    manifest = compile_strategy(code_source)
    symbols: List[str] = []
    for item in (manifest.get("universe") or {}).get("instruments") or []:
        symbol = item.get("symbol") if isinstance(item, dict) else str(item)
        if symbol:
            symbols.append(str(symbol))
    return symbols


def has_history(histories: Dict[str, Any], symbol: str) -> bool:
    """缓存里是否已有这个标的的行情（600519.SH 与 600519 视为同一个）。"""
    return _match_frame(histories, symbol) is not None


def evaluate_strategy_signals(
    code_source: str,
    histories: Dict[str, Any],
    initial_capital: float = 1_000_000.0,
    commission: float = 0.0005,
    slippage: float = 0.0005,
    params: Optional[Dict[str, Any]] = None,
    start: Any = None,
    end: Any = None,
    max_bars: int = 1200,
) -> Dict[str, Any]:
    """跑一次用户策略，取它最终想买什么、买多少。

    策略按自己的 ``context.set_universe(...)`` 声明股票池，所以这里**不传候选池**——
    策略自己决定看哪些票；候选池的取舍交给调用方（取交集）。

    返回::

        {
          "signals": {code: {action, weight, amount, avgCost, lastPrice, reason}},
          "metrics": {...}, "trades": [...],
          "universe": [...], "errors": [...],
        }
    """
    result = run_strategy_backtest(
        code_source,
        histories,
        initial_capital=initial_capital,
        commission=commission,
        slippage=slippage,
        params=params,
        start=start,
        end=end,
        max_bars=max_bars,
    )
    return {
        "signals": result.get("signals") or {},
        "metrics": result.get("metrics") or {},
        "trades": result.get("trades") or [],
        "universe": result.get("symbols") or [],
        "manifest": result.get("manifest") or {},
        "equityCurve": result.get("equityCurve") or [],
        "resultStatus": result.get("resultStatus"),
        "startDate": result.get("startDate"),
        "endDate": result.get("endDate"),
    }


def _summarize(fills: List[Fill], portfolio: Portfolio) -> List[Dict[str, Any]]:
    """把成交流配对成交易记录（按标的 FIFO 近似）。"""
    open_lots: Dict[str, List[Dict[str, Any]]] = {}
    trades: List[Dict[str, Any]] = []
    for fill in fills:
        if fill.kind == "protection":
            continue
        lots = open_lots.setdefault(fill.symbol, [])
        if fill.amount > 0:
            lots.append({"price": fill.price, "amount": fill.amount, "date": fill.date})
            continue
        remaining = -fill.amount
        while remaining > 0 and lots:
            lot = lots[0]
            take = min(remaining, lot["amount"])
            # 成交价里已经含滑点（进出两侧），这里再扣双边佣金；
            # pnl 是**收益率**，不是金额，避免与股数相乘后放大。
            gross_return = fill.price / lot["price"] - 1.0
            pnl = gross_return - 2.0 * 0.0005
            trades.append(
                {
                    "symbol": fill.symbol,
                    "entryDate": str(lot["date"]),
                    "exitDate": str(fill.date),
                    "entryPrice": round(lot["price"], 4),
                    "exitPrice": round(fill.price, 4),
                    "amount": take,
                    "grossReturn": round(gross_return, 6),
                    "pnl": round(pnl, 6),
                    "reason": fill.reason or "signal",
                }
            )
            lot["amount"] -= take
            remaining -= take
            if lot["amount"] <= 1e-9:
                lots.pop(0)
    return trades


def _metrics(equity: Sequence[float], trades: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    from .research import _metrics_from_equity

    pseudo = [{"pnl": t.get("pnl")} for t in trades]
    return _metrics_from_equity(list(equity), pseudo)
