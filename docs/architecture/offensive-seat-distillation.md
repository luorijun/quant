# 进攻包三席 · 有出处蒸馏档案

> 对应改造方案 F7–F9（`config/seats/leopold.md` / `serenity.md` / `livermore.md`），
> 以及 2026-11-12 新增的缠论席（`config/seats/chanlun.md`，
> 蒸馏档案见 [`chanlun-distillation.md`](./chanlun-distillation.md)）。
> **编写原则**：每条结论都能追到公开可查的出处；自述、未交叉验证、二手聚合站的内容一律显式降级标注。
> 蒸馏日期：2026-11-11（缠论席：2026-11-12）。

---

## 0. 摘要：席位名册与分工

**攻/防双包按行情切换**（2026-11-12 用户最终口径）：

| 包 | 席位 | 内容 | 蒸馏档案 |
|---|---|---|---|
| **进攻包 offensive** | leopold | 莱奥波德（Leopold Aschenbrenner）：AI 物理瓶颈 + 去杠杆纪律 | 本文 §1 |
| | serenity | 供应链瓶颈侦探（SEC 7 因子） | 本文 §2 |
| | livermore | 利弗莫尔：趋势关键点突破 | 本文 §3 |
| **防守包 defensive** | buffett | 巴菲特式质量价值（护城河 / ROE 质量 / 安全边际） | 本文 §4 |
| | munger | 芒格式逆向多模型（跨模型 + 误判学 + 反向估值） | 本文 §5 |
| | graham | 格雷厄姆深度价值（NCAV / 盈利稳定 / 资产负债表安全） | 本文 §6 |
| **共享席 shared** | chanlun | **缠论**：中枢结构否决 + 背驰反向确认（选股核心，两包都在场，持一票否决权） | [chanlun-distillation.md](./chanlun-distillation.md) |

切换规则（`config/agent_spec.yaml::seat_routing`）：

| regime | 进攻包 | 防守包 | 共享席 | 谁投票 |
|---|---|---|---|---|
| OFFENSIVE 全攻 | 1.0 | 0.0 | 0.5 | 进攻三席 + 缠论 |
| CAUTIOUS_OFFENSIVE 谨慎进攻 | 0.7 | 0.3 | 0.5 | 全部七席 |
| CAUTIOUS_DEFENSIVE 谨慎防守 | 0.3 | 0.7 | 0.5 | 全部七席 |
| DEFENSIVE 全守 | 0.0 | 1.0 | 0.5 | 防守三席 + 缠论 |

* **包权重 = 0 的包不参与投票，也不发起任何 LLM 调用**；
* 包内各席均权（席权重 = 包权重 / 包内席数），共享席权重独立；
* 各席的方向白名单与置信上限写在各自 md 的 `regime_constraints` 里——
  包权重越高，能给的置信上限越高（防守包在防守态上限 1.0，在进攻态只能 watch/avoid）；
* 防守三席的 md 在 2026-11-12 升级到与进攻三席同规格（问卷四维 + 证据类别 + 失败模式）；
  升级前的旧版留在 `docs/archive/seats-retired-20261112/`（未删除）。

---

## 1. leopold —— Leopold Aschenbrenner

### 1.1 身份与履历（有出处）

| 项 | 内容 | 出处 |
|---|---|---|
| 生年 | 2001 年生于德国柏林 | https://baike.baidu.com/item/莱奥波德·阿申布伦纳/68815262 |
| 教育 | 15 岁入哥伦比亚大学，2021 年 19 岁以全校第一（valedictorian）毕业 | https://www.columbia.edu/news/columbia-college-announces-2021-valedictorian-and-salutatorian |
| 早期研究 | 17 岁获 Tyler Cowen Emergent Ventures 资助；与 Philip Trammell 合著 GPI 工作论文 | https://www.globalprioritiesinstitute.org/wp-content/uploads/Leopold-Aschenbrenner-and-Philip-Trammell-Existential-Risk-and-Growth-2.pdf |
| FTX Future Fund | 2022-02 入职，2022-11 崩盘前辞职 | https://ftxfuturefund.org/about/ |
| OpenAI | 2023 加入 Superalignment，2023-12-14 联署 arXiv:2312.09390，2024-04 被解雇 | https://arxiv.org/abs/2312.09390 |
| 解雇原因 | 双方说法对立且无法独立核实（OpenAI 称信息泄露；本人称是安全备忘录） | https://www.transformernews.ai/p/openai-employee-says-he-was-fired |

### 1.2 《Situational Awareness》的可蒸馏方法论

原文：https://situational-awareness.ai/ ｜PDF：https://situational-awareness.ai/wp-content/uploads/2024/06/situationalawareness.pdf

**实际目录（勿用二手章节名）**：I. From GPT-4 to AGI: Counting the OOMs → II. From AGI to Superintelligence → IIIa. Racing to the Trillion-Dollar Cluster → IIIb. Lock Down the Labs → IIIc. Superalignment → IIId. The Free World Must Prevail → IV. The Project → V. Parting Thoughts。

**方法骨架**（席位第 1–4 步即由此而来）：

1. **数数量级（OOM）**：物理算力（~0.5 OOM/年）、算法效率（~0.5 OOM/年）与「去枷锁」（阶跃）三条流；
2. **找约束**：不问「AI 值不值得买」，问「这一轮扩张**物理上最缺的东西**是什么」——电力、晶圆、存储、机柜功率；
3. **数量级换算**：算力 → 卡数 → 成本 → 电量 → 占美国发电量比（IIIa 脚注给出 TSMC 约 40 万片/月、约 35 张 H100/片、气电 capex <$1000/kW 等一手数字）；
4. **只买卖铲子层**：电力、存储、光互连、冷却、变电、IDC；放弃模型层。

> **限定**：原文 IIIa **未出现 CoWoS 具体产能数字**，不可代拟；原文页脚自述使用 "SF gossip"。

### 1.3 2026-07 爆仓复盘（席位失败模式的核心证据）

| 日期 | 事件 | 数字 | 出处 |
|---|---|---|---|
| 2024-09 | 创立 Situational Awareness LP | 初始募资 ~$225M | https://www.itiger.com/news/2656393690（二手转述） |
| 2025-10-08 | 基金规模 | ~$1.5B | https://fortune.com/2025/10/08/leopold-aschenbrenner-openai-ftx-1-5-billion-hedge-fund-situational-awareness/ |
| 2026-03-31 | Q1 13F | $13.67B / 42 条目；约 62% 为**看跌期权**（空头不在 13F 内披露） | https://m.cnstock.com/commonDetail/717273 |
| 2026 上半年 | 净回报 | **+439%**（自述，无第三方审计） | 同上；WSJ 转述 https://www.tradingview.com/news/DJN_DN20260825004562:0 |
| 2026-07-01 | 峰值规模 | **$45B**（另有「掌控约 $100B 资产」含借款口径） | https://www.itiger.com/news/2656393690 |
| 2026-07-29/30 | 主经纪商追保 → $16B 公开股票组合折价售予 Citadel；单月净值 **−67%** | 杠杆约 4 倍 | https://www.tradingview.com/news/DJN_DN20260825004562:0；https://m.hkej.com/landing/mobarticle2/id/4470303 |
| 2026-07-30 | 投资者信：承担全部责任，类比「银行挤兑」，承诺**永不再借钱加杠杆** | 全年仍约 +80% | https://www.sina.cn/news/detail/5327105527384284.html |
| 2026-07-31 | 清仓次日其原持仓集体暴涨 20%+ | 闪迪 +26%、CoreWeave +21.5%、Bloom +26.5% | https://news.10jqka.com.cn/20260804/c678655265.shtml |
| 2026-08-25 | WSJ：SEC 已向为其融资的银行索取信息（**无正式指控**） | — | https://www.tradingview.com/news/DJN_DN20260825004562:0 |
| 2026-09-11 | CNBC：重新在期权市场活跃 | — | https://247wallst.com/investing/2026/09/17/hes-back-hes-bigger-than-ever-24-year-old-who-blew-up-45-billion-hedge-fund-is-back-with-options-bet-on-ai-stocks/ |

**损失口径差异（席位只写区间，不取单点）**：$35B（CNBC/FT/凤凰）与 $20B（多数中文源）相差近一倍，未获权威裁定；「$1.6B」在任何来源都查不到（疑为 $16B 交易额或 $1.5B 早期规模之误传）；「1000 亿人民币」是 **Jane Street** 的亏损，不是他的。

**六条硬教训（已写进席位失败模式）**：
1. 杠杆是破产触发器，不是收益放大器；
2. 空头腿不是对冲，是第二腿风险；
3. 流动性分级是独立持仓约束；
4. 持仓公开 + 杠杆公开 = 可被定向猎杀；
5. 交易结构（TRS/场外）本身即风险；
6. **判断对 ≠ 交易对**：先问「能否活到论点兑现」。

### 1.4 落到席位契约的硬约束

单一细分环节合计权重 ≤ 25%、单票 ≤ 10%、**禁止杠杆**；每个仓位必须写**无条件减仓阈值**（他缺这一步所以爆仓）；引用他本人的观点**不算证据**（作者即持仓者）；拥挤度铁律（60 日涨幅 > 100% 或换手分位 > 95% → 降权）直接来自这次爆仓。

---

## 2. serenity —— 匿名 X 交易员 @aleabitoreddit

### 2.1 身份（可锁定到单一账号）

X handle `@aleabitoreddit`，显示名 Serenity；前身 Reddit `u/AleaBito`，2022 年初因 AXTI 帖在 r/wallstreetbets 被封禁；2025-07 转战 X。彭博/路透/FT 在 2026-02 的 RPI 事件中直接点名该 handle。

### 2.2 收益数字的证据等级

| 数字 | 等级 | 备注 |
|---|---|---|
| 2026 YTD +4,502.45%（截至 2026-05-26） | **自述，无对账单** | 距其最大持仓 AXTI 历史最高收盘（2026-05-22 $140.83）仅 4 个交易日 → 是持仓市值的函数，不是能力证明 |
| 2026-11-07 自述 YTD 降至 +594.4% | 自述 | trackserenity.com 镜像 |
| 第三方 Alphatica 测算高点回撤 **−84.9%** | 第三方推算，非审计 | 智通财经 2026-11-09 |
| 两年约 225x | 自述（三处转述实为单一来源） | — |
| 「25 只公开票全部盈利」 | **已被反例证伪** | UPWK −35%、HIMS −45%、CRCL −45%、BKKT −80%（金色财经） |

### 2.3 AXTI 案例的时间线校正（方案把两个时点拼在了一起）

| 时间 | 事实 |
|---|---|
| 2022 全年 | $2.40 → $8.77 → $4.38；年度 −51.6%；年末市值 **$0.19B** |
| 2025-11~12 | **$10.70 → $16.35** ← 方案所说「$12」的真实落点 |
| 2026-04 | $79（方案所说「$70+」的真实落点） |
| 2026-05-22 | 历史最高收盘 **$140.83** |
| 2026-11-11 | $45.50，市值 $2.98B（较峰值 −67.7%） |

> 「AXTI 占全球产能 25–35%」**无法证实**；可溯源口径是 Serenity 自述「两家占 60–70%+」与 IntelliEPI 董事长高永中「AXT+住友约 80%」。「几乎无机构覆盖」也**不完全成立**：Needham 曾给 AXTI BUY、目标价 $6。

### 2.4 唯一无条件可采信的东西：SEC 文件里的「瓶颈 7 因子」

Defiance 于 2026-11-06 提交 Form 485APOS（accession 0000894189-26-030213），文件里把 bottleneck 写成**法定定义**：

> "AI-related demand, limited qualified supply, technological transitions, manufacturing complexity, **capacity constraints**, **customer qualification** and/or changes in procurement behavior could produce a **material inflection** in a company's earnings power"

这 7 因子就是本席位的打分骨架（方法第 3 步 a–g 逐项对应，缺任一证据即该维度记 0 并标 missing）。

### 2.5 可核实的瓶颈事实（席位文档的硬证据来源）

| # | 事实 | 出处 | 等级 |
|---|---|---|---|
| F1 | SEC 已把「AI 瓶颈」写成法定定义（见上） | https://www.sec.gov/Archives/edgar/data/1540305/000089418926030213/ | T1 |
| F2 | 中国 2025-02-04 起对**铟/磷化铟 3C004.a** 出口管制 | https://www.mofcom.gov.cn/cms_files/filemanager/policySummary/ | T1 |
| F3 | IntelliEPI 2026-05-07 法说会：「**磷化铟基板供應不足為主要瓶頸**」 | https://financialfilings.com/filings/iet-ky/investor-presentation/2026/ | T1 |
| F4 | 全球 InP 基板需求 250–300 万片/年 vs 三大厂供给 60–70 万片/年（缺口 >70%）；6 吋片约 $5,000（较 2025 初 +250%） | https://thebuildout.ai/intel/ababf159-1a20-4a44-9501-0f9bdcb1f6b2 | T3 |
| F5 | TSMC CoWoS 月产能 12–14 万片，缺口约 20%，考虑涨价最高 20%，设备交期 3–6 → 6–8 个月 | https://www.trendforce.com/news/2026/06/15/ | T3 |
| F6 | HBM 三家寡头（SK hynix 50% / 三星 33% / 美光 18%）；2027 全年 DRAM+HBM 产能已分配完毕 | https://counterpointresearch.com/ko/insights/global-hbm-market-share-q2-2026 | T3 |
| F7 | 大容量电力变压器交期最长约 4 年 | https://kurums.com/data-center-power-grid-bottleneck | T3/T4 |
| F8 | 美国出口管制四部曲（2022-10 / 2023-10 / 2024-12 HBM / 2025-01 AI 扩散框架）= 法律意义上的卡脖子 | https://www.federalregister.gov/documents/2025/01/15/2025-00636/ | T1 |
| F9 | AXT Q2'26：营收 $47.6M（+164% YoY）、GAAP 毛利 44.9%、"最高季度 InP 收入"、前瞻性声明含 **export permits** 风险 | https://www.sec.gov/Archives/edgar/data/1051627/000143774926025061/ex_974537.htm | T1 |

### 2.6 反身性约束（写进席位契约）

净收益与当前持仓**口径错配**（+594% 是 2026-01-01 起算；跟单者买的是 6 月披露基准日之后的持仓，SIVE −81.9%、AAOI −71.7%）；只公开买入理由、从不公开卖出时点；帖子本身成为价格冲击源。故席位只输出「瓶颈环节 + 候选公司 + 证据链」，目标价只能给区间，禁止「必涨/翻倍」。

---

## 3. livermore —— Jesse Livermore

### 3.1 来源纪律（本次核查最重要的产出）

| 流行说法 | 核查结论 |
|---|---|
| 「关键点 / pivotal point」出自《回忆录》 | ❌ **1923 原书全文检索零命中**；出自他亲笔 **1940《How to Trade in Stocks》第 5 章** |
| 「the trend is your friend」 | ❌ 非原句，由 Marty Zweig 推广；后半句「直到它结束」是后世俗语增补 |
| 「cut your losses, let your profits run」 | ❌ 零命中；原书对应表述是 Ch.12「Always sell what shows you a loss and keep what shows you a profit」 |
| 「the market is a sham」 | ❌ 零命中；原书说市场是**商业**不是骗局 |
| 「Wall Street has never changed」 | ⚠️ 原句实为 Ch.1「there is **nothing new** in Wall Street … speculation is **as old as the hills**」 |

一手全文：https://archive.org/download/reminiscencesofs0000edwi/reminiscencesofs0000edwi_djvu.txt
交叉校验：https://archive.org/download/reminiscences-of-a-stock-operator_effrtlss/Reminiscences%20Of%20A%20Stock%20Operator_djvu.txt

### 3.2 可机械化规则（逐条带章号）

| 规则 | 原文锚 | 落地口径 |
|---|---|---|
| 禁止摊平亏损 | Ch.12「there are few greater than trying to average a losing game…」 | 硬编码、不可配置 |
| 首仓盈利前不加仓 | Ch.7「don't make a second unless the first shows you a profit」 | `add_allowed = pos_pnl > 0` |
| 坐功（不设固定止盈） | Ch.5「It never was my thinking that made the big money for me. It was always my sitting.」 | 达 1R 后改跟踪止损，不给固定目标价 |
| 最小阻力线 | Ch.10（全书 25 次，Ch.10 占 15 次） | 趋势过滤器：`close > MA20 > MA60` 且 MA20 斜率 > 0 |
| 消息源白名单 | Ch.16；Ch.24「the truth cannot be told by the few who know」 | 只接受公告/定期报告/行情原始数据 |
| 大盘方向硬否决 | Ch.20 | 大盘向下时屏蔽多头信号 |
| 不交易也是仓位 | Ch.6 | 状态不明 ⇒ 目标仓位 0 |

### 3.3 不可机械化的部分

读盘直觉（Ch.1「the tape is your telescope… seven out of ten」、Ch.17 直觉章）、操纵判定（Ch.19–21）、「正确的那一面」（Ch.2）、突破后的「正常反应」确认、警示讯号识别 —— 只能由 LLM 判断，且必须写明失效条件。

### 3.4 「Livermore Method 四步法」的归属争议

「关键点」概念归属利弗莫尔（1940 第 5 章）✅；四步表述是现代归纳重排 ⚠️ 二手；**「由 Robert Evans 撰写」❌ 全库精确短语检索 numFound = 0，无任何可核来源 → 不写入席位**；O'Neil 的 CAN SLIM「pivot point」是**从**利弗莫尔「pivotal point」**改编而来**（方向不能反）。

> 原书**从未**给出胜率、盈亏比、均线周期、成交量倍数、止损百分比 → 席位里任何数字阈值都标 `origin: engine`。

---

## 4. buffett —— 巴菲特式质量价值（防守包）

> **性质说明**：本席位蒸馏的是**「质量价值 / 护城河投资法」这一套公开方法**，
> 不是对某个在世者言论的转述，也不引用任何自述业绩或持仓清单。
> 可核对的硬证据全部来自**财报与公告**（ROE、经营现金流、负债率、商誉、分红记录）。

### 4.1 可机械化的规则

| 规则 | 落到席位契约的位置 | 出处性质 |
|---|---|---|
| 只买能讲清商业模式的生意 | `[基本面]` a–e（ROE 序列 / 现金含量 / FCF / 盈利可持续 / 资本回报） | 方法论共识 |
| 竞争优势要有证据，不能靠形容词 | `[行业]` a–c（需求可逆性 / 进入门槛 / 定价权，毛利率与同行对比） | 方法论共识 |
| 财务稳健是底线 | `[风险]` a–d（负债率 / 利息保障 / 商誉占比 / 应收存货周转 / 治理红旗） | 方法论共识 |
| 价格决定回报，不买贵 | `[估值]` a–d（现金流或分红锚定 / 折溢价 / 隐含增速 / 安全边际） | 方法论共识 |

### 4.2 写成硬约束的失败模式

1. **护城河幻觉** —— 把周期性高毛利当护城河 → evidence 必须给**至少 3 年**的毛利率/ROE 连续序列；
2. **价值陷阱** —— 低 PE 但盈利在崩塌 → invalidation 必须写「盈利连续 N 期下滑 / 现金流转负」；
3. **财务造假 / 激进会计** —— 经营现金流与净利润持续背离 → 背离无解释则只能 avoid；
4. **用「长期持有」当不卖的理由** —— 证伪条件触发必须离场，不允许用持有期限豁免。

### 4.3 与进攻席的分工

防守三席负责「**买得便宜、拿得住**」，进攻三席负责「**买得对、买得早**」；
两包在谨慎态同时参与、由包权重决定谁说话更响，**不互相替代**。

---

## 5. munger —— 芒格式逆向多模型（防守包）

> **性质说明**：本席位蒸馏的是**「跨学科思维模型 + 逆向思考 + 人类误判学」这一套公开方法**。
> 不模仿人物、不引用自述业绩。

### 5.1 可机械化的规则

1. `[基本面]` —— 至少三个不同学科模型（经济学 / 会计学 / 心理学）各给一句**可证伪**结论；
   三模型不一致时不得给 long，必须写明不一致在哪；
2. `[行业]` —— 激励结构与博弈（上下游议价、谁在补贴谁、同业资本开支会不会吃掉超额利润）；
3. `[风险]` —— 人类误判倾向清单：锚定、可得性、过度自信与幸存者偏差、损失厌恶与等回本、治理与激励；
4. `[估值]` —— **反向估值**：倒过来问「要让这笔投资不亏需要发生什么」，并列三条「我可能错在哪」。

### 5.2 写成硬约束的失败模式

1. **把逆向当目的本身**（「因为别人看好所以我看空」）→ invalidation 必须覆盖三条错误路径；
2. **多模型变成什么都不结论** → 每个模型必须落到一句可证伪的结论，不许套话；
3. **心理偏差清单没有落到数字** → 每个误判倾向必须配一个可核对的事实或公告；
4. **忽略「好公司但坏价格」** → 估值维度不因基本面得分高而虚高。

---

## 6. graham —— 格雷厄姆深度价值（防守包）

> **性质说明**：本席位蒸馏的是**「深度价值 + 安全边际 + 定量防御」这一套公开方法**。

### 6.1 可机械化的规则

| 维度 | 硬要求 |
|---|---|
| `[基本面]` | 近 5 年 EPS 序列与正盈利年数、盈利波动、连续分红记录、OCF 长期覆盖净利与分红 |
| `[行业]` | 需求波动性、是否强周期（钢铁/有色/航运/养殖）、监管与政策稳定性 |
| `[风险]` | 流动比率/速动比率/资产负债率、有息负债 ÷ OCF、利息保障、商誉与无形资产占比、应收存货异常、表外担保与频繁融资 |
| `[估值]` | **净流动资产（NCAV）与每股 NCAV 的折溢价**、PE 绝对值与历史区间、股息率与分红覆盖、重置成本/账面价值（不可得就写「不可得」） |

### 6.2 写成硬约束的失败模式

1. **价值陷阱**（资产在缩水，便宜只是账面幻觉）→ invalidation 写「盈利连续 N 期为负 / 净资产缩水 / 分红中断」；
2. **低估周期股**（周期顶部低 PE 是常态）→ 必须给行业周期位置判断，强周期不得给 long；
3. **资产质量被高估**（商誉与应收撑起的账面价值不是安全垫）→ 安全边际计算必须扣除商誉与可疑应收并写出扣除后的数值；
4. **便宜但买不到卖不掉** → 流动性不足时只能 watch。

### 6.3 数值不可得时的硬规则

估值维度不可得时，**该维度按 0 分处理并在 evidence 里标 missing**，且不得据此给 long。

---

## 7. 六个包的共同元规则

1. **不得把人物当信号源** —— 收益/粉丝/胜率/持仓一律不进打分，最多进「背景说明」区并标 `unverified`；
2. **每仓先写证伪条件**，缺则 `confidence=0`；
3. **数字阈值必须标 origin**（原书/原文有的 vs 引擎自设）；
4. **证据类别化** + `require_evidence` 程序校验，缺失即置信度归零；
5. **人物失败模式优先于方法论** —— 杠杆爆仓 / 净值口径错配 / 三次破产，都写成硬约束；
6. **包权重决定发言权，也决定权限** —— 权重为 0 的包不投票；权重越低的包，
   同一状态下能给出的置信上限越低（防守三席在进攻态只能 watch/avoid，反之亦然）。

