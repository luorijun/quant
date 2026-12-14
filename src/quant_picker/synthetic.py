"""合成数据：用于离线跑通全流程与自动化测试（不联网、不依赖任何外部数据源）。

用途：
- 单元测试与冒烟测试的稳定夹具
- 调试漏斗逻辑时的可重复样本
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .data.universe import CANONICAL_COLUMNS, sw_l1

INDUSTRIES = [
    ("半导体", "电子"),
    ("电力设备", "电力设备"),
    ("软件开发", "计算机"),
    ("白酒", "食品饮料"),
    ("银行", "银行"),
    ("保险", "非银金融"),
    ("航空机场", "交通运输"),
    ("旅游酒店", "社会服务"),
    ("化学制品", "基础化工"),
    ("专用设备", "机械设备"),
]


def build_synthetic_universe(
    spec: Optional[Dict[str, Any]] = None,
    n: int = 120,
    seed: int = 42,
) -> Any:
    """生成含各种边界样本的合成股票池。"""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(seed)
    rows: List[Dict[str, Any]] = []

    for i in range(n):
        code = f"{600000 + i * 7 % 400000:06d}"[:6]
        industry, l1 = INDUSTRIES[i % len(INDUSTRIES)]
        pe = float(np.clip(rng.normal(22, 12), 5, 120))
        roe = float(np.clip(rng.normal(12, 6), -5, 35))
        dividend = float(np.clip(rng.normal(2.2, 1.6), 0, 9))
        debt = float(np.clip(rng.normal(45, 15), 10, 92))
        goodwill = float(np.clip(rng.normal(10, 8), 0, 55))
        total_mv = float(rng.uniform(2e9, 8e10))
        price = float(rng.uniform(6, 90))

        # 边界样本：ST / 停牌 / 高负债 / 高商誉 / 极端 PE
        is_st = i % 23 == 0
        suspended = i % 37 == 0
        if i % 17 == 0:
            debt = 75.0
        if i % 19 == 0:
            goodwill = 45.0
        if i % 13 == 0:
            pe = 95.0
        if i % 11 == 0:
            pe = 6.0

        rows.append(
            {
                "code": code,
                "name": f"测试股{i:03d}" + ("ST" if is_st else ""),
                "price": 0.0 if suspended else price,
                "pe_ttm": pe,
                "pb": float(rng.uniform(0.6, 9)),
                "total_mv": total_mv,
                "float_mv": total_mv * float(rng.uniform(0.4, 1.0)),
                "turnover_rate": float(rng.uniform(0.2, 8)),
                "industry": industry,
                "sw_l1": sw_l1(industry),
                "is_st": is_st,
                "list_date": "20200101" if i % 5 else "20260101",
                "list_days": 1000.0 if i % 5 else 30.0,
                "suspended": suspended,
                "debt_ratio": debt / 100.0,
                "goodwill_to_equity": goodwill / 100.0,
                "dividend_yield": dividend / 100.0,
                "roe_3yr": roe,
                "fcf": float(rng.uniform(-2e8, 5e8)),
                "rev_growth": float(rng.normal(12, 15)),
                "foreign_debt_ratio": float(rng.uniform(0, 0.8)),
                # 主力 5 日净流出占比：右偏分布，多数低于 5% 阈值，少数为异常样本
                "main_outflow_5d_ratio": float(min(0.12, rng.beta(2.0, 12.0) * 0.12)),
                "pe_percentile": 0.0,
            }
        )

    df = pd.DataFrame(rows)
    for col in CANONICAL_COLUMNS:
        if col not in df.columns:
            df[col] = None
    return df[[c for c in CANONICAL_COLUMNS]]


def build_synthetic_histories(
    codes: List[str], seed: int = 7, days: int = 320
) -> Dict[str, Any]:
    """为每只代码生成日线历史（含趋势/放量/波动率差异）。"""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(seed)
    out: Dict[str, Any] = {}
    dates = pd.bdate_range(end=pd.Timestamp("2026-10-28"), periods=days)

    for idx, code in enumerate(codes):
        drift = rng.normal(0.0002, 0.0016)
        vol = float(rng.uniform(0.008, 0.045))
        returns = rng.normal(drift, vol, days)
        close = 20.0 * np.exp(np.cumsum(returns))
        volume = rng.lognormal(mean=14, sigma=0.5, size=days)
        # 每 9 只注入一次放量下跌，检验「跌破 MA200 + 放量」排除规则
        if idx % 9 == 3 and days > 30:
            close[-5:] *= np.linspace(0.92, 0.78, 5)
            volume[-3:] *= 4.0
        out[code] = pd.DataFrame(
            {
                "date": dates,
                "open": close * 0.995,
                "high": close * 1.01,
                "low": close * 0.99,
                "close": close,
                "volume": volume,
                "amount": volume * close,
            }
        )
    return out


class OfflineRouter:
    """离线合成路由：根据研究/席位提示词返回满足契约的本地 JSON 响应。

    用于 ``--synthetic`` 端到端离线冒烟测试（不发起真实网络/LLM 请求）。
    """

    _SEAT_EVIDENCE = (
        "[需求] 合成需求验证",
        "[供给] 合成供给稳定",
        "[景气] 合成景气度可控",
        "[结构] 中枢上方支撑",
        "[买点] 二买位置靠近支撑",
        "[证伪] 跌破 16.50 失效",
        "[财务] ROE 与现金流达标",
        "[安全边际] 估值处中位数以下",
        "[质量] 资产负债率可控",
        "[护城河] 行业地位稳定",
        "[盈利] 盈利结构稳定",
        "[现金流] 经营现金流为正",
        "[风险] 商誉风险受控",
        "[趋势] 均线多头排列",
        "[量价] 放量结构健康",
        "[估值] 相对估值合理",
        "[分红] 具备现金分红能力",
        "[宏观] 宏观校准已计入",
        "[催化] 离线合成催化",
    )

    def __init__(self, settings: Optional[Any] = None, spec: Optional[Dict[str, Any]] = None) -> None:
        self.settings = settings
        self.spec = spec

    def complete_json(self, messages=None, *args, **kwargs):
        system = str((messages or [{}])[0].get("content") or "")
        if "研究 agent" in system:
            return {
                "score": 0.65,
                "confidence": 0.7,
                "evidence_list": ["[离线合成] 合成财务与技术样本达标"],
            }, None

        return {
            "dimension_scores": {
                "fundamental": 4,
                "industry": 3,
                "risk": 4,
                "valuation_tech": 4,
            },
            "score_reason": "离线合成席位评审：基本面与估值匹配",
            "dissent": "",
            "direction": "watch",
            "confidence": 0.65,
            "buy_zone": {"low": 18.0, "high": 20.0},
            "sell_zone": {"low": 24.0, "high": 26.0},
            "stop_loss": 16.5,
            "invalidation": "跌破 16.50 或核心基本面指标走弱即失效",
            "evidence_list": list(self._SEAT_EVIDENCE),
            "catalysts": ["离线合成催化"],
        }, None

    def complete_text(self, *args, **kwargs):
        return self.complete_json(*args, **kwargs)


__all__ = ["build_synthetic_universe", "build_synthetic_histories", "OfflineRouter"]
