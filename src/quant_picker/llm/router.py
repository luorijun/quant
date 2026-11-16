"""MiniMax (OpenAI 兼容) 调用层。

职责：
1. 按规约 llm_routing 决定 thinking / effort（冲突消解见 config.resolve_llm_routing）。
2. 执行 MODULE 6 的 JSON 截断重试阶梯（先升 max_tokens / json_object / 剥离思考块，
   最后一次重试才关闭 thinking 并降温），绝不首个请求就关思考。
3. 429 不做立即重试，抛 DataRateLimitError 让上层切换数据源 / 降低并发。
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

# litellm 每次调用都会尝试去 GitHub 拉模型价格表；网络不通时白等 3 次超时（约 45 秒）。
# 本项目要求离线可用，直接用本地备份表。
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

from ..config import RoutingDecision, Settings, load_spec, resolve_llm_routing
from ..errors import AuthError, DataRateLimitError, JsonTruncationError, QuantPickerError

log = logging.getLogger(__name__)

_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def parse_json_response(text: str) -> Dict[str, Any]:
    """从模型输出中稳健地提取 JSON 对象。

    依次尝试：直接 json.loads -> 去 markdown 代码块 -> 截取首个 { 到最后一个 }。
    """
    if not text or not text.strip():
        raise JsonTruncationError("模型返回为空", {"text": text})
    candidate = text.strip()
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        fenced = re.search(r"```(?:json)?\s*(.+?)```", candidate, re.DOTALL)
        if fenced:
            try:
                parsed = json.loads(fenced.group(1).strip())
                return parsed
            except json.JSONDecodeError:
                candidate = fenced.group(1).strip()
        block = _JSON_BLOCK.search(candidate)
        if not block:
            raise JsonTruncationError("模型输出中没有可解析的 JSON", {"text": text[:500]})
        try:
            parsed = json.loads(block.group(0))
        except json.JSONDecodeError as exc:
            raise JsonTruncationError(
                "JSON 解析失败（可能被截断）", {"error": str(exc), "text": text[:500]}
            ) from exc
    if not isinstance(parsed, dict):
        raise JsonTruncationError("模型输出不是 JSON 对象", {"type": type(parsed).__name__})
    return parsed


class LLMRouter:
    """统一封装 MiniMax 调用。所有研究/投票 agent 都必须经过这里。"""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        spec: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.settings = settings or Settings.from_env()
        self.spec = spec if spec is not None else load_spec(self.settings.spec_path)
        self._last_decision: Optional[RoutingDecision] = None

    # ---------------------------------------------------------------
    # 内部：构造调用参数
    # ---------------------------------------------------------------
    def _decision(
        self,
        tier: str,
        force_thinking: Optional[str] = None,
    ) -> RoutingDecision:
        decision = resolve_llm_routing(
            self.spec,
            model_id=self.settings.minimax_model,
            tier=tier,
            thinking_mode=force_thinking or self.settings.thinking_mode,
            pass_output_config=self.settings.pass_output_config,
        )
        self._last_decision = decision
        return decision

    def _call_kwargs(
        self,
        messages: List[Dict[str, str]],
        decision: RoutingDecision,
        max_tokens: int,
        temperature: float,
        json_mode: bool,
        timeout: Optional[int] = None,
    ) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = {
            "model": f"openai/{decision.model_id}",
            "messages": messages,
            "base_url": self.settings.minimax_api_base,
            "api_key": self.settings.minimax_api_key,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if timeout:
            # 不设的话 litellm 默认 600s，配合重试阶梯会让一次调用拖到几十分钟
            kwargs["timeout"] = int(timeout)
        extra = decision.extra_body()
        if json_mode:
            extra["response_format"] = {"type": "json_object"}
        if extra:
            kwargs["extra_body"] = extra
        return kwargs

    @staticmethod
    def _is_rate_limit(exc: Exception) -> bool:
        text = str(exc).lower()
        return "429" in text or "rate limit" in text or "too many requests" in text

    @staticmethod
    def _is_auth_error(exc: Exception) -> bool:
        text = str(exc).lower()
        return "401" in text or "403" in text or "unauthorized" in text or "api key" in text

    @staticmethod
    def _is_truncation(exc: Exception) -> bool:
        text = str(exc).lower()
        return "max_tokens" in text or "finish_reason" in text or "truncat" in text

    # ---------------------------------------------------------------
    # 公共调用
    # ---------------------------------------------------------------
    def complete_text(
        self,
        messages: List[Dict[str, str]],
        tier: str = "research_agents",
        max_tokens: int = 4096,
        temperature: float = 0.3,
        json_mode: bool = True,
        timeout: Optional[int] = None,
        thinking: Optional[str] = None,
    ) -> Tuple[str, RoutingDecision]:
        """调用 MiniMax，返回 (文本, 路由决策)。

        ``thinking`` 覆盖规约里的思考开关（``None`` 表示按规约走，``"disabled"`` 表示关掉）。
        失败时抛 AuthError / DataRateLimitError / JsonTruncationError。
        """
        try:
            import litellm  # noqa: PLC0415 - 延迟导入，未安装时不影响离线运行
        except ImportError as exc:  # pragma: no cover
            raise AuthError(
                "litellm 未安装，无法调用 LLM（pip install litellm）",
                {"hint": "pip install -r requirements.txt"},
            ) from exc

        if not self.settings.minimax_api_key:
            raise AuthError("缺少 MINIMAX_API_KEY，请在 .env 中配置", {"var": "MINIMAX_API_KEY"})

        decision = self._decision(tier, force_thinking=thinking)
        kwargs = self._call_kwargs(messages, decision, max_tokens, temperature, json_mode, timeout)

        try:
            response = litellm.completion(**kwargs)
        except Exception as exc:  # noqa: BLE001
            if self._is_rate_limit(exc):
                raise DataRateLimitError(
                    "LLM 429 限流：不要立即重试，请降低并发或切换模型",
                    {"tier": tier, "error": str(exc)[:300]},
                ) from exc
            if self._is_auth_error(exc):
                raise AuthError(
                    "LLM 鉴权失败：检查 MINIMAX_API_BASE 是否与 API_KEY 匹配且以 /v1 结尾",
                    {"base": self.settings.minimax_api_base, "error": str(exc)[:300]},
                ) from exc
            raise

        try:
            message = response.choices[0].message
        except (AttributeError, IndexError, KeyError) as exc:
            raise JsonTruncationError(
                "模型返回结构异常", {"response": str(response)[:300]}
            ) from exc

        text = getattr(message, "content", "") or ""
        reasoning = getattr(message, "reasoning_content", "") or ""
        finish_reason = getattr(response.choices[0], "finish_reason", "") or ""
        if finish_reason == "length" and not text.strip():
            raise JsonTruncationError(
                "模型输出被 max_tokens 截断",
                {"max_tokens": max_tokens, "finish_reason": finish_reason},
            )
        if not text.strip() and reasoning.strip():
            # 思考块吃掉了全部输出预算，退而使用思考内容
            text = reasoning
        return text, decision

    def complete_json(
        self,
        messages: List[Dict[str, str]],
        tier: str = "research_agents",
        max_tokens: int = 4096,
        temperature: float = 0.3,
        timeout: Optional[int] = None,
        max_steps: Optional[int] = None,
    ) -> Tuple[Dict[str, Any], RoutingDecision]:
        """要求模型返回 JSON 对象，按截断重试阶梯处理失败。

        ``timeout`` 是**单次** HTTP 调用的超时秒数（不传则沿用 litellm 默认 600s）；
        ``max_steps`` 限制重试阶梯长度（不传则用完整 4 级）。
        """
        if not self.settings.minimax_api_key:
            # 与 complete_text 保持一致：缺凭据直接失败，不要白发一次 401 请求
            raise AuthError("缺少 MINIMAX_API_KEY，请在 .env 中配置", {"var": "MINIMAX_API_KEY"})

        ladder: List[Dict[str, Any]] = [
            {"max_tokens": max_tokens, "temperature": temperature, "thinking": None, "json": True},
            {"max_tokens": max(8192, max_tokens), "temperature": temperature, "thinking": None, "json": True},
            {"max_tokens": max(8192, max_tokens), "temperature": 0.0, "thinking": None, "json": True},
            {"max_tokens": max(8192, max_tokens), "temperature": 0.0, "thinking": "disabled", "json": True},
        ]
        if max_steps:
            ladder = ladder[: max(1, int(max_steps))]
        last_error: Optional[Exception] = None

        for index, step in enumerate(ladder):
            decision = self._decision(tier, force_thinking=step.get("thinking"))
            try:
                kwargs = self._call_kwargs(
                    messages, decision, step["max_tokens"], step["temperature"], step["json"], timeout
                )
                import litellm  # noqa: PLC0415

                response = litellm.completion(**kwargs)
                message = response.choices[0].message
                text = getattr(message, "content", "") or ""
                reasoning = getattr(message, "reasoning_content", "") or ""
                if not text.strip() and reasoning.strip():
                    # 思考块吃掉全部预算：把思考内容也尝试当作 JSON 源
                    text = reasoning
                return parse_json_response(text), decision
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if isinstance(exc, (AuthError, DataRateLimitError)):
                    raise
                if not self._is_truncation(exc) and not isinstance(exc, JsonTruncationError):
                    log.warning("LLM 调用失败(非截断)，不重试: %s", exc)
                    raise
                log.warning(
                    "JSON 截断/解析失败，按阶梯重试 (第 %d 次): %s", index + 1, exc
                )

        raise JsonTruncationError(
            "JSON 重试阶梯全部失败",
            {"error": str(last_error)[:300] if last_error else "unknown"},
        )


    # ---------------------------------------------------------------
    # 结构化输出（方案 F12）
    # ---------------------------------------------------------------
    def complete_structured(
        self,
        messages: List[Dict[str, str]],
        response_model: Any,
        tier: str = "research_agents",
        max_tokens: int = 4096,
        temperature: float = 0.3,
        max_retries: int = 3,
        timeout: Optional[int] = None,
    ) -> Any:
        """要求模型返回符合 pydantic 模型的结构，并返回**已校验的模型实例**。

        方案 F12 原本依赖 ``instructor`` 包。本机离线轮子里没有该包，且项目要求
        「零新增依赖 / 离线可用」，因此这里用**原生实现等价语义**：

        * Instructor：格式或语义校验失败 → 把 ``ValidationError`` 回注给模型自修复；
        * 本实现：同样回注 + 重试（默认 3 次），外层仍套 MODULE 6 的 JSON 截断阶梯。

        两次失败的责任边界不同：
        * 截断（token 不够）由 ``complete_json`` 的阶梯处理；
        * 校验失败（字段缺失/类型不对/违反契约）由这里的回注重试处理。
        """
        from pydantic import ValidationError  # noqa: PLC0415

        current = list(messages)
        last_error: Optional[Exception] = None
        for attempt in range(max(1, int(max_retries))):
            try:
                data, _ = self.complete_json(
                    current,
                    tier=tier,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    timeout=timeout,
                )
            except (AuthError, DataRateLimitError):
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                log.warning("结构化输出调用失败 (第 %d 次): %s", attempt + 1, exc)
                continue
            try:
                return response_model.model_validate(data)
            except ValidationError as exc:
                last_error = exc
                log.warning(
                    "结构化校验失败 (第 %d 次): %s", attempt + 1, str(exc)[:200]
                )
                # 把错误回注给模型自修复（Instructor 的核心行为）
                current = current + [
                    {
                        "role": "user",
                        "content": (
                            "上一次输出不符合约定的 JSON 结构，校验错误如下：\n"
                            f"{str(exc)[:1200]}\n\n"
                            "请只输出修正后的 JSON 对象，不要解释、不要 markdown 代码块。"
                        ),
                    }
                ]
        raise QuantPickerError(
            "结构化输出多次重试仍未通过校验",
            {
                "model": getattr(response_model, "__name__", str(response_model)),
                "error": str(last_error)[:400] if last_error else "unknown",
            },
        )


__all__ = ["LLMRouter", "parse_json_response"]