"""专家问卷式德尔菲投票 · 聚合内核。

机制移植自 ``D:\\delphi_liOU`` 的《德尔菲分析框架》与《统计汇总模板》：

* 每席对统一维度表打 1–5 分并给出独立结论、买卖区间、理由与证伪条件；
* 每维度统计 **中位数 / 均值 / 标准差 / IQR / CV**；
* 共识度：**强 CV<0.15，中 0.15≤CV<0.25，弱 CV≥0.25**（弱则进第 2 轮）；
* 第 2 轮把第 1 轮统计与**匿名**典型意见回注给席位再评；
* 偏离均值 **±2σ** 的极端观点**必须保留**，分歧不抹平；
* 综合共识 = 判断一致性×0.5 + 价格收敛度×0.3 + 轮次稳定度×0.2。

**纪律**：席位互不可见（防锚定），不按"谁更像大师"加权；权重只由状态路由与结构化统计给出。
"""

from __future__ import annotations

import logging
import statistics
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..contracts.schemas import (
    DELPHI_DIMENSIONS,
    DIMENSION_NAMES,
    Direction,
    DimensionStats,
    PackResult,
    RoundStats,
    SeatOpinion,
    VetoRecord,
)

log = logging.getLogger(__name__)

# —— 问卷口径常量（可由规约覆盖）——
CV_STRONG = 0.15          # CV < 0.15 记为「强共识」
CV_MEDIUM = 0.25          # 0.15 ≤ CV < 0.25 记为「中」，≥ 0.25 记为「弱」→ 进第 2 轮
MIN_SEATS_FOR_STATS = 3   # 少于 3 席不给共识度（insufficient）
SIGMA_KEEP = 2.0          # 保留偏离均值 ±2σ 的极端观点

# 综合共识的三维权重（问卷 PDF 的「德尔菲投票过程」表）
W_CONSISTENCY = 0.5
W_PRICE = 0.3
W_STABILITY = 0.2

# 否决规则
MULTI_AVOID_MIN_SEATS = 2
MULTI_AVOID_MIN_CONF = 0.8
CHANLUN_VETO_MIN_CONF = 0.6


# ==========================================
# 基础统计
# ==========================================
def _median(values: Sequence[float]) -> float:
    return float(statistics.median(values)) if values else 0.0


def _stdev(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    return float(statistics.stdev(values))


def _quartiles(values: Sequence[float]) -> Tuple[float, float]:
    """Q1 / Q3（线性插值，样本少时退化为分位排序）。"""
    if not values:
        return 0.0, 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0], ordered[0]
    try:
        import numpy as np  # noqa: PLC0415

        q1 = float(np.percentile(ordered, 25))
        q3 = float(np.percentile(ordered, 75))
        return q1, q3
    except Exception:  # pragma: no cover - numpy 一定在，但兜底不报错
        mid = len(ordered) // 2
        lower = ordered[:mid]
        upper = ordered[-mid:] if len(ordered) % 2 == 0 else ordered[mid + 1 :]
        return (
            float(statistics.median(lower)) if lower else ordered[0],
            float(statistics.median(upper)) if upper else ordered[-1],
        )


def consensus_grade(cv: float, n: int) -> str:
    """共识度分级（问卷口径）。"""
    if n < MIN_SEATS_FOR_STATS:
        return "insufficient"
    if cv < CV_STRONG:
        return "strong"
    if cv < CV_MEDIUM:
        return "medium"
    return "weak"


def dimension_stats(dimension: str, scores: Sequence[float]) -> DimensionStats:
    """单个维度的统计。"""
    values = [float(s) for s in scores]
    n = len(values)
    if n == 0:
        return DimensionStats(
            dimension=dimension,
            n=0,
            median=0.0,
            mean=0.0,
            stdev=0.0,
            iqr=0.0,
            cv=0.0,
            consensus="insufficient",
            scores=[],
        )
    mean = float(statistics.mean(values))
    stdev = _stdev(values)
    q1, q3 = _quartiles(values)
    iqr = q3 - q1
    cv = (stdev / mean) if mean else 0.0
    return DimensionStats(
        dimension=dimension,
        n=n,
        median=_median(values),
        mean=round(mean, 4),
        stdev=round(stdev, 4),
        iqr=round(iqr, 4),
        cv=round(cv, 4),
        consensus=consensus_grade(cv, n),
        scores=values,
    )


def agreement_rate(scores: Sequence[float]) -> float:
    """Median±1 的同意率（问卷口径）。"""
    if not scores:
        return 0.0
    med = _median([float(s) for s in scores])
    hits = sum(1 for s in scores if med - 1 <= float(s) <= med + 1)
    return round(hits / len(scores), 4)


def price_convergence(opinions: Sequence[SeatOpinion]) -> float:
    """买卖区间收敛度：1 − 区间中点的变异系数（无区间时给中性 0.5）。"""
    mids: List[float] = []
    for op in opinions:
        if op.buy_zone is not None:
            mids.append((op.buy_zone.low + op.buy_zone.high) / 2.0)
    if len(mids) < 2:
        return 0.5
    mean = statistics.mean(mids)
    if not mean:
        return 0.5
    cv = _stdev(mids) / abs(mean)
    return round(max(0.0, min(1.0, 1.0 - cv)), 4)


def direction_agreement(opinions: Sequence[SeatOpinion]) -> float:
    """席位方向一致率（同一轮内）。"""
    if not opinions:
        return 0.0
    counts: Dict[str, int] = {}
    for op in opinions:
        counts[op.direction] = counts.get(op.direction, 0) + 1
    return round(max(counts.values()) / len(opinions), 4)


# ==========================================
# 分歧保留（问卷：偏离均值 ±2σ 的极端观点必须保留）
# ==========================================
def collect_conflicts(
    opinions: Sequence[SeatOpinion],
    stats: Sequence[DimensionStats],
) -> List[str]:
    """保留极端观点与方向分歧（不抹平）。

    判据用**箱线图离群规则**（低于 Q1−1.5·IQR 或高于 Q3+1.5·IQR），
    并叠加 ±2σ 规则。
    原因：席位只有 4 席时，纯 ±2σ 在数学上**永远不可能触发**
    （单点离群的最大可能偏离是 (n−1)/√n·σ ≈ 1.5σ），必须用对小样本也成立的规则。
    """
    conflicts: List[str] = []
    for st in stats:
        if st.n < 3:
            continue
        values = sorted(st.scores)
        q1, q3 = _quartiles(values)
        iqr = q3 - q1
        low_fence = q1 - 1.5 * iqr
        high_fence = q3 + 1.5 * iqr
        for op in opinions:
            for dim, score in (op.dimension_scores or {}).items():
                if dim != st.dimension:
                    continue
                value = float(score)
                out_iqr = value < low_fence or value > high_fence
                out_sigma = st.stdev > 0 and abs(value - st.mean) > SIGMA_KEEP * st.stdev
                if out_iqr or out_sigma:
                    label = DIMENSION_NAMES.get(dim, dim)
                    reason = "超出 1.5×IQR 离群区间" if out_iqr else "偏离均值 ±2σ"
                    conflicts.append(
                        f"{label}：有观点给 {int(value)} 分（均值 {st.mean:.2f}，{reason}，予以保留）"
                    )
    if conflicts:
        return conflicts[:12]

    # 没有极端分时，退化为记录方向分歧
    dirs = {op.direction for op in opinions}
    if len(dirs) > 1:
        for op in opinions:
            if op.direction != "watch":
                conflicts.append(
                    f"方向分歧：一位专家给 {op.direction}（{op.dissent or '未说明理由'}），已保留不抹平"
                )
    return conflicts[:12]


# ==========================================
# 攻/防双包合成：包内多数票 + 跨包加权
# ==========================================
PACK_LABELS = {"offensive": "进攻包", "defensive": "防守包", "shared": "共享席"}


def aggregate_pack(
    pack: str,
    members: Sequence[str],
    opinions: Sequence[SeatOpinion],
    seat_weight: Dict[str, float],
    block_weight: float,
    active: bool = True,
) -> PackResult:
    """包内合成：同一包内的席位做**加权多数票**，得到包级方向。

    * 包内票权重 = 席位权重（归一化后的全局权重）；
    * 包级置信度 = 包内席位 confidence 的中位数（不因人数多而虚高）；
    * ``active=False``（包权重为 0）→ 该包**不参与投票**，不发起任何调用；
    * ``active=True`` 但本轮没有有效票 → 方向 watch、置信度 0，
      并在 ``valid_members=0`` 里如实登记（**不可判定**，不伪装成「观察」）。
    """
    member_set = set(members or [])
    inside = [op for op in opinions if op.seat_id in member_set]
    if not active:
        return PackResult(
            pack=pack,  # type: ignore[arg-type]
            weight=0.0,
            direction="watch",
            confidence=0.0,
            members=list(members or []),
            valid_members=0,
            active=False,
        )
    if not inside:
        return PackResult(
            pack=pack,  # type: ignore[arg-type]
            weight=round(float(block_weight), 6),
            direction="watch",
            confidence=0.0,
            members=list(members or []),
            valid_members=0,
            active=True,
        )

    tally = {"long": 0.0, "avoid": 0.0, "watch": 0.0}
    for op in inside:
        weight = float(seat_weight.get(op.seat_id, 0.0))
        if weight <= 0:
            continue
        tally[op.direction] = tally.get(op.direction, 0.0) + weight

    if tally["long"] > tally["avoid"] and tally["long"] > tally["watch"]:
        direction: Direction = "long"
    elif tally["avoid"] > tally["long"] and tally["avoid"] > tally["watch"]:
        direction = "avoid"
    else:
        # long 与 avoid 打平、或都低于 watch —— 少数意见不得升级成结论
        direction = "watch"

    confidence = _median([float(op.confidence) for op in inside])
    return PackResult(
        pack=pack,  # type: ignore[arg-type]
        weight=round(float(block_weight), 6),
        direction=direction,
        confidence=round(confidence, 4),
        members=list(members or []),
        valid_members=len(inside),
        active=True,
    )


def aggregate_packs(
    opinions: Sequence[SeatOpinion],
    seat_pack: Dict[str, str],
    seat_weight: Dict[str, float],
    packs: Optional[Dict[str, Any]] = None,
) -> Tuple[List[PackResult], Direction, float, float]:
    """跨包合成：进攻包 / 防守包 / 共享席三块按各自权重加权投票。

    返回 ``(包级结果列表, 最终方向, 最终置信度, 包间分歧度)``。

    口径：

    * 块的投票强度 = 块权重 × 块置信度（置信度为 0 的块不投票 —— 铁律）；
    * 两块方向冲突且都不是 watch → 分歧度上升，最终置信度按分歧打折
      （**分歧不抹平**：冲突会被记录，不做平均）；
    * 无人投票 → 方向 watch、置信度 0（结论不可判定，不得伪装成「观察」）。
    """
    packs = packs or {}
    results: List[PackResult] = []
    for pack in ("offensive", "defensive", "shared"):
        cfg = packs.get(pack) or {}
        members = list(cfg.get("seats") or [])
        block_weight = sum(
            float(seat_weight.get(sid, 0.0)) for sid in members if sid in seat_weight
        )
        active = bool(cfg.get("active", block_weight > 0))
        results.append(
            aggregate_pack(pack, members, opinions, seat_weight, block_weight, active)
        )

    active_results = [r for r in results if r.active and r.valid_members > 0]
    if not active_results:
        # 有包参与但一票未收到 → 结论不可判定（方向 watch、置信度 0）
        return results, "watch", 0.0, 0.0

    tally = {"long": 0.0, "avoid": 0.0, "watch": 0.0}
    weighted_conf = 0.0
    weight_sum = 0.0
    for res in active_results:
        strength = float(res.weight) * float(res.confidence)
        if strength <= 0:
            continue
        tally[res.direction] = tally.get(res.direction, 0.0) + strength
        weighted_conf += float(res.confidence) * float(res.weight)
        weight_sum += float(res.weight)

    if tally["long"] > tally["avoid"] and tally["long"] > tally["watch"]:
        direction: Direction = "long"
    elif tally["avoid"] > tally["long"] and tally["avoid"] > tally["watch"]:
        direction = "avoid"
    else:
        direction = "watch"

    confidence = (weighted_conf / weight_sum) if weight_sum > 0 else 0.0

    # 包间分歧度：有效块里方向不同的比例
    dirs = {r.direction for r in active_results if r.confidence > 0}
    divergence = 0.0
    if len(dirs) > 1:
        divergence = round(
            1.0 - (max(tally.values()) / sum(tally.values()) if sum(tally.values()) else 0.0), 4
        )
        # 冲突时打折（两包各执一词时不许给出高置信度的结论）
        confidence = round(confidence * max(0.3, 1.0 - divergence), 4)

    return results, direction, round(confidence, 4), divergence


# ==========================================
# 方向与置信度
# ==========================================
def decide_direction(opinions: Sequence[SeatOpinion]) -> Direction:
    """方向多数票（问卷口径的票决；平票取观察）。"""
    if not opinions:
        return "watch"
    counts = {"long": 0, "avoid": 0, "watch": 0}
    for op in opinions:
        counts[op.direction] = counts.get(op.direction, 0) + 1
    if counts["long"] > counts["avoid"] and counts["long"] > counts["watch"]:
        return "long"
    if counts["avoid"] > counts["long"] and counts["avoid"] > counts["watch"]:
        return "avoid"
    if counts["long"] == counts["avoid"] and counts["long"] > 0:
        return "watch"
    return "watch"


def blended_confidence(opinions: Sequence[SeatOpinion], agreement: float) -> float:
    """最终置信度 = 席位置信度中位数 × (0.5 + 0.5 × 一致度)。

    一致度为 1 时不打折；一致度为 0.5 时打七五折；为 0 时对折。
    """
    if not opinions:
        return 0.0
    med = _median([float(op.confidence) for op in opinions])
    factor = 0.5 + 0.5 * max(0.0, min(1.0, agreement))
    return round(max(0.0, min(1.0, med * factor)), 4)


# ==========================================
# 否决
# ==========================================
def check_veto(
    opinions: Sequence[SeatOpinion],
    chanlun_structure_ok: Optional[bool] = None,
) -> Optional[VetoRecord]:
    """否决检查。

    * **缠论结构否决**：确定性缠论计算层判定结构不成立，且缠论席置信度达标
      （``chanlun_structure_ok=False`` 表示结构不成立）；
    * **多席强否决**：≥2 席 avoid 且置信度 > 0.8（沿用改造方案原条款）。
    """
    for op in opinions:
        if (
            chanlun_structure_ok is False
            and op.seat_id == "chanlun"
            and op.confidence >= CHANLUN_VETO_MIN_CONF
        ):
            return VetoRecord(
                rule="chanlun_structure",
                seat_ids=["chanlun"],
                reason=op.dissent or op.invalidation or "缠论结构不成立",
                round=op.round,
                forced_direction="watch",
            )
    strong = [
        op
        for op in opinions
        if op.direction == "avoid" and op.confidence > MULTI_AVOID_MIN_CONF
    ]
    if len(strong) >= MULTI_AVOID_MIN_SEATS:
        return VetoRecord(
            rule="multi_seat_avoid",
            seat_ids=[op.seat_id for op in strong],
            reason="；".join(op.dissent or op.invalidation for op in strong)[:300],
            round=strong[0].round,
            forced_direction="watch",
        )
    return None


# ==========================================
# 一轮汇总
# ==========================================
def summarize_round(
    round_no: int,
    opinions: Sequence[SeatOpinion],
    previous: Optional[RoundStats] = None,
    chanlun_structure_ok: Optional[bool] = None,
    seat_pack: Optional[Dict[str, str]] = None,
    seat_weight: Optional[Dict[str, float]] = None,
    packs: Optional[Dict[str, Any]] = None,
) -> RoundStats:
    """把一轮的席位意见汇总成统计与合成结果。

    给了 ``seat_pack`` / ``seat_weight`` / ``packs`` 时走**攻/防双包合成**
    （包内多数票 → 跨包加权）；否则退回单层多数票（兼容旧调用）。
    """
    stats: List[DimensionStats] = []
    for dim in DELPHI_DIMENSIONS:
        scores = [
            float(op.dimension_scores[dim])
            for op in opinions
            if dim in (op.dimension_scores or {})
        ]
        stats.append(dimension_stats(dim, scores))

    all_scores = [s for st in stats for s in st.scores]
    agreement = agreement_rate(all_scores)
    convergence = price_convergence(opinions)
    direction_agreement_rate = direction_agreement(opinions)

    # 轮次稳定度：有两轮时用「方向未变的席位占比」；第 1 轮用「同轮方向一致率」作代理
    stability: Optional[float] = None
    if previous is not None and previous.seat_directions:
        prev = previous.seat_directions
        same = sum(
            1
            for op in opinions
            if prev.get(op.seat_id) and prev[op.seat_id] == op.direction
        )
        stability = round(same / len(opinions), 4) if opinions else None
    stability_value = stability if stability is not None else direction_agreement_rate

    consensus = round(
        W_CONSISTENCY * agreement
        + W_PRICE * convergence
        + W_STABILITY * stability_value,
        4,
    )
    conflicts = collect_conflicts(opinions, stats)

    pack_results: List[PackResult] = []
    pack_divergence = 0.0
    if seat_pack and seat_weight:
        pack_results, direction, confidence, pack_divergence = aggregate_packs(
            opinions, seat_pack, seat_weight, packs
        )
        for res in pack_results:
            if not res.active:
                continue
            label = PACK_LABELS.get(res.pack, res.pack)
            if res.direction == "watch" and res.confidence <= 0:
                conflicts.append(f"{label}：包内无有效结论（票全部无效或置信度为 0），该包不投票")
            elif res.direction != "watch":
                other = [
                    r
                    for r in pack_results
                    if r.active and r.direction not in ("watch", res.direction)
                ]
                if other:
                    names = "、".join(PACK_LABELS.get(r.pack, r.pack) for r in other)
                    conflicts.append(
                        f"{label}给 {res.direction}（置信 {res.confidence:.2f}），"
                        f"与 {names} 方向不一致，已保留分歧并下调最终置信度"
                    )
    else:
        direction = decide_direction(opinions)
        confidence = blended_confidence(opinions, agreement)

    veto = check_veto(opinions, chanlun_structure_ok)
    if veto is not None:
        direction = veto.forced_direction

    return RoundStats(
        round=round_no,
        dimensions=stats,
        agreement=agreement,
        price_convergence=convergence,
        stability=stability,
        consensus_score=consensus,
        direction=direction,
        confidence=confidence,
        valid_opinions=len(opinions),
        veto=veto,
        conflicts=conflicts[:12],
        seat_directions={op.seat_id: op.direction for op in opinions},
        pack_results=pack_results,
        pack_divergence=pack_divergence,
    )


def needs_second_round(round_stats: RoundStats) -> bool:
    """是否需要第 2 轮：任一维度共识度为「弱」或「不足」→ 需要再评。"""
    for st in round_stats.dimensions:
        if st.consensus in ("weak", "insufficient") and st.n > 0:
            return True
    return False


# ==========================================
# 第 2 轮反馈材料（匿名）
# ==========================================
def build_feedback(
    round_stats: RoundStats,
    opinions: Sequence[SeatOpinion],
) -> str:
    """生成第 2 轮的回注材料（问卷口径：统计结果 + 匿名典型意见）。

    刻意**不透露**是哪一位专家的意见（问卷纪律：全程匿名，避免权威主导）。
    """
    lines: List[str] = ["【上一轮统计结果（匿名汇总）】"]
    for st in round_stats.dimensions:
        name = DIMENSION_NAMES.get(st.dimension, st.dimension)
        lines.append(
            f"- {name}：N={st.n}，中位数 {st.median:.1f}，均值 {st.mean:.2f}，"
            f"标准差 {st.stdev:.2f}，IQR {st.iqr:.2f}，CV {st.cv:.2f}（共识度 {st.consensus}）"
        )
    lines.append(
        f"- 一致率（Median±1）{round_stats.agreement:.0%}；"
        f"价格收敛度 {round_stats.price_convergence:.2f}；"
        f"综合共识 {round_stats.consensus_score:.2f}"
    )
    if round_stats.pack_results:
        lines.append("")
        lines.append("【上一轮的分包汇总（匿名）】")
        for res in round_stats.pack_results:
            label = PACK_LABELS.get(res.pack, res.pack)
            if not res.active:
                lines.append(f"- {label}：本轮不参与（权重为 0）")
                continue
            lines.append(
                f"- {label}：方向 {res.direction}，置信度 {res.confidence:.2f}，"
                f"块权重 {res.weight:.2f}，有效席位 {res.valid_members}"
            )
        lines.append(
            f"- 包间分歧度 {round_stats.pack_divergence:.2f}"
            "（分歧会被保留并下调最终置信度，不会被抹平）"
        )
    if round_stats.conflicts:
        lines.append("")
        lines.append("【上一轮的主要分歧（匿名典型意见）】")
        for item in round_stats.conflicts:
            lines.append(f"- {item}")
    lines.append("")
    lines.append("请据此重新独立判断：若你同意，理由写清依据；若你不同意，请直接说明分歧点，不要向均值靠拢。")
    return "\n".join(lines)


# ==========================================
# 汇总输出（给前端用）
# ==========================================
def round_view(stats: RoundStats) -> Dict[str, Any]:
    """把一轮统计转成前端要的扁平结构。"""
    return {
        "round": stats.round,
        "valid_opinions": stats.valid_opinions,
        "agreement": stats.agreement,
        "price_convergence": stats.price_convergence,
        "stability": stats.stability,
        "consensus_score": stats.consensus_score,
        "direction": stats.direction,
        "confidence": stats.confidence,
        "consensus_grade": _overall_grade(stats),
        "veto": stats.veto.model_dump(mode="json") if stats.veto else None,
        "conflicts": list(stats.conflicts),
        "seat_directions": dict(stats.seat_directions),
        "pack_divergence": stats.pack_divergence,
        "pack_results": [
            {
                "pack": res.pack,
                "label": PACK_LABELS.get(res.pack, res.pack),
                "weight": res.weight,
                "direction": res.direction,
                "confidence": res.confidence,
                "members": list(res.members),
                "valid_members": res.valid_members,
                "active": res.active,
            }
            for res in stats.pack_results
        ],
        "dimensions": [
            {
                "dimension": st.dimension,
                "name": DIMENSION_NAMES.get(st.dimension, st.dimension),
                "n": st.n,
                "median": st.median,
                "mean": st.mean,
                "stdev": st.stdev,
                "iqr": st.iqr,
                "cv": st.cv,
                "consensus": st.consensus,
                "scores": st.scores,
            }
            for st in stats.dimensions
        ],
    }


def _overall_grade(stats: RoundStats) -> str:
    """整体共识度：取各维度里最弱的一档（问卷精神：弱的一票决定要不要再评）。"""
    grades = [st.consensus for st in stats.dimensions if st.n > 0]
    if not grades:
        return "insufficient"
    order = ["strong", "medium", "weak", "insufficient"]
    worst = min(grades, key=lambda g: order.index(g))
    return worst


__all__ = [
    "CV_STRONG",
    "CV_MEDIUM",
    "SIGMA_KEEP",
    "W_CONSISTENCY",
    "W_PRICE",
    "W_STABILITY",
    "dimension_stats",
    "consensus_grade",
    "agreement_rate",
    "price_convergence",
    "direction_agreement",
    "collect_conflicts",
    "aggregate_pack",
    "aggregate_packs",
    "PACK_LABELS",
    "decide_direction",
    "blended_confidence",
    "check_veto",
    "summarize_round",
    "needs_second_round",
    "build_feedback",
    "round_view",
]
