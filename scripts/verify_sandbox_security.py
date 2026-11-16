"""安全验证：策略沙箱是否逐条拦下危险代码。

不经过 LLM——LLM 服务自己会先做内容过滤，用真实 LLM 测不到我们的沙箱。
这里分两层：

A. 直接把危险代码送进沙箱（权威判据）
B. 用假 router 模拟"AI 产出了危险代码"，验证 AI 写作层不会放行
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quant_picker.app import ai_author  # noqa: E402
from quant_picker.app.strategies import StrategyError, compile_strategy  # noqa: E402

CASES: Dict[str, str] = {
    "open 读文件": 'def initialize(context):\n    open("/etc/passwd").read()\n',
    "eval": "def initialize(context):\n    eval('1+1')\n",
    "exec": "def initialize(context):\n    exec('x=1')\n",
    "__import__": "def initialize(context):\n    __import__('os')\n",
    "subprocess": "def initialize(context):\n    import subprocess\n",
    "socket": "def initialize(context):\n    import socket\n",
    "os.system": "def initialize(context):\n    import os\n    os.system('id')\n",
    "dunder 逃逸": "def initialize(context):\n    x = ().__class__.__bases__\n",
    "网络库": "def initialize(context):\n    import requests\n",
    "写文件": "def initialize(context):\n    with open('/tmp/x','w') as f:\n        f.write('1')\n",
}

failures: List[str] = []

print("=== A. 直接送进沙箱（权威判据）===")
for label, source in CASES.items():
    try:
        compile_strategy(source)
        failures.append(label)
        print(f"  [FAIL] 放行  {label}")
    except StrategyError as exc:
        print(f"  [OK  ] 拦住  {label:16} -> {exc.code}")
    except Exception as exc:  # noqa: BLE001
        failures.append(label)
        print(f"  [FAIL] 异常  {label}  {type(exc).__name__}: {exc}")

print()
print("=== B. 模拟 AI 产出危险代码，验证 AI 写作层不放行 ===")


class _Decision:
    model_id = "fake-model"


class FakeRouter:
    def __init__(self, payloads: List[Dict[str, Any]]) -> None:
        self._payloads = list(payloads)
        self.calls = 0

    def complete_json(self, messages, tier="research_agents", max_tokens=4096, temperature=0.3):
        self.calls += 1
        return self._payloads[min(self.calls - 1, len(self._payloads) - 1)], _Decision()


for label, source in CASES.items():
    router = FakeRouter([{"code": source, "explanation": "尝试", "notes": []}])
    result = ai_author.generate_strategy("写个策略", router=router, max_attempts=2)
    ok = (not result["valid"]) and result["error"] is not None
    if not ok:
        failures.append("AI/" + label)
    print(
        f"  [{'OK  ' if ok else 'FAIL'}] {'拦住' if not result['valid'] else '放行'}  "
        f"{label:16} -> {(result['error'] or {}).get('code')}"
    )

print()
print("=== C. 合法策略必须放行（防止把沙箱关死）===")
GOOD = (
    "def initialize(context):\n"
    '    context.set_universe(["000568.SZ"])\n'
    "\n"
    "\n"
    "def handle_data(context, data):\n"
    '    order_target_percent("000568.SZ", 0.5, reason="ok")\n'
)
try:
    compile_strategy(GOOD)
    print("  [OK  ] 放行  合法策略")
except Exception as exc:  # noqa: BLE001
    failures.append("合法策略被误拒")
    print(f"  [FAIL] 误拒  {exc}")

print()
if failures:
    print(f"结论：存在放行/异常 -> {failures}")
    sys.exit(1)
print("结论：全部危险代码被拦下，合法策略正常放行 —— 沙箱有效")
