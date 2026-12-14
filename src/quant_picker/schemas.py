"""MODULE 5: DATA SCHEMAS (Pydantic Blueprint)

规约原文见 config/agent_spec.yaml -> schemas。
"""

from __future__ import annotations

from enum import Enum, IntEnum
from typing import Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class StageId(IntEnum):
    """产业阶段标签。"""

    SCARCITY = 1  # 稀缺/重资产周期：capex/rev>20%、订单>12个月、半导体/电力/数据中心
    TRUST = 2  # 信任/叙事兑现期：订阅收入高增 + Agent 叙事 + FCF<0
    CONVERGENCE = 3  # 收敛/兑现期：营收增速 > 人员增速，结局式收入 > 0


class FinalJudgment(str, Enum):
    LONG = "long"
    WATCH = "watch"
    AVOID = "avoid"


class PortfolioAction(str, Enum):
    NEW = "NEW"
    HOLD = "HOLD"
    SELL = "SELL"


class Zone(BaseModel):
    """价格区间。"""

    low: float
    high: float

    @field_validator("high")
    @classmethod
    def _check_order(cls, v: float, info) -> float:
        low = info.data.get("low")
        if low is not None and v < low:
            raise ValueError(f"zone.high({v}) < zone.low({low})")
        return v


class AgentResearchOutput(BaseModel):
    """MODULE 5: 单个研究 agent 的输出。"""

    agent_id: str
    score: float = Field(ge=0.0, le=1.0, description="0~1 的看多程度")
    confidence: float = Field(ge=0.0, le=1.0, description="0 表示超时/数据冲突丢弃")
    evidence_list: List[str] = Field(default_factory=list)
    stage_context: Optional[int] = Field(default=None, description="1, 2, 3, or None")
    role: str = ""
    expert_weight: float = 1.0


class MacroSnapshot(BaseModel):
    """宏观指标快照。缺失指标用 None 表示「不可用」，校准时自动跳过而非猜测。"""

    us10y: Optional[float] = Field(default=None, description="美国 10 年期国债收益率，小数")
    gpr_index: Optional[float] = Field(default=None, description="地缘政治风险指数")
    gpr_percentile: Optional[float] = Field(default=None, description="GPR 历史分位 0~100")
    eu_spread_bp: Optional[float] = Field(default=None, description="法国-德国国债利差(bp)")
    industry: Optional[str] = Field(default=None, description="个股行业")
    missing: List[str] = Field(default_factory=list)


class FinalReportSchema(BaseModel):
    """MODULE 5: 单只股票的最终结论。"""

    ticker: str
    final_judgment: FinalJudgment
    final_confidence: float = Field(ge=0.0, le=1.0)
    buy_zone: Optional[Zone] = None
    sell_zone: Optional[Zone] = None
    stop_loss: Optional[float] = None
    macro_warnings: List[str] = Field(default_factory=list)
    stage_id: Optional[int] = None
    portfolio_action: PortfolioAction = PortfolioAction.NEW


class PortfolioAllocation(BaseModel):
    """MODULE 5: 组合配置建议。"""

    ticker: str
    weight: float = Field(ge=0.0, le=1.0)
    expected_volatility: float = Field(ge=0.0)
    risk_parity_contribution: float = Field(ge=0.0, le=1.0)


class ScreenStageResult(BaseModel):
    """单层漏斗的结果摘要。"""

    stage: str
    input_count: int
    output_count: int
    dropped: int = 0
    notes: List[str] = Field(default_factory=list)
    codes: List[str] = Field(default_factory=list)


__all__ = [
    "StageId",
    "FinalJudgment",
    "PortfolioAction",
    "Zone",
    "AgentResearchOutput",
    "MacroSnapshot",
    "FinalReportSchema",
    "PortfolioAllocation",
    "ScreenStageResult",
]
