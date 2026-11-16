"""本地 Web 后端服务层（FastAPI）。

分层：
- runner：选股任务编排（后台线程 + 进度 store + 结果落盘），不依赖 HTTP；
- api：路由层，契约见 docs/delivery/api-contract.md；
- server：应用装配、静态看板托管与命令行入口。

本层只调用 quant_picker 内核（pipeline / config / data.providers / macro），
不重复实现任何筛选或打分口径，也不修改内核文件。
"""

from __future__ import annotations

__all__ = ["api", "runner", "server"]
