# API contract

Base URL: `http://127.0.0.1:8848`（仅本地，无鉴权）。所有响应 `application/json; charset=utf-8`（CSV 导出除外）。
错误统一格式：`{"error": {"code": "<machine_code>", "message": "<中文可读说明>"}}`，HTTP 状态码 400/404/409/500。

## 两个前端（同一个后端进程）

| 前端 | 入口 | 页面 | 导航 | 用到的接口 |
|---|---|---|---|---|
| 防守型选股 | `/` | `static/index.html` | 总览 / 选股结果 / 模型透明性 / 数据可得性 / 运行台 | `/api/*` |
| AI 策略平台 | `/platform` | `static/platform.html` | 策略工作台 / 策略选股 / 因子研究 / 回测 | `/api/platform/*` + `/api/run` |

两者的后端共用同一套内核与缓存：选股口径只有一份，差异只在**前端呈现**与**平台能力**。
防守型前端不加载平台脚本，平台前端自带导航与请求层，互不依赖。

| Operation | Method/path | Auth/owner | Request | Response | Errors | Idempotency/version |
|---|---|---|---|---|---|---|
| 服务健康 | GET /api/health | 无 | — | `{status:"ok", version, python, market, llm:{configured:bool, reachable:bool, model, latency_ms?}, cache_dir, market_date}` | — | 只读；v1 |
| 数据源可达性 | GET /api/sources | 无 | — | `{realtime:[{name,available}], history:[...], fundamentals:[...], macro:[...], notes:[...]}` | — | 只读；v1 |
| 规约摘要 | GET /api/spec | 无 | — | `{iron_rules:[str], thresholds:{...}, scoring_weights:{...}, stages:[{stage,name,rules:[str]}], indicators:[{name,condition,action}]}` | — | 只读；直接读 config/agent_spec.yaml，禁缓存过期 |
| 启动选股 | POST /api/run | 无 | `{market:"cn", top:10, enrich_limit:200, deep_dive:true, us10y:number\|null, strategy_id:int\|null, strategy_mode:"filter"\|"weight"\|"off"}` | `202 {task_id, status:"queued"}` | 400 参数越界(top 1..50, enrich_limit 1..600 / strategy_mode 非法 / 选了策略却把 mode 设成 off) / 409 已有任务在跑 | 幂等键=同一时刻仅一个 run；新请求 409 |
| 任务状态 | GET /api/run/{task_id} | 无 | — | `{task_id, status:"queued\|running\|done\|error", stage, message, pct, started_at, finished_at, elapsed_s, result_ready, error?}` | 404 task_id 不存在 | 只读；v1 |
| 任务结果 | GET /api/run/{task_id}/result | 无 | — | `{screen:{stage1:int,stage2:int,stage3:int,stage4:{...},notes:[str],codes:[str]}, reports:[Report], allocations:[{ticker,weight,expected_volatility,risk_parity_contribution}], summary:{...,strategy_id,strategy_mode}}` | 404 不存在 / 409 未完成 | 只读；v1 |
| 最近一次结果 | GET /api/latest | 无 | — | 同"任务结果" | 404 尚无任何结果 | 只读；v1 |
| 单股详情 | GET /api/stock/{code} | 无 | — | `{ticker,name,stage:{stage_id,confidence,evidence:[str]}, research:[{agent_id,role,score,confidence,evidence_list,stage_context}], votes:[{voter_id,buy_low,buy_high,sell_low,sell_high,stop_loss,judgment,confidence,rationale}], delphi:{rounds,consensus_score,source}, calibration:{applied:[str],skipped:[str],multipliers:{}}, metrics:{price,pe_ttm,pb,debt_ratio,roe_3yr,garch_vol_forecast,sw_l1,ma200,main_outflow_5d_ratio}}` | 404 该代码不在最近结果中 | 只读；v1 |
| 导出 CSV | GET /api/run/{task_id}/export.csv | 无 | — | `text/csv; charset=utf-8`，列=报告表格列 | 404 不存在 / 409 未完成 | 只读；v1 |
| 健康检查(轻) | GET /api/ping | 无 | — | `{"pong":true}` | — | 只读；v1 |

## Report 结构（reports[] 元素）

```json
{
  "ticker": "600096",
  "name": "云天化",
  "final_judgment": "fairly_valued | undervalued | overvalued",
  "final_confidence": 0.5548,
  "buy_zone": {"low": 21.5, "high": 23.55},
  "sell_zone": {"low": 27.9, "high": 30.0},
  "stop_loss": 20.4,
  "macro_warnings": ["..."],
  "stage_id": 3,
  "portfolio_action": "NEW",
  "stage_detail": {"stage_id": 3, "confidence": 0.2, "evidence": ["..."]},
  "delphi": {"rounds": 1, "consensus_score": 0.9533, "source": "local", "research_count": 15, "vote_count": 10},
  "calibration": {"applied": ["..."], "skipped": ["..."], "multipliers": {"buy_zone": 0.95}},
  "macro_missing": ["us10y", "gpr_percentile"],
  "metrics": {"price": 25.01, "pe_ttm": 10.98, "debt_ratio": 0.476, "roe_3yr": 0.2457, "sw_l1": "化学原料和化学制品制造业"}
}
```

> **deep_dive=false 时**：`final_judgment` / `final_confidence` / `buy_zone` / `sell_zone` / `stop_loss` 为 `null`（未做估值，不得伪造）；前端渲染为「—」并在抽屉注明「没有研究记录（可能未开启深度尽调）」。
> 所有数值字段的缺失统一为 `null`（不出现 `NaN` 字面量）；接口响应带 `Cache-Control: no-store`。

## 攻防火控新增接口（2026-11-12）

| 操作 | 方法/路径 | 请求 | 响应 |
|---|---|---|---|
| 市场状态 | GET /api/regime | — | `{available, date, state, raw_state, votes:[{signal_type,value,direction}], veto_triggered, hysteresis_pending, routing, risk_budget, hedge_plan, missing, error}` |
| 席位契约 | GET /api/seats | — | `{seats:[{seat_id,pack,display_name,horizon,regime_constraints,method,bias,failure_modes,state_rules,source}], source}` |
| 单股攻防重研 | POST /api/stock/{code}/attack-defense | `{stage_context:1}` | `202 {task_id, kind:"seats", code}`；用 `GET /api/run/{task_id}` 轮询（`kind="seats"`） |

### 语义

* `state` ∈ `OFFENSIVE / CAUTIOUS_OFFENSIVE / CAUTIOUS_DEFENSIVE / DEFENSIVE`，
  由 `analysis/regime.py` 确定性算出（ERP + 趋势 + 波动率三票 + 否决升级 + 2 日滞回）。
  **LLM 不得改写**；探测失败时 `available=false` 且 `state="DEFENSIVE"`（不猜进攻）。
* `votes[].direction` ∈ `offense / defense / neutral`；`signal_type` ∈ `erp / trend / vol`。
* `routing` 直接来自 `config/agent_spec.yaml` 的 `seat_routing`，结构是**攻/防包权重**：
  `{offensive: {seats, weight}, defensive: {seats, weight}, shared: {seats, weight}}`；
  `risk_budget` 来自 `regime` 段；`hedge_plan` 由 `analysis/hedge.py` 按 `hedge` 段算出（期货贴水不可得时用 MO_put 并写明原因）。
* `GET /api/seats` 只做**结构化读取**，不改写 `config/seats/*.md`（唯一真相源）。
  每席带 `pack`（`offensive` / `defensive` / `shared`）、`veto_power` 与四态 `regime_constraints`。

### 既有接口的向后兼容加字段

| 接口 | 新增字段 | 说明 |
|---|---|---|
| `GET /api/spec` | `seat_routing` `regime_budget` `hedge` `cppi` `synthesis` `thresholds_by_regime` `scoring_weights_by_regime` `stage2_rules_by_regime` | 全部直接来自规约，只读 |
| `GET /api/latest` 与 `GET /api/run/{id}/result` | `screen.regime_state` `regime` `summary.regime_state` | 本轮运行时用的市场状态；`regime` 为完整对象 |
| `POST /api/run` | 请求体 `regime_state?: string` | 省略 = 自动探测；给出则覆盖（四态，非法值返回 400 `invalid_params`） |

攻/防两套筛子的三张表（都在 `screener_engine` 段下，只读）：

| 字段 | 作用 |
|---|---|
| `thresholds_by_regime` | Stage1 硬阈值 / Stage2 宏观阈值 / Stage3 技术阈值（Stage3 另有 `require_above_ma`、`ma_extension_max`、`require_volume_confirm` 三个开关） |
| `scoring_weights_by_regime` | Stage1 **打分权重**（因子 → 四态），因子集限定在 `stage1_quant.FACTOR_DIRECTIONS` |
| `stage2_rules_by_regime` | Stage2 **宏观口径**（`us10y_tech_multiplier` / `us10y_dividend_multiplier` / `gpr_excluded_industries` / `gpr_foreign_debt_high`） |

> 数值缺失一律 `null`，不出现 `NaN`；`/api/regime` 与 `/api/seats` 同样遵循。

## 约束



- 任务在后台线程执行（FastAPI BackgroundTasks / 自建线程池），API 立即返回 task_id；同一时刻只允许一个 run（内存态 `RUNNING_TASK_ID`）。
- 进度由内核阶段回调写入内存 store，GET /api/run/{task_id} 读取；进程重启后状态丢失属预期（result 持久化到 D:\ai\cache\last_run.json，/api/latest 从该文件读）。
- 后端不得把 MINIMAX_API_KEY 写入任何响应体、日志或错误信息；`/api/health` 只回 `configured:bool`。
- 数值统一 float，价格保留 2 位由前端格式化，后端不做四舍五入。

## 平台接口（/api/platform/*）

多用户策略平台新增能力。前缀 `/api/platform`，错误格式同上（`{"error":{code,message}}`）。
鉴权由环境变量 `QUANT_PLATFORM_AUTH` 控制：默认 `false`（本地单用户免鉴权），
设为 `true` 时写操作必须带 `Authorization: Bearer <jwt>`。

| 操作 | 方法/路径 | 请求 | 响应 |
|---|---|---|---|
| 平台自检 | GET /api/platform/status | — | `{factors:{available,factorCount}, strategy:{available}, storage:{available,dbPath}, auth:{required}, latestResult, cachedHistories}` |
| 注册 | POST /api/platform/auth/register | `{username,password,email?}` | `{token, user}`；409 用户名已存在 |
| 登录 | POST /api/platform/auth/login | `{username,password}` | `{token, user}`；401 凭据错误 |
| 当前用户 | GET /api/platform/auth/me | — | `{user, authRequired}` |
| 策略列表 | GET /api/platform/strategies | — | `{strategies:[...]}`（不含代码体） |
| 校验策略 | POST /api/platform/strategies/verify | `{code}` | `{valid, manifest, error}` |
| 新建策略 | POST /api/platform/strategies | `{name,code,description?,visibility?}` | `{strategy}`；400 契约校验失败（code 为上游错误码） |
| 策略详情 | GET /api/platform/strategies/{id} | — | `{strategy}`；404 |
| 版本历史 | GET /api/platform/strategies/{id}/versions | — | `{versions:[...]}` |
| 更新策略 | PUT /api/platform/strategies/{id} | `{code?,name?,description?,visibility?,note?}` | `{strategy}` |
| 删除策略 | DELETE /api/platform/strategies/{id} | — | `{deleted, id}` |
| 因子目录 | GET /api/platform/factors | — | `{factors:[...], count}` |
| 因子研究 | POST /api/platform/factors/research | `{scores?,forwardReturns?,quantiles?,holdingDays?}` | `{statistics:{ic,rank_ic,coverage,sample_count}, quantileReturns, sampleCodes, source}` |
| 因子 FDR | POST /api/platform/factors/benchmark | `{factorIds?,holdingDays?,minAbsIc?,fdrAlpha?}` | `{rows:[{factorId,sampleCount,rankIc,ic,pValue,qValue,coverage,classification,direction}], summary}` |
| 回测 | POST /api/platform/backtest | `{asOf?,holdingDays?,initialCapital?,commission?,slippage?,codes?}` | `{metrics, robustness, trades, skipped, equityCurve, equityDates, resultStatus}` |

### 时点语义（重要）

* `forwardReturns` 必须**从锚点往后取**：给了 `asOf` 就取 `asOf` 之后第 N 根；
  没给就取序列最后 N+1 根。往回数是未来函数缺失时的静默错位，禁止使用。
* 回测只模拟选股日**之后**的走势；`asOf` 缺省时锚点自动放在倒数第 N+1 根。
* 净值曲线是**逐日盯市**的日频序列，夏普按 `sqrt(252)` 年化。
  不能用按交易累加的稀疏曲线年化，夏普会被严重高估。
* FDR 显著性判定基于 **q 值**（`qValue <= fdrAlpha`），不能只看 `|IC|` 大小。
  `classification` 取值：`significant` / `directional` / `insufficient_data` / `null`。
* `direction` 显式标出因子方向：`positive`（高分涨）/ `negative`（高分跌，反向因子）。

## 策略运行时（用户自带策略真正执行）

用户的策略代码在 `quant_picker.app.runtime` 的运行时里执行，遵循上游 Strategy API V2 契约。

| 操作 | 方法/路径 | 请求 | 响应 |
|---|---|---|---|
| 回测已保存策略 | POST /api/platform/strategies/{id}/backtest | `{code?,initialCapital?,commission?,slippage?,start?,end?,params?}` | `{manifest, symbols, metrics, trades, equityCurve, equityDates, logs, barCount, startDate, endDate, costModel, resultStatus}` |
| 试跑未保存代码 | POST /api/platform/strategies/preview-backtest | 同上（必须带 `code`） | 同上 |

### 运行时语义（与上游一致）

* **无未来函数**：第 T 根 bar 产生的订单在第 T+1 根 bar 的**开盘价**成交；
  止损/止盈用当根 bar 的 low/high 判定。
* **目标单在成交时算差额**：`order_target_percent` / `order_target` / `order_target_value`
  的差额按成交当时的净值与持仓计算；同一标的的连续目标单只保留最新一条，
  不会叠成多笔建仓。
* **成本显式**：佣金与不利滑点单边计（默认各 0.05%），成交价含滑点、现金扣佣金。
* **`pnl` 是收益率**，不是金额；`grossReturn` 为不含佣金的价差收益率。
* **净值曲线是逐日盯市的日频序列**，夏普按 `sqrt(252)` 年化，最大回撤按日频净值算。
* 危险代码（`open` / `eval` / `exec` / `__import__` / `subprocess` / `socket` / dunder）
  由 `qd_strategy.safe_exec` 在隔离子进程中拦截，错误码保留上游语义。

### 行情来源

运行时读取内核缓存的 `<cache>/history/_batch.pkl`：`{code: DataFrame[date, open, high, low, close, volume, amount, ...]}`。
策略里写 `600519.SH` 这样的带后缀代码也能匹配到缓存里的纯代码键。
没有行情缓存时先到「运行台」跑一次选股。

**缓存语义**：逐股缓存 `<cache>/history/<code>.pkl` 是新鲜度的权威（24 小时有效，
每次成功抓取都会重写）；`_batch.pkl` 是聚合文件，**合并写入**而不是整份覆盖——
覆盖写会让「这一批没抓到」清空之前抓到的全部行情。
聚合文件里「逐股缓存已过期」的条目会被剔除，没有逐股缓存可判断的条目保留。
上层要某只票的行情而聚合文件里没有时，会退回逐股缓存补齐（`pipeline._load_histories`）。

## Stage 4：用户自带策略作为第 4 道关卡

用户策略不再只是「单独回测看绩效」，而是能直接参与选股流水线的第 4 关。
`POST /api/run` 带上 `strategy_id` + `strategy_mode` 即生效。

| 字段 | 取值 | 语义 |
|---|---|---|
| `strategy_id` | `int` / `null` | 平台策略注册表里的策略 id；`null` = 不启用策略把关 |
| `strategy_mode` | `filter` | 策略不持有的票**不进入** Top N（剔除） |
| | `weight` | 不剔除，但组合权重改用策略给的权重（覆盖风险平价） |
| | `off` | 关闭（与 `strategy_id=null` 等价；两者同时给会 400） |

### 执行语义

* 策略按**自己声明的股票池**跑（`context.set_universe([...])`），
  跑完取它的**最终持仓集合与权重**，再与 Stage3 候选池取交集。
* **符号归一化**：策略侧用规范符号（`000568.SZ`），内核侧用纯代码（`000568`）；
  对账前统一走 `app.runtime.normalize_symbol`，否则交集恒为空。
* **策略失败不中断选股**：编译失败 / 沙箱拦截 / 执行异常 → `stage4.enabled=false`，
  候选池退回 Stage3 原逻辑，原因写进 `screen.notes`。
* `filter` 模式下 `screen.codes` = 策略持仓 ∩ Stage3 候选池。

### `screen.stage4` 结构

```json
{
  "enabled": true,
  "mode": "filter",
  "name": "MA20 突破",
  "universe": ["000568.SZ", "600690.SH"],
  "signals": {"000568.SZ": {"action": "buy", "weight": 0.6, "reason": "close above MA20"}},
  "weights": {"000568.SZ": 0.6},
  "metrics": {"sharpe": 0.83, "max_drawdown": -0.12, "total_return": 0.21},
  "selected": ["000568"],
  "dropped": ["600690"],
  "notes": ["用户策略剔除 1 只（策略不持有）：600690"]
}
```

`selected` / `dropped` 用纯代码（与 `screen.codes` 同口径），
`weights` / `signals` 用策略的规范符号（与策略回测结果同口径）。

## AI 写策略

| 操作 | 方法/路径 | 请求 | 响应 |
|---|---|---|---|
| AI 生成/修改策略 | POST /api/platform/strategies/ai-generate | `{instruction, currentCode?, timeout?}` | `{code, explanation, notes, model, valid, error, manifest, attempts, availableSymbols}` |
| 可回测标的列表 | GET /api/platform/market-data/codes | — | `{symbols:[...], count}` |

### 语义

- **AI 不拥有特权**：生成的代码一律重新送进 `compile_strategy_v2` 沙箱校验，
  校验不过 `valid=false` 并带上契约错误码，调用方**不应**让它进入保存/回测流程。
- **自愈重试**：校验失败会把错误码与源码一起喂回模型让它自己改，最多 3 轮
  （`attempts` 字段返回实际轮数）。常见触发点是"模块级常量必须是字面量"。
- **标的可用性**：服务端把行情缓存里可用的标的喂给提示词，AI 只会从这些里选；
  否则回测会取不到数据。
- **凭据不出服务端**：LLM 调用只在后端发生，前端拿不到 key。
- **可迭代**：`currentCode` 非空时，模型是"改"而不是"重写"。
- 提示词见 `src/quant_picker/app/ai_author.py` 的 `CONTRACT_PROMPT`，
  包含可用的 context/data/下单 API 白名单、成交与成本语义、沙箱红线。

### AI 输出协议（v2）

模型输出**不是 JSON**，而是「围栏代码块 + 说明 + 注意」：

````
```python
<完整策略源码>
```

说明：<两三句话>
注意：<要点1>
````

原因：策略代码里满是 `{` `}`，让模型输出 JSON 包裹代码时括号配对极易抓错
（实测多次出现「模型输出中没有可解析的 JSON」）。文本协议用正则切围栏，稳。

`POST /api/platform/strategies/ai-generate` 的请求/响应：

| 项 | 说明 |
|---|---|
| 请求 | `{instruction, currentCode?, history?[], timeout?}` |
| `history` | 多轮上下文（`[{role, content}]`），前端维护、后端透传 |
| 响应 `reply` | AI 的自然语言回复（问答模式只有这个） |
| 响应 `intent` | `ask`（只解释，不改代码）/ `edit`（返回新代码） |
| 响应 `code` | 新代码（edit 模式） |
| 响应 `changed` | 代码是否真的变了 |
| 响应 `diff` | 行级 diff：`[{op: "same"|"add"|"del", text}]` |

### 性能与稳定性

| 问题 | 处理 |
|---|---|
| litellm 未传 `timeout`（默认 600s）× 4 级重试阶梯 × 3 轮改写 | `LLMRouter.complete_text/complete_json` 新增 `timeout`（默认 None=不变）与 `max_steps` |
| litellm 每次调用白等 ~45s 拉 GitHub 模型价格表 | `LITELLM_LOCAL_MODEL_COST_MAP=True`，改用本地备份表 |
| thinking 吃光 token 导致正文为空（`finish_reason=length`） | AI 写作用 8192 tokens；思考超预算自动降级为关闭思考 |
| 模型 JSON 解析失败 | 改用围栏文本协议（见上） |

实测：单次生成 32~84 秒（取决于思考长度），一次通过率约 60%，失败会自动重试收敛。

### 契约白名单要写进提示词

沙箱只允许特定的内建函数与 import，**用了白名单外的（如 `getattr`）会被契约直接拒绝**。
提示词里必须写明完整白名单，否则模型会写出 `getattr(...)` 这类被拒的代码。
当前提示词见 `app/ai_author.py` 的 `CONTRACT_PROMPT`。
