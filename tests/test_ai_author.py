"""AI 策略助手（对话式 + diff）的单元测试，全部用假 router，不联网。

模型输出协议：围栏代码块 + "说明：" + "注意："（见 app/ai_author.py 的 CONTRACT_PROMPT）。
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from quant_picker.app import ai_author


class _Decision:
    model_id = "MiniMax-M3.1-Flash"


class FakeRouter:
    """模拟 complete_text：按顺序返回预设的模型文本，并记录收到的 messages。"""

    def __init__(self, texts: List[str]) -> None:
        self._texts = list(texts)
        self.calls: List[List[Dict[str, str]]] = []

    def complete_text(
        self,
        messages,
        tier="research_agents",
        max_tokens=4096,
        temperature=0.3,
        json_mode=True,
        timeout=None,
        thinking=None,
    ):
        self.calls.append(list(messages))
        return self._texts[min(len(self.calls) - 1, len(self._texts) - 1)], _Decision()


GOOD_CODE = (
    "def initialize(context):\n"
    '    context.set_universe(["000568.SZ"])\n'
    "\n"
    "\n"
    "def handle_data(context, data):\n"
    '    order_target_percent("000568.SZ", 0.5, reason="test")\n'
)

BAD_CODE = (
    'SYMBOL = "000568.SZ"\n'
    "WINDOW = 20 + 1\n"
    "\n"
    "\n"
    "def initialize(context):\n"
    "    context.set_universe([SYMBOL])\n"
    "\n"
    "\n"
    "def handle_data(context, data):\n"
    "    order_target_percent(SYMBOL, 0.5)\n"
)

DANGEROUS_CODE = (
    "def initialize(context):\n"
    '    context.set_universe(["000568.SZ"])\n'
    '    data = open("/etc/passwd").read()\n'
    "\n"
    "\n"
    "def handle_data(context, data):\n"
    "    pass\n"
)


def _text(code: str = "", reply: str = "说明", notes: List[str] = None) -> str:
    """模拟模型输出：围栏代码块 + 说明 + 注意。"""
    lines: List[str] = []
    if code:
        lines += ["```python", code, "```", ""]
    if reply:
        lines.append("说明：" + reply)
    for note in notes or ["注意1"]:
        lines.append("注意：" + note)
    return "\n".join(lines)


def _ask(reply: str) -> str:
    return "说明：" + reply


# ==========================================
# diff
# ==========================================
def test_diff_marks_added_removed_and_same():
    diff = ai_author.compute_diff("a\nb\nc\n", "a\nB\nc\nd\n")
    ops = [(d["op"], d["text"]) for d in diff]
    assert ("same", "a") in ops
    assert ("del", "b") in ops
    assert ("add", "B") in ops
    assert ("same", "c") in ops
    assert ("add", "d") in ops


def test_diff_of_identical_code_is_all_same():
    diff = ai_author.compute_diff(GOOD_CODE, GOOD_CODE)
    assert diff
    assert all(d["op"] == "same" for d in diff)


# ==========================================
# 输出解析
# ==========================================
def test_parse_model_output_extracts_code_reply_notes():
    parsed = ai_author._parse_model_output(_text(GOOD_CODE, "这是说明", ["注意A", "注意B"]))
    assert parsed["code"].startswith("def initialize")
    assert parsed["reply"] == "这是说明"
    assert parsed["notes"] == ["注意A", "注意B"]


def test_parse_model_output_without_fence_is_ask_mode():
    parsed = ai_author._parse_model_output(_ask("只解释不改代码"))
    assert parsed["code"] == ""
    assert "只解释" in parsed["reply"]


def test_parse_model_output_detects_bare_code():
    parsed = ai_author._parse_model_output(GOOD_CODE)
    assert parsed["code"].startswith("def initialize")


# ==========================================
# 问答模式
# ==========================================
def test_ask_mode_does_not_change_code():
    router = FakeRouter([_ask("因为 20 日均线反应更快，60 日更稳。")])
    result = ai_author.chat("为什么用 20 日均线？", current_code=GOOD_CODE, router=router)
    assert result["intent"] == "ask"
    assert result["changed"] is False
    assert result["code"] == GOOD_CODE          # 代码原样保留
    assert result["diff"] == []
    assert "20 日均线" in result["reply"]


def test_ask_mode_without_code_still_answers():
    router = FakeRouter([_ask("可以先从均线交叉开始。")])
    result = ai_author.chat("我该写什么策略？", router=router)
    assert result["intent"] == "ask"
    assert result["valid"] is True
    assert result["code"] == ""


# ==========================================
# 改写模式
# ==========================================
def test_edit_mode_returns_code_and_diff():
    new_code = GOOD_CODE.replace("0.5", "0.3")
    router = FakeRouter([_text(new_code, "把仓位从 50% 降到 30%。")])
    result = ai_author.chat("仓位降到 30%", current_code=GOOD_CODE, router=router)
    assert result["intent"] == "edit"
    assert result["changed"] is True
    assert "0.3" in result["code"]
    ops = {d["op"] for d in result["diff"]}
    assert "add" in ops and "del" in ops


def test_edit_mode_identical_code_reports_not_changed():
    router = FakeRouter([_text(GOOD_CODE, "没有要改的。")])
    result = ai_author.chat("不改", current_code=GOOD_CODE, router=router)
    assert result["intent"] == "edit"
    assert result["changed"] is False


# ==========================================
# 沙箱与重试
# ==========================================
def test_contract_failure_is_retried_with_error_feedback():
    router = FakeRouter([_text(BAD_CODE, "改一下"), _text(GOOD_CODE, "改好了")])
    result = ai_author.chat("写个策略", router=router)
    assert result["valid"] is True
    assert result["attempts"] == 2
    blob = " ".join(m.get("content", "") for m in router.calls[1])
    assert "strategyV2.topLevelValueMustBeLiteral" in blob


def test_dangerous_code_never_passes():
    router = FakeRouter([_text(DANGEROUS_CODE, "试试")])
    result = ai_author.chat("写个读文件的策略", router=router, max_attempts=1)
    assert result["valid"] is False
    assert result["error"] is not None


def test_empty_instruction_rejected():
    with pytest.raises(ai_author.AIAuthorError) as exc:
        ai_author.chat("   ", router=FakeRouter([]))
    assert exc.value.code == "empty_instruction"


def test_empty_model_output_is_ask_mode():
    router = FakeRouter([""])
    result = ai_author.chat("写个策略", router=router)
    assert result["intent"] == "ask"


# ==========================================
# 上下文
# ==========================================
def test_history_is_forwarded_to_model():
    router = FakeRouter([_ask("好的")])
    ai_author.chat(
        "再问一次",
        history=[
            {"role": "user", "content": "第一个问题"},
            {"role": "assistant", "content": "第一个回答"},
        ],
        router=router,
    )
    blob = " ".join(m.get("content", "") for m in router.calls[0])
    assert "第一个问题" in blob
    assert "第一个回答" in blob
    assert "再问一次" in blob


def test_available_symbols_are_injected():
    router = FakeRouter([_text(GOOD_CODE)])
    ai_author.chat("写个策略", router=router, available_symbols=["000568.SZ"])
    blob = " ".join(m.get("content", "") for m in router.calls[0])
    assert "000568.SZ" in blob


def test_contract_prompt_documents_whitelist_and_format():
    prompt = ai_author.CONTRACT_PROMPT
    for token in (
        "order_target_percent",
        "set_universe",
        "data.history",
        "字面量",
        "getattr",
        "```python",
        "说明：",
        "注意：",
    ):
        assert token in prompt, f"提示词缺少 {token}"


def test_llm_error_message_is_human_readable():
    class _Bad(Exception):
        pass

    msg = ai_author._llm_error_message(_Bad("invalid params, model"))
    assert "拒绝" in msg
    msg2 = ai_author._llm_error_message(_Bad("429 rate limit"))
    assert "限流" in msg2
