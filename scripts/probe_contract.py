"""探测蒸馏后契约层的编译产物结构，为 runtime 实现定契约。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quant_picker.vendor import qd_strategy as s  # noqa: E402

CODE = '''
import numpy as np


def initialize(context):
    context.set_universe(["600519.SH", "000001.SZ"])
    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])
    context.set_warmup(20)


def handle_data(context, data):
    frames = data.history(["600519.SH"], 5, "close")
    close = frames["600519.SH"] if isinstance(frames, dict) else frames
    if close is None or len(close) < 5:
        return
    ma = float(np.mean(close["close"]))
    if float(close["close"].iloc[-1]) > ma:
        order_target_percent("600519.SH", 0.5, reason="above ma")
'''

program = s.compile_strategy_v2(CODE)
print("CompiledStrategyV2 属性:", [a for a in dir(program) if not a.startswith("_")])
print()
print("namespace 键:", sorted(program.namespace.keys()))
print()
print("state (g):", type(program.state).__name__, [a for a in dir(program.state) if not a.startswith("_")][:12])
print()
print("manifest:")
import json  # noqa: E402
print(json.dumps(program.manifest.metadata(), ensure_ascii=False, indent=2)[:2200])
print()
for name in ("initialize", "handle_data"):
    fn = program.namespace.get(name)
    print(f"namespace[{name!r}] ->", fn)
    if fn:
        import inspect  # noqa: E402
        try:
            print("   签名:", inspect.signature(fn))
        except Exception as exc:
            print("   签名读取失败:", exc)
print()
print("manifest.handlers:", getattr(program.manifest, "handlers", None))
print("manifest.universe:", getattr(program.manifest, "universe", None))
print("manifest.subscriptions:", getattr(program.manifest, "subscriptions", None))
