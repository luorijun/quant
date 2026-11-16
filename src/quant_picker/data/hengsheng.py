"""恒生/同花顺行情连接器适配（hengsheng_market Connector）。

规约 `data_pipeline_priority` 里的 AlphaFeed / TickFlow 是专有实时行情通道，
本机实测东方财富快照接口不可达；MCode 的 `hengsheng_market` 连接器提供了等价的
沪深 A 股实时行情与历史日线，因此把它作为**最高优先级**通道接入：

    实时价：Hengsheng -> AlphaFeed -> TickFlow -> akshare
    历史价：Hengsheng -> Baostock -> Tushare Pro -> akshare

连接器通过 `mcode-tools connector call` 调用（stdio 子进程，无 shell 转义问题）。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from ..errors import DataRateLimitError

log = logging.getLogger(__name__)

CONNECTOR_PREFIX = "connector__hengsheng_market__"
TOOL_QUOTE = f"{CONNECTOR_PREFIX}get_latest_quote"
TOOL_DAILY = f"{CONNECTOR_PREFIX}get_daily_bars"
TOOL_PERIOD = f"{CONNECTOR_PREFIX}get_period_bars"
TOOL_INTRADAY = f"{CONNECTOR_PREFIX}get_intraday_series"
TOOL_SEARCH = f"{CONNECTOR_PREFIX}search_instruments"

DEFAULT_TIMEOUT = 30

# mcode-tools 在 Windows 上是 .cmd 批处理垫片，并发调用会静默失败（退出码非 0 且无输出），
# 因此串行化 CLI 调用。
_CLI_LOCK = threading.Lock()


def mcode_tools_available() -> bool:
    """mcode-tools CLI 是否在 PATH 上。"""
    return shutil.which("mcode-tools") is not None


def to_symbol(code: str) -> str:
    """6 位代码 -> 连接器规范 symbol（600519 -> 600519.SH）。"""
    code = str(code).zfill(6)
    if code.startswith(("6", "5", "9")):
        return f"{code}.SH"
    if code.startswith(("4", "8")):
        return f"{code}.BJ"
    return f"{code}.SZ"


class HengshengClient:
    """`hengsheng_market` 连接器的轻量客户端。"""

    def __init__(self, timeout: int = DEFAULT_TIMEOUT) -> None:
        self.timeout = timeout

    # ---------------------------------------------------------------
    def call(self, tool: str, args: Dict[str, Any], retries: int = 1) -> Dict[str, Any]:
        """调用连接器工具并返回解析后的 payload。

        参数经临时文件传递（--args-file），避免 Windows 下 JSON 引号转义问题；
        CLI 是 .cmd 批处理垫片时通过 cmd.exe 启动（CreateProcess 不能直接执行 .cmd）。
        并发下偶发失败属可重试情形，这里做退避重试。
        """
        if not mcode_tools_available():
            raise RuntimeError("mcode-tools CLI 不可用（未在 PATH 上）")

        exe = shutil.which("mcode-tools") or "mcode-tools"
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        ) as handle:
            json.dump(args, handle, ensure_ascii=False)
            args_path = handle.name

        try:
            if exe.lower().endswith((".cmd", ".bat")):
                # .cmd 垫片需经 cmd.exe 启动；参数逐个传入，由 list2cmdline 负责引号
                argv = [
                    "cmd.exe",
                    "/d",
                    "/c",
                    exe,
                    "connector",
                    "call",
                    tool,
                    "--args-file",
                    args_path,
                ]
            else:
                argv = [exe, "connector", "call", tool, "--args-file", args_path]

            last_error: Optional[Exception] = None
            for attempt in range(retries + 1):
                try:
                    with _CLI_LOCK:  # 串行化：.cmd 垫片并发会静默失败
                        proc = subprocess.Popen(  # noqa: S603 - 固定命令，无 shell
                            argv,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            encoding="utf-8",
                        )
                        try:
                            stdout, stderr = proc.communicate(timeout=self.timeout)
                        except subprocess.TimeoutExpired:
                            # 必须杀掉：残留的 CLI 进程会占住 Electron 单实例锁，
                            # 让后续调用以 rc=3 静默失败
                            proc.kill()
                            stdout, stderr = proc.communicate()
                            raise TimeoutError(
                                f"连接器调用超时({self.timeout}s): {tool}"
                            )
                    rc = proc.returncode
                except subprocess.TimeoutExpired as exc:
                    last_error = TimeoutError(f"连接器调用超时: {tool}")
                    if attempt < retries:
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    raise last_error from exc
                except TimeoutError as exc:
                    last_error = exc
                    if attempt < retries:
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    raise last_error

                if rc == 0:
                    return self._parse(stdout)

                err = (stderr or stdout or "").strip()
                if "429" in err or "rate" in err.lower():
                    raise DataRateLimitError(f"连接器限流: {tool}", {"error": err[:200]})
                # 把返回码与原始输出带进错误信息：CLI 有时会以空输出非 0 退出，
                # 光看"调用失败"无法定位（可能是 .cmd 垫片/并发/超时）
                last_error = RuntimeError(
                    f"连接器调用失败({tool}): rc={rc} "
                    f"stdout={(stdout or '')[:200]!r} stderr={(stderr or '')[:200]!r}"
                )
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_error
            raise last_error  # pragma: no cover
        finally:
            try:
                os.unlink(args_path)
            except OSError:
                pass

    @staticmethod
    def _parse(stdout: str) -> Dict[str, Any]:
        """解析 CLI 输出：可能是 [{'type':'text','text':'<json>'}] 或裸 JSON。"""
        text = (stdout or "").strip()
        if not text:
            return {}
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            # CLI 可能附带日志行，取最后一个 JSON 块
            start = text.find("{")
            if start < 0:
                return {}
            payload = json.loads(text[start:])

        # 拆 MCP 文本信封
        if isinstance(payload, list) and payload:
            first = payload[0]
            if isinstance(first, dict) and first.get("type") == "text":
                inner = first.get("text")
                try:
                    payload = json.loads(inner) if isinstance(inner, str) else inner
                except json.JSONDecodeError:
                    return {}
        if isinstance(payload, dict):
            errors = payload.get("errors") or []
            if errors and payload.get("status") not in (None, "ok"):
                raise RuntimeError(f"连接器返回错误: {json.dumps(errors, ensure_ascii=False)[:300]}")
            return payload
        return {}

    # ---------------------------------------------------------------
    def latest_quote(self, code: str) -> Dict[str, Any]:
        return self.call(TOOL_QUOTE, {"symbol": to_symbol(code)})

    def daily_bars(
        self,
        code: str,
        start: Optional[str] = None,
        end: Optional[str] = None,
        adjustment: str = "backward",
        warmup_bars: int = 60,
    ) -> Dict[str, Any]:
        """日线。默认后复权（backward）。

        连接器约束（实测）：**复权口径 + 含当日区间** 会返回
        LIVE_ADJUSTMENT_UNSUPPORTED（当日复权因子尚未落地）；
        只有不复权查询才能把当日行情并进日线。
        因此降级链的顺序很重要——先试"后复权 + 到上一交易日"（一次成功且口径正确），
        不要再先试那个必然被拒的组合：每次多打一次 CLI 都会放大并发/单实例失败。
            1) 后复权 + 到上一交易日   <- 首选，口径正确（与 Baostock adjustflag=2 一致）
            2) 不复权 + 到当日         <- 次选，能含当日行情，但跨除权日的历史不可比
            3) 后复权 + 到当日         <- 最后兜底（会被拒）
        """
        end = end or datetime.now().strftime("%Y-%m-%d")
        start = start or (datetime.now() - timedelta(days=420)).strftime("%Y-%m-%d")
        prev_day = (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        base = {
            "symbol": to_symbol(code),
            "startDate": start,
            "endDate": end,
            "adjustment": adjustment,
            "warmupBars": warmup_bars,
        }

        attempts = [
            dict(base, endDate=prev_day),
            dict(base, adjustment="none"),
            dict(base),
        ]
        last_error: Optional[Exception] = None
        for index, args in enumerate(attempts):
            try:
                return self.call(TOOL_DAILY, args)
            except RuntimeError as exc:
                if "LIVE_ADJUSTMENT_UNSUPPORTED" not in str(exc):
                    raise
                last_error = exc
                log.info(
                    "连接器拒绝 %s 复权口径（%s），降级重试（第 %d 次）",
                    args["adjustment"],
                    code,
                    index + 1,
                )
        raise last_error  # pragma: no cover

    def search(self, query: str, limit: int = 5) -> Dict[str, Any]:
        return self.call(TOOL_SEARCH, {"query": query, "limit": limit})

    def period_bars(
        self,
        code: str,
        start: Optional[str] = None,
        end: Optional[str] = None,
        period: str = "week",
        adjustment: str = "backward",
    ) -> Dict[str, Any]:
        """周线/月线（period: week | month）。"""
        end = end or datetime.now().strftime("%Y-%m-%d")
        start = start or (datetime.now() - timedelta(days=365 * 3)).strftime("%Y-%m-%d")
        return self.call(
            TOOL_PERIOD,
            {
                "symbol": to_symbol(code),
                "startDate": start,
                "endDate": end,
                "period": period,
                "adjustment": adjustment,
            },
        )

    def intraday_series(
        self,
        code: str,
        trade_date: Optional[str] = None,
        interval: int = 5,
    ) -> Dict[str, Any]:
        """单个交易日的分钟线（interval: 1 或 5 分钟）。"""
        trade_date = trade_date or datetime.now().strftime("%Y-%m-%d")
        return self.call(
            TOOL_INTRADAY,
            {"symbol": to_symbol(code), "tradeDate": trade_date, "interval": interval},
        )


# ==========================================
# Provider 适配
# ==========================================
def _quote_price(payload: Dict[str, Any]) -> Optional[float]:
    quote = payload.get("quote") or {}
    for key in ("price", "last", "close"):
        value = quote.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def bars_to_dataframe(payload: Dict[str, Any]):
    """把 get_daily_bars 的 items 转成标准 OHLCV DataFrame。"""
    import pandas as pd

    items: List[Dict[str, Any]] = payload.get("items") or []
    if not items:
        return None
    rows = []
    for item in items:
        rows.append(
            {
                "date": item.get("date"),
                "open": item.get("open"),
                "high": item.get("high"),
                "low": item.get("low"),
                "close": item.get("close"),
                "previous_close": item.get("previousClose"),
                "volume": item.get("volume"),
                "amount": item.get("amount"),
            }
        )
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    for col in ("open", "high", "low", "close", "previous_close", "volume", "amount"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
    if df.empty:
        return None
    df["turn"] = None
    df["pct_chg"] = df["close"].pct_change() * 100.0
    return df


__all__ = [
    "HengshengClient",
    "mcode_tools_available",
    "to_symbol",
    "bars_to_dataframe",
    "run_with_timeout",
    "TOOL_QUOTE",
    "TOOL_DAILY",
    "TOOL_PERIOD",
    "TOOL_INTRADAY",
    "TOOL_SEARCH",
]
