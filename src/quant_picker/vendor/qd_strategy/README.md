# qd_strategy — 策略契约层与代码沙箱（蒸馏）

来源：QuantDinger v5.8.1（Apache-2.0）· https://github.com/OpenByteInc/QuantDinger
构建脚本：`scripts/build_vendor_strategy.py`（可复现，幂等）

| 上游文件 | 本地模块 | 改动 |
|---|---|---|
| `backend_api_python/app/utils/safe_exec.py` | `safe_exec.py` | 1286 行；导入改写 + SPDX 头 |
| `backend_api_python/app/utils/safe_exec_worker.py` | `safe_exec_worker.py` | 486 行；导入改写 + SPDX 头 |
| `backend_api_python/app/utils/thread_capacity.py` | `thread_capacity.py` | 49 行；导入改写 + SPDX 头 |
| `backend_api_python/app/utils/logger.py` | `logger.py` | 85 行；导入改写 + SPDX 头 |
| `backend_api_python/app/services/strategy_v2/models.py` | `models.py` | 148 行；导入改写 + SPDX 头 |
| `backend_api_python/app/services/strategy_v2/frequencies.py` | `frequencies.py` | 99 行；导入改写 + SPDX 头 |
| `backend_api_python/app/services/strategy_v2/instruments.py` | `instruments.py` | 162 行；导入改写 + SPDX 头 |
| `backend_api_python/app/services/strategy_v2/contract.py` | `contract.py` | 1148 行；导入改写 + SPDX 头 |
| `backend_api_python/app/services/strategy_direction.py` | `strategy_direction.py` | 131 行；导入改写 + SPDX 头 |
| `backend_api_python/app/services/market_context.py` | `market_context.py` | 183 行；导入改写 + SPDX 头 |
| `backend_api_python/app/services/strategy_runtime/signals.py` | `signals.py` | 321 行；导入改写 + SPDX 头 |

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
