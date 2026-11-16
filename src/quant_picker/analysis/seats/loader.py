"""席位加载器：从 config/seats/*.md 扫描、解析 frontmatter、按 regime 校验输出。

设计要点（对应改造方案 F10）：
    * 席位人格与状态约束**只存在于 md 文件**里，代码里不写 if-else 路由树；
    * ``regime_constraints.<STATE>.allow_direction`` 决定该状态下允许的方向，
      ``confidence_cap`` 决定置信度上限（超限自动压到上限）；
    * 同一套人格在不同状态下**不换人格、只收紧契约**。

路径解析顺序：``$QUANT_SEATS_DIR`` > 仓库根 ``config/seats`` > 包内 ``config/seats``。
"""

from __future__ import annotations

import logging
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from ...config import PACKAGE_DIR, PROJECT_ROOT
from ...contracts.schemas import RegimeState, SeatOutput

log = logging.getLogger(__name__)

REQUIRED_REGIMES = ("OFFENSIVE", "CAUTIOUS_OFFENSIVE", "CAUTIOUS_DEFENSIVE", "DEFENSIVE")

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.S)
_SECTION_RE = re.compile(r"^##\s+(.+?)\s*$", re.M)


def _parse_sections(body: str) -> Dict[str, str]:
    """把席位正文按 ``## 小节`` 切开。

    前端要展示「方法 / 偏见 / 失败模式 / 状态敏感条款」，
    这里给出结构化切分，避免前端用正则去猜 Markdown 结构。
    """
    sections: Dict[str, str] = {}
    marks = list(_SECTION_RE.finditer(body))
    for index, mark in enumerate(marks):
        start = mark.end()
        end = marks[index + 1].start() if index + 1 < len(marks) else len(body)
        title = mark.group(1).strip()
        sections[title] = body[start:end].strip()
    return sections


def _seats_dir() -> Path:
    env = os.environ.get("QUANT_SEATS_DIR")
    if env:
        return Path(env)
    candidates = [PROJECT_ROOT / "config" / "seats", PACKAGE_DIR / "config" / "seats"]
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


SEATS_DIR = _seats_dir()


class SeatSpec:
    """单个席位的静态定义（frontmatter）+ 提示词正文。"""

    def __init__(self, meta: Dict[str, Any], body: str, path: Path) -> None:
        self.meta = meta
        self.body = body
        self.path = path
        self.sections: Dict[str, str] = _parse_sections(body)
        self.seat_id: str = str(meta["seat_id"])
        self.pack: str = str(meta["pack"])
        self.display_name: str = str(meta["display_name"])
        self.horizon: str = str(meta["horizon"])
        self.regime_constraints: Dict[str, Any] = dict(meta["regime_constraints"])

    # -- 对外视图 ------------------------------------------------------
    def public(self) -> Dict[str, Any]:
        """给前端的结构化视图（不含完整正文，避免把提示词整体搬到前端）。"""
        return {
            "seat_id": self.seat_id,
            "pack": self.pack,
            "display_name": self.display_name,
            "horizon": self.horizon,
            "veto_power": bool(self.meta.get("veto_power", False)),
            "regime_constraints": {
                state: {
                    "allow_direction": list(cfg.get("allow_direction") or []),
                    "confidence_cap": cfg.get("confidence_cap"),
                    "require_evidence": list(cfg.get("require_evidence") or []),
                }
                for state, cfg in self.regime_constraints.items()
            },
            "method": self.sections.get("方法（必须按序体现在 evidence_list，每条以方括号类别名开头）")
            or self.sections.get("方法")
            or "",
            "bias": self.sections.get("偏见", ""),
            "failure_modes": self.sections.get("失败模式", ""),
            "state_rules": self.sections.get("状态敏感条款", ""),
            "source": self.path.name,
        }

    # -- 提示词 --------------------------------------------------------
    def system_prompt(self, regime_state: str) -> str:
        """正文 + 当前状态的契约注入（状态约束必须遵守，违反即输出无效）。"""
        constraint = self.regime_constraints.get(regime_state)
        if constraint is None:
            raise KeyError(
                f"{self.seat_id}: 未定义状态 {regime_state} 的 regime_constraints"
            )
        injection = (
            f"\n\n[REGIME={regime_state}]\n"
            f"当前状态约束（必须遵守，违反则输出无效）：\n"
            f"- 允许的 direction: {constraint.get('allow_direction')}\n"
            f"- confidence 上限: {constraint.get('confidence_cap')}\n"
        )
        required = constraint.get("require_evidence") or []
        if required:
            injection += f"- evidence_list 必须覆盖的证据类别: {required}\n"
        return self.body + injection

    # -- 校验 ----------------------------------------------------------
    def validate(
        self,
        out: SeatOutput,
        regime_state: str,
        strict_evidence: bool = True,
    ) -> SeatOutput:
        """按状态契约校验并收紧席位输出。

        * 方向不在允许范围 → 直接拒绝（ValueError）；
        * 置信度超上限 → 压到上限（不报错，因为这是契约收紧而非错误）；
        * seat_id / pack 不匹配 → 拒绝；
        * 状态要求的证据类别缺失 → 拒绝（``strict_evidence=False`` 时跳过，
          调用方一般先把置信度置零再放行）。

        ``strict_evidence=False`` 只放宽证据检查，其余约束照旧生效。
        """
        constraint = self.regime_constraints.get(regime_state)
        if constraint is None:
            raise KeyError(
                f"{self.seat_id}: 未定义状态 {regime_state} 的 regime_constraints"
            )
        allowed = list(constraint.get("allow_direction") or [])
        if out.direction not in allowed:
            raise ValueError(
                f"{self.seat_id}: direction={out.direction} not allowed in {regime_state}"
            )
        if out.seat_id != self.seat_id:
            raise ValueError(
                f"seat_id mismatch: expected {self.seat_id}, got {out.seat_id}"
            )
        if out.pack != self.pack:
            raise ValueError(f"pack mismatch: expected {self.pack}, got {out.pack}")
        required = list(constraint.get("require_evidence") or [])
        if required and strict_evidence:
            haystack = " ".join(out.evidence_list).lower()
            missing = [item for item in required if str(item).lower() not in haystack]
            if missing:
                raise ValueError(
                    f"{self.seat_id}: evidence 缺少要求的类别 {missing}（状态 {regime_state}）"
                )
        cap = constraint.get("confidence_cap")
        if cap is not None and out.confidence > float(cap):
            out = out.model_copy(update={"confidence": float(cap)})
        return out

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<SeatSpec {self.seat_id} pack={self.pack} file={self.path.name}>"


def _parse(path: Path) -> SeatSpec:
    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        raise ValueError(f"{path}: 缺少 YAML frontmatter")
    meta = yaml.safe_load(match.group(1)) or {}
    body = match.group(2)
    for key in ("seat_id", "pack", "display_name", "horizon", "regime_constraints"):
        if key not in meta:
            raise ValueError(f"{path}: frontmatter 缺少字段 {key}")
    constraints = meta["regime_constraints"] or {}
    missing = [state for state in REQUIRED_REGIMES if state not in constraints]
    if missing:
        raise ValueError(f"{path}: regime_constraints 未覆盖状态 {missing}")
    return SeatSpec(meta, body, path)


@lru_cache(maxsize=1)
def load_all() -> Dict[str, SeatSpec]:
    """扫描并加载全部席位（进程内缓存）。"""
    directory = SEATS_DIR
    if not directory.exists():
        raise FileNotFoundError(f"席位目录不存在: {directory}")
    seats: Dict[str, SeatSpec] = {}
    for md in sorted(directory.glob("*.md")):
        spec = _parse(md)
        if spec.seat_id in seats:
            raise ValueError(f"duplicate seat_id: {spec.seat_id}")
        seats[spec.seat_id] = spec
    if not seats:
        raise FileNotFoundError(f"席位目录为空: {directory}")
    return seats


def get(seat_id: str) -> SeatSpec:
    """按 seat_id 取席位定义。"""
    seats = load_all()
    if seat_id not in seats:
        raise KeyError(f"未知席位: {seat_id}（可用: {sorted(seats)}）")
    return seats[seat_id]


def reload() -> None:
    """清缓存重载（改完 md 之后用）。"""
    load_all.cache_clear()


def seat_ids() -> List[str]:
    return sorted(load_all())


def seats_by_pack() -> Dict[str, List[str]]:
    """按包归类席位 id。"""
    out: Dict[str, List[str]] = {}
    for seat in load_all().values():
        out.setdefault(seat.pack, []).append(seat.seat_id)
    return {pack: sorted(ids) for pack, ids in out.items()}


def pack_of(seat_id: str) -> str:
    return get(seat_id).pack


__all__ = [
    "SEATS_DIR",
    "REQUIRED_REGIMES",
    "SeatSpec",
    "load_all",
    "get",
    "reload",
    "seat_ids",
    "seats_by_pack",
    "pack_of",
]
