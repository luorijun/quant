"""MODULE 3: 产业阶段分类器（规则引擎）。

规约 core_pipeline.step_1_stage_classifier:
    stage_1_scarcity:   "capex/rev > 20% OR backlog > 12_months OR industry IN ['semiconductor','power','datacenter']"
    stage_2_trust:      "subscription_rev_growth > 20% AND mentions 'Agent' AND FCF < 0"
    stage_3_convergence:"rev_growth > headcount_growth AND outcome_based_rev > 0"

判定顺序按规约书写顺序（1 -> 2 -> 3），命中即停；输出里记录所有命中子条件便于复核。

—— 口径消歧（与 config/agent_spec.yaml 的 stage_rule_disambiguation 同源）——
A 股没有「订阅收入」「在手订单」「员工人数」「结局式收入」的直接公开口径，
旧实现这些字段恒为缺失 → 阶段判定永远兜底 Stage3、置信度 0.2，等于规则引擎是死的。
现在的做法是**主口径优先、无则用显式代理**，代理一律在 inputs_degraded 里标出：

    规约字段              主口径（实测）                      代理口径（approximate）
    capex                现金流量表「购建固定资产…支付的现金」  —
    revenue              财务摘要「营业总收入」                —
    rev_growth           财务摘要「营业总收入增长率」          —
    backlog_months       —                                   合同负债 / 营业总收入 × 12
    subscription_rev_growth —                                 合同负债同比
    headcount_growth     —                                   「支付给职工…的现金」同比
    outcome_based_rev    —                                   净利润>0 且 经营现金流>0 且 现金兑现度≥1
    mentions 'Agent'     —                                   行业/名称含新叙事赛道关键词

判定不因此放松：拿不到证据的子条件照旧不成立，绝不臆断。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from ..schemas import StageId

log = logging.getLogger(__name__)

# Stage1 稀缺赛道关键词（规约里的 'semiconductor','power','datacenter' 的中文等价集合）
SCARCITY_KEYWORDS = (
    "半导体",
    "芯片",
    "集成电路",
    "晶圆",
    "面板",
    # 「电力、热力」用证监会门类全称：只写「电力」会把申万「电力设备」
    # （电气机械，家电/锂电设备等）误判成稀缺赛道
    "电力、热力",
    "电网",
    "输变电",
    "核电",
    "水电",
    "数据中心",
    "IDC",
    "光模块",
    "光通信",
    "存储",
    "封测",
    "锂电",
    "光伏",
    "风电",
    "稀土",
    "有色",
    "钨",
    "钼",
    "铜",
    "铝",
    "锌",
    "铅",
    "镍",
    "钴",
    "钢铁",
    "黑色金属",
    "焦炭",
    "油气",
    "油服",
    "煤炭",
    "石油",
    "天然气",
    "航运",
    "港口",
    "重型",
    "工程机械",
)

# Stage2 新叙事关键词（对应规约的 "mentions 'Agent'"：A 股没有英文叙事字段）
NARRATIVE_KEYWORDS = (
    "软件",
    "互联网",
    "计算机",
    "信息技术",
    "人工智能",
    "智能",
    "云计算",
    "大数据",
    "游戏",
    "传媒",
    "数字",
    "信息传输",
    "科技",
    "生物医药",
    "创新药",
    "半导体",
)

# 规约里 industry IN [...] 的中文等价集合（行业用「包含」匹配，不做全等）
SCARCITY_INDUSTRIES = {
    "半导体",
    "semiconductor",
    "半导体设备",
    "电力",
    "power",
    "电力设备",
    "数据中心",
    "data center",
    "IDC",
}

# Stage1 / Stage2 阈值
CAPEX_INTENSITY_THRESHOLD = 0.20
BACKLOG_MONTHS_THRESHOLD = 12.0
SUBSCRIPTION_GROWTH_THRESHOLD = 0.20
# Stage3 的兑现门槛（outcome_based_rev 的代理判定用）
CASH_CONVERSION_THRESHOLD = 1.0


def _f(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:  # NaN
        return None
    return out


def _first(*values: Optional[float]) -> Optional[float]:
    for v in values:
        if v is not None:
            return v
    return None


def _has_keyword(text: str, keywords) -> Optional[str]:
    if not text:
        return None
    low = str(text).lower()
    for kw in keywords:
        if kw.lower() in low:
            return kw
    return None


def classify_stage(
    fundamentals: Optional[Dict[str, Any]] = None,
    notes_text: str = "",
    industry: Optional[str] = None,
) -> Dict[str, Any]:
    """返回 {stage_id, confidence, matched_rules, evidence, inputs_available, inputs_degraded}。

    fundamentals 建议字段：
        capex, capex_intensity, revenue, backlog_months, subscription_rev_growth,
        prepaid_growth, fcf, rev_growth, headcount_growth, labor_cost_growth,
        outcome_based_rev, cash_conversion, net_profit, ocf, industry, sw_l1
    notes_text 用于判定是否提及 'Agent'（订阅收入 + Agent 叙事）。
    """
    fundamentals = fundamentals or {}
    ind = industry or fundamentals.get("industry") or ""
    sw_l1 = fundamentals.get("sw_l1") or ""
    name = fundamentals.get("name") or ""

    # ---------- 字段解析：主口径优先，代理兜底 ----------
    capex = _f(fundamentals.get("capex"))
    revenue = _f(fundamentals.get("revenue"))
    capex_intensity = _f(fundamentals.get("capex_intensity"))
    if capex_intensity is None and capex is not None and revenue:
        capex_intensity = capex / revenue

    backlog_months = _f(fundamentals.get("backlog_months"))

    sub_growth = _f(fundamentals.get("subscription_rev_growth"))
    sub_growth_degraded = False
    if sub_growth is None:
        sub_growth = _f(fundamentals.get("prepaid_growth"))
        sub_growth_degraded = sub_growth is not None

    fcf = _f(fundamentals.get("fcf"))
    rev_growth = _f(fundamentals.get("rev_growth"))

    headcount_growth = _f(fundamentals.get("headcount_growth"))
    # 人员增速：优先公开直取（披露的员工人数）；取不到才用人工成本同比兜底，
    # source 以 proxy: 开头即表示这条是替代口径，UI 要标出来。
    headcount_source = str(fundamentals.get("headcount_source") or "")
    headcount_degraded = headcount_source.startswith("proxy:")
    if headcount_growth is None:
        headcount_growth = _f(fundamentals.get("labor_cost_growth"))
        headcount_degraded = headcount_growth is not None

    outcome_rev = _f(fundamentals.get("outcome_based_rev"))
    cash_conversion = _f(fundamentals.get("cash_conversion"))
    net_profit = _f(fundamentals.get("net_profit"))
    ocf = _f(fundamentals.get("ocf"))

    # 兑现判定：主口径「结局式收入 > 0」；无该口径时用「利润为正 + 经营现金流为正」
    outcome_degraded = False
    if outcome_rev is not None:
        realised = outcome_rev > 0
    else:
        outcome_degraded = True
        realised = bool(net_profit is not None and net_profit > 0 and ocf is not None and ocf > 0)

    # 「提及 Agent」：主口径是材料文本里有 agent/AI；A 股没有该字段，
    # 退到「新叙事赛道关键词」（行业 + 名称）。
    narrative_degraded = False
    mentions_agent = _has_keyword(notes_text, ("agent", "ai ", "llm", "大模型"))
    if not mentions_agent:
        narrative_degraded = True
        mentions_agent = _has_keyword(
            " ".join([str(ind), str(sw_l1), str(name)]), NARRATIVE_KEYWORDS
        )

    industry_text = " ".join([str(ind), str(sw_l1)])
    scarcity_kw = _has_keyword(industry_text, SCARCITY_KEYWORDS)

    matched: Dict[int, List[str]] = {1: [], 2: [], 3: []}
    checked: List[str] = []

    # ---------- Stage 1: 稀缺性 ----------
    if capex_intensity is not None:
        if capex_intensity > CAPEX_INTENSITY_THRESHOLD:
            matched[1].append(f"capex/rev={capex_intensity:.1%} > 20%")
        else:
            checked.append(f"capex/rev={capex_intensity:.1%} ≤ 20%（未命中）")
    else:
        checked.append("capex/rev 不可得（未命中）")
    if backlog_months is not None:
        if backlog_months > BACKLOG_MONTHS_THRESHOLD:
            matched[1].append(f"在手订单覆盖 {backlog_months:.1f} 个月 > 12")
        else:
            checked.append(f"在手订单覆盖 {backlog_months:.1f} 个月 ≤ 12（未命中，代理口径）")
    else:
        checked.append("在手订单覆盖不可得（未命中）")
    if scarcity_kw:
        matched[1].append(f"行业属于稀缺赛道: 命中「{scarcity_kw}」")

    # ---------- Stage 2: 信任期 ----------
    if sub_growth is not None:
        if sub_growth > SUBSCRIPTION_GROWTH_THRESHOLD:
            tag = "（代理口径）" if sub_growth_degraded else ""
            matched[2].append(f"订阅/预收收入增速 {sub_growth:.1%} > 20%{tag}")
        else:
            checked.append(f"订阅/预收收入增速 {sub_growth:.1%} ≤ 20%（未命中）")
    else:
        checked.append("订阅收入增速不可得（未命中）")
    if mentions_agent:
        tag = "（代理口径）" if narrative_degraded else ""
        matched[2].append(f"材料中提及 Agent/新叙事叙事{tag}")
    else:
        checked.append("材料未提及 Agent/新叙事（未命中）")
    if fcf is not None:
        if fcf < 0:
            matched[2].append(f"自由现金流为负 ({fcf:.0f})")
        else:
            checked.append(f"自由现金流为正 {fcf:.0f}（未命中）")
    else:
        checked.append("自由现金流不可得（未命中）")

    # ---------- Stage 3: 收敛期 ----------
    headcount_label = "人员/人工成本增速" if headcount_degraded else "人员增速"
    if rev_growth is not None and headcount_growth is not None:
        if rev_growth > headcount_growth:
            tag = "（代理口径）" if headcount_degraded else ""
            matched[3].append(
                f"营收增速 {rev_growth:.1%} > {headcount_label} {headcount_growth:.1%}{tag}"
            )
        else:
            checked.append(
                f"营收增速 {rev_growth:.1%} ≤ {headcount_label} {headcount_growth:.1%}（未命中）"
            )
    else:
        checked.append("营收增速或人员增速不可得（未命中）")
    if outcome_rev is not None:
        if outcome_rev > 0:
            matched[3].append("结局式收入 > 0")
        else:
            checked.append("结局式收入 = 0（未命中）")
    else:
        if realised:
            matched[3].append(
                f"兑现证据成立：净利润>0 且 经营现金流净额>0"
                + (f"（兑现度 {cash_conversion:.2f}）" if cash_conversion is not None else "")
                + "（代理口径）"
            )
        else:
            checked.append("兑现证据不成立（净利润或经营现金流未为正，代理口径）")

    def _all_hit(stage: int) -> bool:
        if stage == 1:
            return len(matched[1]) > 0
        if stage == 2:
            return len(matched[2]) == 3
        return len(matched[3]) == 2

    result: Dict[str, Any]
    if _all_hit(1):
        confidence = 0.6 if len(matched[1]) >= 2 else 0.45
        result = {"stage_id": int(StageId.SCARCITY), "confidence": confidence}
    elif _all_hit(2):
        result = {"stage_id": int(StageId.TRUST), "confidence": 0.75}
    elif _all_hit(3):
        result = {"stage_id": int(StageId.CONVERGENCE), "confidence": 0.7}
    else:
        # 未命中任何规则：显式标记「未归类」，不硬猜或兜底为 Stage 3
        log.info("阶段规则未完全命中，标记为未归类（stage_id=None, confidence=0.0）")
        result = {"stage_id": None, "confidence": 0.0}

    result["matched_rules"] = {str(k): v for k, v in matched.items() if v}
    result["evidence"] = [item for v in matched.values() for item in v]
    result["checked_conditions"] = checked
    result["inputs_available"] = {
        "capex": capex is not None,
        "revenue": revenue is not None,
        "backlog_months": backlog_months is not None,
        "subscription_rev_growth": sub_growth is not None,
        "fcf": fcf is not None,
        "rev_growth": rev_growth is not None,
        "headcount_growth": headcount_growth is not None,
        # outcome_based_rev 没有直接口径，但「净利润 + 经营现金流」这条代理证据可判定，
        # 因此芯片按「可用（代理）」算，不再显示为纯缺失。
        "outcome_based_rev": outcome_rev is not None
        or (net_profit is not None and ocf is not None),
    }
    result["inputs_degraded"] = {
        "backlog_months": backlog_months is not None,
        "subscription_rev_growth": sub_growth_degraded,
        "headcount_growth": headcount_degraded,
        "outcome_based_rev": outcome_degraded,
        "narrative_agent": narrative_degraded,
    }
    return result


__all__ = ["classify_stage", "SCARCITY_INDUSTRIES", "SCARCITY_KEYWORDS", "NARRATIVE_KEYWORDS"]
