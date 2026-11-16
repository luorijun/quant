"""总编排：漏斗 -> 阶段分类 -> 德尔菲 -> 宏观校准 -> 组合配置。

MCP 工具与 CLI 都走这里，保证两条入口行为一致。
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .analysis.confidence import apply_confidence, assess_data_quality
from .analysis.delphi import DelphiEngine
from .analysis.stage_classifier import classify_stage as classify_stage_rule
from .config import Settings, cache_dir, load_spec
from .data.providers import ProviderRegistry
from .data.universe import build_universe
from .llm.router import LLMRouter
from .macro.calibration import calibrate
from .macro.indicators import collect_macro_snapshot
from .schemas import (
    FinalReportSchema,
    MacroSnapshot,
    PortfolioAction,
    PortfolioAllocation,
    StageId,
)
from .screener.stage1_quant import stage1_quant_filter
from .screener.stage2_macro import stage2_macro_filter
from .screener.stage3_technical import stage3_technical_filter

log = logging.getLogger(__name__)


def _clean(value: Any) -> Any:
    """把 pandas 的 NaN / NaT 统一成 None，避免 JSON 里出现 NaN 字面量。"""
    if value is None:
        return None
    if isinstance(value, float) and value != value:
        return None
    text = str(value)
    if text in {"nan", "NaN", "NaT", "<NA>", "None"}:
        return None
    return value


def _clean_list(value: Any) -> List[str]:
    """列表型字段的清洗。

    ``stage_proxy_fields`` 这类列在「未做基本面补全」的标的上是 NaN
    （merge 后左连接补出来的空值），而 ``NaN or []`` 仍会得到 NaN，
    直接 ``list()`` 会抛 ``TypeError: 'float' object is not iterable``，
    整个选股任务挂掉。这里统一收敛成字符串列表。
    """
    if value is None:
        return []
    if isinstance(value, float):
        return [] if value != value else [str(value)]
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if item is not None]
    if isinstance(value, str):
        text = value.strip()
        if not text or text in {"nan", "NaN", "NaT", "<NA>", "None"}:
            return []
        return [part.strip() for part in text.split(",") if part.strip()]
    return [str(value)]


def _merge_known(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    """合并数据源：extra 里的 None 不能覆盖 base 里的已知值。"""
    merged = dict(base)
    for key, value in (extra or {}).items():
        if value is not None:
            merged[key] = value
    return merged


class QuantPickerPipeline:
    """防守型量化选股流水线（带状态缓存，供三个 MCP 工具复用）。"""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        spec: Optional[Dict[str, Any]] = None,
        registry: Optional[ProviderRegistry] = None,
        router: Optional[LLMRouter] = None,
    ) -> None:
        self.settings = settings or Settings.from_env()
        self.spec = spec if spec is not None else load_spec(self.settings.spec_path)
        self.registry = registry or ProviderRegistry(self.settings)
        self.router = router or LLMRouter(self.settings, self.spec)
        self.delphi = DelphiEngine(self.settings, self.spec, self.router, self.registry)

        # 状态
        self.universe: Optional[Any] = None
        self.stage1: Optional[Any] = None
        self.stage2: Optional[Any] = None
        self.stage3: Optional[Any] = None
        self.macro: Optional[MacroSnapshot] = None
        self.histories: Dict[str, Any] = {}
        self.stock_meta: Dict[str, Dict[str, Any]] = {}
        # 攻防火控状态（regime）：由 analysis/regime.py 确定性算出，LLM 不得覆盖
        self.regime_state: Optional[str] = None
        self.regime_snapshot: Optional[Any] = None
        # 离线/测试注入点：给定后不再联网拉取
        self.histories_override: Optional[Dict[str, Any]] = None
        self.macro_override: Optional[MacroSnapshot] = None
        self.fundamentals_override: Optional[Dict[str, Dict[str, Any]]] = None

    # ===============================================================
    # Stage 1-3: 漏斗
    # ===============================================================
    def screen(
        self,
        market: Optional[str] = None,
        enrich_limit: int = 200,
        user_strategy_code: Optional[str] = None,
        user_strategy_mode: str = "filter",
        user_strategy_name: Optional[str] = None,
        regime_state: Optional[str] = None,
        ) -> Dict[str, Any]:
        """执行第一至三层漏斗，返回 Top N 股票代码与各阶段说明。

        ``user_strategy_code`` 非空时追加第 4 层"用户策略把关"：

        * ``filter``（默认）—— 策略最终不持有的票不进入 Top N；
        * ``weight`` —— 不剔除，只用策略给的权重覆盖组合权重；
        * ``off`` —— 不启用。

        ``regime_state`` 为空时自动检测（确定性计算，失败回退 DEFENSIVE）。
        """
        market = market or self.settings.market
        notes: List[str] = []
        stage4: Dict[str, Any] = {
            "enabled": False,
            "mode": user_strategy_mode,
            "name": user_strategy_name,
            "universe": [],
            "weights": {},
            "signals": {},
            "notes": [],
        }

        # 攻防火控状态（确定性计算）：决定**整条漏斗**用哪套阈值 + 跑哪个席位包。
        # 必须在建股票池之前确定 —— 否则快照级 PE 粗筛与补全额度分配仍按单一口径，
        # 攻/防两套漏斗就只做了一半。
        regime = self.resolve_regime_state(regime_state)
        notes.append(f"市场状态 regime_state={regime}")

        if self.universe is None:
            self.universe = build_universe(
                market=market,
                enrich_limit=enrich_limit,
                registry=self.registry,
                spec=self.spec,
                regime_state=regime,
            )
        if self.universe is None or self.universe.empty:
            return {
                "codes": [],
                "notes": ["股票池不可得（数据源失败）"],
                "stage1": [],
                "stage2": [],
                "stage3": [],
            }

        self.stage1, s1_notes = stage1_quant_filter(
            self.universe, self.spec, regime_state=regime
        )
        notes.extend(s1_notes)
        if self.stage1 is None or self.stage1.empty:
            notes.append(
                f"Stage1 在 regime_state={regime} 的攻/防阈值下把候选池筛空了"
                "（该态的硬阈值偏严，见 screener_engine.thresholds_by_regime）"
            )
            return {"codes": [], "notes": notes, "stage1": [], "stage2": [], "stage3": [], "stage4": stage4}

        self.macro = self.macro or self.macro_override or collect_macro_snapshot(
            self.settings, self.registry
        )
        if self.macro.missing:
            notes.append(f"宏观指标缺失：{', '.join(self.macro.missing)}（相关校准跳过）")

        self.stage2, s2_notes = stage2_macro_filter(
            self.stage1, self.macro, self.spec, regime_state=regime
        )
        notes.extend(s2_notes)
        if self.stage2 is None or self.stage2.empty:
            notes.append(
                f"Stage2 在 regime_state={regime} 的攻/防宏观口径下把候选池筛空了"
                "（地缘排除行业 / 外债阈值偏严，见 screener_engine.stage2_rules_by_regime）"
            )
            return {"codes": [], "notes": notes, "stage1": [], "stage2": [], "stage3": [], "stage4": stage4}

        # 历史行情：Stage 3 需要 MA200 与 GARCH
        if self.histories_override is not None:
            self.histories = self.histories_override
        else:
            self.histories = self._load_histories(self.stage2["code"].tolist())
        flows = {
            str(row["code"]): row.get("main_outflow_5d_ratio")
            for _, row in self.stage2.iterrows()
            if row.get("main_outflow_5d_ratio") is not None
        }
        self.stage3, s3_notes = stage3_technical_filter(
            self.stage2, self.histories, flows, self.spec,
            turnover_pct_map=self._turnover_pct_map(),
            regime_state=regime,
        )
        notes.extend(s3_notes)
        if self.stage3 is None or self.stage3.empty:
            notes.append(
                f"Stage3 在 regime_state={regime} 的攻/防技术条件下把候选池筛空了"
                "（站上均线 / 追高上限 / 放量确认 / GARCH 上限，见 thresholds_by_regime）"
            )

        codes = self.stage3["code"].tolist() if self.stage3 is not None else []
        for _, row in self.stage3.iterrows():
            code = str(row["code"])
            self.stock_meta[code] = {
                "name": _clean(row.get("name")),
                "industry": _clean(row.get("industry")),
                "sw_l1": _clean(row.get("sw_l1")),
                "price": _clean(row.get("price")),
                "pe_ttm": _clean(row.get("pe_ttm")),
                "pb": _clean(row.get("pb")),
                "roe_3yr": _clean(row.get("roe_3yr")),
                "debt_ratio": _clean(row.get("debt_ratio")),
                "dividend_yield": _clean(row.get("dividend_yield")),
                "fcf": _clean(row.get("fcf")),
                "total_mv": _clean(row.get("total_mv")),
                "list_date": _clean(row.get("list_date")),
                "list_days": _clean(row.get("list_days")),
                "goodwill_to_equity": _clean(row.get("goodwill_to_equity")),
                "garch_vol_forecast": _clean(row.get("garch_vol_forecast")),
                "ma200": _clean(row.get("ma200")),
                # 进攻席位用的确定性技术事实（动量 / 量比 / 拥挤度）
                "ret_60d": _clean(row.get("ret_60d")),
                "ret_20d": _clean(row.get("ret_20d")),
                "vol_ratio_20": _clean(row.get("vol_ratio_20")),
                "turnover_pct": _clean(row.get("turnover_pct")),
                "turnover_rate": _clean(row.get("turnover_rate")),
                "main_outflow_5d_ratio": _clean(row.get("main_outflow_5d_ratio")),
                "main_outflow_source": _clean(row.get("main_outflow_source")),
                "dividend_source": _clean(row.get("dividend_source")),
                "fcf_source": _clean(row.get("fcf_source")),
                # 产业阶段判定输入（规则引擎 Stage1/2/3）
                "revenue": _clean(row.get("revenue")),
                "rev_growth": _clean(row.get("rev_growth")),
                "capex": _clean(row.get("capex")),
                "capex_intensity": _clean(row.get("capex_intensity")),
                "backlog_months": _clean(row.get("backlog_months")),
                "prepaid_growth": _clean(row.get("prepaid_growth")),
                "labor_cost_growth": _clean(row.get("labor_cost_growth")),
                "headcount_growth": _clean(row.get("headcount_growth")),
                "staff_num": _clean(row.get("staff_num")),
                "headcount_source": _clean(row.get("headcount_source")),
                "cash_conversion": _clean(row.get("cash_conversion")),
                "net_profit": _clean(row.get("net_profit")),
                "ocf": _clean(row.get("ocf")),
                "stage_report_period": _clean(row.get("stage_report_period")),
                "stage_proxy_fields": _clean_list(row.get("stage_proxy_fields")),
                "score": _clean(row.get("score")),
            }

        # ---- Stage 4（可选）：用户策略把关 ----
        if user_strategy_code and user_strategy_mode != "off":
            stage4 = self._apply_user_strategy(
                user_strategy_code,
                user_strategy_mode,
                user_strategy_name,
                stage4,
                notes,
            )
            if stage4.get("mode") == "filter" and stage4.get("enabled"):
                codes = list(stage4.get("selected") or [])

        return {
            "codes": codes,
            "notes": notes,
            "stage1": len(self.stage1),
            "stage2": len(self.stage2),
            "stage3": len(self.stage3),
            "stage4": stage4,
            "regime_state": regime,
        }

    # ===============================================================
    # 攻防火控状态（regime）
    # ===============================================================
    def resolve_regime_state(self, regime_state: Optional[str] = None) -> str:
        """确定当前 regime 状态。

        优先级：
        1. 显式传入（人工指定 / 入口边界探测结果）；
        2. 管道已缓存的状态；
        3. ``settings.auto_detect_regime`` 打开时做一次确定性探测（带超时）；
        4. 否则回退 **DEFENSIVE**（最保守，不猜进攻）。

        设计要点：regime 探测要拉指数与债券行情，**属于网络 I/O**，
        因此不放进筛选热路径——由 MCP 工具 / Web 入口在边界上显式探测并注入。
        """
        if regime_state:
            self.regime_state = str(regime_state)
            return self.regime_state
        if self.regime_state:
            return self.regime_state
        if not getattr(self.settings, "auto_detect_regime", False):
            self.regime_state = "DEFENSIVE"
            return self.regime_state
        try:
            from .analysis.regime import detect_regime

            snapshot = detect_regime()
            self.regime_snapshot = snapshot
            self.regime_state = snapshot.result.state
        except Exception as exc:  # noqa: BLE001
            log.warning("regime 检测失败，回退 DEFENSIVE: %s", exc)
            self.regime_state = "DEFENSIVE"
        return self.regime_state

    def _turnover_pct_map(self) -> Dict[str, float]:
        """换手率在全市场股票池中的分位（0~100），用于拥挤度铁律。

        分位基准是**全市场快照**（约 5000 只），不是候选池，
        否则候选池内部的分位会系统性偏高，把正常换手误判成拥挤。
        """
        universe = self.universe
        if universe is None or getattr(universe, "empty", True):
            return {}
        if "turnover_rate" not in universe.columns:
            return {}
        try:
            import pandas as pd

            series = pd.to_numeric(universe["turnover_rate"], errors="coerce").dropna()
            if series.empty:
                return {}
            ranks = series.rank(pct=True) * 100.0
            mapping = {
                str(code): float(ranks.iloc[idx])
                for idx, code in enumerate(universe.loc[series.index, "code"])
            }
            return mapping
        except Exception as exc:  # noqa: BLE001
            log.warning("换手率分位计算失败: %s", exc)
            return {}

    def _apply_user_strategy(
        self,
        code: str,
        mode: str,
        name: Optional[str],
        stage4: Dict[str, Any],
        notes: List[str],
    ) -> Dict[str, Any]:
        """跑用户策略，把它最终想买什么接进选股结果。

        策略按自己的 ``set_universe`` 声明股票池，所以这里取
        **策略持仓 ∩ Stage3 候选池**：

        * ``filter`` —— 策略不持有的票不进入 Top N；
        * ``weight`` —— 不剔除，权重优先用策略给的。

        策略失败**不中断选股**，只在备注里说明并退回原逻辑。
        """
        from .app import runtime as app_runtime

        stage4["enabled"] = True
        stage4["mode"] = mode
        stage4["name"] = name

        try:
            universe = app_runtime.strategy_universe(code)
        except Exception as exc:  # noqa: BLE001
            message = f"用户策略「{name or '未命名'}」编译失败，已跳过策略把关：{exc}"
            stage4["notes"].append(message)
            notes.append(message)
            stage4["enabled"] = False
            return stage4

        stage4["universe"] = universe

        # 策略可能选了候选池之外的票，这些票需要单独拉行情
        missing = [
            symbol
            for symbol in universe
            if not app_runtime.has_history(self.histories, symbol)
        ]
        if missing:
            try:
                self.histories.update(self._load_histories(missing))
            except Exception as exc:  # noqa: BLE001
                message = f"用户策略所需行情补拉失败（{len(missing)} 只）：{exc}"
                stage4["notes"].append(message)
                notes.append(message)

        try:
            evaluated = app_runtime.evaluate_strategy_signals(code, self.histories)
        except Exception as exc:  # noqa: BLE001
            message = f"用户策略「{name or '未命名'}」执行失败，已跳过策略把关：{exc}"
            stage4["notes"].append(message)
            notes.append(message)
            stage4["enabled"] = False
            return stage4

        signals = evaluated.get("signals") or {}
        stage4["signals"] = {
            symbol: {
                "action": item.get("action"),
                "weight": item.get("weight"),
                "reason": item.get("reason"),
            }
            for symbol, item in signals.items()
        }
        stage4["metrics"] = evaluated.get("metrics") or {}

        # 策略选中的票（权重 > 0）
        held = {
            symbol: float(item.get("weight") or 0.0)
            for symbol, item in signals.items()
            if float(item.get("weight") or 0.0) > 0
        }
        stage4["weights"] = held

        candidates = [
            str(c) for c in (self.stage3["code"].tolist() if self.stage3 is not None else [])
        ]
        # 策略持仓用规范符号（000568.SZ），候选池用纯代码（000568），
        # 必须归一化后再对账，否则交集恒为空。
        held_bare = {app_runtime.normalize_symbol(s): s for s in held}
        candidate_bare = {app_runtime.normalize_symbol(c) for c in candidates}
        selected = [c for c in candidates if app_runtime.normalize_symbol(c) in held_bare]
        outside = [s for s in held if app_runtime.normalize_symbol(s) not in candidate_bare]

        if mode == "filter":
            dropped = [c for c in candidates if app_runtime.normalize_symbol(c) not in held_bare]
            self.stage4_codes = selected
            stage4["selected"] = selected
            stage4["dropped"] = dropped
            if dropped:
                notes.append(
                    f"用户策略剔除 {len(dropped)} 只（策略不持有）："
                    + "、".join(dropped[:8])
                )
            if outside:
                notes.append(
                    f"用户策略选中的 {len(outside)} 只不在 Stage3 候选池内，已忽略："
                    + "、".join(outside[:8])
                )
            notes.append(
                f"用户策略把关后保留 {len(selected)} 只（策略持仓 ∩ Stage3 候选池）"
            )
        else:
            stage4["selected"] = selected
            stage4["dropped"] = []
            if outside:
                notes.append(
                    f"用户策略选中的 {len(outside)} 只不在 Stage3 候选池内，已忽略："
                    + "、".join(outside[:8])
                )
            notes.append(f"用户策略已评估，采纳其权重（命中 {len(selected)} 只）")

        return stage4

    def _load_histories(self, codes: List[str]) -> Dict[str, Any]:
        """拉取历史行情。

        放到独立子进程里做（data/fetch_worker.py）：
        Baostock 客户端绑定创建线程，在 Web 服务的后台线程里 login 会失败
        （error_code=10001011 / "login failed!"），必须回到主线程；
        子进程顺带把 10~60 秒的抓取耗时挡在服务之外。
        """
        if not codes:
            return {}

        out_dir = cache_dir() / "history"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / "_batch.pkl"
        env = dict(os.environ)
        src_root = str(Path(__file__).resolve().parents[1])
        env["PYTHONPATH"] = os.pathsep.join(
            [src_root, env.get("PYTHONPATH", "")]
        ).strip(os.pathsep)
        # 整批抓取的超时必须随代码数放大：
        # Baostock 对个别代码自身 socket 会卡满 30 秒才报错，
        # 固定 600 秒在 25 只的候选集上会被杀进程，
        # 后面没轮到代码就变成「历史行情缺失」。
        timeout = float(env.get("QUANT_FETCH_TIMEOUT", "0")) or max(
            600.0, 45.0 * max(len(codes), 1)
        )
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "quant_picker.data.fetch_worker",
                    "--codes",
                    ",".join(codes),
                    "--out",
                    str(out_file),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=timeout,
                env=env,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("历史行情子进程启动失败: %s", exc)
            proc = None

        histories: Dict[str, Any] = {}
        if out_file.exists():
            try:
                import pickle

                with out_file.open("rb") as fh:
                    histories = pickle.load(fh)
            except Exception as exc:  # noqa: BLE001
                log.warning("历史行情结果读取失败: %s", exc)
                histories = {}
        if proc is not None and proc.returncode != 0:
            log.warning(
                "历史行情子进程异常退出 rc=%s: %s",
                proc.returncode,
                (proc.stderr or "")[:200],
            )
        # 批量结果里缺的代码，退回逐股磁盘缓存（1 天内有效）：
        # 子进程中途失败时，已有的逐股缓存仍然是有效行情，
        # 不该因为一次网络抖动就整批丢掉。
        missing = [c for c in codes if c not in histories]
        if missing:
            cached = self._load_cached_histories(missing)
            if cached:
                log.info("从逐股缓存补齐 %d 只历史行情", len(cached))
                histories.update(cached)
        if not histories:
            log.warning("历史行情子进程未返回数据，回退到进程内抓取")
            histories = self._load_histories_inline(codes)
        return histories

    def _load_cached_histories(self, codes: List[str]) -> Dict[str, Any]:
        """从逐股磁盘缓存补齐历史行情（1 天内有效）。"""
        out: Dict[str, Any] = {}
        for code in codes:
            try:
                df = self.registry.get_cached_history(code)
            except Exception as exc:  # noqa: BLE001
                log.warning("历史行情缓存读取失败 %s: %s", code, exc)
                df = None
            if df is not None and not getattr(df, "empty", True):
                out[code] = df
        return out

    def _load_histories_inline(self, codes: List[str]) -> Dict[str, Any]:
        """进程内兜底抓取（子进程不可用时）。"""
        histories: Dict[str, Any] = {}
        for code in codes:
            try:
                df = self.registry.get_history(code)
            except Exception as exc:  # noqa: BLE001
                log.warning("历史行情获取失败 %s: %s", code, exc)
                df = None
            if df is not None and not getattr(df, "empty", True):
                histories[code] = df
        return histories

    # ===============================================================
    # Stage 4: 阶段分类 + 德尔菲 + 宏观校准
    # ===============================================================
    # 判定阶段所需的关键字段：股票池补全阶段已经拿到就别再联网重取
    _CLASSIFY_KEYS = (
        "price",
        "pe_ttm",
        "pb",
        "roe_3yr",
        "debt_ratio",
        "goodwill_to_equity",
        "dividend_yield",
        "fcf",
        "rev_growth",
        "revenue",
        "industry",
        "sw_l1",
        "list_date",
        "list_days",
        "total_mv",
        # 产业阶段判定输入
        "capex",
        "capex_intensity",
        "backlog_months",
        "prepaid_growth",
        "labor_cost_growth",
        "headcount_growth",
        "staff_num",
        "headcount_source",
        "cash_conversion",
        "net_profit",
        "ocf",
    )

    def _fundamentals_for(self, stock_code: str) -> Dict[str, Any]:
        """取基本面数据；离线模式下走注入数据，不联网。

        已有股票池数据时（漏斗补全阶段拿到的），直接复用，避免逐只重复联网。
        """
        if self.fundamentals_override is not None:
            return dict(self.fundamentals_override.get(stock_code, {}))
        meta = self.stock_meta.get(stock_code) or {}
        known = {k: meta.get(k) for k in self._CLASSIFY_KEYS if meta.get(k) is not None}
        if len(known) >= 4:
            return known
        fetched = self.registry.get_fundamentals(stock_code)
        merged = {**known}
        # 接口返回的 None 不能覆盖已知值（否则已知字段会被"缺失"洗掉）
        for key, value in fetched.items():
            if value is not None:
                merged[key] = value
        return merged

    def classify(self, stock_code: str) -> Dict[str, Any]:
        """产业阶段判定。"""
        fundamentals = self._fundamentals_for(stock_code)
        meta = self.stock_meta.get(stock_code, {})
        merged = _merge_known(meta, fundamentals)
        result = classify_stage_rule(
            fundamentals=merged,
            notes_text=str(merged.get("name") or "") + str(merged.get("industry") or ""),
            industry=merged.get("industry"),
        )
        result["ticker"] = stock_code
        result["data_available"] = sorted(
            k for k, v in merged.items() if v is not None and not isinstance(v, float)
        )
        return result

    async def deep_dive(
        self, stock_code: str, stage_context: int, include_detail: bool = False
    ) -> Dict[str, Any]:
        """德尔菲重研 + 宏观校准，返回 FinalReportSchema。

        include_detail=True 时额外带上 research/votes 明细（单股详情用）。
        """
        fundamentals = self._fundamentals_for(stock_code)
        meta = self.stock_meta.get(stock_code, {})
        merged = _merge_known(meta, fundamentals)
        price = merged.get("price")
        try:
            price = float(price) if price is not None else None
        except (TypeError, ValueError):
            price = None

        result = await self.delphi.run(
            ticker=stock_code,
            stage_context=stage_context,
            fundamentals=merged,
            price=price,
            market=self.settings.market,
        )

        report = FinalReportSchema(
            ticker=stock_code,
            final_judgment=result.judgment.value,
            final_confidence=round(float(result.confidence), 4),
            buy_zone=result.buy_zone,
            sell_zone=result.sell_zone,
            stop_loss=float(result.stop_loss),
            macro_warnings=list(result.warnings),
            stage_id=int(result.stage_id),
            portfolio_action=PortfolioAction.NEW,
        )

        self.macro = self.macro or self.macro_override or collect_macro_snapshot(
            self.settings, self.registry, industry=merged.get("industry")
        )
        outcome = calibrate(
            report,
            self.macro,
            self.spec,
            base_zones=(result.buy_zone, result.sell_zone, float(result.stop_loss)),
        )
        payload = outcome.report.model_dump(mode="json")
        payload["delphi"] = {
            "rounds": result.rounds,
            "consensus_score": round(result.consensus_score, 4),
            "source": result.source,
            "research_count": len(result.research_outputs),
            "vote_count": len(result.votes),
        }
        payload["calibration"] = {
            "applied": outcome.applied,
            "skipped": outcome.skipped,
            "multipliers": outcome.multipliers,
        }
        payload["macro_missing"] = list(self.macro.missing)
        payload["name"] = merged.get("name")
        metrics = {
            key: _clean(merged.get(key))
            for key in (
                "price",
                "pe_ttm",
                "pb",
                "debt_ratio",
                "goodwill_to_equity",
                "roe_3yr",
                "dividend_yield",
                "fcf",
                "rev_growth",
                "revenue",
                "total_mv",
                "list_date",
                "list_days",
                "garch_vol_forecast",
                "ma200",
                "ret_60d",
                "ret_20d",
                "vol_ratio_20",
                "turnover_pct",
                "main_outflow_5d_ratio",
                "main_outflow_source",
                "dividend_source",
                "fcf_source",
                "industry",
                "sw_l1",
                # 产业阶段判定输入
                "revenue",
                "rev_growth",
                "capex",
                "capex_intensity",
                "backlog_months",
                "prepaid_growth",
                "labor_cost_growth",
                "headcount_growth",
                "staff_num",
                "headcount_source",
                "cash_conversion",
                "net_profit",
                "ocf",
                "stage_report_period",
            )
        }
        payload["metrics"] = metrics
        # 数据完整度 -> 置信度折减：缺关键字段就打折，并把折算过程写进报告
        quality = assess_data_quality(
            metrics,
            macro_missing=list(self.macro.missing),
            proxy_fields=self._proxy_fields(stock_code),
        )
        base_confidence = float(outcome.report.final_confidence)
        final_confidence, factor = apply_confidence(base_confidence, quality)
        quality["base_confidence"] = round(base_confidence, 4)
        quality["factor"] = factor
        quality["final_confidence"] = final_confidence
        payload["data_quality"] = quality
        payload["final_confidence"] = final_confidence
        payload.setdefault("macro_warnings", [])
        if factor < 1.0:
            payload["macro_warnings"].append(
                f"数据完整度 {quality['completeness']:.0%}，置信度按 ×{factor:.2f} 折减"
                f"（{base_confidence:.2f} -> {final_confidence:.2f}）"
            )
        if include_detail:
            payload["research"] = [r.model_dump(mode="json") for r in result.research_outputs]
            payload["votes"] = [v.model_dump(mode="json") for v in result.votes]
        return payload

    async def deep_dive_seats(
        self,
        stock_code: str,
        stage_context: int,
        regime_state: Optional[str] = None,
    ) -> Dict[str, Any]:
        """攻防自适应重研：15 研究 + 按 routing 的席位 + 跨包合成 + 风险预算 + 对冲。

        与 ``deep_dive``（防守型区间估值）并存，互不影响：
        前者产出「区间 + 判断」，本方法产出「席位方向 + 合成 + 仓位约束」。
        """
        regime = self.resolve_regime_state(regime_state)
        fundamentals = self._fundamentals_for(stock_code)
        meta = self.stock_meta.get(stock_code, {})
        merged = _merge_known(meta, fundamentals)
        price = merged.get("price")
        try:
            price = float(price) if price is not None else None
        except (TypeError, ValueError):
            price = None

        result = await self.delphi.run_seats(
            ticker=stock_code,
            stage_context=stage_context,
            regime_state=regime,
            fundamentals=merged,
            price=price,
            market=self.settings.market,
        )
        result["name"] = merged.get("name")
        result["stage_id"] = int(stage_context)
        if self.regime_snapshot is not None:
            snapshot = self.regime_snapshot
            result["regime_detail"] = {
                "state": snapshot.result.state,
                "raw_state": snapshot.raw_state,
                "veto_triggered": snapshot.result.veto_triggered,
                "hysteresis_pending": snapshot.result.hysteresis_pending,
                "votes": [v.model_dump(mode="json") for v in snapshot.result.votes],
                "missing": snapshot.missing,
            }
        return result

    def _proxy_fields(self, stock_code: str = "") -> Dict[str, str]:
        """该股票实际生效的代理口径字段。

        规约里登记的是"静态代理清单"；但同一字段可能是实测拿到（如资金流走东财
        moneyflow 实测），这时不该按半权重计。因此优先看逐股记录的来源标记：
        来源以 proxy: 开头才算代理；实测来源则从代理清单里剔除。
        """
        static = self.spec.get("data_provenance") or {}
        proxies = {
            str(k): str(v)
            for k, v in (static.get("proxy_fields") or {}).items()
        }
        meta = self.stock_meta.get(stock_code) or {}
        source_fields = {
            "main_outflow_5d_ratio": "main_outflow_source",
            "dividend_yield": "dividend_source",
            "fcf": "fcf_source",
        }
        for field, source_key in source_fields.items():
            source = meta.get(source_key)
            if not source:
                continue
            text = str(source)
            if text.startswith("proxy:") or "代理" in text:
                proxies[field] = text
            else:
                proxies.pop(field, None)
        # 产业阶段输入里逐股登记的代理口径（合同负债/人工成本等）
        stage_proxies = meta.get("stage_proxy_fields") or []
        if isinstance(stage_proxies, str):
            stage_proxies = [stage_proxies]
        static_proxies = (self.spec.get("data_provenance") or {}).get("proxy_fields") or {}
        # 代理字段 -> 规约字段（完整度评估按规约字段名计）
        proxy_alias = {
            "labor_cost_growth": "headcount_growth",
            "prepaid_growth": "subscription_rev_growth",
        }
        for key in stage_proxies:
            key = str(key)
            proxies[key] = str(static_proxies.get(key) or "替代口径")
            alias = proxy_alias.get(key)
            if alias:
                proxies[alias] = str(static_proxies.get(alias) or proxies[key])
        return proxies

    # ===============================================================
    # 组合配置
    # ===============================================================
    def allocate(self, reports: List[Dict[str, Any]]) -> List[PortfolioAllocation]:
        """风险平价配置：权重 ∝ 1/波动率，贡献度归一化。"""
        if not reports:
            return []
        vols: List[float] = []
        for rep in reports:
            vol = rep.get("expected_volatility") or self.stock_meta.get(rep["ticker"], {}).get(
                "garch_vol_forecast"
            )
            if vol is None or (isinstance(vol, float) and math.isnan(vol)) or vol <= 0:
                vol = 0.25
            vols.append(float(vol))

        inv = [1.0 / v for v in vols]
        total = sum(inv)
        weights = [x / total for x in inv]

        # 组合波动率（等权相关性的简化估计）
        port_vol = math.sqrt(sum((w * v) ** 2 for w, v in zip(weights, vols)))
        allocations: List[PortfolioAllocation] = []
        for rep, w, v in zip(reports, weights, vols):
            contribution = (w * v) / port_vol if port_vol > 0 else 0.0
            allocations.append(
                PortfolioAllocation(
                    ticker=rep["ticker"],
                    weight=round(w, 4),
                    expected_volatility=round(v, 6),
                    risk_parity_contribution=round(contribution, 4),
                )
            )
        return allocations


__all__ = ["QuantPickerPipeline"]
