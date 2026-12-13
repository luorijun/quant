"""MODULE 3: 德尔菲单股重研（15 研究 + 席位投票）。

规约 core_pipeline.step_2_research_and_voting:
    agents: "15 Research + 6 Seats (offensive/defensive packs chosen by regime routing) + 6 Auxiliary + Chair"
    prompt_injection: "Inject [Stage Classifier Output] into voting agents' context."
    consensus_logic: "Delphi >= 0.75, max 5 rounds. Median of buy/sell zones."

三条硬约束：
1. 单 agent 超时 60s -> confidence=0.0 并丢弃该节点（不阻塞整体）。
2. 阶段分类结果注入投票 agent，上下文与阶段相关指标优先。
3. 共识未达 0.75 时最多重跑 5 轮；区间取中位数。

攻防自适应改造（方案 F11）：
* 投票席位从「代码里写死的人格」改成 ``config/seats/*.md`` 独立文件，
  按 ``regime_state`` 做状态路由（中间两态两包都跑，按权重合成）；
* 确定性计算（regime_state / 筛子阈值 / 风险预算 / 对冲比例）与 LLM 判断严格分离；
* 未带 ``invalidation`` 的结论一律 ``confidence=0``（由 contracts/schemas.py 强制）。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import statistics
import time
from typing import Any, Dict, List, Optional, Tuple

from ..config import Settings, load_spec, spec_get
from ..errors import DataRateLimitError, QuantPickerError
from ..schemas import (
    AgentResearchOutput,
    DelphiResult,
    FinalJudgment,
    StageId,
    VoteOutput,
    Zone,
)
from ..contracts.schemas import (
    HedgePlan,
    PriceZone,
    RegimeState,
    RiskBudget,
    SeatOpinion,
    SeatOutput,
)
from . import seats as seat_loader
from .hedge import select as hedge_select

log = logging.getLogger(__name__)

# ==========================================
# 15 个研究 agent 的角色定义
# ==========================================
RESEARCH_ROLES: List[Dict[str, str]] = [
    {"id": "R01", "name": "估值纪律", "focus": "PE/PB/FCF收益率 与历史分位是否便宜，绝对估值锚是否可靠"},
    {"id": "R02", "name": "资产负债表安全", "focus": "资产负债率、利息保障倍数、商誉占比、短债压力"},
    {"id": "R03", "name": "盈利质量", "focus": "扣非比例、毛利率稳定性、应收账款与存货周转、一次性损益"},
    {"id": "R04", "name": "现金流真实性", "focus": "经营现金流/净利润、资本开支强度、自由现金流可持续性"},
    {"id": "R05", "name": "分红可持续性", "focus": "股息率、派息率、自由现金流覆盖度"},
    {"id": "R06", "name": "护城河持久性", "focus": "份额、转换成本、网络效应、定价权的可验证证据"},
    {"id": "R07", "name": "行业周期位置", "focus": "当前处在周期底部/中段/顶部，产能与库存周期"},
    {"id": "R08", "name": "成长可见度", "focus": "在手订单、指引兑现率、订阅/结果式收入占比"},
    {"id": "R09", "name": "政策与监管", "focus": "行业政策、准入、补贴退坡、税务变化"},
    {"id": "R10", "name": "地缘敞口", "focus": "海外收入占比、外债、关税与出口管制敏感度"},
    {"id": "R11", "name": "管理层资本配置", "focus": "历史ROIC与投入资本回报、并购纪律、分红回购取舍"},
    {"id": "R12", "name": "股本与摊薄", "focus": "增发、可转债、股权激励摊薄、解禁压力"},
    {"id": "R13", "name": "技术与资金面", "focus": "均线结构、主力资金流向、换手与筹码集中度"},
    {"id": "R14", "name": "下行情景与尾部风险", "focus": "流动性、单一客户、诉讼、治理、财务造假红旗"},
    {"id": "R15", "name": "宏观敏感度", "focus": "利率、汇率、商品价格对其现金流的弹性"},
]

# ==========================================
# 投票席位（方案 F11 §7.1）
#
# 人格与状态约束的唯一真相源 = config/seats/*.md（见 analysis/seats/loader.py）。
# 这里的常量只是**默认路由**；实际路由从 config/agent_spec.yaml 的 seat_routing 读，
# 代码里不写 if-else 路由树。
# ==========================================
VOTING_SEATS_BY_PACK: Dict[str, List[str]] = {
    "offensive": ["serenity", "leopold", "livermore"],
    "defensive": ["buffett", "munger", "graham"],
    "shared": ["chanlun"],
}
# 辅助 6 席（保留旧口径，不带人格）：growth / skeptic / risk / momentum_quant / industry / liquidity_macro
AUXILIARY_VOTERS: List[str] = [
    "growth",
    "skeptic",
    "risk",
    "momentum_quant",
    "industry",
    "liquidity_macro",
]
CHAIR = "chair"

# 辅助席沿用旧投票 agent 的提示词（V04–V09），合成主席 V10 单独处理。
AUXILIARY_ROLES: List[Dict[str, str]] = [
    {"id": "V04", "name": "成长派", "bias": "growth"},
    {"id": "V05", "name": "空头怀疑者", "bias": "skeptic"},
    {"id": "V06", "name": "风控官", "bias": "risk"},
    {"id": "V07", "name": "量化因子", "bias": "momentum_quant"},
    {"id": "V08", "name": "行业专家", "bias": "industry"},
    {"id": "V09", "name": "宏观择时", "bias": "liquidity_macro"},
]

# 遗留的 10 票投票组（防守型流水线仍在用；攻防新链路走上面的席位路由）
VOTING_ROLES: List[Dict[str, str]] = [
    {"id": "V01", "name": "巴菲特式质量价值", "bias": "quality"},
    {"id": "V02", "name": "芒格式逆向", "bias": "contrarian"},
    {"id": "V03", "name": "格雷厄姆深度价值", "bias": "deep_value"},
    {"id": "V04", "name": "成长派", "bias": "growth"},
    {"id": "V05", "name": "空头怀疑者", "bias": "skeptic"},
    {"id": "V06", "name": "风控官", "bias": "risk"},
    {"id": "V07", "name": "量化因子", "bias": "quant"},
    {"id": "V08", "name": "行业专家", "bias": "industry"},
    {"id": "V09", "name": "宏观择时", "bias": "macro"},
    {"id": "V10", "name": "合成主席", "bias": "chair"},
]

# ==========================================
# 事实白名单（方案附录 A 第 1 条）
#
# 只把**内核真的算得出来的字段**交给 LLM，避免模型凭空造数。
# STAGE_METRIC_PRIORITY 必须 ⊆ FACTS_WHITELIST（由 tests/test_seats_contract.py 断言）。
# ==========================================
FACTS_WHITELIST: frozenset = frozenset(
    {
        # 估值与资产
        "price",
        "pe_ttm",
        "pb",
        "roe_3yr",
        "debt_ratio",
        "goodwill_to_equity",
        "dividend_yield",
        "fcf",
        "total_mv",
        "float_mv",
        "list_date",
        "list_days",
        "industry",
        "sw_l1",
        # 成长与产业阶段（stage_inputs 产出）
        "revenue",
        "rev_growth",
        "capex",
        "capex_intensity",
        "backlog_months",
        "prepaid_growth",
        "labor_cost_growth",
        "headcount_growth",
        "staff_num",
        "cash_conversion",
        "net_profit",
        "ocf",
        "stage_report_period",
        # 资金与技术面
        "main_outflow_5d_ratio",
        "garch_vol_forecast",
        "ma200",
        "ret_20d",
        "ret_60d",
        "vol_ratio_20",
        "turnover_pct",
        "turnover_rate",
    }
)

STAGE_GUIDANCE: Dict[int, str] = {
    int(StageId.SCARCITY): (
        "该标的处于稀缺/重资产周期。优先看：资本开支回报率、在手订单覆盖度、"
        "产能爬坡兑现、供需缺口持续性；估值需用产能/订单而非当期利润。"
    ),
    int(StageId.TRUST): (
        "该标的处于叙事兑现早期。优先看：订阅/结果式收入增速、Agent 等新叙事的"
        "真实收入证据、现金消耗速度(runway)、获客成本回收期；警惕叙事与收入脱节。"
    ),
    int(StageId.CONVERGENCE): (
        "该标的处于收敛兑现期。优先看：营收增速是否跑赢人员增速、经营杠杆、"
        "自由现金流转正时点、ROE 质量与分红的可持续性。"
    ),
}

# 方案附录 A 第 2 条：原列表里的 capex_to_rev / roic / cash_runway / nrr /
# order_coverage **内核并不计算**，属于幻觉诱饵，已全部换成真实字段。
STAGE_METRIC_PRIORITY: Dict[int, List[str]] = {
    int(StageId.SCARCITY): [
        "capex_intensity",
        "backlog_months",
        "rev_growth",
        "ocf",
        "cash_conversion",
    ],
    int(StageId.TRUST): [
        "rev_growth",
        "prepaid_growth",
        "cash_conversion",
        "fcf",
        "headcount_growth",
    ],
    int(StageId.CONVERGENCE): [
        "rev_growth",
        "headcount_growth",
        "cash_conversion",
        "fcf",
        "dividend_yield",
    ],
}


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if out != out:
        return default
    return out


def _route_seats(state: Dict[str, Any]) -> Dict[str, List[str]]:
    """列出路由配置里各包声明的席位 id。

    结构（config/agent_spec.yaml::seat_routing）::

        offensive: {seats: [...], weight: 1.0}
        defensive: {seats: [...], weight: 0.0}
        shared:   {seats: [...], weight: 0.5}
    """
    out: Dict[str, List[str]] = {}
    for pack in ("offensive", "defensive", "shared"):
        seats = list((state.get(pack) or {}).get("seats") or [])
        if seats:
            out[pack] = seats
    return out


def _median(values: List[float]) -> float:
    return float(statistics.median(values)) if values else 0.0


class DelphiEngine:
    """德尔菲引擎：15 研究 agent + 10 投票 agent。"""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        spec: Optional[Dict[str, Any]] = None,
        router: Optional[Any] = None,
        registry: Optional[Any] = None,
    ) -> None:
        self.settings = settings or Settings.from_env()
        self.spec = spec if spec is not None else load_spec(self.settings.spec_path)
        self.router = router
        # 行情通道：用于确定性缠论结构计算（共享硬事实）
        self.registry = registry
        self.stock_meta: Dict[str, Dict[str, Any]] = {}
        self.semaphore = asyncio.Semaphore(self.settings.max_concurrency)

    def _complete_json(
        self,
        messages: List[Dict[str, str]],
        tier: str,
        max_tokens: int,
        temperature: float,
        timeout: Optional[int] = None,
    ) -> Tuple[Dict[str, Any], Any]:
        """调用 router.complete_json，按签名兼容旧 mock 并透传底层 HTTP timeout。"""
        fn = self.router.complete_json
        if timeout is not None:
            try:
                params = inspect.signature(fn).parameters
                supports_timeout = "timeout" in params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
            except (TypeError, ValueError):
                supports_timeout = False
            if supports_timeout:
                return fn(messages, tier, max_tokens, temperature, timeout=timeout)
        return fn(messages, tier, max_tokens, temperature)

    # ---------------------------------------------------------------
    # 对外入口
    # ---------------------------------------------------------------
    async def run(
        self,
        ticker: str,
        stage_context: int,
        fundamentals: Optional[Dict[str, Any]] = None,
        price: Optional[float] = None,
        market: str = "cn",
    ) -> DelphiResult:
        """执行完整德尔流程。若配置了外部 15+10 引擎则优先调用外部实现。"""
        if self.settings.external_delphi_enabled and self.settings.external_delphi_entrypoint:
            try:
                return await self._run_external(ticker, stage_context, fundamentals, price)
            except Exception as exc:  # noqa: BLE001
                log.warning("外部德尔菲引擎失败(%s)，回退本地实现: %s", ticker, exc)

        fundamentals = fundamentals or {}
        price = price if price is not None else _safe_float(fundamentals.get("price"))

        max_rounds = 5
        consensus_threshold = 0.75

        research: List[AgentResearchOutput] = []
        votes: List[VoteOutput] = []
        consensus = 0.0
        rounds = 0
        warnings: List[str] = []

        for round_index in range(max_rounds):
            rounds = round_index + 1
            research = await self._run_research(ticker, stage_context, fundamentals, price)
            votes = await self._run_voting(ticker, stage_context, fundamentals, price, research)
            consensus = self._consensus(votes)
            log.info("%s 第 %d 轮共识度 %.3f", ticker, rounds, consensus)
            if consensus >= consensus_threshold:
                break
            if not votes:
                break

        if not votes:
            warnings.append("无有效投票（可能全部超时或 LLM 不可用），已回退到确定性估值")
            fallback = self._fallback_valuation(ticker, fundamentals, price, stage_context)
            fallback.rounds = rounds
            fallback.warnings.extend(warnings)
            return fallback

        buy_low = _median([v.buy_low for v in votes])
        buy_high = _median([v.buy_high for v in votes])
        sell_low = _median([v.sell_low for v in votes])
        sell_high = _median([v.sell_high for v in votes])
        stop_loss = _median([v.stop_loss for v in votes])
        judgment = self._aggregate_judgment(votes)
        confidence = min(1.0, consensus * (sum(v.confidence for v in votes) / max(len(votes), 1)))

        return DelphiResult(
            ticker=ticker,
            stage_id=stage_context,
            rounds=rounds,
            consensus_score=consensus,
            judgment=judgment,
            confidence=confidence,
            buy_zone=Zone(low=min(buy_low, buy_high), high=max(buy_low, buy_high)),
            sell_zone=Zone(low=min(sell_low, sell_high), high=max(sell_low, sell_high)),
            stop_loss=stop_loss,
            research_outputs=research,
            votes=votes,
            warnings=warnings,
            source="local",
        )

    # ---------------------------------------------------------------
    # 外部引擎
    # ---------------------------------------------------------------
    async def _run_external(
        self,
        ticker: str,
        stage_context: int,
        fundamentals: Optional[Dict[str, Any]],
        price: Optional[float],
    ) -> DelphiResult:
        entry = self.settings.external_delphi_entrypoint
        module_name, _, func_name = entry.partition(":")
        if not func_name:
            module_name, _, func_name = entry.rpartition(".")
        module = __import__(module_name, fromlist=[func_name])
        func = getattr(module, func_name)
        timeout = int(spec_get(self.spec, "core_pipeline.external_delphi.timeout", 300))
        payload = await asyncio.wait_for(
            asyncio.to_thread(func, ticker, stage_context, fundamentals, price), timeout=timeout
        )
        if isinstance(payload, DelphiResult):
            return payload
        return DelphiResult(**payload)

    # ---------------------------------------------------------------
    # 研究 agent
    # ---------------------------------------------------------------
    async def _run_research(
        self,
        ticker: str,
        stage_context: int,
        fundamentals: Dict[str, Any],
        price: Optional[float],
    ) -> List[AgentResearchOutput]:
        tasks = [
            self._research_one(role, ticker, stage_context, fundamentals, price)
            for role in RESEARCH_ROLES
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        outputs: List[AgentResearchOutput] = []
        for role, res in zip(RESEARCH_ROLES, results):
            if isinstance(res, BaseException):
                log.warning("研究 agent %s(%s) 失败: %s", role["id"], role["name"], res)
                continue
            if res is not None:
                outputs.append(res)
        return outputs

    async def _research_one(
        self,
        role: Dict[str, str],
        ticker: str,
        stage_context: int,
        fundamentals: Dict[str, Any],
        price: Optional[float],
    ) -> Optional[AgentResearchOutput]:
        prompt = self._research_prompt(role, ticker, stage_context, fundamentals, price)
        messages = [
            {
                "role": "system",
                "content": (
                    "你是防守型量化选股系统中的研究 agent。"
                    f"你的角色是「{role['name']}」，关注点：{role['focus']}。"
                    "只输出 JSON：{\"score\": 0~1 看多程度, \"confidence\": 0~1, \"evidence_list\": [字符串证据]}。"
                    "没有证据就把 confidence 设为 0，不要编造数字。"
                ),
            },
            {"role": "user", "content": prompt},
        ]
        try:
            async with self.semaphore:
                data, _ = await asyncio.wait_for(
                    asyncio.to_thread(
                        self._complete_json,
                        messages,
                        "research_agents",
                        2048,
                        0.3,
                        self.settings.agent_timeout,
                    ),
                    timeout=self.settings.agent_timeout,
                )
        except asyncio.TimeoutError:
            log.warning("研究 agent %s 超时 %ss，丢弃该节点", role["id"], self.settings.agent_timeout)
            return None
        except DataRateLimitError:
            raise
        except QuantPickerError as exc:
            log.warning("研究 agent %s 调用失败: %s", role["id"], exc)
            return None
        except Exception as exc:  # noqa: BLE001
            log.warning("研究 agent %s 异常: %s", role["id"], exc)
            return None

        return AgentResearchOutput(
            agent_id=role["id"],
            score=max(0.0, min(1.0, _safe_float(data.get("score"), 0.0))),
            confidence=max(0.0, min(1.0, _safe_float(data.get("confidence"), 0.0))),
            evidence_list=[str(e) for e in (data.get("evidence_list") or [])][:10],
            stage_context=stage_context,
            role=role["name"],
        )

    def _research_prompt(
        self,
        role: Dict[str, str],
        ticker: str,
        stage_context: int,
        fundamentals: Dict[str, Any],
        price: Optional[float],
    ) -> str:
        guidance = STAGE_GUIDANCE.get(stage_context, "")
        priorities = ", ".join(STAGE_METRIC_PRIORITY.get(stage_context, []))
        facts = {
            k: v
            for k, v in fundamentals.items()
            if k in FACTS_WHITELIST and v is not None
        }
        return (
            f"标的：{ticker}\n当前价：{price}\n"
            f"[Stage Classifier Output] stage_id={stage_context}。{guidance}\n"
            f"该阶段优先指标：{priorities}\n"
            f"可用数据（可能为空，不要臆造）：{json.dumps(facts, ensure_ascii=False, default=str)}\n"
            f"请从「{role['name']}」角度评估，evidence_list 只写你能从数据或常识性事实支撑的条目。"
        )

    # ---------------------------------------------------------------
    # 投票 agent
    # ---------------------------------------------------------------
    async def _run_voting(
        self,
        ticker: str,
        stage_context: int,
        fundamentals: Dict[str, Any],
        price: Optional[float],
        research: List[AgentResearchOutput],
    ) -> List[VoteOutput]:
        research_digest = "\n".join(
            f"- [{r.agent_id} {r.role}] score={r.score:.2f} conf={r.confidence:.2f} "
            f"{'; '.join(r.evidence_list[:3])}"
            for r in research
        ) or "- 无可用研究结论（可能全部超时）"
        tasks = [
            self._vote_one(role, ticker, stage_context, fundamentals, price, research_digest)
            for role in VOTING_ROLES
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        votes: List[VoteOutput] = []
        for role, res in zip(VOTING_ROLES, results):
            if isinstance(res, BaseException):
                log.warning("投票 agent %s(%s) 失败: %s", role["id"], role["name"], res)
                continue
            if res is not None:
                votes.append(res)
        return votes

    async def _vote_one(
        self,
        role: Dict[str, str],
        ticker: str,
        stage_context: int,
        fundamentals: Dict[str, Any],
        price: Optional[float],
        research_digest: str,
    ) -> Optional[VoteOutput]:
        guidance = STAGE_GUIDANCE.get(stage_context, "")
        priorities = ", ".join(STAGE_METRIC_PRIORITY.get(stage_context, []))
        facts = {
            k: v
            for k, v in fundamentals.items()
            if k in FACTS_WHITELIST and v is not None
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "你是防守型量化选股系统中的投票 agent，"
                    f"人格设定：{role['name']}（倾向 {role['bias']}）。"
                    "只输出 JSON：{\"buy_low\": 数字, \"buy_high\": 数字, \"sell_low\": 数字, "
                    "\"sell_high\": 数字, \"stop_loss\": 数字, \"judgment\": "
                    "\"undervalued|fairly_valued|overvalued\", \"confidence\": 0~1, \"rationale\": \"一句话\"}。"
                    "价格必须是数字，无法判断时给 confidence=0。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"标的：{ticker}\n当前价：{price}\n"
                    f"[Stage Classifier Output] stage_id={stage_context}。{guidance}\n"
                    f"该阶段优先指标：{priorities}\n"
                    f"数据：{json.dumps(facts, ensure_ascii=False, default=str)}\n"
                    f"研究结论汇总：\n{research_digest}\n"
                    "请给出你的买卖区间与止损。"
                ),
            },
        ]
        try:
            async with self.semaphore:
                data, _ = await asyncio.wait_for(
                    asyncio.to_thread(
                        self._complete_json,
                        messages,
                        "voting_agents",
                        2048,
                        0.2,
                        self.settings.agent_timeout,
                    ),
                    timeout=self.settings.agent_timeout,
                )
        except asyncio.TimeoutError:
            log.warning("投票 agent %s 超时，丢弃该节点", role["id"])
            return None
        except DataRateLimitError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("投票 agent %s 调用失败: %s", role["id"], exc)
            return None

        buy_low = _safe_float(data.get("buy_low"))
        buy_high = _safe_float(data.get("buy_high"))
        sell_low = _safe_float(data.get("sell_low"))
        sell_high = _safe_float(data.get("sell_high"))
        stop_loss = _safe_float(data.get("stop_loss"))
        if buy_high < buy_low:
            buy_low, buy_high = buy_high, buy_low
        if sell_high < sell_low:
            sell_low, sell_high = sell_high, sell_low

        judgment_raw = str(data.get("judgment", "fairly_valued")).lower()
        try:
            judgment = FinalJudgment(judgment_raw)
        except ValueError:
            judgment = FinalJudgment.FAIRLY_VALUED

        return VoteOutput(
            voter_id=role["id"],
            buy_low=buy_low,
            buy_high=buy_high,
            sell_low=sell_low,
            sell_high=sell_high,
            stop_loss=stop_loss,
            judgment=judgment,
            confidence=max(0.0, min(1.0, _safe_float(data.get("confidence")))),
            rationale=str(data.get("rationale", ""))[:300],
        )

    # ---------------------------------------------------------------
    # 共识
    # ---------------------------------------------------------------
    @staticmethod
    def _consensus(votes: List[VoteOutput]) -> float:
        """共识度：1 - 买卖中枢的归一化四分位距。样本不足 3 票按 0.5 折算。"""
        if not votes:
            return 0.0
        mids = [(v.buy_low + v.buy_high) / 2 for v in votes if (v.buy_low or v.buy_high)]
        if len(mids) < 3:
            return 0.5 * len(mids) / 3.0
        mids.sort()
        median = statistics.median(mids)
        if median <= 0:
            return 0.0
        q1 = mids[int(len(mids) * 0.25)]
        q3 = mids[int(len(mids) * 0.75)]
        dispersion = (q3 - q1) / median
        score = max(0.0, min(1.0, 1.0 - dispersion))
        return score

    @staticmethod
    def _aggregate_judgment(votes: List[VoteOutput]) -> FinalJudgment:
        """按票数加权多数决（信心作为权重）。"""
        if not votes:
            return FinalJudgment.FAIRLY_VALUED
        weights: Dict[FinalJudgment, float] = {}
        for vote in votes:
            weights[vote.judgment] = weights.get(vote.judgment, 0.0) + max(vote.confidence, 0.01)
        return max(weights.items(), key=lambda kv: kv[1])[0]

    # ---------------------------------------------------------------
    # 离线兜底估值（LLM 不可用 / 全部超时时）
    # ---------------------------------------------------------------
    def _fallback_valuation(
        self,
        ticker: str,
        fundamentals: Dict[str, Any],
        price: Optional[float],
        stage_context: int,
    ) -> DelphiResult:
        """确定性估值兜底：基于 PE 分位与股息率给出保守区间，置信度上限 0.3。"""
        price = price or _safe_float(fundamentals.get("price"))
        if not price:
            price = 1.0
        pe = _safe_float(fundamentals.get("pe_ttm"))
        div = _safe_float(fundamentals.get("dividend_yield"))

        discount = 0.10
        if 0 < pe < 15:
            discount = 0.20
        elif pe >= 40:
            discount = 0.02
        if div >= 0.04:
            discount += 0.03

        buy_low = round(price * (1 - discount), 2)
        buy_high = round(price * (1 - discount / 2), 2)
        sell_low = round(price * (1 + discount), 2)
        sell_high = round(price * (1 + discount * 2), 2)
        stop_loss = round(price * (1 - discount * 2), 2)

        if 0 < pe < 15:
            judgment = FinalJudgment.UNDERVALUED
        elif pe >= 40:
            judgment = FinalJudgment.OVERVALUED
        else:
            judgment = FinalJudgment.FAIRLY_VALUED

        return DelphiResult(
            ticker=ticker,
            stage_id=stage_context,
            rounds=0,
            consensus_score=0.0,
            judgment=judgment,
            confidence=0.3,
            buy_zone=Zone(low=buy_low, high=buy_high),
            sell_zone=Zone(low=sell_low, high=sell_high),
            stop_loss=stop_loss,
            source="fallback",
            warnings=["使用确定性兜底估值（LLM 不可用或全部超时），置信度受限"],
        )


    # ===============================================================
    # 攻防自适应：席位投票链路（问卷式德尔菲 + 两轮收敛）
    # ===============================================================
    def _seat_routing(self, regime_state: str) -> Dict[str, Any]:
        """从规约读该状态的**攻/防包权重**（2026-11-12 人工拍板）。

        规约结构（config/agent_spec.yaml::seat_routing）::

            offensive: {seats: [serenity, leopold, livermore], weight: 1.0}
            defensive: {seats: [buffett, munger, graham],        weight: 0.0}
            shared:   {seats: [chanlun],                         weight: 0.5}

        规则：

        * **包权重 = 0 的包不参与投票**，也不会发起任何 LLM 调用；
        * 包内各席均权（席权重 = 包权重 / 包内席数）；
        * ``shared`` 席（缠论）两包都在场，权重独立于包权重；
        * 席权重最后统一归一化到和为 1。

        返回::

            {
              "packs":       {pack: {"seats": [...], "weight": w, "active": bool}},
              "seats":       [参与投票的席位 id],
              "seat_pack":   {seat_id: pack},
              "seat_weight": {seat_id: 归一化权重},
              "pack_weights": {pack: 归一化后的块权重},
              "style":       "offense_defense_packs",
            }
        """
        routing = spec_get(self.spec, "seat_routing", {}) or {}
        state = routing.get(regime_state)
        if not state:
            raise KeyError(f"规约里没有 regime_state={regime_state} 的 seat_routing")

        declared = _route_seats(state)
        if not declared:
            raise KeyError(
                f"规约的 seat_routing.{regime_state} 没有声明任何席位包"
                "（offensive / defensive / shared）"
            )

        # 路由里的席位必须在 config/seats/ 里真实存在，否则直接报错
        available = set(seat_loader.load_all())
        missing = [sid for seats in declared.values() for sid in seats if sid not in available]
        if missing:
            raise KeyError(
                f"规约的 seat_routing.{regime_state} 引用了不存在的席位 {missing}；"
                f"config/seats/ 里可用的席位是 {sorted(available)}"
            )

        packs: Dict[str, Any] = {}
        seat_pack: Dict[str, str] = {}
        seat_weight: Dict[str, float] = {}
        for pack in ("offensive", "defensive", "shared"):
            cfg = dict(state.get(pack) or {})
            seats = list(cfg.get("seats") or VOTING_SEATS_BY_PACK.get(pack, []))
            weight = _safe_float(cfg.get("weight"))
            active = weight > 0 and bool(seats)
            packs[pack] = {"seats": seats, "weight": weight, "active": active}
            if not active:
                continue
            if pack == "shared":
                # 共享席权重独立于包权重，不做包内均分
                for sid in seats:
                    seat_pack[sid] = pack
                    seat_weight[sid] = weight
            else:
                share = weight / len(seats)
                for sid in seats:
                    seat_pack[sid] = pack
                    seat_weight[sid] = share

        total = sum(seat_weight.values())
        if total <= 0:
            raise KeyError(
                f"规约的 seat_routing.{regime_state} 所有包权重都是 0，无席位可投票"
            )
        seat_weight = {sid: round(w / total, 6) for sid, w in seat_weight.items()}
        pack_weights: Dict[str, float] = {}
        for pack, cfg in packs.items():
            if not cfg["active"]:
                pack_weights[pack] = 0.0
                continue
            pack_weights[pack] = round(
                sum(seat_weight[sid] for sid in cfg["seats"] if sid in seat_weight), 6
            )

        return {
            "packs": packs,
            "seats": list(seat_weight.keys()),
            "seat_pack": seat_pack,
            "seat_weight": seat_weight,
            "pack_weights": pack_weights,
            "style": "offense_defense_packs",
        }

    @staticmethod
    def _research_digest(research: List[AgentResearchOutput]) -> str:
        """研究层结论摘要（席位投票的证据底座）。"""
        return "\n".join(
            f"- [{r.agent_id} {r.role}] score={r.score:.2f} conf={r.confidence:.2f} "
            f"{'; '.join(r.evidence_list[:3])}"
            for r in research
        ) or "- 无可用研究结论（可能全部超时）"

    async def _chanlun_facts(self, ticker: str, price: Optional[float]) -> Dict[str, Any]:
        """确定性缠论结构：**所有席位共享的硬事实**。

        取不到行情时返回 ``available=False``，绝不猜方向（不确定就不否决）。
        """
        from . import chanlun as chanlun_mod

        registry = getattr(self, "registry", None)
        if registry is None:
            return {
                "available": False,
                "structure_ok": None,
                "structure_reasons": ["无行情通道，缠论结构不可判定"],
            }
        frame = None
        try:
            frame = registry.get_cached_history(ticker)
        except Exception as exc:  # noqa: BLE001
            log.debug("缠论行情缓存读取失败 %s: %s", ticker, exc)
        if frame is None or len(frame) == 0:
            try:
                frame = await asyncio.to_thread(registry.get_history, ticker)
            except Exception as exc:  # noqa: BLE001
                log.warning("缠论行情获取失败 %s: %s", ticker, exc)
                return {
                    "available": False,
                    "structure_ok": None,
                    "structure_reasons": [f"历史行情不可得：{exc}"],
                }
        if frame is None or len(frame) == 0:
            return {
                "available": False,
                "structure_ok": None,
                "structure_reasons": ["历史行情不可得，缠论结构不可判定"],
            }
        adjustment = "unknown"
        try:
            meta = getattr(self, "stock_meta", {}) or {}
            adjustment = str((meta.get(ticker) or {}).get("data_adjustment") or "unknown")
        except Exception:  # noqa: BLE001
            pass
        try:
            return chanlun_mod.analyze(frame, price=price, data_adjustment=adjustment)
        except Exception as exc:  # noqa: BLE001
            log.warning("缠论结构计算失败 %s: %s", ticker, exc)
            return {
                "available": False,
                "structure_ok": None,
                "structure_reasons": [f"缠论结构计算失败：{exc}"],
            }

    async def _run_seat_round(
        self,
        round_no: int,
        seats: List[str],
        regime_state: str,
        stage_context: int,
        facts: Dict[str, Any],
        digest: str,
        ticker: str,
        price: Optional[float],
        extra: str = "",
    ) -> List[SeatOpinion]:
        """跑一轮：各席**独立**投票（互不可见，防锚定）。"""
        tasks = [
            self._vote_one_seat(
                seat_id, round_no, regime_state, stage_context, facts, digest, ticker, price, extra
            )
            for seat_id in seats
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        out: List[SeatOpinion] = []
        for seat_id, res in zip(seats, results):
            if isinstance(res, BaseException):
                log.warning("席位 %s（第 %d 轮）失败: %s", seat_id, round_no, res)
                continue
            if res is not None:
                out.append(res)
        return out

    async def _vote_one_seat(
        self,
        seat_id: str,
        round_no: int,
        regime_state: str,
        stage_context: int,
        facts: Dict[str, Any],
        digest: str,
        ticker: str,
        price: Optional[float],
        extra: str = "",
    ) -> Optional[SeatOpinion]:
        """跑一个席位的独立意见（问卷式：四维打分 + 结论 + 区间 + 证伪）。"""
        spec = seat_loader.get(seat_id)
        guidance = STAGE_GUIDANCE.get(stage_context, "")
        priorities = ", ".join(STAGE_METRIC_PRIORITY.get(stage_context, []))
        schema = json.dumps(SeatOpinion.model_json_schema(), ensure_ascii=False)
        system = (
            f"【你是席位 {spec.seat_id}（{spec.display_name}）】\n"
            f"{spec.system_prompt(regime_state)}\n\n[输出契约 JSON Schema]\n{schema}\n"
            "只输出一个 JSON 对象。dimension_scores 必须给出四个维度 "
            "fundamental / industry / risk / valuation_tech 的 1~5 整数"
            "（5 = 最好；risk 维度 5 = 风险最低）。"
            "你是独立投票的一席：不得推测其他席位的意见，也不得向任何均值靠拢。"
        )
        user = (
            f"标的：{ticker}\n当前价：{price}\n"
            f"[Stage Classifier Output] stage_id={stage_context}。{guidance}\n"
            f"该阶段优先指标：{priorities}\n"
            f"当前市场状态 regime_state：{regime_state}（第 {round_no} 轮）\n"
            f"可用事实（可能为空，不要臆造）：\n"
            f"{json.dumps(facts, ensure_ascii=False, default=str)}\n"
            f"研究结论汇总：\n{digest}\n"
        )
        if extra:
            user += f"\n{extra}\n"
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        try:
            async with self.semaphore:
                data, _ = await asyncio.wait_for(
                    asyncio.to_thread(
                        self._complete_json,
                        messages,
                        "voting_agents",
                        4096,
                        0.2,
                        self.settings.seat_timeout,
                    ),
                    timeout=self.settings.seat_timeout,
                )
        except asyncio.TimeoutError:
            log.warning(
                "席位 %s（第 %d 轮）超时 %ss，丢弃该节点",
                seat_id,
                round_no,
                self.settings.seat_timeout,
            )
            return None
        except DataRateLimitError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("席位 %s（第 %d 轮）调用失败: %s", seat_id, round_no, exc)
            return None
        return self._build_seat_opinion(spec, data, regime_state, round_no)

    @staticmethod
    def _build_seat_opinion(
        spec: Any, data: Dict[str, Any], regime_state: str, round_no: int
    ) -> Optional[SeatOpinion]:
        """把模型输出夹进契约：方向白名单、置信上限、证伪条件、long 必须有止损。"""
        payload = dict(data or {})
        payload["seat_id"] = spec.seat_id
        payload["pack"] = spec.pack
        payload["round"] = int(round_no)

        dims = payload.get("dimension_scores") or {}
        payload["dimension_scores"] = {
            str(k): int(v)
            for k, v in dims.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        payload["direction"] = str(payload.get("direction") or "watch")
        try:
            payload["confidence"] = float(payload.get("confidence") or 0.0)
        except (TypeError, ValueError):
            payload["confidence"] = 0.0
        payload["evidence_list"] = [str(e) for e in (payload.get("evidence_list") or [])]
        payload["catalysts"] = [str(e) for e in (payload.get("catalysts") or [])]
        payload["score_reason"] = str(payload.get("score_reason") or "")[:200]
        payload["dissent"] = str(payload.get("dissent") or "")[:200]

        constraint = (spec.regime_constraints or {}).get(regime_state) or {}
        allowed = list(constraint.get("allow_direction") or [])

        # 铁律：未带证伪条件 → confidence=0
        if not str(payload.get("invalidation") or "").strip():
            payload["invalidation"] = "（模型未提供证伪条件，按铁律 confidence=0）"
            payload["confidence"] = 0.0
        # 方向越界 → 夹到最保守的允许方向并归零
        if allowed and payload["direction"] not in allowed:
            fallback = next(
                (d for d in ("avoid", "watch", "long") if d in allowed),
                payload["direction"],
            )
            payload["direction"] = fallback
            payload["confidence"] = 0.0
        # long 必须有止损
        if payload["direction"] == "long" and not payload.get("stop_loss"):
            fallback = "watch" if "watch" in allowed else ("avoid" if "avoid" in allowed else "watch")
            payload["direction"] = fallback
            payload["confidence"] = 0.0
        # 买卖区间
        for key in ("buy_zone", "sell_zone"):
            zone = payload.get(key)
            if isinstance(zone, dict) and "low" in zone and "high" in zone:
                try:
                    payload[key] = PriceZone(low=float(zone["low"]), high=float(zone["high"]))
                except (TypeError, ValueError):
                    payload[key] = None
            else:
                payload[key] = None

        try:
            opinion = SeatOpinion(**payload)
        except Exception as exc:  # noqa: BLE001
            log.warning("席位 %s 输出不满足契约: %s", spec.seat_id, exc)
            return None
        try:
            return spec.validate(opinion, regime_state)
        except ValueError as exc:
            if "evidence" in str(exc):
                opinion = opinion.model_copy(update={"confidence": 0.0})
                return spec.validate(opinion, regime_state, strict_evidence=False)
            log.warning("席位 %s 违反状态契约: %s", spec.seat_id, exc)
            return None

    async def run_seats(
        self,
        ticker: str,
        stage_context: int,
        regime_state: str,
        fundamentals: Optional[Dict[str, Any]] = None,
        price: Optional[float] = None,
        market: str = "cn",
    ) -> Dict[str, Any]:
        """攻防自适应主链路（问卷式德尔菲 + 攻/防双包）：

        1. 确定性缠论结构（共享硬事实，含否决依据）；
        2. 15 个研究 agent 提供证据底座；
        3. 按 regime 决定**攻/防包权重**（权重为 0 的包不发起 LLM 调用）；
        4. 第 1 轮：各席**独立**投票；
        5. 统计（中位数/IQR/CV → 共识度）；弱共识则进第 2 轮（回注匿名统计）；
        6. 合成：包内多数票 → 跨包加权 → 分歧保留与降仓 → 一票否决；
        7. 风险预算与对冲（确定性）。
        """
        from . import seat_vote
        from .chanlun import structure_verdict

        fundamentals = fundamentals or {}
        price = price if price is not None else _safe_float(fundamentals.get("price"))
        routing = self._seat_routing(regime_state)
        seats = list(routing.get("seats") or [])
        warnings: List[str] = []

        # 0) 确定性缠论结构（所有席位共享）
        chan = await self._chanlun_facts(ticker, price)
        chan_ok = structure_verdict(chan)

        # 1) 研究层（证据底座）
        research = await self._run_research(ticker, stage_context, fundamentals, price)
        digest = self._research_digest(research)

        facts = {
            key: value
            for key, value in fundamentals.items()
            if key in FACTS_WHITELIST and value is not None
        }
        facts["chanlun_structure"] = chan

        if not seats:
            warnings.append("当前状态没有可投票的席位")
        if not research:
            warnings.append("研究层无有效结论（LLM 不可用或全部超时），证据底座为空")

        # 2) 第 1 轮
        opinions: List[SeatOpinion] = []
        rounds = []
        convergence = "not_converged"
        if seats:
            round1 = await self._run_seat_round(
                1, seats, regime_state, stage_context, facts, digest, ticker, price
            )
            opinions.extend(round1)
            stats1 = seat_vote.summarize_round(
                1,
                round1,
                chanlun_structure_ok=chan_ok,
                seat_pack=routing.get("seat_pack"),
                seat_weight=routing.get("seat_weight"),
                packs=routing.get("packs"),
            )
            rounds.append(stats1)
            if not round1:
                warnings.append(
                    "第 1 轮无有效席位意见（LLM 不可用 / 限流 / 全部超时）："
                    "结论不可判定，不得当作「观察」使用"
                )

            # 3) 弱共识 → 第 2 轮（回注匿名统计与典型意见）
            max_rounds = int(spec_get(self.spec, "synthesis.rounds.max", 2) or 2)
            if max_rounds >= 2 and seat_vote.needs_second_round(stats1):
                feedback = seat_vote.build_feedback(stats1, round1)
                round2 = await self._run_seat_round(
                    2,
                    seats,
                    regime_state,
                    stage_context,
                    facts,
                    digest,
                    ticker,
                    price,
                    feedback,
                )
                if round2:
                    opinions.extend(round2)
                    stats2 = seat_vote.summarize_round(
                        2,
                        round2,
                        previous=stats1,
                        chanlun_structure_ok=chan_ok,
                        seat_pack=routing.get("seat_pack"),
                        seat_weight=routing.get("seat_weight"),
                        packs=routing.get("packs"),
                    )
                    rounds.append(stats2)
                    convergence = "second_round"
                else:
                    convergence = "not_converged"
            else:
                convergence = "converged"

        final = rounds[-1] if rounds else None

        # 4) 风险预算与对冲（确定性）
        budget_raw = spec_get(self.spec, f"regime.{regime_state}", None)
        if not budget_raw:
            raise KeyError(f"规约里没有 regime.{regime_state} 的风险预算")
        budget = RiskBudget(**budget_raw)
        hedge = hedge_select(regime_state, budget, self.spec)

        # 5) 辅助席（权重未确认 → 不参与加权）
        aux_weight = spec_get(self.spec, "synthesis.auxiliary_weight")
        auxiliary: List[VoteOutput] = []
        if aux_weight is None:
            warnings.append(
                "辅助 6 席未参与加权：synthesis.auxiliary_weight 尚未人工确认（方案 §12）"
            )
        else:
            auxiliary = await self._run_auxiliary(
                ticker, stage_context, fundamentals, price, digest
            )

        latest: Dict[str, Any] = {}
        for op in opinions:
            latest[op.seat_id] = op.model_dump(mode="json")

        return {
            "ticker": ticker,
            "regime_state": regime_state,
            "research": [r.model_dump(mode="json") for r in research],
            "seat_outputs": latest,
            "opinions": [op.model_dump(mode="json") for op in opinions],
            "synthesis": {
                "rounds": [seat_vote.round_view(r) for r in rounds],
                "final": seat_vote.round_view(final) if final else None,
                "convergence": convergence,
                "mechanism": "问卷式德尔菲：独立投票 → 维度统计 → 共识度分级 → 弱则第 2 轮",
            },
            "chanlun_structure": chan,
            "risk_budget": budget.model_dump(mode="json"),
            "hedge_plan": hedge.model_dump(mode="json"),
            "routing": routing,
            "auxiliary_votes": [v.model_dump(mode="json") for v in auxiliary],
            "warnings": warnings,
        }

    # ===============================================================
    # 辅助席（权重未确认时不参与加权）
    # ===============================================================
    async def _run_auxiliary(
        self,
        ticker: str,
        stage_context: int,
        fundamentals: Dict[str, Any],
        price: Optional[float],
        research_digest: str,
    ) -> List[VoteOutput]:
        """辅助 6 席（沿用旧投票 agent 口径，不带人格）。"""
        tasks = [
            self._vote_one(role, ticker, stage_context, fundamentals, price, research_digest)
            for role in AUXILIARY_ROLES
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        votes: List[VoteOutput] = []
        for role, res in zip(AUXILIARY_ROLES, results):
            if isinstance(res, BaseException):
                log.warning("辅助席 %s 失败: %s", role["id"], res)
                continue
            if res is not None:
                votes.append(res)
        return votes


# ==========================================
# 问卷式德尔菲合成入口（方案 §12 之后的正式机制）
# ==========================================
def synthesize_rounds(
    round_no: int,
    opinions: List[SeatOpinion],
    previous=None,
    chanlun_structure_ok: Optional[bool] = None,
):
    """一轮投票的统计与合成（薄封装，真实实现见 analysis/seat_vote.py）。"""
    from .seat_vote import summarize_round

    return summarize_round(
        round_no,
        opinions,
        previous=previous,
        chanlun_structure_ok=chanlun_structure_ok,
    )


def run_delphi_analyze(
    ticker: str,
    stage_context: int,
    regime_state: str,
    fundamentals: Optional[Dict[str, Any]] = None,
    price: Optional[float] = None,
    market: str = "cn",
) -> Dict[str, Any]:
    """对外入口：15 研究 + 6 席位（按 routing）+ 合成 + 风险预算 + 对冲。

    对应 MCP 工具 ``run_delphi_analyze(stock_code, stage_context, regime_state)``。
    """
    engine = DelphiEngine()
    return asyncio.run(
        engine.run_seats(
            ticker=ticker,
            stage_context=stage_context,
            regime_state=regime_state,
            fundamentals=fundamentals,
            price=price,
            market=market,
        )
    )


__all__ = [
    "DelphiEngine",
    "RESEARCH_ROLES",
    "VOTING_ROLES",
    "VOTING_SEATS_BY_PACK",
    "AUXILIARY_VOTERS",
    "AUXILIARY_ROLES",
    "CHAIR",
    "FACTS_WHITELIST",
    "STAGE_GUIDANCE",
    "STAGE_METRIC_PRIORITY",
    "synthesize_rounds",
    "run_delphi_analyze",
]
