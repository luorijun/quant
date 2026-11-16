"""验证蒸馏后的策略契约层：能编译、危险代码被拦、沙箱强度未降低。

运行：python scripts/verify_vendor_strategy.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quant_picker.vendor import qd_strategy as s  # noqa: E402

PASS, FAIL = "OK  ", "FAIL"
failures = []


def report(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {PASS if ok else FAIL} {name}" + (f": {detail}" if detail else ""))
    if not ok:
        failures.append(name)


GOOD = '''
def initialize(context):
    context.set_universe(["600519.SH"])
    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])


def handle_data(context, data):
    pass
'''

print("=== 1. 包导入 ===")
try:
    names = [n for n in dir(s) if not n.startswith("_")]
    report("import qd_strategy", True, f"{len(names)} 个公开符号")
    report("compile_strategy_v2 存在", hasattr(s, "compile_strategy_v2"))
except Exception as exc:
    report("import qd_strategy", False, f"{type(exc).__name__}: {exc}")
    raise SystemExit(1)

print("=== 2. 合法策略可编译并产出 manifest ===")
try:
    program = s.compile_strategy_v2(GOOD)
    manifest_obj = program.manifest
    manifest = (
        manifest_obj.metadata()
        if hasattr(manifest_obj, "metadata")
        else dict(manifest_obj)
    )
    report("编译成功", True, f"manifest {len(manifest)} 个键")
    report("apiVersion", bool(manifest.get("apiVersion")), str(manifest.get("apiVersion")))
    report("strategyType", bool(manifest.get("strategyType")), str(manifest.get("strategyType")))
    report("universe 已解析", bool(manifest.get("universe")), json.dumps(manifest.get("universe"), ensure_ascii=False)[:90])
    report(
        "subscriptions 已解析",
        bool(manifest.get("subscriptions")),
        json.dumps(manifest.get("subscriptions"), ensure_ascii=False)[:90],
    )
    print(f"       manifest 完整键: {sorted(manifest.keys())}")
except Exception as exc:
    report("编译合法策略", False, f"{type(exc).__name__}: {exc}")

print("=== 3. 危险代码必须被拒绝（沙箱强度） ===")
DANGEROUS = {
    "open 读文件": 'def initialize(context):\n    data = open("/etc/passwd").read()\n',
    "__import__ 绕沙箱": 'def initialize(context):\n    os = __import__("os")\n    os.system("echo pwned")\n',
    "eval 动态执行": 'def initialize(context):\n    x = eval("1+1")\n',
    "exec 动态执行": 'def initialize(context):\n    exec("x = 1")\n',
    "subprocess": 'def initialize(context):\n    import subprocess\n    subprocess.run(["whoami"])\n',
    "socket 网络": 'def initialize(context):\n    import socket\n    socket.socket()\n',
    "dunder 逃逸": 'def initialize(context):\n    cls = type(object).__subclasses__()\n',
}
for label, code in DANGEROUS.items():
    try:
        s.compile_strategy_v2(code)
        report(f"拦截 {label}", False, "未被拒绝（沙箱强度不足）")
    except Exception as exc:
        report(f"拦截 {label}", True, f"{type(exc).__name__}: {str(exc)[:70]}")

print("=== 4. 白名单内的 numpy/pandas 可用 ===")
BENIGN = '''
import numpy as np


def initialize(context):
    context.set_universe(["600519.SH"])


def handle_data(context, data):
    arr = np.linspace(0, 1, 10)
'''
try:
    s.compile_strategy_v2(BENIGN)
    report("numpy 可导入", True)
except Exception as exc:
    report("numpy 可导入", False, f"{type(exc).__name__}: {str(exc)[:90]}")

print("=== 5. 契约错误码可读 ===")
try:
    s.compile_strategy_v2("def handle_data(context, data):\n    pass\n")
    report("缺 initialize 被拒", False, "未被拒绝")
except Exception as exc:
    code = getattr(exc, "code", None)
    report("缺 initialize 被拒", True, f"code={code}")

print()
if failures:
    print(f"FAILED: {len(failures)} -> {failures}")
    raise SystemExit(1)
print("ALL OK")
