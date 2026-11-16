# Scope

Project: defensive-quant-picker

- User objective: 把已实现的"防守型量化选股模型"开发成完整可用项目：功能完善、UI 专业好看、操作实用。本轮范围 = Web 看板（本地服务 + 浏览器访问），不改动已有选股内核的算法口径。

- Included/excluded:
  - 包含：本地 Web 服务（API + 静态看板）、单股详情抽屉、模型透明性面板、运行任务编排与进度、数据源健康、结果导出、交付记录与打包更新。
  - 排除：iOS/原生端；云端部署与账号体系；用户体系与鉴权（仅本地单用户）；改动 Stage1/2/3 与德尔菲的筛选口径；接入 D:\delphi_liOU 外部德尔菲引擎（另有其轮次）。

- Source baseline:
  - 代码基线：D:\ai\defensive-quant-picker（v0.3.0，47 项离线测试全绿）
  - 运行基线：Python 3.14.6 + D:\ai\.venv-picker（独立虚拟环境，standalone，不依赖 C 盘 site-packages），MiniMax-M3.1-Flash（thinking=enabled / effort=low）
  - 数据基线：hengsheng_market 连接器（实时价 + 日线）、新浪交易所名录 / 资产负债表 / 分红明细（上市日期、行业、商誉、股息率）、Caldara-Iacoviello GPR xls + ECB IRS（宏观）、akshare（估值、财务摘要）
  - 已知缺口：Tushare token 未配置（东财系通道不可用）、东方财富系接口不可达、Windows 上 weasyprint 缺 GTK3 原生库（与本项目无关）

- Locked decisions:
  - 视觉方向：深色专业数据台（青蓝主色 #38BDF8，A 股红涨绿跌），不引入外部 CDN 与前端框架，纯静态资源 + 原生 JS，保证离线可用
  - 内核口径不变：正 PE 口径、行业限额、GARCH 防暴雷、宏观校准方向不可变
  - 所有产物落 D 盘：项目 D:\ai\defensive-quant-picker、运行环境 D:\ai\.venv-picker、缓存 D:\ai\cache、pip 缓存 D:\ai\pip-cache；C 盘只保留 Python 本体与运行时自身数据
  - API 不做鉴权（仅绑定 127.0.0.1，本地单用户）

- Acceptance path:
  1. `D:\ai\.venv-picker\Scripts\python.exe -m quant_picker.web.server --port 8848` 启动成功
  2. 浏览器打开 http://127.0.0.1:8848/ 可加载看板，数据源健康与规约面板可读
  3. 点击"开始选股"，任务进度可见，完成后 Top10 表格出现真实标的、关键指标非空
  4. 点击行可展开单股详情（阶段判定 + 15 研究/10 投票明细 + 宏观校准记录）
  5. 组合配置条形图与表格权重一致；导出 CSV 可下载
  6. `D:\ai\.venv-picker\Scripts\python.exe -m pytest tests -q` 仍全绿（47 项）

---

# 第二轮（2026-11-12）· 攻防自适应 + 两个前端统一设计系统

- User objective: 「基于已有的东西重新设计 UI 界面，做好 app 开发」。用户确认的三项方向：
  1. **两个前端都重做**，统一成一套设计系统；
  2. 视觉沿用**深色数据台**，新增**攻/防语义色阶**；
  3. **允许新增后端接口与字段**（只做向后兼容的加字段）。

- Included:
  - 统一设计系统 `static/design-system.css`（设计令牌从 `styles.css` 迁出 + 攻/防色阶 + 共享组件）；
  - 共享脚本 `static/regime.js`（市场态势条，两个前端同一份数据与组件）；
  - 防守型看板：带文字侧栏（6 项）、顶部态势条、4 张概览指标卡、**新增「攻防态势」视图**、运行台加市场状态选择；
  - AI 策略平台：外壳与卡片/表格/表单对齐同一套设计系统；
  - 后端：`GET /api/regime`、`GET /api/seats`、`GET /api/spec` 扩展、`POST /api/run` 收 `regime_state`、
    `POST /api/stock/{code}/attack-defense`（单股攻防重研后台任务）；
  - 规约真相源修正：`config.py` 改为**仓库根 config/ 优先**，并加单测断言两份不漂移。

- Excluded（本轮明确不做）：
  - 整轮选股都跑席位链路（单股 2–4 分钟，10 只会超 30 分钟）——改为**按需单股触发**；
  - 单股攻防重研的**前端按钮**（后端已实现，前端不留在没有真实跑通记录的半成品入口）；
  - 攻/防状态下的 Stage3 阈值只用**引擎自设起点**（origin: engine），待回测校准；
  - iOS / 原生端（本机无 Xcode，`xcodebuild`/`xcrun` 均不存在）。

- Locked decisions（本轮用户确认）:
  - 视觉：沿用深色数据台事实；**红绿只表示涨跌**，攻/防用琥珀橙（进攻）与靛蓝（防守）；
  - 状态是确定性计算的，**LLM 不得改写**；前端只呈现，运行台可人工指定状态用于对照；
  - 零 CDN、零构建、原生 SVG、离线可用 —— 全部保持。

- Acceptance path（本轮）:
  1. `pytest tests -q` → 281 passed；
  2. `node --check` 五个前端脚本 → exit 0；
  3. `GET /api/regime` → 200 且三票/攻防包权重/风险预算/对冲齐全；
  4. `GET /api/seats` → 200 且 7 席契约齐全（进攻包 3 + 防守包 3 + 共享席缠论 1）；
  5. 浏览器打开 `/` 与 `/platform` → 侧栏带文字、态势条一致、攻防态势视图按「进攻包 / 防守包 / 共享席」分组渲染七席契约卡；
  6. 浏览器切到「选股结果」→ 10 行明细（已有记录场景）；
  7. `GET /api/spec` → 含 seat_routing（四态 × 攻/防包权重）/ regime_budget / hedge / cppi / synthesis /
     thresholds_by_regime / **scoring_weights_by_regime** / **stage2_rules_by_regime**；
  8. 单股攻防重研（`POST /api/stock/{code}/attack-defense`）→ 结果含 `synthesis.final.pack_results`（包级方向 / 块权重 / 有效席数）与 `pack_divergence`；
  9. 浏览器「模型透明性」→ 「攻/防两套量化筛子」表（四态 × PE 系数 / 负债上限 / 候选池 / 行业限额 / 倾斜 / MA / 站上均线 / 追高上限 / 放量）
     与「攻/防两套 Stage1 打分权重」表（因子 × 四态）正确渲染。

- 详细记录：`docs/delivery/design-state.json`（页面与场景）、`docs/delivery/evidence.json`（逐条证据）、
  `docs/delivery/api-contract.md`（新接口）、`docs/delivery/component-map.md`（共享组件）、
  `docs/delivery/offensive-defensive-upgrade.md`（本轮改造总记录）。

