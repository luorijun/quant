"""包内 CLI 实现（screen / live-check / llm-check / mcp）。

打包后 `quant-picker <command>` 与 `python -m quant_picker <command>` 都走这里。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config import Settings


# ==========================================
# screen
# ==========================================
def _fmt(value: Any, width: int) -> str:
    if value is None:
        return "-".rjust(width)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)[:width].rjust(width)
    if abs(number) < 1:
        return f"{number:.1%}".rjust(width)
    return f"{number:.2f}".rjust(width)


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


async def _screen(args: argparse.Namespace) -> Dict[str, Any]:
    from .pipeline import QuantPickerPipeline

    pipeline = QuantPickerPipeline()

    regime_state: Optional[str] = args.regime
    if args.synthetic:
        from .synthetic import OfflineRouter, build_synthetic_histories, build_synthetic_universe

        regime_state = regime_state or "DEFENSIVE"
        pipeline.universe = build_synthetic_universe(pipeline.spec)
        all_codes = pipeline.universe["code"].tolist()
        pipeline.histories_override = build_synthetic_histories(all_codes)
        from .schemas import MacroSnapshot

        pipeline.macro_override = MacroSnapshot(
            us10y=0.052, gpr_percentile=72.0, eu_spread_bp=160.0, missing=[]
        )
        pipeline.fundamentals_override = {
            code: {
                "industry": "半导体" if idx % 3 == 0 else "软件开发",
                "revenue": 1000.0,
                "capex": 300.0 if idx % 5 == 0 else 50.0,
                "fcf": 120.0,
                "rev_growth": 0.18,
                "headcount_growth": 0.09,
                "outcome_based_rev": 35.0,
            }
            for idx, code in enumerate(all_codes)
        }
        pipeline.router = OfflineRouter(pipeline.settings, pipeline.spec)
        pipeline.delphi.router = pipeline.router
        print(f"[离线模式] 使用合成数据 (regime={regime_state})，不发起任何网络/LLM 请求")

    screen = pipeline.screen(
        market=args.market,
        enrich_limit=args.enrich_limit,
        regime_state=regime_state,
    )
    print("\n===== 漏斗结果 =====")
    for note in screen.get("notes", []):
        print(f"  · {note}")
    print(f"  股票池: {screen.get('stage1')} -> {screen.get('stage2')} -> {screen.get('stage3')}")
    codes: List[str] = screen.get("codes", [])[: args.top]
    print(f"  Top{len(codes)}: {codes}")

    if args.skip_deep_dive or not codes:
        return {"screen": screen, "reports": [], "allocations": []}

    semaphore = asyncio.Semaphore(max(1, args.deep_workers))

    async def _one(code: str) -> Dict[str, Any]:
        async with semaphore:
            stage = pipeline.classify(code)
            report = await pipeline.deep_dive(
                code, stage.get("stage_id"), regime_state=screen.get("regime_state")
            )
            report["stage_detail"] = stage
            return report

    reports: List[Dict[str, Any]] = []
    for code in codes:
        report = await _one(code)
        reports.append(report)
        stage = report["stage_detail"]
        zone = report.get("buy_zone")
        sell_zone = report.get("sell_zone")
        stage_txt = f"Stage{stage['stage_id']}" if stage.get("stage_id") is not None else "未归类"
        buy_txt = f"[{zone['low']}, {zone['high']}]" if zone else "无"
        sell_txt = f"[{sell_zone['low']}, {sell_zone['high']}]" if sell_zone else "无"
        delphi = report.get("delphi", {})
        print(
            f"\n  [{code}] 阶段 = {stage_txt} (confidence={stage['confidence']})"
            f" | 德尔菲 {delphi.get('rounds', 0)} 轮 共识 {delphi.get('consensus_score', 0):.2f}"
            f" ({delphi.get('research_count', 0)}研究/{delphi.get('vote_count', 0)}席位)"
        )
        print(
            f"      结论={report['final_judgment']} 置信度={report['final_confidence']} "
            f"买入区={buy_txt} 卖出区={sell_txt} 止损={report.get('stop_loss') or '无'}"
        )
        for warn in report.get("macro_warnings", [])[:4]:
            print(f"      ⚠ {warn}")
        if args.out:
            _write_json(Path(args.out), {"screen": screen, "reports": reports, "allocations": []})

    print("\n===== 关键指标汇总 =====")
    header = (
        f"{'代码':<8}{'名称':<10}{'现价':>9}{'PE':>8}{'PB':>7}{'负债率':>8}{'ROE3Y':>8}"
        f"{'GARCHσ':>8}  行业"
    )
    print(header)
    print("-" * len(header))
    for code in codes:
        meta = pipeline.stock_meta.get(code, {})
        name = str(meta.get("name") or "")[:8]
        print(
            f"{code:<8}{name:<10}"
            f"{_fmt(meta.get('price'), 9)}"
            f"{_fmt(meta.get('pe_ttm'), 8)}"
            f"{_fmt(meta.get('pb'), 7)}"
            f"{_fmt(meta.get('debt_ratio'), 8)}"
            f"{_fmt(meta.get('roe_3yr'), 8)}"
            f"{_fmt(meta.get('garch_vol_forecast'), 8)}"
            f"  {meta.get('sw_l1') or meta.get('industry') or ''}"
        )

    allocations = pipeline.allocate(reports)
    print("\n===== 组合配置 =====")
    for alloc in allocations:
        print(
            f"  {alloc.ticker}: 权重 {alloc.weight:.2%} | 预期波动 {alloc.expected_volatility:.2%} "
            f"| 风险贡献 {alloc.risk_parity_contribution:.2%}"
        )

    return {
        "screen": screen,
        "reports": reports,
        "allocations": [a.model_dump() for a in allocations],
    }


def cmd_screen(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="quant-picker screen", description="跑完整选股流程")
    parser.add_argument("--market", default="cn", help="市场：cn | hk | us")
    parser.add_argument("--top", type=int, default=10, help="最终保留数量")
    parser.add_argument("--enrich-limit", type=int, default=500, help="基本面补全额度（越大候选池越宽）")
    parser.add_argument("--synthetic", action="store_true", help="使用合成数据离线跑通全流程")
    parser.add_argument(
        "--regime",
        default=None,
        choices=["OFFENSIVE", "CAUTIOUS_OFFENSIVE", "CAUTIOUS_DEFENSIVE", "DEFENSIVE"],
        help="显式指定攻防状态（不传则自动探测，--synthetic 默认 DEFENSIVE）",
    )
    parser.add_argument("--skip-deep-dive", action="store_true", help="只跑漏斗")
    parser.add_argument("--deep-workers", type=int, default=3, help="深度尽调并发数")
    parser.add_argument("--out", default="", help="报告输出 JSON 路径")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)

    from .config import load_dotenv_if_present  # noqa: PLC0415
    from .logging_setup import configure_logging  # noqa: PLC0415

    load_dotenv_if_present()
    configure_logging("screen", level=args.log_level)
    payload = asyncio.run(_screen(args))
    if args.out:
        out_path = Path(args.out)
        payload.setdefault("allocations", [])
        _write_json(out_path, payload)
        print(f"\n报告已写入: {out_path}")
    return 0


# ==========================================
# live-check
# ==========================================
def _timed(label: str, func: Callable[[], Any]) -> Any:
    start = time.perf_counter()
    result = func()
    print(f"  [{time.perf_counter() - start:6.1f}s] {label}")
    return result


def cmd_live_check(argv: Optional[List[str]] = None) -> int:
    from .data.providers import ProviderRegistry
    from .data.universe import build_universe
    from .macro.indicators import collect_macro_snapshot
    from .screener.stage1_quant import stage1_quant_filter
    from .screener.stage2_macro import stage2_macro_filter
    from .screener.stage3_technical import stage3_technical_filter

    parser = argparse.ArgumentParser(prog="quant-picker live-check", description="实盘链路体检")
    parser.add_argument("--quick", action="store_true", help="只测数据源可达性")
    parser.add_argument("--limit", type=int, default=20, help="体检阶段使用的股票数")
    parser.add_argument("--enrich-limit", type=int, default=3, help="基本面补全额度")
    parser.add_argument("--log-level", default="WARNING")
    args = parser.parse_args(argv)

    logging.basicConfig(level=args.log_level, format="%(levelname)s %(name)s: %(message)s")

    settings = Settings.from_env()
    registry = ProviderRegistry(settings)

    print("=== 1) 数据源可用性 ===")
    print("  实时通道:", [(n, registry._realtime[n].is_available()) for n in registry.REALTIME_ORDER])
    print("  历史通道:", [(n, registry._history[n].is_available()) for n in registry.HISTORY_ORDER])
    print(
        "  财务通道:",
        [(n, registry._fundamentals[n].is_available()) for n in registry.FUNDAMENTALS_ORDER],
    )

    print("\n=== 2) 单只实时价 ===")
    quote = _timed("get_realtime_quote('600519')", lambda: registry.get_realtime_quote("600519"))
    if quote:
        print(
            f"    价格={quote.price} 来源={quote.source} 交易日={quote.extra.get('dataDate')} "
            f"收盘确认={quote.extra.get('isFinal')}"
        )
    else:
        print("    ⚠ 所有实时通道均失败")

    print("\n=== 3) 单只历史日线 ===")
    hist = _timed("get_history('600519')", lambda: registry.get_history("600519"))
    if hist is not None:
        print(f"    行数={len(hist)} 区间={hist['date'].min().date()}~{hist['date'].max().date()}")
    else:
        print("    ⚠ 所有历史通道均失败")

    print("\n=== 4) 宏观快照 ===")
    macro = _timed("collect_macro_snapshot()", lambda: collect_macro_snapshot(settings, registry))
    print(f"    us10y={macro.us10y} gpr分位={macro.gpr_percentile} 缺失={macro.missing}")

    if args.quick:
        return 0

    from .pipeline import QuantPickerPipeline

    print("\n=== 5) 全市场股票池 ===")
    pipeline = QuantPickerPipeline(settings=settings, registry=registry)
    universe = _timed(
        "build_universe()",
        lambda: build_universe(
            market=settings.market,
            enrich_limit=args.enrich_limit,
            registry=registry,
            spec=pipeline.spec,
        ),
    )
    print(f"    股票池规模={len(universe) if universe is not None else 0}")

    print("\n=== 6) Stage1 / Stage2 ===")
    stage1 = _timed("stage1_quant_filter()", lambda: stage1_quant_filter(universe, pipeline.spec)[0])
    print(f"    Stage1 -> {len(stage1)} 只")
    stage2 = _timed(
        "stage2_macro_filter()", lambda: stage2_macro_filter(stage1, macro, pipeline.spec)[0]
    )
    print(f"    Stage2 -> {len(stage2)} 只")

    print("\n=== 7) Stage3（并发拉历史行情）===")
    codes = stage2["code"].tolist()[: args.limit]
    histories = _timed(f"拉取 {len(codes)} 只历史行情", lambda: pipeline._load_histories(codes))
    print(f"    成功 {len(histories)}/{len(codes)}")
    flows = {
        str(row["code"]): row.get("main_outflow_5d_ratio")
        for _, row in stage2.iterrows()
        if row.get("main_outflow_5d_ratio") is not None
    }
    stage3 = _timed(
        "stage3_technical_filter()",
        lambda: stage3_technical_filter(stage2, histories, flows, pipeline.spec)[0],
    )
    print(f"    Stage3 -> {len(stage3)} 只：{stage3['code'].tolist() if len(stage3) else []}")
    return 0


# ==========================================
# llm-check
# ==========================================
def cmd_llm_check(argv: Optional[List[str]] = None) -> int:
    from .llm.router import LLMRouter

    parser = argparse.ArgumentParser(prog="quant-picker llm-check", description="LLM 连通性测试")
    parser.add_argument("--log-level", default="WARNING")
    args = parser.parse_args(argv)

    logging.basicConfig(level=args.log_level)

    settings = Settings.from_env()
    print("base =", settings.minimax_api_base)
    print("model =", settings.minimax_model)
    print("key 已配置 =", bool(settings.minimax_api_key))

    router = LLMRouter(settings)
    messages = [
        {"role": "system", "content": "你是连通性测试助手，只输出 JSON 对象。"},
        {"role": "user", "content": '返回 {"ok": true, "note": "连通性测试"}'},
    ]
    start = time.time()
    try:
        data, decision = router.complete_json(messages, "research_agents", 512, 0.1)
        print(f"LLM 调用成功（{time.time() - start:.1f}s）: {data}")
        print("路由决策:", decision.matched_rule, decision.thinking, decision.output_config)
        print("路由备注:", decision.notes)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"LLM 调用失败（{time.time() - start:.1f}s）: {type(exc).__name__}: {str(exc)[:400]}")
        return 1


# ==========================================
# 入口
# ==========================================
COMMANDS = {
    "screen": cmd_screen,
    "live-check": cmd_live_check,
    "llm-check": cmd_llm_check,
}


def cmd_web(argv: Optional[List[str]] = None) -> int:
    """启动本地 Web 看板。"""
    from .web.server import main as web_main

    return web_main(argv)


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(
            "用法: quant-picker <command> [options]\n\n"
            "  screen       跑完整选股流程\n"
            "  live-check   实盘体检（分段计时 + 数据源可达性）\n"
            "  llm-check    LLM 连通性测试\n"
            "  web          启动本地 Web 看板（默认 127.0.0.1:8848）\n"
            "  mcp          启动 MCP 服务器（stdio）\n"
        )
        return 0

    command, rest = argv[0], argv[1:]
    if command == "mcp":
        from .tools.server import main as mcp_main

        mcp_main()
        return 0
    if command == "web":
        return cmd_web(rest)
    if command not in COMMANDS:
        print(f"未知命令: {command}", file=sys.stderr)
        return 2
    return COMMANDS[command](rest)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
