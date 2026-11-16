"""策略注册表：用户自带策略的存取、编译与清单。

策略代码遵循蒸馏自 QuantDinger 的 Strategy API V2 契约（见
``quant_picker.vendor.qd_strategy``）：

.. code-block:: python

    def initialize(context):
        context.set_universe(["600519.SH"])
        context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])

    def handle_data(context, data):
        order_target_percent("600519.SH", 0.3, reason="example")

编译在受限沙箱里完成（导入白名单 + 危险内建函数拦截 + 隔离子进程），
与上游同等强度。``vendor.qd_strategy`` 尚未就绪时，本模块仍可加载，
但编译类操作会给出明确的错误码而不是 ImportError 堆栈。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import storage

__all__ = [
    "StrategyError",
    "compile_strategy",
    "verify_code",
    "create",
    "update",
    "remove",
    "list_for_user",
    "get",
    "versions",
]


class StrategyError(Exception):
    """策略相关失败（code 为机器可读标识）。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def _vendor():
    """惰性获取蒸馏的策略契约包。"""
    try:
        from quant_picker.vendor import qd_strategy
    except Exception as exc:  # pragma: no cover - vendor 未就绪时的分支
        raise StrategyError(
            "strategy_vendor_unavailable",
            f"策略契约层未就绪（quant_picker.vendor.qd_strategy 不可用）：{exc}",
        )
    return qd_strategy


def compile_strategy(code: str) -> Dict[str, Any]:
    """在沙箱中编译策略代码，返回 manifest。

    失败抛 :class:`StrategyError`，``code`` 保留上游契约错误码
    （如 ``strategyV2.initializeRequired``），便于前端定位。
    """
    if not isinstance(code, str) or not code.strip():
        raise StrategyError("empty_code", "策略代码为空")

    vendor = _vendor()
    compile_fn = getattr(vendor, "compile_strategy_v2", None)
    if compile_fn is None:  # pragma: no cover - vendor 结构异常
        raise StrategyError("strategy_vendor_unavailable", "契约层缺少 compile_strategy_v2")

    try:
        program = compile_fn(code)
    except vendor.StrategyV2ContractError as exc:
        raise StrategyError(str(getattr(exc, "code", exc)), f"策略契约校验失败：{exc}") from exc
    except Exception as exc:
        raise StrategyError("strategy_compile_failed", f"策略编译失败：{exc}") from exc

    manifest = getattr(program, "manifest", None)
    if manifest is None:
        raise StrategyError("strategy_compile_failed", "契约层未返回 manifest")
    # 契约层的 manifest 是 StrategyManifest 对象；它提供 metadata() 输出 camelCase dict
    if hasattr(manifest, "metadata"):
        try:
            return dict(manifest.metadata())
        except Exception as exc:
            raise StrategyError("strategy_compile_failed", f"manifest 序列化失败：{exc}") from exc
    try:
        return dict(manifest)
    except (TypeError, ValueError):
        raise StrategyError("strategy_compile_failed", "manifest 不是可序列化对象")


def verify_code(code: str) -> Dict[str, Any]:
    """只校验不落库：返回 ``{valid, manifest, error}``。"""
    try:
        manifest = compile_strategy(code)
    except StrategyError as exc:
        return {"valid": False, "manifest": None, "error": {"code": exc.code, "message": exc.message}}
    return {"valid": True, "manifest": manifest, "error": None}


def create(
    owner_id: int,
    name: str,
    code: str,
    description: Optional[str] = None,
    visibility: str = "private",
    builtin: bool = False,
    slug: Optional[str] = None,
    skip_compile: bool = False,
) -> Dict[str, Any]:
    """新建策略。默认先编译校验，编译不过直接拒绝入库。"""
    if not (name or "").strip():
        raise StrategyError("missing_name", "策略名称不能为空")
    if visibility not in ("private", "public"):
        raise StrategyError("invalid_visibility", "可见性只能是 private 或 public")

    manifest: Optional[Dict[str, Any]] = None
    if not skip_compile:
        manifest = compile_strategy(code)

    strategy_id = storage.create_strategy(
        owner_id=owner_id,
        name=name.strip(),
        code=code,
        description=description,
        visibility=visibility,
        manifest=manifest,
        builtin=builtin,
        slug=slug,
    )
    return storage.get_strategy(strategy_id) or {}


def update(
    strategy_id: int,
    owner_id: int,
    code: Optional[str] = None,
    name: Optional[str] = None,
    description: Optional[str] = None,
    visibility: Optional[str] = None,
    note: str = "",
    skip_compile: bool = False,
) -> Dict[str, Any]:
    """更新策略；改了代码就先编译校验，并自动留一个版本。"""
    manifest: Optional[Dict[str, Any]] = None
    if code is not None and not skip_compile:
        manifest = compile_strategy(code)
    row = storage.update_strategy(
        strategy_id=strategy_id,
        owner_id=owner_id,
        code=code,
        name=name,
        description=description,
        visibility=visibility,
        manifest=manifest,
        note=note,
    )
    if row is None:
        raise StrategyError("not_found", "策略不存在或不属于该用户")
    return row


def remove(strategy_id: int, owner_id: int) -> bool:
    if not storage.delete_strategy(strategy_id, owner_id):
        raise StrategyError("not_found", "策略不存在或不属于该用户")
    return True


def list_for_user(owner_id: int, include_public: bool = True) -> List[Dict[str, Any]]:
    """我的策略 + 公开策略（公开的排在自己后面）。"""
    rows = storage.list_strategies(owner_id=owner_id, include_public=include_public)
    own = [row for row in rows if int(row.get("owner_id") or 0) == int(owner_id)]
    public = [row for row in rows if int(row.get("owner_id") or 0) != int(owner_id)]
    return own + public


def get(strategy_id: int, owner_id: Optional[int] = None) -> Dict[str, Any]:
    row = storage.get_strategy(strategy_id)
    if row is None:
        raise StrategyError("not_found", "策略不存在")
    if owner_id is not None and int(row.get("owner_id") or 0) != int(owner_id):
        if row.get("visibility") != "public":
            raise StrategyError("not_found", "策略不存在或无权访问")
    return row


def versions(strategy_id: int, owner_id: Optional[int] = None) -> List[Dict[str, Any]]:
    get(strategy_id, owner_id)
    return storage.list_strategy_versions(strategy_id)
