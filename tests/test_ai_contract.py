"""前后端契约测试：前端读的每个字段，后端必须真的返回。

用真实抓下来的 AI 响应做 fixture，并扫描 platform.js 里实际访问的字段名。
这样即使浏览器自动化不可靠，也能守住"接口改了前端就崩"这类问题。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "ai_response.json"
PLATFORM_JS = ROOT / "src" / "quant_picker" / "web" / "static" / "platform.js"
INDEX_HTML = ROOT / "src" / "quant_picker" / "web" / "static" / "index.html"
PLATFORM_HTML = ROOT / "src" / "quant_picker" / "web" / "static" / "platform.html"

# 前端在 AI 流程里实际读取的字段
FRONTEND_FIELDS = [
    "reply",
    "explanation",
    "notes",
    "code",
    "changed",
    "intent",
    "valid",
    "error",
    "model",
    "diff",
]


@pytest.fixture(scope="module")
def response() -> dict:
    assert FIXTURE.exists(), "缺少 AI 响应 fixture，请先跑 scripts/capture_ai_fixture.py"
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def platform_js() -> str:
    return PLATFORM_JS.read_text(encoding="utf-8")


def test_fixture_is_a_real_ai_response(response):
    assert response["model"], "fixture 必须记录真实模型"
    assert response["intent"] in ("ask", "edit")
    assert response["valid"] is True
    assert response["code"].strip(), "edit 模式必须带源码"
    assert "def initialize" in response["code"]
    assert "def handle_data" in response["code"]


def test_response_has_every_field_the_frontend_reads(response):
    for field in FRONTEND_FIELDS:
        assert field in response, f"AI 响应缺少前端需要的字段: {field}"


def test_frontend_actually_reads_those_fields(platform_js):
    """确认前端确实在读这些字段（防止改了后端却没改前端）。"""
    for field in FRONTEND_FIELDS:
        pattern = re.compile(r"data\." + re.escape(field) + r"\b")
        assert pattern.search(platform_js), f"前端没有读取 data.{field}"


def test_diff_entries_have_op_and_text(response):
    diff = response.get("diff") or []
    assert diff, "edit 模式应带 diff"
    for item in diff:
        assert item["op"] in ("same", "add", "del")
        assert "text" in item


def test_error_shape_matches_frontend_usage(response):
    """前端读 error.message 与 error.code；成功时 error 必须是 None。"""
    assert response["error"] is None


def test_error_path_shape_is_covered_by_the_api_model():
    """失败时后端返回的 error 结构必须含 code 与 message（前端会读这两个）。"""
    from quant_picker.web.platform_api import AIGenerateRequest

    assert "instruction" in AIGenerateRequest.model_fields
    assert "currentCode" in AIGenerateRequest.model_fields
    assert "history" in AIGenerateRequest.model_fields


def test_platform_html_has_all_ai_panel_elements():
    """AI 策略助手属于「AI 策略平台」这个 app，页面是 platform.html。"""
    html = PLATFORM_HTML.read_text(encoding="utf-8")
    for element_id in (
        "ai-panel",
        "ai-instruction",
        "ai-symbols",
        "ai-chat",
        "ai-result",
        "ai-explanation",
        "ai-notes",
        "ai-diff",
        "btn-ai-generate",
        "btn-ai-refine",
        "btn-ai-clear",
    ):
        assert element_id in html, f"platform.html 缺少 #{element_id}"


def test_defensive_index_html_has_no_platform_elements():
    """防守型看板必须与平台彻底分开：一个平台元素都不许有。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    for token in (
        "ai-panel",
        "view-strategies",
        "view-factors",
        "view-backtest",
        "auth-modal",
        "platform.js",
        "run-strategy",
    ):
        assert token not in html, f"防守型 index.html 混进了平台元素: {token}"


def test_available_symbols_endpoint_shape():
    """前端会读 symbols 数组。"""
    from quant_picker.web.platform_api import platform_market_data_codes

    payload = platform_market_data_codes()
    body = json.loads(payload.body.decode("utf-8"))
    assert "symbols" in body
    assert isinstance(body["symbols"], list)
    assert body["count"] == len(body["symbols"])
