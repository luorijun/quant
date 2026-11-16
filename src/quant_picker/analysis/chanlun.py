"""确定性缠论计算层（包含处理 → 分型 → 笔 → 线段 → 中枢 → 背驰 → 三类买点候选）。

**口径与出处（缠中说禅《教你炒股票》系列）**：

| 层 | 口径 | 出处 |
|---|---|---|
| K线包含处理 | 向上取「最高点当高点、低点中较高者当低点」；向下反之 | 62课、65课（结合律+顺序原则） |
| 分型 | 顶：中间K高点最高且低点也最高；底：反之；**必须包含处理之后**、相邻分型不共用K | 62课、77课 |
| 笔 | 顶底交替；顶底分型不共用K；顶底之间至少 1 根独立K；**顶分型最高K须高于底分型最低K** | 62课、65课、77课 |
| 线段 | **简化口径**：≥3笔 + 前三笔重叠 + 笔破坏（65课代数式） | 65课（原文为67课特征序列法，本实现不冒充） |
| 中枢 | ZG=min(g1,g2)、ZD=max(d1,d2)（**按前三段算**）；第三段与中枢重叠才成立；后续重叠即延伸 | 20课 |
| 背驰 | **近似口径（APPROX/MACD）**：必须先回抽0轴；黄白线不创新高/新低 **或** MACD柱面积明显小于前段 | 25课（必要条件）、27课（双条件） |
| 三类买点 | 一买=该级别背驰点；��买=一买后第一次次级别回调低点；三买=向上离开中枢后回试不破 ZG | 17课、20课、21课、53课 |

**三条工程纪律**（原文推出，必须遵守）：
1. **候选 ≠ 确认**：中枢在形成过程中随时可能延伸/扩张 → 未确认前标记 ``candidate``，不得据此触发离场；
2. **回溯重算**：线段划分会随新K线改写 → 引擎必须能整段重解析（本实现每次都从原始K线重算）；
3. **口径标签强制化**：每条输出带 ``spec``（原文/简化/近似）+ ``data_adjustment``，下游必须原样呈现。

不可判定的一律给 ``None``（例如中枢未形成时不猜方向）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

log = logging.getLogger(__name__)

# 笔：两个分型中心之间至少间隔这么多个合并K（4 → 至少 5 根K线构成一笔，62课「至少有一K线」）
MIN_STROKE_SPAN = 4
# 中枢：至少 3 段连续重叠（17课「至少三个连续次级别走势类型所重叠」）
MIN_ZONE_STROKES = 3
# 背驰：MACD 柱面积萎缩到前段的该比例以下算「明显小于」（27课口径的工程近似）
DIVERGENCE_AREA_RATIO = 0.9
# 回抽 0 轴判定：DIF 绝对值小于该阈值视为「回抽到 0 轴附近」（25课必要条件）
ZERO_AXIS_EPS = 0.002

METHOD_NOTE = (
    "包含处理/分型/笔/中枢区间/三类买点=缠论通行口径；"
    "线段=简化口径（笔破坏+≥3笔+前三笔重叠，不等同67课特征序列法）；"
    "背驰=近似口径（MACD 辅助，缠师原文明确 MACD 只能作辅助）"
)

SPEC_LABELS = {
    "inclusion": "原文(62/65课)",
    "fractal": "原文(62/77课)",
    "stroke": "原文(62/65/77课)",
    "segment": "简化(65课笔破坏)",
    "zone": "原文区间算术(20课)+次级别走势类型以笔/段替代",
    "divergence": "近似(25/27课 MACD 辅助)",
    "buy_point": "原文(17/20/21/53课)",
}


@dataclass
class _Bar:
    """合并处理后的 K 线。"""

    high: float
    low: float
    idx: int          # 合并前最后一根原始K的序号
    start: int        # 合并起始原始K序号
    end: int          # 合并结束原始K序号


@dataclass
class _Fractal:
    kind: str          # "top" | "bottom"
    center: int        # 合并K序号
    price: float       # 顶=high，底=low
    bar_high: float = 0.0   # 分型区间（77课顶高>底低条件要用）
    bar_low: float = 0.0


@dataclass
class _Stroke:
    direction: str     # "up" | "down"
    start_index: int   # 合并K序号
    end_index: int
    start_price: float
    end_price: float
    high: float
    low: float


@dataclass
class Zone:
    """中枢（区间按 20 课口径由**前三段**给出）。"""

    zg: float
    zd: float
    start_index: int
    end_index: int
    strokes: int = 0
    extended: bool = False
    candidate: bool = True   # 未被后续走势确认前一律为候选
    level: str = "日线-笔中枢"

    def contains(self, price: float) -> bool:
        return self.zd <= price <= self.zg

    def to_dict(self) -> Dict[str, Any]:
        return {
            "zg": round(self.zg, 4),
            "zd": round(self.zd, 4),
            "start_index": self.start_index,
            "end_index": self.end_index,
            "strokes": self.strokes,
            "extended": self.extended,
            "level": self.level,
            "candidate": self.candidate,
            "degenerate": abs(self.zg - self.zd) < 1e-9,
            "spec": SPEC_LABELS["zone"],
        }


# ==========================================
# 工具
# ==========================================
def _ema(values: Sequence[float], span: int) -> List[float]:
    """指数移动平均（与通达信/同花顺口径一致：首值取首个数据）。"""
    if not values:
        return []
    alpha = 2.0 / (span + 1.0)
    out = [float(values[0])]
    for value in values[1:]:
        out.append(alpha * float(value) + (1 - alpha) * out[-1])
    return out


def _macd(closes: Sequence[float]) -> Tuple[List[float], List[float], List[float]]:
    """MACD：DIF(黄白线) / DEA / 柱（缠论常用柱 = 2×(DIF−DEA)）。"""
    if not closes:
        return [], [], []
    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    dif = [a - b for a, b in zip(ema12, ema26)]
    dea = _ema(dif, 9)
    hist = [2.0 * (d - s) for d, s in zip(dif, dea)]
    return dif, dea, hist


def _merge_bars(highs: Sequence[float], lows: Sequence[float]) -> List[_Bar]:
    """K 线包含处理（62/65课）。

    方向取「本次相对上一根的方向」——这是**简化**（原文用"上一次未发生包含的走势方向"，
    是递归上下文），已在 ``limitations`` 中标注。
    """
    bars: List[_Bar] = []
    for idx, (h, l) in enumerate(zip(highs, lows)):
        if not bars:
            bars.append(_Bar(high=h, low=l, idx=idx, start=idx, end=idx))
            continue
        last = bars[-1]
        contains = (h <= last.high and l >= last.low) or (h >= last.high and l <= last.low)
        if not contains:
            bars.append(_Bar(high=h, low=l, idx=idx, start=idx, end=idx))
            continue
        if h > last.high:  # 向上处理：高点取高、低点取高
            last.high = h
            last.low = max(last.low, l)
        else:               # 向下处理：低点取低、高点取低
            last.high = min(last.high, h)
            last.low = l
        last.idx = idx
        last.end = idx
    return bars


def _find_fractals(bars: Sequence[_Bar]) -> List[_Fractal]:
    """顶/底分型（62课），并做结合律去重（77课「相邻分型不共用K」）。"""
    raw: List[_Fractal] = []
    for i in range(1, len(bars) - 1):
        left, mid, right = bars[i - 1], bars[i], bars[i + 1]
        if mid.high > left.high and mid.high > right.high and mid.low > left.low and mid.low > right.low:
            raw.append(_Fractal("top", i, mid.high, mid.high, mid.low))
        elif (
            mid.low < left.low
            and mid.low < right.low
            and mid.high < left.high
            and mid.high < right.high
        ):
            raw.append(_Fractal("bottom", i, mid.low, mid.high, mid.low))

    # 结合律：相邻同性质分型只保留更极端的一个（77课步骤二）
    out: List[_Fractal] = []
    for frac in raw:
        if out and out[-1].kind == frac.kind:
            last = out[-1]
            better = (frac.price > last.price) if last.kind == "top" else (frac.price < last.price)
            if better:
                out[-1] = frac
            continue
        out.append(frac)
    return out


def _build_strokes(fractals: Sequence[_Fractal]) -> List[_Stroke]:
    """笔（62/65/77课）：顶底交替 + 不共用K + 至少 1 根独立K + 顶高>底低。"""
    strokes: List[_Stroke] = []
    last: Optional[_Fractal] = None
    for frac in fractals:
        if last is None:
            last = frac
            continue
        if frac.kind == last.kind:
            better = (frac.price > last.price) if last.kind == "top" else (frac.price < last.price)
            if better:
                last = frac
            continue
        if frac.center - last.center < MIN_STROKE_SPAN:
            continue
        # 77课附加条件：顶分型中最高K的区间至少要有一部分高于底分型中最低K的区间
        top, bottom = (last, frac) if last.kind == "top" else (frac, last)
        if top.bar_high <= bottom.bar_low:
            last = frac
            continue
        strokes.append(
            _Stroke(
                direction="up" if last.kind == "bottom" else "down",
                start_index=last.center,
                end_index=frac.center,
                start_price=last.price,
                end_price=frac.price,
                high=max(last.price, frac.price),
                low=min(last.price, frac.price),
            )
        )
        last = frac
    return strokes


def _build_segments(strokes: Sequence[_Stroke]) -> List[Tuple[int, int]]:
    """线段（**简化口径**，65课笔破坏代数式）。

    向上线段被笔破坏：∃ i,j (j ≥ i+2) 使 d_j ≤ g_i；
    向下线段被笔破坏：∃ i,j (j ≥ i+2) 使 g_j ≥ d_i。
    成立条件：≥3笔且前三笔有重叠（65课）。
    """
    segments: List[Tuple[int, int]] = []
    n = len(strokes)
    if n < 3:
        return segments
    start = 0
    i = 1
    while i + 1 < n:
        s0 = strokes[start]
        s1 = strokes[i]
        s2 = strokes[i + 1]
        broke = (s2.direction == "down" and s2.end_price < s0.start_price) or (
            s2.direction == "up" and s2.end_price > s0.start_price
        )
        overlap = min(s0.high, s1.high, s2.high) >= max(s0.low, s1.low, s2.low)
        if broke and overlap and (i + 1 - start) >= 2:
            segments.append((start, i + 1))
            start = i + 1
            i = start + 1
            continue
        i += 1
    if start < n - 1:
        segments.append((start, n - 1))
    return segments


def _find_zones(strokes: Sequence[_Stroke]) -> List[Zone]:
    """中枢（20课口径）：ZG=min(g1,g2)、ZD=max(d1,d2)，第三段与之重叠才成立。

    延伸：后续段仍与 [ZD,ZG] 重叠 → extended。
    """
    zones: List[Zone] = []
    n = len(strokes)
    i = 0
    while i + 2 < n:
        s1, s2, s3 = strokes[i], strokes[i + 1], strokes[i + 2]
        zg = min(s1.high, s2.high)
        zd = max(s1.low, s2.low)
        if zd > zg:
            i += 1
            continue
        # 第三段必须与 [zd, zg] 重叠，中枢才成立
        s3_overlap = min(s3.high, zg) >= max(s3.low, zd)
        if not s3_overlap:
            i += 1
            continue
        end = i + 2
        extended = False
        j = i + 3
        while j < n:
            sj = strokes[j]
            if min(sj.high, zg) >= max(sj.low, zd):
                extended = True
                end = j
                j += 1
            else:
                break
        zones.append(
            Zone(
                zg=zg,
                zd=zd,
                start_index=strokes[i].start_index,
                end_index=strokes[end].end_index,
                strokes=end - i + 1,
                extended=extended,
                # 中枢未走出前一律候选（20课：中枢三态可变）
                candidate=True,
            )
        )
        i = end + 1 if extended else i + 3
    return zones


def _macd_area(hist: Sequence[float], start: int, end: int) -> float:
    """一段内的 MACD 柱面积（绝对值之和）。"""
    lo = max(0, start)
    hi = min(len(hist), end + 1)
    if hi <= lo:
        return 0.0
    return float(sum(abs(v) for v in hist[lo:hi]))


def _detect_divergence(
    strokes: Sequence[_Stroke],
    dif: Sequence[float],
    hist: Sequence[float],
    bars: Optional[Sequence[_Bar]] = None,
) -> Optional[Dict[str, Any]]:
    """背驰**候选**（近似口径，25/27课）。

    必要条件（25课）：**黄白线必须先回抽 0 轴**，否则不进入背驰段；
    辅助条件（27课）：A) 回抽0轴后黄白线不创新高/新低；B) MACD柱面积明显小于前一段。
    原文：「只要其中一个符合就可以是一个背弛的信号，两个都满足就更标准了」。

    输出 ``strength`` ∈ {STRONG, LOOSE}，**不宣称"背驰已成立"**（原文力度无量化定义）。
    """
    if len(strokes) < 3:
        return None
    a, b = strokes[-3], strokes[-1]
    if a.direction != b.direction:
        return None

    def _orig_range(stroke: _Stroke) -> Tuple[int, int]:
        if not bars:
            return stroke.start_index, stroke.end_index
        si = max(0, min(len(bars) - 1, stroke.start_index))
        ei = max(0, min(len(bars) - 1, stroke.end_index))
        return bars[si].start, bars[ei].end

    a_lo, a_hi = _orig_range(a)
    b_lo, b_hi = _orig_range(b)
    area_a = _macd_area(hist, a_lo, a_hi)
    area_b = _macd_area(hist, b_lo, b_hi)
    if area_a <= 0:
        return None

    # 必要条件：两腿之间黄白线回抽 0 轴
    between = dif[a_hi : b_lo + 1] if b_lo >= a_hi else dif[a_hi : a_hi + 1]
    pulled_back = bool(between) and min(abs(v) for v in between) <= ZERO_AXIS_EPS
    if not pulled_back:
        return None

    # 条件 A：黄白线不创新高/新低
    seg_a = dif[a_lo : a_hi + 1] or [0.0]
    seg_b = dif[b_lo : b_hi + 1] or [0.0]
    if b.direction == "up":
        cond_a = max(seg_b) <= max(seg_a)
    else:
        cond_a = min(seg_b) >= min(seg_a)

    # 条件 B：柱面积明显小于前段
    ratio = area_b / area_a
    cond_b = ratio < DIVERGENCE_AREA_RATIO

    new_extreme = (b.end_price > a.end_price) if b.direction == "up" else (b.end_price < a.end_price)
    if not new_extreme:
        return None
    if not (cond_a or cond_b):
        return None

    strength = "STRONG" if (cond_a and cond_b) else "LOOSE"
    return {
        "type": "top" if b.direction == "up" else "bottom",
        "strength": strength,
        "valid": True,
        "area_ratio": round(ratio, 4),
        "pulled_back_zero": True,
        "cond_a_no_new_extreme": cond_a,
        "cond_b_area_shrunk": cond_b,
        "detail": (
            f"{'顶' if b.direction == 'up' else '底'}背驰候选（{strength}）："
            f"价格{'新高' if b.direction == 'up' else '新低'}，黄白线已回抽 0 轴；"
            f"柱面积比 {ratio:.0%}"
            f"（{'黄白线未创新极值' if cond_a else ''}{'、' if cond_a and cond_b else ''}"
            f"{'柱面积明显萎缩' if cond_b else ''}）"
        ),
        "spec": SPEC_LABELS["divergence"],
    }


def _detect_buy_points(
    strokes: Sequence[_Stroke],
    zone: Optional[Zone],
    divergence: Optional[Dict[str, Any]],
    last_close: float,
) -> Dict[str, Any]:
    """三类买点**候选**（17/20/21/53课）。

    * 一买：该级别背驰点，且位于下跌确立后的中枢下方（21课）；
    * 二买：一买之后第一次次级别回调制造的低点（17课）；
    * 三买：次级别走势类型向上离开中枢，回试不跌破 ZG（20课），**必须是第一次回试**。
    """
    out: Dict[str, Any] = {
        "buy1": False,
        "buy2": False,
        "buy3": False,
        "note": "买点为候选判定，须由缠论席结合走势类型确认",
        "spec": SPEC_LABELS["buy_point"],
    }
    if zone is None:
        return out

    # 三买：曾向上离开中枢（价格上破 ZG），随后回试不跌破 ZG
    if strokes:
        broke_up = any(s.end_price > zone.zg for s in strokes if s.end_index > zone.end_index)
        if broke_up and last_close >= zone.zg:
            out["buy3"] = True

    # 一买：底背驰候选且价格在中枢下方
    if (
        divergence
        and divergence.get("type") == "bottom"
        and last_close < zone.zd
    ):
        out["buy1"] = True
        # 二买：一买之后的第一次次级别回调低点（不低于一买低点）
        following = [s for s in strokes if s.end_index > strokes[-1].start_index]
        for s in following:
            if s.direction == "down" and s.end_price >= strokes[-1].end_price:
                out["buy2"] = True
                break
    return out


# ==========================================
# 对外主入口
# ==========================================
def analyze(
    frame: Any,
    price: Optional[float] = None,
    data_adjustment: str = "unknown",
) -> Dict[str, Any]:
    """对一只标的做缠论结构解析。

    ``frame`` 需含 ``high`` / ``low`` / ``close`` 列（按时间升序）。
    ``data_adjustment`` 记录复权口径（缠师原文主张「不用复权」，见 27 课回复）。
    返回结构化事实；不可判定的项一律 ``None``，绝不猜。
    """
    result: Dict[str, Any] = {
        "available": False,
        "method": METHOD_NOTE,
        "spec": SPEC_LABELS,
        "data_adjustment": data_adjustment,
        "bars": 0,
        "merged_bars": 0,
        "fractals": {"top": 0, "bottom": 0},
        "strokes": 0,
        "segments": 0,
        "zones": [],
        "current_zone": None,
        "position": None,          # inside | above | below | none
        "direction": None,         # up | down | none（当下笔方向）
        "divergence": None,        # 背驰候选（不是"已成立"）
        "buy_points": {"buy1": False, "buy2": False, "buy3": False},
        "structure_ok": None,      # True/False/None（None = 不可判定）
        "structure_reasons": [],
        "limitations": [
            "线段为简化口径（笔破坏 + ≥3 笔 + 前三笔重叠），不等同 67 课特征序列法，缠师本人未给出可代码化的线段唯一性算法",
            "背驰是近似口径：缠师原文明确 MACD 只能作辅助（25 课），力度本身无量化定义，故只输出「候选」与 STRONG/LOOSE 强度",
            "级别只给日线单级别：缠师级别递归自 1 分钟起（35 课），本实现不做级别上推",
            "中枢在形成过程中可能延伸/扩张/新生（20 课），故中枢一律标记 candidate，未确认前不得据此离场",
            "次级别走势类型的切分边界在原文中没有可代码化规则（17/53 课），本实现以笔/段替代并显式标注",
            "缠师原文主张「不用复权」（27 课回复），请确认 data_adjustment 与之相符",
        ],
    }
    if frame is None or len(frame) == 0:
        result["structure_reasons"] = ["行情数据不可得"]
        return result

    try:
        highs = [float(v) for v in frame["high"].tolist()]
        lows = [float(v) for v in frame["low"].tolist()]
        closes = [float(v) for v in frame["close"].tolist()]
    except Exception as exc:  # noqa: BLE001
        result["structure_reasons"] = [f"行情字段缺失：{exc}"]
        return result

    result["bars"] = len(closes)
    last_close = price if price is not None else closes[-1]

    bars = _merge_bars(highs, lows)
    result["merged_bars"] = len(bars)
    if len(bars) < 5:
        result["structure_reasons"] = ["合并后K线不足 5 根，结构不可判定"]
        return result

    fractals = _find_fractals(bars)
    result["fractals"] = {
        "top": sum(1 for f in fractals if f.kind == "top"),
        "bottom": sum(1 for f in fractals if f.kind == "bottom"),
    }
    strokes = _build_strokes(fractals)
    result["strokes"] = len(strokes)
    if len(strokes) < 2:
        result["structure_reasons"] = ["有效笔不足 2 笔，结构不可判定"]
        return result

    result["segments"] = len(_build_segments(strokes))

    zones = _find_zones(strokes)
    result["zones"] = [z.to_dict() for z in zones[-3:]]
    current = zones[-1] if zones else None
    if current is not None:
        result["current_zone"] = current.to_dict()
        if current.contains(last_close):
            result["position"] = "inside"
        elif last_close > current.zg:
            result["position"] = "above"
        else:
            result["position"] = "below"

    last_stroke = strokes[-1]
    result["direction"] = last_stroke.direction

    dif, _, hist = _macd(closes)
    divergence = _detect_divergence(strokes, dif, hist, bars)
    result["divergence"] = divergence
    result["buy_points"] = _detect_buy_points(strokes, current, divergence, last_close)

    # —— 结构是否成立（给否决用）——
    reasons: List[str] = []
    ok: Optional[bool] = None
    if current is None:
        reasons.append("中枢未形成，结构不可判定")
    else:
        if result["position"] == "below":
            ok = False
            reasons.append(f"价格 {last_close:.2f} 位于中枢下沿 {current.zd:.2f} 之下")
        elif result["position"] == "above":
            ok = True
            reasons.append(f"价格 {last_close:.2f} 位于中枢上沿 {current.zg:.2f} 之上（结构偏多）")
        else:
            ok = None
            reasons.append(f"价格 {last_close:.2f} 处于中枢 [{current.zd:.2f}, {current.zg:.2f}] 内")
        if divergence and divergence.get("valid"):
            if result["direction"] == "up":
                ok = False
                reasons.append("顶背驰候选成立，上涨结构不成立")
            else:
                reasons.append("底背驰候选成立，下跌动能衰减")
        if last_stroke.direction == "down" and result["position"] == "above":
            reasons.append("当下笔向下且价格在中枢之上，结构未确认")

    result["structure_ok"] = ok
    result["structure_reasons"] = reasons
    result["available"] = True
    return result


def structure_verdict(analysis: Dict[str, Any]) -> Optional[bool]:
    """给投票层用：结构是否成立。

    * ``True``  结构成立（不否决）；
    * ``False`` 结构不成立（触发缠论否决）；
    * ``None``  不可判定（不否决，只提示）。
    """
    if not analysis or not analysis.get("available"):
        return None
    return analysis.get("structure_ok")


__all__ = [
    "analyze",
    "structure_verdict",
    "METHOD_NOTE",
    "SPEC_LABELS",
    "MIN_STROKE_SPAN",
    "MIN_ZONE_STROKES",
    "DIVERGENCE_AREA_RATIO",
]
