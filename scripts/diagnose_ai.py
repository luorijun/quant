"""定位 AI 写策略 400 的根因：直连 MiniMax vs 走我们的层。"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

INSTRUCTION = "写一个在 601088.SH 上的 RSI 策略：RSI 低于 30 买入 40% 仓位，高于 70 清仓，止损 10%"


def post(url: str, payload: dict, timeout: int = 300):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json; charset=utf-8"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"raw": raw}
    except Exception as exc:  # noqa: BLE001
        return -1, {"exception": f"{type(exc).__name__}: {exc}"}


print("=== 1. 直连 MiniMax（绕开我们的层）===")
from quant_picker.config import Settings, load_spec  # noqa: E402
from quant_picker.llm.router import LLMRouter  # noqa: E402

settings = Settings.from_env()
spec = load_spec(settings.spec_path)
router = LLMRouter(settings=settings, spec=spec)

sw = time.monotonic()
try:
    payload, decision = router.complete_json(
        [
            {"role": "system", "content": "你是一个只输出 JSON 的助手。"},
            {"role": "user", "content": INSTRUCTION + '\n只输出 {"code":"...","explanation":"..."}'},
        ],
        "research_agents",
        2048,
        0.2,
    )
    print(f"  OK 耗时 {time.monotonic()-sw:.1f}s  model={decision.model_id}")
    print(f"  payload 键: {list(payload.keys())}")
    print(f"  explanation: {str(payload.get('explanation'))[:120]}")
except Exception as exc:  # noqa: BLE001
    print(f"  FAIL 耗时 {time.monotonic()-sw:.1f}s")
    print(f"  {type(exc).__name__}: {str(exc)[:400]}")

print()
print("=== 2. 走我们的 /ai-generate ===")
sw = time.monotonic()
status, body = post("http://127.0.0.1:8848/api/platform/strategies/ai-generate", {"instruction": INSTRUCTION})
print(f"  HTTP {status}  耗时 {time.monotonic()-sw:.1f}s")
if isinstance(body, dict):
    if body.get("error"):
        print(f"  error.code    : {body['error'].get('code')}")
        print(f"  error.message : {body['error'].get('message')}")
    else:
        print(f"  model={body.get('model')} valid={body.get('valid')} attempts={body.get('attempts')}")
else:
    print(body)
