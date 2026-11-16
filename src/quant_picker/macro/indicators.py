"""宏观指标采集。

可用性策略：
- US10Y：手动值 QUANT_US10Y_VALUE -> bond_zh_us_rate（akshare 中美国债收益率）
        -> FRED api（需 FRED_API_KEY）-> FRED fredgraph.csv（免 Key）
- GPR / 欧元区利差 / DOUGHCON 哨兵 / 华强北现货：
  先走自定义端点（环境变量，返回 JSON），端点未配置或不可得时回落公开宏观通道：
  - GPR 分位/水平：Caldara-Iacoviello 官方月度导出（落盘缓存 24 小时）
  - 欧元区利差：ECB「Long-term interest rate for convergence purposes」
    （各国 10Y 长端利率；法国取不到时用意大利 BTP 代理并在 notes 标明）
  - DOUGHCON 哨兵：无公开源，用 GPR 跳升做**代理口径**（notes 标明）
  仍然取不到的指标记为「不可用」，校准时跳过该条并写入 warning——不猜、不硬编码。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from ..config import Settings
from ..data.providers import ProviderRegistry
from ..schemas import MacroSnapshot

log = logging.getLogger(__name__)


class MacroIndicators:
    """指标名与取数端点配置的封装。"""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or Settings.from_env()

    # -- 自定义端点 ---------------------------------------------------
    def fetch_json(self, url: str, field: Optional[str] = None) -> Optional[float]:
        if not url:
            return None
        try:
            import requests

            resp = requests.get(url, timeout=15, headers={"User-Agent": "quant-picker/0.3"})
            resp.raise_for_status()
            try:
                payload: Any = resp.json()
            except ValueError:
                payload = resp.text.strip()
            if field and isinstance(payload, dict):
                payload = payload.get(field)
            if isinstance(payload, (int, float)):
                return float(payload)
            if isinstance(payload, str):
                try:
                    return float(payload)
                except ValueError:
                    return None
            if isinstance(payload, list) and payload:
                last = payload[-1]
                if isinstance(last, dict):
                    for key in ("value", "close", "price", "level"):
                        if key in last:
                            return float(last[key])
            return None
        except Exception as exc:  # noqa: BLE001
            log.warning("宏观端点拉取失败 %s: %s", url, exc)
            return None

    # -- 各指标 ---------------------------------------------------------
    def us10y(self, registry: Optional[ProviderRegistry] = None) -> Optional[float]:
        """美国 10Y 收益率（小数）。

        取值顺序：手动值 QUANT_US10Y_VALUE -> 自定义端点
                -> bond_zh_us_rate（akshare 中美国债收益率）
                -> FRED api（需 FRED_API_KEY）-> FRED fredgraph.csv -> None。

        FRED 的 fredgraph.csv 在部分网络环境读超时，因此前两条人工/自建通道在前，
        后面再走可用的批量通道（bond_zh_us_rate），最后才落到 FRED。
        """
        if self.settings.us10y_value is not None:
            return float(self.settings.us10y_value)

        if self.settings.us10y_endpoint:
            for field in ("value", "yield", "us10y", "percent", "level"):
                value = self.fetch_json(self.settings.us10y_endpoint, field)
                if value is not None:
                    # 百分数(如 4.25)转小数
                    return value / 100.0 if value > 1.0 else value

        reg = registry or ProviderRegistry(self.settings)
        return reg.get_us10y()

    def gpr_percentile(self, registry: Optional[ProviderRegistry] = None) -> Optional[float]:
        """GPR 历史分位（0~100）。

        取值顺序：自定义端点 -> 公开宏观通道（Caldara-Iacoviello 官方月度导出）。
        """
        value = self.fetch_json(self.settings.gpr_endpoint, "percentile")
        if value is None:
            value = self.fetch_json(self.settings.gpr_endpoint, "gpr_percentile")
        if value is not None:
            if 0 < value <= 1.0:  # 0~1 归一化 -> 百分位
                value = value * 100.0
            return value
        reg = registry or ProviderRegistry(self.settings)
        return reg.get_gpr_percentile()

    def gpr_index(self, registry: Optional[ProviderRegistry] = None) -> Optional[float]:
        """GPR 水平值。

        取值顺序：自定义端点 -> 公开宏观通道（Caldara-Iacoviello 官方月度导出）。
        """
        value = self.fetch_json(self.settings.gpr_endpoint, "index")
        if value is not None:
            return value
        reg = registry or ProviderRegistry(self.settings)
        return reg.get_gpr_index()

    def eu_spread_bp(self, registry: Optional[ProviderRegistry] = None) -> Optional[float]:
        """欧元区长端利差（bp）。

        取值顺序：自定义端点 -> ECB（各国 10Y 长端利率，法国取不到时用意大利 BTP 代理）。
        """
        value = self.fetch_json(self.settings.eu_spread_endpoint, "spread_bp")
        if value is not None:
            return value
        reg = registry or ProviderRegistry(self.settings)
        return reg.get_eu_spread_bp()

    def pizzint(self, registry: Optional[ProviderRegistry] = None) -> Dict[str, Any]:
        """DOUGHCON 哨兵（level / jumped）。

        取值顺序：自定义端点 -> GPR 跳升代理（无公开 DOUGHCON 数据源）。
        """
        level = self.fetch_json(self.settings.pizzint_endpoint, "level")
        jumped = self.fetch_json(self.settings.pizzint_endpoint, "jumped")
        if level is not None:
            out: Dict[str, Any] = {"level": level}
            if jumped is not None:
                out["jumped"] = bool(jumped)
            return out

        reg = registry or ProviderRegistry(self.settings)
        detail = reg.get_pizzint()
        if not detail:
            return {"level": None}
        out = {"level": detail.get("level")}
        if detail.get("jumped") is not None:
            out["jumped"] = bool(detail.get("jumped"))
        out["notes"] = detail.get("notes") or []
        out["approximate"] = bool(detail.get("approximate"))
        return out


def collect_macro_snapshot(
    settings: Optional[Settings] = None,
    registry: Optional[ProviderRegistry] = None,
    industry: Optional[str] = None,
) -> MacroSnapshot:
    """采集宏观快照。缺失指标用 None，并在 missing 中列明。"""
    settings = settings or Settings.from_env()
    indicators = MacroIndicators(settings)
    missing: list[str] = []

    us10y = indicators.us10y(registry)
    if us10y is None:
        missing.append("us10y")

    gpr_pct = indicators.gpr_percentile(registry)
    if gpr_pct is None:
        missing.append("gpr_percentile")
    gpr_idx = indicators.gpr_index(registry)
    if gpr_idx is None and gpr_pct is not None:
        missing.append("gpr_index")

    eu_spread = indicators.eu_spread_bp(registry)
    if eu_spread is None:
        missing.append("eu_spread_bp")

    pizz = indicators.pizzint(registry)
    if pizz.get("level") is None:
        missing.append("pizzint_level")

    hq_divergence = None
    if settings.huaqiangbei_endpoint:
        hq_divergence = indicators.fetch_json(settings.huaqiangbei_endpoint, "divergence")
        if hq_divergence is None:
            missing.append("huaqiangbei_divergence")

    return MacroSnapshot(
        us10y=us10y,
        gpr_index=gpr_idx,
        gpr_percentile=gpr_pct,
        eu_spread_bp=eu_spread,
        pizzint_level=pizz.get("level"),
        pizzint_jumped=pizz.get("jumped"),
        huaqiangbei_divergence=bool(hq_divergence) if hq_divergence is not None else None,
        industry=industry,
        missing=missing,
    )


__all__ = ["collect_macro_snapshot", "MacroIndicators"]
