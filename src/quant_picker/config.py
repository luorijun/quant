"""MODULE 1: INFRASTRUCTURE & ROUTING — 配置与规约加载。

- 环境变量：.env / 系统环境变量
- 规约：config/agent_spec.yaml（唯一真相源）
- LLM 路由：精确 model_id 命中优先于正则命中，见 routing_resolution。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

# 包目录与路径解析
# 源码运行：src/quant_picker/config.py -> 仓库根 = parents[2]
# pip 安装：site-packages/quant_picker/config.py -> 找不到仓库根，用包内自带配置
PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[1] if len(PACKAGE_DIR.parents) > 1 else PACKAGE_DIR
PROJECT_ROOT = REPO_ROOT if (REPO_ROOT / "config").exists() else PACKAGE_DIR


def _resolve(*candidates: Path) -> Path:
    """按顺序返回第一个存在的路径（都不存在则返回第一个）。"""
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


SPEC_PATH = _resolve(
    # 仓库根 config/ 是**唯一真相源**，优先于包内副本；
    # 包内副本只在「已安装为 wheel、仓库根不存在」时兜底（由 scripts/build_package.py 同步）。
    REPO_ROOT / "config" / "agent_spec.yaml",
    PACKAGE_DIR / "config" / "agent_spec.yaml",
)
SYSTEM_PROMPT_PATH = _resolve(
    REPO_ROOT / "config" / "system_prompt.md",
    PACKAGE_DIR / "config" / "system_prompt.md",
)
REGIME_CONFIG_PATH = _resolve(
    REPO_ROOT / "config" / "regime.yaml",
    PACKAGE_DIR / "config" / "regime.yaml",
)


def cache_dir() -> Path:
    """缓存目录。

    优先级：QUANT_CACHE_DIR 环境变量 > 仓库检出目录下的 cache/ > 用户缓存目录。
    判定"仓库检出"用 pyproject.toml（site-packages 里没有这个文件），
    避免安装态把缓存写进 site-packages。
    """
    load_dotenv_if_present()
    env = os.environ.get("QUANT_CACHE_DIR")
    if env:
        return Path(env)
    if (PROJECT_ROOT / "pyproject.toml").exists():
        return PROJECT_ROOT / "cache"
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(base) / "quant_picker" / "cache"


# ==========================================
# .env 加载
# ==========================================
def load_dotenv_if_present(env_path: Optional[Path] = None) -> None:
    """加载 .env。

    查找顺序：显式路径 -> 当前工作目录 -> 仓库根 -> 用户目录(~/.quant_picker/.env)。
    安装成 pip 包后仓库根不存在，此时用当前目录或用户目录的 .env。
    """
    candidates: List[Path] = []
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(Path.cwd() / ".env")
    candidates.append(PROJECT_ROOT / ".env")
    candidates.append(Path.home() / ".quant_picker" / ".env")

    path = next((c for c in candidates if c.exists()), None)
    if path is None:
        return
    try:  # pragma: no cover - 环境相关
        from dotenv import load_dotenv

        load_dotenv(path, override=False)
        return
    except Exception:  # pragma: no cover
        pass
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(key: str, default: float) -> float:
    raw = os.environ.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(key: str, default: int) -> int:
    raw = os.environ.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


# ==========================================
# Settings
# ==========================================
@dataclass
class Settings:
    """运行时设置。所有字段均可通过环境变量覆盖。"""

    # LLM
    minimax_api_base: str = "https://api.minimaxi.com/v1"
    minimax_api_key: str = ""
    minimax_model: str = "MiniMax-M3.1-Flash"

    # 数据源
    tushare_token: str = ""
    fred_api_key: str = ""

    # 运行参数
    market: str = "cn"
    top_n: int = 10
    max_concurrency: int = 10
    agent_timeout: int = 60
    # 席位 agent 的超时：席位提示词更长、输出更厚（证据链 + 证伪条件），
    # 实测单席 70~90 秒，60 秒会把好结果掐掉。
    seat_timeout: int = 180
    thinking_mode: str = "enabled"
    pass_output_config: bool = True

    # 筛选参数
    pe_ratio: float = 0.8  # PE 阈值 = 市场正 PE 中位数 × 该系数
    max_per_industry: int = 1  # 申万一级行业最多保留几只
    enrich_limit: int = 500  # 单次基本面补全额度（候选股数）

    # 可选哨兵端点
    gpr_endpoint: str = ""
    eu_spread_endpoint: str = ""
    pizzint_endpoint: str = ""
    huaqiangbei_endpoint: str = ""
    us10y_endpoint: str = ""
    us10y_value: Optional[float] = None

    # 规约里的额外运行项
    external_delphi_enabled: bool = False
    external_delphi_entrypoint: str = ""

    # 攻防火控状态（regime）
    # 默认 False：regime 探测要拉指数/债券行情，**不放进筛选热路径**，
    # 由调用方（MCP 工具 / Web 入口）在边界上显式探测一次并注入。
    auto_detect_regime: bool = False
    regime_timeout: int = 30

    spec_path: Path = field(default=SPEC_PATH)

    @classmethod
    def from_env(cls, spec_path: Optional[Path] = None) -> "Settings":
        load_dotenv_if_present()
        spec = load_spec(spec_path)
        ext = spec.get("core_pipeline", {}).get("external_delphi", {}) or {}

        settings = cls(
            minimax_api_base=os.environ.get("MINIMAX_API_BASE", cls.minimax_api_base).rstrip("/"),
            minimax_api_key=os.environ.get("MINIMAX_API_KEY", ""),
            minimax_model=os.environ.get("MINIMAX_MODEL", cls.minimax_model),
            tushare_token=os.environ.get("TUSHARE_TOKEN", ""),
            fred_api_key=os.environ.get("FRED_API_KEY", ""),
            market=os.environ.get("QUANT_MARKET", cls.market),
            top_n=_env_int("QUANT_TOP_N", cls.top_n),
            max_concurrency=_env_int("QUANT_MAX_CONCURRENCY", cls.max_concurrency),
            agent_timeout=_env_int("QUANT_AGENT_TIMEOUT", cls.agent_timeout),
            seat_timeout=_env_int("QUANT_SEAT_TIMEOUT", cls.seat_timeout),
            thinking_mode=os.environ.get("QUANT_THINKING_MODE", cls.thinking_mode),
            pass_output_config=_env_bool("QUANT_PASS_OUTPUT_CONFIG", cls.pass_output_config),
            pe_ratio=_env_float("QUANT_PE_RATIO", cls.pe_ratio),
            max_per_industry=_env_int("QUANT_MAX_PER_INDUSTRY", cls.max_per_industry),
            enrich_limit=_env_int("QUANT_ENRICH_LIMIT", cls.enrich_limit),
            gpr_endpoint=os.environ.get("QUANT_GPR_ENDPOINT", ""),
            eu_spread_endpoint=os.environ.get("QUANT_EU_SPREAD_ENDPOINT", ""),
            pizzint_endpoint=os.environ.get("QUANT_PIZZINT_ENDPOINT", ""),
            huaqiangbei_endpoint=os.environ.get("QUANT_HUAIQIANGBEI_ENDPOINT", ""),
            us10y_endpoint=os.environ.get("QUANT_US10Y_ENDPOINT", ""),
            us10y_value=(
                _env_float("QUANT_US10Y_VALUE", float("nan"))
                if os.environ.get("QUANT_US10Y_VALUE")
                else None
            ),
            external_delphi_enabled=bool(ext.get("enabled", False)),
            external_delphi_entrypoint=os.environ.get("DELPHI_ENTRYPOINT", ext.get("entrypoint", "") or ""),
            auto_detect_regime=_env_bool("QUANT_AUTO_DETECT_REGIME", cls.auto_detect_regime),
            regime_timeout=_env_int("QUANT_REGIME_TIMEOUT", cls.regime_timeout),
        )
        if spec_path is not None:
            settings.spec_path = Path(spec_path)
        return settings

    # -- 校验 ----------------------------------------------------------
    def validate_llm(self) -> None:
        """缺少 LLM 凭据时给出明确原因（MODULE 6 auth_fail）。"""
        from .errors import AuthError

        if not self.minimax_api_key:
            raise AuthError("缺少 MINIMAX_API_KEY，请在 .env 中配置", {"var": "MINIMAX_API_KEY"})
        if not self.minimax_api_base.endswith("/v1"):
            raise AuthError(
                "MINIMAX_API_BASE 必须以 /v1 结尾",
                {"base": self.minimax_api_base, "hint": "https://api.minimaxi.com/v1"},
            )


# ==========================================
# 规约加载
# ==========================================
@lru_cache(maxsize=8)
def _load_spec_cached(path_str: str, mtime: float) -> Dict[str, Any]:
    path = Path(path_str)
    if not path.exists():
        raise FileNotFoundError(f"规约文件不存在: {path}")
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_spec(spec_path: Optional[Path] = None) -> Dict[str, Any]:
    """加载并缓存 config/agent_spec.yaml。"""
    path = Path(spec_path) if spec_path else SPEC_PATH
    if not path.exists():
        return {}
    mtime = path.stat().st_mtime
    return _load_spec_cached(str(path), mtime)


def load_system_prompt() -> str:
    """读取 config/system_prompt.md 作为 LLM system prompt。"""
    if SYSTEM_PROMPT_PATH.exists():
        return SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
    return ""


def spec_get(spec: Dict[str, Any], dotted: str, default: Any = None) -> Any:
    """按点号路径取值：spec_get(spec, "screener_engine.stage_1_quant_filter.output", 200)。"""
    node: Any = spec
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


# ==========================================
# LLM 路由解析（含规格冲突消解）
# ==========================================
@dataclass
class RoutingDecision:
    """一次 LLM 调用的最终参数决策。"""

    model_id: str
    thinking: Dict[str, Any]
    output_config: Dict[str, Any]
    constraint: str = ""
    matched_rule: str = "default"
    notes: List[str] = field(default_factory=list)

    def extra_body(self) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if self.thinking:
            body["thinking"] = self.thinking
        if self.output_config:
            body["output_config"] = self.output_config
        return body


def resolve_llm_routing(
    spec: Dict[str, Any],
    model_id: str,
    tier: str = "research_agents",
    thinking_mode: Optional[str] = None,
    pass_output_config: bool = True,
) -> RoutingDecision:
    """按规约 llm_routing 决定 thinking / effort 参数。

    消解规则（见 agent_spec.yaml -> infrastructure_config.routing_resolution）：

    R1 精确 model_id 命中优先于正则命中
    R2 正则分支只作用于其它 M3 变体
    R3 JSON 截断重试阶梯由 llm/router.py 执行
    R4 环境变量 QUANT_THINKING_MODE 可强制覆盖
    """
    resolution = spec_get(
        spec, "infrastructure_config.routing_resolution", {}
    ) or {}
    exact_wins = bool(resolution.get("exact_match_wins_over_regex", True))

    rules: List[Dict[str, Any]] = list(
        spec_get(spec, "infrastructure_config.llm_routing", []) or []
    )

    exact_rule: Optional[Dict[str, Any]] = None
    regex_rule: Optional[Dict[str, Any]] = None
    for rule in rules:
        if rule.get("model_id") == model_id:
            exact_rule = rule
        elif rule.get("model_id_regex") and re.search(rule["model_id_regex"], model_id):
            regex_rule = regex_rule or rule

    notes: List[str] = []
    if exact_rule is not None and (exact_wins or regex_rule is None):
        rule = exact_rule
        matched = f"exact:{model_id}"
    elif regex_rule is not None:
        rule = regex_rule
        matched = f"regex:{regex_rule.get('model_id_regex')}"
    else:
        rule = {}
        matched = "default"

    params = dict(rule.get("params", {}) or {})
    thinking: Dict[str, Any] = dict(params.get("thinking", {}) or {})
    tier_params = dict(params.get(tier, {}) or {})
    # 规约写法：params.<tier>.output_config.effort
    output_config = dict(tier_params.get("output_config", {}) or {})
    if "effort" in tier_params and "effort" not in output_config:
        output_config["effort"] = tier_params["effort"]

    # 精确命中的规则里，thinking 是通过 constraint 文字声明的（FORBIDDEN disabled）
    constraint = str(rule.get("constraint", "") or "")
    if exact_rule is not None and "forbidden" in constraint.lower() and "disabled" in constraint.lower():
        thinking = {"type": "enabled"}
        notes.append("精确规则命中：按 Iron Rule 强制 thinking=enabled")

    # 正则分支默认关闭思考（其它 M3 变体）
    if not thinking and matched.startswith("regex:"):
        thinking = {"type": "disabled"}
        notes.append("正则分支命中其它 M3 变体：thinking=disabled")

    # R4: 环境变量强制覆盖
    if thinking_mode:
        mode = thinking_mode.strip().lower()
        if mode in {"enabled", "disabled"}:
            if thinking.get("type") != mode:
                notes.append(f"环境变量 QUANT_THINKING_MODE 覆盖 thinking -> {mode}")
            thinking = {"type": mode}

    if not pass_output_config:
        output_config = {}
        notes.append("QUANT_PASS_OUTPUT_CONFIG=false：不透传 output_config")

    return RoutingDecision(
        model_id=model_id,
        thinking=thinking,
        output_config=output_config,
        constraint=constraint,
        matched_rule=matched,
        notes=notes,
    )


__all__ = [
    "PROJECT_ROOT",
    "SPEC_PATH",
    "SYSTEM_PROMPT_PATH",
    "Settings",
    "load_dotenv_if_present",
    "load_spec",
    "load_system_prompt",
    "spec_get",
    "resolve_llm_routing",
    "RoutingDecision",
]
