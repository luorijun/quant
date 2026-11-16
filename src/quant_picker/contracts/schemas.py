"""全局数据契约（攻防改造新增）。唯一真源，下游不得绕过本文件自定义类型。

与 ``quant_picker.schemas`` 的关系：
    * ``quant_picker.schemas`` —— 存量防守型流水线类型（StageId / FinalJudgment / DelphiResult ...）；
    * 本文件 —— 攻防自适应改造引入的新契约（regime / 席位 / 风险预算 / 对冲 / 最终报告）。
    两者**并存不互相覆盖**：存量类型继续被 pipeline / web / MCP 使用，新契约服务于
    「regime 状态路由 + 双席位包 + 加权合成」这条新链路。

两条硬约束（贯穿本文件）：
    ① LLM 不得覆盖确定性计算（regime_state / 筛子阈值 / 风险预算 / 对冲比例）；
    ② 未带 ``invalidation`` 的结论一律 ``confidence=0``。
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

# --- 枚举字面量 -----------------------------------------------------------
RegimeState = Literal[
    "OFFENSIVE",
    "CAUTIOUS_OFFENSIVE",
    "CAUTIOUS_DEFENSIVE",
    "DEFENSIVE",
]
Direction = Literal["long", "watch", "avoid"]
# "shared" = 两包都在场的共享席（缠论：结构否决 + 买点确认）
PackName = Literal["offensive", "defensive", "shared"]

REGIME_STATES: tuple[str, ...] = (
    "OFFENSIVE",
    "CAUTIOUS_OFFENSIVE",
    "CAUTIOUS_DEFENSIVE",
    "DEFENSIVE",
)
DIRECTIONS: tuple[str, ...] = ("long", "watch", "avoid")


class RegimeSignal(BaseModel):
    """regime 三票之一（ERP / 趋势 / 波动率）的投票结果。

    ``strength`` 是把该票归一化到 0~1 的**攻/防强度**（0 = 极防守，0.5 = 中性，
    1 = 极进攻），用于前端画连续强度条；``thresholds`` 是该票的判定阈值，
    供面板显示「离翻档还差多少」。

    ⚠️ 归一化带宽是**引擎自设（origin: engine）**，不是外部一手口径 ——
    外部机构多用「历史分位」标尺（见 docs/architecture/regime-research.md）。
    """

    signal_type: Literal["erp", "trend", "vol"]
    value: float
    direction: Literal["offense", "defense", "neutral"]
    strength: float = Field(default=0.5, ge=0.0, le=1.0)
    thresholds: dict[str, float] = Field(default_factory=dict)
    unit: str = ""                # 阈值单位：z / relative_to_slow_ma / ratio_short_over_long


class RegimeResult(BaseModel):
    """确定性计算出的市场状态。LLM 不得修改本对象。"""

    date: str
    state: RegimeState
    votes: list[RegimeSignal]
    veto_triggered: bool = False
    hysteresis_pending: bool = False


class SeatOutput(BaseModel):
    """单个席位的输出契约。

    硬约束：
        * ``invalidation`` 非空（字段级 min_length=1）；
        * ``direction == "long"`` 时必须同时给出 ``stop_loss``；
        * 价格类字段必须 > 0。
    """

    seat_id: str
    pack: PackName
    score: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    direction: Direction
    stop_loss: float | None = None
    target: float | None = None
    speculative_target: float | None = None  # 仅 serenity 席位可用
    horizon: Literal["days", "weeks", "months", "quarters", "years"]
    catalysts: list[str] = Field(default_factory=list)
    evidence_list: list[str] = Field(default_factory=list)
    invalidation: str = Field(min_length=1)  # 非空，硬约束

    @field_validator("stop_loss", "target", "speculative_target")
    @classmethod
    def _positive(cls, v):
        if v is not None and v <= 0:
            raise ValueError("price must be > 0")
        return v

    @model_validator(mode="after")
    def _invalidation_required_for_long(self):
        if self.direction == "long" and not self.invalidation.strip():
            raise ValueError("direction=long requires non-empty invalidation")
        if self.direction == "long" and self.stop_loss is None:
            raise ValueError("direction=long requires stop_loss")
        return self


class ResearchOutput(BaseModel):
    """研究 agent 的输出（15 个研究角色，不参与方向投票，只提供证据）。"""

    role_id: str
    score: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    evidence_list: list[str] = Field(default_factory=list)
    catalysts: list[str] = Field(default_factory=list)


class RiskBudget(BaseModel):
    """风险预算：三段之和必须为 1（由确定性规则给出，LLM 不得改）。"""

    equity_risk: float = Field(ge=0, le=1)
    bond_cash_risk: float = Field(ge=0, le=1)
    hedge_budget: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _sum_to_one(self):
        s = self.equity_risk + self.bond_cash_risk + self.hedge_budget
        if abs(s - 1.0) > 1e-6:
            raise ValueError(f"risk budget must sum to 1.0, got {s}")
        return self


class HedgePlan(BaseModel):
    """对冲方案（确定性计算，LLM 只能解释不能改比例）。"""

    instruments: list[Literal["IF", "IC", "IM", "MO_put", "cash"]]
    hedge_ratio: float = Field(ge=0, le=1)
    estimated_cost: float = Field(ge=0)
    gate_triggered: bool = False
    rationale: str


class StockVerdict(BaseModel):
    """单只标的的最终裁决。"""

    ticker: str
    judgment: Literal["bullish", "neutral", "bearish"]
    attack_score: float
    stop_loss: float | None = None
    target: float | None = None
    horizon: str
    catalysts: list[str] = Field(default_factory=list)
    invalidation: str = Field(min_length=1)
    seat_outputs: dict[str, SeatOutput]


class FinalReport(BaseModel):
    """一次攻防自适应选股运行的最终报告。"""

    run_id: str
    date: str
    regime_state: RegimeState
    offense_defense_score: float = Field(ge=-1, le=1)
    seat_pack_weights: dict[PackName, float]
    pack_divergence: float = Field(ge=0, le=1)
    risk_budget: RiskBudget
    hedge_plan: HedgePlan
    per_stock: list[StockVerdict]
    manifest: dict


# ==========================================================
# 专家问卷式德尔菲投票（2026-11-12）
#
# 机制移植自 D:\delphi_liOU 的《德尔菲分析框架》与《统计汇总模板》：
#   · 每席对统一维度表打 1–5 分（Likert）+ 独立结论 + 区间 + 理由 + 证伪；
#   · 每维度统计 中位数 / 均值 / 标准差 / IQR / CV；
#   · 共识度：强 CV<0.15，中 0.15≤CV<0.25，弱 CV≥0.25（弱则进第 2 轮）；
#   · 第 2 轮把第 1 轮统计与匿名典型意见回注给席位再评；
#   · 偏离均值 ±2σ 的极端观点必须保留（不抹平分歧）；
#   · 综合共识 = 判断一致性×0.5 + 价格收敛度×0.3 + 轮次稳定度×0.2。
# ==========================================================

#: 问卷的四个评分维度（与 delphi_liOU 的 A/B/C/D 对齐）
DELPHI_DIMENSIONS: tuple[str, ...] = ("fundamental", "industry", "risk", "valuation_tech")

DIMENSION_NAMES: dict[str, str] = {
    "fundamental": "基本面",
    "industry": "行业与赛道",
    "risk": "风险敞口",
    "valuation_tech": "估值与技术结构",
}


class PriceZone(BaseModel):
    """买卖区间（问卷口径：给出区间而非单点）。"""

    low: float
    high: float


class SeatOpinion(BaseModel):
    """一个席位在某一轮里的**独立**意见。

    问卷纪律：席位之间互不可见（防锚定），也不按"谁更像大师"加权；
    权重只由状态路由与结构化统计给出。
    """

    seat_id: str
    pack: PackName
    round: int = 1
    # —— 问卷式评分 ——
    dimension_scores: dict[str, int] = Field(default_factory=dict)  # 维度 -> 1..5
    score_reason: str = ""                                          # 总理由（≤80 字）
    # —— 结论 ——
    direction: Direction
    confidence: float = Field(ge=0, le=1)
    buy_zone: PriceZone | None = None
    sell_zone: PriceZone | None = None
    stop_loss: float | None = None
    # —— 硬约束 ——
    invalidation: str = Field(min_length=1)
    evidence_list: list[str] = Field(default_factory=list)
    catalysts: list[str] = Field(default_factory=list)
    # —— 分歧保留（±2σ 极端观点）——
    dissent: str = ""

    @field_validator("stop_loss")
    @classmethod
    def _positive_stop(cls, v):
        if v is not None and v <= 0:
            raise ValueError("stop_loss must be > 0")
        return v


class DimensionStats(BaseModel):
    """一个维度在某一轮上的统计（问卷口径）。"""

    dimension: str
    n: int
    median: float
    mean: float
    stdev: float
    iqr: float
    cv: float
    consensus: Literal["strong", "medium", "weak", "insufficient"]
    scores: list[float] = Field(default_factory=list)  # 原始分，保留极端值


class VetoRecord(BaseModel):
    """否决记录（缠论结构否决 / 多席强否决）。"""

    rule: Literal["chanlun_structure", "multi_seat_avoid"]
    seat_ids: list[str] = Field(default_factory=list)
    reason: str
    round: int = 1
    forced_direction: Direction = "watch"


class PackResult(BaseModel):
    """一个席位包（进攻 / 防守 / 共享）的**包内**合成结果。

    包内先做多数票得到包级方向，再由跨包加权合成最终方向。
    """

    pack: PackName
    weight: float = 0.0              # 归一化后的块权重
    direction: Direction = "watch"
    confidence: float = 0.0
    members: list[str] = Field(default_factory=list)
    valid_members: int = 0
    active: bool = True              # 包权重为 0 → 不参与投票


class RoundStats(BaseModel):
    """一轮投票的统计与合成结果。"""

    round: int
    dimensions: list[DimensionStats] = Field(default_factory=list)
    agreement: float = 0.0          # Median±1 同意率
    price_convergence: float = 0.0   # 买卖区间收敛度（1 - 离散度）
    stability: Optional[float] = None  # 轮次稳定度（第 1 轮无）
    consensus_score: float = 0.0     # 三维加权综合共识
    direction: Direction = "watch"
    confidence: float = 0.0
    valid_opinions: int = 0          # 有效席位意见数（0 = 无人投票，结论不可判定）
    veto: Optional[VetoRecord] = None
    conflicts: list[str] = Field(default_factory=list)  # 保留的极端观点摘要
    seat_directions: dict[str, str] = Field(default_factory=dict)
    pack_results: list[PackResult] = Field(default_factory=list)  # 包内合成结果
    pack_divergence: float = 0.0     # 包间分歧度（0 = 各包完全一致）


class SeatVoteResult(BaseModel):
    """一次选股投票的完整结果（可能含两轮）。"""

    ticker: str
    regime_state: RegimeState
    rounds: list[RoundStats] = Field(default_factory=list)
    opinions: list[SeatOpinion] = Field(default_factory=list)
    final: Optional[RoundStats] = None
    convergence: Literal["converged", "second_round", "not_converged"] = "not_converged"
    pending: bool = False  # 第 2 轮是否待发起


__all__ = [
    "REGIME_STATES",
    "DIRECTIONS",
    "RegimeState",
    "Direction",
    "PackName",
    "RegimeSignal",
    "RegimeResult",
    "SeatOutput",
    "ResearchOutput",
    "RiskBudget",
    "HedgePlan",
    "StockVerdict",
    "FinalReport",
    "DELPHI_DIMENSIONS",
    "DIMENSION_NAMES",
    "PriceZone",
    "SeatOpinion",
    "DimensionStats",
    "VetoRecord",
    "RoundStats",
    "SeatVoteResult",
]
