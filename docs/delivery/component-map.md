# Component map

Web 层在既有内核之上新增，不改动筛选口径。

| Existing structure | Shared component | Semantic state | Callers | Proof |
|---|---|---|---|---|
| `quant_picker.pipeline.QuantPickerPipeline` | 唯一编排入口（screen / classify / deep_dive / allocate） | pipeline 内部持有 universe/stage1-3/macro/histories/stock_meta | web.runner、cli._screen | 47 项离线测试 + 实盘跑通记录 |
| `quant_picker.pipeline.deep_dive(include_detail=True)` | 新增可选明细（research/votes），默认不返回，避免大结果集膨胀 | 明细仅单股详情按需拉取 | web.runner（批量）/ web.api（单股） | 本轮新增参数，默认行为不变，旧测试全绿 |
| `quant_picker.schemas` | FinalReportSchema / PortfolioAllocation / MacroSnapshot 等 Pydantic 模型 | schema 是跨层唯一数据结构 | web 层只做 model_dump(mode="json") | schemas.py 单测 |
| `quant_picker.config.load_spec()` | 规约读取（唯一真相源） | 规约内容直接透传给前端，不做二次加工 | web.api GET /api/spec | /api/spec 返回值与 YAML 一致 |
| `quant_picker.data.providers.ProviderRegistry` | 数据源注册表与降级链 | 通道可用性即前端状态条数据源 | web.api GET /api/sources | live-check --quick 实测 |
| `quant_picker.config.Settings` | 凭据与运行参数 | **只向前端暴露 configured:bool**，不传密钥 | web.api /api/health | 响应体全文检查无明文 key |
| 新增 `quant_picker.web.runner` | 后台任务编排 + 进度 store + 结果落盘 | 单任务内存态（task_id → 状态/进度/结果） | web.api 的 /api/run 与状态查询 | 并发提交返回 409 |
| 新增 `quant_picker.web.api` | FastAPI 路由层 | 错误统一 `{"error":{code,message}}` | 前端全部请求 | 契约逐条实测 |
| 新增 `quant_picker.web.server` | 静态托管 + 启动入口（127.0.0.1:8848） | 无 | 浏览器 | 浏览器打开 200 |
| 新增 `quant_picker.web.static/*` | 前端看板（零依赖静态资源） | 前端本地状态：当前视图、排序、筛选、抽屉选中的代码 | 浏览器 | 浏览器逐视图验收 |

## 复用检查

- 图表、筛选、抽屉逻辑在前端各视图间复用同一套格式化函数（app.js 顶部工具区）。
- 后端不重复实现筛选/打分口径，全部委托内核；唯一新增的接口参数是 `deep_dive(include_detail=True)`。
- 前端不直连数据库/数据源，只调 REST 接口。

## 统一设计系统（2026-11-12 新增）

| Existing structure | Shared component | Semantic state | Callers | Proof |
|---|---|---|---|---|
| `static/styles.css`（防守型布局细节） | 保留；**设计令牌已迁出** | — | index.html | 浏览器逐视图验收 |
| `static/design-system.css`（新） | 令牌 + 外壳 + 共享组件 | 攻=琥珀橙 / 防=靛蓝；红绿只表示涨跌 | index.html / platform.html | 浏览器截图 |
| `static/regime.js`（新） | 市场态势条渲染 | `QuantRegime.state`（只读） | 两个前端各一处 `QuantRegime.load()` | `/api/regime` 实测 + 浏览器截图 |
| `quant_picker.analysis.regime.detect_regime` | 确定性状态计算 | 三票 / 否决 / 滞回 | runner.current_regime | `/api/regime` 实测：DEFENSIVE，票 ERP 中性 / 趋势防守 / 波动防守 |
| `quant_picker.analysis.hedge.select` | 确定性对冲方案 | 比例受 `hedge.max_hedge_ratio_by_regime` 约束 | runner.current_regime | DEFENSIVE → MO_put 25% |
| `quant_picker.analysis.seats.loader` | 席位契约读取（md 唯一真相源） | 每席位 frontmatter.regime_constraints | `GET /api/seats` | `/api/seats` 返回 6 席 |
| `web/api.py::/api/regime` `/api/seats` | 只读接口 | 不写任何状态 | 前端 | curl 实测 200 |
| `web/api.py::POST /api/stock/{code}/attack-defense` | 单股攻防重研（后台任务 kind=seats） | 复用同一任务 store | **前端尚未接入按钮** | 后端单测未覆盖；接口已实现 |

### 复用检查（设计系统）

- 两个前端**不再各自维护**令牌：`styles.css` 的 `:root` 已迁到 `design-system.css`；
  `config.py::_resolve` 改为仓库根优先，仓库根 `config/` 是唯一真相源，
  `tests/test_core.py::test_config_copies_are_in_sync` 断言两份不漂移。
- 攻/防色只出现在攻/防语义位（席位包、状态徽标、包权重条）；价格涨跌仍只用 `--up/--down`。
- 席位契约**只从后端读**（`GET /api/seats` → `config/seats/*.md`），前端不硬编码人格文本。

