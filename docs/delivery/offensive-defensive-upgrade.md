# 交付记录 · 攻防自适应（进攻/防守双引擎）改造

- 日期：2026-11-11
- 依据：《进攻型量化选股 Agent · 完整改造方案 v1.0》（附件 `20261111-221603-326_..._deepseek_markdown_20261111_40ee0c.md`）
- 代码基线：`D:\ai\defensive-quant-picker` v0.3.0（editable 安装 → `src/quant_picker`）
- 运行环境：`D:\ai\.venv-picker`（Python 3.14.6，pydantic 2.14.2）

---

## 1. 本轮做了什么

把「防守型单引擎」升级为**攻防自适应双引擎**：确定性 regime 检测 → 状态路由 → 双席位包并行 → 跨包加权合成 → 确定性风险预算与对冲。

| # | 方案项 | 落地文件 | 状态 |
|---|---|---|---|
| F1 | 全局数据契约 | `src/quant_picker/contracts/schemas.py`（新建包）+ `contracts/__init__.py` | ✅ 路径按本项目 `src/quant_picker/...` 布局映射；与存量 `src/quant_picker/schemas.py` **并存不覆盖** |
| F2 | regime 配置 | `config/regime.yaml`（新建）+ `src/quant_picker/analysis/regime.py`（新建探测器） | ✅ 数据源全部实测替换，见 §3 |
| F3 | 规约追加段 | `config/agent_spec.yaml` | ✅ 新增 `seat_routing / synthesis / regime / hedge / cppi`；`system_meta.iron_rules` 按方案改写并保留项目原有两条 |
| F4–F6 | 防守三席 md | `config/seats/{buffett,munger,graham}.md` | ✅ 方案 §5.1–5.3 原文 + 证据类别化 |
| F7 | 进攻席 leopold | `config/seats/leopold.md` | ✅ **席位更名**（方案里的 `leopard` 是误写），内容按 Leopold Aschenbrenner 真实方法重写 |
| F8 | 进攻席 serenity | `config/seats/serenity.md` | ✅ 按 SEC 485APOS 的「瓶颈 7 因子」重写打分骨架 |
| F9 | 进攻席 livermore | `config/seats/livermore.md` | ✅ 按一手原文校验后的 24 章蒸馏重写 |
| F10 | 席位加载器 | `src/quant_picker/analysis/seats/loader.py`（新建包） | ✅ 路径解析 + frontmatter 解析 + 状态契约校验（方向白名单/置信度上限/证据类别） |
| F11 | delphi 席位化 | `src/quant_picker/analysis/delphi.py` | ✅ 新增 `run_seats / _vote_one_seat / _build_seat_output / _synthesize / run_delphi_analyze`；**原 10 票防守链路保留不动** |
| F12 | router 结构化输出 | `src/quant_picker/llm/router.py` | ⚠️ **未引入 instructor**（离线轮子里没有该包，且要求零新增依赖），用原生实现等价语义，见 §4 |
| F13 | MCP 工具 | `src/quant_picker/tools/server.py` | ✅ `quant_screener` / `run_delphi_analyze` 新增**可选** `regime_state`；原有调用方式不变 |
| F14 | 契约测试 | `tests/test_seats_contract.py`（新建） | ✅ |
| F15 | 路由测试 | `tests/test_routing.py`（新建） | ✅ |
| 追加 | 端到端测试 | `tests/test_delphi_e2e.py`（新建，mock LLM） | ✅ 方案 §11 验收命令要求 |
| 追加 | 席位蒸馏档案 | `docs/architecture/offensive-seat-distillation.md` | ✅ |

**测试**：230 项全绿（改造前 221 项），耗时 4.3s。

---

## 2. 对方案原文的事实校正（重要）

方案的 §0.3 与 §5 有三处与公开可查材料不符，改造时按**可核实的一手材料**落地：

| 方案原文 | 校正 | 依据 |
|---|---|---|
| `leopard` = 猎豹（动量突破） | 席位应为 **leopold**（Leopold Aschenbrenner，AI 物理瓶颈），已全面重写 | 用户确认 + 一手长文 https://situational-awareness.ai/ |
| Serenity「2023 年起在 X 走红、粉丝 85 万、4502%、两年 225 倍」 | X 账号 **2025-07** 才开（handle `@aleabitoreddit`）；81 万为 2026-06-11 单点快照；4502% 为 2026-05-26 自述，2026-11-07 自述已降至 +594.4%，第三方测算高点回撤 −84.9% | Reuters/Bloomberg/FT 转述 + trackserenity 镜像 + Alphatica 复盘 |
| AXTI「2022 年 $12、占全球产能 25–35%、后涨到 70+」 | $12 落在 **2025-11~12**，$70+ 落在 **2026-04**，相隔三年；「25–35% 产能」无出处；「市值约 2 亿」成立（2022 年末 $0.19B） | companiesmarketcap 历史 + AXT 8-K + IntelliEPI 法说会 |

另：利弗莫尔的多条流行金句经一手全文检索**并非原句**（"pivotal point" 在 1923 版 0 命中、"the trend is your friend"、"cut your losses let your profits run"、"the market is a sham" 均非原句），席位文件已按核实结果改写并标注。

---

## 3. regime 数据通道的实测结论（方案的数据源假设不成立）

| 方案假设 | 实测 | 处置 |
|---|---|---|
| 中证全指 000985.CSI 的 PE/ERP | 中证官方估值接口每个指数**只给近 20 个交易日**；新浪 000985 日线只到 2016-06-13 | 改用 **乐咕乐股指数 PE（中证800，2007-01 起月度，含滚动市盈率=PE_TTM）** |
| ERP 滚动 2500 **日** | 公开 PE 历史只有月度粒度（239 个观测） | 窗口改为 **120 个观测（≈10 年）**，`min_samples: 60`，并在配置里写明原因 |
| 中债 10Y | `ak.bond_china_yield` 单次跨度**必须 < 1 年**，超出会**静默返回空表** | 按 12 个月分段拉取后拼接（`data.bond.fetch_chunk_months`） |
| 指数日线 | `ak.stock_zh_index_daily("sh000906")` 可用（5307 根，至 2026-11-11） | 采用；符号需从 `000906.SH` 转成新浪写法 `sh000906` |

**首次实跑结果（2026-11-11）**：ERP z=+0.755（中性）、趋势（价低于 MA200 12.98%）防守、波动（20 日/60 日比 1.186 > 1.10）防守 → 净票差 −2 → **DEFENSIVE**，否决未触发，滞回无待确认项。
数据自洽性核对：中证800 近 250 日高点 5713.4 → 低点 4371.1，现价 4524.94，低于 MA200（5200.12）13.0%，判定成立。

---

## 4. 方案的偏离与理由

| 偏离 | 理由 |
|---|---|
| **未引入 instructor** | 本机离线轮子（`D:\ai\wheels`，102 个）里没有该包，项目要求零新增依赖 + 离线可用。改为在 `LLMRouter.complete_structured` 里原生实现 instructor 的核心语义：pydantic 校验失败 → 把 `ValidationError` 回注给模型自修复（默认 3 次），外层仍套 MODULE 6 的 JSON 截断阶梯 |
| `contracts/` 放在 `src/quant_picker/` 下 | 方案给的是通用执行 agent 的伪代码路径（`analysis/`、`llm/`、`tools/` 都在包外）。本项目实际布局是 `src/quant_picker/...`，故按同构映射；存量 `src/quant_picker/schemas.py` 不动 |
| `complete_json` 签名未改 | 方案 §F11 用的是 `llm_router.complete_json(system=..., user=..., response_model=...)` + 异步；现有实现是 `complete_json(messages, tier, max_tokens, temperature)` 同步。改为**新增** `complete_structured(...)` 而非改签名，避免破坏 21 个既有调用点 |
| `quant_screener` 保留 `list[str]` 返回 | 用户既有硬约束「MCP 三个工具同名同签名」；方案 F13 只要求新增 `regime_state` 参数。返回类型保持列表，详情在 `run_delphi_analyze` 的席位输出里 |
| regime 探测**移出筛选热路径** | 实测发现：把探测放进 `screen()` 会让**每次筛选都隐式联网**（测试环境冷缓存时单次 146 秒，中债 12 段 HTML 解析）。改为：MCP 工具在**入口边界**显式探测一次并注入；管道内只用已知状态，未知时回退 DEFENSIVE（等价于原有防守阈值，零行为回归）。开关：`QUANT_AUTO_DETECT_REGIME` |
| 原 10 票防守链路保留 | 方案 §7.1 说「旧 V01–V10 常量删除」。直接删除会让**正在运行的防守看板**失去 3 票人格投票、区间中位数口径变化。故新链路独立为 `run_seats()`，`VOTING_ROLES` 标注为遗留；新链路的辅助 6 席复用旧投票 agent 的提示词口径 |
| 阈值覆盖层（`thresholds_by_regime`）数值 | 方案只给了「进攻态用进攻阈值」的方向、没给数值。现值为**引擎自设起点（origin: engine）**，在规约里显式标注，待回测校准 |

---

## 5. 顺带修掉的三处「提示词坑」（方案附录 A）

1. **事实白名单**：`FACTS_WHITELIST` 扩到 46 个真实字段，补齐 `capex_intensity / backlog_months / headcount_growth / prepaid_growth / cash_conversion / staff_num / rev_growth`，并新增技术面 `ret_20d / ret_60d / vol_ratio_20 / turnover_pct`（Stage3 用已下载的日线算，**零额外请求**）。
2. **幻觉指标名**：`STAGE_METRIC_PRIORITY` 里的 `capex_to_rev / roic / cash_runway / nrr / order_coverage / supply_demand / agent_evidence / outcome_based_rev / payout_ratio` **内核并不计算**，全部替换为真实字段；并加单测断言 `STAGE_METRIC_PRIORITY ⊆ FACTS_WHITELIST`。
3. **席位提示词独立成文件**：六个 md 独立，代码里不写死人格名与路由树。

---

## 6. 顺带修掉的一个「真相源漂移」隐患

- 现象：项目是 editable 安装，`config.py` 的 `_resolve` **优先取包内副本** `src/quant_picker/config/agent_spec.yaml`，而仓库根 `config/agent_spec.yaml` 才是真相源 —— 改根目录不会生效。
- 处置：
  1. `_resolve` 顺序改为**仓库根优先**，包内副本仅在「已安装为 wheel、仓库根不存在」时兜底；
  2. `scripts/build_package.py` 的 `sync_config()` 扩展到 `regime.yaml` 与 `config/seats/*.md`；
  3. `pyproject.toml` 的 package-data 增加 `config/seats/*.md`；
  4. 新增单测 `test_config_copies_are_in_sync`：两份不一致直接失败并提示跑 `scripts/build_package.py`。

---

## 7. 方案 §12 未决参数 —— 已于 2026-11-12 全部人工确认

| 参数 | 人工结论 | 落地位置 |
|---|---|---|
| 包内三席权重起点 | **各席均权**（leopold / serenity / livermore 各 1/3） | `synthesis.seat_weights: null`（null = 均权），结论已写进规约注释 |
| 辅助 6 席权重 | **暂不启用**，保持 null → 辅助席不参与加权，只在报告 `warnings` 登记「未决」 | `synthesis.auxiliary_weight: null` |
| CPPI 触发线 | **从高点回撤 −5%**（不采用滚动 5 日 −2%，也不采用两者取先到者） | `cppi.drawdown_threshold: -0.05` |
| 防守三席 md 是否已存在 | 已核实 `config/seats/` 原本不存在 → **本轮新建，无需 merge** | `config/seats/{buffett,munger,graham}.md` |
| Serenity 供应链图谱 | **本轮不做**（方案未纳入范围）；席位改为用「SEC 7 因子 + 缺失即记 0」的方式表达，等要上简化版手工 JSON 时再补 | `config/seats/serenity.md` 第 3 步 |

> 另有 1 项方案未列、由本轮新增并已确认：**攻/防状态下的 Stage3 筛子阈值**保留引擎自设起点
> （`screener_engine.thresholds_by_regime`，已标注 origin: engine，待回测校准）。

---

## 8. 真实 LLM 实跑验证（六席全通）

用真实 MiniMax-M3.1-Flash、真实事实字段跑六个席位（600941 样例数据），**并行 91.5 秒全部产出合规结果**：

| 席位 | 状态 | 方向 | 置信度 | 止损 | invalidation | 证据条数 | 耗时 |
|---|---|---|---|---|---|---|---|
| leopold | OFFENSIVE | watch | 0.45 | — | 56 字 | 5 | 91.5s |
| serenity | OFFENSIVE | watch | 0.42 | — | 56 字 | 6 | 34.4s |
| livermore | OFFENSIVE | **long** | 0.70 | 17.9 | 46 字 | 5 | 39.1s |
| buffett | CAUTIOUS_DEFENSIVE | watch | 0.74 | — | 60 字 | 5 | 27.6s |
| munger | CAUTIOUS_DEFENSIVE | watch | 0.76 | — | 70 字 | 6 | 26.3s |
| graham | CAUTIOUS_DEFENSIVE | watch | 0.62 | — | 38 字 | 5 | 25.3s |

**验证到的三件事**：

1. **不编造**：数据没给的地方，席位直接写"未提供终端订单或长约原文，需求硬证据不完整""缺 CR3/CR2 及认证商家数""缺少突破后回抽数据"，而不是补一个像样的数字；
2. **证据类别化生效**：六席的 `evidence_list` 全部以 `[需求]/[约束]/[环节]/[映射]/[证伪]`、`[护城河]/[盈利质量]/[资本配置]/[估值锚]`、`[预期差]/[逆向情绪]/[多模型]/[机会成本]`、`[估值分位]/[资产保护]/[盈利稳定]/[股息]` 开头，与 frontmatter 的 `require_evidence` 对得上；
3. **人物失败模式落地**：leopold 在证伪条件里写下「转为 long 后浮亏 8% 无条件减仓」——即 2026-07 爆仓那条硬教训；livermore 写「禁止摊平亏损；首仓盈利前不加仓；达到 1R 后只跟踪止损，不设固定目标价」，并且自己把 18.00 关键点标注为「引擎自设 origin: engine」。

**顺带修掉的一个真问题**：席位提示词长（4.2K 字符）+ 思考预算，首轮常被截断触发阶梯重试，单席耗时 70–90 秒 > 原 `agent_timeout` 60 秒 → **席位被 asyncio 静默掐掉**（首轮实跑六个全 null）。处置：
* 新增 `Settings.seat_timeout`（默认 180s，`QUANT_SEAT_TIMEOUT` 可调），席位用独立超时；
* 席位首轮 `max_tokens` 2048 → 4096，减少触发截断阶梯；
* 提示词加长度上限（evidence ≤ 6 条、每条 ≤ 80 字、invalidation ≤ 120 字）并明确「数据没给到的字段就明说没给，不要编」；
* 同时把 `SeatOutput` 的 **JSON Schema 显式写进 system 提示词** —— 否则模型不知道 `horizon` 的枚举取值，会输出"3-6个月"这类自由文本导致校验失败、席位被丢。

---

## 9. 验收命令

```powershell
# 单测（230 项）
D:\ai\.venv-picker\Scripts\python.exe -m pytest D:\ai\defensive-quant-picker\tests -q

# 契约 / 路由 / 端到端
D:\ai\.venv-picker\Scripts\python.exe -m pytest D:\ai\defensive-quant-picker\tests\test_seats_contract.py -q
D:\ai\.venv-picker\Scripts\python.exe -m pytest D:\ai\defensive-quant-picker\tests\test_routing.py -q
D:\ai\.venv-picker\Scripts\python.exe -m pytest D:\ai\defensive-quant-picker\tests\test_delphi_e2e.py -q

# regime 实跑（确定性）
$env:PYTHONPATH='D:\ai\defensive-quant-picker\src'
D:\ai\.venv-picker\Scripts\python.exe -c "from quant_picker.analysis.regime import detect_regime; s=detect_regime(); print(s.result.model_dump())"

# 服务
& 'C:\Windows\System32\cscript.exe' //nologo 'D:\ai\defensive-quant-picker\start_web_hidden.vbs'
```

> 方案 §11 的 `python -m backtest.run --regime config/regime.yaml --screener config/screener.yaml` **无法直接执行**：本项目没有 `backtest.run` 模块、也没有 `config/screener.yaml`。等价能力由 `src/quant_picker/app/research.py`（`backtest_selection`）+ `config/regime.yaml` 承担，本轮未新建该 CLI。

---

# 第二轮（2026-11-12）· 问卷式德尔菲投票机制 + 缠论席

> §7–§9 是**第一轮**（六席双包）的记录。以下是第二轮，按 2026-11-12 的人工拍板重做。

## 0. 人工拍板的三件事

1. **同一批席位，两套契约**：四个席位（缠论 + serenity + leopold + livermore）在所有状态都参与投票；
   状态只改「契约」（各席方向白名单 / 置信上限）与「漏斗阈值」。**巴菲特/芒格/格雷厄姆置换出局**，
   文件**保留**在 `config/seats/_retired/`（未删除，可随时恢复）。
2. **缠论有一票否决权**：结构不成立时可否决全场。
3. **两轮收敛**：弱共识（任一维度 CV ≥ 0.25）自动进第 2 轮。

> ⚠️ **本节已被第三轮推翻**（2026-11-12 晚，用户再次纠正方向）。
> 正确口径见下方「第三轮」：防守三席**不退出**，攻/防是**两套包按行情切换**，不是同一批席位四态通用。
> 本节保留作为决策留痕。

---

---

# 第五轮（2026-11-12 晚）· 攻/防仪表盘

> 第四轮调研把「我们和外部差在哪」写清楚了，但这些结论**没有落到界面上**——
> 面板上看不到状态位置、三票强度、攻/防包权重随状态的变化，也看不到状态切换的历史。
> 本轮把攻/防体系做成**接真实 API 的活仪表盘**，并顺手修掉三个被这次改造暴露出来的既有 bug。

## 0. 新增面板：「攻/防仪表盘」（攻防态势视图顶部）

| 区块 | 内容 | 数据来源 |
|---|---|---|
| 状态位置 | 当前状态大字 + 四档刻度带（全攻 → 谨慎进攻 → 谨慎防守 → 全守，当前档高亮）+ 否决/滞回/原始态标记 | `GET /api/regime` |
| 三票强度 | 每票一条 0（极防守）→ 1（极进攻）渐变强度条 + 方向徽章 + 原始值与判定阈值 | `votes[].strength` / `thresholds` / `unit` |
| 攻/防包权重 | 进攻包 / 防守包 / 共享席三条权重条 + 成员 + 「不参与投票」标注 | `routing` |
| 状态切换时间线 | 逐日状态色带（进攻橙 / 防守靛蓝）+ 起止日期与交易日数 | `history.daily` |

面板上直接写明：**强度归一化是引擎自设标尺，外部机构多用「历史分位」，尚未对齐**（对应调研 G20）。

## 1. 后端改动

| 项 | 文件 | 说明 |
|---|---|---|
| 三票强度与阈值 | `contracts/schemas.py`（`RegimeSignal`）、`analysis/regime.py` | 新增 `strength`（0~1，契约内 `ge/le` 约束）、`thresholds`（数值）、`unit`（单位字符串） |
| 逐日状态时间线 | `analysis/regime.py` | 滞回历史增加 `daily` 序列；来源为**真实归档** `output/regime/{date}.json` + 滞回历史合并，同日只留最后一条，默认保留 180 日 |
| 接口扩展 | `web/runner.py` | `GET /api/regime` 增加 `signals`（原始诊断值）与 `history`（含 `daily`） |
| 共用态势条 | `static/regime.js` | 三票徽章内嵌迷你强度条（总览页与平台页同步受益）；导出 `renderStrengthBar` 供仪表盘复用 |

## 2. 顺手修掉的三个既有 bug

1. **CSS 变量 `--panel-3` 从未定义**（design-system.css 里 3 处引用）→ 渐变整条失效，
   仪表盘的强度条渲染成白线。已改为已定义的 `--panel-2`。
2. **波动率票的 `value` 与阈值不同单位**：`value` 原本是短周期**年化波动率**（0.214），
   而 `thresholds` 是**短/长比值**口径（1.10 / 0.90）——面板上会把 0.21 当成比值显示。
   已把 `value` 统一为比值口径（1.186），诊断值 `signals["vol"]` 不变。
3. **regime 归档目录解析错误**：`path.replace("{date}", "")` 会把 `.json` 留在目录名后面
   （`output/regime/.json`），导致时间线永远读不到历史。已改为按 `{date}` 切分取目录。

## 3. 验证

* **新增 `tests/test_regime_dashboard.py`（11 项）**：强度标尺自洽、阈值与 value 同单位、
  时间线只收真实归档（缺 state 跳过、`_history.json` 排除）、目录缺失返回空、
  `/api/regime` 必须带 `signals` / `history`；
* 全量单测 **292 项全绿**；
* 浏览器复验（127.0.0.1:8848）：仪表盘四区块渲染正确 ——
  全守档高亮、ERP 强度 0.755 标记偏右（橙）、趋势与波动率 0.000 贴左（靛蓝）、
  进攻包 0% 灰显「不参与投票」、防守包 100%、共享席 50%、时间线 2 个真实交易日。

---


| 问卷要素 | 选股里的形态 | 实现位置 |
|---|---|---|
| 专家匿名独立意见 | 席位互不可见，只看同一份事实包 | `delphi._run_seat_round` |
| 第 1 轮 1–5 分 Likert + 理由 | 四个维度打分 + 结论 + 买卖区间 + 证伪 | `contracts.SeatOpinion` |
| 中位数/均值/标准差/IQR/CV | 每维度统计 | `seat_vote.dimension_stats` |
| 共识度 强/中/弱 | CV<0.15 / <0.25 / ≥0.25 | `seat_vote.consensus_grade` |
| 第 2 轮回注统计 + 匿名典型意见 | 回注中位数/IQR/CV + 匿名分歧 | `seat_vote.build_feedback` |
| 保留 ±2σ 极端观点 | 改用 **1.5×IQR 离群规则**（4 席时 ±2σ 数学上不可能触发） | `seat_vote.collect_conflicts` |
| 三维加权 0.5/0.3/0.2 | 一致性 / 价格收敛度 / 轮次稳定度 | `seat_vote.summarize_round` |
| 匿名、不让权威主导 | 不按人格加权，只按结构化统计 | 规约 `synthesis.seat_weights: null` |

## 2. 缠论的三重身份（"核心，不能丢"的落法）

1. **确定性底座**：`analysis/chanlun.py` 从日线算分型→笔→线段→中枢→背驰候选→三类买点候选，
   作为**共享硬事实**喂给所有席位，并给出结构判定（成立 / 不成立 / 不可判定三态）。
2. **一个席位**：`config/seats/chanlun.md`，定位「中枢结构否决 + 背驰反向确认」；
   **第三轮起改为 `pack: shared`**——两包都带它出场，任何状态下都持一票否决权
   （不再宣称「谨慎防守态唯一可 long」，因为防守包三席在防守态同样可以给 long）。
3. **报告层**：技术结构成为独立维度与独立面板。

口径全部按缠中说禅原文（课号与争议见 `docs/architecture/chanlun-distillation.md`）：
**线段是简化口径、背驰是近似口径**，输出只称「背驰候选」，不冒充原义。

## 3. 本轮新增/改动

> 第三轮已在本节之上追加 §0.1–§0.6；下表是**第二轮**的记录。

| 项 | 文件 |
|---|---|
| 契约（评分卡/维度统计/共识度/轮次/冲突/否决） | `src/quant_picker/contracts/schemas.py` |
| 确定性缠论计算层 | `src/quant_picker/analysis/chanlun.py` |
| 问卷式聚合内核 | `src/quant_picker/analysis/seat_vote.py` |
| 席位链路改造（两轮 + 缠论事实 + 契约夹取） | `src/quant_picker/analysis/delphi.py` |
| 四个席位契约（第三轮起为七席） | `config/seats/{chanlun,serenity,leopold,livermore}.md` |
| 路由与合成参数 | `config/agent_spec.yaml`（`seat_routing` / `synthesis`；`retired_seats` 已在第三轮移除） |
| 前端（新结果结构 + 缠论面板 + 轮次统计表） | `static/app.js`、`static/design-system.css` |
| 测试 | `tests/test_chanlun.py`（14 项）、`test_routing.py`、`test_seats_contract.py`、`test_delphi_e2e.py` |

## 4. 验证

* **252 项单测全绿**（4.4s，第三轮扩充到 267 项）：缠论计算层 14 项、问卷式聚合 20+ 项、席位契约、端到端。
* 真实 LLM 实跑（600941）：四席 + 15 研究被 **MiniMax Token Plan 用量上限（错误码 2056）** 拒绝，
  系统按设计**降级而不崩溃**：确定性缠论结构照常产出（价格在中枢下方、结构不成立），
  统计层报「n=0 / insufficient」；据此新增 `valid_opinions=0` 字段，界面显示**「不可判定（无人投票）」**，
  不再伪装成「观察」。**该项 LLM 实跑需在额度恢复后复验。**
* 口径漂移防护：`tests/test_core.py::test_config_copies_are_in_sync` 断言仓库根 config/ 与包内副本一致。
* 缠论原文边界已用一手文本核过：`pivotal point` 在 1923 版**零命中**（实为 1940 亲笔书第 5 章），
  「trend is your friend」「cut your profits run」「the market is a sham」均非原句 —— 席位文档按核实结果写。

---

---

# 第三轮（2026-11-12 晚）· 攻/防双包按行情切换

> **触发**：用户指出第二轮做错了方向 —— 防守席（巴菲特/格雷厄姆/芒格）被置换出局，
> 导致进攻与防守都变成 serenity / leopold / livermore，不符合逻辑。
> **正确口径**：进攻包 = serenity / leopold / livermore；防守包 = 巴菲特 / 格雷厄姆 / 芒格；
> 按 regime 切换；攻/防的量化漏斗也要跟着变；缠论保留为核心。

## 0.1 攻/防包与权重映射

`config/agent_spec.yaml::seat_routing`（唯一真相源）：

| regime | offensive | defensive | shared | 实际投票的席位 |
|---|---|---|---|---|
| OFFENSIVE 全攻 | 1.0 | 0.0 | 0.5 | serenity / leopold / livermore / chanlun |
| CAUTIOUS_OFFENSIVE 谨慎进攻 | 0.7 | 0.3 | 0.5 | 全部七席 |
| CAUTIOUS_DEFENSIVE 谨慎防守 | 0.3 | 0.7 | 0.5 | 全部七席 |
| DEFENSIVE 全守 | 0.0 | 1.0 | 0.5 | buffett / munger / graham / chanlun |

* **包权重 = 0 的包不参与投票，也不发起任何 LLM 调用**（`delphi._seat_routing` 按 `active` 过滤）；
* 包内各席均权（席权重 = 包权重 / 包内席数），共享席权重独立，最后统一归一化到 1；
* 各席的方向白名单与置信上限写在各自 md 的 `regime_constraints`：
  **包权重越高，能给的置信上限越高**（防守三席全守态上限 1.0、全攻态只能 watch/avoid；
  进攻三席全攻态上限 1.0、全守态只能 watch/avoid）；
* 缠论改为 `pack: shared`：两包都带它出场，任何状态下都持一票否决权。

## 0.2 攻/防两套量化漏斗

`config/agent_spec.yaml::screener_engine.thresholds_by_regime` 从原来只覆盖 Stage3 的 4 个键，
扩展为**整条漏斗**（Stage1 / Stage2 / Stage3）：

| 层 | 覆盖键 | 进攻态 | 防守态 |
|---|---|---|---|
| Stage1 量化硬筛 | `pe_vs_median` / `debt_ratio_max` / `goodwill_equity_max` / `ipo_min_days` / `stage1_output` | 放宽（1.00 / 0.65 / 0.40 / 365 / 250） | 收紧（0.75 / 0.50 / 0.20 / 500 / 150） |
| Stage2 宏观过滤 | `max_per_industry` / `us10y_high` / `gpr_high_percentile` / `foreign_debt_high` / `tech_industries` / `growth_boost` / `dividend_boost` | 宽（2 只 / 0.055 / 70 / 0.60 / 成长 ×1.15） | 严（1 只 / 0.040 / 50 / 0.35 / 红利 ×1.20） |
| Stage3 技术择时 | `ma_window` / `volume_spike_ratio` / `main_outflow_5d_ratio` / `garch_vol_max` | 150 / 2.5 / 0.08 / 0.08 | 220 / 1.6 / 0.03 / 0.04 |

> 防守端数值经**真实数据校准**（2026-11-12）：初版把全守态设成 PE 0.65 / 负债 0.40 /
> 距 MA 0.25，实测 119 只候选在 Stage1 只剩 5 只、Stage3 归零。已放宽到
> PE 0.75 / 负债 0.50 / 距 MA 0.35 —— 仍然严格更紧，但不再把池子打空。
> 同时给三层各加了**空池保护**：任一层筛空时在 notes 里写明「该层筛子过严 + 该改哪张表」。

* `pipeline.screen()` 把 regime 解析**提前到 Stage1 之前**——否则前三层用同一套阈值，等于没有两套漏斗；
  同时提前到 `build_universe()` 之前，否则快照级 PE 粗筛与补全额度分配仍是单一口径；
* Stage1 / Stage2 / Stage3 统一读同一张 overlay 表（`screener/stage*.py` 的 `regime_state` 参数）；
* **阈值优先级：regime 覆盖 > 环境变量 > 规约基础值**。
  `.env` 里的 `QUANT_PE_RATIO=0.8` 原先会覆盖 regime，导致两套漏斗的 PE 阈值失效——已改为 regime 优先；
* Stage2 的「候选池偏小时自动放宽行业限额」启发式，在 regime 明确指定了 `max_per_industry` 时**不再生效**
  （regime 是确定性状态决策，不得被启发式覆盖）。

## 0.2b 攻/防两套**打分偏好**与**技术条件**（第三轮补做）

> 用户指出：只改阈值不够，「进攻和防守的量化筛子肯定要不同的」——
> 选什么票（打分偏好）与怎么选（技术条件）也必须分两套。

### Stage1 打分权重（`scoring_weights_by_regime`）

| 因子 | 方向 | 全攻 | 谨慎进攻 | 谨慎防守 | 全守 |
|---|---|---|---|---|---|
| `rev_growth` | 越高越好 | 0.30 | 0.25 | — | — |
| `ROE_3yr` | 越高越好 | 0.20 | 0.20 | 0.25 | 0.25 |
| `FCF` | 越高越好（FCF/市值） | 0.15 | 0.15 | 0.20 | 0.20 |
| `dividend_yield` | 越高越好 | 0.10 | 0.15 | 0.25 | 0.30 |
| `PE_percentile` | 越低越好 | 0.15 | 0.15 | 0.15 | 0.15 |
| `PB_percentile` | 越低越好 | 0.10 | — | — | — |
| `low_debt_ratio` | 越低越好 | — | 0.10 | 0.15 | 0.10 |

进攻态**看成长**（营收增速与 ROE 主导，股息与低估退居次要），
防守态**看股息与低负债**。代码里只登记因子与方向（`stage1_quant.FACTOR_DIRECTIONS`），
权重全部写在规约；因子列不可得时该因子不参与、且**不稀释其余权重**。

### Stage2 宏观口径（`stage2_rules_by_regime`）

| 键 | 全攻 | 全守 |
|---|---|---|
| `us10y_tech_multiplier` | 0.95 | 0.80 |
| `us10y_dividend_multiplier` | 1.00 | 1.25 |
| `gpr_excluded_industries` | 3 类（旅游酒店等） | 8 类（含钢铁/有色/煤炭/油气） |
| `gpr_foreign_debt_high` | 0.70 | 0.30 |

利率走高时进攻态只轻微压科技，防守态明显抬红利；地缘风险升高时防守态把强周期一起排掉。

### Stage3 技术条件（`thresholds_by_regime`）

| 键 | 全攻 | 谨慎进攻 | 谨慎防守 | 全守 |
|---|---|---|---|---|
| `require_above_ma`（必须站上均线） | false | false | **true** | **true** |
| `ma_extension_max`（距 MA 上限，超过即追高出局） | 0.60 | 0.50 | 0.40 | 0.35 |
| `require_volume_confirm`（上攻须放量） | **true** | **true** | false | false |

进攻态允许在 MA 附近启动但要求**放量确认**（突破要有量）；
防守态必须**站上均线**且**不追高**。两条规则与「跌破 MA 且放量破位」并存，攻/防互不干扰。

## 0.2c 本轮修掉的两个既有隐性 bug

1. **规约里的 `scoring_weights` 从未生效** —— 规约把它写在 `stage_1_quant_filter.rules` 下，
   而 `stage1_quant.py` 读的是上一级路径 `stage_1_quant_filter.scoring_weights`，
   于是一直在用代码里的硬编码默认值。已修正路径，并把兜底默认值显式化
   （`DEFAULT_SCORING_WEIGHTS`，仅作容错）。
2. **`CANONICAL_COLUMNS` 里 `rev_growth` 重复了一次** —— 用它取列会得到 DataFrame 而非 Series，
   导致 `notna().sum()` 抛「truth value is ambiguous」。已去重，并在 `_factor_scores` 里
   加了 `_column()` 防御（重复列名取第一列）。



## 0.3 合成：包内多数票 + 跨包加权

`analysis/seat_vote.py` 新增 `aggregate_pack` / `aggregate_packs`：

1. **包内**：包内席位按席权重做加权多数票 → 包级方向；包级置信度取包内中位数（不因人数多而虚高）；
2. **跨包**：进攻包 / 防守包 / 共享席三块，投票强度 = 块权重 × 块置信度
   （置信度为 0 的块不投票 —— 铁律）；
3. **分歧保留**：块方向冲突时计算包间分歧度并下调最终置信度，冲突写进 `conflicts`，**不取平均抹平**；
4. **否决**：缠论结构否决（确定性层判定结构不成立 + 缠论席置信度 ≥ 0.6）→ 强制 watch；
   多席强 avoid（≥2 席、置信 > 0.8）→ 强制 watch。

新增契约：`contracts.PackResult`，`RoundStats` 增加 `pack_results` / `pack_divergence`。

## 0.4 防守三席回编

`buffett.md` / `munger.md` / `graham.md` 恢复为**在编防守席**，并升级到与进攻三席同规格：

* 四维问卷打分（fundamental / industry / risk / valuation_tech）+ 证据类别化
  （`[基本面] / [行业] / [风险] / [估值] / [证伪]`）+ 偏见 + 失败模式 + 状态敏感条款；
* 蒸馏档案：`docs/architecture/offensive-seat-distillation.md` §4–§6；
* 升级前的旧版**未删除**，归档在 `docs/archive/seats-retired-20261112/`；
* `config/seats/_retired/` 目录随之撤销（包内副本由 `scripts/build_package.py::sync_config()` 自动移出）。

## 0.5 本轮新增/改动

| 项 | 文件 |
|---|---|
| 攻/防包路由 + 包内/跨包合成 | `src/quant_picker/analysis/delphi.py`、`analysis/seat_vote.py` |
| 包级契约 | `src/quant_picker/contracts/schemas.py`（`PackResult` / `RoundStats.pack_results`） |
| 七席契约 | `config/seats/{chanlun,serenity,leopold,livermore,buffett,munger,graham}.md` |
| 路由与合成参数 | `config/agent_spec.yaml`（`seat_routing` / `synthesis.cross_pack`） |
| 攻/防两套筛子（三张表） | `config/agent_spec.yaml`（`thresholds_by_regime` / `scoring_weights_by_regime` / `stage2_rules_by_regime`） |
| Stage1 因子制打分 | `src/quant_picker/screener/stage1_quant.py`（`FACTOR_DIRECTIONS` + `_factor_scores`） |
| Stage2 宏观口径 / Stage3 技术条件 | `src/quant_picker/screener/stage2_macro.py`、`stage3_technical.py` |
| regime 提前解析 + 建池口径 | `src/quant_picker/pipeline.py`、`src/quant_picker/data/universe.py` |
| 前端（包切换表 + 包级合成面板 + 席位按包分组 + 攻/防筛子两表） | `static/app.js`、`static/regime.js`、`static/index.html`、`static/design-system.css` |
| 后端接口新增两张表 | `src/quant_picker/web/api.py`（`/api/spec`） |
| 测试 | `tests/test_routing.py`、`test_seats_contract.py`、`test_delphi_e2e.py`、`test_regime_screens.py`（新增 14 项） |

## 0.6 验证

* **281 项单测全绿**（4.7s）：新增攻/防包切换、包权重归一化、零权重包不发起 LLM 调用、
  包间分歧记录、攻/防漏斗覆盖、「进攻漏斗宽于防守漏斗」，
  以及攻/防两套**打分权重 / 宏观口径 / 技术条件**各自的差异断言
  （`tests/test_regime_screens.py`，14 项）；
* **真实实跑**（600941，34s）：路由解析为 `offense_defense_packs`，
  参与席位 = 防守三席 + 缠论（进攻包权重 0，未发起调用）；
  MiniMax Token Plan 用量上限（错误码 2056）导致 LLM 全部失败时，
  系统按设计降级：确定性缠论结构照常产出（中枢区间 96.37/92.63、当前价在中枢下方、结构不成立），
  包级结果如实显示「进攻包 0% 不参与 / 防守包 67% 有效 0 / 共享席 33% 有效 0」，
  综合结论显示**「不可判定（无人投票）」**，不伪装成「观察」。
  **该项 LLM 实跑（真实七席投票）需在额度恢复后复验。**
* 浏览器复验（127.0.0.1:8848）：态势条显示「攻/防包权重 进攻 0% / 防守 100% + 共享席 chanlun 50%」；
  路由表四行包权重正确；席位面板按进攻包 / 防守包 / 共享席三组展示，
  各席显示当前状态契约（进攻席全守态上限 30%、防守席全守态上限 100%）；
  「模型透明性」新增「攻/防两套量化筛子」与「攻/防两套 Stage1 打分权重」两张表，数值与规约一致。
* **真实数据双态对跑**（2026-11-12，补全额度 120）：同一份股票池跑两遍漏斗 ——
  * OFFENSIVE：Stage1 29 → Stage2 18 → **Stage3 7 只**（打分因子：营收增速 0.30 / ROE 0.20 / FCF 0.15 / 低估 0.15 / PB 0.10 / 股息 0.10）
  * DEFENSIVE：Stage1 9 → Stage2 6 → **Stage3 1 只**（打分因子：股息 0.30 / ROE 0.25 / FCF 0.20 / 低估 0.15 / 低负债 0.10）
  * **两态名单重合度 0/8** —— 两套筛子确实在选出完全不同的票，不是只改了数字。

---

---

# 第四轮（2026-11-12 下午）· 攻/防量化外部调研

> 目的：在落地「攻/防双包 + 两套筛子」之前，先摸清**别人怎么做**，用外部证据校准我们的设计。
> 完整调研档案：`docs/architecture/regime-research.md`（745 行，20 条业界出处 + 24 条学术文献，
> 全部经 Crossref / OpenAlex 元数据核对，含本机 akshare 1.20.1 数据通道实调表）。
> **本轮只做调研，未改任何代码**（281 项单测仍全绿）。

## 0. 调研结论（一句话版）

> 外部一致表明：**状态切换赚的是「少亏」的钱，不是「多赚」的钱**；
> 我们当前实现的**方法论**（硬阈值多数票 → 四态 → 规则映射）比学术主流
> （模型隐含**状态概率** → 概率加权）弱一档；我们的**第三票选错了**（用了估值，业界用「上涨节奏/市场宽度」）；
> 我们**缺一档**（过热/降温）；我们的三票**同源**（全取自中证800）。

## 1. 定位纠偏（必须写进对外口径）

| 出处 | 数字 | 含义 |
|---|---|---|
| Faber (JWM 2007 / JPM 2018) | 10 月 SMA：收益 8.5% vs 7.7%、波动 7.4% vs 14.7%、**回撤 16.7% vs 51%**、夏普 0.45→0.80 | Faber 原话：「**beating the market 从来不是这个模型的目标**」 |
| Faber 2018 复查 | 「2008–09 大幅跑赢后，**之后 8 年里有 6 年跑输**」 | 牛市里状态切换会持续跑输 |
| BOS 巴菲特线上学院 2026-07 | SPY 26 年：**胜率仅 32%**，+497% vs 买入持有 +756%，但**回撤 −24% vs −55%** | 赢在「跌得少」 |

→ **我们的系统不该承诺「攻/防切换提高选股胜率」，应该承诺「回撤控制」。**

## 2. 与我们设计的差距清单（20 条）

> 本轮三路调研（学术文献 / 业界工程 / A 股实践与数据通道）合并后的完整清单。
> 完整证据见 `docs/architecture/regime-research.md`。

| # | 缺口 | 外部依据 | 严重度 |
|---|---|---|---|
| G1 | 三票同源（ERP/趋势/波动率全取自中证800） | 覃汉 PCA 敏感性分析 [7]；TickerForge 跨资产确认 [5] | 高 |
| G2 | 缺「市场宽度/上涨节奏」维度 | 华西三维之第三维 [6]；大虾皮四维实现 [15]；Zaremba et al. 跨 64 国学术 [16] | 高 |
| G3 | 缺「过热/降温」第五态 | TickerForge EUPHORIA [5] + 大虾皮「谨慎降温」[15]（两个独立来源） | 高 |
| G4 | 攻/防包无市值/风格暴露约束；防守包缺低波/红利/大盘角色 | 上海证券报 2026-11-09 三位受访者 [8]；Frazzini & Pedersen 低 beta [S8]；SSGA 行业周期分析 [I2] | 高 |
| G5 | 滞回 2 日太短（业界周频，学术用滤波概率=软滞回） | 覃汉 [7]、大虾皮 [15]、Ang & Bekaert [S1] | 高 |
| G6 | 规则映射 ≠ 条件统计（华西按 27 情景查历史条件夏普） | 华西 [6] | 中高 |
| G7 | 报告层无归因/集中度上限/压力测试 | 张锦升 [8]；Deflated Sharpe / PBO [I7][I8] | 中高 |
| G8 | 缺情绪 / 收益率曲线 / 经济数据三类可观测量 | Varadi 因子清单 [4] | 中 |
| G9 | 未做执行滞后与换手成本记账 | HMM 实现自述成本未建模（50–200bps/年）[1] | 中 |
| G10 | ERP 用中证800 恰是实证胜率偏弱的一档 | 国信证券 2024-01-22 [14] | 高 |
| G11 | 数据通道可升级（日频股债利差、申万风格指数） | 本机 akshare 实调 [17] | 高 |
| G12 | 回测有**幸存偏差**（成分只有当前+纳入日期） | 实测 [17][18] | 中 |
| **G13** | **硬阈值切换 vs 状态概率加权** | Ang & Bekaert（RFS 2002 / FAJ 2004）[S1] | **高** |
| **G14** | **必须自证增量**：打不过「单一均线/随机游走」基线就该退回简单口径 | Pagan & Sossounov (JAE) [S2]；Welch & Goyal (RFS) [S3] | **高** |
| **G15** | **新增变量准入流程**：样本外 + 扣成本 + 多重检验 + t>3.0 | Harvey et al. (RFS) [S4]；Sullivan et al. (JF) [S5]；Bajgrowicz & Scaillet (JFE) [S6] | **高** |
| **G16** | **攻守因子必须本地化** | Liu/Stambaugh/Yuan (JFE) [S7] | 中高 |
| **G17** | **我们的攻/防打分权重全是引擎自设，没有历史依据** | SSGA 四阶段因子超额矩阵 [I1]；BlackRock [I3] | **高** |
| **G18** | **缺 panic state 判据**：动量在「刚跌 + 高波动」集中崩盘 | Daniel & Moskowitz (NBER 20439) [I5] | 中高 |
| **G19** | **缺「只在状态变化时再平衡」** | 开源实现共性 [I11]–[I14] | 中 |
| **G20** | **我们用的阈值全是【常见做法】而非一手口径**（z-score ±1.0 / MA200 / 20d-60d / 2 日滞回）；机构主流用**历史分位** | J.P. Morgan GTTM [I9]；估值表近 10 年窗口 [I19] | **高** |

## 3. 需要人工拍板的事

| 议题 | A（保守 / 保可解释） | B（贴学术与机构主流） |
|---|---|---|
| 状态→仓位 | 保留四态硬阈值 + 规则映射 | 三票出**概率** → 概率加权包权重（四态仅作展示） |
| 第三票 | 保留 ERP | 换成**市场宽度/上涨节奏**（需自建宽度历史序列） |
| 状态档数 | 四态 | 加**第五态「过热/降温」**（拥挤度 + 偏离度判据） |
| ERP 基准 | 中证800 | 沪深300/上证50（与趋势、波动率**跨基准**） |
| **攻/防打分权重的数值来源** | 保持引擎自设 | **以 SSGA 四阶段因子超额矩阵 [I1] 为先验起点**，再用 A 股数据回归校准 |
| 信号标尺 | z-score ±1.0 | **历史分位**（JPM 口径 [I9]） |

**建议的最小可落地组合（P0，不含回测校准）**：
跨基准 ERP + 周频滞回 + 第五态「过热」+ 概率加权 + **基线对照脚本**（证明我们打得过随机游走）
+ 阈值口径显式标注为引擎自设 + SSGA 矩阵作为权重先验。
详见 `docs/architecture/regime-research.md` §4。

## 4. 明确不建议做的

* **不要把状态做成 27 情景**：HMM 实现明确记录「3 态 BIC 更好但被舍弃——可解释性 + 降换手」[1]；
  华西的 27 情景是**研究框架**不是工程默认值。
* **不要承诺攻/防切换提高胜率**（见 §1）。
* **不要在 regime 判定里用单日数据**（公开材料点名的头号误区 [15]）。
* **不要做「逆向因子择时」**：Asness et al. 标题即结论「逆向因子择时出人意料地困难」[S10]；
  我们应是**顺势调权**（factor momentum [S11]）。

---
