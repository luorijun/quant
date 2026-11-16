"""AI 策略助手：对话式协作，让用户用自然语言写出/改出自己的交易策略。

对标 QuantDinger 指标 IDE 的「AI 协作」面板：

* **对话式** —— 前端维护多轮历史，后端透传给模型，支持追问与连续迭代。
* **双模式自动判定** —— 纯提问只回解释不动代码；要求修改才返回新代码。
* **改动自动应用 + 行级 diff 高亮** —— 后端用 difflib 算行级 diff，前端渲染。
* **AI 不拥有特权** —— 产物一律重新送进 ``compile_strategy_v2`` 沙箱校验，
  校验不过就返回错误码并把错误喂回模型让它自己改（最多 N 轮）。
  AI 无法绕过沙箱：文件读写、网络、子进程、eval/exec 照样被拦。
* **凭据不出服务端** —— LLM 调用只在后端发生，前端永远拿不到 key。
* **标的可用性** —— 把行情缓存里可用的标的喂进提示词，否则回测取不到数据。
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Sequence

__all__ = [
    "AIAuthorError",
    "generate_strategy",
    "chat",
    "compute_diff",
    "CONTRACT_PROMPT",
]

log = logging.getLogger(__name__)


class AIAuthorError(Exception):
    """AI 写作失败（code 为机器可读标识）。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


# ==========================================
# 契约提示
# ==========================================
CONTRACT_PROMPT = """你是「防守型量化选股」平台的策略工程师，同时兼任用户的策略研究助手。

## 两种回应模式

1. **用户只是提问**（问逻辑、问参数、问为什么、问某种现象）——**只返回 `reply` 字段**，
   用自然语言解释，**不要返回 `code` 字段**。
2. **用户要求写或改策略**——返回完整的 `code` 字段与 `reply` 字段。

判断标准：如果一句话不需要产生策略代码就能回答，就只回 `reply`。

## 策略必须满足的形态

```python
def initialize(context):
    context.set_universe(["000568.SZ"])
    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])


def handle_data(context, data):
    # 每根 bar 调一次
    ...
```

- `initialize(context)` **必须存在**；`handle_data(context, data)` **必须存在**。
- 两个函数的参数名不要改（`context` / `data`）。

## context 可用 API

| 调用 | 说明 |
|---|---|
| `context.set_universe([...])` | 声明标的池，A 股代码形如 `600519.SH` / `000568.SZ` |
| `context.subscribe(frequency="1d", fields=[...])` | 订阅字段：`open/high/low/close/volume` |
| `context.set_warmup(20)` | 预热 bar 数，指标需要足够历史才可靠 |
| `context.set_benchmark("000568.SZ")` | 基准 |
| `context.params` | 外部传入的参数字典 |
| `context.current_dt` | 当前 bar 的日期 |
| `context.previous_trading_date` | 上一根 bar 的日期 |
| `context.portfolio.starting_cash / available_cash / total_value` | 组合资金 |
| `context.portfolio.positions` | 持仓字典 |

## data 可用 API

| 调用 | 返回 |
|---|---|
| `data.history(["000568.SZ"], 20, "close")` | `{symbol: DataFrame}`，字段为 close 时的 DataFrame |
| `data.history("000568.SZ", 20, ["close", "volume"])` | 单标的 DataFrame |
| `data.current("000568.SZ", "close")` | 当前 bar 的收盘价（float 或 None） |
| `data["000568.SZ"]` | 截至当前 bar 的完整 DataFrame |

**`data.history` 返回的 DataFrame 包含 date / open / high / low / close / volume 列**，行数不超过请求的 count。
**注意**：拿到的是"截至当前 bar"的历史，不含未来数据。

## 下单 API

| 调用 | 语义 |
|---|---|
| `order_target_percent(symbol, percent, reason="...")` | **最常用**。目标仓位 = 总资产的 percent（0.3 = 30%），自动算差额 |
| `order_target(symbol, amount)` | 目标持股数 |
| `order_target_value(symbol, value)` | 目标市值 |
| `order_value(symbol, value)` | 增减指定市值 |
| `order(symbol, amount)` | 增减指定股数 |

可选参数：`reason`（写清楚为什么）、`stop_loss_pct`（如 0.08 = 止损 8%）、
`take_profit_pct`（如 0.25 = 止盈 25%）。

## 其它

- `get_position(symbol)` → 含 `amount` / `avg_cost` / `last_price` 的对象
- `get_positions()` → `{symbol: position}`
- 可用 import：`numpy as np`、`pandas as pd`（仅此两个，别的会被沙箱拒绝）

## 沙箱红线（违反会被直接拒绝）

不允许：`open()` / 文件读写、任何网络访问、`subprocess`、`socket`、
`eval` / `exec` / `__import__`、`os.system`、dunder 逃逸。

## 只能用的 Python 内建函数（白名单，用了别的直接被拒）

类型构造：`bool` `int` `float` `str` `bytes` `list` `tuple` `dict` `set` `frozenset` `range`
数学比较：`abs` `round` `pow` `min` `max` `sum` `divmod`
迭代：`len` `enumerate` `zip` `map` `filter` `sorted` `reversed` `iter` `next` `all` `any`
字符串/表示：`repr` `ascii` `ord` `bin` `hex` `oct` `hash`
类型检查：`isinstance` `issubclass` `hasattr` `callable`
输出：`print`
异常：`Exception` `ValueError` `TypeError` `KeyError` `IndexError` `AttributeError`
`ZeroDivisionError` `StopIteration` `RuntimeError` `OverflowError` `ArithmeticError`
`NotImplementedError` `NameError` `ImportError`

**特别提醒**：不能用 `getattr`、`setattr`、`type`、`eval`、`exec`、`format`、`chr`——
它们被沙箱**故意**排除（反射 gadget），用了会被契约直接拒绝。

## 只能 import 这些模块

`numpy as np`、`pandas as pd`、`math`、`json`、`datetime`、`time`、
`collections`、`functools`、`itertools`、`statistics`、`decimal`、`fractions`、`copy`

## 模块级只能写字面量（会被契约拒绝）

契约层要求**所有模块级赋值都必须是字面量**（数字或字符串），不能是表达式：

```python
SYMBOL = "000568.SZ"        # 可以
FAST_WINDOW = 20            # 可以
HISTORY_WINDOW = 61         # 可以
HISTORY_WINDOW = SLOW + 1   # 不行！会被拒绝
```

需要计算的值请在函数内部算。最稳妥的做法是**不写模块级常量**，
把数值直接写在函数体里。

## 成交与成本语义（写策略时必须考虑）

- 第 T 根 bar 产生的订单，在**第 T+1 根 bar 的开盘价**成交。
- 佣金与不利滑点单边各 0.05%，已经含在成交价与收益里。
- 止损/止盈用当根 bar 的 low/high 判定。

## 输出格式（严格遵守）

需要写或改策略时，输出**恰好**是：

````
```python
<完整的策略源码，不要包在别的文字里>
```

说明：<两三句话说明策略逻辑与买卖依据>
注意：<要点1>
注意：<要点2>
````

只提问、只需要解释时，**不要输出代码块**，直接用自然语言回答。
"""


# ==========================================
# 工具
# ==========================================
_CODE_FENCE = re.compile(r"```(?:python|py)?\s*\n(.+?)```", re.DOTALL)


def _parse_model_output(text: str) -> Dict[str, Any]:
    """把模型输出拆成 code / reply / notes。

    用「围栏代码块 + 说明文字」而不是 JSON：策略代码里满是 ``{`` ``}``，
    让模型输出 JSON 包裹代码天生脆弱（括号配对会抓错）。
    """
    raw = (text or "").strip()
    code = ""
    remainder = raw

    match = _CODE_FENCE.search(raw)
    if match:
        code = match.group(1).strip()
        remainder = (raw[: match.start()] + "\n" + raw[match.end() :]).strip()
    elif "def initialize" in raw and "def handle_data" in raw:
        # 没包围栏，但确实是策略源码
        code = raw
        remainder = ""

    # 说明 / 注意
    explanation = ""
    notes: List[str] = []
    for line in remainder.splitlines():
        text_line = line.strip()
        if not text_line:
            continue
        if text_line.startswith("说明：") or text_line.startswith("说明:"):
            explanation = text_line.split("：", 1)[-1].split(":", 1)[-1].strip()
        elif text_line.startswith("注意：") or text_line.startswith("注意:"):
            notes.append(text_line.split("：", 1)[-1].split(":", 1)[-1].strip())
        elif not explanation and not notes and not code:
            explanation = text_line

    return {"code": code, "reply": explanation or remainder, "notes": notes}


def _extract_code(payload: Dict[str, Any]) -> str:
    """兼容旧的 JSON 形态 payload。"""
    code = str(payload.get("code") or "").strip()
    if code.startswith("```"):
        lines = code.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        code = "\n".join(lines).strip()
    return code


def compute_diff(old_code: str, new_code: str) -> List[Dict[str, str]]:
    """行级 diff，给前端做高亮。

    返回 ``[{"op": "same"|"add"|"del", "text": "..."}, ...]``。
    """
    old_lines = (old_code or "").splitlines()
    new_lines = (new_code or "").splitlines()
    out: List[Dict[str, str]] = []
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for line in old_lines[i1:i2]:
                out.append({"op": "same", "text": line})
        elif tag == "delete":
            for line in old_lines[i1:i2]:
                out.append({"op": "del", "text": line})
        elif tag == "insert":
            for line in new_lines[j1:j2]:
                out.append({"op": "add", "text": line})
        else:  # replace
            for line in old_lines[i1:i2]:
                out.append({"op": "del", "text": line})
            for line in new_lines[j1:j2]:
                out.append({"op": "add", "text": line})
    return out


def _validate(code: str) -> Optional[Dict[str, str]]:
    """用沙箱校验代码；通过返回 None，不通过返回 {code, message}。"""
    try:
        from ..app.strategies import compile_strategy

        compile_strategy(code)
        return None
    except Exception as exc:  # noqa: BLE001
        return {
            "code": str(getattr(exc, "code", "") or "strategy_contract_invalid"),
            "message": str(exc),
        }


def _manifest_of(code: str) -> Optional[Dict[str, Any]]:
    try:
        from ..app.strategies import compile_strategy

        return compile_strategy(code)
    except Exception:  # noqa: BLE001
        return None


def _is_truncation(exc: Exception) -> bool:
    """判断是不是输出被 max_tokens 截断。"""
    name = type(exc).__name__
    text = str(exc)
    return "JsonTruncation" in name or "截断" in text


def _llm_error_message(exc: Exception) -> str:
    """把 LLM 服务的报错翻译成人能看懂的说明。"""
    name = type(exc).__name__
    text = str(exc)
    if "BadRequest" in name or "invalid params" in text:
        return (
            "AI 服务拒绝了该请求（可能被内容过滤拦截，或参数不合法）。"
            "换一种描述再试，或直接手写策略代码。"
        )
    if "Timeout" in name or "timeout" in text.lower():
        return "AI 调用超时，请稍后重试或缩短需求描述。"
    if "Auth" in name or "401" in text:
        return "AI 服务鉴权失败，请检查 MINIMAX_API_KEY 配置。"
    if "RateLimit" in name or "429" in text:
        return "AI 服务限流，请稍后重试。"
    return f"AI 调用失败：{text[:200]}"


# ==========================================
# 提示词组装
# ==========================================
def _symbols_block(available_symbols: Optional[Sequence[str]]) -> str:
    if not available_symbols:
        return ""
    return (
        "\n\n## 当前可用的行情标的（缓存里只有这些，再写别的标的回测会取不到数据）\n"
        + ", ".join(list(available_symbols)[:60])
        + "\n请只从上面这个列表里选标的。"
    )


def _build_messages(
    instruction: str,
    current_code: Optional[str],
    available_symbols: Optional[Sequence[str]],
    history: Optional[Sequence[Dict[str, str]]] = None,
) -> List[Dict[str, str]]:
    messages: List[Dict[str, str]] = [{"role": "system", "content": CONTRACT_PROMPT}]

    # 历史对话（去掉 system，只保留 user/assistant）
    for item in history or []:
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})

    symbols_block = _symbols_block(available_symbols)

    if current_code and current_code.strip():
        messages.append(
            {
                "role": "user",
                "content": (
                    "这是当前策略源码：\n\n"
                    "```python\n"
                    f"{current_code.strip()}\n"
                    "```\n\n"
                    "需求：\n"
                    f"{instruction.strip()}"
                    f"{symbols_block}\n\n"
                    "请在保留原有有效逻辑的前提下按需求修改，返回**完整的新源码**。"
                ),
            }
        )
    else:
        messages.append(
            {
                "role": "user",
                "content": (
                    "需求：\n"
                    f"{instruction.strip()}"
                    f"{symbols_block}\n\n"
                    "请写出完整可执行的策略源码。"
                ),
            }
        )
    return messages


# ==========================================
# 主入口
# ==========================================
def chat(
    instruction: str,
    current_code: Optional[str] = None,
    history: Optional[Sequence[Dict[str, str]]] = None,
    available_symbols: Optional[Sequence[str]] = None,
    router: Any = None,
    settings: Any = None,
    spec: Optional[Dict[str, Any]] = None,
    timeout: Optional[int] = None,
    max_attempts: int = 3,
) -> Dict[str, Any]:
    """与 AI 对话一次。

    返回::

        {
          "reply",        # AI 的自然语言回复
          "intent",       # "ask" | "edit"
          "code",         # 新代码（edit 模式才有）
          "changed",      # 代码是否变了
          "diff",         # 行级 diff
          "explanation", "notes", "model",
          "valid", "error", "manifest", "attempts",
        }
    """
    if not (instruction or "").strip():
        raise AIAuthorError("empty_instruction", "请先描述你的需求")

    if router is None:
        from ..config import Settings, load_spec
        from ..llm.router import LLMRouter

        settings = settings or Settings.from_env()
        spec = spec if spec is not None else load_spec(settings.spec_path)
        router = LLMRouter(settings=settings, spec=spec)

    effective_timeout = int(timeout or getattr(settings, "agent_timeout", 60) or 60)
    # 单次 HTTP 调用的超时（不传的话 litellm 默认 600s，会把一次请求拖成十几分钟）
    call_timeout = max(30, min(int(effective_timeout), 120))
    # 外层改写循环的总时长预算
    total_budget = float(call_timeout) * 3 + 30.0
    deadline = time.monotonic() + total_budget
    # 思考模式按规约默认开启；一旦思考吃光预算就降级为关闭思考
    thinking: Optional[str] = None

    messages = _build_messages(instruction, current_code, available_symbols, history)

    reply = ""
    code = ""
    explanation = ""
    notes: List[str] = []
    model = ""
    last_error: Optional[Dict[str, str]] = None
    attempts_used = 0

    for attempt in range(1, max(1, int(max_attempts)) + 1):
        attempts_used = attempt
        try:
            text, decision = router.complete_text(
                messages,
                "research_agents",
                8192,
                0.2,
                False,      # json_mode=False：代码用围栏块承载，不用 JSON 包裹
                call_timeout,
                thinking,
            )
        except Exception as exc:  # noqa: BLE001
            # 思考块吃光预算导致正文为空 -> 关掉思考重试一次
            if _is_truncation(exc) and thinking != "disabled":
                thinking = "disabled"
                continue
            raise AIAuthorError("llm_call_failed", _llm_error_message(exc)) from exc

        model = getattr(decision, "model_id", "") or model
        parsed = _parse_model_output(text)
        code = parsed["code"]
        reply = parsed["reply"]
        explanation = parsed["reply"] if code else parsed["reply"]
        notes = [n for n in parsed["notes"] if n][:8]

        # 问答模式：模型没给代码 -> 只回解释
        if not code:
            return {
                "reply": reply or "（模型没有返回内容）",
                "intent": "ask",
                "code": current_code or "",
                "changed": False,
                "diff": [],
                "explanation": explanation,
                "notes": notes,
                "model": model,
                "valid": True,
                "error": None,
                "manifest": None,
                "attempts": attempt,
            }

        error = _validate(code)
        if error is None:
            changed = (code or "").strip() != (current_code or "").strip()
            return {
                "reply": reply or explanation,
                "intent": "edit",
                "code": code,
                "changed": changed,
                "diff": compute_diff(current_code or "", code),
                "explanation": explanation,
                "notes": notes,
                "model": model,
                "valid": True,
                "error": None,
                "manifest": _manifest_of(code),
                "attempts": attempt,
            }
        last_error = error

        if attempt >= max(1, int(max_attempts)):
            break
        if time.monotonic() > deadline:
            last_error = {
                "code": "ai_retry_budget_exhausted",
                "message": (
                    f"AI 改写超过总时长预算（{int(total_budget)}s）仍未通过契约校验："
                    f"{last_error.get('code')}"
                ),
            }
            break

        # 把错误喂回模型让它自己改
        messages = list(messages) + [
            {"role": "assistant", "content": f"```python\n{code}\n```"},
            {
                "role": "user",
                "content": (
                    "这段代码没通过策略契约校验，错误码与原因：\n"
                    f"{last_error.get('code')}: {last_error.get('message')}\n\n"
                    "请按契约要求改正上面的代码，返回**完整的新源码**。"
                ),
            },
        ]

    return {
        "reply": reply or explanation,
        "intent": "edit",
        "code": code,
        "changed": bool(code),
        "diff": compute_diff(current_code or "", code),
        "explanation": explanation,
        "notes": notes,
        "model": model,
        "valid": False,
        "error": last_error,
        "manifest": None,
        "attempts": attempts_used,
    }


def generate_strategy(
    instruction: str,
    current_code: Optional[str] = None,
    router: Any = None,
    settings: Any = None,
    spec: Optional[Dict[str, Any]] = None,
    timeout: Optional[int] = None,
    available_symbols: Optional[List[str]] = None,
    max_attempts: int = 3,
) -> Dict[str, Any]:
    """兼容入口：等价于 ``chat`` 的单轮改写模式。"""
    return chat(
        instruction=instruction,
        current_code=current_code,
        history=None,
        available_symbols=available_symbols,
        router=router,
        settings=settings,
        spec=spec,
        timeout=timeout,
        max_attempts=max_attempts,
    )
