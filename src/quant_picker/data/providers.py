"""多源数据 Provider 注册表。

规约：infrastructure_config.data_pipeline_priority
    realtime_price_cn: ["AlphaFeed", "TickFlow", "akshare"]
    history_price_cn:  ["Baostock", "Tushare Pro"]
    financials_cn:     ["Tushare Pro", "akshare"]
    global_macro:      ["fred", "tradingview"]

AlphaFeed / TickFlow / tradingview 属于专有或需自建适配器的通道：
这里保留为优先槽位，若未安装对应 python 包则自动跳过并回落到下一档，
不会让整条流水线因为缺一个专有数据源而失败。
"""

from __future__ import annotations

import logging
import os
import queue
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

# cninfo 接口依赖 py_mini_racer(V8) 计算 token，非线程安全，需串行
_CNINFO_LOCK = threading.Lock()

from ..config import Settings
from ..errors import DataRateLimitError
from ._cache import atomic_pickle_dump, get_or_fetch_raw
from ._utils import norm_code
from .hengsheng import HengshengClient, bars_to_dataframe, mcode_tools_available, _quote_price

log = logging.getLogger(__name__)


@dataclass
class RealtimeQuote:
    """实时行情快照。"""

    code: str
    price: Optional[float]
    source: str
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    extra: Dict[str, Any] = field(default_factory=dict)


def _safe_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        f = float(value)
        if f != f:  # NaN
            return None
        return f
    except (TypeError, ValueError):
        return None


def _fetch_em_main_flow(code: str) -> Any:
    """东财个股主力资金流明细（实测通道）。"""
    import akshare as ak  # noqa: PLC0415

    market = "sh" if code.startswith(("6", "5")) else "sz"
    return ak.stock_individual_fund_flow(stock=code, market=market)


class DataTimeout(TimeoutError):
    """数据源调用超时。"""


_THREAD_LOCAL = threading.local()


class _PoolTask:
    __slots__ = ("func", "deadline", "done", "cancelled", "value", "error")

    def __init__(self, func: Callable[[], Any], deadline: float) -> None:
        self.func = func
        self.deadline = deadline
        self.done = threading.Event()
        self.cancelled = False
        self.value: Any = None
        self.error: Optional[BaseException] = None


def _default_io_pool_size() -> int:
    try:
        return max(16, int(os.environ.get("QUANT_IO_POOL_SIZE", "32")))
    except (TypeError, ValueError):
        return 32


class _DaemonWorkerPool:
    """有界守护线程池：复用空闲守护线程、支持取消未开始排队任务、进程退出不阻塞。"""

    def __init__(self, max_workers: Optional[int] = None) -> None:
        self._explicit_max = max(1, int(max_workers)) if max_workers is not None else None
        self._queue: queue.Queue[_PoolTask] = queue.Queue()
        self._lock = threading.Lock()
        self._workers: List[threading.Thread] = []
        self._in_flight = 0

    @property
    def max_workers(self) -> int:
        return self._explicit_max if self._explicit_max is not None else _default_io_pool_size()

    def _worker_loop(self) -> None:
        while True:
            task = self._queue.get()
            try:
                if task.cancelled:
                    continue
                _THREAD_LOCAL.deadline = task.deadline
                try:
                    task.value = task.func()
                except BaseException as exc:  # noqa: BLE001
                    task.error = exc
                finally:
                    _THREAD_LOCAL.deadline = None
            finally:
                with self._lock:
                    self._in_flight -= 1
                task.done.set()

    def submit(self, func: Callable[[], Any], deadline: float) -> _PoolTask:
        task = _PoolTask(func, deadline)
        with self._lock:
            self._workers = [t for t in self._workers if t.is_alive()]
            self._in_flight += 1
            if self._in_flight > len(self._workers) and len(self._workers) < self.max_workers:
                idx = len(self._workers) + 1
                thread = threading.Thread(
                    target=self._worker_loop,
                    daemon=True,
                    name=f"data-io-{idx}",
                )
                self._workers.append(thread)
                thread.start()
            self._queue.put(task)
        return task


_IO_POOL = _DaemonWorkerPool()


def _run_in_isolated_daemon_thread(
    func: Callable[[], Any],
    timeout: float,
    default: Any,
    label: str,
) -> Any:
    """回退到独立 daemon 线程（仅用于池内嵌套且显式要求更短超时的场景）。"""
    box: Dict[str, Any] = {"value": default, "error": None}

    def _runner() -> None:
        _THREAD_LOCAL.deadline = None
        try:
            box["value"] = func()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=_runner, daemon=True, name=f"data-{label}")
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise DataTimeout(f"数据源调用超时（{timeout}s）: {label}")
    if box["error"] is not None:
        raise box["error"]
    return box["value"]


def run_with_timeout(
    func: Any,
    timeout: float,
    default: Any = None,
    label: str = "",
    pool: Optional[_DaemonWorkerPool] = None,
) -> Any:
    """在复用的守护线程池里执行 func，最多等 timeout 秒。

    akshare / requests 内部不少调用没设超时，遇到被黑洞的数据源会长时间挂起；
    这里复用 daemon 线程池兜住，超时抛 DataTimeout，不拖垮整条流水线；
    池内嵌套调用时按剩余预算就地执行或走独立 daemon 线程，防止池内饥饿死锁。
    """
    import time  # noqa: PLC0415

    outer_deadline: Optional[float] = getattr(_THREAD_LOCAL, "deadline", None)
    if outer_deadline is not None:
        remaining = outer_deadline - time.monotonic()
        if remaining <= float(timeout) + 0.5:
            return func()
        return _run_in_isolated_daemon_thread(func, float(timeout), default, label)

    target_pool = pool or _IO_POOL
    deadline = time.monotonic() + float(timeout)
    task = target_pool.submit(func, deadline)
    if not task.done.wait(float(timeout)):
        task.cancelled = True
        raise DataTimeout(f"数据源调用超时（{timeout}s）: {label}")
    if task.error is not None:
        raise task.error
    return task.value


class Provider:
    """Provider 基类。子类实现具体 fetch 方法。"""

    name = "base"
    kind = "generic"

    def is_available(self) -> bool:
        return False

    def fetch_realtime(self, code: str) -> Optional[RealtimeQuote]:  # pragma: no cover - 抽象
        return None

    def fetch_history(self, code: str, start: str, end: str) -> Optional[Any]:  # pragma: no cover
        return None

    def fetch_fundamentals(self, code: str) -> Optional[Dict[str, Any]]:  # pragma: no cover
        return None

    def fetch_listing(self, code: str) -> Optional[Dict[str, Any]]:  # pragma: no cover
        """基础信息：上市日期 / 行业 / 总股本。"""
        return None

    def fetch_goodwill(self, code: str) -> Optional[float]:  # pragma: no cover
        """商誉 / 净资产（小数）。"""
        return None

    def fetch_dividend(
        self,
        code: str,
        price: Optional[float] = None,
        total_mv: Optional[float] = None,
        total_shares: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:  # pragma: no cover
        """股息率明细（近 12 个月已实施现金分红 / 现价）。"""
        return None

    def fetch_cashflow(
        self,
        code: str,
        total_shares: Optional[float] = None,
        price: Optional[float] = None,
        total_mv: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:  # pragma: no cover
        """自由现金流明细（元）。"""
        return None

    def fetch_pizzint(self) -> Optional[Dict[str, Any]]:  # pragma: no cover
        """DOUGHCON 哨兵明细（GPR 跳升代理）。"""
        return None

    def fetch_macro(self, indicator: str) -> Optional[float]:  # pragma: no cover
        return None


# ==========================================
# 实时行情
# ==========================================
class HengshengRealtimeProvider(Provider):
    """恒生/同花顺连接器实时行情（MCode hengsheng_market Connector）。"""

    name = "Hengsheng"
    kind = "realtime"

    def __init__(self, client: Optional[HengshengClient] = None) -> None:
        self.client = client or HengshengClient()

    def is_available(self) -> bool:
        return mcode_tools_available()

    def fetch_realtime(self, code: str) -> Optional[RealtimeQuote]:
        payload = self.client.latest_quote(code)
        price = _quote_price(payload)
        if price is None:
            return None
        quote = payload.get("quote") or {}
        return RealtimeQuote(
            code=code,
            price=price,
            source=f"{self.name}:quote",
            timestamp=str(payload.get("asOf") or datetime.now().isoformat(timespec="seconds")),
            extra={
                "dataDate": payload.get("dataDate"),
                "isFinal": payload.get("isFinal"),
                "previousClose": quote.get("previousClose"),
                "volume": quote.get("volume"),
                "amount": quote.get("amount"),
                "cacheStatus": payload.get("cacheStatus"),
            },
        )


class HengshengHistoryProvider(Provider):
    """恒生/同花顺连接器日线历史（前复权）。"""

    name = "Hengsheng"
    kind = "history"

    def __init__(self, client: Optional[HengshengClient] = None) -> None:
        self.client = client or HengshengClient()

    def is_available(self) -> bool:
        return mcode_tools_available()

    def fetch_history(self, code: str, start: str, end: str):
        # 后复权：与 Baostock adjustflag=2 口径一致；连接器对"复权+含当日"会拒绝，
        # HengshengClient 内部有自动降级链
        payload = self.client.daily_bars(code, start=start, end=end, adjustment="backward")
        return bars_to_dataframe(payload)


class AlphaFeedProvider(Provider):
    """专有实时行情通道。未安装 alfafeed 适配器时自动跳过。"""

    name = "AlphaFeed"
    kind = "realtime"

    def is_available(self) -> bool:
        try:
            import alfafeed  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_realtime(self, code: str) -> Optional[RealtimeQuote]:
        import alfafeed  # noqa: PLC0415

        price = _safe_float(alfafeed.get_price(code))
        if price is None:
            return None
        return RealtimeQuote(code=code, price=price, source=self.name)


class TickFlowProvider(Provider):
    """专有实时行情通道。未安装 tickflow 适配器时自动跳过。"""

    name = "TickFlow"
    kind = "realtime"

    def is_available(self) -> bool:
        try:
            import tickflow  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_realtime(self, code: str) -> Optional[RealtimeQuote]:
        import tickflow  # noqa: PLC0415

        price = _safe_float(tickflow.get_price(code))
        if price is None:
            return None
        return RealtimeQuote(code=code, price=price, source=self.name)


class AkshareRealtimeProvider(Provider):
    """akshare 实时行情。优先单只盘口，失败则回落到全市场快照。"""

    name = "akshare"
    kind = "realtime"

    def is_available(self) -> bool:
        try:
            import akshare  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_realtime(self, code: str) -> Optional[RealtimeQuote]:
        import akshare as ak  # noqa: PLC0415

        # 1) 单只盘口（轻量）
        try:
            bid = ak.stock_bid_ask_em(symbol=code)
            if bid is not None and not bid.empty:
                row = bid[bid["item"] == "最新"]
                if not row.empty:
                    price = _safe_float(row["value"].iloc[0])
                    if price:
                        return RealtimeQuote(code=code, price=price, source=f"{self.name}:bid_ask")
        except Exception as exc:  # noqa: BLE001
            log.debug("akshare stock_bid_ask_em 失败(%s): %s", code, exc)

        # 2) 全市场快照（较重，但覆盖全）
        try:
            spot = ak.stock_zh_a_spot_em()
            hit = spot[spot["代码"] == code]
            if not hit.empty:
                price = _safe_float(hit["最新价"].iloc[0])
                if price:
                    return RealtimeQuote(code=code, price=price, source=f"{self.name}:spot_em")
        except Exception as exc:  # noqa: BLE001
            log.debug("akshare stock_zh_a_spot_em 失败(%s): %s", code, exc)

        # 3) 兜底：日线最后一根收盘价（东方财富快照接口不可达时的降级）
        #    来源标签明确标注为 hist_last，便于识别这不是真正的实时价
        try:
            hist = ak.stock_zh_a_hist(
                symbol=code, period="daily", adjust="qfq"
            )
            if hist is not None and not hist.empty and "收盘" in hist.columns:
                price = _safe_float(hist["收盘"].iloc[-1])
                if price:
                    return RealtimeQuote(code=code, price=price, source=f"{self.name}:hist_last")
        except Exception as exc:  # noqa: BLE001
            log.debug("akshare stock_zh_a_hist 兜底失败(%s): %s", code, exc)

        return None


# ==========================================
# 历史行情
# ==========================================
class BaostockHistoryProvider(Provider):
    """Baostock 日线历史（前复权）。

    baostock 是全局会话，并发 login/logout 会互相破坏，因此加锁串行化。
    """

    name = "Baostock"
    kind = "history"

    _lock = threading.Lock()

    def is_available(self) -> bool:
        try:
            import baostock  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_history(self, code: str, start: str, end: str):
        import socket

        import baostock as bs  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415

        market = "sh" if code.startswith(("6", "5")) else "sz"
        symbol = f"{market}.{code}"
        with BaostockHistoryProvider._lock:
            # Baostock 自己的 socket 不设超时，靠全局默认值；
            # 实测个别代码会卡满 30 秒才报错，把整批拖死。
            # 仅在独立抓取子进程（fetch_worker）中临时收紧到 8 秒，
            # 避免在 Web 多线程主进程中污染并发请求（如 LLM 调用）的全局 socket 超时。
            in_worker = os.environ.get("QUANT_IS_FETCH_WORKER") == "1"
            previous_timeout = socket.getdefaulttimeout() if in_worker else None
            try:
                if in_worker:
                    socket.setdefaulttimeout(float(os.environ.get("QUANT_BAOSTOCK_TIMEOUT", "8")))
                lg = bs.login()
                try:
                    rs = bs.query_history_k_data_plus(
                        symbol,
                        "date,open,high,low,close,volume,amount,turn,pctChg",
                        start_date=start,
                        end_date=end,
                        frequency="d",
                        adjustflag="2",
                    )
                    rows = []
                    while rs.error_code == "0" and rs.next():
                        rows.append(rs.get_row_data())
                finally:
                    bs.logout()
            finally:
                if in_worker:
                    socket.setdefaulttimeout(previous_timeout)
        if not rows:
            return None
        df = pd.DataFrame(
            rows, columns=["date", "open", "high", "low", "close", "volume", "amount", "turn", "pct_chg"]
        )
        for col in ("open", "high", "low", "close", "volume", "amount", "turn", "pct_chg"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df["date"] = pd.to_datetime(df["date"])
        return df


class TushareHistoryProvider(Provider):
    """Tushare Pro 日线历史。需要 TUSHARE_TOKEN。"""

    name = "Tushare Pro"
    kind = "history"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def is_available(self) -> bool:
        return bool(self.settings.tushare_token)

    def fetch_history(self, code: str, start: str, end: str):
        import tushare as ts  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415

        pro = ts.pro_api(self.settings.tushare_token)
        df = pro.daily(ts_code=f"{code}.{'SH' if code.startswith('6') else 'SZ'}", start_date=start, end_date=end)
        if df is None or df.empty:
            return None
        df = df.rename(columns={"trade_date": "date", "vol": "volume"})
        df["date"] = pd.to_datetime(df["date"])
        for col in ("open", "high", "low", "close", "volume", "amount"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        return df.sort_values("date").reset_index(drop=True)


class AkshareHistoryProvider(Provider):
    """akshare 日线历史（前复权）。"""

    name = "akshare"
    kind = "history"

    def is_available(self) -> bool:
        try:
            import akshare  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_history(self, code: str, start: str, end: str):
        import akshare as ak  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415

        df = ak.stock_zh_a_hist(
            symbol=code,
            period="daily",
            start_date=start.replace("-", ""),
            end_date=end.replace("-", ""),
            adjust="qfq",
        )
        if df is None or df.empty:
            return None
        df = df.rename(
            columns={
                "日期": "date",
                "开盘": "open",
                "最高": "high",
                "最低": "low",
                "收盘": "close",
                "成交量": "volume",
                "成交额": "amount",
                "换手率": "turn",
                "涨跌幅": "pct_chg",
            }
        )
        if "date" not in df.columns:
            return None
        df["date"] = pd.to_datetime(df["date"])
        for col in ("open", "high", "low", "close", "volume", "amount", "turn", "pct_chg"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        return df.sort_values("date").reset_index(drop=True)


# ==========================================
# 财务数据
# ==========================================
class TushareFundamentalsProvider(Provider):
    name = "Tushare Pro"
    kind = "financials"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def is_available(self) -> bool:
        return bool(self.settings.tushare_token)

    def fetch_fundamentals(self, code: str) -> Optional[Dict[str, Any]]:
        import tushare as ts  # noqa: PLC0415

        pro = ts.pro_api(self.settings.tushare_token)
        ts_code = f"{code}.{'SH' if code.startswith('6') else 'SZ'}"
        out: Dict[str, Any] = {"code": code}

        try:
            daily_basic = pro.daily_basic(ts_code=ts_code)
            if daily_basic is not None and not daily_basic.empty:
                row = daily_basic.sort_values("trade_date").iloc[-1]
                out["pe_ttm"] = _safe_float(row.get("pe_ttm"))
                out["pb"] = _safe_float(row.get("pb"))
                out["total_mv"] = _safe_float(row.get("total_mv"))
                out["dv_ttm"] = _safe_float(row.get("dv_ttm"))
                out["list_date"] = row.get("list_date")
        except Exception as exc:  # noqa: BLE001
            log.debug("tushare daily_basic 失败(%s): %s", code, exc)

        try:
            fina = pro.fina_indicator(ts_code=ts_code)
            if fina is not None and not fina.empty:
                row = fina.sort_values("end_date").iloc[-1]
                out["roe_3yr"] = _safe_float(row.get("roe_3y"))
                out["debt_ratio"] = _safe_float(row.get("debt_to_assets"))
                out["goodwill_to_equity"] = _safe_float(row.get("goodwill_to_equity"))
                out["fcf"] = _safe_float(row.get("fcff")) or _safe_float(row.get("fcf"))
                out["revenue_growth"] = _safe_float(row.get("or_yoy"))
        except Exception as exc:  # noqa: BLE001
            log.debug("tushare fina_indicator 失败(%s): %s", code, exc)

        return out


class AkshareFundamentalsProvider(Provider):
    """akshare 基本面补全（新浪/百度/巨潮源，避开被墙的东方财富系）。

    - 估值：stock_zh_valuation_baidu -> PE(TTM) / PB / 总市值
    - 财务：stock_financial_abstract   -> 资产负债率 / ROE / 营收 / 净利润 / 营收增速
    - 行业：stock_profile_cninfo       -> 所属行业（用于申万一级行业限额）
    """

    name = "akshare"
    kind = "financials"

    def is_available(self) -> bool:
        try:
            import akshare  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    # -- 估值 ---------------------------------------------------------
    def _fetch_valuation(self, code: str) -> Dict[str, Any]:
        import akshare as ak  # noqa: PLC0415

        out: Dict[str, Any] = {}
        for indicator, key in (
            ("市盈率(TTM)", "pe_ttm"),
            ("市净率", "pb"),
            ("总市值", "total_mv"),
        ):
            try:
                df = ak.stock_zh_valuation_baidu(symbol=code, indicator=indicator, period="近一年")
                if df is None or df.empty:
                    continue
                value = _safe_float(df["value"].iloc[-1])
                if value is None:
                    continue
                if key == "total_mv":
                    value = value * 100_000_000.0  # 亿元 -> 元
                out[key] = value
            except Exception as exc:  # noqa: BLE001
                log.debug("baidu valuation %s(%s) 失败: %s", indicator, code, exc)
        return out

    # -- 财务 ---------------------------------------------------------
    def _fetch_financials(self, code: str) -> Dict[str, Any]:
        import akshare as ak  # noqa: PLC0415

        out: Dict[str, Any] = {}
        norm = norm_code(code) or str(code).strip()
        try:
            df = get_or_fetch_raw(
                "abstract",
                norm,
                lambda: ak.stock_financial_abstract(symbol=norm),
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("stock_financial_abstract 失败(%s): %s", code, exc)
            return out
        if df is None or df.empty:
            return out

        period_cols = [c for c in df.columns if str(c).isdigit()]
        if not period_cols:
            return out

        def _value(indicator: str, col: str) -> Optional[float]:
            hit = df[df["指标"].astype(str).str.strip() == indicator]
            if hit.empty:
                return None
            return _safe_float(hit[col].iloc[0])

        latest = period_cols[0]
        debt = _value("资产负债率", latest)
        if debt is not None:
            out["debt_ratio"] = debt / 100.0
        revenue = _value("营业总收入", latest)
        if revenue is not None:
            out["revenue"] = revenue
        profit = _value("归母净利润", latest)
        if profit is not None:
            out["net_profit"] = profit

        # 3 年 ROE：取最近三个年末（1231 结尾）的均值
        annual = [c for c in period_cols if str(c).endswith("1231")]
        roe_values: List[float] = []
        for col in annual[:3]:
            roe = _value("净资产收益率(ROE)", col)
            if roe is not None:
                roe_values.append(roe / 100.0)
        if roe_values:
            out["roe_3yr"] = sum(roe_values) / len(roe_values)

        # 营收增速（成长能力 -> 营业总收入增长率 / 营业总收入同比增长率）
        growth = df[
            df["指标"]
            .astype(str)
            .str.contains("营业总收入同比增长率|营业总收入增长率", na=False, regex=True)
        ]
        if not growth.empty:
            value = _safe_float(growth[latest].iloc[0])
            if value is not None:
                out["rev_growth"] = value / 100.0

        # 市盈率/市净率在财务摘要里也有（口径与百度不同，仅作交叉校验备用）
        return out

    # -- 行业 ---------------------------------------------------------
    def _fetch_industry(self, code: str) -> Dict[str, Any]:
        # 行业优先用全市场批量名录（新浪交易所名录 + Baostock 行业，一次调用取回全市场，快），
        # 名录里没有的个股才落到 cninfo 兜底。
        try:
            from .listing import get_listing

            info = get_listing(code)
        except Exception as exc:  # noqa: BLE001
            log.debug("批量名录行业查询失败(%s): %s", code, exc)
            info = None
        if info is not None and info.industry:
            return {"industry": info.industry}

        # cninfo 的接口需要 JS 引擎计算反爬 token（py_mini_racer / V8），
        # 该引擎不是线程安全的，并发调用会直接 native crash —— 必须串行加锁。
        import akshare as ak  # noqa: PLC0415

        with _CNINFO_LOCK:
            try:
                df = ak.stock_profile_cninfo(symbol=code)
            except Exception as exc:  # noqa: BLE001
                log.debug("stock_profile_cninfo 失败(%s): %s", code, exc)
                return {}
        if df is None or df.empty:
            return {}
        row = df.iloc[0]
        industry = row.get("所属行业")
        if industry is None or not str(industry).strip() or str(industry).strip() == "nan":
            return {}
        return {"industry": str(industry).strip()}

    def fetch_fundamentals(self, code: str) -> Optional[Dict[str, Any]]:
        out: Dict[str, Any] = {"code": code}
        out.update(self._fetch_valuation(code))
        out.update(self._fetch_financials(code))
        out.update(self._fetch_industry(code))
        return out


# ==========================================
# 基础信息（上市日期 / 行业 / 总股本）
# ==========================================
class ListingProvider(Provider):
    """全市场批量名录：上市日期 / 行业 / 总股本。

    一次调用取回全市场（新浪交易所名录 + Baostock 行业名录），不是逐股请求；
    命中磁盘缓存时几乎零成本。取不到的字段留 None。
    """

    name = "SinaListing"
    kind = "listing"

    def is_available(self) -> bool:
        try:
            import akshare  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_listing(self, code: str) -> Optional[Dict[str, Any]]:
        from .listing import get_listing_dict

        return get_listing_dict(code)


class CninfoListingProvider(Provider):
    """巨潮个股档案兜底：上市日期 / 所属行业。

    cninfo 接口依赖 py_mini_racer(V8) 计算反爬 token，非线程安全，必须串行加锁。
    """

    name = "CninfoListing"
    kind = "listing"

    def is_available(self) -> bool:
        try:
            import akshare  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_listing(self, code: str) -> Optional[Dict[str, Any]]:
        import akshare as ak  # noqa: PLC0415

        from .listing import normalize_date

        with _CNINFO_LOCK:
            try:
                df = ak.stock_profile_cninfo(symbol=code)
            except Exception as exc:  # noqa: BLE001
                log.debug("stock_profile_cninfo 失败(%s): %s", code, exc)
                return None
        if df is None or df.empty:
            return None

        row = df.iloc[0]
        out: Dict[str, Any] = {}
        name = row.get("A股简称")
        if name is not None and str(name).strip() not in {"", "nan", "None"}:
            out["name"] = str(name).strip()
        list_date = normalize_date(row.get("上市日期"))
        if list_date is not None:
            out["list_date"] = list_date
        industry = row.get("所属行业")
        if industry is not None and str(industry).strip() not in {"", "nan", "None"}:
            out["industry"] = str(industry).strip()
        return out or None


class GoodwillProvider(Provider):
    """新浪资产负债表：商誉 / 净资产（小数）。

    逐股接口（约 1~3 秒/只），只在补全额度内的候选股上调用；
    取不到返回 None，由上层按「数据不可得」处理。
    """

    name = "SinaGoodwill"
    kind = "goodwill"

    def is_available(self) -> bool:
        try:
            import akshare  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_goodwill(self, code: str) -> Optional[float]:
        from .goodwill import get_goodwill_to_equity

        return get_goodwill_to_equity(code)


class DividendProvider(Provider):
    """新浪分红明细：股息率（最近 12 个月已实施现金分红 / 现价）。

    逐股接口（约 0.2 秒/只）；取不到返回 None，由上层按「数据不可得」处理。
    """

    name = "SinaDividend"
    kind = "dividend"

    def is_available(self) -> bool:
        try:
            import akshare  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_dividend(
        self,
        code: str,
        price: Optional[float] = None,
        total_mv: Optional[float] = None,
        total_shares: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        from .dividend import get_dividend_detail

        return get_dividend_detail(
            code, price=price, total_mv=total_mv, total_shares=total_shares
        )


class CashFlowProvider(Provider):
    """自由现金流：财务摘要每股口径 × 总股本，回落到新浪现金流量表口径。

    逐股接口（约 0.5~2 秒/只）；取不到返回 None，由上层按「数据不可得」处理。
    """

    name = "SinaCashFlow"
    kind = "cashflow"

    def is_available(self) -> bool:
        try:
            import akshare  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_cashflow(
        self,
        code: str,
        total_shares: Optional[float] = None,
        price: Optional[float] = None,
        total_mv: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        from .cashflow import get_free_cash_flow_detail

        return get_free_cash_flow_detail(
            code, total_shares=total_shares, price=price, total_mv=total_mv
        )


class PublicMacroProvider(Provider):
    """公开宏观源：GPR 地缘政治风险指数 + ECB 欧元区长端利差。

    - GPR：Caldara & Iacoviello 官方月度导出（落盘缓存 24 小时）
    - 欧元区利差：ECB Data API 的「Long-term interest rate for convergence purposes」
      （DE / FR / IT 的 10Y 国债收益率，月频）
    """

    name = "public-macro"
    kind = "macro"

    def is_available(self) -> bool:
        try:
            import requests  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_macro(self, indicator: str) -> Optional[float]:
        from .macro_public import get_eu_spread_bp, get_gpr_index, get_gpr_percentile

        if indicator == "gpr_percentile":
            return get_gpr_percentile()
        if indicator == "gpr_index":
            return get_gpr_index()
        if indicator == "eu_spread_bp":
            return get_eu_spread_bp()
        return None

    def fetch_pizzint(self) -> Optional[Dict[str, Any]]:
        from .macro_public import get_pizzint

        return get_pizzint()


class TushareSnapshotProvider(Provider):
    """Tushare Pro 全市场快照：一次 daily_basic(trade_date) 调用取回全市场 PE/市值/股息率。

    比逐股调用快几个数量级，是 Stage 1 动态 PE 阈值的主要来源。
    """

    name = "Tushare Pro"
    kind = "snapshot"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def is_available(self) -> bool:
        return bool(self.settings.tushare_token)

    def fetch_snapshot(self, trade_date: Optional[str] = None):
        import tushare as ts  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415

        pro = ts.pro_api(self.settings.tushare_token)
        df = None
        dates = [trade_date] if trade_date else self._recent_trade_dates()
        for day in dates:
            try:
                df = pro.daily_basic(trade_date=day)
            except Exception as exc:  # noqa: BLE001
                log.debug("tushare daily_basic(%s) 失败: %s", day, exc)
                df = None
            if df is not None and not df.empty:
                break
        if df is None or df.empty:
            return None

        df = df.rename(
            columns={
                "ts_code": "ts_code",
                "trade_date": "trade_date",
                "close": "price",
                "total_mv": "total_mv",
                "float_mv": "float_mv",
                "dv_ttm": "dividend_yield",
            }
        )
        df["code"] = df["ts_code"].astype(str).str[:6]
        for col in ("price", "pe_ttm", "pb", "total_mv", "float_mv", "dividend_yield", "turnover_rate"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        # tushare 单位：市值是万元，股息率是百分数
        if "total_mv" in df.columns:
            df["total_mv"] = df["total_mv"] * 10_000.0
        if "float_mv" in df.columns:
            df["float_mv"] = df["float_mv"] * 10_000.0
        if "dividend_yield" in df.columns:
            df["dividend_yield"] = df["dividend_yield"] / 100.0
        return df

    @staticmethod
    def _recent_trade_dates(days: int = 7) -> List[str]:
        from datetime import datetime, timedelta

        out: List[str] = []
        today = datetime.now()
        for offset in range(0, days):
            day = (today - timedelta(days=offset)).strftime("%Y%m%d")
            out.append(day)
        return out


# ==========================================
# 宏观
# ==========================================
class BondMacroProvider(Provider):
    """akshare 中美国债收益率序列（US10Y 主通道）。

    「美国国债收益率10年」是百分数（4.94 表示 4.94%），统一 /100 转小数。
    """

    name = "akshare-bond"
    kind = "macro"

    def is_available(self) -> bool:
        try:
            import akshare  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_macro(self, indicator: str) -> Optional[float]:
        from .macro_cn import fetch_bond_rate

        return fetch_bond_rate(indicator)


class FredApiMacroProvider(Provider):
    """FRED api.stlouisfed.org 通道。需要 FRED_API_KEY（32 位小写字母数字）。"""

    name = "fred-api"
    kind = "macro"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def is_available(self) -> bool:
        return bool(self.settings.fred_api_key)

    def fetch_macro(self, indicator: str) -> Optional[float]:
        from .macro_cn import fetch_fred_api, to_decimal

        series = FredMacroProvider.INDICATORS.get(indicator)
        if not series:
            return None
        raw = fetch_fred_api(series, self.settings.fred_api_key)
        if raw is None:
            return None
        return to_decimal(indicator, raw)


class FredMacroProvider(Provider):
    """FRED 美债收益率。优先带 Key 的 CSV 接口，否则用免 Key 的 fredgraph.csv。"""

    name = "fred"
    kind = "macro"

    INDICATORS = {
        "us10y": "DGS10",
        "us2y": "DGS2",
        "fed_funds": "DFEDTARU",
    }

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def is_available(self) -> bool:
        try:
            import requests  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_macro(self, indicator: str) -> Optional[float]:
        from .macro_cn import fetch_fred_graph, to_decimal

        series = self.INDICATORS.get(indicator)
        if not series:
            return None
        raw = fetch_fred_graph(series)
        if raw is None:
            return None
        return to_decimal(indicator, raw)


class TradingViewMacroProvider(Provider):
    """tradingview 通道占位。需自建适配器，未适配时跳过。"""

    name = "tradingview"
    kind = "macro"

    def is_available(self) -> bool:
        try:
            import tradingview  # noqa: F401,PLC0415

            return True
        except Exception:
            return False

    def fetch_macro(self, indicator: str) -> Optional[float]:
        import tradingview  # noqa: PLC0415

        value = tradingview.get_indicator(indicator)
        return _safe_float(value)


# ==========================================
# 注册表
# ==========================================
PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
)

#: 合格的历史行情帧最少要有多少根 K 线。MA200 需要 200 根，
#: 少于这个数就算拿到了也用不了技术过滤，硬取只会算出荒唐的结论。
MIN_HISTORY_ROWS = 60
#: 合格的历史行情帧必须有的列。
HISTORY_REQUIRED_COLUMNS = ("date", "close")


def _history_frame_usable(frame: Any) -> bool:
    """这份历史行情缓存能不能用。

    实测缓存里混进过只有 1 根 K 线、只有 date/close 两列的残帧
    （来源不明，但足以让 MA200 / GARCH 算出错结论且看不出来）。
    这里做一次完整性校验：行数够、必需列在，才算可用。
    """
    if frame is None:
        return False
    try:
        if getattr(frame, "empty", True):
            return False
        rows = len(frame)
        raw_columns = getattr(frame, "columns", None)
        columns = set(raw_columns) if raw_columns is not None else set()
    except Exception:  # noqa: BLE001
        return False
    if rows < MIN_HISTORY_ROWS:
        return False
    return all(col in columns for col in HISTORY_REQUIRED_COLUMNS)


def _port_listening(host: str, port: int, timeout: float = 0.6) -> bool:
    """本地端口有没有人在听。"""
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def dead_local_proxy() -> bool:
    """系统配了本地代理，但代理进程其实没在跑。

    典型场景：``HTTP_PROXY=http://127.0.0.1:7993``，代理软件被关掉了。
    这时 requests / akshare 的每一次调用都会抛 ProxyError，
    整条数据链（快照 → 基本面 → 行情）全断，
    症状是看板上一片空白，而真实原因只是「代理没开」。
    """
    from urllib.parse import urlparse

    for key in PROXY_ENV_KEYS:
        raw = (os.environ.get(key) or "").strip()
        if not raw:
            continue
        parsed = urlparse(raw if "://" in raw else "http://" + raw)
        host = (parsed.hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            continue
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if not _port_listening(host, port):
            return True
    return False


def sanitize_proxy_env() -> bool:
    """代理进程没跑时清掉代理环境变量，让请求改走直连。

    直连本来就能通（实测新浪行情接口直连 200），
    为了一个没启动的代理把整条数据链搭进去不划算。
    返回是否做了清理。
    """
    if not dead_local_proxy():
        return False
    removed = [key for key in PROXY_ENV_KEYS if os.environ.pop(key, None)]
    if removed:
        log.warning(
            "本地代理未运行（已移除 %s），本次改走直连", ", ".join(removed)
        )
    return bool(removed)


class ProviderRegistry:
    """按优先级排列的 provider 链，失败自动降级。"""

    REALTIME_ORDER = ["Hengsheng", "AlphaFeed", "TickFlow", "akshare"]
    # 历史行情的取数顺序（按"便宜且稳"排，实测耗时写在括号里）：
    #   akshare  —— 纯 HTTP，0.7 秒一只，不需要任何鉴权租约，最稳，默认首选；
    #   Baostock —— 进程内直连，但对个别代码 login/query 会各卡一次 socket 超时
    #                （实测合计 25 秒/只），只当 akshare 失败时的兜底；
    #   Hengsheng —— 同花顺连接器要走 CLI 子进程（单次 17~37 秒，且需要鉴权租约），
    #                从分离进程调用会静默失败或长时间挂住，只当兜底；
    #   Tushare Pro —— 需要 token，没配就跳过。
    HISTORY_ORDER = ["akshare", "Baostock", "Hengsheng", "Tushare Pro"]
    FUNDAMENTALS_ORDER = ["Tushare Pro", "akshare"]
    LISTING_ORDER = ["SinaListing", "CninfoListing"]
    GOODWILL_ORDER = ["SinaGoodwill"]
    DIVIDEND_ORDER = ["SinaDividend"]
    CASHFLOW_ORDER = ["SinaCashFlow"]
    PUBLIC_MACRO_ORDER = ["public-macro"]
    MACRO_ORDER = ["akshare-bond", "fred-api", "fred", "tradingview"]

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or Settings.from_env()
        # 代理进程没跑就别把所有请求都送进黑洞
        sanitize_proxy_env()
        self._realtime: Dict[str, Provider] = {
            p.name: p
            for p in (
                HengshengRealtimeProvider(),
                AlphaFeedProvider(),
                TickFlowProvider(),
                AkshareRealtimeProvider(),
            )
        }
        self._history: Dict[str, Provider] = {
            p.name: p
            for p in (
                HengshengHistoryProvider(),
                BaostockHistoryProvider(),
                TushareHistoryProvider(self.settings),
                AkshareHistoryProvider(),
            )
        }
        self._fundamentals: Dict[str, Provider] = {
            p.name: p
            for p in (
                TushareFundamentalsProvider(self.settings),
                AkshareFundamentalsProvider(),
            )
        }
        self._macro: Dict[str, Provider] = {
            p.name: p
            for p in (
                BondMacroProvider(),
                FredApiMacroProvider(self.settings),
                FredMacroProvider(self.settings),
                TradingViewMacroProvider(),
            )
        }
        self._listing: Dict[str, Provider] = {
            p.name: p
            for p in (
                ListingProvider(),
                CninfoListingProvider(),
            )
        }
        self._goodwill: Dict[str, Provider] = {
            p.name: p
            for p in (GoodwillProvider(),)
        }
        self._dividend: Dict[str, Provider] = {
            p.name: p
            for p in (DividendProvider(),)
        }
        self._cashflow: Dict[str, Provider] = {
            p.name: p
            for p in (CashFlowProvider(),)
        }
        self._public_macro: Dict[str, Provider] = {
            p.name: p
            for p in (PublicMacroProvider(),)
        }
        self._snapshot_cache: Optional[Any] = None
        self._snapshot_ts: Optional[datetime] = None
        self._snapshot_tushare_provider = TushareSnapshotProvider(self.settings)
        # 单次数据源调用的上限（秒）：akshare/requests 内部很多请求没设超时，
        # 数据源被黑洞时会长时间挂起，这里统一兜住。
        self.call_timeout = int(os.environ.get("QUANT_DATA_TIMEOUT", "25"))
        # 历史行情单独放宽：同花顺连接器每次调用要 17~37 秒（Electron 启动开销），
        # 45 秒会把慢股票误判成"历史行情缺失"
        self.history_timeout = int(os.environ.get("QUANT_HISTORY_TIMEOUT", "120"))
        # 公开宏观通道单独放宽：GPR 要下载官方 xls 导出文件，冷启动比普通接口慢
        self.macro_public_timeout = int(os.environ.get("QUANT_MACRO_TIMEOUT", "60"))

    # -- 实时 ---------------------------------------------------------
    def get_realtime_quote(self, code: str, timeout: Optional[int] = None) -> Optional[RealtimeQuote]:
        timeout = timeout if timeout is not None else self.call_timeout
        errors: List[str] = []
        for name in self.REALTIME_ORDER:
            provider = self._realtime.get(name)
            if provider is None or not provider.is_available():
                continue
            if self._circuit_open(name):
                errors.append(f"{name}: 已熔断（连续超时）")
                continue
            try:
                quote = run_with_timeout(
                    lambda p=provider: p.fetch_realtime(code),
                    timeout,
                    label=f"realtime:{name}:{code}",
                )
            except DataTimeout as exc:
                self._record_failure(name, str(exc))
                errors.append(f"{name}: {exc}")
                log.warning("实时行情 provider %s 超时(%s): %s", name, code, exc)
                continue
            except Exception as exc:  # noqa: BLE001
                self._record_failure(name, str(exc))
                errors.append(f"{name}: {exc}")
                log.warning("实时行情 provider %s 失败(%s): %s", name, code, exc)
                continue
            if quote and quote.price:
                self._reset_failures(name)
                return quote
        if errors:
            log.warning("实时行情全部 provider 失败(%s): %s", code, "; ".join(errors))
        return None

    def get_realtime_price(self, code: str) -> Optional[float]:
        quote = self.get_realtime_quote(code)
        return quote.price if quote else None

    # -- 历史 ---------------------------------------------------------
    def get_history(
        self,
        code: str,
        start: Optional[str] = None,
        end: Optional[str] = None,
        timeout: Optional[int] = None,
    ):
        end = end or datetime.now().strftime("%Y-%m-%d")
        # 回溯窗口：MA200 需要 200 根日线（约 290 个自然日），
        # GARCH 拟合还要更多样本，420 天只剩 276 根偏薄，这里给到 600 天（约 410 根）。
        start = start or (datetime.now() - timedelta(days=600)).strftime("%Y-%m-%d")
        timeout = timeout if timeout is not None else self.history_timeout

        cached = self._load_history_cache(code)
        if cached is not None and not getattr(cached, "empty", True):
            return cached

        errors: List[str] = []
        rate_limited = False
        for name in self.HISTORY_ORDER:
            provider = self._history.get(name)
            if provider is None or not provider.is_available():
                continue
            if self._circuit_open(name):
                # 熔断：同一进程里该源已连续超时若干次，继续调用只会把每一只股票
                # 都拖满 timeout 秒（实测一只 8 分钟，整批直接卡死）。
                errors.append(f"{name}: 已熔断（连续超时）")
                continue
            try:
                df = run_with_timeout(
                    lambda p=provider: p.fetch_history(code, start, end),
                    timeout,
                    label=f"history:{name}:{code}",
                )
            except DataTimeout as exc:
                self._record_failure(name, str(exc))
                errors.append(f"{name}: {str(exc)[:120]}")
                log.warning("历史行情 provider %s 超时(%s): %s", name, code, exc)
                continue
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                errors.append(f"{name}: {msg[:120]}")
                if "每分钟" in msg or "limit" in msg.lower() or "429" in msg:
                    # 限流只说明"这个源暂时用不了"，不能因此中断整条链——
                    # 后面还有 akshare 等通道可以拿到数据。
                    rate_limited = True
                self._record_failure(name, msg)
                log.warning("历史行情 provider %s 失败(%s): %s", name, code, exc)
                continue
            if df is not None and not df.empty:
                self._save_history_cache(code, df)
                self._reset_failures(name)
                return df
            errors.append(f"{name}: 返回空数据")
        log.warning("历史行情全部 provider 失败(%s): %s", code, "; ".join(errors))
        if rate_limited:
            raise DataRateLimitError(
                "历史行情数据源限流，切换下一个数据源并降低并发",
                {"code": code, "error": "; ".join(errors)[:200]},
            )
        return None

    # -- provider 熔断 -------------------------------------------------
    # 计数放在类级别：Web 服务里每次请求都会新建注册表，但数据源的健康状况是
    # 进程级的，熔断必须跨注册表生效。
    #
    # 只统计「这个源整体不可用」型失败（超时 / 连接器起不来 / 被限流），
    # 个别代码取不到数（新股、已退市）不计入，否则会把好源误熔断。
    _fail_strikes: Dict[str, int] = {}
    _strike_lock = threading.Lock()
    CIRCUIT_THRESHOLD = 2
    _UNAVAILABLE_HINTS = (
        "超时",
        "timeout",
        "timed out",
        "连接器",
        "rc=",
        "连接失败",
        "connection",
        "refused",
        "unavailable",
        "限流",
        "limit",
        "429",
    )

    @classmethod
    def _record_failure(cls, name: str, message: str = "") -> None:
        low = message.lower()
        if not any(h.lower() in low for h in cls._UNAVAILABLE_HINTS):
            return  # 疑似个例，不熔断
        with cls._strike_lock:
            cls._fail_strikes[name] = cls._fail_strikes.get(name, 0) + 1
            strikes = cls._fail_strikes[name]
        if strikes >= cls.CIRCUIT_THRESHOLD:
            log.warning("数据源 %s 连续不可用 %d 次，本进程内跳过该源", name, strikes)

    @classmethod
    def _reset_failures(cls, name: str) -> None:
        with cls._strike_lock:
            cls._fail_strikes.pop(name, None)

    @classmethod
    def _circuit_open(cls, name: str) -> bool:
        with cls._strike_lock:
            return cls._fail_strikes.get(name, 0) >= cls.CIRCUIT_THRESHOLD

    # -- 历史行情磁盘缓存 ---------------------------------------------
    def _history_cache_file(self, code: str) -> "Path":
        from ..config import cache_dir

        directory = cache_dir() / "history"
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f"{code}.pkl"

    def _load_history_cache(self, code: str):
        """读取历史行情磁盘缓存（1 天内有效）。

        没有它的话，每次运行都要重新打数据源，既慢又不稳定；
        历史日线一天只变一根，缓存完全安全。

        但缓存里可能混进**不合格**的数据（实测出现过只有 1 根 K 线、
        只有 date/close 两列的残帧）：这种帧会让 MA200 / GARCH 算出
        荒唐的结果，而且看不出来。因此这里做一次完整性校验，
        不合格就当没有缓存，重新去数据源抓。
        """
        import pickle

        path = self._history_cache_file(code)
        if not path.exists():
            return None
        age_h = (datetime.now().timestamp() - path.stat().st_mtime) / 3600.0
        if age_h > 24:
            return None
        try:
            with path.open("rb") as fh:
                frame = pickle.load(fh)
        except Exception as exc:  # noqa: BLE001
            log.debug("历史行情缓存读取失败 %s: %s", path, exc)
            return None
        if not _history_frame_usable(frame):
            raw_columns = getattr(frame, "columns", None)
            log.warning(
                "历史行情缓存不合格（%s），忽略并重新取数: rows=%s cols=%s",
                path,
                getattr(frame, "shape", None),
                list(raw_columns) if raw_columns is not None else [],
            )
            return None
        return frame

    def get_cached_history(self, code: str):
        """公开入口：读取历史行情磁盘缓存（1 天内有效），没有则返回 None。"""
        return self._load_history_cache(code)

    def _save_history_cache(self, code: str, df) -> None:
        path = self._history_cache_file(code)
        try:
            atomic_pickle_dump(path, df)
        except Exception as exc:  # noqa: BLE001
            log.debug("历史行情缓存写入失败 %s: %s", path, exc)

    # -- 财务 ---------------------------------------------------------
    def get_fundamentals(self, code: str, timeout: Optional[int] = None) -> Dict[str, Any]:
        timeout = timeout if timeout is not None else self.call_timeout
        merged: Dict[str, Any] = {"code": code}
        for name in self.FUNDAMENTALS_ORDER:
            provider = self._fundamentals.get(name)
            if provider is None or not provider.is_available():
                continue
            try:
                data = run_with_timeout(
                    lambda p=provider: p.fetch_fundamentals(code),
                    timeout,
                    label=f"fundamentals:{name}:{code}",
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("财务 provider %s 失败(%s): %s", name, code, exc)
                continue
            if data:
                for key, value in data.items():
                    if value is not None and (key not in merged or merged.get(key) is None):
                        merged[key] = value
        return merged

    # -- 基础信息 -----------------------------------------------------
    def get_listing(self, code: str, timeout: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """上市日期 / 行业 / 总股本。取不到返回 None。

        优先走全市场批量名录（一次调用取回全市场，各来源自带超时与磁盘缓存），
        名录里没有该股时再落到 provider 链（巨潮逐股兜底）。
        """
        timeout = timeout if timeout is not None else self.call_timeout
        norm = str(code).strip()
        if norm.isdigit():
            norm = norm.zfill(6)

        # 1) 全市场批量名录
        try:
            hit = self.get_listing_table().get(norm)
        except Exception as exc:  # noqa: BLE001
            log.warning("全市场名录不可得(%s): %s", code, exc)
            hit = None
        if hit:
            return hit

        # 2) provider 链兜底
        errors: List[str] = []
        merged: Dict[str, Any] = {}
        for name in self.LISTING_ORDER:
            provider = self._listing.get(name)
            if provider is None or not provider.is_available():
                continue
            try:
                data = run_with_timeout(
                    lambda p=provider: p.fetch_listing(code),
                    timeout,
                    label=f"listing:{name}:{code}",
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
                log.warning("基础信息 provider %s 失败(%s): %s", name, code, exc)
                continue
            if not data:
                continue
            for key, value in data.items():
                if value is not None and merged.get(key) is None:
                    merged[key] = value
            if merged.get("list_date") and merged.get("industry"):
                break
        if not merged:
            if errors:
                log.warning("基础信息全部 provider 失败(%s): %s", code, "; ".join(errors))
            return None
        merged.setdefault("code", code)
        return merged

    def get_listing_table(self, use_cache: bool = True) -> Dict[str, Dict[str, Any]]:
        """全市场基础信息名录（一次调用取回全市场，约 5200 只）。"""
        from .listing import get_listing_table as _get_table

        table = _get_table(use_cache=use_cache)
        return {code: info.to_dict() for code, info in table.items()}

    # -- 产业阶段输入 ----------------------------------------------------
    def get_stage_inputs(self, code: str, timeout: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """产业阶段判定输入（营收/资本开支/合同负债/人工成本等）。取不到返回 None。

        规则引擎的 Stage1/2/3 需要这些字段；没有它们阶段判定只能兜底 Stage3、置信度 0.2。
        """
        from .stage_inputs import get_stage_inputs as _get

        timeout = timeout if timeout is not None else self.call_timeout
        try:
            return _get(code, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            log.warning("产业阶段输入取数失败 %s: %s", code, exc)
            return None

    # -- 商誉 ---------------------------------------------------------
    def get_goodwill_detail(self, code: str, timeout: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """商誉明细（含归母权益 equity），取不到返回 None。

        equity 是算 PB（总市值 / 归母权益）的原料，跟商誉走同一个新浪资产负债表，
        不额外增加请求数。
        """
        from .goodwill import fetch_goodwill_detail

        timeout = timeout if timeout is not None else self.call_timeout
        try:
            return run_with_timeout(
                lambda: fetch_goodwill_detail(code, timeout=timeout),
                timeout + 5,
                label=f"goodwill-detail:{code}",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("商誉明细取数失败 %s: %s", code, exc)
            return None

    def get_goodwill_to_equity(self, code: str, timeout: Optional[int] = None) -> Optional[float]:
        """商誉 / 净资产（小数）。取不到返回 None。"""
        timeout = timeout if timeout is not None else self.call_timeout
        errors: List[str] = []
        for name in self.GOODWILL_ORDER:
            provider = self._goodwill.get(name)
            if provider is None or not provider.is_available():
                continue
            try:
                value = run_with_timeout(
                    lambda p=provider: p.fetch_goodwill(code),
                    timeout,
                    label=f"goodwill:{name}:{code}",
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
                log.warning("商誉 provider %s 失败(%s): %s", name, code, exc)
                continue
            if value is not None:
                return float(value)
        if errors:
            log.warning("商誉全部 provider 失败(%s): %s", code, "; ".join(errors))
        return None

    # -- 股息率 ---------------------------------------------------------
    def get_dividend_detail(
        self,
        code: str,
        price: Optional[float] = None,
        total_mv: Optional[float] = None,
        total_shares: Optional[float] = None,
        timeout: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """股息率明细（近 12 个月已实施现金分红 / 现价）。取不到返回 None。"""
        timeout = timeout if timeout is not None else self.call_timeout
        errors: List[str] = []
        for name in self.DIVIDEND_ORDER:
            provider = self._dividend.get(name)
            if provider is None or not provider.is_available():
                continue
            try:
                detail = run_with_timeout(
                    lambda p=provider: p.fetch_dividend(code, price, total_mv, total_shares),
                    timeout,
                    label=f"dividend:{name}:{code}",
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
                log.warning("股息率 provider %s 失败(%s): %s", name, code, exc)
                continue
            if detail:
                return detail
        if errors:
            log.warning("股息率全部 provider 失败(%s): %s", code, "; ".join(errors))
        return None

    def get_dividend_yield(
        self,
        code: str,
        price: Optional[float] = None,
        total_mv: Optional[float] = None,
        total_shares: Optional[float] = None,
        timeout: Optional[int] = None,
    ) -> Optional[float]:
        """股息率（小数，0.02 = 2%）。取不到返回 None。"""
        detail = self.get_dividend_detail(
            code, price=price, total_mv=total_mv, total_shares=total_shares, timeout=timeout
        )
        if detail is None:
            return None
        value = detail.get("dividend_yield")
        return float(value) if value is not None else None

    # -- 自由现金流 -----------------------------------------------------
    def get_free_cash_flow_detail(
        self,
        code: str,
        total_shares: Optional[float] = None,
        price: Optional[float] = None,
        total_mv: Optional[float] = None,
        timeout: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """自由现金流明细（元）。取不到返回 None。"""
        timeout = timeout if timeout is not None else self.call_timeout
        errors: List[str] = []
        for name in self.CASHFLOW_ORDER:
            provider = self._cashflow.get(name)
            if provider is None or not provider.is_available():
                continue
            try:
                detail = run_with_timeout(
                    lambda p=provider: p.fetch_cashflow(code, total_shares, price, total_mv),
                    timeout,
                    label=f"cashflow:{name}:{code}",
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
                log.warning("FCF provider %s 失败(%s): %s", name, code, exc)
                continue
            if detail:
                return detail
        if errors:
            log.warning("FCF 全部 provider 失败(%s): %s", code, "; ".join(errors))
        return None

    def get_free_cash_flow(
        self,
        code: str,
        total_shares: Optional[float] = None,
        price: Optional[float] = None,
        total_mv: Optional[float] = None,
        timeout: Optional[int] = None,
    ) -> Optional[float]:
        """自由现金流（元）。取不到返回 None。"""
        detail = self.get_free_cash_flow_detail(
            code, total_shares=total_shares, price=price, total_mv=total_mv, timeout=timeout
        )
        if detail is None:
            return None
        value = detail.get("fcf")
        return float(value) if value is not None else None

    # -- 公开宏观（GPR / 欧元区利差 / DOUGHCON 代理） --------------------
    def _public_macro_fetch(self, func: Any, label: str) -> Any:
        """跑公开宏观通道（超时预算比通用通道宽：GPR 要下 xls）。"""
        try:
            return run_with_timeout(func, self.macro_public_timeout, label=label)
        except Exception as exc:  # noqa: BLE001
            log.warning("公开宏观通道失败(%s): %s", label, exc)
            return None

    def get_gpr_percentile(self) -> Optional[float]:
        """GPR 历史分位（0~100）。取不到返回 None。"""
        for name in self.PUBLIC_MACRO_ORDER:
            provider = self._public_macro.get(name)
            if provider is None or not provider.is_available():
                continue
            value = self._public_macro_fetch(
                lambda p=provider: p.fetch_macro("gpr_percentile"),
                f"macro:gpr_percentile:{name}",
            )
            if value is not None:
                return float(value)
        return None

    def get_gpr_index(self) -> Optional[float]:
        """GPR 水平值。取不到返回 None。"""
        for name in self.PUBLIC_MACRO_ORDER:
            provider = self._public_macro.get(name)
            if provider is None or not provider.is_available():
                continue
            value = self._public_macro_fetch(
                lambda p=provider: p.fetch_macro("gpr_index"),
                f"macro:gpr_index:{name}",
            )
            if value is not None:
                return float(value)
        return None

    def get_eu_spread_bp(self) -> Optional[float]:
        """欧元区长端利差（bp）：法国10Y - 德国10Y。取不到返回 None。"""
        for name in self.PUBLIC_MACRO_ORDER:
            provider = self._public_macro.get(name)
            if provider is None or not provider.is_available():
                continue
            value = self._public_macro_fetch(
                lambda p=provider: p.fetch_macro("eu_spread_bp"),
                f"macro:eu_spread_bp:{name}",
            )
            if value is not None:
                return float(value)
        return None

    def get_eu_spread_detail(self) -> Optional[Dict[str, Any]]:
        """欧元区长端利差明细（含口径说明）。取不到返回 None。"""
        from .macro_public import get_eu_spread_detail

        return self._public_macro_fetch(get_eu_spread_detail, "macro:eu_spread_detail")

    def get_pizzint(self) -> Optional[Dict[str, Any]]:
        """DOUGHCON 哨兵（GPR 跳升代理）。取不到返回 None。"""
        from .macro_public import get_pizzint

        return self._public_macro_fetch(get_pizzint, "macro:pizzint")

    # -- 资金流方向代理 --------------------------------------------------
    def get_main_flow_proxy(self, code: str, window: int = 5) -> Optional[float]:
        """成交额方向代理 ∈ [-1, 1]（**非**主力资金流实测）。取不到返回 None。"""
        from .flow_proxy import get_flow_direction

        try:
            history = self.get_history(code)
        except Exception as exc:  # noqa: BLE001
            log.warning("资金流代理取日线失败 %s: %s", code, exc)
            return None
        return get_flow_direction(code, window=window, history=history)

    def get_main_outflow_5d_ratio(self, code: str, window: int = 5) -> Optional[float]:
        """近 N 日主力净流出比（代理口径）。取不到返回 None。"""
        from .flow_proxy import get_main_outflow_5d_ratio

        try:
            history = self.get_history(code)
        except Exception as exc:  # noqa: BLE001
            log.warning("资金流代理取日线失败 %s: %s", code, exc)
            return None
        return get_main_outflow_5d_ratio(code, window=window, history=history)

    def get_main_flow_measured(self, code: str, window: int = 5) -> Optional[Dict[str, Any]]:
        """东财主力资金流实测：近 N 日「主力净流入-净占比」等权均值取负。

        取不到返回 None（由上层回落到成交额方向代理）。
        """
        import pandas as pd  # noqa: PLC0415

        norm = str(code).strip().zfill(6)
        try:
            df = run_with_timeout(
                lambda: _fetch_em_main_flow(norm),
                self.call_timeout,
                label=f"moneyflow:em:{norm}",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("东财主力资金流取数失败 %s: %s", norm, exc)
            return None
        if df is None or df.empty:
            return None
        ratio_col = next((c for c in df.columns if "主力净流入-净占比" in str(c)), None)
        if ratio_col is None:
            log.warning("东财主力资金流表缺列 %s: %s", norm, list(df.columns)[:8])
            return None
        values = [
            v
            for v in pd.to_numeric(df.tail(window)[ratio_col], errors="coerce").tolist()
            if v == v
        ]
        if not values:
            return None
        mean_ratio = sum(values) / len(values) / 100.0
        return {
            "code": norm,
            "outflow_ratio": max(0.0, -mean_ratio),
            "mean_main_net_ratio": mean_ratio,
            "window": window,
            "source": "eastmoney:moneyflow",
            "approximate": False,
            "notes": [
                "实测口径：东财主力资金流「主力净流入-净占比」的近 N 日等权均值，"
                "取负后负值截断为 0（该表无成交额列，无法还原加权总额）"
            ],
        }

    def get_main_flow_detail(self, code: str, window: int = 5) -> Optional[Dict[str, Any]]:
        """主力资金流明细：实测通道优先，回落到成交额方向代理。取不到返回 None。"""
        measured = self.get_main_flow_measured(code, window=window)
        if measured is not None:
            return measured
        from .flow_proxy import get_flow_detail

        try:
            history = self.get_history(code)
        except Exception as exc:  # noqa: BLE001
            log.warning("资金流代理取日线失败 %s: %s", code, exc)
            return None
        return get_flow_detail(code, window=window, history=history)

    # -- 宏观 ---------------------------------------------------------
    def get_macro(self, indicator: str, timeout: Optional[int] = None) -> Optional[float]:
        timeout = timeout if timeout is not None else self.call_timeout
        for name in self.MACRO_ORDER:
            provider = self._macro.get(name)
            if provider is None or not provider.is_available():
                continue
            try:
                value = run_with_timeout(
                    lambda p=provider: p.fetch_macro(indicator),
                    timeout,
                    label=f"macro:{name}:{indicator}",
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("宏观 provider %s 失败(%s): %s", name, indicator, exc)
                continue
            if value is not None:
                return value
        return None

    def get_us10y(self) -> Optional[float]:
        """US10Y（小数）：手动值 -> bond_zh_us_rate -> FRED api -> FRED fredgraph。

        全部通道不可得时返回 None，由上层记告警并跳过 us10y 相关规则。
        """
        if self.settings.us10y_value is not None:
            return float(self.settings.us10y_value)
        return self.get_macro("us10y")

    # -- 快照缓存（供 universe 复用） ---------------------------------
    def get_spot_snapshot(self, max_age_minutes: int = 30):
        """全市场实时快照，30 分钟内复用缓存。

        优先级：Tushare daily_basic（全市场 PE/市值，一次调用）
              -> akshare 东方财富快照 -> akshare 新浪快照 -> 代码名称表（最弱降级）
        """
        now = datetime.now()
        if (
            self._snapshot_cache is not None
            and self._snapshot_ts is not None
            and (now - self._snapshot_ts) < timedelta(minutes=max_age_minutes)
        ):
            return self._snapshot_cache

        snapshot = self._snapshot_tushare()
        if snapshot is None:
            snapshot = self._snapshot_akshare()
        if snapshot is None:
            snapshot = self._snapshot_code_list()

        if snapshot is None:
            return None
        self._snapshot_cache = snapshot
        self._snapshot_ts = now
        return snapshot

    def _snapshot_tushare(self):
        provider = self._snapshot_tushare_provider
        if provider is None or not provider.is_available():
            return None
        try:
            df = provider.fetch_snapshot()
        except Exception as exc:  # noqa: BLE001
            log.warning("tushare daily_basic 全市场快照失败: %s", exc)
            return None
        if df is None or df.empty:
            return None
        # 补名称
        try:
            import akshare as ak

            names = ak.stock_info_a_code_name()
            df = df.merge(names.rename(columns={"code": "code", "name": "name"}), on="code", how="left")
        except Exception as exc:  # noqa: BLE001
            log.debug("股票名称表获取失败，名称留空: %s", exc)
            df["name"] = None
        return df

    def _snapshot_akshare(self):
        import akshare as ak  # noqa: PLC0415

        df = None
        try:
            df = ak.stock_zh_a_spot_em()
        except Exception as exc:  # noqa: BLE001
            log.warning("akshare stock_zh_a_spot_em 失败: %s", exc)
        if df is None or df.empty:
            try:
                df = ak.stock_zh_a_spot()
            except Exception as exc:  # noqa: BLE001
                log.warning("akshare stock_zh_a_spot 失败: %s", exc)
        if df is None or df.empty:
            return None
        return df

    def _snapshot_code_list(self):
        """最弱降级：只拿到全市场代码与名称（无 PE/价格）。

        此时 Stage 1 的动态 PE 阈值与基本面类硬排除会被跳过并记录告警。
        """
        try:
            import akshare as ak

            df = ak.stock_info_a_code_name()
        except Exception as exc:  # noqa: BLE001
            log.warning("akshare stock_info_a_code_name 失败: %s", exc)
            return None
        if df is None or df.empty:
            return None
        log.warning("仅取到全市场代码与名称（%d 只），PE/价格字段缺失", len(df))
        return df


# ==========================================
# 模块级便捷函数（与用户提供的 tool 片段兼容）
# ==========================================
_DEFAULT_REGISTRY: Optional[ProviderRegistry] = None


def _default_registry() -> ProviderRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = ProviderRegistry()
    return _DEFAULT_REGISTRY


def get_realtime_price(stock_code: str, registry: Optional[ProviderRegistry] = None) -> Optional[float]:
    """实时价：AlphaFeed -> TickFlow -> akshare，逐级降级，全部失败返回 None。

    用户提供的原始片段::

        def get_realtime_price(stock_code):
            try: return alfafeed.get_price(stock_code)
            except:
                try: return akshare.get_price(stock_code)
                except: return None
    """
    reg = registry or _default_registry()
    return reg.get_realtime_price(stock_code)


__all__ = [
    "Provider",
    "ProviderRegistry",
    "RealtimeQuote",
    "get_realtime_price",
]
