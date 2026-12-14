"""选股任务编排：后台线程执行 + 内存进度 store + 结果落盘。

职责边界：
- 只调用 quant_picker 内核（QuantPickerPipeline），不重复实现筛选/打分口径；
- 同一时刻只允许一个 run（模块级 RUNNING_TASK_ID），并发提交由 api 层转 409；
- 进度写入内存 store（task_id -> 状态/阶段/百分比），进程重启后状态丢失属预期；
- 结果原子写入 <cache_dir>/last_run.json（默认 D:\\ai\\cache\\last_run.json），
  供 /api/latest 与单股详情在进程重启后仍可读。

安全约束：MINIMAX_API_KEY 只以 configured:bool 的形式出现在日志/响应里，
任何异常信息在落盘前都会经过 _sanitize 清洗。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..app.runtime import normalize_symbol
from ..config import Settings, cache_dir, load_spec
from ..errors import AuthError, DataRateLimitError, QuantPickerError
from ..pipeline import QuantPickerPipeline

log = logging.getLogger(__name__)

# ==========================================
# 阶段文案（前端进度条按这些文案展示）
# ==========================================
STAGE_QUEUED = "排队中"
STAGE_PREPARE = "准备数据源"
STAGE1 = "Stage1 量化粗筛"
STAGE2 = "Stage2 宏观过滤"
STAGE3 = "Stage3 技术过滤"
STAGE_CLASSIFY = "阶段分类"
STAGE_DELPHI = "德尔菲重研"
STAGE_CALIBRATION = "宏观校准"
STAGE_ALLOC = "组合配置"
STAGE_DONE = "完成"

# 单股报告里允许出现的指标键（契约 GET /api/stock/{code} 的 metrics 字段）
STOCK_METRIC_KEYS = (
    "price",
    "pe_ttm",
    "pb",
    "debt_ratio",
    "goodwill_to_equity",
    "roe_3yr",
    "garch_vol_forecast",
    "sw_l1",
    "ma200",
    "main_outflow_5d_ratio",
    "list_date",
    "list_days",
    "dividend_yield",
    "fcf",
    "total_mv",
    "rev_growth",
    "revenue",
    "industry",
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
    "stage_report_period",
)

# ==========================================
# 内存态
# ==========================================
TASK_STORE: Dict[str, Dict[str, Any]] = {}
_STORE_LOCK = threading.RLock()
RUNNING_TASK_ID: Optional[str] = None

# LLM 可达性观测（由运行任务回填；/api/health 优先使用真实调用结果）
_LLM_STATE: Dict[str, Any] = {"reachable": None, "latency_ms": None, "observed_at": 0.0}

_MAX_TASKS = 50


class RunInProgress(RuntimeError):
    """已有选股任务在运行。"""

    def __init__(self, task_id: str, stage: str, message: str) -> None:
        super().__init__(f"已有选股任务在运行：{task_id}（{stage}）")
        self.task_id = task_id
        self.stage = stage
        self.message = message


@dataclass
class RunParams:
    """一次选股任务的参数。"""

    market: str = "cn"
    top: int = 10
    enrich_limit: int = 200
    deep_dive: bool = True
    us10y: Optional[float] = None
    # 用户策略：作为第 4 道关卡接进选股流水线
    strategy_id: Optional[int] = None
    strategy_mode: str = "filter"
    # 攻防火控：手动指定市场状态（None = 自动探测）。
    # 状态决定 Stage3 阈值与后续席位路由；指定值必须是四态之一。
    regime_state: Optional[str] = None
    notes: List[str] = field(default_factory=list)

    def public(self) -> Dict[str, Any]:
        return {
            "market": self.market,
            "top": self.top,
            "enrich_limit": self.enrich_limit,
            "deep_dive": self.deep_dive,
            "us10y": self.us10y,
            "strategy_id": self.strategy_id,
            "strategy_mode": self.strategy_mode,
            "regime_state": self.regime_state,
        }


# ==========================================
# 工具函数
# ==========================================
def jsonable(value: Any) -> Any:
    """把 numpy / pandas 类型转成可 JSON 序列化的原生类型；NaN/Inf 统一为 None。

    内核的 stock_meta 来自 pandas 行，值可能是 numpy.float64；
    标准 json 编码器无法直接序列化，这里统一清洗一次。
    """
    if value is None:
        return None
    if isinstance(value, str):
        # pandas 的缺失值有时会以字符串形式出现（"nan"/"NaT"/"<NA>"），统一成 None
        if value.strip() in {"nan", "NaN", "NaT", "<NA>", "None"}:
            return None
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return float(value)
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if value.__class__.__name__ == "NAType":  # pandas.NA
        return None
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return jsonable(item())
        except Exception:  # noqa: BLE001
            pass
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        try:
            return jsonable(tolist())
        except Exception:  # noqa: BLE001
            pass
    return str(value)


def result_path() -> Path:
    """最近一次结果落盘路径（默认 <cache_dir>/last_run.json）。"""
    override = os.environ.get("QUANT_LAST_RUN_PATH")
    if override:
        return Path(override)
    return Path(cache_dir()) / "last_run.json"


def _count(value: Any) -> int:
    """内核在早退分支会返回列表，正常分支返回整数。"""
    if isinstance(value, (list, tuple, set)):
        return len(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _sanitize(text: Any, settings: Optional[Settings] = None) -> str:
    """清洗可能包含密钥的异常/日志文本。"""
    out = str(text)
    key = getattr(settings, "minimax_api_key", "") if settings else ""
    if key:
        out = out.replace(key, "***")
    return out[:500]


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _prune_store() -> None:
    """限制内存 store 体积：优先丢弃最旧的已结束任务。"""
    if len(TASK_STORE) <= _MAX_TASKS:
        return
    finished = [
        key
        for key, value in TASK_STORE.items()
        if value.get("status") in ("done", "error") and key != RUNNING_TASK_ID
    ]
    for key in finished[: max(0, len(TASK_STORE) - _MAX_TASKS)]:
        TASK_STORE.pop(key, None)


# ==========================================
# 进度 store
# ==========================================
def _update(task_id: str, **fields: Any) -> None:
    with _STORE_LOCK:
        task = TASK_STORE.get(task_id)
        if task is None:
            return
        task.update(fields)


def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    """返回任务状态（对外字段视图）。"""
    with _STORE_LOCK:
        task = TASK_STORE.get(task_id)
        if task is None:
            return None
        return _task_view(task)


def _task_view(task: Dict[str, Any]) -> Dict[str, Any]:
    started = task.get("started_at")
    finished = task.get("finished_at")
    elapsed: Optional[float] = None
    if started:
        try:
            begin = datetime.fromisoformat(started)
            end = datetime.fromisoformat(finished) if finished else datetime.now()
            elapsed = round((end - begin).total_seconds(), 2)
        except ValueError:
            elapsed = None
    view: Dict[str, Any] = {
        "task_id": task.get("task_id"),
        "kind": task.get("kind", "screen"),
        "status": task.get("status"),
        "stage": task.get("stage"),
        "message": task.get("message"),
        "pct": task.get("pct"),
        "started_at": started,
        "finished_at": finished,
        "elapsed_s": elapsed,
        "result_ready": task.get("status") == "done",
    }
    if task.get("error"):
        view["error"] = task["error"]
    return view


def get_task_result(task_id: str) -> Optional[Dict[str, Any]]:
    """返回已完成任务的完整结果。"""
    with _STORE_LOCK:
        task = TASK_STORE.get(task_id)
        if task is None or task.get("status") != "done":
            return None
        return jsonable(task.get("result"))


def llm_state() -> Dict[str, Any]:
    """最近一次观测到的 LLM 可达性（由运行任务回填）。"""
    with _STORE_LOCK:
        return dict(_LLM_STATE)


# ==========================================
# 市场状态（regime）
# ==========================================
_REGIME_CACHE: Dict[str, Any] = {"at": 0.0, "payload": None}
_REGIME_TTL = 300.0  # 5 分钟；底层行情缓存 TTL 是 12 小时，这里只防重复计算


def current_regime(force: bool = False) -> Dict[str, Any]:
    """当前市场状态（确定性计算，LLM 不得覆盖）。

    返回结构::

        {available, date, state, raw_state, votes, veto_triggered, hysteresis_pending,
         routing, risk_budget, hedge_plan, missing, error}

    探测失败时 ``available=False`` 且 ``state=None``（暴露故障，不静默伪造全守状态）。
    """
    now = time.time()
    with _STORE_LOCK:
        cached = _REGIME_CACHE.get("payload")
        if (
            cached
            and not force
            and now - float(_REGIME_CACHE.get("at") or 0.0) < _REGIME_TTL
        ):
            return dict(cached)

    payload: Dict[str, Any] = {
        "available": False,
        "date": None,
        "state": None,
        "raw_state": None,
        "votes": [],
        "signals": {},
        "history": {},
        "veto_triggered": False,
        "hysteresis_pending": False,
        "routing": {},
        "risk_budget": None,
        "hedge_plan": None,
        "missing": [],
        "error": None,
    }
    try:
        from ..analysis.hedge import select as hedge_select
        from ..analysis.regime import detect_regime
        from ..contracts.schemas import RiskBudget

        snapshot = detect_regime(persist=False)
        state = snapshot.result.state
        spec = load_spec()
        routing = dict((spec.get("seat_routing") or {}).get(state) or {})
        budget_raw = (spec.get("regime") or {}).get(state) or {}
        budget = RiskBudget(**budget_raw) if budget_raw else None
        hedge = hedge_select(state, budget, spec) if budget else None
        history = dict(snapshot.history or {})
        payload.update(
            {
                "available": True,
                "date": snapshot.result.date,
                "state": state,
                "raw_state": snapshot.raw_state,
                "votes": [v.model_dump(mode="json") for v in snapshot.result.votes],
                "signals": dict(snapshot.signals or {}),
                "history": {
                    "state": history.get("state"),
                    "pending_state": history.get("pending_state"),
                    "pending_count": history.get("pending_count"),
                    "last_date": history.get("last_date"),
                    "daily": history.get("daily") or [],
                },
                "veto_triggered": bool(snapshot.result.veto_triggered),
                "hysteresis_pending": bool(snapshot.result.hysteresis_pending),
                "routing": routing,
                "risk_budget": budget.model_dump(mode="json") if budget else None,
                "hedge_plan": hedge.model_dump(mode="json") if hedge else None,
                "missing": list(snapshot.missing or []),
            }
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("regime 探测失败: %s", exc)
        payload["error"] = _sanitize(exc, None)[:200]

    payload = jsonable(payload)
    with _STORE_LOCK:
        _REGIME_CACHE.update({"at": now, "payload": payload})
    return dict(payload)


# ==========================================
# 落盘
# ==========================================
def save_result(payload: Dict[str, Any]) -> Path:
    """原子写入最近一次结果：先写 .tmp，再 replace。"""
    path = result_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(jsonable(payload), ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    tmp.replace(path)
    log.info("结果已落盘: %s", path)
    return path


def load_result() -> Optional[Dict[str, Any]]:
    """读取最近一次结果（磁盘）。文件不存在返回 None。

    兼容历史文件里可能出现的 NaN 字面量（Python 的 json 默认允许，反序列化后
    再统一清洗成 None，避免 FastAPI 序列化时报错）。
    """
    path = result_path()
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as fh:
            raw = fh.read()
        data = json.loads(raw, parse_constant=lambda const: None)
    except Exception as exc:  # noqa: BLE001
        log.warning("结果文件读取失败 %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        return None
    return jsonable(data)


def resolve_result_payload(
    payload: Dict[str, Any], previous: Optional[Dict[str, Any]]
) -> Tuple[Dict[str, Any], bool]:
    """决定这次运行要不要落盘。

    空结果不覆盖磁盘上的 ``last_run.json``，但本次任务的返回值仍如实反映空结果
    （不把上一次的结果伪装成本次任务产出）。返回 ``(本次 payload, 是否写盘)``。
    """
    payload = jsonable(payload)
    codes = list((payload.get("screen") or {}).get("codes") or [])
    if not codes and previous and previous.get("reports"):
        summary = dict(payload.get("summary") or {})
        summary_notes = list(summary.get("notes") or [])
        summary_notes.append("本次运行没有产出结果，未覆盖上一次已落盘结果")
        summary["notes"] = summary_notes
        payload["summary"] = summary
        return payload, False
    return payload, True


def get_latest_result() -> Optional[Dict[str, Any]]:
    """最近一次结果：优先内存 store，其次磁盘。

    **只认整轮选股任务**（kind="screen"）：单股攻防重研（kind="seats"）也放在同一个
    任务 store 里，若不按 kind 过滤，它会顶替整轮结果，导致 /api/stock/{code} 查不到票。
    """
    with _STORE_LOCK:
        if RUNNING_TASK_ID:
            task = TASK_STORE.get(RUNNING_TASK_ID)
            if task and task.get("status") == "done" and task.get("kind", "screen") == "screen":
                return jsonable(task.get("result"))
        candidates = [
            task
            for task in TASK_STORE.values()
            if task.get("kind", "screen") == "screen"
            and task.get("status") == "done"
            and task.get("result")
        ]
    if candidates:
        candidates.sort(key=lambda item: str(item.get("finished_at") or ""))
        return jsonable(candidates[-1].get("result"))
    return load_result()


def find_stock(code: str) -> Optional[Dict[str, Any]]:
    """在最近一次结果里找单只股票的详情。"""
    payload = get_latest_result()
    if not payload:
        return None
    wanted = str(code).strip()
    for report in payload.get("reports") or []:
        if str(report.get("ticker") or "") == wanted:
            return _stock_detail(report)
    return None


def _stock_detail(report: Dict[str, Any]) -> Dict[str, Any]:
    """按契约裁剪单股详情字段（包含统一席位投票与缠论结构明细）。"""
    stage_detail = report.get("stage_detail") or {}
    delphi = report.get("delphi") or {}
    calibration = report.get("calibration") or {}
    metrics = report.get("metrics") or {}
    return {
        "ticker": report.get("ticker"),
        "name": report.get("name"),
        "direction": report.get("direction") or report.get("final_judgment"),
        "final_judgment": report.get("final_judgment"),
        "final_confidence": report.get("final_confidence"),
        "buy_zone": report.get("buy_zone"),
        "sell_zone": report.get("sell_zone"),
        "stop_loss": report.get("stop_loss"),
        "stage": {
            "stage_id": stage_detail.get("stage_id", report.get("stage_id")),
            "confidence": stage_detail.get("confidence"),
            "evidence": list(stage_detail.get("evidence") or []),
            "checked_conditions": list(stage_detail.get("checked_conditions") or []),
            "inputs_available": dict(stage_detail.get("inputs_available") or {}),
            "inputs_degraded": dict(stage_detail.get("inputs_degraded") or {}),
        },
        "research": list(report.get("research") or []),
        "votes": list(report.get("votes") or []),
        "seat_outputs": dict(report.get("seat_outputs") or {}),
        "opinions": list(report.get("opinions") or []),
        "synthesis": dict(report.get("synthesis") or {}),
        "chanlun_structure": dict(report.get("chanlun_structure") or {}),
        "risk_budget": dict(report.get("risk_budget") or {}),
        "hedge_plan": dict(report.get("hedge_plan") or {}),
        "routing": dict(report.get("routing") or {}),
        "data_quality": report.get("data_quality"),
        "delphi": {
            "rounds": delphi.get("rounds", 0),
            "consensus_score": delphi.get("consensus_score"),
            "source": delphi.get("source", "seats"),
            "research_count": delphi.get("research_count", 0),
            "vote_count": delphi.get("vote_count", 0),
        },
        "calibration": {
            "applied": list(calibration.get("applied") or []),
            "skipped": list(calibration.get("skipped") or []),
            "multipliers": dict(calibration.get("multipliers") or {}),
        },
        "metrics": {key: metrics.get(key) for key in STOCK_METRIC_KEYS},
    }


# ==========================================
# 任务启动
# ==========================================
def start_run(params: RunParams) -> str:
    """创建任务并在后台守护线程执行，立刻返回 task_id。"""
    global RUNNING_TASK_ID

    task_id = uuid.uuid4().hex[:12]
    with _STORE_LOCK:
        if RUNNING_TASK_ID is not None:
            running = TASK_STORE.get(RUNNING_TASK_ID)
            if running and running.get("status") in ("queued", "running"):
                raise RunInProgress(
                    RUNNING_TASK_ID,
                    str(running.get("stage") or ""),
                    str(running.get("message") or ""),
                )
            RUNNING_TASK_ID = None
        TASK_STORE[task_id] = {
            "task_id": task_id,
            "status": "queued",
            "stage": STAGE_QUEUED,
            "message": "任务已排队",
            "pct": 0,
            "started_at": _now(),
            "finished_at": None,
            "error": None,
            "result": None,
            "params": params.public(),
        }
        RUNNING_TASK_ID = task_id
        _prune_store()

    thread = threading.Thread(
        target=_execute,
        args=(task_id, params),
        daemon=True,
        name=f"quant-run-{task_id}",
    )
    thread.start()
    log.info("选股任务已启动: task_id=%s params=%s", task_id, params.public())
    return task_id


# ==========================================
# 单股攻防重研（15 研究 + 按 routing 的席位 + 跨包合成 + 风险预算 + 对冲）
# ==========================================
def start_seat_task(code: str, stage_context: int = 1) -> str:
    """启动单股攻防重研，立刻返回 task_id。

    与整轮选股任务共用同一个任务 store（``kind="seats"`` 区分），
    前端按 ``/api/run/{task_id}`` 轮询同一个接口即可。
    """
    task_id = uuid.uuid4().hex[:12]
    with _STORE_LOCK:
        TASK_STORE[task_id] = {
            "task_id": task_id,
            "kind": "seats",
            "status": "queued",
            "stage": STAGE_QUEUED,
            "message": "攻防重研已排队",
            "pct": 0,
            "started_at": _now(),
            "finished_at": None,
            "error": None,
            "result": None,
            "params": {"code": code, "stage_context": int(stage_context)},
        }
        _prune_store()

    thread = threading.Thread(
        target=_execute_seats,
        args=(task_id, str(code), int(stage_context)),
        daemon=True,
        name=f"quant-seats-{task_id}",
    )
    thread.start()
    log.info("单股攻防重研已启动: task_id=%s code=%s", task_id, code)
    return task_id


def _execute_seats(task_id: str, code: str, stage_context: int) -> None:
    """后台线程主体：跑席位链路，把结果写进任务 store。"""
    settings: Optional[Settings] = None
    try:
        _update(
            task_id,
            status="running",
            stage="攻防重研",
            message="15 研究 + 按 regime 路由的席位投票",
            pct=10,
        )
        settings = Settings.from_env()
        pipeline = QuantPickerPipeline(settings=settings)
        regime = current_regime()
        if not regime.get("available") or not regime.get("state"):
            raise QuantPickerError(
                f"市场状态探测失败，中止攻防重研：{regime.get('error') or '状态不可用'}"
            )
        _update(
            task_id,
            message=f"当前状态 {regime.get('state')}，开始席位投票",
            pct=25,
        )
        result = asyncio.run(
            pipeline.deep_dive(
                code,
                stage_context,
                include_detail=True,
                regime_state=str(regime.get("state")),
            )
        )
        _update(
            task_id,
            status="done",
            stage="完成",
            message="攻防重研完成",
            pct=100,
            finished_at=_now(),
            result=jsonable(result),
        )
        log.info("单股攻防重研完成: task_id=%s code=%s", task_id, code)
    except Exception as exc:  # noqa: BLE001
        message = _sanitize(exc, settings)
        log.exception("单股攻防重研失败: task_id=%s %s", task_id, message)
        _update(
            task_id,
            status="error",
            message=f"攻防重研失败：{message}",
            pct=100,
            finished_at=_now(),
            error=message,
        )


# ==========================================
# 任务执行
# ==========================================
def _apply_strategy_weights(
    allocations: List[Any], strategy_weights: Dict[str, float]
) -> List[Any]:
    """用用户策略给的权重覆盖风险平价权重（命中不到的保持原样）。

    覆盖后按策略权重重新归一化到 1.0；策略未覆盖的部分按原风险平价比例分摊。
    """
    if not allocations or not strategy_weights:
        return allocations

    # 策略权重用规范符号（000568.SZ），配置项用纯代码（000568），先归一化再对齐。
    weight_by_bare = {
        normalize_symbol(symbol): float(weight or 0.0)
        for symbol, weight in strategy_weights.items()
    }
    covered = [a for a in allocations if normalize_symbol(a.ticker) in weight_by_bare]
    uncovered = [a for a in allocations if normalize_symbol(a.ticker) not in weight_by_bare]
    if not covered:
        return allocations

    total = sum(
        max(weight_by_bare.get(normalize_symbol(a.ticker), 0.0), 0.0) for a in covered
    )
    if total <= 0:
        return allocations

    # 未覆盖部分保留原权重，按剩余额度等比缩放
    leftover = max(0.0, 1.0 - min(total, 1.0))
    uncovered_total = sum(float(getattr(a, "weight", 0.0) or 0.0) for a in uncovered)
    uncovered_scale = (
        (leftover / uncovered_total) if uncovered_total > 0 and leftover > 0 else 0.0
    )

    for alloc in covered:
        alloc.weight = (
            max(weight_by_bare.get(normalize_symbol(alloc.ticker), 0.0), 0.0) / total
        )
    for alloc in uncovered:
        alloc.weight = float(getattr(alloc, "weight", 0.0) or 0.0) * uncovered_scale
    return allocations


def _execute(task_id: str, params: RunParams) -> None:
    """后台线程主体。任何异常都要落到 store 的 error 字段，不能静默退出。"""
    global RUNNING_TASK_ID

    settings: Optional[Settings] = None
    try:
        _update(
            task_id,
            status="running",
            stage=STAGE_PREPARE,
            message="准备数据源：构建股票池并采集宏观快照",
            pct=5,
        )
        settings = Settings.from_env()
        notes: List[str] = list(params.notes)

        # us10y 覆盖：内核用小数口径（0.0425 = 4.25%）；大于 1 视为百分数并换算
        if params.us10y is not None:
            value = float(params.us10y)
            if value > 1.0:
                value = value / 100.0
                notes.append(f"us10y 参数 {params.us10y} 已按百分数换算为小数 {value}")
            settings.us10y_value = value

        pipeline = QuantPickerPipeline(settings=settings)

        # 用户策略：载入代码，作为第 4 道关卡（开启后不存在或载入失败直接报错中止）
        strategy_code: Optional[str] = None
        strategy_name: Optional[str] = None
        if params.strategy_id:
            from ..app import storage as app_storage

            row = app_storage.get_strategy(int(params.strategy_id))
            if row is None or not str(row.get("code") or "").strip():
                raise QuantPickerError(
                    f"用户策略 #{params.strategy_id} 不存在或代码为空，中止选股"
                )
            strategy_code = str(row.get("code") or "")
            strategy_name = row.get("name")
            notes.append(
                f"已加载用户策略「{strategy_name}」（#{row.get('id')}），"
                f"模式 {params.strategy_mode}"
            )

        # 市场状态（确定性计算）：探测失败时直接报错中止，不再隐式回退 DEFENSIVE。
        regime = current_regime()
        if params.regime_state:
            regime_state = str(params.regime_state)
            notes.append(
                f"市场状态由人工指定为 {regime_state}"
                f"（自动探测值为 {regime.get('state') or '不可用'}）"
            )
        else:
            if not regime.get("available") or not regime.get("state"):
                raise QuantPickerError(
                    f"市场状态探测失败，中止选股：{regime.get('error') or '未知原因'}"
                )
            regime_state = str(regime.get("state"))

        _update(
            task_id,
            stage=STAGE1,
            message=f"Stage1 量化粗筛（Stage1/2/3 在内核一次调用内顺序执行，随后回填各阶段计数）",
            pct=15,
        )
        screen = pipeline.screen(
            market=params.market,
            enrich_limit=params.enrich_limit,
            user_strategy_code=strategy_code,
            user_strategy_mode=params.strategy_mode,
            user_strategy_name=strategy_name,
            regime_state=regime_state,
        )

        stage1_count = _count(screen.get("stage1"))
        stage2_count = _count(screen.get("stage2"))
        stage3_count = _count(screen.get("stage3"))
        _update(task_id, stage=STAGE1, message=f"Stage1 量化粗筛通过 {stage1_count} 只", pct=30)
        _update(task_id, stage=STAGE2, message=f"Stage2 宏观过滤通过 {stage2_count} 只", pct=38)
        _update(task_id, stage=STAGE3, message=f"Stage3 技术过滤保留 {stage3_count} 只", pct=45)

        stage4 = screen.get("stage4") or {}
        if stage4.get("enabled"):
            _update(
                task_id,
                stage=STAGE3,
                message=f"用户策略把关完成，保留 {len(stage4.get('selected') or [])} 只",
                pct=48,
            )

        all_codes = [str(code) for code in (screen.get("codes") or [])]
        codes = all_codes[: max(1, params.top)]

        reports: List[Dict[str, Any]] = []
        stage_details: Dict[str, Dict[str, Any]] = {}
        if codes:
            _update(task_id, stage=STAGE_CLASSIFY, message="产业阶段分类", pct=50)
            for code in codes:
                stage_details[code] = pipeline.classify(code)

            if params.deep_dive:
                reports = asyncio.run(
                    _deep_dive_all(
                        pipeline,
                        codes,
                        stage_details,
                        task_id,
                        settings,
                        regime_state=regime_state,
                    )
                )
            else:
                _update(
                    task_id,
                    stage=STAGE_DELPHI,
                    message="未执行德尔菲重研（deep_dive=false）：仅输出阶段判定与指标，估值字段留空",
                    pct=85,
                )
                reports = [
                    _shallow_report(pipeline, code, stage_details.get(code) or {})
                    for code in codes
                ]

        applied = 0
        skipped = 0
        for report in reports:
            calibration = report.get("calibration") or {}
            applied += len(calibration.get("applied") or [])
            skipped += len(calibration.get("skipped") or [])
        _update(
            task_id,
            stage=STAGE_CALIBRATION,
            message=f"宏观校准：应用 {applied} 条 / 跳过 {skipped} 条",
            pct=88,
        )

        allocations = pipeline.allocate(reports) if reports else []
        _update(task_id, stage=STAGE_ALLOC, message="风险平价组合配置完成", pct=95)

        # 用户策略给了权重 -> 用策略权重覆盖风险平价（mode=weight 时生效）
        strategy_weights = (stage4.get("weights") or {}) if stage4.get("enabled") else {}
        if strategy_weights and params.strategy_mode == "weight":
            allocations = _apply_strategy_weights(allocations, strategy_weights)
            _update(
                task_id,
                stage=STAGE_ALLOC,
                message=f"组合权重已由用户策略覆盖（{len(strategy_weights)} 只）",
                pct=95,
            )

        macro_missing = sorted(
            {
                str(item)
                for report in reports
                for item in (report.get("macro_missing") or [])
            }
        )
        elapsed = round(time.time() - _timestamp(task_id), 2)
        payload: Dict[str, Any] = {
            "task_id": task_id,
            "generated_at": _now(),
            "screen": {
                "stage1": stage1_count,
                "stage2": stage2_count,
                "stage3": stage3_count,
                "stage4": stage4,
                "notes": list(screen.get("notes") or []) + notes,
                "codes": all_codes,
                "regime_state": regime_state,
            },
            "regime": regime,
            "reports": reports,
            "allocations": [alloc.model_dump(mode="json") for alloc in allocations],
            "summary": {
                "market": params.market,
                "top": params.top,
                "enrich_limit": params.enrich_limit,
                "deep_dive": params.deep_dive,
                "us10y": params.us10y,
                "strategy_id": params.strategy_id,
                "strategy_mode": params.strategy_mode,
                "regime_state": regime_state,
                "selected_codes": codes,
                "report_count": len(reports),
                "macro_missing": macro_missing,
                "elapsed_s": elapsed,
                "notes": notes,
            },
        }
        payload = jsonable(payload)

        # 空结果不覆盖上一次的有效结果：
        # 「股票池不可得（数据源失败）」这类瞬时故障不该把看板清空。
        payload, should_save = resolve_result_payload(payload, load_result())
        if should_save:
            try:
                save_result(payload)
            except Exception as exc:  # noqa: BLE001
                log.warning("结果落盘失败（不影响本次返回）: %s", _sanitize(exc, settings))
        else:
            notes.append("本次运行没有产出结果（数据源不可得），看板继续显示上一次的有效结果")
            log.warning("本次运行没有产出结果，保留上一次的有效结果不落盘")

        _update(
            task_id,
            status="done",
            stage=STAGE_DONE,
            message=f"完成：{len(reports)} 份报告 / {len(allocations)} 条配置",
            pct=100,
            finished_at=_now(),
            result=payload,
        )
        _observe_llm(reports)
        log.info("选股任务完成: task_id=%s 报告 %d 份，耗时 %.1fs", task_id, len(reports), elapsed)
    except Exception as exc:  # noqa: BLE001
        message = _sanitize(exc, settings)
        log.exception("选股任务失败: task_id=%s %s", task_id, message)
        _update(
            task_id,
            status="error",
            message=f"任务失败：{message}",
            pct=100,
            finished_at=_now(),
            error=message,
        )
    finally:
        with _STORE_LOCK:
            if RUNNING_TASK_ID == task_id:
                RUNNING_TASK_ID = None


def _timestamp(task_id: str) -> float:
    """任务开始时刻（epoch 秒）。"""
    with _STORE_LOCK:
        task = TASK_STORE.get(task_id) or {}
    started = str(task.get("started_at") or "")
    try:
        return datetime.fromisoformat(started).timestamp()
    except ValueError:
        return time.time()


def _shallow_report(
    pipeline: QuantPickerPipeline,
    code: str,
    stage_detail: Dict[str, Any],
) -> Dict[str, Any]:
    """deep_dive=false 时的轻量报告：只填内核可得字段，估值字段留空。"""
    meta = dict(pipeline.stock_meta.get(code) or {})
    metrics = {key: meta.get(key) for key in STOCK_METRIC_KEYS}
    metrics["industry"] = meta.get("industry")
    metrics["dividend_yield"] = meta.get("dividend_yield")
    metrics["fcf"] = meta.get("fcf")
    metrics["total_mv"] = meta.get("total_mv")
    return {
        "ticker": code,
        "name": meta.get("name"),
        "direction": None,
        "final_judgment": None,
        "final_confidence": None,
        "buy_zone": None,
        "sell_zone": None,
        "stop_loss": None,
        "macro_warnings": [],
        "stage_id": stage_detail.get("stage_id"),
        "portfolio_action": None,
        "stage_detail": jsonable(stage_detail),
        "delphi": {
            "rounds": 0,
            "consensus_score": None,
            "source": "skipped",
            "research_count": 0,
            "vote_count": 0,
        },
        "calibration": {"applied": [], "skipped": [], "multipliers": {}},
        "macro_missing": [],
        "metrics": jsonable(metrics),
        "research": [],
        "votes": [],
    }


async def _deep_dive_all(
    pipeline: QuantPickerPipeline,
    codes: List[str],
    stage_details: Dict[str, Dict[str, Any]],
    task_id: str,
    settings: Optional[Settings],
    regime_state: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """逐只做德尔菲重研（并发上限沿用 CLI 的默认 3，避免打爆 LLM 限流）。"""
    workers = max(1, int(os.environ.get("QUANT_DEEP_WORKERS", "3")))
    semaphore = asyncio.Semaphore(workers)
    total = len(codes)
    done = 0

    async def one(code: str) -> Dict[str, Any]:
        nonlocal done
        stage_detail = stage_details.get(code) or {}
        stage_id = stage_detail.get("stage_id")
        async with semaphore:
            payload = await pipeline.deep_dive(
                code,
                stage_id,
                include_detail=True,
                regime_state=regime_state,
            )
        payload["stage_detail"] = jsonable(stage_detail)
        payload.setdefault("research", [])
        payload.setdefault("votes", [])
        done += 1
        _update(
            task_id,
            stage=f"{STAGE_DELPHI}({done}/{total})",
            message=f"德尔菲重研({done}/{total})：{code}",
            pct=50 + int(35 * done / max(1, total)),
        )
        return jsonable(payload)

    results = await asyncio.gather(*(one(code) for code in codes), return_exceptions=True)
    reports: List[Dict[str, Any]] = []
    for code, result in zip(codes, results):
        if isinstance(result, BaseException):
            if isinstance(result, (AuthError, DataRateLimitError)):
                raise result
            log.warning("德尔菲重研失败 %s: %s", code, _sanitize(result, settings))
            continue
        reports.append(result)
    if codes and not reports:
        raise QuantPickerError("全部候选股德尔菲重研失败（LLM 不可用或全部失败），中止任务")
    return reports


def _observe_llm(reports: List[Dict[str, Any]]) -> None:
    """把本次运行的 LLM 观测结果记下来，供 /api/health 使用。"""
    global _LLM_STATE
    if not reports:
        return
    votes = 0
    rounds = 0
    for report in reports:
        delphi = report.get("delphi") or {}
        votes += int(delphi.get("vote_count") or 0)
        rounds += int(delphi.get("rounds") or 0)
    if votes > 0:
        reachable = True
    elif rounds > 0:
        reachable = False
    else:
        return
    with _STORE_LOCK:
        _LLM_STATE = {
            "reachable": reachable,
            "latency_ms": _LLM_STATE.get("latency_ms"),
            "observed_at": time.time(),
        }


__all__ = [
    "RunInProgress",
    "RunParams",
    "STAGE_ALLOC",
    "STAGE_CALIBRATION",
    "STAGE_CLASSIFY",
    "STAGE_DELPHI",
    "STAGE_DONE",
    "STAGE_PREPARE",
    "STAGE_QUEUED",
    "STAGE1",
    "STAGE2",
    "STAGE3",
    "TASK_STORE",
    "find_stock",
    "get_latest_result",
    "get_task",
    "get_task_result",
    "jsonable",
    "llm_state",
    "load_result",
    "result_path",
    "save_result",
    "start_run",
]
