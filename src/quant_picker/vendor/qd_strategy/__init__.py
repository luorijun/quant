# SPDX-FileCopyrightText: 2025-2026 Open Byte Inc. and QuantDinger contributors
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
