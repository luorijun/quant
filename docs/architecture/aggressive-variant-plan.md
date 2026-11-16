# 方案：进攻型量化模型 + 德尔菲三席位

> 状态：**待评审**（本文只出方案，未改代码）
> 日期：2026-11-11
> 配套：`docs/architecture/seat-personas.md`（三席位原型蒸馏档案）
> 前置：`docs/architecture/platform-blueprint.md`（平台蓝图）、`config/agent_spec.yaml`（唯一真相源）

---

## 0. 一句话

在现有防守型内核上加一个**进攻型变体**：三个席位 —— **Leopard（芒格）/ Serenity（巴菲特）/
杰西·利弗莫尔（段永平）** —— 取代现在的 10 个等权匿名投票 agent；
量化筛子按「**质量设门槛、估值放闸门、技术面换打法、宏观少插手**」重调。

---

## 1. 三个席位怎么进内核

### 1.1 现有德尔菲 vs 席位制

| | 现在 | 改成席位制 |
|---|---|---|
| 投票层 | 10 个 agent，**风格标签**（巴菲特式/芒格式/格雷厄姆/成长派/怀疑者/风控/量化/行业/宏观/主席），等权 | 3 个席位，**人 + 权重 + 可否决** |
| 研究层 | 15 个 R 角色 | **保留不动**，作为三席的共同证据底座 |
| 区间 | 10 票中位数 | 三席加权中位数（1.0 / 1.2 / 1.1） |
| 结论 | 信心加权多数决 | 三席票决，2:1 时按席位权重 |
| 共识度 | 10 票中枢离散度 | 三席离散度（样本少，门槛 0.75→0.70） |
| 否决 | 无 | **Serenity 独占**（硬证据 + conf≥0.6，只降级不剔除） |
| 冲突 | 被中位数抹平 | 写进 `seat_conflicts`，前端可见 |
| 每轮 LLM 调用 | 25（15+10） | **18（15+3）**，更快更省 |

### 1.2 规约里声明席位（`config/agent_spec.yaml`）

```yaml
seats:
  - id: leopard
    name: Leopard
    persona: 查理·芒格
    focus: [R01, R07, R14]      # 估值纪律 / 行业周期 / 下行与尾部风险
    weight: 1.0
    veto: false
    prompt_file: config/seats/leopard.md   # 人格提示词独立成文件，便于单测与热更
  - id: serenity
    name: Serenity
    persona: 沃伦·巴菲特
    focus: [R02, R03, R04, R06, R11]      # 资产负债表 / 盈利质量 / 现金流 / 护城河 / 管理层
    weight: 1.2
    veto: true
    prompt_file: config/seats/serenity.md
  - id: livermore
    name: 杰西·利弗莫尔
    persona: 段永平
    focus: [R08, R13, R14]      # 成长可见度 / 技术与资金面 / 下行与尾部风险
    weight: 1.1
    veto: false
    prompt_file: config/seats/livermore.md
```

> 提示词内容直接用 `seat-personas.md` 里蒸馏好的骨架，落成三个 `.md` 文件。
> GitHub 参考实现（`Trading-using-AI-Personas` 的 `Personas/reset.py` + `templates.py`）
> 说明「人格提示词独立成文件」是对的工程结构。

### 1.3 代码改动点

| 文件 | 改动 |
|---|---|
| `schemas.py` | 新增 `SeatOutput`（含 `seat_id/persona/veto/veto_reason/extra`）；`DelphiResult` 加 `seats` / `seat_conflicts` / `variant` |
| `analysis/delphi.py` | 新增 `_seat_one()` / `_aggregate_seats()`；`run()` 按 `spec.seats` 是否存在分流：防守型走原 10 票路径**一行不改**，进攻型走席位路径 |
| `config.py` | 新增 `spec_variant(spec, name)`：深度合并 `variants.<name>`（`extends` 链式继承，基线 = 现有顶层） |
| `pipeline.py` | `__init__` 接受 `variant`；`self.spec = spec_variant(...)` |
| `web/api.py` / `runner.py` / `cli.py` | `variant` 参数贯穿（`--variant aggressive` / `POST /api/run {"variant":"aggressive"}`） |
| `web/static/app.js` | 运行台加「模型档位」下拉；抽屉加三席位卡；结果表加「席位共识」列 |

---

## 2. 进攻型筛子怎么调（核心）

### 2.1 先定原则：谁放宽、谁不放松

从三席位蒸馏出的结论，直接决定筛子怎么改：

- **Leopard（芒格）= 排雷，不是放松风险** → 负债率/商誉/停牌等**硬排除不放宽**，
  反而要**补一条 ROE 硬门槛**（否则「便宜的垃圾股」会涌进来）。
- **Serenity（巴菲特）= 质量是门槛，不是加分项** → 进攻型要的是「**有质量的高增长**」，
  质量从「打分项」升格为「准入门槛」。
- **杰西·利弗莫尔（段永平）= 敢重仓 + 顺势加码** → 估值闸门放松、
  技术面从「剔除破位」改成「**奖励趋势与量能确认**」、组合集中度提高。
- **宏观** → 芒格「宏观是必须忍受的，微观才是可以有所作为的」→ 进攻型**不做宏观调权/剔除**。

### 2.2 Stage 1 量化粗筛

| 项 | 防守型 | 进攻型 | 依据 |
|---|---|---|---|
| PE 硬闸 | 正 PE 中位数 × **0.8** | × **1.15** | 好公司可以贵一点；安全边际在质量股上更贵 |
| 负债率 >60% | 剔除 | **剔除（不放宽）** | 芒格「避免大错」 |
| 商誉/净资产 >30% | 剔除 | **剔除（不放宽）** | 同上 |
| **ROE 门槛（新增）** | 无（缺数据按 0 分） | 3年 ROE < **8%** 直接剔除 | 巴菲特 ROE>15% / 段永平「生意质量」 |
| 打分权重 | 股息 .3 / ROE .3 / FCF .2 / PE分位 .2 | **ROE .30 / rev_growth .30 / FCF .20 / PE分位 .20**（红利权重归零） | 进攻型不看分红看成长；高股息常是价值陷阱 |
| Stage1 输出 | 200 | **400** | 放宽后候选池要更大 |

### 2.3 Stage 2 宏观过滤

| 项 | 防守型 | 进攻型 | 依据 |
|---|---|---|---|
| US10Y > 5% 调权 | 生效 | **不生效** | 芒格：宏观是必须忍受的 |
| GPR > 60 分位排除行业 | 生效 | **不排除**，改为对「高外债 / 无差异化行业」降权 | 段永平：市场暴跌时是买方 |
| 申万一级行业限额 | 1 只 | **2 只** | 集中但不能死磕一个行业 |
| Stage2 输出 | 50 | **80** | |

### 2.4 Stage 3 技术择时（利弗莫尔席的主场）

| 项 | 防守型 | 进攻型 | 依据 |
|---|---|---|---|
| 跌破 MA200 且放量 | 剔除（放量 >2.0x） | 放宽到 **>2.5x** 才剔除 | 趋势票的正常回撤不该被砍 |
| GARCH 波动率 >5% | 剔除 | **>8%** 才剔除 | 进攻型要能承受波动，但仍设上限 |
| 主力 5 日净流出 >5% | 剔除 | **>8%** 才剔除 | 同上 |
| **趋势确认（新增加分）** | — | `momentum(60)>0` 且 `adx>20` 且 `ema_slope>0` → 加权 | 利弗莫尔「只做正确的一面」 |
| **量能确认（新增加分）** | — | `obv` 斜率 >0 或 `mfi>50` → 加权 | 「突破要有量的确认」 |
| **逆向超跌（新增加分）** | — | `mean_reversion_zscore < -1.5` **且**质量门槛已过 → 加权 | 芒格/段永平「别人恐惧时贪婪」 |
| **追高惩罚（新增）** | — | `roc(12)` 过高 或 距 60 日高点 <3% → 扣分 | 芒格四大毒药之一：不追高 |

> **关键约束**：技术面只能放在 **Stage3**，不能放 Stage1。
> Stage1 要对全市场 5000 只算动量 → 需要 5000 套日线，请求量爆炸；
> Stage3 现在只对 Stage2 的 28 只取日线，**加因子不增加请求量**。

### 2.5 Stage 4 德尔菲三席位

见 §1。区间/结论/共识/否决/冲突全部按席位制重算。

### 2.6 组合配置

| 项 | 防守型 | 进攻型 | 依据 |
|---|---|---|---|
| 权重 | 风险平价 ∝ 1/波动 | 风险平价 **× 进攻分**（趋势+动量+量能） | 利弗莫尔：顺势加码 |
| 单票上限 | 20% | **30%** | 敢重仓 |
| 杠杆 | 无 | **仍然无** | 芒格四大毒药：借钱炒股 |
| 现金缓冲 | — | **保留 ≥10%** | 芒格冗余设计（200% 安全余量） |

### 2.7 进攻型硬禁令（写进规约，与铁律同级）

来自三席位蒸馏，直接可执行：

1. **不加杠杆**（芒格毒药 / 利弗莫尔「债务是心理负担」）
2. **不追高**（`roc(12)` 过高 / 逼近 60 日高点 → 扣分）
3. **不信内线**（本就没有此通道，天然满足；写进规约防止后加）
4. **不过度交易**（`turnover_proxy` 极高 → 扣分）
5. **宏观校准不得改方向**（铁律 3 不变）

---

## 3. 技术可行性（已实测）

### 3.1 基本面因子：零新增请求

`app/research.py` **已经实现**了「本项目 metrics → 因子引擎字段」的适配：

| 因子引擎字段 | 本项目来源 |
|---|---|
| `market_cap` | `total_mv` |
| `net_income` | `net_profit`（阶段输入通道已取） |
| `revenue_growth` | `rev_growth` |
| `free_cash_flow` | `fcf`（每股×股本） |
| `shareholder_equity` | `market_cap / pb` |
| `total_debt` | `debt_ratio/(1-debt_ratio) × shareholder_equity` |
| `close` | `price` |

→ `build_factor_panel()` 出横截面面板，`compute_factor_values()` 直接得
`return_on_equity` / `book_to_price` / `earnings_yield` / `free_cash_flow_yield` /
`debt_to_equity` / `revenue_growth`。**AQR《Buffett's Alpha》那套「便宜+安全+高质量」三指征
直接可用**，正好是 Serenity 席位的量化底座。

### 3.2 技术因子：实测可算，不增加请求

已用真实日线验证（`_probe_factor_on_history.py`）：把 `registry.get_history(code)` 的
DataFrame 直接喂 `vendor.compute_factor`，**15 个因子全部算出真实值**：

```
601899 紫金矿业：momentum -0.150 / adx 32.6 / ema_slope -0.0058 / volume_zscore -0.85
600938 中国海油：efficiency_ratio 0.547 / mean_reversion_zscore -1.75 / atr_pct 0.037
600941 中国移动：momentum +0.064 / mfi 64.8 / obv +0.078
```

顺带实测到：**东财 push2 被限流时，akshare 源失败会自动回落到 Baostock**（新排序生效），
数据不丢。

### 3.3 可用因子清单（qd_factors 共 63 个）

| 类别 | 数量 | 进攻型用途 |
|---|---|---|
| trend | 17 | 趋势确认、突破（supertrend/adx/efficiency_ratio/ema_slope/sma_distance/choppiness） |
| momentum | 13 | 动量与追高判定（momentum/roc/awesome_oscillator/kdj/mfi…） |
| risk | 9 | 止损宽度与暴雷（atr_pct/realized_volatility/max_drawdown/downside_volatility） |
| volume | 6 | 量能确认（obv/cmf/force_index/vwap/mfi/ad_line） |
| liquidity | 4 | 能不能建仓（amihud_illiquidity/turnover_proxy/volume_ratio/volume_zscore） |
| valuation | 2 | book_to_price / earnings_yield（Serenity 席） |
| quality | 2 | return_on_equity / debt_to_equity（Serenity 席） |
| growth | 1 | revenue_growth（进攻型核心） |
| cashflow | 1 | free_cash_flow_yield（Serenity 席） |
| reversal | 1 | mean_reversion_zscore（Leopard 席逆向） |
| size | 1 | market_cap |

### 3.4 缺口（如实说明）

| 缺口 | 影响 | 处置 |
|---|---|---|
| 毛利率/净利率序列未取 | Serenity 席的「护城河」只能靠 ROE + FCF 近似 | 财务摘要里有这两个指标，可加进 stage_inputs（一行请求，不额外开销） |
| 员工人数只有年报/半年报 | 人员增速是年度频率 | 已在 `data/staff.py` 实现并接为公开实测源 |
| 全市场动量 | Stage1 用不了技术面 | 技术面只放 Stage3（见 §2.4） |
| 内在价值（DCF） | 安全边际只能代理成 PE/PB/FCF 收益率 | 暂用 AQR 三指征近似；如要真 DCF 需另加通道 |

---

## 4. 实施分期

| 期 | 内容 | 估时 |
|---|---|---|
| **P0** | 规约加 `variants` + `seats`；`spec_variant()` 合并器 + 单测；schemas 加 `SeatOutput` | 1 天 |
| **P1** | 三个席位提示词落成 `config/seats/*.md`；`delphi.py` 加 `_seat_one()` / `_aggregate_seats()`；单测（一致性/否决/冲突/共识度） | 1.5 天 |
| **P2** | 变体贯通（pipeline/runner/api/cli）；Stage1 支持 ROE 门槛 + rev_growth 打分；Stage3 接技术因子（用 vendor，零新增请求） | 1.5 天 |
| **P3** | 前端：档位下拉 + 三席位卡 + 结果表列；组合层进攻分与单票上限；文档 + evidence | 2 天 |

合计约 **6 天**（不含实跑验证）。P0+P2 完成后即可用
`quant-picker screen --variant aggressive` 出结果，前端可后置。

---

## 5. 风险与待你拍板

| # | 问题 | 建议 |
|---|---|---|
| 1 | **否决权滥用** —— Serenity 动不动否决，进攻型就没进攻性 | 否决需「硬证据 + conf≥0.6」双条件；**只降级不剔除**；每次否决写进报告供审计 |
| 2 | **三席样本少**，共识度噪声大 | 共识度同时看三席离散度 **和** 席位平均信心；门槛降到 0.70；15 个研究 agent 保留作共同底座 |
| 3 | **PE 闸门放到 1.15 是否太松** | 配 ROE 门槛一起上：1.15 + ROE≥8% 才敢放开，否则就是价值陷阱 |
| 4 | **进攻型与防守型共享缓存** | 缓存是「数据」不是「结论」，共用没问题；但 `last_run.json` 要按 variant 分文件，否则看板会串味 |
| 5 | **与 Stage4 用户策略的关系** | Stage4 = 策略把关（代码执行），席位 = 德尔菲决策（LLM 判断），两者可叠加但 UI 分开 |
| 6 | 宏观不调权是否会放大风险 | 进攻型仍保留 GARCH/流动性硬闸；且组合层保留 10% 现金缓冲 |

### 需要你确认的 5 件事

1. **PE 闸门**：×1.15 硬闸，还是取消 PE 硬排除只做排序（更激进，但要靠 ROE 门槛兜底）？
2. **ROE 硬门槛**：3 年 ROE < 8% 剔除，阈值取多少？
3. **否决权**：只给 Serenity，还是三席都能否决但门槛不同？
4. **Stage2 宏观**：进攻型完全不管宏观（芒格式），还是保留 GPR 排除但阈值提高？
5. **技术面位置**：确认只放 Stage3（不增加行情请求量），还是愿意为全市场动量付出请求代价？
