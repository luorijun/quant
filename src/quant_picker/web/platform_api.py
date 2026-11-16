"""平台路由层：多用户 + 策略注册表 + 因子研究 + 回测。

与 :mod:`quant_picker.web.api` 的关系：

* ``api.py`` —— 原有单用户看板接口，**不改动**；
* ``platform_api.py`` —— 本文件，平台新增能力（鉴权 / 策略 / 因子 / 回测）。

鉴权模式由环境变量 ``QUANT_PLATFORM_AUTH`` 决定：

* ``false``（默认，沿用 rules.md「仅本地单用户不做鉴权」）—— 写操作自动落到本地默认用户；
* ``true`` —— 写操作必须带 ``Authorization: Bearer <jwt>``。

错误格式与既有契约一致：``{"error": {"code": ..., "message": ...}}``。
"""

from __future__ import annotations

import logging
import os
import pickle
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel

from ..app import ai_author as app_ai_author
from ..app import auth as app_auth
from ..app import research as app_research
from ..app import runtime as app_runtime
from ..app import storage as app_storage
from ..app import strategies as app_strategies
from ..config import cache_dir
from . import runner

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/platform")

# ==========================================
# 工具
# ==========================================
def _error(status_code: int, code: str, message: str):
    from .api import error_response

    return error_response(status_code, code, message)


def _ok(payload: Any):
    from .api import _ok as base_ok

    return base_ok(payload)


def _auth_required() -> bool:
    return os.environ.get("QUANT_PLATFORM_AUTH", "false").strip().lower() == "true"


def _local_user() -> Dict[str, Any]:
    """本地模式下的默认用户：不存在就建一个。"""
    user = app_storage.get_user_by_username("local")
    if user is None:
        try:
            user_id = app_storage.create_user(
                "local", app_auth.hash_password("local-" + os.urandom(16).hex()), role="admin"
            )
            user = app_storage.get_user(user_id)
        except Exception as exc:  # pragma: no cover
            log.warning("本地默认用户创建失败: %s", exc)
            return {"id": 1, "username": "local", "role": "admin", "token_version": 1}
    return user or {"id": 1, "username": "local", "role": "admin", "token_version": 1}


def _current_user(authorization: Optional[str]) -> Dict[str, Any]:
    """解析当前用户。鉴权开启时令牌无效直接抛 401。"""
    if not _auth_required():
        return _local_user()
    token = app_auth.bearer_from_header(authorization)
    if not token:
        raise PermissionError("missing_token")
    try:
        payload = app_auth.decode_token(token)
    except app_auth.AuthError as exc:
        raise PermissionError(exc.code)
    user = app_storage.get_user(int(payload.get("sub") or 0))
    if user is None:
        raise PermissionError("unknown_user")
    if int(user.get("token_version") or 1) != int(payload.get("tv") or 1):
        raise PermissionError("token_revoked")
    return user


def _public_user(user: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": user.get("id"),
        "username": user.get("username"),
        "email": user.get("email"),
        "nickname": user.get("nickname"),
        "role": user.get("role"),
        "created_at": user.get("created_at"),
        "last_login_at": user.get("last_login_at"),
    }


def _load_cached_histories() -> Dict[str, Any]:
    """读内核缓存的历史行情（pipeline 抓取时会落盘到 <cache>/history/_batch.pkl）。"""
    path = Path(cache_dir()) / "history" / "_batch.pkl"
    if not path.exists():
        return {}
    try:
        with path.open("rb") as fh:
            data = pickle.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # pragma: no cover
        log.warning("历史行情缓存读取失败: %s", exc)
        return {}


def _latest_reports() -> List[Dict[str, Any]]:
    payload = runner.get_latest_result() or {}
    return list(payload.get("reports") or [])


def _available_symbols() -> List[str]:
    """当前行情缓存里可用的标的（转成 A 股规范后缀形式）。

    AI 写策略时只能选这些标的，否则回测取不到数据。
    """
    out: List[str] = []
    for code in _load_cached_histories().keys():
        text = str(code).strip()
        if not text:
            continue
        if text.startswith(("60", "68", "90", "11", "5")):
            out.append(f"{text}.SH")
        elif text.startswith(("00", "30", "20", "12", "15", "16")):
            out.append(f"{text}.SZ")
        else:
            out.append(text)
    return sorted(set(out))


# ==========================================
# 请求模型
# ==========================================
class RegisterRequest(BaseModel):
    username: str
    password: str
    email: Optional[str] = None
    nickname: Optional[str] = None


class LoginRequest(BaseModel):
    username: str
    password: str


class StrategyCreateRequest(BaseModel):
    name: str
    code: str
    description: Optional[str] = None
    visibility: str = "private"


class StrategyUpdateRequest(BaseModel):
    code: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    visibility: Optional[str] = None
    note: str = ""


class VerifyRequest(BaseModel):
    code: str


class FactorResearchRequest(BaseModel):
    scores: Optional[Dict[str, float]] = None
    forwardReturns: Optional[Dict[str, float]] = None
    quantiles: int = 5
    holdingDays: int = 20


class FactorBenchmarkRequest(BaseModel):
    factorIds: Optional[List[str]] = None
    holdingDays: int = 20
    minAbsIc: float = 0.02
    fdrAlpha: float = 0.10


class BacktestRequest(BaseModel):
    asOf: Optional[str] = None
    holdingDays: int = 20
    initialCapital: float = 1_000_000.0
    commission: float = 0.0005
    slippage: float = 0.0005
    codes: Optional[List[str]] = None


class StrategyBacktestRequest(BaseModel):
    """跑一个用户自带策略。code 留空则用库里已保存的代码。"""

    code: Optional[str] = None
    initialCapital: float = 1_000_000.0
    commission: float = 0.0005
    slippage: float = 0.0005
    start: Optional[str] = None
    end: Optional[str] = None
    params: Optional[Dict[str, Any]] = None


class AIGenerateRequest(BaseModel):
    """AI 策略助手：自然语言 -> 策略代码 / 解释。"""

    instruction: str
    currentCode: Optional[str] = None
    history: Optional[List[Dict[str, str]]] = None
    timeout: Optional[int] = None


# ==========================================
# 鉴权
# ==========================================
@router.post("/auth/register")
def platform_register(payload: RegisterRequest):
    if not (payload.username or "").strip():
        return _error(400, "invalid_params", "用户名不能为空")
    if len(payload.username.strip()) < 3:
        return _error(400, "invalid_params", "用户名至少 3 位")
    try:
        password_hash = app_auth.hash_password(payload.password)
    except ValueError as exc:
        return _error(400, "invalid_params", str(exc))
    if app_storage.get_user_by_username(payload.username.strip()):
        return _error(409, "conflict", "用户名已存在")
    user_id = app_storage.create_user(
        payload.username.strip(),
        password_hash,
        email=(payload.email or "").strip() or None,
        nickname=(payload.nickname or "").strip() or None,
    )
    user = app_storage.get_user(user_id) or {}
    token = app_auth.issue_token(
        user_id=user_id,
        username=str(user.get("username")),
        role=str(user.get("role") or "user"),
        token_version=int(user.get("token_version") or 1),
    )
    return _ok({"token": token, "user": _public_user(user)})


@router.post("/auth/login")
def platform_login(payload: LoginRequest):
    try:
        user, token = app_auth.login(payload.username, payload.password)
    except app_auth.AuthError as exc:
        return _error(401, exc.code, exc.message)
    return _ok({"token": token, "user": _public_user(user)})


@router.get("/auth/me")
def platform_me(authorization: Optional[str] = Header(None)):
    try:
        user = _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")
    return _ok({"user": _public_user(user), "authRequired": _auth_required()})


# ==========================================
# 策略注册表
# ==========================================
@router.get("/strategies")
def platform_list_strategies(authorization: Optional[str] = Header(None)):
    try:
        user = _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")
    rows = app_strategies.list_for_user(int(user["id"]))
    for row in rows:
        row.pop("code", None)  # 列表不返回完整代码，避免响应体过大
    return _ok({"strategies": rows, "authRequired": _auth_required()})


@router.post("/strategies/verify")
def platform_verify_strategy(payload: VerifyRequest):
    """只编译校验，不入库。"""
    result = app_strategies.verify_code(payload.code)
    return _ok(result)


@router.post("/strategies")
def platform_create_strategy(payload: StrategyCreateRequest, authorization: Optional[str] = Header(None)):
    try:
        user = _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")
    try:
        row = app_strategies.create(
            owner_id=int(user["id"]),
            name=payload.name,
            code=payload.code,
            description=payload.description,
            visibility=payload.visibility,
        )
    except app_strategies.StrategyError as exc:
        return _error(400, exc.code, exc.message)
    return _ok({"strategy": row})


@router.get("/strategies/{strategy_id}")
def platform_get_strategy(strategy_id: int, authorization: Optional[str] = Header(None)):
    try:
        user = _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")
    try:
        row = app_strategies.get(strategy_id, int(user["id"]))
    except app_strategies.StrategyError as exc:
        return _error(404, exc.code, exc.message)
    return _ok({"strategy": row})


@router.get("/strategies/{strategy_id}/versions")
def platform_strategy_versions(strategy_id: int, authorization: Optional[str] = Header(None)):
    try:
        user = _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")
    try:
        rows = app_strategies.versions(strategy_id, int(user["id"]))
    except app_strategies.StrategyError as exc:
        return _error(404, exc.code, exc.message)
    return _ok({"versions": rows})


@router.put("/strategies/{strategy_id}")
def platform_update_strategy(
    strategy_id: int, payload: StrategyUpdateRequest, authorization: Optional[str] = Header(None)
):
    try:
        user = _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")
    try:
        row = app_strategies.update(
            strategy_id,
            int(user["id"]),
            code=payload.code,
            name=payload.name,
            description=payload.description,
            visibility=payload.visibility,
            note=payload.note,
        )
    except app_strategies.StrategyError as exc:
        return _error(400, exc.code, exc.message)
    return _ok({"strategy": row})


@router.delete("/strategies/{strategy_id}")
def platform_delete_strategy(strategy_id: int, authorization: Optional[str] = Header(None)):
    try:
        user = _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")
    try:
        app_strategies.remove(strategy_id, int(user["id"]))
    except app_strategies.StrategyError as exc:
        return _error(404, exc.code, exc.message)
    return _ok({"deleted": True, "id": strategy_id})


# ==========================================
# 因子研究
# ==========================================
@router.get("/factors")
def platform_factor_catalog():
    try:
        rows = app_research.factor_catalog()
    except app_research.ResearchError as exc:
        return _error(503, exc.code, exc.message)
    return _ok({"factors": rows, "count": len(rows)})


@router.post("/factors/research")
def platform_factor_research(payload: FactorResearchRequest):
    """IC / rank-IC / 分位收益。

    不传 body 时自动用"最近一次选股结果的置信度"作为评分，
    用缓存历史行情算前瞻收益——直接回答"我的选股排序有没有预测力"。
    """
    reports = _latest_reports()
    scores = payload.scores
    forward_returns = payload.forwardReturns

    if not scores:
        scores = {
            str(r.get("ticker")): float(r.get("final_confidence") or 0.0)
            for r in reports
            if r.get("ticker") and r.get("final_confidence") is not None
        }
    if not forward_returns:
        histories = _load_cached_histories()
        forward_returns = app_research._forward_returns_from_histories(
            histories, list(scores.keys()), None, max(int(payload.holdingDays), 1)
        )

    try:
        result = app_research.ic_research(scores, forward_returns, quantiles=payload.quantiles)
    except app_research.ResearchError as exc:
        return _error(400, exc.code, exc.message)
    result["source"] = "latest_run" if not payload.scores else "provided"
    return _ok(result)


@router.post("/factors/benchmark")
def platform_factor_benchmark(payload: FactorBenchmarkRequest):
    """多因子 FDR 基准检验（Benjamini-Hochberg）。"""
    reports = _latest_reports()
    if not reports:
        return _error(404, "no_result", "尚无选股结果，无法构造因子面板")

    factor_ids = payload.factorIds or [
        "earnings_yield",
        "book_to_price",
        "return_on_equity",
        "revenue_growth",
        "debt_to_equity",
        "free_cash_flow_yield",
        "market_cap",
    ]
    try:
        values = app_research.compute_factor_values(reports, factor_ids)
    except app_research.ResearchError as exc:
        return _error(503, exc.code, exc.message)

    histories = _load_cached_histories()
    forward_returns = app_research._forward_returns_from_histories(
        histories, [str(r.get("ticker")) for r in reports if r.get("ticker")], None,
        max(int(payload.holdingDays), 1),
    )
    if not forward_returns:
        return _error(404, "no_forward_returns", "缺少历史行情缓存，无法计算前瞻收益")

    try:
        result = app_research.fdr_benchmark(
            values,
            forward_returns,
            factor_ids=factor_ids,
            min_abs_ic=payload.minAbsIc,
            fdr_alpha=payload.fdrAlpha,
        )
    except app_research.ResearchError as exc:
        return _error(400, exc.code, exc.message)
    result["holdingDays"] = payload.holdingDays
    return _ok(result)


# ==========================================
# 回测
# ==========================================
@router.post("/backtest")
def platform_backtest(payload: BacktestRequest):
    """把选股结论（买入区间 / 卖出区间 / 止损）跑成可回测的持仓规则。"""
    reports = _latest_reports()
    if not reports:
        return _error(404, "no_result", "尚无选股结果，无法回测")

    if payload.codes:
        wanted = {str(c).strip() for c in payload.codes}
        reports = [r for r in reports if str(r.get("ticker")) in wanted]

    histories = _load_cached_histories()
    if not histories:
        return _error(404, "no_histories", "缺少历史行情缓存，请先在运行台跑一次选股")

    try:
        result = app_research.backtest_selection(
            reports,
            histories,
            as_of=payload.asOf,
            holding_days=max(int(payload.holdingDays), 1),
            initial_capital=payload.initialCapital,
            commission=payload.commission,
            slippage=payload.slippage,
        )
    except app_research.ResearchError as exc:
        return _error(400, exc.code, exc.message)
    return _ok(result)


@router.post("/strategies/{strategy_id}/backtest")
def platform_backtest_strategy(
    strategy_id: int, payload: StrategyBacktestRequest, authorization: Optional[str] = Header(None)
):
    """回测一个用户自带策略：在沙箱里编译并逐 bar 驱动，跑出净值与绩效。"""
    try:
        user = _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")

    try:
        row = app_strategies.get(strategy_id, int(user["id"]))
    except app_strategies.StrategyError as exc:
        return _error(404, exc.code, exc.message)

    code = payload.code or row.get("code") or ""
    if not code:
        return _error(400, "empty_code", "策略没有代码")

    histories = _load_cached_histories()
    if not histories:
        return _error(404, "no_histories", "缺少历史行情缓存，请先在运行台跑一次选股")

    try:
        result = app_runtime.run_strategy_backtest(
            code,
            histories,
            initial_capital=payload.initialCapital,
            commission=payload.commission,
            slippage=payload.slippage,
            params=payload.params,
            start=payload.start,
            end=payload.end,
        )
    except app_runtime.StrategyRuntimeError as exc:
        return _error(400, exc.code, exc.message)

    result["strategyId"] = strategy_id
    result["strategyName"] = row.get("name")
    return _ok(result)


@router.post("/strategies/preview-backtest")
def platform_preview_backtest(
    payload: StrategyBacktestRequest, authorization: Optional[str] = Header(None)
):
    """回测尚未保存的策略代码（编辑器里"试跑"按钮用）。"""
    try:
        _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")

    if not (payload.code or "").strip():
        return _error(400, "empty_code", "请先粘贴策略代码")

    histories = _load_cached_histories()
    if not histories:
        return _error(404, "no_histories", "缺少历史行情缓存，请先在运行台跑一次选股")

    try:
        result = app_runtime.run_strategy_backtest(
            payload.code,
            histories,
            initial_capital=payload.initialCapital,
            commission=payload.commission,
            slippage=payload.slippage,
            params=payload.params,
            start=payload.start,
            end=payload.end,
        )
    except app_runtime.StrategyRuntimeError as exc:
        return _error(400, exc.code, exc.message)
    return _ok(result)


@router.post("/strategies/ai-generate")
def platform_ai_generate(
    payload: AIGenerateRequest, authorization: Optional[str] = Header(None)
):
    """AI 写策略。

    生成的代码会**重新送进沙箱校验**（``compile_strategy_v2``），
    校验不过就返回 ``valid=false`` 并带上契约错误码——AI 无法绕过沙箱。
    """
    try:
        _current_user(authorization)
    except PermissionError as exc:
        return _error(401, str(exc), "需要有效的访问令牌")

    try:
        result = app_ai_author.chat(
            instruction=payload.instruction,
            current_code=payload.currentCode,
            history=payload.history,
            timeout=payload.timeout,
            available_symbols=_available_symbols(),
        )
    except app_ai_author.AIAuthorError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:  # noqa: BLE001
        log.warning("AI 写策略失败: %s", exc)
        return _error(500, "ai_generate_failed", f"AI 写策略失败：{exc}")
    result["availableSymbols"] = _available_symbols()
    return _ok(result)


@router.get("/market-data/codes")
def platform_market_data_codes():
    """当前可回测的标的列表（行情缓存里有数据的那些）。"""
    symbols = _available_symbols()
    return _ok({"symbols": symbols, "count": len(symbols)})


# ==========================================
# 平台总览
# ==========================================
@router.get("/status")
def platform_status(authorization: Optional[str] = Header(None)):
    """平台能力自检：各子系统是否就绪。

    这个接口**不要求登录**——前端要靠它知道当前是不是强制鉴权模式，
    才能决定显示「请先登录」还是正常渲染。
    """
    checks: Dict[str, Any] = {}

    try:
        from ..vendor import qd_factors

        checks["factors"] = {
            "available": True,
            "factorCount": len(qd_factors.list_factors()),
        }
    except Exception as exc:
        checks["factors"] = {"available": False, "error": str(exc)}

    try:
        from ..vendor import qd_strategy

        checks["strategy"] = {"available": hasattr(qd_strategy, "compile_strategy_v2")}
    except Exception as exc:
        checks["strategy"] = {"available": False, "error": str(exc)}

    try:
        app_storage.init_schema()
        checks["storage"] = {"available": True, "dbPath": str(app_storage.db_path())}
    except Exception as exc:
        checks["storage"] = {"available": False, "error": str(exc)}

    checks["auth"] = {"required": _auth_required()}
    # 当前用户是"有就显示、没有就算了"，不因为没登录就 401
    try:
        checks["user"] = _public_user(_current_user(authorization))
    except PermissionError:
        checks["user"] = None
    checks["latestResult"] = bool(_latest_reports())
    checks["cachedHistories"] = len(_load_cached_histories())
    return _ok(checks)
