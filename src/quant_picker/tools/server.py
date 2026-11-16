"""MCP 工具：quant_screener / classify_stage / run_delphi_analyze。

用户提供的工具定义（原文）::

    @tool
    def quant_screener(market: str) -> list[str]:
        \"\"\"执行第一至三层漏斗，返回Top 10股票代码\"\"\"

    @tool
    def classify_stage(stock_code: str) -> dict:
        \"\"\"根据营收、capex等返回阶段标签\"\"\"

    @tool
    def run_delphi_analyze(stock_code: str, stage_context: int) -> dict:
        \"\"\"调用已有的 15+10 多智能体，返回基础买卖区间\"\"\"

这里保持同名，并**新增可选参数** ``regime_state``（方案 F13）：
``quant_screener`` 按攻防火控状态选阈值，``run_delphi_analyze`` 在给出
``regime_state`` 时走「15 研究 + 6 席位（按 routing）+ 跨包合成」链路。
不传 ``regime_state`` 时保持原有行为，保证既有调用方不受影响。

运行方式（stdio MCP）::

    py -3 -m quant_picker.tools.server
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# 支持 `python -m quant_picker.tools.server` 直接运行
if __package__ in (None, ""):  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ..pipeline import QuantPickerPipeline  # noqa: E402

log = logging.getLogger(__name__)

_PIPELINE: Optional[QuantPickerPipeline] = None

REGIME_STATES = ("OFFENSIVE", "CAUTIOUS_OFFENSIVE", "CAUTIOUS_DEFENSIVE", "DEFENSIVE")


def get_pipeline() -> QuantPickerPipeline:
    """进程级单例流水线：三个工具共享筛选状态与宏观快照。"""
    global _PIPELINE
    if _PIPELINE is None:
        _PIPELINE = QuantPickerPipeline()
    return _PIPELINE


def _detect_regime_bounded() -> str:
    """在**入口边界**做一次确定性 regime 探测（带超时，失败回退 DEFENSIVE）。

    探测要拉指数与债券行情，属于网络 I/O；放在工具边界而不是筛选热路径，
    既让筛选保持离线可测，又让状态判定保持确定性。
    """
    try:
        from ..analysis.regime import detect_regime

        snapshot = detect_regime()
        log.info(
            "[regime] 状态=%s 原始=%s 否决=%s 票=%s",
            snapshot.result.state,
            snapshot.raw_state,
            snapshot.result.veto_triggered,
            [v.model_dump() for v in snapshot.result.votes],
        )
        return snapshot.result.state
    except Exception as exc:  # noqa: BLE001
        log.warning("regime 探测失败，回退 DEFENSIVE: %s", exc)
        return "DEFENSIVE"


# ==========================================
# 工具实现（纯 Python，可在无 MCP 环境直接调用）
# ==========================================
def quant_screener(market: str = "cn", regime_state: Optional[str] = None) -> List[str]:
    """按攻防火控状态执行第一至三层漏斗，返回 Top 10 股票代码。

    ``regime_state`` ∈ {OFFENSIVE, CAUTIOUS_OFFENSIVE, CAUTIOUS_DEFENSIVE, DEFENSIVE}。
    不传时在入口边界做一次确定性探测（失败回退 DEFENSIVE）。

    * OFFENSIVE / CAUTIOUS_OFFENSIVE：进攻阈值（放宽风险类阈值、放短均线）；
    * CAUTIOUS_DEFENSIVE / DEFENSIVE：防守阈值（收紧风险类阈值、放长均线）。

    返回值仍是股票代码列表；每只票的 attack_score / 催化剂 / 止损参考见
    ``run_delphi_analyze`` 的席位输出。
    """
    pipeline = get_pipeline()
    state = regime_state or _detect_regime_bounded()
    result = pipeline.screen(market=market, regime_state=state)
    for note in result.get("notes", []):
        log.info("[quant_screener] %s", note)
    return list(result.get("codes", []))


def classify_stage(stock_code: str) -> Dict[str, Any]:
    """根据营收、capex 等返回阶段标签。"""
    return get_pipeline().classify(stock_code)


def run_delphi_analyze(
    stock_code: str,
    stage_context: int,
    regime_state: Optional[str] = None,
) -> Dict[str, Any]:
    """德尔菲重研。

    * 传入 ``regime_state``：走攻防链路 —— 15 研究 + 6 席位（按 routing）
      + 跨包合成 + 风险预算 + 对冲方案，返回 ``seat_outputs`` / ``synthesis`` /
      ``risk_budget`` / ``hedge_plan``；
    * 不传：走原有防守链路，返回基础买卖区间（已含宏观校准）。
    """
    pipeline = get_pipeline()
    if regime_state:
        return asyncio.run(
            pipeline.deep_dive_seats(stock_code, stage_context, regime_state)
        )
    return asyncio.run(pipeline.deep_dive(stock_code, stage_context))


# ==========================================
# MCP 注册
# ==========================================
def create_server():  # pragma: no cover - 依赖 fastmcp 是否安装
    """创建 FastMCP 服务器并注册三个工具。

    fastmcp 未安装时抛 ImportError，并给出安装指引。
    """
    try:
        from fastmcp import FastMCP
    except ImportError as exc:
        raise ImportError(
            "fastmcp 未安装，无法启动 MCP 服务器（pip install fastmcp）"
        ) from exc

    server = FastMCP("defensive-quant-picker")

    # 工具名必须与规约一致：quant_screener / classify_stage / run_delphi_analyze
    server.tool(name="quant_screener")(quant_screener)
    server.tool(name="classify_stage")(classify_stage)
    server.tool(name="run_delphi_analyze")(run_delphi_analyze)

    return server


def main() -> None:  # pragma: no cover
    """以 stdio 方式启动 MCP 服务器。"""
    logging.basicConfig(
        level=os.environ.get("QUANT_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    server = create_server()
    server.run()


if __name__ == "__main__":  # pragma: no cover
    main()
