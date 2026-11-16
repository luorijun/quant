"""构建 ``quant_picker.vendor.qd_strategy``：把 QuantDinger 的策略契约层与代码沙箱蒸馏进本项目。

可复现构建脚本（幂等）：改上游或改映射后重跑即可。

来源：QuantDinger v5.8.1（Apache-2.0）
    https://github.com/OpenByteInc/QuantDinger

蒸馏范围（只拷后端，后端是 Apache-2.0；前端/移动端是 source-available，不拷）：

    backend_api_python/app/utils/safe_exec.py            -> safe_exec.py
    backend_api_python/app/utils/safe_exec_worker.py     -> safe_exec_worker.py
    backend_api_python/app/utils/thread_capacity.py      -> thread_capacity.py
    backend_api_python/app/services/strategy_v2/models.py      -> models.py
    backend_api_python/app/services/strategy_v2/frequencies.py -> frequencies.py
    backend_api_python/app/services/strategy_v2/instruments.py -> instruments.py
    backend_api_python/app/services/strategy_v2/contract.py    -> contract.py
    backend_api_python/app/services/strategy_direction.py      -> strategy_direction.py
    backend_api_python/app/services/market_context.py         -> market_context.py
    backend_api_python/app/services/strategy_runtime/signals.py -> signals.py

沙箱的两条上下文（关键约束）：

* **子进程上下文** —— ``safe_exec_worker.py`` 用 ``spec_from_file_location`` 单独加载
  ``safe_exec.py``，并往 ``sys.modules`` 注入假的 ``app.utils.logger`` /
  ``app.utils.thread_capacity``。因此 ``safe_exec.py`` 里的这两处导入必须
  **保留 ``app.utils.*`` 写法**，否则 worker 的 stub 机制对不上。
* **包内上下文** —— ``contract.py`` 正常 import ``safe_exec`` 时不存在 ``app`` 包。

两种上下文用双路径 ``try/except ImportError`` 同时满足，且**不降低任何限制**。

用法::

    python scripts/build_vendor_strategy.py --source <QuantDinger仓库根> [--force]
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

APP = "backend_api_python/app"
TARGET = "src/quant_picker/vendor/qd_strategy"

# 上游文件 -> 本地模块
FILES = {
    f"{APP}/utils/safe_exec.py": "safe_exec.py",
    f"{APP}/utils/safe_exec_worker.py": "safe_exec_worker.py",
    f"{APP}/utils/thread_capacity.py": "thread_capacity.py",
    f"{APP}/utils/logger.py": "logger.py",
    f"{APP}/services/strategy_v2/models.py": "models.py",
    f"{APP}/services/strategy_v2/frequencies.py": "frequencies.py",
    f"{APP}/services/strategy_v2/instruments.py": "instruments.py",
    f"{APP}/services/strategy_v2/contract.py": "contract.py",
    f"{APP}/services/strategy_direction.py": "strategy_direction.py",
    f"{APP}/services/market_context.py": "market_context.py",
    f"{APP}/services/strategy_runtime/signals.py": "signals.py",
}

SPDX = """# SPDX-FileCopyrightText: 2025-2026 Open Byte Inc. and QuantDinger contributors
# SPDX-License-Identifier: Apache-2.0
#
# Distilled from QuantDinger v5.8.1 (https://github.com/OpenByteInc/QuantDinger)
# Upstream file: {upstream}
# Modified: import paths rewritten for in-package use; SPDX header added.
"""

# 普通改写：上游绝对导入 -> 本包相对导入
REWRITE = {
    "from app.utils.safe_exec import": "from .safe_exec import",
    "from app.utils.thread_capacity import": "from .thread_capacity import",
    "from app.services.strategy_v2.models import": "from .models import",
    "from app.services.strategy_v2.frequencies import": "from .frequencies import",
    "from app.services.strategy_v2.instruments import": "from .instruments import",
    "from app.services.strategy_v2.contract import": "from .contract import",
    "from app.services.strategy_direction import": "from .strategy_direction import",
    "from app.services.market_context import": "from .market_context import",
    "from app.services.strategy_runtime.signals import": "from .signals import",
    # 因子注册表在另一个蒸馏包 qd_factors 里；长模式必须排在短模式之前
    "from app.services.factors.registry import": (
        "from quant_picker.vendor.qd_factors.registry import"
    ),
    "from app.services.factors.catalog import": (
        "from quant_picker.vendor.qd_factors.catalog import"
    ),
    "from app.services.factors import": (
        "from quant_picker.vendor.qd_factors.registry import"
    ),
}

# safe_exec.py 专用：双路径，兼顾 worker 的 sys.modules stub 与包内正常导入
DUAL_PATH = {
    "from app.utils.logger import": (
        "try:  # 子进程沙箱上下文由 worker 注入 app.utils.* stub\n"
        "    from app.utils.logger import {names}\n"
        "except ImportError:  # 包内正常导入\n"
        "    from .logger import {names}"
    ),
    "from app.utils.thread_capacity import": (
        "try:  # 子进程沙箱上下文由 worker 注入 app.utils.* stub\n"
        "    from app.utils.thread_capacity import {names}\n"
        "except ImportError:  # 包内正常导入\n"
        "    from .thread_capacity import {names}"
    ),
}

STUBS = {
    # 上游 logger 依赖观测上下文的 request_id；沙箱里用 contextvar 的 None 版本替代
    "logger.py": [
        (
            "from app.observability.context import request_id_context",
            "from contextvars import ContextVar\n\n"
            "request_id_context: ContextVar = ContextVar('request_id', default=None)",
        )
    ],
    # 上游 market_context 只用 CryptoPublicConfig 的交易所默认值
    "market_context.py": [
        (
            "from app.config.data_sources import CryptoPublicConfig",
            "class CryptoPublicConfig:  # TODO(distill): 上游 app.config.data_sources\n"
            "    default_exchange_id: str = 'binance'",
        )
    ],
}

INIT_PY = '''# SPDX-FileCopyrightText: 2025-2026 Open Byte Inc. and QuantDinger contributors
# SPDX-License-Identifier: Apache-2.0
#
# Distilled from QuantDinger v5.8.1 (https://github.com/OpenByteInc/QuantDinger)
"""策略契约层与代码沙箱（蒸馏自 QuantDinger，Apache-2.0）。

提供"用户自带策略"所需的能力：

* :func:`compile_strategy_v2` —— 在受限沙箱中编译策略源码并产出 manifest；
* :class:`StrategySignal` —— 规范化信号结构（开平仓、目标权重等）；
* manifest 模型 —— 描述策略的 universe / subscriptions / schedules / 风控上限。

沙箱强度与上游一致：导入白名单 + 危险内建函数拦截 + 隔离子进程执行，
**未放宽任何一项**。
"""

from __future__ import annotations

from .contract import (
    CompiledStrategyV2,
    DiscoveryContext,
    StateNamespace,
    StrategyV2ContractError,
    compile_strategy_v2,
)
from .frequencies import *  # noqa: F401,F403
from .instruments import *  # noqa: F401,F403
from .models import *  # noqa: F401,F403
from .signals import *  # noqa: F401,F403
from .strategy_direction import *  # noqa: F401,F403

__all__ = [
    "CompiledStrategyV2",
    "DiscoveryContext",
    "StateNamespace",
    "StrategyV2ContractError",
    "compile_strategy_v2",
]
'''

NOTICE = """QuantDinger (https://github.com/OpenByteInc/QuantDinger)
Copyright 2025-2026 Open Byte Inc. and QuantDinger contributors

This package contains code distilled from the QuantDinger backend (Apache-2.0):
  utils/safe_exec.py, utils/safe_exec_worker.py, utils/thread_capacity.py,
  services/strategy_v2/{models,frequencies,instruments,contract}.py,
  services/strategy_direction.py, services/market_context.py,
  services/strategy_runtime/signals.py

QuantDinger is a trademark of Open Byte Inc. and is not used to name this package.
"""

README = """# qd_strategy — 策略契约层与代码沙箱（蒸馏）

来源：QuantDinger v5.8.1（Apache-2.0）· https://github.com/OpenByteInc/QuantDinger
构建脚本：`scripts/build_vendor_strategy.py`（可复现，幂等）

| 上游文件 | 本地模块 | 改动 |
|---|---|---|
"""


def rewrite(text: str, upstream: str) -> str:
    """按模块类型改写导入。"""
    name = Path(upstream).name

    if name in STUBS:
        for old, new in STUBS[name]:
            text = text.replace(old, new)

    if name == "safe_exec.py":
        # 双路径：worker stub 优先，包内其次
        for old, template in DUAL_PATH.items():
            pattern = re.compile(re.escape(old) + r"([^\n]*)")
            match = pattern.search(text)
            if not match:
                continue
            imported = match.group(1).strip().rstrip("(")
            names = ", ".join(part.strip() for part in imported.split(",") if part.strip())
            text = text[: match.start()] + template.format(names=names) + text[match.end() :]
        return text

    for old, new in REWRITE.items():
        text = text.replace(old, new)
    return text


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, help="QuantDinger 仓库根目录")
    parser.add_argument("--target-root", default=".", help="项目根目录")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的文件")
    args = parser.parse_args()

    source = Path(args.source).resolve()
    root = Path(args.target_root).resolve()
    target = root / TARGET
    target.mkdir(parents=True, exist_ok=True)

    provenance: list[tuple[str, str, int]] = []

    for upstream_rel, local_name in FILES.items():
        src = source / upstream_rel
        if not src.exists():
            print(f"ERROR: 上游文件不存在: {src}", file=sys.stderr)
            return 1
        dst = target / local_name
        if dst.exists() and not args.force:
            print(f"  skip {local_name}（已存在，用 --force 覆盖）")
            provenance.append((upstream_rel, local_name, len(dst.read_text(encoding="utf-8").splitlines())))
            continue

        raw = src.read_text(encoding="utf-8")
        text = rewrite(raw, upstream_rel)
        header = SPDX.format(upstream=upstream_rel)
        dst.write_text(header + "\n" + text, encoding="utf-8", newline="\n")
        lines = len(text.splitlines())
        provenance.append((upstream_rel, local_name, lines))
        print(f"  wrote {local_name:26} <- {upstream_rel}  ({lines} 行)")

    (target / "__init__.py").write_text(INIT_PY, encoding="utf-8", newline="\n")
    (target / "NOTICE").write_text(NOTICE, encoding="utf-8", newline="\n")

    licenses = target / "LICENSES"
    licenses.mkdir(exist_ok=True)
    upstream_license = source / "LICENSES" / "Apache-2.0.txt"
    if upstream_license.exists():
        shutil.copyfile(upstream_license, licenses / "Apache-2.0.txt")
    else:
        (licenses / "Apache-2.0.txt").write_text(
            "Apache License 2.0 — see https://www.apache.org/licenses/LICENSE-2.0\n",
            encoding="utf-8",
        )

    readme = README
    for upstream_rel, local_name, lines in provenance:
        readme += f"| `{upstream_rel}` | `{local_name}` | {lines} 行；导入改写 + SPDX 头 |\n"
    readme += """
## 沙箱强度

与上游一致，**未放宽任何限制**：

* `SAFE_IMPORT_MODULES` 白名单保持原样；
* `open` / `eval` / `exec` / `__import__` / dunder / `os` / `subprocess` / `socket` 仍然被拦；
* 执行仍在隔离子进程中完成（`safe_exec_worker.py`），且 worker 与 `safe_exec.py`
  同目录——两者用 `Path(__file__).with_name(...)` 相互定位。

## 双路径导入

`safe_exec.py` 里的 `app.utils.logger` / `app.utils.thread_capacity` 导入写成
`try: app.utils.* except ImportError: 相对导入`：

* 子进程上下文——worker 往 `sys.modules` 注入假 `app.utils.*`，走第一分支；
* 包内上下文——`contract.py` 正常 import，走第二分支。

两条分支的**限制语义完全一致**，不存在因改写而放宽的情况。
"""
    (target / "README.md").write_text(readme, encoding="utf-8", newline="\n")

    print(f"\n构建完成: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
