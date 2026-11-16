# Applicable project rules

| File | Scope | Constraint | Implementation | Verification |
|---|---|---|---|---|
| config/agent_spec.yaml | 选股内核全部环节 | 规约是唯一真相源：阈值、权重、铁律以该文件为准 | src/quant_picker/config.py 运行时加载；web 层只读不改 | GET /api/spec 返回值与 YAML 一致 |
| config/system_prompt.md | 德尔菲 agent 提示词 | 不得由前端/后端改写 | analysis/delphi.py 内置使用 | 德尔菲输出 evidence 与提示词角色一致 |
| docs/agent_spec_original.yaml | 原始规约副本 | 只读对照 | 未修改 | 文件哈希与首次落地一致 |
| .env（含密钥） | 凭据 | 禁止进入打包产物、日志与前端 | 仅后端 Settings 读取；前端只收到布尔"是否已配置" | 源码包/前端产物无明文 key |
| 本文件 + scope.md | 本轮交付 | 范围、锁定项、验收路径 | 前后端按此实现 | 验收路径逐条勾选 |

## 环境约束（影响实现选择）

- 前端**不使用任何 CDN / 外部字体 / 外部图表库**：本机到 pypi/CDN 网络不稳，且要离线可用。图表用原生 SVG 自绘。
- 后端默认 FastAPI + uvicorn（已装入 D:\ai\.venv）；若缺失需回退标准库 http.server，接口契约不变。
- 单用户本地服务，仅绑定 127.0.0.1，不做鉴权。
- cninfo 依赖 py_mini_racer(V8) 非线程安全 → 行业补全必须串行加锁（内核已有 _CNINFO_LOCK，web 层不得绕开）。
- 连接器 CLI 并发上限 3（QUANT_HISTORY_WORKERS），web 层调内核时沿用默认。
