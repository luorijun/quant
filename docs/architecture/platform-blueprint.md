# 平台蓝图：从「防守型选股模型」到「多用户策略平台」

> 本文记录 2026-11-04 起的架构转型决策。上一轮交付（本地单用户看板）作为
> "内置策略 + 单机模式"保留，成为本平台的一条纵向切片。

## 0. 两个 app（2026-11-05 拆分）

之前把防守型看板和平台能力揉进了同一个前端，结果两边都不纯粹、越改越乱。
现在拆成**两个独立前端**，共用同一套后端内核：

| | 防守型选股 | AI 策略平台 |
|---|---|---|
| 入口 | `http://127.0.0.1:8848/` | `http://127.0.0.1:8848/platform` |
| 页面 | `static/index.html` | `static/platform.html` |
| 脚本 | `static/app.js` | `static/platform.js` |
| 样式 | `static/styles.css`（共享基座） | `styles.css` + `static/platform.css` |
| 导航 | 总览 / 选股结果 / 模型透明性 / 数据可得性 / 运行台 | 策略工作台 / 策略选股 / 因子研究 / 回测 |
| 定位 | 内置三关筛选 + 德尔菲重研 + 风险平价，单机单用户 | 用户自带策略：写策略、回测、作为第 4 关接进选股 |
| 登录 | 无 | JWT（`QUANT_PLATFORM_AUTH`） |
| 后端 | `/api/*` | `/api/platform/*` + 复用 `/api/run` |

**边界规则**（有测试守着）：

* 防守型页面里**不允许出现**任何平台元素（AI 助手、因子/回测/策略视图、登录弹层、策略把关控件）。
* 平台页面自己发请求、自己管导航，不依赖防守型的 `app.js`。
* 两边共用后端内核与缓存：选股口径只有一份，策略只作为 Stage3 之后的一道关。

## 1. 定位转变

| | 之前（v0.3.0） | 之后 |
|---|---|---|
| 形态 | 本地单用户看板 | 多用户 Web 应用（类似 QuantDinger） |
| 策略来源 | 只有内置防守型选股内核 | **内置策略 + 用户自带策略** |
| 存储 | 文件（`D:\ai\cache\last_run.json`） | SQLite（可迁移 PostgreSQL） |
| 鉴权 | 无（仅绑 127.0.0.1） | JWT + RBAC |
| 部署 | `python -m quant_picker.web.server` | 同左起家，后续可容器化 |

**不变的内核约束**（继续生效）：规约是唯一真相源、铁律只调区间与置信度不改方向、
正 PE 口径、行业限额、GARCH 防暴雷、深色数据台视觉、零 CDN 零构建、离线可用。

## 2. 三个来源，三个角色

```
                     ┌──────────────────────────────────────────┐
   用户自带策略 ────▶ │  策略平台内核 (quant_picker.app)          │
   (Python 代码)      │  ┌────────────┐  ┌───────────────────┐  │
                     │  │ 沙箱编译   │  │ 契约 / 清单 / 信号 │  │
   内置选股策略 ────▶ │  │ safe_exec  │  │ Strategy API V2   │  │
   (quant_picker 内核) │  └─────┬──────┘  └─────────┬─────────┘  │
                     │        │  蒸馏自 qd_strategy │            │
   因子 / 统计 ─────▶ │  ┌─────▼───────────────────▼─────────┐  │
   (IC/ICIR/FDR)      │  │ 因子面板 · IC · FDR · 回测指标     │  │
                     │  │ 蒸馏自 qd_factors                  │  │
                     │  └─────────────────┬──────────────────┘  │
                     └────────────────────┼─────────────────────┘
                                          ▼
                              回测 / 模拟盘 / 监控
```

- **`quant_picker.app`** — 本项目自己的应用层（存储、鉴权、策略注册表、服务编排）
- **`quant_picker.vendor.qd_factors`** — 蒸馏的因子与统计能力
- **`quant_picker.vendor.qd_strategy`** — 蒸馏的策略契约与沙箱
- **`quant_picker.pipeline`** — 原有选股内核，成为"内置策略"的实现

## 3. 蒸馏资产与许可证

QuantDinger 后端为 **Apache 2.0**，可拷可改；前端与移动端为 source-available，**不拷**；
"QuantDinger" 名称与 Logo 为商标，**不用于命名本项目任何模块**。

每个蒸馏文件带 SPDX 头：

```python
# SPDX-FileCopyrightText: 2025-2026 Open Byte Inc. and QuantDinger contributors
# SPDX-License-Identifier: Apache-2.0
```

目录 `vendor/qd_factors/` 与 `vendor/qd_strategy/` 各带 `LICENSES/Apache-2.0.txt` 与 `NOTICE`。

## 4. 因子面板适配（quant_picker 数据 → 因子引擎字段）

QuantDinger 的因子引擎要求固定字段名；quant_picker 的字段名不同，需要一层适配。
这是"两个模型真正结合"的接缝：

| 因子引擎字段 | quant_picker 来源 | 换算 |
|---|---|---|
| `market_cap` | `total_mv` | 直接 |
| `net_income` | `net_profit` | 直接 |
| `revenue_growth` | `rev_growth` | 直接 |
| `free_cash_flow` | `fcf` | 每股口径 × 股本（= `market_cap/price`） |
| `shareholder_equity` | `pb` | `market_cap / pb` |
| `total_debt` | `debt_ratio` | `debt_ratio/(1-debt_ratio) × shareholder_equity` |
| `close` | `price` | 直接（技术因子所需） |

适配后可直接计算 7 个基本面因子（`market_cap` / `earnings_yield` /
`book_to_price` / `return_on_equity` / `revenue_growth` / `debt_to_equity` /
`free_cash_flow_yield`），并用恒等式 `E/P = ROE × (B/P) = ROE / PB` 交叉校验
`earnings_yield`。

## 5. 用户自带策略的契约

沿用 QuantDinger 的 Strategy API V2 形态（蒸馏自 `qd_strategy`）：

```python
def initialize(context):
    context.set_universe(["600519.SH"])
    context.subscribe(frequency="1d", fields=["open","high","low","close","volume"])

def handle_data(context, data):
    # order_target_percent(symbol, weight, reason="...")
```

- 代码存数据库（`strategies` + `strategy_versions` 表），不落文件系统
- 执行走 `safe_exec` 沙箱：**导入白名单 + 危险内建函数拦截 + 隔离子进程**，
  与上游同等强度，不放宽
- 编译产出 manifest（apiVersion / strategyType / universe / subscriptions / schedules /
  factorDependencies / warmupBars / maxLeverage ...），前端据此渲染

## 6. Stage 4：用户策略接进选股流水线

用户策略原本只能"单独回测看绩效"，现在它可以是选股流水线的**第 4 道关卡**。

```
Stage1 量化粗筛 → Stage2 宏观过滤 → Stage3 技术择时 → Stage4 用户策略把关 → Top N 深度尽调
```

| 环节 | 实现位置 |
|---|---|
| 策略跑一遍取最终持仓 | `app/runtime.py::evaluate_strategy_signals` |
| 与 Stage3 候选池取交集 | `pipeline.py::_apply_user_strategy` |
| 组合权重被策略覆盖 | `web/runner.py::_apply_strategy_weights` |
| 参数入口 | `web/api.py::RunRequest`（`strategy_id` / `strategy_mode`） |
| 前端 | 运行台策略下拉 + 漏斗第 4 层 + 结果表「策略权重」列 |

**语义约定**

* 策略按**自己声明的股票池**跑，取最终持仓集合与权重，与 Stage3 候选池取交集。
* `filter` 剔除策略不持有的票；`weight` 不剔除但用策略权重覆盖风险平价；`off` 关闭。
* **符号归一化**：策略侧用规范符号（`000568.SZ`），内核侧用纯代码（`000568`），
  对账前统一走 `app.runtime.normalize_symbol`。这是接入时踩过的坑：
  不归一化的话交集恒为空，filter 模式会把候选池清零。
* **策略失败不中断选股**：编译失败 / 沙箱拦截 / 执行异常 → 回退 Stage3 原逻辑，
  原因写进 `screen.notes`。

## 7. 存储与鉴权

**SQLite**（`D:\ai\cache\platform.db`），零运维、单文件、可整体迁移 PostgreSQL。

核心表：

| 表 | 作用 |
|---|---|
| `users` | 账号、角色（`admin`/`user`）、`token_version`（改密即失效旧令牌） |
| `strategies` | 策略主体，含 `owner_id`、`visibility`（`private`/`public`） |
| `strategy_versions` | 策略代码版本历史（编译产物一并留存） |
| `runs` | 回测/研究/模拟盘任务：参数、状态、结果 |

鉴权：HS256 JWT（`hmac`+`hashlib`+`base64`，**不引入第三方 JWT 库**）；
口令用 `hashlib.pbkdf2_hmac('sha256', ...)` 加盐迭代（不引入 bcrypt）。

## 8. 界面模块（对齐 QuantDinger 导航）

已有 5 个视图**全部保留**：总览 / 选股结果 / 模型透明性 / 数据可得性 / 运行台。

新增模块及其能力来源：

| 新视图 | 对齐 QuantDinger | 能力来源 |
|---|---|---|
| AI 投研 | AI投研 | 现有 `analysis/delphi.py`（15 研究 + 10 投票过程可视化） |
| 指标 | 指标 | `qd_factors.technical_indicators` + stage3 指标 |
| 策略 | 策略 | `qd_strategy` manifest + 内置选股策略可视化 |
| 回测 | 回测 | `qd_factors.metrics` + `statistics`（DSR/PBO）+ `walk_forward` |
| 因子研究 | 因子 | `qd_factors` 因子库 + `research`（IC/ICIR）+ `factor_benchmark`（BH-FDR） |
| 参数寻优 | 策略进化 | `walk_forward` + `parameter_space`（后续蒸馏） |
| 股票池 | 股票池 | 现有 `data/universe.py` + 候选池管理 |
| 模拟盘 | 实盘（signal 模式） | 虚拟账户：0.05% 佣金 + 0.05% 滑点 |
| 个人中心 | 个人中心 | 规约配置、令牌管理、数据可得性自检 |

**不做**：账户/券商凭据（QuantDinger 的实盘券商）——本项目定位是选股研究与模拟验证。

## 9. 交付分期

| 期 | 内容 | 状态 |
|---|---|---|
| P0 | vendor 蒸馏：因子层 + 策略契约层 | 已完成 |
| P1 | 应用层：SQLite 存储 + JWT 鉴权 + 策略注册表 | 已完成 |
| P2 | 研究服务：因子面板适配 + IC/ICIR/FDR 接口 | 已完成 |
| P3 | 回测服务：买卖区间策略化 + 指标 + DSR/PBO | 已完成（买卖区间回测）；DSR/PBO 待做 |
| P4 | Web：新增视图与导航，对齐 QuantDinger | 已完成（因子研究 / 回测 / 策略三视图 + 深色数据台重做） |
| P5 | Stage4：用户策略接进选股流水线 | 已完成 |
| P6 | 策略市场（浏览 / 复制 / 一键使用） | 待做 |
| P7 | 多用户部署形态（强制鉴权 + 全局登录态 + 路由守卫） | 待做 |
| P8 | 模拟盘 + 股票池 + 参数寻优 | 待做 |

## 10. 不变项与验收

- 选股内核口径**一行不改**（`config/agent_spec.yaml` 仍是唯一真相源）
- 原 47 项离线测试**必须持续全绿**
- 前端：零 CDN、零构建、原生 SVG 图表、离线可用
- 后端：FastAPI + uvicorn，默认仅绑 127.0.0.1
- 密钥：`MINIMAX_API_KEY` 等**永不进入**响应体、日志、前端产物
- 接口错误统一 `{"error":{"code":...,"message":...}}`；数值缺失一律 `null`，不出现 `NaN`
