"""FastAPI 路由层：严格对齐 docs/delivery/api-contract.md。

约定：
- 所有错误统一为 {"error": {"code": "<machine_code>", "message": "<中文说明>"}}；
- 状态码只用 400 / 404 / 409 / 500；
- 只向前端暴露 configured:bool，MINIMAX_API_KEY 明文绝不出现在任何响应里；
- 本层不重复实现筛选口径，全部委托 quant_picker 内核。
"""

from __future__ import annotations

import csv
import io
import logging
import platform
import socket
import time
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from . import runner
from ..config import Settings, cache_dir, load_spec
from ..data.providers import ProviderRegistry

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api")


class Utf8JSONResponse(JSONResponse):
    """统一带 charset 的 JSON 响应（契约要求 application/json; charset=utf-8）。

    额外带 `Cache-Control: no-store`：看板是实时数据，浏览器不能缓存旧结果。
    """

    media_type = "application/json; charset=utf-8"

    def render(self, content: Any) -> bytes:
        return super().render(content)

    def init_headers(self, headers: Optional[Dict[str, str]] = None) -> None:
        super().init_headers(headers)
        self.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        self.headers["Pragma"] = "no-cache"


# 导出 CSV 的列（与看板报告表格一致）
CSV_HEADERS = [
    "代码",
    "名称",
    "结论",
    "置信度",
    "完整度",
    "置信度折减系数",
    "缺失字段",
    "买入下限",
    "买入上限",
    "卖出下限",
    "卖出上限",
    "止损",
    "阶段",
    "组合动作",
    "现价",
    "PE(TTM)",
    "PB",
    "负债率",
    "ROE(3年)",
    "股息率",
    "自由现金流",
    "总市值",
    "GARCH波动率",
    "申万一级",
    "行业",
    "德尔菲轮次",
    "共识度",
    "研究数",
    "投票数",
    "宏观缺失",
]


# ==========================================
# 错误与工具
# ==========================================
def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    """统一错误格式。"""
    return Utf8JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def _ok(payload: Any) -> JSONResponse:
    return Utf8JSONResponse(content=runner.jsonable(payload))


def _fmt(value: Any) -> str:
    """CSV 单元格：None -> 空串。"""
    if value is None:
        return ""
    if isinstance(value, float):
        if value != value:
            return ""
        return f"{value:.6g}"
    return str(value)


def _zone(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return None


# ==========================================
# 健康检查
# ==========================================
@router.get("/ping")
def ping() -> Dict[str, Any]:
    """轻量存活探针。"""
    return {"pong": True}


_probe_cache: Dict[str, Any] = {"ts": 0.0, "reachable": None, "latency_ms": None}
_PROBE_TTL = 300.0


def _probe_endpoint(base_url: str) -> Dict[str, Any]:
    """TCP 层可达性探测（5 分钟缓存），避免每次 /api/health 都打网络。"""
    now = time.time()
    if now - float(_probe_cache["ts"]) < _PROBE_TTL and _probe_cache["reachable"] is not None:
        return {"reachable": bool(_probe_cache["reachable"]), "latency_ms": _probe_cache["latency_ms"]}

    host = urlparse(base_url).hostname or ""
    port = urlparse(base_url).port or 443
    reachable = False
    latency: Optional[int] = None
    if host:
        start = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=3):
                reachable = True
        except Exception as exc:  # noqa: BLE001
            log.debug("LLM 端点探测失败 %s: %s", host, exc)
        latency = int((time.perf_counter() - start) * 1000)
    _probe_cache.update({"ts": now, "reachable": reachable, "latency_ms": latency})
    return {"reachable": reachable, "latency_ms": latency}


@router.get("/health")
def health() -> Dict[str, Any]:
    """服务健康：只暴露 configured:bool，绝不回传密钥明文。"""
    settings = Settings.from_env()
    observed = runner.llm_state()
    if observed.get("reachable") is not None:
        llm_reachable = bool(observed["reachable"])
        latency = observed.get("latency_ms")
    else:
        probe = _probe_endpoint(settings.minimax_api_base)
        llm_reachable = bool(probe["reachable"])
        latency = probe["latency_ms"]

    latest = runner.get_latest_result()
    market_date = ""
    if latest and latest.get("generated_at"):
        market_date = str(latest["generated_at"])[:10]
    else:
        market_date = datetime.now().strftime("%Y-%m-%d")

    from .. import __version__

    return {
        "status": "ok",
        "version": __version__,
        "python": platform.python_version(),
        "market": settings.market,
        "llm": {
            "configured": bool(settings.minimax_api_key),
            "reachable": llm_reachable,
            "model": settings.minimax_model,
            "latency_ms": latency,
        },
        "cache_dir": str(cache_dir()),
        "market_date": market_date,
    }


# ==========================================
# 数据源
# ==========================================
def _channel(registry: ProviderRegistry, order: List[str], table: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for name in order:
        provider = table.get(name)
        if provider is None:
            continue
        try:
            available = bool(provider.is_available())
        except Exception as exc:  # noqa: BLE001
            log.debug("provider 可用性检查失败 %s: %s", name, exc)
            available = False
        out.append({"name": name, "available": available})
    return out


@router.get("/sources")
def sources() -> Dict[str, Any]:
    """数据源可达性：只做本地可用性判断，不拉行情（秒回）。"""
    settings = Settings.from_env()
    registry = ProviderRegistry(settings)

    realtime = _channel(registry, registry.REALTIME_ORDER, registry._realtime)
    history = _channel(registry, registry.HISTORY_ORDER, registry._history)
    fundamentals = _channel(registry, registry.FUNDAMENTALS_ORDER, registry._fundamentals)
    macro = _channel(registry, registry.MACRO_ORDER, registry._macro)

    notes: List[str] = []
    unavailable = {
        item["name"] for item in (realtime + history + fundamentals + macro) if not item["available"]
    }
    if "AlphaFeed" in unavailable or "TickFlow" in unavailable:
        notes.append(
            "AlphaFeed / TickFlow 为专有通道，未安装适配器：实时行情自动降级到 Hengsheng / akshare，不影响选股口径。"
        )
    if "Hengsheng" in unavailable:
        notes.append(
            "Hengsheng 连接器不可用（mcode-tools 不在 PATH）：实时价与日线历史回落到 akshare/baostock，稳定性略降。"
        )
    if "Tushare Pro" in unavailable:
        notes.append(
            "Tushare Pro 未配置 token：全市场 PE/市值快照与部分财务字段缺失，已回落到 akshare（百度估值 + 新浪财务摘要）。"
        )
    if "Baostock" in unavailable:
        notes.append("Baostock 未安装：历史行情备援通道减少，历史数据主要依赖 Hengsheng / akshare。")
    if "tradingview" in unavailable:
        notes.append("tradingview 未安装适配器：宏观备用通道不可用，主通道已覆盖 US10Y / GPR / 欧元区利差。")
    if "fred" in unavailable:
        notes.append(
            "FRED 不可用：US10Y（美国 10 年期国债收益率）改走 akshare 中债美债通道；"
            "两条通道都拿不到时折现率校准会跳过并记入 macro_missing。"
        )
    else:
        notes.append(
            "FRED 为 US10Y 的备用通道：网络超时或被墙时自动回落到 akshare 中债美债，"
            "再取不到才跳过折现率校准（不猜测数值），缺失项见运行结果的 macro_missing。"
        )
    notes.append(
        "GPR 走 Caldara-Iacoviello 官方月度指数、欧元区利差走 ECB IRS（都是公开源）；"
        "DOUGHCON 哨兵无公开源，用 GPR 跳升做代理（显式标注 source=proxy:*）；"
        "华强北现货无公开源，对应校准按铁律跳过并写进 macro_warnings。"
    )

    latest = runner.get_latest_result()
    if latest:
        missing = (latest.get("summary") or {}).get("macro_missing") or []
        if missing:
            notes.append(f"最近一次运行缺失宏观指标：{', '.join(str(x) for x in missing)}（相关校准已跳过）。")

    return {
        "realtime": realtime,
        "history": history,
        "fundamentals": fundamentals,
        "macro": macro,
        "notes": notes,
    }


# ==========================================
# 规约
# ==========================================
def _rules_to_list(rules: Any) -> List[str]:
    """把 YAML 里的 rules（列表或字典）统一成字符串列表。"""
    if rules is None:
        return []
    if isinstance(rules, str):
        return [rules]
    if isinstance(rules, (list, tuple)):
        return [str(item) for item in rules]
    if isinstance(rules, dict):
        out: List[str] = []
        for key, value in rules.items():
            if isinstance(value, (dict, list)):
                import json as _json

                out.append(f"{key}: {_json.dumps(value, ensure_ascii=False)}")
            else:
                out.append(f"{key}: {value}")
        return out
    return [str(rules)]


@router.get("/spec")
def spec() -> Dict[str, Any]:
    """规约摘要：直接读 config/agent_spec.yaml，只读不改。"""
    data = load_spec()
    engine = data.get("screener_engine") or {}
    stage1 = engine.get("stage_1_quant_filter") or {}
    stage1_rules = stage1.get("rules") or {}
    thresholds = engine.get("thresholds") or {}
    scoring_weights = stage1_rules.get("scoring_weights") or {}
    iron_rules = (data.get("system_meta") or {}).get("iron_rules") or []

    stages = [
        {
            "stage": 1,
            "name": "Stage1 量化粗筛",
            "rules": _rules_to_list(stage1_rules),
        },
        {
            "stage": 2,
            "name": "Stage2 宏观过滤",
            "rules": _rules_to_list((engine.get("stage_2_macro_filter") or {}).get("rules")),
        },
        {
            "stage": 3,
            "name": "Stage3 技术过滤",
            "rules": _rules_to_list((engine.get("stage_3_technical_filter") or {}).get("rules")),
        },
    ]

    indicators: List[Dict[str, Any]] = []
    macro_calibration = data.get("macro_calibration") or {}
    for name, node in (macro_calibration.get("indicators") or {}).items():
        node = node or {}
        indicators.append(
            {
                "name": name,
                "condition": node.get("condition", ""),
                "action": node.get("action", {}),
            }
        )

    return {
        "iron_rules": list(iron_rules),
        "thresholds": thresholds,
        "scoring_weights": scoring_weights,
        "stages": stages,
        "indicators": indicators,
        # 攻防自适应（MODULE 7）：状态路由 / 风险预算 / 对冲 / CPPI
        "seat_routing": data.get("seat_routing") or {},
        "regime_budget": data.get("regime") or {},
        "hedge": data.get("hedge") or {},
        "cppi": data.get("cppi") or {},
        "synthesis": data.get("synthesis") or {},
        "thresholds_by_regime": engine.get("thresholds_by_regime") or {},
        # 攻/防两套筛子：Stage1 打分权重 / Stage2 宏观规则
        "scoring_weights_by_regime": engine.get("scoring_weights_by_regime") or {},
        "stage2_rules_by_regime": engine.get("stage2_rules_by_regime") or {},
    }


# ==========================================
# 选股任务
# ==========================================
class RunRequest(BaseModel):
    """POST /api/run 请求体。"""

    market: str = "cn"
    top: int = 10
    enrich_limit: int = 200
    deep_dive: bool = True
    us10y: Optional[float] = None
    # 用户自带策略：作为第 4 道关卡接进选股流水线
    strategy_id: Optional[int] = None
    strategy_mode: str = "filter"
    # 市场状态：None = 自动探测；指定则覆盖（决定 Stage3 阈值与席位路由）
    regime_state: Optional[str] = None


@router.post("/run")
def create_run(payload: RunRequest) -> Response:
    """启动选股任务：立刻返回 202 + task_id，任务在后台线程执行。"""
    if payload.market != "cn":
        return error_response(
            400,
            "invalid_params",
            f"当前数据链路只覆盖沪深 A 股，market 仅支持 cn（收到 {payload.market}）",
        )
    if not 1 <= payload.top <= 50:
        return error_response(400, "invalid_params", f"top 越界：{payload.top}（允许 1..50）")
    if not 1 <= payload.enrich_limit <= 600:
        return error_response(
            400, "invalid_params", f"enrich_limit 越界：{payload.enrich_limit}（允许 1..600）"
        )
    if payload.us10y is not None and not 0 <= payload.us10y <= 100:
        return error_response(
            400, "invalid_params", f"us10y 越界：{payload.us10y}（允许 0..100，小数口径 0.0425 = 4.25%）"
        )
    if payload.strategy_mode not in ("filter", "weight", "off"):
        return error_response(
            400,
            "invalid_params",
            f"strategy_mode 只能是 filter / weight / off（收到 {payload.strategy_mode}）",
        )
    if payload.strategy_id is not None and payload.strategy_mode == "off":
        return error_response(
            400, "invalid_params", "选择了用户策略就不能把 strategy_mode 设为 off"
        )
    if payload.regime_state is not None and payload.regime_state not in (
        "OFFENSIVE",
        "CAUTIOUS_OFFENSIVE",
        "CAUTIOUS_DEFENSIVE",
        "DEFENSIVE",
    ):
        return error_response(
            400,
            "invalid_params",
            "regime_state 只能是 OFFENSIVE / CAUTIOUS_OFFENSIVE / CAUTIOUS_DEFENSIVE / DEFENSIVE",
        )

    params = runner.RunParams(
        market=payload.market,
        top=payload.top,
        enrich_limit=payload.enrich_limit,
        deep_dive=bool(payload.deep_dive),
        us10y=payload.us10y,
        strategy_id=payload.strategy_id,
        strategy_mode=payload.strategy_mode,
        regime_state=payload.regime_state,
    )
    try:
        task_id = runner.start_run(params)
    except runner.RunInProgress as exc:
        return error_response(
            409,
            "run_in_progress",
            f"已有选股任务在运行（task_id={exc.task_id}，当前阶段：{exc.stage or '未知'}）",
        )
    return Utf8JSONResponse(status_code=202, content={"task_id": task_id, "status": "queued"})


@router.get("/run/{task_id}")
def get_run(task_id: str) -> Response:
    """任务状态与进度。"""
    task = runner.get_task(task_id)
    if task is None:
        return error_response(404, "task_not_found", f"任务 {task_id} 不存在")
    return _ok(task)


@router.get("/run/{task_id}/result")
def get_run_result(task_id: str) -> Response:
    """任务结果（未完成返回 409）。"""
    task = runner.get_task(task_id)
    if task is None:
        latest = runner.get_latest_result()
        if latest and str(latest.get("task_id")) == task_id:
            return _ok(latest)
        return error_response(404, "task_not_found", f"任务 {task_id} 不存在")
    if task.get("status") != "done":
        return error_response(
            409,
            "run_not_finished",
            f"任务 {task_id} 尚未完成（状态：{task.get('status')}，阶段：{task.get('stage')}）",
        )
    payload = runner.get_task_result(task_id)
    if payload is None:
        return error_response(404, "task_not_found", f"任务 {task_id} 的结果已失效")
    return _ok(payload)


@router.get("/latest")
def latest() -> Response:
    """最近一次结果（进程重启后从 last_run.json 读）。"""
    payload = runner.get_latest_result()
    if not payload:
        return error_response(404, "no_result", "尚无任何选股结果，请先执行 POST /api/run")
    return _ok(payload)


@router.get("/regime")
def regime() -> Response:
    """当前市场状态（确定性计算：ERP + 趋势 + 波动率三票 + 否决 + 滞回）。

    前端用它渲染顶部「市场态势条」；LLM 不得覆盖这里的状态。
    """
    return _ok(runner.current_regime())


@router.get("/seats")
def seats() -> Response:
    """六个席位的契约（人格、方法、偏见、失败模式、状态约束）。

    真相源是 ``config/seats/*.md``；这里只做结构化读取，不改写。
    """
    try:
        from ..analysis.seats import loader as seat_loader

        specs = seat_loader.load_all()
        return _ok(
            {
                "seats": [specs[key].public() for key in sorted(specs)],
                "source": "config/seats/*.md",
            }
        )
    except Exception as exc:  # noqa: BLE001
        return error_response(
            500, "seats_unavailable", f"席位契约读取失败：{str(exc)[:160]}"
        )


@router.get("/stock/{code}")
def stock(code: str) -> Response:
    """单股详情：从最近一次结果里取。"""
    detail = runner.find_stock(code)
    if detail is None:
        return error_response(
            404, "stock_not_found", f"代码 {code} 不在最近一次选股结果中"
        )
    return _ok(detail)


class SeatTaskRequest(BaseModel):
    """POST /api/stock/{code}/attack-defense 请求体。"""

    stage_context: int = 1


@router.post("/stock/{code}/attack-defense")
def attack_defense(code: str, payload: SeatTaskRequest) -> Response:
    """启动单股攻防重研（15 研究 + 按 regime 路由的席位 + 跨包合成）。

    席位链路要跑几十秒到几分钟，因此走后台任务：返回 202 + task_id，
    用 ``GET /api/run/{task_id}`` 轮询（``kind="seats"``）。
    """
    task_id = runner.start_seat_task(code, int(payload.stage_context))
    return _ok({"task_id": task_id, "kind": "seats", "code": code})


def _report_row(report: Dict[str, Any]) -> List[str]:
    metrics = report.get("metrics") or {}
    delphi = report.get("delphi") or {}
    stage_detail = report.get("stage_detail") or {}
    dq = report.get("data_quality") or {}
    missing = dq.get("missing") or []
    missing_names = "、".join(
        str(item.get("name") or item.get("key") or "") for item in missing if isinstance(item, dict)
    )
    if not missing_names and missing:
        missing_names = "、".join(str(item) for item in missing)
    return [
        _fmt(report.get("ticker")),
        _fmt(report.get("name")),
        _fmt(report.get("final_judgment")),
        _fmt(report.get("final_confidence")),
        _fmt(dq.get("completeness")),
        _fmt(dq.get("factor")),
        missing_names,
        _fmt(_zone(report.get("buy_zone"), "low")),
        _fmt(_zone(report.get("buy_zone"), "high")),
        _fmt(_zone(report.get("sell_zone"), "low")),
        _fmt(_zone(report.get("sell_zone"), "high")),
        _fmt(report.get("stop_loss")),
        _fmt(stage_detail.get("stage_id", report.get("stage_id"))),
        _fmt(report.get("portfolio_action")),
        _fmt(metrics.get("price")),
        _fmt(metrics.get("pe_ttm")),
        _fmt(metrics.get("pb")),
        _fmt(metrics.get("debt_ratio")),
        _fmt(metrics.get("roe_3yr")),
        _fmt(metrics.get("dividend_yield")),
        _fmt(metrics.get("fcf")),
        _fmt(metrics.get("total_mv")),
        _fmt(metrics.get("garch_vol_forecast")),
        _fmt(metrics.get("sw_l1")),
        _fmt(metrics.get("industry")),
        _fmt(delphi.get("rounds")),
        _fmt(delphi.get("consensus_score")),
        _fmt(delphi.get("research_count")),
        _fmt(delphi.get("vote_count")),
        ", ".join(str(x) for x in (report.get("macro_missing") or [])),
    ]


@router.get("/run/{task_id}/export.csv")
def export_csv(task_id: str) -> Response:
    """导出 CSV（列 = 报告表格列）。"""
    task = runner.get_task(task_id)
    payload: Optional[Dict[str, Any]] = None
    if task is not None:
        if task.get("status") != "done":
            return error_response(
                409,
                "run_not_finished",
                f"任务 {task_id} 尚未完成（状态：{task.get('status')}，阶段：{task.get('stage')}）",
            )
        payload = runner.get_task_result(task_id)
    else:
        latest_payload = runner.get_latest_result()
        if latest_payload and str(latest_payload.get("task_id")) == task_id:
            payload = latest_payload
        else:
            return error_response(404, "task_not_found", f"任务 {task_id} 不存在")
    if payload is None:
        return error_response(404, "task_not_found", f"任务 {task_id} 的结果已失效")

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_HEADERS)
    for report in payload.get("reports") or []:
        writer.writerow(_report_row(report))

    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="quant_picker_{task_id}.csv"'
        },
    )


__all__ = ["router"]
