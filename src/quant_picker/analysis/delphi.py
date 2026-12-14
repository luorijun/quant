"""MODULE 3: 德尔菲单股重研（15 研究 + 攻防自适应席位投票）。

规约 core_pipeline.step_2_research_and_voting:
    agents: "15 Research + Regime-routed Seats (offensive/defensive packs + shared chanlun)"
    prompt_injection: "Inject [Stage Classifier Output] into voting agents' context."
    consensus_logic: "Dimension statistics -> Strong/Medium/Weak consensus -> at most 2 rounds."

硬约束：
1. 单节点超时丢弃该节点；研究层全败或首轮无有效席位时 fail-fast 中止（不做无价值兜底）。
2. 鉴权失败 (AuthError) / 触发限流 (DataRateLimitError) 立即向上传播，不继续空转重试。
3. 阶段分类结果注入席位提示词（未归类 stage_id=None 时明确按通用口径分析，不注入错误阶段偏置）。
4. 确定性计算（regime_state / 缠论结构 / 风险预算 / 对冲比例）与 LLM 判断严格分离；
   未带 ``invalidation`` 的结论一律 ``confidence=0``（由 contracts/schemas.py 强制）。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import statistics
from typing import Any, Dict, List, Optional, Tuple

from ..config import Settings, load_spec, spec_get
from ..errors import AuthError, DataRateLimitError, QuantPickerError
from ..schemas import AgentResearchOutput, StageId
from ..contracts.schemas import HedgePlan, PriceZone, RegimeState, RiskBudget, SeatOpinion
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


def _safe_float(value: Any, default: Optional[float] = 0.0) -> Optional[float]:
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
    """德尔菲引擎：15 研究 agent + 攻防自适应席位投票。"""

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
    # 研究 agent
    # ---------------------------------------------------------------
    async def _run_research(
        self,
        ticker: str,
        stage_context: Optional[int],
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
                if isinstance(res, (AuthError, DataRateLimitError)):
                    raise res
                log.warning("研究 agent %s(%s) 失败: %s", role["id"], role["name"], res)
                continue
            if res is not None:
                outputs.append(res)
        return outputs

    async def _research_one(
        self,
        role: Dict[str, str],
        ticker: str,
        stage_context: Optional[int],
        fundamentals: Dict[str, Any],
        price: Optional[float],
    ) -> Optional[AgentResearchOutput]:
        prompt = self._research_prompt(role, ticker, stage_context, fundamentals, price)
        messages = [
            {
                "role": "system",
                "content": (
                    "你是量化选股系统中的研究 agent。"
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
        except (AuthError, DataRateLimitError):
            raise
        except QuantPickerError as exc:
            log.warning("研究 agent %s 调用失败: %s", role["id"], exc)
            return None
        except Exception as exc:  # noqa: BLE001
            log.warning("研究 agent %s 异常: %s", role["id"], exc)
            return None

        return AgentResearchOutput(
            agent_id=role["id"],
            score=max(0.0, min(1.0, _safe_float(data.get("score"), 0.0) or 0.0)),
            confidence=max(0.0, min(1.0, _safe_float(data.get("confidence"), 0.0) or 0.0)),
            evidence_list=[str(e) for e in (data.get("evidence_list") or [])][:10],
            stage_context=stage_context,
            role=role["name"],
        )

    def _research_prompt(
        self,
        role: Dict[str, str],
        ticker: str,
        stage_context: Optional[int],
        fundamentals: Dict[str, Any],
        price: Optional[float],
    ) -> str:
        if stage_context is None:
            stage_line = "[Stage Classifier Output] 未归类（stage_id=None，无产业阶段偏置，按通用基本面/估值/技术口径评估）"
            priorities = "pe_ttm, pb, roe_3yr, debt_ratio, dividend_yield, fcf, rev_growth"
        else:
            guidance = STAGE_GUIDANCE.get(stage_context, "")
            priorities = ", ".join(STAGE_METRIC_PRIORITY.get(stage_context, []))
            stage_line = f"[Stage Classifier Output] stage_id={stage_context}。{guidance}"
        facts = {
            k: v
            for k, v in fundamentals.items()
            if k in FACTS_WHITELIST and v is not None
        }
        return (
            f"标的：{ticker}\n当前价：{price}\n"
            f"{stage_line}\n"
            f"该阶段优先指标：{priorities}\n"
            f"可用数据（可能为空，不要臆造）：{json.dumps(facts, ensure_ascii=False, default=str)}\n"
            f"请从「{role['name']}」角度评估，evidence_list 只写你能从数据或常识性事实支撑的条目。"
        )


    # ===============================================================
    # 攻防自适应：席位投票链路（问卷式德尔菲 + 两轮收敛）
    # ===============================================================
    def _seat_routing(self, regime_state: str, macro: Optional[Any] = None) -> Dict[str, Any]:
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
            seats = list(cfg.get("seats") or [])
            weight = _safe_float(cfg.get("weight")) or 0.0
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

        macro_adjustments: List[str] = []
        eu_spread = getattr(macro, "eu_spread_bp", None) if macro is not None else None
        eu_rule = spec_get(self.spec, "macro_calibration.indicators.eu_debt_spread", {}) or {}
        eu_mult = (
            _safe_float((eu_rule.get("action") or {}).get("defensive_expert_weight_multiplier"), 1.10)
            or 1.10
        )
        if (
            eu_spread is not None
            and (_safe_float(eu_spread, 0.0) or 0.0) > 150
            and packs.get("defensive", {}).get("active")
        ):
            for sid in list(seat_weight.keys()):
                if seat_pack.get(sid) == "defensive":
                    seat_weight[sid] = seat_weight[sid] * eu_mult
            macro_adjustments.append(
                f"法德利差 {float(eu_spread):.0f}bp > 150bp：防守席位权重 ×{eu_mult:.2f}"
            )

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
            "macro_adjustments": macro_adjustments,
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

    async def _chanlun_facts(
        self,
        ticker: str,
        price: Optional[float],
        history: Any = None,
    ) -> Dict[str, Any]:
        """确定性缠论结构：**所有席位共享的硬事实**。

        取不到行情时返回 ``available=False``，绝不猜方向（不确定就不否决）。
        """
        from . import chanlun as chanlun_mod

        frame = history
        if frame is None or len(frame) == 0:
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
        stage_context: Optional[int],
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
                if isinstance(res, (AuthError, DataRateLimitError)):
                    raise res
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
        stage_context: Optional[int],
        facts: Dict[str, Any],
        digest: str,
        ticker: str,
        price: Optional[float],
        extra: str = "",
    ) -> Optional[SeatOpinion]:
        """跑一个席位的独立意见（问卷式：四维打分 + 结论 + 区间 + 证伪）。"""
        spec = seat_loader.get(seat_id)
        if stage_context is None:
            stage_line = "[Stage Classifier Output] 未归类（stage_id=None，无产业阶段偏置，按通用基本面/估值/技术口径评估）"
            priorities = "pe_ttm, pb, roe_3yr, debt_ratio, dividend_yield, fcf, rev_growth"
        else:
            guidance = STAGE_GUIDANCE.get(stage_context, "")
            priorities = ", ".join(STAGE_METRIC_PRIORITY.get(stage_context, []))
            stage_line = f"[Stage Classifier Output] stage_id={stage_context}。{guidance}"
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
            f"{stage_line}\n"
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
        except (AuthError, DataRateLimitError):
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

    async def run(
        self,
        ticker: str,
        stage_context: Optional[int],
        regime_state: str = "DEFENSIVE",
        fundamentals: Optional[Dict[str, Any]] = None,
        price: Optional[float] = None,
        market: str = "cn",
        history: Any = None,
        macro: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """统一主链路（15 研究 + 攻防席位问卷式德尔菲 + 区间合成 + 风险预算与对冲）：

        1. 确定性缠论结构（直接复用上游日线，含否决依据）；
        2. 15 个研究 agent 提供证据底座（全败 fail-fast）；
        3. 按 regime（及法德利差预警）决定**攻/防包权重**（权重为 0 的包不发起 LLM 调用）；
        4. 第 1 轮：各席**独立**投票（全败 fail-fast）；
        5. 统计（中位数/IQR/CV → 共识度）；弱共识则进第 2 轮（回注匿名统计）；
        6. 合成：包内多数票 → 跨包加权 → 分歧保留与降仓 → 一票否决 + 买卖区间中位数 & 止损；
        7. 风险预算与对冲（确定性）。
        """
        from . import seat_vote
        from .chanlun import structure_verdict

        fundamentals = fundamentals or {}
        price = price if price is not None else _safe_float(fundamentals.get("price"), None)
        routing = self._seat_routing(regime_state, macro=macro)
        seats = list(routing.get("seats") or [])
        if not seats:
            raise QuantPickerError(f"市场状态 {regime_state} 下没有可投票的席位")
        warnings: List[str] = list(routing.get("macro_adjustments") or [])

        # 0) 确定性缠论结构（所有席位共享）
        chan = await self._chanlun_facts(ticker, price, history=history)
        chan_ok = structure_verdict(chan)

        # 1) 研究层（证据底座）
        research = await self._run_research(ticker, stage_context, fundamentals, price)
        if not research:
            raise QuantPickerError(
                f"{ticker} 研究层 15 个节点全部失败（LLM 不可用或全部超时），中止重研"
            )
        digest = self._research_digest(research)

        facts = {
            key: value
            for key, value in fundamentals.items()
            if key in FACTS_WHITELIST and value is not None
        }
        facts["chanlun_structure"] = chan

        # 2) 第 1 轮
        opinions: List[SeatOpinion] = []
        rounds = []
        convergence = "not_converged"
        round1 = await self._run_seat_round(
            1, seats, regime_state, stage_context, facts, digest, ticker, price
        )
        if not round1:
            raise QuantPickerError(
                f"{ticker} 第 1 轮无有效席位意见（LLM 不可用 / 限流 / 全部超时），结论不可判定"
            )
        opinions.extend(round1)
        final_opinions = list(round1)
        stats1 = seat_vote.summarize_round(
            1,
            round1,
            chanlun_structure_ok=chan_ok,
            seat_pack=routing.get("seat_pack"),
            seat_weight=routing.get("seat_weight"),
            packs=routing.get("packs"),
        )
        rounds.append(stats1)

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
                final_opinions = list(round2)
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
                warnings.append("第 2 轮无有效新意见，沿用第 1 轮分布")
        else:
            convergence = "converged"

        final = rounds[-1]
        final_view = seat_vote.round_view(final)
        direction = str(final_view.get("direction") or "watch")
        consensus_score = float(final_view.get("consensus_score") or 0.0)
        confidence = float(final_view.get("confidence") or 0.0)

        # 买/卖区间取最终轮各有效席位中位数；止损取最紧风控线（看多席位优先，全无则 None）
        buy_lows = [float(op.buy_zone.low) for op in final_opinions if op.buy_zone is not None]
        buy_highs = [float(op.buy_zone.high) for op in final_opinions if op.buy_zone is not None]
        sell_lows = [float(op.sell_zone.low) for op in final_opinions if op.sell_zone is not None]
        sell_highs = [float(op.sell_zone.high) for op in final_opinions if op.sell_zone is not None]

        buy_zone = None
        if buy_lows and buy_highs:
            b_low = round(_median(buy_lows), 4)
            b_high = round(_median(buy_highs), 4)
            buy_zone = {"low": min(b_low, b_high), "high": max(b_low, b_high)}

        sell_zone = None
        if sell_lows and sell_highs:
            s_low = round(_median(sell_lows), 4)
            s_high = round(_median(sell_highs), 4)
            sell_zone = {"low": min(s_low, s_high), "high": max(s_low, s_high)}

        long_stops = [
            float(op.stop_loss)
            for op in final_opinions
            if op.direction == "long" and op.stop_loss is not None
        ]
        all_stops = [float(op.stop_loss) for op in final_opinions if op.stop_loss is not None]
        stop_loss: Optional[float] = None
        if long_stops:
            stop_loss = round(max(long_stops), 4)
        elif all_stops:
            stop_loss = round(max(all_stops), 4)

        # 4) 风险预算与对冲（确定性）
        budget_raw = spec_get(self.spec, f"regime.{regime_state}", None)
        if not budget_raw:
            raise KeyError(f"规约里没有 regime.{regime_state} 的风险预算")
        budget = RiskBudget(**budget_raw)
        hedge = hedge_select(regime_state, budget, self.spec)

        latest: Dict[str, Any] = {}
        for op in opinions:
            latest[op.seat_id] = op.model_dump(mode="json")

        votes = [
            {
                "voter_id": op.seat_id,
                "pack": op.pack,
                "judgment": op.direction,
                "direction": op.direction,
                "confidence": op.confidence,
                "buy_low": op.buy_zone.low if op.buy_zone else None,
                "buy_high": op.buy_zone.high if op.buy_zone else None,
                "sell_low": op.sell_zone.low if op.sell_zone else None,
                "sell_high": op.sell_zone.high if op.sell_zone else None,
                "stop_loss": op.stop_loss,
                "rationale": op.score_reason,
                "invalidation": op.invalidation,
            }
            for op in final_opinions
        ]

        return {
            "ticker": ticker,
            "regime_state": regime_state,
            "stage_id": stage_context,
            "direction": direction,
            "confidence": round(confidence, 4),
            "consensus_score": round(consensus_score, 4),
            "rounds_count": len(rounds),
            "buy_zone": buy_zone,
            "sell_zone": sell_zone,
            "stop_loss": stop_loss,
            "research": [r.model_dump(mode="json") for r in research],
            "seat_outputs": latest,
            "opinions": [op.model_dump(mode="json") for op in opinions],
            "votes": votes,
            "synthesis": {
                "rounds": [seat_vote.round_view(r) for r in rounds],
                "final": final_view,
                "convergence": convergence,
                "mechanism": "问卷式德尔菲：独立投票 → 维度统计 → 共识度分级 → 弱则第 2 轮",
            },
            "chanlun_structure": chan,
            "risk_budget": budget.model_dump(mode="json"),
            "hedge_plan": hedge.model_dump(mode="json"),
            "routing": routing,
            "warnings": warnings,
        }

    # 兼容外部/测试调用名
    run_seats = run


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
    stage_context: Optional[int],
    regime_state: str = "DEFENSIVE",
    fundamentals: Optional[Dict[str, Any]] = None,
    price: Optional[float] = None,
    market: str = "cn",
) -> Dict[str, Any]:
    """对外入口：15 研究 + 按 routing 的席位 + 合成 + 风险预算 + 对冲。

    对应 MCP 工具 ``run_delphi_analyze(stock_code, stage_context, regime_state)``。
    """
    engine = DelphiEngine()
    return asyncio.run(
        engine.run(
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
    "FACTS_WHITELIST",
    "STAGE_GUIDANCE",
    "STAGE_METRIC_PRIORITY",
    "synthesize_rounds",
    "run_delphi_analyze",
]
