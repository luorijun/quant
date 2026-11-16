# 防守型量化选股与深度尽调系统

四级漏斗粗筛 + 德尔菲单股重研 + 宏观多因子校准。本仓库把一份 Agent 规约（YAML）落地成可运行、可配置、可测试的 Python 工程。

```
config/agent_spec.yaml   <- 唯一真相源（规约 + 显式阈值 + 冲突消解规则）
config/system_prompt.md  <- LLM 系统提示词（Iron Rules）
src/quant_picker/        <- 实现（漏斗 / 德尔菲 / 宏观校准 / MCP 工具 / CLI）
tests/                   <- 281 项离线单元测试
```

## 0. 目录布局（全部落在 D 盘）

| 位置 | 内容 |
|------|------|
| `D:\ai\defensive-quant-picker\` | **项目本体**：源码 / 规约 / 文档 / 测试 / 打包脚本 |
| `D:\ai\.venv-picker\` | **独立**虚拟环境（自带全部依赖，不依赖 C 盘 site-packages），`quant-picker` 命令装在这里 |
| `D:\ai\cache\` | 基本面补全缓存（由 `.env` 的 `QUANT_CACHE_DIR` 指定） |
| `D:\ai\pip-cache\` | pip 下载缓存（由用户级环境变量 `PIP_CACHE_DIR` 指向，不再写 C 盘） |
| `D:\ai\wheels\` | 离线 wheel 备用区（网络慢时 `pip install --find-links D:\ai\wheels` 直接命中） |
| `D:\ai\defensive-quant-picker\dist\` | 打包产物（wheel / 源码 zip） |

C 盘只剩 Python 本体与 MCode 运行时自身的数据，本项目**不往 C 盘写任何文件**：

- 项目源码 / 依赖 / 缓存 / 产物 → 全在 D 盘；
- pip 缓存 736MB 已迁到 `D:\ai\pip-cache`，并 `setx PIP_CACHE_DIR` 永久改向；
- C 盘系统 Python 里本次装上去的顶层包已卸载，只保留它原本就有的公共依赖；
- MCode 运行时自己的会话目录由运行时管理（旧的 512MB 历史会话可手动删）。

> 环境完全自给自足：`D:\ai\.venv-picker` 里的 pandas / akshare / litellm / fastapi / fastmcp 等全部自带，运行本项目**不依赖 C 盘的任何 site-packages**。

日常命令：

```powershell
D:\ai\.venv-picker\Scripts\quant-picker.exe llm-check
D:\ai\.venv-picker\Scripts\quant-picker.exe live-check
D:\ai\.venv-picker\Scripts\quant-picker.exe screen --top 10 --out D:\ai\defensive-quant-picker\reports\run.json
D:\ai\.venv-picker\Scripts\quant-picker.exe web     # 看板 http://127.0.0.1:8848/
```

重建虚拟环境（换机器时，全程离线可用）：

```powershell
py -3 -m venv D:\ai\.venv-picker
D:\ai\.venv-picker\Scripts\python.exe -m pip install --cache-dir D:\ai\pip-cache -e "D:\ai\defensive-quant-picker[dev]"
```

## 1. 快速开始

### 方式一：安装包（推荐）

```bash
# Windows
install_windows.bat
# macOS / Linux
bash install.sh

# 或手动
py -3 -m pip install -r requirements.txt
py -3 -m pip install .
```

装完直接用命令：

```bash
quant-picker llm-check              # 测试 LLM 连通性
quant-picker live-check            # 实盘数据链路体检
quant-picker screen --top 10       # 跑完整选股流程
quant-picker web                   # 启动本地 Web 看板（127.0.0.1:8848）
quant-picker mcp                   # 启动 MCP 服务器（stdio）
python -m quant_picker --help       # 同上
```

`.env` 查找顺序：当前工作目录 → 仓库根 → `~/.quant_picker/.env`（安装成 pip 包后用当前目录或用户目录）。

### 方式二：直接跑源码

```bash
py -3 -m pip install -r requirements.txt
py -3 scripts/run_screen.py --market cn --top 10 --out report.json

# 离线冒烟：合成数据跑通全流程，不联网、不调用 LLM
py -3 scripts/run_screen.py --synthetic

# 实盘体检：分段计时 + 数据源可达性（随时可复测）
py -3 scripts/live_check.py
py -3 scripts/live_check.py --quick

# 单元测试（离线）
py -3 -m pytest tests -q
```

> Windows 上用 `py -3`；macOS/Linux 用 `python3`。

## 1.0 Web 看板（新增）

```bash
quant-picker web                    # 默认 127.0.0.1:8848
quant-picker web --port 9000        # 换端口
```

浏览器打开 `http://127.0.0.1:8848/`。四个视图：

| 视图 | 内容 |
|------|------|
| **总览** | 服务状态（LLM/数据源/行情日期）、数据源健康、筛选漏斗 SVG、关键指标卡、风险平价配置条形图 |
| **攻防态势** | **攻/防仪表盘**（状态位置刻度带 · 三票强度条 · 攻/防包权重 · 状态切换时间线）、市场状态三票明细、风险预算与对冲、单股攻防重研（选股 → 运行 → 席位输出 + 包级合成 + 风险预算）、攻/防包切换表、在编席位契约 |
| **选股结果** | 可排序/筛选的候选表（代码、名称、现价、PE、PB、负债率、3年ROE、GARCHσ、行业、结论、置信度、完整度、买入区间、止损、权重）；点击行开右侧抽屉 |
| **单股抽屉** | 价格带 SVG、阶段判定与证据、德尔菲共识环形图、15 研究 agent 明细、10 投票明细、宏观校准（生效/跳过）、**数据完整度与置信度折减面板**（完整度 / 折减系数 / 原始→折减后 / 缺失字段清单） |
| **模型透明性** | 铁律、阈值表、打分权重、**攻/防两套量化筛子**、**攻/防两套 Stage1 打分权重**、三层筛选规则、宏观校准指标、数据源可用性、当前缺口（哪些校准被降级） |
| **运行台** | 参数表单（市场/TopN/补全额度/深度尽调/US10Y 手动值）、开始选股、阶段进度与日志、导出 CSV |

前端零依赖、零 CDN、零构建：原生 HTML/CSS/JS + 手写 SVG 图表，断网也能显示界面。

### 启动方式（选一个）

| 方式 | 说明 |
|------|------|
| **双击 `start_web_hidden.bat`**（推荐） | 服务在**后台独立进程**运行，关掉窗口/关掉 MCode 会话都不受影响；重复双击不会起第二个实例 |
| 双击 `start_web.bat` | 在控制台里跑，日志直接可见，关掉那个黑窗口才停服务 |
| `D:\ai\.venv-picker\Scripts\quant-picker.exe web` | 命令行方式 |

> **为什么强调后台启动**：服务进程如果跟着某个会话一起被回收，浏览器就会连不上后端，
> 前端会**自动回退到内置演示数据**——那些数字全是写死的假值（连「不可得」都是假的）。
> 现在这个回退是**吸顶橙色横幅 + 每 5 秒自动重连**，后端一起来会自动切回真实数据；
> 但正确的做法还是用上面的后台启动方式。

停止服务：双击 `stop_web.bat`。


后端接口契约见 `docs/delivery/api-contract.md`，运行期记录见 `docs/delivery/`（scope / rules / design-state / component-map / evidence）。

## 1.1 打包（交付给别人的形态）

```bash
py -3 scripts/build_package.py
```

产物在 `dist/`：

| 产物 | 用途 |
|------|------|
| `defensive_quant_picker-0.3.0-py3-none-any.whl` | `pip install` 的 wheel，自带规约与提示词（package-data） |
| `defensive-quant-picker-src-0.3.0.zip` | 解压即用的完整源码包（含 config/docs/scripts/tests/安装脚本/.env.example，**不含 .env 与缓存**） |

打包脚本会自动把仓库根的 `config/` 同步进包内 `src/quant_picker/config/`，所以 wheel 是自包含的；仓库里的 `config/` 仍是唯一编辑入口。

离线构建（不联网拉 setuptools）默认开启；需要构建隔离时设 `QUANT_BUILD_ISOLATION=1`。

## 2. 架构与数据流

```
全市场快照 (~5000)
   │  regime 三票 + 2 日滞回  →  OFFENSIVE / CAUTIOUS_OFFENSIVE / CAUTIOUS_DEFENSIVE / DEFENSIVE
   │        （regime 在建池之前就算好，决定下面每一层用哪套攻/防筛子）
   │  Stage 1 量化硬筛+打分  ST/IPO<1y/停牌/负债/商誉 + PE<中位数×k
   │                       + 打分权重按 regime 切换（进攻看成长 / 防守看股息与低负债）
   │                 → Top 150~250（攻/防两套池大小不同）
   │  Stage 2 宏观过滤  US10Y 乘数、GPR 排除行业、外债阈值、成长/红利倾斜、申万一级行业限 1~2 只
   │                 → Top 40~60
   │  Stage 3 技术过滤  MA 关系 / 追高上限 / 放量确认 / 5日主力净流出 / GARCH 波动率
   │                 → Top 8~12
   │
   ├─ 攻/防包席位投票  进攻包 serenity/leopold/livermore，防守包 buffett/munger/graham，
   │                  共享席 chanlun（缠论，持一票否决权）；包权重按 regime 切，权重 0 的包不投票
   ├─ classify_stage      规则引擎判定 Stage 1 稀缺 / 2 信任 / 3 收敛
   ├─ run_delphi_analyze  15 研究 agent + 席位投票（问卷式德尔菲，两轮收敛），区间取中位数
   ├─ 宏观校准 (POST-VOTING)  只调区间与置信度，方向不可变；总乘数下限 0.85
   └─ 组合配置             逆波动率风险平价 + 风险贡献度
```

### 2.1 攻/防两套量化筛子（2026-11-12）

`regime` 不只换席位包，**整条漏斗三层同时换表**，全部写在
`config/agent_spec.yaml::screener_engine`（唯一真相源）：

| 表 | 作用 | 进攻态 | 防守态 |
|---|---|---|---|
| `thresholds_by_regime` | Stage1 硬阈值 / Stage2 宏观阈值 / Stage3 技术阈值 | 放宽（PE 系数 1.00、负债 0.65、池 250、MA150） | 收紧（PE 0.65、负债 0.40、池 150、MA220） |
| `scoring_weights_by_regime` | Stage1 **打分偏好** | 营收增速 0.30 主导，股息 0.10 | 股息 0.30 主导，低负债 0.15，低估权重降到 0.15 |
| `stage2_rules_by_regime` | Stage2 **宏观口径** | 利率高时科技 ×0.95 / 红利 ×1.00；地缘排除 3 类行业 | 科技 ×0.80 / 红利 ×1.25；地缘排除 8 类（含强周期） |

Stage3 还有三个开关：`require_above_ma`（防守态必须站上均线）、
`ma_extension_max`（距均线太远即追高出局）、`require_volume_confirm`（进攻态上攻须放量）。

> 权重只写在规约里；代码里只登记**因子与方向**（`stage1_quant.FACTOR_DIRECTIONS`），
> 因子数据不可得时该因子不参与、且不稀释其余权重。

## 3. MCP 工具

三个工具与规约给的定义同名同签名，可直接作为 MCP server 暴露：

| 工具 | 签名 | 说明 |
|------|------|------|
| `quant_screener` | `(market: str) -> list[str]` | 执行第一至三层漏斗，返回 Top 10 股票代码 |
| `classify_stage` | `(stock_code: str) -> dict` | 根据营收、capex 等返回阶段标签 |
| `run_delphi_analyze` | `(stock_code: str, stage_context: int) -> dict` | 调用 15+10 多智能体，返回基础买卖区间 |

以 stdio 方式启动：

```bash
py -3 -m quant_picker.tools.server      # 需把 src 加入 PYTHONPATH
```

在 MCode / Claude Code 等客户端中注册（stdio）：

```json
{
  "mcpServers": {
    "defensive-quant-picker": {
      "command": "py",
      "args": ["-3", "-m", "quant_picker.tools.server"],
      "env": { "PYTHONPATH": "<项目绝对路径>/src" }
    }
  }
}
```

## 4. 配置项

| 环境变量 | 默认 | 作用 |
|----------|------|------|
| `MINIMAX_API_BASE` | `https://api.minimaxi.com/v1` | MiniMax OpenAI 兼容端点（必须以 `/v1` 结尾） |
| `MINIMAX_API_KEY` | — | 必填，否则 LLM 调用报明确原因 |
| `MINIMAX_MODEL` | `MiniMax-M3.1-Flash` | 模型 id |
| `TUSHARE_TOKEN` | — | 有则启用 Tushare 历史行情/财务，优先级高于 akshare |
| `QUANT_MARKET` / `QUANT_TOP_N` | `cn` / `10` | 市场与最终保留数量 |
| `QUANT_MAX_CONCURRENCY` | `10` | 研究阶段 `asyncio.Semaphore` 上限 |
| `QUANT_AGENT_TIMEOUT` | `60` | 单 agent 超时（秒），超时则该节点 confidence=0 并丢弃 |
| `QUANT_THINKING_MODE` | `enabled` | 强制覆盖 thinking 开关（见第 5 节） |
| `QUANT_PASS_OUTPUT_CONFIG` | `true` | 是否向 MiniMax 透传 `output_config.effort` |
| `QUANT_DATA_TIMEOUT` | `25` | 单次数据源调用上限（秒）—— akshare/requests 内部很多请求没设超时，这里统一兜住 |
| `QUANT_FUNDAMENTALS_TIMEOUT` | `20` | 单只股票基本面补全上限（秒） |
| `QUANT_US10Y_ENDPOINT` / `QUANT_US10Y_VALUE` | 空 | FRED 不可达时的 US10Y 替代通道（JSON 端点 / 手动赋值） |
| `QUANT_*_ENDPOINT` | 空 | GPR / 欧元区利差 / DOUGHCON 哨兵 / 华强北现货的自定义 JSON 端点 |

未填 Tushare token 时，历史行情自动走 Baostock → akshare 降级链；未配置宏观端点时，相应校准项直接跳过并在 `macro_warnings` 中记录，**不会**用假数据替代。

## 5. 规格冲突消解（重要）

原始规约内部存在自相矛盾，实现时按显式优先级定标，规则写在 `config/agent_spec.yaml -> infrastructure_config.routing_resolution`：

| 冲突点 | 原文 | 处理 |
|--------|------|------|
| thinking 开关 | `model_id: MiniMax-M3.1-Flash` 声明「FORBIDDEN disabled」，但 `model_id_regex: ^MiniMax-M3` 又设 `thinking.type=disabled`，而 M3.1-Flash 正好命中该正则 | **精确 model_id 命中优先于正则**（R1）→ M3.1-Flash 保持 thinking=enabled；正则只作用于其它 M3 变体（R2） |
| JSON 截断 | MODULE 6 要求「Ensure thinking.type=disabled for M3」 | 不在首个请求关闭 thinking。改为重试阶梯（R3）：升 max_tokens(8192) → `response_format=json_object` → 剥离思考块 → **仅最后一次**关闭 thinking 且降温到 0 |
| 欧元区利差调整 | `defensive_expert_weight_multiplier` 属于投票阶段权重，但校准发生在 POST-VOTING | 投票已结束无法改写权重，按等价方式体现为置信度上调，并在 `macro_warnings` 注明 |
| 硬排除阈值 | 原文只写 `>60%` / `>30%` 未量化 | 在 `screener_engine.thresholds` 显式定标（0.60 / 0.30 / 365 天等），规约与代码同源 |
| PE 口径 | 阈值写作 `PE < 中位数×0.8`，但未说负 PE 怎么办 | **中位数只在正 PE 上计算**；负 PE（亏损股）与 PE 不可得者直接剔除。否则亏损股会因"PE 最便宜"霸占价值池（实测 -278 的 PE 排到榜首） |
| 补全覆盖范围 | 原文说"全市场 5000 只"，但逐股补全 5000 只不现实 | Stage 1 只在**补全额度内**（`--enrich-limit`，按成交额取流动性靠前）的标的上运行；未补全者不参与打分（否则并列分数会挤掉真实入选者） |

铁律在代码层强制：宏观校准**只允许**调整区间与置信度，`final_judgment` 方向被显式回滚保护；总乘数不低于 `max_drawdown_limit = 0.85`。

## 6. 数据源与降级链

| 用途 | 优先级 | 缺失时的行为 |
|------|--------|--------------|
| 实时价 | **Hengsheng（连接器）** → AlphaFeed → TickFlow → akshare | 全部失败返回 `None`，并在日志记录每个 provider 的失败原因 |
| 历史行情 | **akshare** → Baostock → Hengsheng（连接器）→ Tushare Pro | 429 不重试，直接切换下一个数据源并降低并发；整源不可用则熔断跳过 |
| 估值 PE/PB/市值 | 百度股市通（`stock_zh_valuation_baidu`，逐股）→ Tushare `daily_basic`（全市场批量） | 字段缺失则该股不进入价值池 |
| 财务 负债率/ROE/营收 | 新浪财务摘要（`stock_financial_abstract`，逐股）→ Tushare `fina_indicator` | 字段缺失则对应硬排除被跳过并告警 |
| 行业 | 新浪交易所名录（逐股）→ 巨潮资讯（`stock_profile_cninfo`，逐股）→ 东财 `stock_individual_info_em` | 行业缺失时跳过申万一级行业限额（否则名单会被压成 1 只） |
| 股息率 | 同花顺分红明细（逐股，近 12 个月已实施分红 ÷ 现价） | 记 0，不硬排除 |
| 自由现金流 | 新浪「每股企业自由现金流量」× 总股本 | 银行/保险股口径不适用，返回空而不是编造 |
| 商誉/净资产 | 新浪资产负债表（商誉 ÷ 归母权益） | 记 0，不硬排除 |
| 主力资金流 | 东财「主力净流入-净占比」实测 → 成交额方向代理（显式标 `source=proxy:*`） | 记 0，不硬排除 |
| 宏观 | 公开源：US10Y（AkShare 中债美债）→ GPR（Caldara-Iacoviello 官方 xls）→ 欧元区利差（ECB IRS）→ 自定义端点 | 指标记为不可用，对应校准项跳过并写进 `macro_warnings` |

> **历史行情为什么不是连接器优先**：实测 akshare 纯 HTTP 0.2 秒/只、连接器 0.8 秒/只，但 Baostock 对个别代码会卡满 socket 超时（25 秒/只）。连接器还需要 CLI 子进程的鉴权租约，从分离进程启动的服务里会静默失败或长时间挂住。结论：**便宜且稳的源优先，连接器兜底**，并给整源不可用加了熔断（连续 2 次即在本进程内跳过）。

> 并发注意：`stock_profile_cninfo` 依赖 py_mini_racer(V8) 计算反爬 token，**非线程安全**，必须串行加锁（代码里已用 `_CNINFO_LOCK`），并发调用会直接 native crash。连接器 CLI 并发建议 ≤3（`QUANT_HISTORY_WORKERS`）。

**Hengsheng = MCode 的 `hengsheng_market` Connector**（沪深 A 股实时行情 + 日线/周线/分钟线 + 代码检索），免额外密钥，实测可用，已接为实时与历史行情的首选通道：

```python
from quant_picker.data.hengsheng import HengshengClient

client = HengshengClient()
client.latest_quote("600519")          # -> {'quote': {'price': 1330.75, ...}}
client.daily_bars("600519")            # -> 前复权日线 items
client.period_bars("600519", period="week")   # -> 周线
client.intraday_series("600519", interval=5)  # -> 5 分钟线
client.search("贵州茅台")                # -> 规范代码检索（600519.SH）
```

连接器工具清单：`get_latest_quote` / `get_daily_bars` / `get_period_bars` / `get_intraday_series` / `search_instruments`。

CLI 调用经临时 args 文件传递（`--args-file`），Windows 下 `.cmd` 垫片通过 `cmd.exe /c` 启动，不受 shell 引号影响。

AlphaFeed / TickFlow / tradingview 属专有通道，保留为优先槽位：装上对应适配器即自动启用，未安装则跳过。

基本面逐股补全成本高（单股多次请求），因此只对快照粗筛后的候选集补全，并用 `cache/fundamentals.pkl` 做 24 小时磁盘缓存；`QUANT_CACHE_DIR` 可改缓存位置。

## 7. 与已有 15+10 德尔菲引擎对接

规约写的是「调用**已有的** 15+10 多智能体」。若你已有那套引擎，在 `config/agent_spec.yaml` 里打开：

```yaml
core_pipeline:
  external_delphi:
    enabled: true
    entrypoint: "my_delphi.cli:run_delphi"   # 或用环境变量 DELPHI_ENTRYPOINT
```

被调函数签名为 `run_delphi(ticker, stage_context, fundamentals, price)`，返回 `DelphiResult` 或等价 dict。外部引擎失败时自动回退本地实现。

## 8. 目录结构

```
config/agent_spec.yaml          规约（真相源）
config/system_prompt.md         LLM 系统提示词
docs/agent_spec_original.yaml   原始规约副本（对照用）
src/quant_picker/
  config.py        Settings / 规约加载 / LLM 路由冲突消解
  cli.py           命令行实现（screen / live-check / llm-check / web / mcp）
  schemas.py       Pydantic 模型（AgentResearchOutput / FinalReportSchema / PortfolioAllocation）
  errors.py        异常与熔断器
  llm/router.py    MiniMax 调用、JSON 截断重试阶梯
  data/            多源 provider 注册表、实时价降级链、股票池构建、同花顺连接器适配
  screener/        stage1 量化 / stage2 宏观 / stage3 技术(GARCH)
  analysis/        阶段分类器、德尔菲 15+10
  macro/           宏观指标采集、POST-VOTING 校准引擎
  tools/server.py  MCP 三个工具
  web/             本地 Web 看板（server/api/runner + static 前端）
  pipeline.py      总编排
  synthetic.py     合成数据与离线路由（测试/演示）
scripts/run_screen.py           CLI（薄封装）
scripts/live_check.py           实盘体检（分段计时 + 数据源可达性）
scripts/build_package.py        打包（wheel / sdist / 源码 zip）
scripts/llm_check.py            LLM 连通性测试
tests/test_core.py              47 项离线测试
pyproject.toml / setup.py       打包元数据（setup.py 负责构建前同步 config/）
install_windows.bat / install.sh  一键安装
```

## 9. 本机网络实测（2026-10-28）

在这台机器上做的连通性探测结果，直接影响各数据源的选择。`py -3 scripts/live_check.py` 可随时复测（分段计时）：

| 通道 | 结果 | 说明 |
|------|------|------|
| **hengsheng_market 连接器** | ✅ 可用 | 实时价 600519.SH = 1330.75（2026-10-28, isFinal=true）；日线 336 根前复权 |
| MiniMax `api.minimaxi.com` | ✅ 可达（未带 Key 返回 401） | 填入真实 `MINIMAX_API_KEY` 即可调用 |
| Baostock 日线 | ✅ 可用 | 实测 600519 拉到 276 根日线 |
| akshare `stock_zh_a_spot`（新浪） | ✅ 可用 | 全市场快照 5222 只（无 PE/市值字段） |
| akshare `stock_info_a_code_name` | ✅ 可用 | 全市场代码+名称 5576 条（最弱降级用） |
| akshare `stock_bid_ask_em` / `stock_zh_a_spot_em` / `stock_financial_*` | ❌ 连接被重置 | 东方财富系接口不可达 → PE/行业/负债率等字段缺失，相应规则被跳过并告警 |
| FRED `fredgraph.csv` | ❌ 读超时 | US10Y 不可得；用 `QUANT_US10Y_VALUE` 手动赋值或 `QUANT_US10Y_ENDPOINT` 自建端点 |

实盘体检的分段耗时（`--limit 12`）：

```
实时价        6.8s   Hengsheng:quote  1330.75  2026-10-28  isFinal=true
历史日线      5.6s   336 行  2025-06-11~2026-10-28
宏观快照     20.5s   us10y=None（FRED 超时）→ 相关校准跳过
股票池       20.1s   5222 只  缺失 pe_ttm/total_mv/industry/debt_ratio/roe_3yr
Stage1/2      0.0s   200 -> 50
Stage3       17.8s   12 只并发拉取 12/12 成功 -> Top 10
```

也就是说：**实时与历史行情链路都通（走 Hengsheng 连接器）**，缺的是全市场 PE/市值/行业——补一个有效的 `TUSHARE_TOKEN` 就能让 Stage 1 的动态 PE 阈值与行业限额真正生效。

也就是说：**历史行情链路是通的，实时快照与 FRED 宏观在当前网络下不通**。快照不可达时 Stage 1 的全市场初筛会失败（`stock_zh_a_spot_em` 是唯一入口），此时建议：
1. 给 Python 配代理（`HTTPS_PROXY`），或
2. 自建一个快照适配器（实现 `stock_zh_a_spot_em()` 等价接口）并挂到 `data_pipeline_priority.realtime_price_cn` 的首位。

未解决的通道一律降级并记录，不会用假数据顶替。

## 10. 数据不可得：成因、影响与补救

系统对"取不到的数据"从不伪造 —— 一律按 **跳过该规则 + 在漏斗 notes / 透明性面板里写明原因** 处理。下面按字段给出成因与补救办法。

### 10.1 为什么取不到（这台机器的网络现实）

| 通道 | 状态 | 说明 |
|------|------|------|
| 东方财富系（`stock_zh_a_spot_em`、`stock_individual_info_em`、`stock_value_em`、`stock_board_industry_name_em`…） | ❌ 不可达 | 连接被重置（RemoteDisconnected） |
| `fred.stlouisfed.org/graph/fredgraph.csv` | ❌ 读超时 | 但 `api.stlouisfed.org` **可达**（400 只是缺 api_key） |
| 同花顺/恒生连接器（`hengsheng_market`） | ✅ | 实时价、日线/周线/分钟线、代码检索 |
| akshare 新浪系（`stock_zh_a_spot`、`stock_financial_abstract`、`stock_financial_report_sina`） | ✅ | 快照、财务摘要、资产负债表 |
| 百度估值（`stock_zh_valuation_baidu`） | ✅ | PE(TTM) / PB / 总市值 |
| 巨潮（`stock_profile_cninfo`） | ✅（慢、不可并发） | 上市日期、所属行业 |
| 新浪交易所名录（`stock_info_sz_name_code` / `stock_info_sh_name_code`） | ✅ | 全市场批量：上市日期、行业、股本 |
| `bond_zh_us_rate` | ✅ | 含「美国国债收益率10年」 |
| Baostock | ✅ | 历史行情、基本面 |

### 10.2 字段级补救表

**已全部接上**（2026-11-02 实测，宏观 `missing` 已清空）：

| 字段 | 通道 | 实测值 |
|------|------|--------|
| **股息率** | 同花顺分红明细（近 12 个月已实施）/ 现价 | 茅台 3.61%、中国移动 4.58%、中国海油 3.66% |
| **FCF 自由现金流** | 新浪财务摘要「每股企业自由现金流量」x 总股本 | 茅台 826 亿、中国移动 711 亿 |
| **主力资金流** | 东财 moneyflow（`主力净流入-净占比` 近 5 日）实测；接口不可用时回落成交额方向代理 | 实测 |
| **GPR 地缘风险** | Caldara-Iacoviello 官方月度指数（xls） | 末月 146.21、历史分位 89.8 |
| **欧元区利差** | ECB 官方 IRS 收敛标准长端利率（德 vs 法） | 96.7 bp |
| **DOUGHCON 哨兵** | GPR 跳升代理（`proxy:gpr_jump`，显式标 approximate） | level 146.21 / jumped False |
| **上市时间** | 新浪交易所名录批量 | 5222/5222 只 |
| **行业** | 同上名录 + Baostock 证监会行业分类 | 5222/5222 只 |
| **商誉/净资产** | 新浪资产负债表 | 补全样本 116/116 |
| **US10Y** | `bond_zh_us_rate` 的「美国国债收益率10年」/100 | 真实值 4.94% |
| **PE / PB / 市值** | 百度估值（逐股）+ 东财全市场快照 | 全覆盖（PB 248/250，另 4 只由「总市值 ÷ 归母权益」推导） |
| **负债率 / ROE / 营收** | 新浪财务摘要（逐股） | 全覆盖 |
| **营业总收入 / 营收增速** | 新浪财务摘要「营业总收入」「营业总收入增长率」 | 全覆盖（产业阶段判定输入） |
| **资本开支** | 新浪现金流量表「购建固定资产、无形资产和其他长期资产所支付的现金」 | 全覆盖（Stage1 资本开支强度） |
| **在手订单覆盖 / 订阅增速** | 合同负债 ÷ 营业总收入 × 12、合同负债同比 | 代理口径（A股无「在手订单/订阅收入」公开科目） |
| **人员增速** | **东财 F10「经营分析」`STAFF_NUM`**（年报/半年报披露的在职员工总数），取最新报告期与去年同期相比 | 公开直取（实测）；员工人数未披露时才回落到「支付给职工…的现金」同比 |
| **结局式收入** | 净利润>0 且 经营现金流净额>0 | 代理口径（A股无此商业模式公开披露） |
| **历史行情** | akshare -> Baostock -> 同花顺连接器 -> Tushare（akshare 0.2 秒/只，最快最稳） | 自动降级 + 磁盘缓存（24 小时） |
| **实时价** | 同花顺连接器 -> akshare | 自动降级 |

**仍需人工补的**：

| 字段 | 补救方式 | 开关 |
|------|----------|------|
| **FCF（银行/保险）** | 金融业 OCF 与实业不可比，刻意不给（不编造）；想照搬可去掉 `cashflow.py` 的金融业守卫 | — |
| **US10Y（手动/自建端点）** | 手动给定最直接；或指向自己的 JSON 端点 | `QUANT_US10Y_VALUE` / `QUANT_US10Y_ENDPOINT` |
| **FRED 官方口径** | 填免费 API key（`api.stlouisfed.org` 本机可达） | `FRED_API_KEY` |
| **GPR / 欧元区利差 / DOUGHCON / 华强北** | 已接公开源；若要换自己的口径或补 DOUGHCON 内部口径，用自定义端点覆盖 | `QUANT_GPR_ENDPOINT` 等四个变量 |
| **东财系接口（主力资金流等）** | 实测可用；若你的网络不通，配代理 | `HTTPS_PROXY` |
| **上交所总股本** | 新浪沪市名录无此字段，由总市值/现价反推 | — |

> **为什么有的股票完整度只有 24%**：逐股补全（ROE / 股息率 / FCF / 负债率 / 商誉 / 主力资金流）只对**成交额前 N 只**做，N 由 `--enrich-limit` 控制（默认 40）。落在额度外的股票会带着「缺这 6 项」的标记进入 Stage1，硬排除按铁律跳过、打分因子记 0，**置信度被折减到 ×0.25**。想覆盖更广就把额度调大（补全结果有 24 小时磁盘缓存，第一次慢、之后很快）。


### 10.3 想要更宽的候选池

漏斗变窄通常有三个原因，都可调（`.env`）：

```bash
QUANT_ENRICH_LIMIT=500      # 补全额度：默认 200 太小，候选池天然窄（越大首次越慢，有缓存）
QUANT_PE_RATIO=0.8          # 动态 PE 阈值系数；设 1.0 = 只排除高于正PE中位数的
QUANT_MAX_PER_INDUSTRY=1    # 申万一级行业最多保留几只；候选不足时系统自动放宽为 2 并记录说明
```

> **攻/防两套漏斗优先于环境变量**（2026-11-12 起）：
> regime 状态由确定性引擎算出（ERP + 趋势 + 波动率三票 + 否决升级 + 2 日滞回），
> 它决定 Stage1/2/3 用 `config/agent_spec.yaml::screener_engine.thresholds_by_regime` 的哪一套阈值。
> 因此上面两个变量**只在没有 regime 覆盖时**才生效：
> 例如 `pe_vs_median` 被 regime 覆盖后，`QUANT_PE_RATIO` 不再影响 PE 阈值。
> 要改攻/防漏斗的数值，请改规约（唯一真相源），不要改 `.env`。

另外：Stage1 的 PE 中位数基准是**补全样本**（按成交额排序，天然偏向活跃股），补全额度越大该基准越接近全市场。

### 10.4 代理

若你能提供 HTTP 代理，给 Python 配上即可解锁东财系接口（主力资金流、商誉历史等）：

```bash
set HTTPS_PROXY=http://127.0.0.1:7890
set HTTP_PROXY=http://127.0.0.1:7890
```

### 10.5 服务端与数据源的五个坑（已修）

| 现象 | 根因 | 处理 |
|------|------|------|
| 服务里跑选股，Stage3 报"历史行情缺失" | **Baostock 客户端绑定创建线程**，在 Web 服务的后台线程里 `login` 失败（error_code=10001011） | 行情抓取挪到独立子进程 `data/fetch_worker.py`（主线程执行） |
| 连接器在服务进程里 rc=3 空输出 | 每次取数先试"复权+含当日"（必然被拒），等于每只多打 2 次 CLI，放大 Electron 单实例/鉴权租约冲突 | 降级链改为「后复权+到上一交易日」优先，每只只打 1 次；CLI 超时即 kill 进程，不留残余 |
| 整批历史行情跑到近一小时 | Baostock 自己的 socket 不设超时，个别代码会卡满 30 秒才报错，整批撞上 600 秒子进程上限被杀 | Baostock 调用临时收紧 socket 超时到 8 秒快速失败；整批超时按代码数放大（`max(600, 45×N)`）；第一轮失败的代码再重试一轮 |
| 某个数据源卡死后，每只股票都白等 8 分钟 | provider 链是串行的，一个源挂住就拖垮整批 | `ProviderRegistry` 加**进程级熔断**：同一源连续 2 次超时即在本进程内跳过（成功即清零） |
| 某只股票明明能取到却报"历史行情缺失" | 错误文本里带 `limit` 字样会**直接中断整条 provider 链**，后面的 akshare 通道根本没被试 | 限流只标记不再中断链；全部源都失败时才抛限流异常 |

另外：**服务请用 `start_web.bat`（或终端里 `quant-picker web`）启动**，不要用分离进程方式拉起 —— 分离进程拿不到连接器的鉴权租约。

可用环境变量：`QUANT_BAOSTOCK_TIMEOUT`（Baostock socket 超时秒，默认 8）、`QUANT_FETCH_TIMEOUT`（整批抓取上限秒，默认按代码数自适应）。

### 10.6 置信度会按数据完整度折减

`final_confidence` 不再是德尔菲共识度直接给的值，而是：

```
final_confidence = 德尔菲原始置信度 × 数据完整度 × (1 - 0.10 × 宏观缺口比例)
```

- **数据完整度**：按关键字段的权重加权（Stage1 打分因子：ROE 0.30 / 股息率 0.30 / PE 0.20 / FCF 0.20；硬排除输入：负债率 0.15 / 商誉 0.10 / 上市时间 0.05；行业 0.05；Stage3 输入：主力资金流 0.05 / GARCH 0.05）。
  缺失字段按 0 计，**代理口径字段按半权重计**（登记在 `config/agent_spec.yaml` 的 `data_provenance.proxy_fields`）。
- **宏观缺口**：US10Y / GPR / 欧元区利差 / DOUGHCON 缺失时，相关校准按铁律跳过，买卖区间偏乐观，因此置信度额外轻微折减（最多 10%）。
- 折减过程写进报告的 `data_quality` 字段（完整度、缺失清单、降级清单、原始→折减后），看板的**单股抽屉**里逐项列出，**结果表**新增「完整度」列。

举例：缺股息率与 FCF 时完整度约 62%，系数 0.58，0.85 的原始置信度变成 0.50。

### 10.7 怎么看当前哪些数据不可得

- 看板 **模型透明性** 视图 → 「数据可得性」表：逐字段列出状态、来源、怎么补
- 看板 **总览** → 「数据源健康」卡片：每个通道的可用性
- 命令行：`quant-picker live-check`（逐通道实测 + 耗时）
- API：`GET /api/sources` 返回各通道 `available` 与 `notes`

## 11. 已知边界

- **股票池范围**：Stage 1 实际跑在"成交额靠前的 N 只"（`--enrich-limit`，默认补全额度）上，而不是全市场 5000 只——逐股补全 5000 只不现实。要扩大范围就加 `--enrich-limit`（补全结果有 24 小时磁盘缓存）。
- **股息率 / FCF / 商誉净资产 已接通**（同花顺分红明细、新浪"每股企业自由现金流量"、新浪资产负债表商誉÷归母权益）。仍取不到时按"没有证据不给分"处理：打分因子记 0、不硬排除。银行/保险股的 FCF 口径本身不适用，一律返回空而不是编造。
- **宏观校准已生效**：US10Y 走公开通道取到 4.94%，GPR 用 Caldara-Iacoviello 官方月度指数（末月 146.21、分位 89.8），欧元区利差走 ECB IRS（97bp）。DOUGHCON 哨兵用 GPR 跳升代理（显式标 `source=proxy:*`、`approximate=True`）。华强北现货仍无公开源，对应校准按铁律跳过并写进 `macro_warnings`。
- **产业阶段判定已接通**（原为「永远兜底 Stage3、置信度 0.2」）：新增 `data/stage_inputs.py` 通道，从新浪三大报表按**同一报告日对齐**取营业总收入 / 营收增速 / 资本开支 / 合同负债 / 人工成本 / 经营现金流；新增 `data/staff.py` 通道，从东财 F10「经营分析」`STAFF_NUM` 取**年报/半年报披露的员工人数**（人员增速走公开直取，不再用人工成本代替）。
  规则引擎要的 `capex`、`revenue`、`rev_growth`、`headcount_growth` 是**实测值**；`backlog_months`、`subscription_rev_growth`、`outcome_based_rev` 在 A 股**确实没有公开标准科目**（已遍历东财 F10 全部接口、akshare 全量接口、巨潮公告与公司简介），才用**显式代理**（合同负债÷营收×12、合同负债同比、净利润>0 且经营现金流>0），代理字段在规约 `data_provenance.proxy_fields` 登记、置信度按半权重计、报告里标「可用(代理)」。抽屉会同时列出「命中的条件」和「已评估但未命中的条件（含数值）」，判定过程可复核。
- 行业字段来自新浪交易所名录（证监会门类），已做「证监会→申万一级」粗映射；未命中的直接用原行业名作为分组键。
- 连接器通道每次调用是一次 CLI 子进程（约 1.4~13 秒/只），50 只历史行情并发 3 约需 1~2 分钟；命中连接器缓存时明显更快。
- 深度尽调单股墙钟预算 `QUANT_DELPHI_MAX_SECONDS`（默认 240s）：最多 5 轮 × 25 个 agent，超预算用当前轮收尾并写入 warning。实测一轮即达成共识（0.93~0.98）。
