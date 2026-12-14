/* ============================================================
   防守型量化选股 · 数据看板 前端逻辑
   - 纯原生 JS（classic script，支持 file:// 直接打开）
   - 零外部依赖；接口严格按 docs/delivery/api-contract.md 调用
   - 后端不可达时自动回退到 mock-data.js 并显示「演示数据」角标
   ============================================================ */
(function () {
  'use strict';

  /* ---------------------------------------------------------
     常量与状态
     --------------------------------------------------------- */
  var API_CANDIDATES = ['', 'http://127.0.0.1:8848'];
  var DASH = '—';

  /* 后端未清洗的 NaN/空串统一成 null，避免界面上出现 "nan" 字样 */
  function cleanText(v) {
    if (v === null || v === undefined) return null;
    var s = String(v).trim();
    if (!s || s === 'nan' || s === 'NaN' || s === 'NaT' || s === 'None' || s === '<NA>') return null;
    return s;
  }
  var JUDGE_LABEL = {
    long: '看多',
    watch: '观察',
    avoid: '回避'
  };
  var MARKET_LABEL = { cn: 'CN · A 股', hk: 'HK · 港股', us: 'US · 美股' };
  var SOURCE_LABEL = {
    realtime: '实时行情',
    history: '历史行情',
    fundamentals: '基本面',
    macro: '宏观数据'
  };
  var MISSING_TEXT = {
    us10y: 'US10Y（美债 10 年期收益率）取不到 → 折现率调整未触发',
    gpr_percentile: 'GPR（地缘政治风险指数）分位取不到 → 地缘风险风控收紧未触发',
    gpr_index: 'GPR（地缘政治风险指数）取不到 → 地缘风险相关规则被跳过',
    eu_spread_bp: '法德国债利差取不到 → 欧元区尾部风险预警未触发',
    foreign_debt_high: '外债比例取不到 → 高外债行业排除规则被跳过'
  };

  var state = {
    demo: false,
    booted: false,
    health: null,
    sources: null,
    spec: null,
    result: null,
    taskId: null,
    running: false,
    pollTimer: null,
    view: 'overview',
    lastFocus: null,
    drawerCode: null,
    filters: { judgment: 'all', industry: '', keyword: '', sortKey: 'ticker', sortDir: 'asc' },
    reconnectTimer: null,
    // 单股攻防重研（独立于整轮选股任务的第二条任务链）
    attack: {
      code: null,
      taskId: null,
      timer: null,
      status: 'idle',
      result: null,
      message: ''
    }
  };

  var resolvedBase = null;
  var MOCK = window.MOCK_DATA || null;
  var bootWaiters = [];
  var pendingCode = null;

  /* ---------------------------------------------------------
     DOM / 工具
     --------------------------------------------------------- */
  function $(id) { return document.getElementById(id); }
  function q(sel, root) { return (root || document).querySelector(sel); }
  function qa(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  function esc(s) {
    if (s === null || s === undefined) return '';
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function isNum(v) { return typeof v === 'number' && isFinite(v); }
  function fmtNum(v, d) { return isNum(v) ? v.toFixed(d) : DASH; }
  function fmtPrice(v) { return fmtNum(v, 2); }
  function fmtPe(v) { return fmtNum(v, 1); }
  function fmtPct(v, d) { return isNum(v) ? (v * 100).toFixed(d === undefined ? 1 : d) + '%' : DASH; }
  function fmtVol(v) { return isNum(v) ? (v * 100).toFixed(2) + '%' : DASH; }
  function fmtConf(v) { return isNum(v) ? (v * 100).toFixed(1) + '%' : DASH; }

  function nowClock() {
    var d = new Date();
    function p(n) { return (n < 10 ? '0' : '') + n; }
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  function extractErrorMessage(payload, fallback) {
    if (payload && payload.error && payload.error.message) return payload.error.message;
    if (payload && payload.message) return payload.message;
    return fallback || '未知错误';
  }

  /* ---------------------------------------------------------
     API 层
     --------------------------------------------------------- */
  function buildUrl(path, base) {
    if (!base) return path;
    return base.replace(/\/+$/, '') + path;
  }

  function fetchJson(path, options) {
    var opts = options || {};
    var headers = { 'Accept': 'application/json' };
    if (opts.body) headers['Content-Type'] = 'application/json';
    var init = { method: opts.method || 'GET', headers: headers };
    // 看板是实时数据，GET 一律不走浏览器缓存，避免看到上一次的旧结果
    if ((opts.method || 'GET') === 'GET') init.cache = 'no-store';
    if (opts.body) init.body = typeof opts.body === 'string' ? opts.body : JSON.stringify(opts.body);

    var bases = resolvedBase === null ? API_CANDIDATES.slice() : [resolvedBase];
    var idx = 0;

    function attempt() {
      var base = bases[idx++];
      return fetch(buildUrl(path, base), init).then(function (res) {
        return res.text().then(function (txt) {
          var data = null;
          if (txt) { try { data = JSON.parse(txt); } catch (e) { data = null; } }
          if (!res.ok) {
            var err = new Error(extractErrorMessage(data, '请求失败（HTTP ' + res.status + '）'));
            err.status = res.status;
            err.code = (data && data.error && data.error.code) || null;
            err.isHttp = true;
            throw err;
          }
          if (resolvedBase === null) resolvedBase = base;
          return data;
        });
      }).catch(function (err) {
        // 尚未确定可用 base 时，404 视为「这里没有后端」，继续尝试下一个候选地址
        var probing = resolvedBase === null;
        if (err && err.isHttp && !(err.status === 404 && probing)) throw err;
        if (idx < bases.length) return attempt();
        if (err && err.isHttp) throw err;
        var net = new Error('无法连接后端服务（' + (err && err.message ? err.message : '网络错误') + '）');
        net.isNetwork = true;
        throw net;
      });
    }
    return attempt();
  }

  /* ---------------------------------------------------------
     连接状态 / 演示角标
     --------------------------------------------------------- */
  function setConn(kind, text) {
    var dot = $('conn-dot'), label = $('conn-text');
    if (!dot || !label) return;
    dot.className = 'dot ' + (kind === 'ok' ? 'dot-ok' : kind === 'err' ? 'dot-err' : kind === 'demo' ? 'dot-demo' : 'dot-idle');
    label.textContent = text;
  }

  function showMockBanner() {
    var el = $('mock-banner');
    if (!el) return;
    el.hidden = false;
    var hint = $('mock-retry-hint');
    if (hint) hint.textContent = '正在自动重连（每 5 秒一次）…';
  }
  function hideMockBanner() {
    var el = $('mock-banner');
    if (el) el.hidden = true;
  }

  /* 演示模式下自动重连：后端一起来就切回真实数据，不用手动点刷新 */
  function scheduleReconnect() {
    if (state.reconnectTimer) return;
    state.reconnectTimer = window.setTimeout(function () {
      state.reconnectTimer = null;
      if (!state.demo) return;
      fetchJson('/api/health').then(function () {
        // 后端恢复：整页重载一次，保证所有面板都换成真实数据
        window.location.reload();
      }).catch(function () {
        scheduleReconnect();
      });
    }, 5000);
  }

  /* ---------------------------------------------------------
     启动
     --------------------------------------------------------- */
  function boot() {
    return loadHealth().then(function () {
      return Promise.all([loadSources(), loadSpec(), loadLatest()]);
    }).then(function () {
      state.booted = true;
      var waiters = bootWaiters.slice();
      bootWaiters.length = 0;
      waiters.forEach(function (fn) { try { fn(); } catch (e) { /* 忽略单个回调异常 */ } });
      if (pendingCode) {
        var code = pendingCode;
        pendingCode = null;
        openDrawer(code);
      }
    });
  }
  function loadHealth() {
    return fetchJson('/api/health').then(function (data) {
      state.demo = false;
      state.health = data || null;
      setConn('ok', '后端已连接');
      hideMockBanner();
      renderHealth();
    }).catch(function () {
      state.demo = true;
      state.health = MOCK ? MOCK.health : null;
      setConn('demo', '演示数据');
      showMockBanner();
      renderHealth();
      scheduleReconnect();
    });
  }

  function loadSources() {
    if (state.demo) {
      state.sources = MOCK ? MOCK.sources : null;
      renderSources();
      renderAvailability();
      return Promise.resolve();
    }
    var host = $('sources-health');
    host.innerHTML = '<div class="state-inline">加载中…</div>';
    return fetchJson('/api/sources').then(function (data) {
      state.sources = data || null;
      renderSources();
      /* /api/spec 与 /api/sources 是并行请求，谁先返回不确定：
         这里补一次渲染，避免「数据源可用性」表停留在「未加载」占位。 */
      renderSpecSources();
      renderAvailability();
    }).catch(function (err) {
      host.innerHTML = '<div class="state-block state-error"><strong>数据源状态加载失败：</strong>' + esc(err.message) + '</div>';
      $('sources-summary').textContent = '';
      renderSpecSources();
      renderAvailability();
    });
  }

  function loadSpec() {
    if (state.demo) {
      state.spec = MOCK ? MOCK.spec : null;
      renderSpec();
      return Promise.resolve();
    }
    return fetchJson('/api/spec').then(function (data) {
      state.spec = data || null;
      renderSpec();
      // 规约晚到时，补渲染攻防态势视图的状态路由表
      if (state.view === 'attack') renderAttackRouting();
    }).catch(function (err) {
      $('spec-iron-rules').innerHTML = '<li class="state-block state-error"><strong>规约加载失败：</strong>' + esc(err.message) + '</li>';
    });
  }

  function loadLatest() {
    if (state.demo) {
      state.result = MOCK ? MOCK.result : null;
      state.taskId = (state.result && state.result.summary && state.result.summary.task_id) || 'mock-task-0001';
      renderResultViews();
      updateExportButton();
      return Promise.resolve();
    }
    $('results-loading').hidden = false;
    return fetchJson('/api/latest').then(function (data) {
      state.result = data || null;
      state.taskId = (data && data.summary && data.summary.task_id) || state.taskId;
      $('results-loading').hidden = true;
      renderResultViews();
      updateExportButton();
    }).catch(function (err) {
      $('results-loading').hidden = true;
      if (err.status === 404) {
        state.result = null;
        renderResultViews();
      } else {
        $('results-error').hidden = false;
        $('results-error').innerHTML = '<strong>结果加载失败：</strong>' + esc(err.message);
        $('results-table-wrap').hidden = true;
        $('results-empty').hidden = true;
      }
    });
  }

  /* ---------------------------------------------------------
     视图 1：总览
     --------------------------------------------------------- */
  function renderHealth() {
    var h = state.health;
    var host = $('status-grid');
    if (!h) { host.innerHTML = '<div class="state-block state-error"><strong>后端未连接：</strong>健康检查不可用，当前为演示数据。</div>'; return; }

    var llm = h.llm || {};
    var llmState, llmClass;
    if (!llm.configured) { llmState = '未配置'; llmClass = 'is-warn'; }
    else if (llm.reachable === false) { llmState = '已配置 · 不可达'; llmClass = 'is-err'; }
    else { llmState = '已配置 · 可达'; llmClass = 'is-ok'; }

    var svcOk = h.status === 'ok';
    var items = [
      { label: '服务状态', value: svcOk ? '正常' : String(h.status || '未知'), cls: svcOk ? 'is-ok' : 'is-warn', sub: 'version ' + esc(h.version || DASH) },
      { label: 'Python 运行时', value: esc(h.python || DASH), sub: '后端解释器版本' },
      { label: 'LLM 状态', value: llmState, cls: llmClass, sub: esc(llm.model || '未指定模型') + (isNum(llm.latency_ms) ? ' · ' + llm.latency_ms + ' ms' : '') },
      { label: '数据市场', value: MARKET_LABEL[h.market] || esc(h.market || DASH), sub: '默认市场' },
      { label: '行情日期', value: esc(h.market_date || DASH), sub: '最近交易日' }
    ];

    host.innerHTML = items.map(function (it) {
      return '<div class="status-item">' +
        '<span class="status-label">' + esc(it.label) + '</span>' +
        '<span class="status-value ' + (it.cls || '') + '">' + it.value + '</span>' +
        (it.sub ? '<span class="status-sub">' + it.sub + '</span>' : '') +
        '</div>';
    }).join('');

    var extra = $('status-extra');
    extra.innerHTML = '<div class="status-item" style="border:0;padding:0;background:transparent">' +
      '<span class="status-label">缓存目录</span>' +
      '<span class="status-value mono">' + esc(h.cache_dir || DASH) + '</span>' +
      '<span class="status-sub">结果与行情缓存落盘位置</span></div>';
  }

  function renderSources() {
    var s = state.sources;
    var host = $('sources-health');
    if (!s) { host.innerHTML = '<div class="state-inline">暂无数据源信息。</div>'; return; }

    var order = ['realtime', 'history', 'fundamentals', 'macro'];
    var summaryParts = [];
    host.innerHTML = order.map(function (key) {
      var list = Array.isArray(s[key]) ? s[key] : [];
      var ok = list.filter(function (x) { return x && x.available; }).length;
      summaryParts.push(SOURCE_LABEL[key] + ' ' + ok + '/' + list.length);
      var rows = list.length ? list.map(function (item) {
        var avail = !!item.available;
        return '<div class="source-row">' +
          '<span class="source-name">' + esc(item.name || DASH) + '</span>' +
          '<span class="source-state ' + (avail ? 'ok' : 'off') + '">' +
          '<span class="dot ' + (avail ? 'dot-ok' : 'dot-idle') + '" aria-hidden="true"></span>' +
          (avail ? '可用' : '不可用') + '</span></div>';
      }).join('') : '<div class="source-row"><span class="source-name">无通道</span></div>';

      return '<div class="source-card">' +
        '<div class="source-card-head"><span class="source-card-title">' + SOURCE_LABEL[key] + '</span>' +
        '<span class="source-card-count num">' + ok + '/' + list.length + ' 可用</span></div>' +
        rows + '</div>';
    }).join('');

    $('sources-summary').textContent = summaryParts.join(' · ');
  }

  function pickNote(notes, keywords) {
    for (var i = 0; i < notes.length; i++) {
      for (var k = 0; k < keywords.length; k++) {
        if (String(notes[i]).indexOf(keywords[k]) >= 0) return notes[i];
      }
    }
    return '';
  }

  function universeSize() {
    var res = state.result;
    if (res && res.summary && isNum(res.summary.universe)) return res.summary.universe;
    var notes = (res && res.screen && res.screen.notes) || [];
    for (var i = 0; i < notes.length; i++) {
      var m = String(notes[i]).match(/全市场[^\d]*([\d,]+)\s*只/);
      if (m) return parseInt(m[1].replace(/,/g, ''), 10);
    }
    return 5000;
  }

  /* 漏斗各层的「淘汰原因」归类关键词：按层顺序匹配，命中的备注归到该层 */
  var FUNNEL_REASON_RULES = [
    { label: '全市场候选池', keywords: ['全市场', '输入池', '候选池', 'Stage1 输入'] },
    { label: 'Stage1 量化粗筛', keywords: ['硬排除', 'Stage1', 'PE', '中位', '负债率', '商誉', 'IPO', '股息', 'FCF', 'ROE', '打分'] },
    { label: 'Stage2 宏观过滤', keywords: ['宏观', 'GPR', 'US10Y', 'Stage2', '行业', '利差', 'DOUGHCON', '哨兵', '校准'] },
    { label: 'Stage3 技术择时', keywords: ['Stage3', 'MA200', '资金', '剔除', '排除', 'GARCH', '波动', '放量'] },
    { label: 'Top N 深度尽调', keywords: ['Top N', '德尔菲', '深度尽调', '风险平价'] }
  ];

  function isDropReason(s) {
    return /排除|缺失|跳过|不可得|不可用|剔除|降级|回落|未配置|超时/.test(s);
  }

  /* 漏斗图里的分层说明只放一行，超长截断（完整内容在下方原因列表里） */
  function clipNote(s, max) {
    var t = String(s === null || s === undefined ? '' : s);
    return t.length > max ? t.slice(0, max - 1) + '…' : t;
  }

  function fmtThousands(v) {
    if (!isNum(v)) return DASH;
    return String(Math.round(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  function renderFunnel() {
    var host = $('funnel-chart');
    var notesHost = $('funnel-notes');
    var layersHost = $('funnel-layers');
    var res = state.result;
    if (!res) {
      window.QuantCharts.funnel(host, []);
      layersHost.innerHTML = '';
      notesHost.innerHTML = '<li>暂无筛选记录，先在运行台执行一次选股。</li>';
      return;
    }
    var screen = res.screen || {};
    var reports = res.reports || [];
    var notes = (screen.notes || []).map(function (n) { return String(n); });

    /* 把运行备注按关键词归类到各层 */
    var buckets = {};
    FUNNEL_REASON_RULES.forEach(function (r) { buckets[r.label] = []; });
    var rest = [];
    notes.forEach(function (n) {
      var placed = false;
      for (var i = 0; i < FUNNEL_REASON_RULES.length; i++) {
        var rule = FUNNEL_REASON_RULES[i];
        for (var k = 0; k < rule.keywords.length; k++) {
          if (n.indexOf(rule.keywords[k]) >= 0) {
            buckets[rule.label].push(n);
            placed = true;
            break;
          }
        }
        if (placed) break;
      }
      if (!placed) rest.push(n);
    });

    /* 每层摘要只从该层自己的备注里挑，避免串层 */
    function layerNote(label, keywords, fallback) {
      var picked = pickNote(buckets[label] || [], keywords);
      return clipNote(picked || fallback, 40);
    }

    var layers = [
      { label: '全市场候选池', value: universeSize(), note: layerNote('全市场候选池', ['全市场', '输入'], 'Stage1 输入池') },
      { label: 'Stage1 量化粗筛', value: screen.stage1 || 0, note: layerNote('Stage1 量化粗筛', ['硬排除', 'Stage1 输出'], 'PE/ROE/股息/FCF 打分') },
      { label: 'Stage2 宏观过滤', value: screen.stage2 || 0, note: layerNote('Stage2 宏观过滤', ['宏观指标缺失', 'GPR', 'Stage2 输出'], '宏观与行业限额') },
      { label: 'Stage3 技术择时', value: screen.stage3 || 0, note: layerNote('Stage3 技术择时', ['Stage3 前排除', '剔除', 'Stage3 输出'], 'MA200 / 资金流 / GARCH') },
      { label: 'Top N 深度尽调', value: reports.length, note: '德尔菲重研（15 研究 + 10 投票）+ 风险平价配置' }
    ];

    window.QuantCharts.funnel(host, layers);

    /* 每层原因：最多 3 条，其余折叠 */
    layersHost.innerHTML = layers.map(function (L) {
      var reasons = buckets[L.label] || [];
      if (!reasons.length) {
        return '<div class="funnel-layer"><div class="funnel-layer-head">' +
          '<span class="funnel-layer-title">' + esc(L.label) + '</span>' +
          '<span class="funnel-layer-count">' + esc(L.note) + '</span></div>' +
          '<p class="dsection-note">本层没有单独的淘汰备注。</p></div>';
      }
      var shown = reasons.slice(0, 3);
      var hidden = reasons.slice(3);
      var html = '<div class="funnel-layer"><div class="funnel-layer-head">' +
        '<span class="funnel-layer-title">' + esc(L.label) + '</span>' +
        '<span class="funnel-layer-count">' + esc(L.note) + ' · ' + reasons.length + ' 条</span></div>' +
        '<ul class="funnel-reasons">' +
        shown.map(function (r) {
          return '<li' + (isDropReason(r) ? ' class="is-drop"' : '') + '>' + esc(r) + '</li>';
        }).join('') + '</ul>';
      if (hidden.length) {
        html += '<details class="funnel-more"><summary>还有 ' + hidden.length + ' 条</summary>' +
          '<ul class="funnel-reasons">' +
          hidden.map(function (r) {
            return '<li' + (isDropReason(r) ? ' class="is-drop"' : '') + '>' + esc(r) + '</li>';
          }).join('') + '</ul></details>';
      }
      html += '</div>';
      return html;
    }).join('');

    notesHost.innerHTML = rest.length
      ? rest.map(function (n) {
          return '<li' + (isDropReason(n) ? ' class="is-drop"' : '') + '>' + esc(n) + '</li>';
        }).join('')
      : '';
  }

  function renderKpi() {
    var host = $('kpi-cards');
    var res = state.result;
    if (!res) {
      host.innerHTML = '<div class="state-inline">暂无结果数据。</div>';
      $('kpi-note').textContent = '';
      return;
    }
    var reports = res.reports || [];
    function avg(pick) {
      var vals = reports.map(pick).filter(isNum);
      if (!vals.length) return null;
      return vals.reduce(function (a, b) { return a + b; }, 0) / vals.length;
    }
    var cards = [
      { label: '候选池规模', value: fmtThousands(universeSize()), sub: 'Stage1 输入（全市场）' },
      { label: '入选数量', value: String(reports.length), sub: 'Stage3 → Top N 输出', primary: true },
      { label: '平均 PE', value: fmtPe(avg(function (r) { return r.metrics && r.metrics.pe_ttm; })), sub: 'PE(TTM) 均值' },
      { label: '平均 3 年 ROE', value: fmtPct(avg(function (r) { return r.metrics && r.metrics.roe_3yr; }), 1), sub: '盈利能力均值' },
      { label: '平均 GARCH 日波动率', value: fmtVol(avg(function (r) { return r.metrics && r.metrics.garch_vol_forecast; })), sub: '阈值 5%（防暴雷）' },
      { label: '平均置信度', value: fmtConf(avg(function (r) { return r.final_confidence; })), sub: '已按数据完整度折减', primary: true },
      { label: '平均数据完整度', value: fmtPct(avg(function (r) { return r.data_quality && r.data_quality.completeness; }), 0), sub: '关键字段加权覆盖率' }
    ];
    host.innerHTML = cards.map(function (c) {
      return '<div class="kpi-card' + (c.primary ? ' is-primary' : '') + '">' +
        '<div class="kpi-label">' + esc(c.label) + '</div>' +
        '<div class="kpi-value">' + esc(c.value) + '</div>' +
        '<div class="kpi-sub">' + esc(c.sub) + '</div></div>';
    }).join('');
    $('kpi-note').textContent = reports.length ? reports.length + ' 只标的' : '';
  }

  function renderAllocations() {
    var host = $('allocation-chart');
    var res = state.result;
    if (!res || !(res.allocations || []).length) {
      window.QuantCharts.allocations(host, []);
      $('alloc-note').textContent = '';
      return;
    }
    var nameMap = {};
    (res.reports || []).forEach(function (r) { nameMap[r.ticker] = r.name; });
    var rows = res.allocations.map(function (a) {
      return {
        ticker: a.ticker,
        name: nameMap[a.ticker] || '',
        weight: a.weight,
        vol: a.expected_volatility,
        contribution: a.risk_parity_contribution
      };
    });
    window.QuantCharts.allocations(host, rows);
    var total = rows.reduce(function (s, r) { return s + (isNum(r.weight) ? r.weight : 0); }, 0);
    $('alloc-note').textContent = '权重合计 ' + fmtPct(total, 1) + ' · 权重 ∝ 1/波动率';
  }

  /* ---------------------------------------------------------
     视图 2：选股结果
     --------------------------------------------------------- */
  function reportRows() {
    var res = state.result;
    if (!res || !Array.isArray(res.reports)) return [];
    var weightMap = {}, volMap = {};
    (res.allocations || []).forEach(function (a) {
      weightMap[a.ticker] = a.weight;
      volMap[a.ticker] = a.expected_volatility;
    });
    return res.reports.map(function (r) {
      var m = r.metrics || {};
      return {
        ticker: r.ticker,
        name: cleanText(r.name) || DASH,
        price: m.price,
        pe: m.pe_ttm,
        pb: m.pb,
        debt: m.debt_ratio,
        roe: m.roe_3yr,
        garch: m.garch_vol_forecast,
        industry: cleanText(m.sw_l1) || cleanText(m.industry) || DASH,
        judgment: cleanText(r.direction || r.final_judgment),
        confidence: r.final_confidence,
        quality: r.data_quality ? r.data_quality.completeness : null,
        buyLow: r.buy_zone ? r.buy_zone.low : null,
        buyHigh: r.buy_zone ? r.buy_zone.high : null,
        sellLow: r.sell_zone ? r.sell_zone.low : null,
        sellHigh: r.sell_zone ? r.sell_zone.high : null,
        stop: r.stop_loss,
        weight: isNum(weightMap[r.ticker]) ? weightMap[r.ticker] : null,
        vol: isNum(volMap[r.ticker]) ? volMap[r.ticker] : null,
        raw: r
      };
    });
  }

  var SORT_VALUE = {
    ticker: function (r) { return r.ticker; },
    name: function (r) { return r.name; },
    price: function (r) { return r.price; },
    pe: function (r) { return r.pe; },
    pb: function (r) { return r.pb; },
    debt: function (r) { return r.debt; },
    roe: function (r) { return r.roe; },
    garch: function (r) { return r.garch; },
    industry: function (r) { return r.industry; },
    judgment: function (r) { return r.judgment; },
    confidence: function (r) { return r.confidence; },
    quality: function (r) { return r.quality; },
    buy: function (r) { return r.buyLow; },
    stop: function (r) { return r.stop; },
    weight: function (r) { return r.weight; }
  };
  var NUMERIC_SORTS = ['price', 'pe', 'pb', 'debt', 'roe', 'garch', 'confidence', 'quality', 'buy', 'stop', 'weight'];

  function filteredRows() {
    var f = state.filters;
    var rows = reportRows().filter(function (r) {
      if (f.judgment !== 'all' && r.judgment !== f.judgment) return false;
      if (f.industry && r.industry !== f.industry) return false;
      if (f.keyword) {
        var kw = f.keyword.toLowerCase();
        if (String(r.ticker).toLowerCase().indexOf(kw) < 0 && String(r.name).toLowerCase().indexOf(kw) < 0) return false;
      }
      return true;
    });

    var pick = SORT_VALUE[f.sortKey] || SORT_VALUE.ticker;
    var numeric = NUMERIC_SORTS.indexOf(f.sortKey) >= 0;
    var dir = f.sortDir === 'desc' ? -1 : 1;
    rows.sort(function (a, b) {
      var va = pick(a), vb = pick(b);
      if (numeric) {
        var na = isNum(va) ? va : -Infinity;
        var nb = isNum(vb) ? vb : -Infinity;
        if (na === nb) return String(a.ticker).localeCompare(String(b.ticker));
        return (na - nb) * dir;
      }
      var sa = String(va === null || va === undefined ? '' : va);
      var sb = String(vb === null || vb === undefined ? '' : vb);
      if (sa === sb) return String(a.ticker).localeCompare(String(b.ticker));
      return (sa < sb ? -1 : 1) * dir;
    });
    return rows;
  }

  function confidenceCell(v) {
    if (!isNum(v)) return '<span class="conf-num">' + DASH + '</span>';
    var cls = v >= 0.6 ? '' : (v >= 0.4 ? 'is-mid' : 'is-low');
    var pct = (v * 100).toFixed(1);
    return '<div class="conf" title="置信度 ' + pct + '%">' +
      '<span class="conf-track"><span class="conf-fill ' + cls + '" style="width:' +
      Math.max(3, Math.min(100, v * 100)).toFixed(1) + '%"></span></span>' +
      '<span class="conf-num">' + pct + '%</span></div>';
  }

  function renderTable() {
    var tbody = $('results-tbody');
    var wrap = $('results-table-wrap');
    var empty = $('results-empty');
    var errBox = $('results-error');
    var all = reportRows();

    if (!state.result) {
      wrap.hidden = true;
      empty.hidden = false;
      errBox.hidden = true;
      empty.innerHTML = '<p><strong>暂无选股结果。</strong></p><p>切到「运行台」点击「开始选股」后，本页会自动填充 Top N 明细。</p>';
      $('results-meta').textContent = '';
      return;
    }

    errBox.hidden = true;

    var industries = [];
    all.forEach(function (r) {
      if (r.industry && industries.indexOf(r.industry) < 0) industries.push(r.industry);
    });
    var sel = $('industry-filter');
    var cur = sel.value;
    sel.innerHTML = '<option value="">全部行业</option>' + industries.map(function (i) {
      return '<option value="' + esc(i) + '">' + esc(i) + '</option>';
    }).join('');
    sel.value = industries.indexOf(cur) >= 0 ? cur : '';

    var rows = filteredRows();
    if (!rows.length) {
      wrap.hidden = true;
      empty.hidden = false;
      empty.innerHTML = all.length
        ? '<p><strong>没有符合筛选条件的标的。</strong></p><p>共 ' + all.length + ' 只结果，请放宽结论 / 行业 / 关键词筛选。</p>'
        : '<p><strong>结果为空。</strong></p><p>后端返回了结果，但没有报告条目。</p>';
    } else {
      empty.hidden = true;
      wrap.hidden = false;
      tbody.innerHTML = rows.map(function (r) {
        var buyTxt = (isNum(r.buyLow) && isNum(r.buyHigh)) ? r.buyLow.toFixed(2) + '–' + r.buyHigh.toFixed(2) : DASH;
        var stopTxt = isNum(r.stop) ? '<span class="down">' + r.stop.toFixed(2) + '</span>' : DASH;
        var judgeCls = 'judgment-' + (JUDGE_LABEL[r.judgment] ? esc(r.judgment) : 'unknown');
        return '<tr tabindex="0" data-code="' + esc(r.ticker) + '"' + (r.ticker === state.drawerCode ? ' class="is-active"' : '') + '>' +
          '<td class="col-ticker">' + esc(r.ticker) + '</td>' +
          '<td class="col-name">' + esc(r.name) + '</td>' +
          '<td class="num col-price">' + fmtPrice(r.price) + '</td>' +
          '<td class="num col-pe">' + fmtPe(r.pe) + '</td>' +
          '<td class="num col-pb">' + fmtNum(r.pb, 2) + '</td>' +
          '<td class="num col-debt">' + fmtPct(r.debt, 1) + '</td>' +
          '<td class="num col-roe">' + fmtPct(r.roe, 1) + '</td>' +
          '<td class="num col-garch">' + fmtVol(r.garch) + '</td>' +
          '<td class="col-industry">' + esc(r.industry) + '</td>' +
          '<td class="col-judge"><span class="badge ' + judgeCls + '">' + esc(JUDGE_LABEL[r.judgment] || r.judgment || DASH) + '</span></td>' +
          '<td class="col-conf">' + confidenceCell(r.confidence) + '</td>' +
          '<td class="num col-quality">' + (isNum(r.quality) ? (r.quality * 100).toFixed(0) + '%' : DASH) + '</td>' +
          '<td class="num col-buy">' + buyTxt + '</td>' +
          '<td class="num col-stop">' + stopTxt + '</td>' +
          '<td class="num col-weight">' + (isNum(r.weight) ? (r.weight * 100).toFixed(1) + '%' : DASH) + '</td>' +
          '</tr>';
      }).join('');
    }

    $('results-meta').textContent = '显示 ' + rows.length + ' / ' + all.length + ' 只';
    qa('#results-table thead th[data-sort]').forEach(function (th) {
      var key = th.getAttribute('data-sort');
      var active = key === state.filters.sortKey;
      th.setAttribute('aria-sort', active ? (state.filters.sortDir === 'asc' ? 'ascending' : 'descending') : 'none');
      th.classList.toggle('is-sorted', active);
      var ind = q('.sort-ind', th);
      if (ind) ind.textContent = active ? (state.filters.sortDir === 'asc' ? '▲' : '▼') : '↕';
    });
  }

  function renderResultViews() {
    renderFunnel();
    renderKpi();
    renderAllocations();
    renderTable();
    renderGaps();
    renderAvailability();
    renderOverviewStats();
    // 结果到达后，攻防态势视图的选股下拉与路由表要跟着刷新
    // （视图可能在 /api/latest 之前就已经渲染过了）。
    renderAttackPicker();
    if (state.view === 'attack') {
      renderAttackRouting();
      if (state.attack.result) renderAttackResult(state.attack.result);
    }
  }

  /* ---------------------------------------------------------
     视图：攻防态势（市场状态 · 风险预算 · 对冲 · 席位契约）
     --------------------------------------------------------- */
  var ATTACK_RULES = [
    'regime_state 由确定性引擎算出（ERP + 趋势 + 波动率三票 + 否决升级 + 2 日滞回），LLM 不得改写。',
    '攻/防包按 regime 切换：全攻只跑进攻包（serenity/leopold/livermore），全守只跑防守包（buffett/munger/graham），两个谨慎态两包都跑并按权重合成。',
    '缠论是共享席：两包都在场，任何状态下都持一票否决权（结构不成立可否决全场）。',
    '整条漏斗（Stage1/2/3）按 regime 切换两套阈值：进攻态放宽估值与财务风险阈值，防守态收紧。',
    '筛子阈值、风险预算、对冲比例全部来自 config/agent_spec.yaml；LLM 只能在给定区间内收紧，不能放宽。',
    '任何 bullish / long 结论必须同时给出 stop_loss 与非空 invalidation，否则 confidence=0。',
    '拥挤度规则：60 日涨幅 > 100% 或换手率分位 > 95% → 降权或剔除。',
    '零票时输出「不可判定（无人投票）」，不得伪装成「观察」。'
  ];

  var ATTACK_STATE_TEXT = {
    OFFENSIVE: '全攻',
    CAUTIOUS_OFFENSIVE: '谨慎进攻',
    CAUTIOUS_DEFENSIVE: '谨慎防守',
    DEFENSIVE: '全守'
  };

  function attackIsOffensive(state) {
    return state === 'OFFENSIVE' || state === 'CAUTIOUS_OFFENSIVE';
  }

  function renderOverviewStats() {
    var host = $('overview-stats');
    if (!host) return;
    var regime = window.QuantRegime && window.QuantRegime.state;
    var unavailable = !regime || regime.available === false || !regime.state;
    var regimeState = unavailable ? 'UNAVAILABLE' : regime.state;
    var screen = (state.result && state.result.screen) || {};
    var alloc = (state.result && state.result.allocations) || [];
    var reports = (state.result && state.result.reports) || [];
    var offensive = !unavailable && attackIsOffensive(regimeState);

    var cards = [
      {
        label: '市场状态',
        value: unavailable ? '市场状态不可得' : (ATTACK_STATE_TEXT[regimeState] || regimeState),
        sub: unavailable ? ((regime && regime.error) || '指数或宏观信号缺失') : regimeState,
        tone: unavailable ? '' : (offensive ? 'offense' : 'defense')
      },
      {
        label: '筛选漏斗',
        value: String(screen.stage3 != null ? screen.stage3 : DASH),
        sub: 'Stage3 保留 / Stage1 ' + (screen.stage1 != null ? screen.stage1 : DASH)
      },
      {
        label: '选股结论',
        value: String(reports.length),
        sub: '份报告 · ' + (screen.codes ? screen.codes.length : 0) + ' 只候选'
      },
      {
        label: '组合权重',
        value: alloc.length ? fmtPct(alloc.reduce(function (sum, a) { return sum + Number(a.weight || 0); }, 0), 0) : DASH,
        sub: alloc.length + ' 只 · 风险平价'
      }
    ];

    host.innerHTML = cards.map(function (card) {
      return '<div class="ds-stat' + (card.tone ? ' is-' + card.tone : '') + '">' +
        '<span class="ds-stat-label">' + esc(card.label) + '</span>' +
        '<span class="ds-stat-value">' + esc(card.value) + '</span>' +
        '<span class="ds-stat-sub">' + esc(card.sub) + '</span>' +
        '</div>';
    }).join('');
  }

  function renderAttackState() {
    var host = $('attack-state');
    if (!host) return;
    var data = window.QuantRegime && window.QuantRegime.state;
    if (!data || data.available === false || !data.state) {
      host.innerHTML = '<div class="ds-empty"><b>市场状态不可得</b>' +
        '<span>' + esc((data && data.error) || '后端未连接或探测失败，需恢复三票行情或人工指定状态后再运行。') + '</span></div>';
      return;
    }
    var regimeState = data.state;
    var offensive = attackIsOffensive(regimeState);
    var votes = data.votes || [];
    var voteHtml = votes.length ? votes.map(function (vote) {
      var dir = vote.direction || 'neutral';
      var cls = dir === 'offense' ? ' is-offense' : (dir === 'defense' ? ' is-defense' : '');
      var label = { erp: 'ERP 风险溢价', trend: '趋势', vol: '波动率' }[vote.signal_type] || vote.signal_type;
      var dirText = { offense: '偏进攻', defense: '偏防守', neutral: '中性' }[dir] || dir;
      return '<span class="ds-vote' + cls + '">' + esc(label) + ' <b>' + esc(dirText) +
        '</b> · ' + esc(fmtNum(vote.value, 3)) + '</span>';
    }).join('') : '<span class="ds-vote">三票不可得</span>';

    host.innerHTML =
      '<div class="ds-stat' + (offensive ? ' is-offense' : ' is-defense') + '">' +
        '<span class="ds-stat-label">当前状态</span>' +
        '<span class="ds-stat-value is-lg">' + esc(ATTACK_STATE_TEXT[regimeState] || regimeState) + '</span>' +
        '<span class="ds-stat-sub">' + esc(regimeState) + ' · ' +
          esc(data.date || '') + '</span>' +
      '</div>' +
      '<div class="ds-stat">' +
        '<span class="ds-stat-label">判定说明</span>' +
        '<span class="ds-stat-value" style="font-size:15px">' +
          esc(data.veto_triggered ? '波动率否决升级'
            : (data.hysteresis_pending ? '新状态待确认（2 日滞回）' : '三票多数')) +
        '</span>' +
        '<span class="ds-stat-sub">确定性计算，LLM 不可改写</span>' +
      '</div>' +
      '<div class="ds-stat" style="grid-column:1/-1">' +
        '<span class="ds-stat-label">三票明细</span>' +
        '<div class="ds-vote-row">' + voteHtml + '</div>' +
      '</div>';
  }

  function renderAttackBudget() {
    var host = $('attack-budget');
    var hedgeHost = $('attack-hedge');
    if (!host || !hedgeHost) return;
    var data = window.QuantRegime && window.QuantRegime.state;
    var budget = data && data.risk_budget;
    var hedge = data && data.hedge_plan;
    if (!budget) {
      host.innerHTML = '<div class="ds-empty"><b>风险预算不可得</b><span>规约缺失或后端未连接。</span></div>';
      hedgeHost.innerHTML = '';
      return;
    }
    var eq = Number(budget.equity_risk || 0);
    var bond = Number(budget.bond_cash_risk || 0);
    var hedgePct = Number(budget.hedge_budget || 0);
    host.innerHTML =
      '<div class="ds-budget-bar">' +
        '<span class="ds-budget-seg equity" style="width:' + (eq * 100).toFixed(1) + '%"></span>' +
        '<span class="ds-budget-seg bond" style="width:' + (bond * 100).toFixed(1) + '%"></span>' +
        '<span class="ds-budget-seg hedge" style="width:' + (hedgePct * 100).toFixed(1) + '%"></span>' +
      '</div>' +
      '<div class="ds-budget-legend">' +
        '<span><i style="background:var(--primary)"></i>股票风险 ' + fmtPct(eq, 0) + '</span>' +
        '<span><i style="background:#4b5a74"></i>债券现金 ' + fmtPct(bond, 0) + '</span>' +
        '<span><i style="background:var(--warn)"></i>对冲预算 ' + fmtPct(hedgePct, 0) + '</span>' +
      '</div>';
    if (hedge) {
      hedgeHost.innerHTML =
        '<div class="ds-cell-label" style="display:block;margin-bottom:6px">对冲方案</div>' +
        '<div class="ds-regime-state" style="font-size:15px">' + esc((hedge.instruments || []).join(' + ') || '—') + '</div>' +
        '<div class="ds-regime-meta">比例 ' + fmtPct(hedge.hedge_ratio, 0) +
          ' · 预估成本 ' + fmtPct(hedge.estimated_cost, 2) +
          (hedge.gate_triggered ? ' · 已触发闸门' : '') + '</div>' +
        '<div class="ds-regime-meta" style="margin-top:4px;line-height:1.5">' + esc(hedge.rationale || '') + '</div>';
    } else {
      hedgeHost.innerHTML = '<div class="ds-empty">对冲方案不可得</div>';
    }
  }

  function renderAttackRouting() {
    var host = $('attack-routing-body');
    if (!host) return;
    var routing = (state.spec && state.spec.seat_routing) || {};
    var keys = ['OFFENSIVE', 'CAUTIOUS_OFFENSIVE', 'CAUTIOUS_DEFENSIVE', 'DEFENSIVE'];
    if (!keys.length || !routing.OFFENSIVE) {
      host.innerHTML = '<tr><td colspan="5" class="state-block">状态路由表不可得（规约未加载）。</td></tr>';
      return;
    }
    var current = (window.QuantRegime && window.QuantRegime.state &&
      window.QuantRegime.state.state) || '';
    host.innerHTML = keys.map(function (key) {
      var row = routing[key] || {};
      var off = row.offensive || {};
      var def = row.defensive || {};
      var shared = row.shared || {};
      var mark = key === current ? ' <span class="ds-badge offense">当前</span>' : '';
      var offW = Number(off.weight || 0);
      var defW = Number(def.weight || 0);
      var active = [];
      if (offW > 0) active = active.concat(off.seats || []);
      if (defW > 0) active = active.concat(def.seats || []);
      active = active.concat(shared.seats || []);
      return '<tr><td>' + esc(key) + mark + '</td>' +
        '<td class="num">' + esc(fmtPct(offW, 0)) + '</td>' +
        '<td class="num">' + esc(fmtPct(defW, 0)) + '</td>' +
        '<td class="num">' + esc(fmtPct(shared.weight, 0)) + '</td>' +
        '<td>' + (active.length ? esc(active.join(' / ')) : '—') + '</td></tr>';
    }).join('');
  }

  var PACK_META = {
    offensive: { label: '进攻包', cls: 'is-offense', badge: '进攻席' },
    defensive: { label: '防守包', cls: 'is-defense', badge: '防守席' },
    shared: { label: '共享席', cls: 'is-shared', badge: '结构否决席' }
  };

  function renderAttackSeats(seats) {
    var host = $('attack-seats');
    if (!host) return;
    if (!seats || !seats.length) {
      host.innerHTML = '<div class="ds-empty"><b>席位契约不可得</b><span>后端未连接或 config/seats/*.md 读取失败。</span></div>';
      return;
    }
    var current = (window.QuantRegime && window.QuantRegime.state &&
      window.QuantRegime.state.state) || 'DEFENSIVE';
    var order = ['offensive', 'defensive', 'shared'];
    var grouped = {};
    order.forEach(function (p) { grouped[p] = []; });
    seats.forEach(function (seat) {
      var key = grouped[seat.pack] ? seat.pack : 'shared';
      grouped[key].push(seat);
    });

    var html = order.map(function (pack) {
      var list = grouped[pack] || [];
      if (!list.length) return '';
      var meta = PACK_META[pack];
      var head = '<div class="ds-pack-head ' + meta.cls + '">' +
        '<span>' + esc(meta.label) + '</span>' +
        '<span class="ds-regime-meta">' + esc(list.map(function (s) { return s.seat_id; }).join(' / ')) +
        '</span></div>';
      var cards = list.map(function (seat) {
        var constraint = (seat.regime_constraints || {})[current] || {};
        var dirs = (constraint.allow_direction || []).join(' / ') || '—';
        var cap = constraint.confidence_cap;
        var isVeto = seat.veto_power === true;
        var badge = isVeto ? meta.badge : meta.label.replace('包', '席');
        var method = String(seat.method || '')
          .replace(/\*\*/g, '')
          .replace(/`/g, '')
          .replace(/^\s*\d+\.\s*/gm, '')
          .replace(/\[([^\]]{2,10})\]\s*/g, '[$1] ');
        var failure = String(seat.failure_modes || '').replace(/\*\*/g, '').replace(/`/g, '');
        var require = (constraint.require_evidence || []).join('、');
        return '<div class="ds-seat ' + meta.cls + '">' +
          '<div class="ds-seat-head">' +
            '<span><span class="ds-seat-id">' + esc(seat.seat_id) + '</span> ' +
              '<span class="ds-seat-name">' + esc(seat.display_name) + '</span></span>' +
            '<span class="ds-badge ' + (isVeto ? 'offense' : 'info') + '">' + esc(badge) + '</span>' +
          '</div>' +
          '<div class="ds-seat-body">' +
            '<div class="ds-seat-ev">周期 <b>' + esc(seat.horizon) + '</b> · 当前状态允许方向 <b>' + esc(dirs) +
              '</b> · 置信度上限 <b>' + esc(cap == null ? '—' : fmtPct(cap, 0)) + '</b>' +
              (require ? ' · 必需证据 <b>' + esc(require) + '</b>' : '') + '</div>' +
            '<div class="ds-seat-ev"><b>方法</b> ' + esc(method.slice(0, 320)) + (method.length > 320 ? '…' : '') + '</div>' +
            (seat.failure_modes ? '<div class="ds-seat-ev"><b>失败模式</b> ' +
              esc(failure.slice(0, 220)) + '</div>' : '') +
          '</div>' +
        '</div>';
      }).join('');
      return head + cards;
    }).join('');

    html += '<div class="ds-empty" style="grid-column:1/-1;padding:12px">' +
      '<span>攻/防包按行情切换：全攻只跑进攻包，全守只跑防守包，两个谨慎态两包都跑并按权重合成；' +
      '缠论作为共享席两包都在场，任何状态下都持一票否决权。</span>' +
      '</div>';
    host.innerHTML = html;
  }

  /* ---------------------------------------------------------
     攻/防仪表盘：状态位置 · 三票强度 · 攻/防包权重 · 状态时间线
     --------------------------------------------------------- */
  var DASH_STATE_ORDER = [
    { key: 'OFFENSIVE', label: '全攻', cls: 'is-offense' },
    { key: 'CAUTIOUS_OFFENSIVE', label: '谨慎进攻', cls: 'is-offense' },
    { key: 'CAUTIOUS_DEFENSIVE', label: '谨慎防守', cls: 'is-defense' },
    { key: 'DEFENSIVE', label: '全守', cls: 'is-defense' }
  ];
  var DASH_SIGNAL_NAME = { erp: 'ERP 估值', trend: '趋势', vol: '波动率' };

  function renderAttackDash() {
    var host = $('attack-dash');
    if (!host) return;
    var r = (window.QuantRegime && window.QuantRegime.state) || null;
    if (!r || !r.available) {
      host.innerHTML = '<div class="ds-empty"><b>市场状态不可得</b><span>状态探测失败，已回退全守</span></div>';
      return;
    }

    // —— 1) 状态位置刻度 ——
    var currentKey = r.state || 'DEFENSIVE';
    var scale = DASH_STATE_ORDER.map(function (s) {
      var cls = s.cls + (s.key === currentKey ? ' is-current' : '');
      var mark = s.key === currentKey ? '<b>当前</b>' : '';
      return '<div class="ds-dash-scale-item ' + cls + '">' + esc(s.label) + mark + '</div>';
    }).join('');

    var flags = [];
    if (r.veto_triggered) flags.push('<span class="ds-badge warn">波动率否决升级</span>');
    if (r.hysteresis_pending) flags.push('<span class="ds-badge warn">滞回待确认</span>');
    if (r.raw_state && r.raw_state !== currentKey) {
      flags.push('<span class="ds-badge">原始态 ' + esc(r.raw_state) + '</span>');
    }
    var hist = r.history || {};
    if (hist.pending_state) {
      flags.push('<span class="ds-badge warn">候选 ' + esc(hist.pending_state) +
        '（' + esc(hist.pending_count) + '/' + esc(2) + ' 日）</span>');
    }

    // —— 2) 三票强度 ——
    var votes = (r.votes || []).map(function (v) {
      var th = v.thresholds || {};
      var thText = '';
      if (th.unit === 'z') {
        thText = 'z=' + fmtNum(v.value, 2) + '（防守 ' + fmtNum(th.defense, 2) +
          ' / 进攻 ' + fmtNum(th.offense, 2) + '）';
      } else if (th.unit === 'relative_to_slow_ma') {
        thText = '偏离慢均线 ' + fmtPct(v.value, 2) + '（±' + fmtPct(th.band, 0) + ' 满档）';
      } else if (th.unit === 'ratio_short_over_long') {
        thText = '短/长波动比 ' + fmtNum(v.value, 2) + '（防守 ' + fmtNum(th.defense, 2) +
          ' / 进攻 ' + fmtNum(th.offense, 2) + '）';
      } else {
        thText = fmtNum(v.value, 3);
      }
      var dir = v.direction || 'neutral';
      var dirCls = dir === 'offense' ? 'is-offense' : (dir === 'defense' ? 'is-defense' : '');
      var gauge = window.QuantRegime && window.QuantRegime.renderStrengthBar
        ? window.QuantRegime.renderStrengthBar(v) : '';
      return '<div class="ds-dash-signal">' +
        '<span class="ds-dash-signal-name">' + esc(DASH_SIGNAL_NAME[v.signal_type] || v.signal_type) + '</span>' +
        '<span class="ds-badge ' + dirCls + '">' +
          esc(window.QuantRegime ? window.QuantRegime.directionLabel(dir) : dir) + '</span>' +
        gauge +
        '<span class="ds-dash-signal-meta">' + esc(thText) + '</span>' +
        '</div>';
    }).join('');

    // —— 3) 攻/防包权重 ——
    var routing = r.routing || {};
    var off = routing.offensive || {};
    var def = routing.defensive || {};
    var shared = routing.shared || {};
    function packRow(label, weight, cls, members) {
      var w = Math.max(0, Math.min(100, (Number(weight) || 0) * 100));
      var active = (Number(weight) || 0) > 0;
      return '<div class="ds-dash-pack' + (active ? ' is-active' : '') + '">' +
        '<span class="ds-dash-pack-name ' + (cls || '') + '">' + esc(label) + '</span>' +
        '<span class="ds-dash-pack-track"><i class="' + (cls || '') + '" style="width:' + w.toFixed(0) + '%"></i></span>' +
        '<b>' + esc(fmtPct(weight, 0)) + '</b>' +
        '<span class="ds-dash-pack-meta">' +
          esc((members || []).join(' · ') || '—') +
          (active ? '' : '（不参与投票）') + '</span>' +
        '</div>';
    }
    var packs = packRow('进攻包', off.weight, 'is-offense', off.seats) +
      packRow('防守包', def.weight, 'is-defense', def.seats) +
      packRow('共享席', shared.weight, 'is-shared', shared.seats);

    // —— 4) 状态时间线 ——
    var daily = (hist.daily || []);
    var timeline = '<div class="ds-dash-timeline">';
    if (daily.length < 2) {
      timeline += '<div class="ds-empty" style="padding:10px"><span>状态时间线需要至少 2 个交易日的记录</span></div>';
    } else {
      var toneOf = {
        OFFENSIVE: 'is-offense', CAUTIOUS_OFFENSIVE: 'is-offense',
        CAUTIOUS_DEFENSIVE: 'is-defense', DEFENSIVE: 'is-defense'
      };
      var cells = daily.map(function (d) {
        var cls = toneOf[d.state] || '';
        var title = esc(d.date) + ' · ' + esc(d.state) +
          (d.raw_state && d.raw_state !== d.state ? '（原始 ' + esc(d.raw_state) + '）' : '');
        return '<i class="' + cls + '" title="' + title + '"></i>';
      }).join('');
      var first = daily[0].date, last = daily[daily.length - 1].date;
      timeline += '<div class="ds-dash-timeline-strip">' + cells + '</div>' +
        '<div class="ds-dash-timeline-axis"><span>' + esc(first) + '</span>' +
        '<span>' + esc(daily.length) + ' 个交易日</span>' +
        '<span>' + esc(last) + '</span></div>';
    }
    timeline += '</div>';

    host.innerHTML =
      '<div class="ds-dash-head">' +
        '<div class="ds-dash-state ' + (currentKey === 'OFFENSIVE' || currentKey === 'CAUTIOUS_OFFENSIVE' ? 'is-offense' : 'is-defense') + '">' +
          '<span class="ds-dash-state-label">' +
            esc((DASH_STATE_ORDER.filter(function (s) { return s.key === currentKey; })[0] || {}).label || currentKey) +
          '</span>' +
          '<span class="ds-dash-state-key">' + esc(currentKey) + '</span>' +
        '</div>' +
        '<div class="ds-dash-flags">' + (flags.join('') || '<span class="ds-regime-meta">无否决 / 无滞回待确认</span>') + '</div>' +
        '<div class="ds-dash-scale">' + scale + '</div>' +
      '</div>' +
      '<div class="ds-dash-cols">' +
        '<div class="ds-dash-col"><h4>三票强度</h4>' + (votes || '<div class="ds-empty">三票不可得</div>') +
          '<p class="ds-dash-note">强度为引擎自设的归一化标尺（0 极防守 → 1 极进攻）；' +
          '外部机构多用「历史分位」标尺，尚未对齐。</p></div>' +
        '<div class="ds-dash-col"><h4>攻/防包权重</h4>' + packs + '</div>' +
        '<div class="ds-dash-col ds-dash-col-wide"><h4>状态切换时间线</h4>' + timeline + '</div>' +
      '</div>';
  }

  function renderAttackRules() {
    var host = $('attack-rules');
    if (!host) return;
    host.innerHTML = ATTACK_RULES.map(function (rule) {
      return '<li>' + esc(rule) + '</li>';
    }).join('');
  }

  function loadSeats() {
    var host = $('attack-seats');
    if (state.demo) {
      renderAttackSeats([]);
      return Promise.resolve();
    }
    return fetchJson('/api/seats').then(function (data) {
      renderAttackSeats((data && data.seats) || []);
    }).catch(function (err) {
      if (host) {
        host.innerHTML = '<div class="ds-empty"><b>席位契约读取失败</b><span>' + esc(err.message) + '</span></div>';
      }
    });
  }

  function renderAttack() {
    renderAttackDash();
    renderAttackState();
    renderAttackBudget();
    renderAttackRouting();
    renderAttackRules();
    renderAttackPicker();
    if (state.attack.result) renderAttackResult(state.attack.result);
    loadSeats();
  }

  /* ---------------------------------------------------------
     单股攻防重研（独立任务链：POST /api/stock/{code}/attack-defense）
     --------------------------------------------------------- */
  function attackCandidates() {
    var reports = (state.result && state.result.reports) || [];
    return reports.map(function (r) {
      return {
        code: r.ticker,
        name: cleanText(r.name) || '',
        judgment: r.final_judgment
      };
    });
  }

  function previewReportSeats(code) {
    if (!code || state.attack.status === 'running') return;
    var reports = (state.result && state.result.reports) || [];
    for (var i = 0; i < reports.length; i++) {
      var rep = reports[i];
      if (String(rep.ticker) === String(code) && rep.seat_outputs && Object.keys(rep.seat_outputs).length) {
        state.attack.result = rep;
        renderAttackResult(rep);
        return;
      }
    }
  }

  function renderAttackPicker() {
    var sel = $('attack-code');
    if (!sel) return;
    var list = attackCandidates();
    var cur = state.attack.code || sel.value;
    sel.innerHTML = '<option value="">从最近一次选股结果里选…</option>' + list.map(function (c) {
      return '<option value="' + esc(c.code) + '">' +
        esc(c.code + (c.name ? ' · ' + c.name : '')) + '</option>';
    }).join('');
    var known = list.some(function (c) { return c.code === cur; });
    sel.value = known ? cur : '';
    var btn = $('btn-attack-run');
    if (btn) btn.disabled = !sel.value || state.attack.status === 'running';
    var hint = $('attack-hint');
    if (hint && state.attack.status !== 'running') {
      hint.textContent = list.length
        ? '已支持选股结果直接预览；点击发起单股重研可单独刷新（15 研究 + 席位投票）'
        : '没有可用标的：先在运行台跑一次选股。';
    }
    if (sel.value) previewReportSeats(sel.value);
  }

  function setAttackProgress(stage, message, pct) {
    var box = $('attack-progress');
    if (!box) return;
    box.hidden = false;
    $('attack-stage').textContent = stage || '—';
    $('attack-pct').textContent = (isNum(pct) ? pct : 0) + '%';
    $('attack-msg').textContent = message || '—';
    var bar = $('attack-bar');
    if (bar) bar.style.width = (isNum(pct) ? pct : 0) + '%';
  }

  function stopAttackPolling() {
    if (state.attack.timer) {
      window.clearInterval(state.attack.timer);
      state.attack.timer = null;
    }
  }

  function startAttackRun() {
    var sel = $('attack-code');
    var code = sel && sel.value ? sel.value : '';
    var errBox = $('attack-error');
    if (errBox) { errBox.hidden = true; errBox.innerHTML = ''; }
    if (!code || state.attack.status === 'running') return;

    state.attack.code = code;
    state.attack.status = 'running';
    state.attack.result = null;
    setAttackProgress('提交中', '正在启动攻防重研…', 5);
    var btn = $('btn-attack-run');
    if (btn) btn.disabled = true;
    var resultHost = $('attack-result');
    if (resultHost) resultHost.innerHTML = '';

    fetchJson('/api/stock/' + encodeURIComponent(code) + '/attack-defense', {
      method: 'POST',
      body: { stage_context: 1 }
    }).then(function (data) {
      state.attack.taskId = data.task_id;
      $('attack-hint').textContent = 'task_id=' + data.task_id;
      pollAttackTask(data.task_id);
      state.attack.timer = window.setInterval(function () {
        pollAttackTask(data.task_id);
      }, 2500);
    }).catch(function (err) {
      stopAttackPolling();
      state.attack.status = 'error';
      if (btn) btn.disabled = false;
      if (errBox) {
        errBox.hidden = false;
        errBox.innerHTML = '<strong>启动失败：</strong>' + esc(err.message);
      }
    });
  }

  function pollAttackTask(taskId) {
    fetchJson('/api/run/' + encodeURIComponent(taskId)).then(function (s) {
      setAttackProgress(s.stage || s.status, s.message, s.pct);
      if (s.status === 'done') {
        stopAttackPolling();
        state.attack.status = 'done';
        var btn = $('btn-attack-run');
        if (btn) btn.disabled = false;
        fetchJson('/api/run/' + encodeURIComponent(taskId) + '/result').then(function (r) {
          state.attack.result = r;
          renderAttackResult(r);
        }).catch(function (err) {
          var box = $('attack-error');
          if (box) {
            box.hidden = false;
            box.innerHTML = '<strong>结果读取失败：</strong>' + esc(err.message);
          }
        });
      } else if (s.status === 'error') {
        stopAttackPolling();
        state.attack.status = 'error';
        var btn = $('btn-attack-run');
        if (btn) btn.disabled = false;
        var msg = (s.error && (s.error.message || s.error)) || s.message || '未知错误';
        var box = $('attack-error');
        if (box) {
          box.hidden = false;
          box.innerHTML = '<strong>攻防重研失败：</strong>' + esc(String(msg));
        }
      }
    }).catch(function (err) {
      stopAttackPolling();
      state.attack.status = 'error';
      var box = $('attack-error');
      if (box) {
        box.hidden = false;
        box.innerHTML = '<strong>进度查询失败：</strong>' + esc(err.message);
      }
    });
  }

  var ATTACK_DIRECTION_TEXT = { long: '看多', watch: '观察', avoid: '回避' };

  function attackSeatCard(pack, seat) {
    var tone = pack === 'offensive' ? ' is-offense' : (pack === 'shared' ? ' is-shared' : ' is-defense');
    var meterCls = pack === 'offensive' ? 'offense' : (pack === 'shared' ? 'shared' : 'defense');
    var dir = seat.direction || 'watch';
    var dirCls = dir === 'long' ? 'ok' : (dir === 'avoid' ? 'err' : '');
    var conf = isNum(seat.confidence) ? seat.confidence : 0;
    var dims = seat.dimension_scores || {};
    var dimHtml = Object.keys(dims).map(function (k) {
      var names = {
        fundamental: '基本面', industry: '行业', risk: '风险', valuation_tech: '估值/结构'
      };
      return '<span class="ds-vote"><b>' + esc(names[k] || k) + '</b> ' + esc(dims[k]) + '/5</span>';
    }).join(' ');
    var evidence = (seat.evidence_list || []).map(function (e) {
      return '<div class="ds-seat-ev">' + esc(e) + '</div>';
    }).join('');
    var reason = seat.score_reason
      ? '<div class="ds-seat-ev"><b>理由</b> ' + esc(seat.score_reason) + '</div>'
      : '';
    var dissent = seat.dissent
      ? '<div class="ds-seat-ev" style="color:var(--warn-text)"><b>分歧</b> ' + esc(seat.dissent) + '</div>'
      : '';
    var zone = seat.buy_zone
      ? '<span class="ds-vote">买入 <b>' + esc(fmtNum(seat.buy_zone.low, 2)) + '–' + esc(fmtNum(seat.buy_zone.high, 2)) + '</b></span>'
      : '';
    return '<div class="ds-seat' + tone + '">' +
      '<div class="ds-seat-head">' +
        '<span><span class="ds-seat-id">' + esc(seat.seat_id) + '</span> ' +
          '<span class="ds-seat-name">第 ' + esc(seat.round || 1) + ' 轮</span></span>' +
        '<span class="ds-badge ' + dirCls + '">' + esc(ATTACK_DIRECTION_TEXT[dir] || dir) + '</span>' +
      '</div>' +
      '<div class="ds-meter ' + meterCls + '"><i style="width:' +
        (conf * 100).toFixed(0) + '%"></i></div>' +
      '<div class="ds-seat-ev">置信度 <b>' + esc(fmtPct(conf, 0)) + '</b> · 止损 <b>' +
        esc(isNum(seat.stop_loss) ? fmtPrice(seat.stop_loss) : DASH) + '</b> ' + zone + '</div>' +
      '<div class="ds-seat-ev">' + dimHtml + '</div>' +
      '<div class="ds-seat-body">' + reason + evidence + dissent + '</div>' +
      '<div class="ds-seat-inv">' + esc(seat.invalidation || '（未提供证伪条件）') + '</div>' +
    '</div>';
  }

  function renderChanlunPanel(chan) {
    if (!chan) return '';
    var lines = [];
    if (chan.available === false) {
      lines.push('<div class="ds-empty"><b>缠论结构不可判定</b><span>' +
        esc((chan.structure_reasons || []).join('；') || '数据不可得') + '</span></div>');
      return lines.join('');
    }
    var zone = chan.current_zone || {};
    var pos = { inside: '中枢内', above: '中枢上方', below: '中枢下方', none: '—' };
    var div = chan.divergence || {};
    var bp = chan.buy_points || {};
    var ok = chan.structure_ok;
    var verdict = ok === true
      ? '<span class="ds-badge ok">结构成立</span>'
      : (ok === false ? '<span class="ds-badge err">结构不成立</span>' : '<span class="ds-badge">不可判定</span>');
    lines.push('<div class="ds-grid cols-2" style="margin-bottom:12px">');
    lines.push('<div class="ds-stat"><span class="ds-stat-label">中枢与位置</span>' +
      '<span class="ds-stat-value" style="font-size:15px">' +
      esc(zone.zg != null ? fmtNum(zone.zg, 2) + ' / ' + fmtNum(zone.zd, 2) : DASH) + '</span>' +
      '<span class="ds-stat-sub">当前价 ' + esc(pos[chan.position] || DASH) +
      (zone.degenerate ? ' · 退化中枢' : '') + (zone.candidate ? ' · 候选（未确认）' : '') + '</span></div>');
    lines.push('<div class="ds-stat"><span class="ds-stat-label">结构判定</span>' +
      '<span class="ds-stat-value" style="font-size:15px">' + verdict + '</span>' +
      '<span class="ds-stat-sub">' + esc((chan.structure_reasons || []).join('；') || '') + '</span></div>');
    lines.push('<div class="ds-stat"><span class="ds-stat-label">背驰候选</span>' +
      '<span class="ds-stat-value" style="font-size:15px">' +
      esc(div.valid ? (div.type === 'top' ? '顶背驰候选' : '底背驰候选') + '（' + esc(div.strength || '') + '）' : '无') +
      '</span><span class="ds-stat-sub">' + esc(div.detail || '未触发') + '</span></div>');
    lines.push('<div class="ds-stat"><span class="ds-stat-label">买点候选</span>' +
      '<span class="ds-stat-value" style="font-size:15px">' +
      esc([bp.buy1 ? '一买' : '', bp.buy2 ? '二买' : '', bp.buy3 ? '三买' : ''].filter(Boolean).join(' / ') || '无') +
      '</span><span class="ds-stat-sub">' + esc(bp.note || '') + '</span></div>');
    lines.push('</div>');
    if (chan.limitations && chan.limitations.length) {
      lines.push('<ul class="note-list">' + chan.limitations.map(function (t) {
        return '<li>' + esc(t) + '</li>';
      }).join('') + '</ul>');
    }
    return lines.join('');
  }

  function renderPackSummary(round) {
    var packs = round.pack_results || [];
    if (!packs.length) return '';
    var rows = packs.map(function (p) {
      var cls = p.pack === 'offensive' ? 'offense' : (p.pack === 'defensive' ? 'defense' : '');
      var dirCls = p.direction === 'long' ? 'ok' : (p.direction === 'avoid' ? 'err' : '');
      var dirText = p.active
        ? (ATTACK_DIRECTION_TEXT[p.direction] || p.direction)
        : '不参与';
      var sub = p.active
        ? ('成员 ' + (p.members || []).join(' / ') + ' · 有效 ' + (p.valid_members || 0))
        : '本轮包权重为 0，未发起调用';
      return '<tr><td>' + esc(p.label || p.pack) + '</td>' +
        '<td class="num">' + esc(fmtPct(p.weight, 0)) + '</td>' +
        '<td><span class="ds-badge ' + (p.active ? dirCls : '') + '">' + esc(dirText) + '</span></td>' +
        '<td class="num">' + esc(fmtPct(p.confidence, 0)) + '</td>' +
        '<td>' + esc(sub) + '</td></tr>';
    }).join('');
    var div = round.pack_divergence || 0;
    return '<div class="ds-card" style="margin-bottom:12px"><div class="ds-card-head">' +
      '<h3>攻/防包合成</h3>' +
      '<span class="ds-hint">包内多数票 → 跨包加权 · 包间分歧度 ' + esc(fmtNum(div, 2)) + '</span></div>' +
      '<div class="ds-card-body tight"><div class="table-wrap"><table class="ds-table">' +
      '<thead><tr><th>包</th><th class="num">块权重</th><th>包级方向</th><th class="num">包级置信度</th>' +
      '<th>说明</th></tr></thead><tbody>' + rows + '</tbody></table></div></div></div>';
  }

  function renderRoundView(round) {
    if (!round) return '';
    var dims = (round.dimensions || []).map(function (d) {
      return '<tr><td>' + esc(d.name || d.dimension) + '</td>' +
        '<td class="num">' + esc(d.n) + '</td>' +
        '<td class="num">' + esc(fmtNum(d.median, 1)) + '</td>' +
        '<td class="num">' + esc(fmtNum(d.mean, 2)) + '</td>' +
        '<td class="num">' + esc(fmtNum(d.stdev, 2)) + '</td>' +
        '<td class="num">' + esc(fmtNum(d.iqr, 2)) + '</td>' +
        '<td class="num">' + esc(fmtNum(d.cv, 2)) + '</td>' +
        '<td><span class="ds-badge ' + (d.consensus === 'strong' ? 'ok' : (d.consensus === 'weak' ? 'warn' : '')) +
          '">' + esc(d.consensus) + '</span></td></tr>';
    }).join('');
    var veto = round.veto
      ? '<div class="state-block state-error" style="margin:8px 0"><strong>否决（' +
        esc(round.veto.rule) + '）：</strong>' + esc(round.veto.reason || '') + '</div>'
      : '';
    var conflicts = (round.conflicts || []).length
      ? '<ul class="note-list">' + round.conflicts.map(function (c) {
          return '<li>' + esc(c) + '</li>';
        }).join('') + '</ul>'
      : '';
    return '<div class="ds-card" style="margin-bottom:12px"><div class="ds-card-head">' +
      '<h3>第 ' + esc(round.round) + ' 轮统计</h3>' +
      '<span class="ds-hint">有效票 ' + esc(round.valid_opinions || 0) +
        ' · 一致率 ' + esc(fmtPct(round.agreement, 0)) +
        ' · 价格收敛度 ' + esc(fmtNum(round.price_convergence, 2)) +
        ' · 轮次稳定度 ' + esc(round.stability == null ? '—' : fmtPct(round.stability, 0)) +
        ' · 综合共识 ' + esc(fmtNum(round.consensus_score, 2)) +
        '（' + esc(round.consensus_grade || '') + '）</span></div>' +
      '<div class="ds-card-body tight"><div class="table-wrap"><table class="ds-table">' +
        '<thead><tr><th>维度</th><th class="num">N</th><th class="num">中位数</th><th class="num">均值</th>' +
        '<th class="num">标准差</th><th class="num">IQR</th><th class="num">CV</th><th>共识度</th></tr></thead>' +
        '<tbody>' + dims + '</tbody></table></div>' + veto + conflicts + '</div></div>' +
      renderPackSummary(round);
  }

  function renderAttackResult(result) {
    var host = $('attack-result');
    if (!host) return;
    if (!result) {
      host.innerHTML = '';
      return;
    }
    var synthesis = result.synthesis || {};
    var final = synthesis.final || {};
    var chan = result.chanlun_structure || {};
    var warnings = result.warnings || [];
    var opinions = result.opinions || [];

    var summary = '<div class="ds-grid cols-4" style="margin-bottom:12px">' +
      '<div class="ds-stat' + (final.direction === 'long' ? ' is-offense' : ' is-defense') + '">' +
        '<span class="ds-stat-label">综合结论</span>' +
        '<span class="ds-stat-value" style="font-size:15px">' +
          esc(final.valid_opinions === 0
            ? '不可判定（无人投票）'
            : (ATTACK_DIRECTION_TEXT[final.direction] || final.direction || DASH)) + '</span>' +
        '<span class="ds-stat-sub">置信度 ' + esc(fmtPct(final.confidence, 0)) +
          ' · 共识度 ' + esc(final.consensus_grade || '') +
          ' · 有效票 ' + esc(final.valid_opinions || 0) + '</span></div>' +
      '<div class="ds-stat"><span class="ds-stat-label">一致率 / 综合共识</span>' +
        '<span class="ds-stat-value" style="font-size:15px">' +
          esc(fmtPct(final.agreement, 0)) + ' / ' + esc(fmtNum(final.consensus_score, 2)) + '</span>' +
        '<span class="ds-stat-sub">一致性 0.5 · 价格收敛 0.3 · 轮次稳定 0.2</span></div>' +
      '<div class="ds-stat"><span class="ds-stat-label">轮次</span>' +
        '<span class="ds-stat-value" style="font-size:15px">' +
          esc((synthesis.rounds || []).length) + ' 轮</span>' +
        '<span class="ds-stat-sub">' +
          esc({ converged: '一轮达成共识', second_round: '弱共识后已进第 2 轮', not_converged: '未收敛' }[synthesis.convergence] || '') +
        '</span></div>' +
      '<div class="ds-stat"><span class="ds-stat-label">参与席位</span>' +
        '<span class="ds-stat-value" style="font-size:15px">' +
          esc(Object.keys(final.seat_directions || {}).length) + ' 席</span>' +
        '<span class="ds-stat-sub">' + esc(Object.keys(final.seat_directions || {}).join('、') || '') + '</span></div>' +
      '</div>';

    var chanBlock = '<div class="ds-card" style="margin-bottom:12px"><div class="ds-card-head">' +
      '<h3>缠论结构（确定性计算 · 全席位共享事实）</h3>' +
      '<span class="ds-hint">' + esc(chan.method || '') + '</span></div>' +
      '<div class="ds-card-body tight">' + renderChanlunPanel(chan) + '</div></div>';

    var rounds = (synthesis.rounds || []).map(renderRoundView).join('');

    var seatCards = opinions.map(function (op) {
      return attackSeatCard(op.pack || 'offensive', op);
    }).join('');

    host.innerHTML = summary + chanBlock + rounds +
      '<div class="ds-seat-grid">' + (seatCards ||
        '<div class="ds-empty"><b>没有席位输出</b><span>席位链路没有产出可用结论。</span></div>') + '</div>' +
      (warnings.length
        ? '<div class="state-block" style="margin-top:12px">' + esc(warnings.join('；')) + '</div>'
        : '');
  }

  /* ---------------------------------------------------------
     视图 2b：单股详情抽屉
     --------------------------------------------------------- */
  function openDrawer(code) {
    state.drawerCode = code;
    state.lastFocus = document.activeElement;
    var drawer = $('drawer');
    drawer.hidden = false;
    $('drawer-scrim').hidden = false;
    $('drawer-title').textContent = '加载中…';
    $('drawer-sub').textContent = code;
    $('drawer-body').innerHTML = '<div class="state-inline">正在拉取 ' + esc(code) + ' 的详情…</div>';
    drawer.focus();
    renderTable();
    var wantHash = '#results/' + encodeURIComponent(code);
    if (window.location.hash !== wantHash) window.location.hash = wantHash;
    fetchStockDetail(code);
  }

  function closeDrawer(fromHash) {
    $('drawer').hidden = true;
    $('drawer-scrim').hidden = true;
    state.drawerCode = null;
    if (!fromHash) {
      var h = String(window.location.hash || '');
      if (h.indexOf('#results/') === 0) window.location.hash = '#results';
    }
    if (state.lastFocus && document.contains(state.lastFocus)) state.lastFocus.focus();
    renderTable();
  }

  function fetchStockDetail(code) {
    if (!state.booted) {
      // 健康检查尚未返回，无法判断是真实后端还是演示模式，推迟请求
      bootWaiters.push(function () { fetchStockDetail(code); });
      return;
    }
    if (state.demo) {
      window.setTimeout(function () {
        var detail = MOCK && MOCK.stocks ? MOCK.stocks[code] : null;
        if (!detail) {
          $('drawer-body').innerHTML = '<div class="state-block state-error"><strong>演示数据中没有该标的：</strong>' + esc(code) + '</div>';
          return;
        }
        renderDrawer(detail);
      }, 120);
      return;
    }
    fetchJson('/api/stock/' + encodeURIComponent(code)).then(function (data) {
      renderDrawer(data);
    }).catch(function (err) {
      $('drawer-title').textContent = '详情加载失败';
      $('drawer-body').innerHTML = '<div class="state-block state-error">' +
        '<strong>无法加载 ' + esc(code) + ' 的详情：</strong>' + esc(err.message) +
        '<br><button type="button" class="btn btn-sm" id="btn-retry-stock" style="margin-top:8px">重试</button></div>';
      var retry = $('btn-retry-stock');
      if (retry) retry.addEventListener('click', function () { fetchStockDetail(code); });
    });
  }

  function renderDrawer(d) {
    if (!d) return;
    /* /api/stock/{code} 契约不含结论与买卖区间，这些字段在 result.reports 中，
       这里做一次合并，保证抽屉四档价格与结论徽章始终可用。 */
    var rep = null;
    var reports = (state.result && state.result.reports) || [];
    for (var ri = 0; ri < reports.length; ri++) {
      if (String(reports[ri].ticker) === String(d.ticker)) { rep = reports[ri]; break; }
    }
    rep = rep || {};

    var m = d.metrics || rep.metrics || {};
    var stage = d.stage || rep.stage_detail || {};
    var delphi = d.delphi || rep.delphi || {};
    var cal = d.calibration || rep.calibration || {};

    var judgment = rep.direction || rep.final_judgment || d.direction || d.final_judgment || null;
    var buy = rep.buy_zone || d.buy_zone || null;
    var sell = rep.sell_zone || d.sell_zone || null;
    var stop = isNum(rep.stop_loss) ? rep.stop_loss : (isNum(d.stop_loss) ? d.stop_loss : null);
    var price = isNum(m.price) ? m.price : null;
    var stageLabel = (stage.stage_id === null || stage.stage_id === undefined)
      ? '未归类'
      : ('Stage ' + stage.stage_id);

    $('drawer-title').textContent = d.name || rep.name || d.ticker || '—';
    $('drawer-sub').innerHTML =
      '<span class="mono">' + esc(d.ticker || rep.ticker || '') + '</span>' +
      '<span class="badge judgment-' + (JUDGE_LABEL[judgment] ? esc(judgment) : 'unknown') + '">'
      + esc(JUDGE_LABEL[judgment] || '未知') + '</span>' +
      '<span class="badge badge-primary">' + esc(stageLabel) + '</span>';

    var html = '';

    /* 价格区 */
    html += '<section class="dsection"><div class="dsection-title">价格与区间</div>';
    html += '<div class="price-grid">' +
      '<div class="price-cell"><div class="price-cell-label">现价</div><div class="price-cell-value">' + fmtPrice(price) + '</div></div>' +
      '<div class="price-cell is-buy"><div class="price-cell-label">买入区间</div><div class="price-cell-value">' +
      (buy && isNum(buy.low) ? buy.low.toFixed(2) + '–' + buy.high.toFixed(2) : DASH) + '</div></div>' +
      '<div class="price-cell is-sell"><div class="price-cell-label">卖出区间</div><div class="price-cell-value">' +
      (sell && isNum(sell.low) ? sell.low.toFixed(2) + '–' + sell.high.toFixed(2) : DASH) + '</div></div>' +
      '<div class="price-cell is-stop"><div class="price-cell-label">止损</div><div class="price-cell-value">' + fmtPrice(stop) + '</div></div>' +
      '</div>';
    html += '<div class="chart-host" id="drawer-price-band"></div></section>';

    /* 阶段判定 */
    html += '<section class="dsection"><div class="dsection-title">阶段判定' +
      '<span class="badge badge-neutral">置信度 ' + fmtConf(stage.confidence) + '</span></div>';
    var stageDetail = rep.stage_detail || {};
    var ev = (stage.evidence && stage.evidence.length) ? stage.evidence : (stageDetail.evidence || []);
    ev = (ev || []).filter(function (x) { return cleanText(x); });
    html += ev.length
      ? '<ul class="evidence-list">' + ev.map(function (e) { return '<li>' + esc(e) + '</li>'; }).join('') + '</ul>'
      : '<p class="dsection-note">该标的没有命中任何阶段证据（输入字段缺失时按降级处理，见下方输入可用性）。</p>';

    /* 未命中但有数值的条件也列出来：让判定过程可复核，而不是只给一句「没命中」 */
    var checked = (stage.checked_conditions && stage.checked_conditions.length)
      ? stage.checked_conditions
      : (stageDetail.checked_conditions || []);
    checked = (checked || []).filter(function (x) { return cleanText(x); });
    if (checked.length) {
      html += '<div class="agent-section-title">已评估但未命中</div>' +
        '<ul class="evidence-list is-muted">' +
        checked.map(function (c) { return '<li>' + esc(c) + '</li>'; }).join('') + '</ul>';
    }

    var inputsAvail = stage.inputs_available || stageDetail.inputs_available || null;
    var inputsDegraded = stage.inputs_degraded || stageDetail.inputs_degraded || null;
    if (inputsAvail && typeof inputsAvail === 'object') {
      var keys = Object.keys(inputsAvail);
      if (keys.length) {
        html += '<div class="agent-section-title">阶段输入可用性</div><div class="input-chips">' +
          keys.map(function (k) {
            var on = !!inputsAvail[k];
            var degraded = !!(inputsDegraded && inputsDegraded[k]);
            var cls = on ? (degraded ? 'is-proxy' : 'is-on') : 'is-off';
            var label = on ? (degraded ? '可用(代理)' : '可用') : '缺失';
            return '<span class="input-chip ' + cls + '">' + esc(k) + ' ' + label + '</span>';
          }).join('') + '</div>';
        var proxyKeys = inputsDegraded ? Object.keys(inputsDegraded).filter(function (k) { return inputsDegraded[k]; }) : [];
        if (proxyKeys.length) {
          html += '<p class="dsection-note">标「可用(代理)」的字段没有直接公开口径，用替代口径推算（规约 data_provenance.proxy_fields 已登记，置信度按半权重计）。</p>';
        }
      }
    }
    html += '</section>';

    /* 德尔菲 */
    html += '<section class="dsection"><div class="dsection-title">德尔菲共识</div>';
    html += '<div class="delphi-head"><div class="delphi-donut" id="drawer-donut"></div>' +
      '<div class="delphi-meta">' +
      '<span>轮次 <b class="mono">' + esc(delphi.rounds === undefined ? DASH : delphi.rounds) + '</b></span>' +
      '<span>来源 <b class="mono">' + esc(delphi.source || DASH) + '</b></span>' +
      '<span>研究 <b class="mono">' + ((d.research || []).length) + '</b> · 投票 <b class="mono">' + ((d.votes || []).length) + '</b></span>' +
      '</div></div>';

    /* 研究 agent：表里只留窄列，证据移到表格下方的引用块 */
    var research = d.research || [];
    html += '<div class="agent-section-title">研究 agent 评分</div>';
    html += '<div class="dtable-wrap"><table class="dtable"><thead><tr>' +
      '<th scope="col">agent</th><th scope="col">角色</th><th scope="col" class="num">score</th>' +
      '<th scope="col" class="num">conf</th></tr></thead><tbody>';
    research.forEach(function (r) {
      html += '<tr><td class="mono">' + esc(r.agent_id) + '</td><td>' + esc(r.role || DASH) + '</td>' +
        '<td class="num">' + fmtNum(r.score, 2) + '</td><td class="num">' + fmtNum(r.confidence, 2) + '</td></tr>';
    });
    html += '</tbody></table></div>';
    if (!research.length) html += '<p class="dtable-scroll-note">没有研究记录（可能未开启深度尽调）。</p>';

    if (research.length) {
      html += '<div class="agent-section-title">研究证据引用（每个 agent 逐条展开）</div>';
      research.forEach(function (r) {
        var evs = (r.evidence_list || []).filter(function (x) { return cleanText(x); });
        html += '<div class="agent-block">' +
          '<div class="agent-block-head">' +
          '<span class="agent-id">' + esc(r.agent_id) + '</span>' +
          '<span class="agent-role">' + esc(r.role || '未标注角色') + '</span>' +
          '<span class="agent-meta">score ' + fmtNum(r.score, 2) + ' · conf ' + fmtNum(r.confidence, 2) + '</span>' +
          '</div>';
        html += evs.length
          ? '<ul class="agent-evidence">' + evs.map(function (e) { return '<li>' + esc(e) + '</li>'; }).join('') + '</ul>'
          : '<p class="agent-rationale">该 agent 没有产出证据条目。</p>';
        html += '</div>';
      });
    }

    /* 投票 agent：表里只留窄列，理由移到下方 */
    var votes = d.votes || [];
    html += '<div class="agent-section-title">投票 agent 报价</div>';
    html += '<div class="dtable-wrap"><table class="dtable"><thead><tr>' +
      '<th scope="col">voter</th><th scope="col" class="num">买入</th><th scope="col" class="num">卖出</th>' +
      '<th scope="col" class="num">止损</th><th scope="col">判断</th><th scope="col" class="num">conf</th>' +
      '</tr></thead><tbody>';
    votes.forEach(function (v) {
      html += '<tr><td class="mono">' + esc(v.voter_id) + '</td>' +
        '<td class="num">' + (isNum(v.buy_low) ? v.buy_low.toFixed(2) + '–' + v.buy_high.toFixed(2) : DASH) + '</td>' +
        '<td class="num">' + (isNum(v.sell_low) ? v.sell_low.toFixed(2) + '–' + v.sell_high.toFixed(2) : DASH) + '</td>' +
        '<td class="num">' + fmtPrice(v.stop_loss) + '</td>' +
        '<td><span class="badge judgment-' + (JUDGE_LABEL[v.judgment] ? esc(v.judgment) : 'unknown') + '">' +
        esc(JUDGE_LABEL[v.judgment] || v.judgment || DASH) + '</span></td>' +
        '<td class="num">' + fmtNum(v.confidence, 2) + '</td></tr>';
    });
    html += '</tbody></table></div>';
    if (!votes.length) html += '<p class="dtable-scroll-note">没有投票记录（可能未开启深度尽调）。</p>';

    if (votes.length) {
      html += '<div class="agent-section-title">投票理由引用（每个 voter 逐条展开）</div>';
      votes.forEach(function (v) {
        var rationale = cleanText(v.rationale);
        html += '<div class="agent-block">' +
          '<div class="agent-block-head">' +
          '<span class="agent-id">' + esc(v.voter_id) + '</span>' +
          '<span class="agent-role">' + esc(JUDGE_LABEL[v.judgment] || v.judgment || '未标注判断') + '</span>' +
          '<span class="agent-meta">conf ' + fmtNum(v.confidence, 2) + '</span>' +
          '</div>' +
          '<p class="agent-rationale">' + (rationale ? esc(rationale) : '该 voter 没有给出理由。') + '</p>' +
          '</div>';
      });
    }
    html += '</section>';

    /* 统一席位视图 + 缠论结构（主链路结果直接展示在详情抽屉） */
    var seatsObj = d.seat_outputs || rep.seat_outputs || {};
    var seatKeys = Object.keys(seatsObj);
    var chan = d.chanlun_structure || rep.chanlun_structure || null;
    if (seatKeys.length || (chan && typeof chan === 'object' && Object.keys(chan).length)) {
      html += '<section class="dsection"><div class="dsection-title">攻防席位与缠论结构</div>';
      if (chan && typeof chan === 'object' && Object.keys(chan).length) {
        html += renderChanlunPanel(chan);
      }
      if (seatKeys.length) {
        var packMap = (d.routing && d.routing.seat_pack) || (rep.routing && rep.routing.seat_pack) || {};
        html += '<div class="ds-grid cols-2" style="margin-top:10px">' +
          seatKeys.map(function (sid) {
            var seat = seatsObj[sid];
            return attackSeatCard(seat.pack || packMap[sid] || 'defensive', seat);
          }).join('') + '</div>';
      }
      html += '</section>';
    }

    /* 数据完整度（置信度折减依据） */
    var dq = rep.data_quality || d.data_quality || null;
    html += '<section class="dsection"><div class="dsection-title">数据完整度与置信度折减</div>';
    if (!dq) {
      html += '<p class="panel-note">该报告没有数据完整度记录（可能未开启深度尽调或为旧结果）。</p>';
    } else {
      var comp = isNum(dq.completeness) ? dq.completeness : null;
      var factor = isNum(dq.factor) ? dq.factor : null;
      var base = isNum(dq.base_confidence) ? dq.base_confidence : null;
      var finalConf = isNum(dq.final_confidence) ? dq.final_confidence : null;
      html += '<div class="dq-head">' +
        '<div class="dq-metric"><div class="dq-label">关键字段完整度</div><div class="dq-value">' +
        (comp === null ? DASH : (comp * 100).toFixed(0) + '%') + '</div></div>' +
        '<div class="dq-metric"><div class="dq-label">置信度折减系数</div><div class="dq-value">' +
        (factor === null ? DASH : '×' + factor.toFixed(2)) + '</div></div>' +
        '<div class="dq-metric"><div class="dq-label">德尔菲原始 → 折减后</div><div class="dq-value">' +
        (base === null ? DASH : base.toFixed(2) + ' → ' + (finalConf === null ? DASH : finalConf.toFixed(2))) +
        '</div></div></div>';
      var miss = dq.missing || [];
      var degr = dq.degraded || [];
      if (miss.length) {
        html += '<div class="dq-group"><div class="dq-group-title"><span class="badge badge-warn">缺失 ' + miss.length + '</span></div>' +
          '<ul class="dq-list">' + miss.map(function (x) {
            return '<li><span class="dq-name">' + esc(x.name) + '</span>' +
              '<span class="dq-group-label">' + esc(x.group) + '</span>' +
              '<span class="dq-weight">权重 ' + (isNum(x.weight) ? x.weight.toFixed(2) : DASH) + '</span></li>';
          }).join('') + '</ul></div>';
      }
      if (degr.length) {
        html += '<div class="dq-group"><div class="dq-group-title"><span class="badge badge-warn">降级口径 ' + degr.length + '</span></div>' +
          '<ul class="dq-list">' + degr.map(function (x) {
            return '<li><span class="dq-name">' + esc(x.name) + '</span>' +
              '<span class="dq-note">' + esc(x.note || '替代口径') + '</span></li>';
          }).join('') + '</ul></div>';
      }
      if (!miss.length && !degr.length) {
        html += '<p class="panel-note">关键字段齐备，置信度未因数据缺口打折。</p>';
      }
      if (dq.macro_missing && dq.macro_missing.length) {
        html += '<p class="panel-note">宏观校准缺失：' + esc(dq.macro_missing.join('、')) +
          '（相关校准按铁律跳过，置信度已额外轻微折减）。</p>';
      }
    }
    html += '</section>';

    /* 宏观校准 */
    html += '<section class="dsection"><div class="dsection-title">宏观校准</div>';
    var applied = cal.applied || [];
    var skipped = cal.skipped || [];
    html += '<div class="cal-group"><div class="cal-group-title"><span class="badge badge-ok">生效 ' + applied.length + '</span></div>';
    html += applied.length
      ? '<ul class="cal-list">' + applied.map(function (a) { return '<li class="applied">· ' + esc(a) + '</li>'; }).join('') + '</ul>'
      : '<p class="panel-note">本次没有生效的宏观校准（指标不可得时按铁律不调整方向）。</p>';
    html += '</div>';
    html += '<div class="cal-group"><div class="cal-group-title"><span class="badge badge-warn">跳过 ' + skipped.length + '</span></div>';
    html += skipped.length
      ? '<ul class="cal-list">' + skipped.map(function (a) { return '<li class="skipped">· ' + esc(a) + '</li>'; }).join('') + '</ul>'
      : '<p class="panel-note">没有被跳过的校准项。</p>';
    html += '</div>';
    var mult = cal.multipliers || {};
    var multKeys = Object.keys(mult);
    html += '<div class="multiplier-row">' + (multKeys.length
      ? multKeys.map(function (k) { return '<span class="badge badge-primary">' + esc(k) + ' × ' + esc(mult[k]) + '</span>'; }).join('')
      : '<span class="panel-note">无乘数调整。</span>') + '</div>';
    html += '</section>';

    /* 指标区 */
    function metricCell(label, value, missing) {
      return '<div class="metric-cell"><div class="metric-label">' + esc(label) + '</div>' +
        '<div class="metric-value' + (missing ? ' is-missing' : '') + '">' + value + '</div></div>';
    }
    function fmtMoney(v) {
      if (!isNum(v)) return DASH;
      return (v / 1e8).toFixed(1) + ' 亿';
    }
    html += '<section class="dsection"><div class="dsection-title">关键指标</div><div class="metric-grid">' +
      metricCell('负债率', fmtPct(m.debt_ratio, 1), !isNum(m.debt_ratio)) +
      metricCell('3 年 ROE', fmtPct(m.roe_3yr, 1), !isNum(m.roe_3yr)) +
      metricCell('PE(TTM)', fmtPe(m.pe_ttm), !isNum(m.pe_ttm)) +
      metricCell('PB', fmtNum(m.pb, 2), !isNum(m.pb)) +
      metricCell('总市值', fmtMoney(m.total_mv), !isNum(m.total_mv)) +
      metricCell('股息率', fmtPct(m.dividend_yield, 2), !isNum(m.dividend_yield)) +
      metricCell('自由现金流 FCF', fmtMoney(m.fcf), !isNum(m.fcf)) +
      metricCell('营收同比', fmtPct(m.rev_growth, 1), !isNum(m.rev_growth)) +
      metricCell('GARCH 日波动率', fmtVol(m.garch_vol_forecast), !isNum(m.garch_vol_forecast)) +
      metricCell('MA200', fmtPrice(m.ma200), !isNum(m.ma200)) +
      metricCell('主力资金 5 日净流出比', fmtPct(m.main_outflow_5d_ratio, 1), !isNum(m.main_outflow_5d_ratio)) +
      metricCell('行业', esc(m.sw_l1 || m.industry || DASH), !(m.sw_l1 || m.industry)) +
      '</div>' +
      '<p class="dsection-note" style="margin-top:10px">标记为「—」的字段当前取不到，对应规则按铁律跳过（不猜测数值）。</p>' +
      '</section>';

    $('drawer-body').innerHTML = html;

    window.QuantCharts.priceBand($('drawer-price-band'), {
      price: price,
      buyLow: buy ? buy.low : null,
      buyHigh: buy ? buy.high : null,
      sellLow: sell ? sell.low : null,
      sellHigh: sell ? sell.high : null,
      stopLoss: stop
    });
    window.QuantCharts.donut($('drawer-donut'), delphi.consensus_score, '共识度');
  }

  /* ---------------------------------------------------------
     视图 3：模型透明性
     --------------------------------------------------------- */
  function renderSpec() {
    var spec = state.spec;
    var rules = $('spec-iron-rules');
    var stages = $('spec-stages');
    var indicators = $('spec-indicators');

    if (!spec) {
      rules.innerHTML = '<li class="panel-note">规约未加载。</li>';
      stages.innerHTML = '<p class="panel-note">规约未加载。</p>';
      indicators.innerHTML = '<tbody><tr><td class="panel-note">规约未加载。</td></tr></tbody>';
      $('spec-thresholds').innerHTML = '';
      $('spec-weights').innerHTML = '';
      return;
    }

    rules.innerHTML = (spec.iron_rules || []).map(function (r) {
      return '<li>' + esc(r) + '</li>';
    }).join('');

    function kvTable(obj, id) {
      var keys = Object.keys(obj || {});
      var host = $(id);
      if (!keys.length) { host.innerHTML = '<tbody><tr><td class="panel-note">无数据</td></tr></tbody>'; return; }
      host.innerHTML = '<thead><tr><th scope="col">键</th><th scope="col" style="text-align:right">值</th></tr></thead><tbody>' +
        keys.map(function (k) {
          var v = obj[k];
          var txt = Array.isArray(v) ? v.join('、') : (isNum(v) ? String(v) : (v === null || v === undefined ? DASH : String(v)));
          return '<tr><td>' + esc(k) + '</td><td class="kv-value">' + esc(txt) + '</td></tr>';
        }).join('') + '</tbody>';
    }
    kvTable(spec.thresholds, 'spec-thresholds');
    kvTable(spec.scoring_weights, 'spec-weights');
    renderRegimeScreens(spec);
    renderRegimeWeights(spec);

    stages.innerHTML = (spec.stages || []).map(function (s) {
      var rulesList = Array.isArray(s.rules) ? s.rules : (s.rules ? [s.rules] : []);
      return '<div class="stage-card"><div class="stage-card-head">' +
        '<span class="stage-tag">Stage ' + esc(s.stage === undefined ? DASH : s.stage) + '</span>' +
        '<span class="stage-name">' + esc(s.name || DASH) + '</span></div>' +
        '<ul class="stage-rules">' + rulesList.map(function (r) { return '<li>' + esc(r) + '</li>'; }).join('') + '</ul></div>';
    }).join('');

    indicators.innerHTML = '<thead><tr><th scope="col">指标</th><th scope="col">触发条件</th><th scope="col">动作</th></tr></thead><tbody>' +
      (spec.indicators || []).map(function (i) {
        return '<tr><td class="mono">' + esc(i.name) + '</td><td>' + esc(i.condition) + '</td><td>' + esc(i.action) + '</td></tr>';
      }).join('') + '</tbody>';

    renderSpecSources();
  }

  function renderRegimeScreens(spec) {
    var host = $('spec-regime-screens');
    if (!host) return;
    var thresholds = spec.thresholds_by_regime || {};
    var stage2 = spec.stage2_rules_by_regime || {};
    var weights = spec.scoring_weights_by_regime || {};
    var states = ['OFFENSIVE', 'CAUTIOUS_OFFENSIVE', 'CAUTIOUS_DEFENSIVE', 'DEFENSIVE'];
    if (!states.some(function (s) { return thresholds[s]; })) {
      host.innerHTML = '<tbody><tr><td class="panel-note">规约未提供攻/防阈值覆盖。</td></tr></tbody>';
      return;
    }
    var current = (window.QuantRegime && window.QuantRegime.state &&
      window.QuantRegime.state.state) || '';
    var labels = { OFFENSIVE: '全攻', CAUTIOUS_OFFENSIVE: '谨慎进攻', CAUTIOUS_DEFENSIVE: '谨慎防守', DEFENSIVE: '全守' };
    function num(v, digits) { return isNum(v) ? v.toFixed(digits == null ? 2 : digits) : (v == null ? DASH : String(v)); }
    function yn(v) { return v === true ? '要求' : (v === false ? '不要求' : DASH); }
    function pref(w) {
      var keys = Object.keys(w || {});
      if (!keys.length) return DASH;
      return keys.sort(function (a, b) { return (w[b] || 0) - (w[a] || 0); })
        .slice(0, 3)
        .map(function (k) { return k + ' ' + num(w[k], 2); })
        .join(' · ');
    }
    var rows = states.filter(function (s) { return thresholds[s]; }).map(function (s) {
      var t = thresholds[s] || {};
      var r2 = stage2[s] || {};
      var mark = s === current ? ' <span class="ds-badge offense">当前</span>' : '';
      return '<tr><td>' + esc(labels[s] || s) + mark + '</td>' +
        '<td class="num">' + esc(num(t.pe_vs_median)) + '</td>' +
        '<td class="num">' + esc(num(t.debt_ratio_max)) + '</td>' +
        '<td class="num">' + esc(num(t.stage1_output, 0)) + '</td>' +
        '<td class="num">' + esc(num(t.max_per_industry, 0)) + '</td>' +
        '<td class="num">' + esc(num(t.growth_boost)) + ' / ' + esc(num(t.dividend_boost)) + '</td>' +
        '<td class="num">' + esc(num(r2.us10y_tech_multiplier)) + ' / ' + esc(num(r2.us10y_dividend_multiplier)) + '</td>' +
        '<td class="num">' + esc(num(t.ma_window, 0)) + '</td>' +
        '<td>' + esc(yn(t.require_above_ma)) + '</td>' +
        '<td class="num">' + esc(num(t.ma_extension_max)) + '</td>' +
        '<td>' + esc(yn(t.require_volume_confirm)) + '</td>' +
        '<td>' + esc(pref(weights[s])) + '</td></tr>';
    }).join('');
    host.innerHTML =
      '<thead><tr><th scope="col">市场状态</th>' +
      '<th scope="col" class="num">PE 系数</th>' +
      '<th scope="col" class="num">负债上限</th>' +
      '<th scope="col" class="num">Stage1 池</th>' +
      '<th scope="col" class="num">行业限额</th>' +
      '<th scope="col" class="num">成长/红利倾斜</th>' +
      '<th scope="col" class="num">利率 科技/红利</th>' +
      '<th scope="col" class="num">MA 窗口</th>' +
      '<th scope="col">须站上均线</th>' +
      '<th scope="col" class="num">距 MA 上限</th>' +
      '<th scope="col">须放量</th>' +
      '<th scope="col">Stage1 主要因子</th></tr></thead><tbody>' + rows + '</tbody>';
  }

  function renderRegimeWeights(spec) {
    var host = $('spec-regime-weights');
    if (!host) return;
    var table = spec.scoring_weights_by_regime || {};
    var states = ['OFFENSIVE', 'CAUTIOUS_OFFENSIVE', 'CAUTIOUS_DEFENSIVE', 'DEFENSIVE'];
    var factors = [];
    states.forEach(function (s) {
      Object.keys(table[s] || {}).forEach(function (f) {
        if (factors.indexOf(f) < 0) factors.push(f);
      });
    });
    if (!factors.length) {
      host.innerHTML = '<tbody><tr><td class="panel-note">规约未提供攻/防打分权重。</td></tr></tbody>';
      return;
    }
    var labels = { OFFENSIVE: '全攻', CAUTIOUS_OFFENSIVE: '谨慎进攻', CAUTIOUS_DEFENSIVE: '谨慎防守', DEFENSIVE: '全守' };
    var rows = factors.map(function (f) {
      return '<tr><td class="mono">' + esc(f) + '</td>' +
        states.map(function (s) {
          var v = (table[s] || {})[f];
          return '<td class="num">' + esc(isNum(v) ? v.toFixed(2) : DASH) + '</td>';
        }).join('') + '</tr>';
    }).join('');
    host.innerHTML =
      '<thead><tr><th scope="col">因子</th>' +
      states.map(function (s) { return '<th scope="col" class="num">' + esc(labels[s] || s) + '</th>'; }).join('') +
      '</tr></thead><tbody>' + rows + '</tbody>';
  }

  function renderSpecSources() {
    var host = $('spec-sources');
    var notesHost = $('spec-notes');
    var s = state.sources;
    if (!s) {
      host.innerHTML = '<tbody><tr><td class="panel-note">数据源信息未加载。</td></tr></tbody>';
      notesHost.innerHTML = '';
      return;
    }
    var order = ['realtime', 'history', 'fundamentals', 'macro'];
    host.innerHTML = '<thead><tr><th scope="col">分组</th><th scope="col">通道</th><th scope="col">状态</th></tr></thead><tbody>' +
      order.map(function (key) {
        var list = Array.isArray(s[key]) ? s[key] : [];
        if (!list.length) return '<tr><td>' + SOURCE_LABEL[key] + '</td><td colspan="2" class="panel-note">无通道</td></tr>';
        return list.map(function (item) {
          return '<tr><td>' + SOURCE_LABEL[key] + '</td><td>' + esc(item.name) + '</td>' +
            '<td><span class="badge ' + (item.available ? 'badge-ok' : 'badge-neutral') + '">' +
            (item.available ? '可用' : '不可用') + '</span></td></tr>';
        }).join('');
      }).join('') + '</tbody>';

    notesHost.innerHTML = (s.notes || []).map(function (n) { return '<li>' + esc(n) + '</li>'; }).join('');
  }

  function renderGaps() {
    var host = $('known-gaps');
    var res = state.result;
    if (!res) {
      host.innerHTML = '<li class="is-ok">尚无运行结果，暂无降级项。</li>';
      return;
    }
    var reports = res.reports || [];
    var missingKeys = [];
    var skipped = [];
    reports.forEach(function (r) {
      (r.macro_missing || []).forEach(function (k) {
        if (missingKeys.indexOf(k) < 0) missingKeys.push(k);
      });
      var cal = r.calibration || {};
      (cal.skipped || []).forEach(function (t) {
        if (skipped.indexOf(t) < 0) skipped.push(t);
      });
    });

    if (!missingKeys.length && !skipped.length) {
      host.innerHTML = '<li class="is-ok">未检测到降级项：宏观指标齐备，校准全部按预期生效。</li>';
      return;
    }

    var items = missingKeys.map(function (k) {
      return MISSING_TEXT[k] ? MISSING_TEXT[k] : (k + ' 取不到 → 相关宏观校准项被跳过');
    });
    var extra = skipped.map(function (t) { return '部分标的跳过了该校准：' + t; });

    host.innerHTML = items.concat(extra).map(function (t) { return '<li>' + esc(t) + '</li>'; }).join('');
  }

  /* ---------------------------------------------------------
     视图 4：数据可得性
     状态来源优先级：window.DATA_SOURCES 注入 > 后端 /api/sources 通道探测
                   > 最近一次运行结果里的字段覆盖率 > 前端默认表
     --------------------------------------------------------- */
  var AVAIL_STATUS = {
    ok: { label: '可得', cls: 'is-ok', dot: 'dot-ok' },
    degraded: { label: '降级', cls: 'is-degraded', dot: 'dot-warn' },
    missing: { label: '不可得', cls: 'is-missing', dot: 'dot-err' },
    unknown: { label: '未知', cls: 'is-unknown', dot: 'dot-idle' }
  };

  var AVAIL_FIELDS = [
    { key: 'price', name: '现价', sub: '最新成交价', metric: 'price', channel: 'realtime', sourceHint: '实时行情通道',
      note: 'Stage3 技术择时、买入区间与止损的基准价；缺失会直接导致该标的被剔除。' },
    { key: 'history', name: '历史行情', sub: '日线序列', channel: 'history', sourceHint: '历史行情通道',
      note: 'MA200、GARCH 波动率预测与放量判定都依赖历史日线。' },
    { key: 'valuation', name: 'PE / PB / 市值', sub: '估值分位与打分', metric: 'pe_ttm', channel: 'fundamentals', sourceHint: '基本面通道',
      note: 'Stage1 动态 PE 阈值（中位数 × 0.8）与打分权重 PE 分位 0.2 的输入。' },
    { key: 'pb', name: 'PB 市净率', sub: '估值参考', metric: 'pb', channel: 'fundamentals', sourceHint: '东财快照 / 百度估值 / 总市值÷归母权益',
      note: '全市场快照（东财）直接给市净率；缺失时用「总市值 ÷ 归母股东权益」推导（归母权益取自新浪资产负债表，与商誉同一份报表）。' },
    { key: 'debt_ratio', name: '负债率', sub: '硬排除阈值 60%', metric: 'debt_ratio', channel: 'fundamentals', sourceHint: '基本面通道',
      note: '负债率 > 60% 触发硬排除；取不到时该标的按「不可用」处理而不是放行。' },
    { key: 'roe_3yr', name: 'ROE（3 年）', sub: '打分权重 0.3', metric: 'roe_3yr', channel: 'fundamentals', sourceHint: '基本面通道',
      note: 'Stage1 打分权重最高的两项之一（ROE 0.3），缺失会直接改变排序。' },
    { key: 'dividend_yield', name: '股息率', sub: '打分权重 0.3', metric: 'dividend_yield', channel: 'fundamentals', sourceHint: '基本面通道',
      note: 'Stage1 打分权重 0.3；缺失时红利属性无法参与打分。' },
    { key: 'fcf', name: '自由现金流 FCF', sub: '打分权重 0.2', metric: 'fcf', channel: 'fundamentals', sourceHint: '基本面通道',
      note: 'Stage1 打分权重 0.2，同时是研究 agent 判断「利润是否转化为现金」的关键输入。' },
    { key: 'goodwill', name: '商誉 / 净资产', sub: '硬排除阈值 30%', metric: 'goodwill_to_equity', channel: 'fundamentals',
      sourceHint: '新浪资产负债表（akshare）', note: '商誉占权益 > 30% 触发硬排除；由新浪资产负债表「商誉」÷「归属于母公司股东权益合计」得到。' },
    { key: 'ipo_date', name: '上市时间', sub: '硬排除 IPO < 1 年', metric: 'list_date', altMetric: 'list_days', channel: 'fundamentals',
      sourceHint: '新浪交易所名录（批量）', note: '上市不足 1 年触发硬排除；来自深交所/上交所名录的上市日期，全市场一次取回。' },
    { key: 'industry', name: '行业', sub: '申万一级 / 证监会分类', metric: 'sw_l1', altMetric: 'industry', channel: 'fundamentals',
      sourceHint: '基本面通道', note: 'Stage2 申万一级行业限额（同行业最多 1 只）与高外债行业排除规则的输入。' },
    { key: 'main_outflow', name: '主力资金流', sub: '5 日净流出比阈值 5%', metric: 'main_outflow_5d_ratio', channel: 'fundamentals',
      sourceHint: '东财主力净流实测 / 日线成交额代理', note: '净流出比 > 5% 触发 Stage3 剔除；在 Stage3 复用已拉取日线计算。' },
    { key: 'ma200', name: 'MA200', sub: 'Stage3 跌破剔除', metric: 'ma200', channel: 'history',
      sourceHint: '需历史行情序列（>=60 个交易日）', note: '收盘价跌破 MA200 且放量即剔除；不足 60 日跳过均线规则，不造近似值。' },
    { key: 'us10y', name: 'US10Y', sub: '美债 10 年期收益率', macroKeys: ['us10y'], channel: 'macro', sourceHint: 'FRED 宏观通道 / akshare 中债美债',
      note: '> 5% 时压制科技股权重；不可得时折现率校准按铁律跳过，不猜测数值。' },
    { key: 'gpr', name: 'GPR', sub: '地缘政治风险指数', macroKeys: ['gpr_percentile', 'gpr_index'], channel: 'macro',
      sourceHint: 'Caldara-Iacoviello 官方月度指数（可用 QUANT_GPR_ENDPOINT 覆盖）', note: '> 60 分位时排除航空、旅游、高外债行业并收紧止损。' },
    { key: 'eu_spread', name: '欧元区利差', sub: '法德国债利差（bp）', macroKeys: ['eu_spread_bp'], channel: 'macro',
      sourceHint: 'ECB 10Y 收敛标准利率（可用 QUANT_EU_SPREAD_ENDPOINT 覆盖）', note: '仅采用法德 10Y 真实利差；> 150bp 时直接在合意阶段提高防守型席位权重。' }
  ];

  /* 后端 /api/sources 的 notes 按关键词回写到对应字段的备注里 */
  var AVAIL_NOTE_RULES = [
    { key: 'us10y', keywords: ['US10Y', 'FRED'] },
    { key: 'valuation', keywords: ['Tushare', 'PE', '市值'] },
    { key: 'dividend_yield', keywords: ['股息', '分红'] },
    { key: 'fcf', keywords: ['FCF', '现金流'] },
    { key: 'goodwill', keywords: ['商誉'] },
    { key: 'ipo_date', keywords: ['上市', 'IPO'] },
    { key: 'history', keywords: ['Baostock', '历史行情'] },
    { key: 'price', keywords: ['Hengsheng', 'akshare', '实时行情'] },
    { key: 'industry', keywords: ['行业'] },
    { key: 'gpr', keywords: ['GPR'] },
    { key: 'eu_spread', keywords: ['利差'] },
    { key: 'main_outflow', keywords: ['资金流'] }
  ];

  var AVAIL_FIXES = [
    { env: 'QUANT_US10Y_VALUE', title: '手动给定 US10Y', fields: ['US10Y'],
      body: '直接写入小数（例：0.0522 表示 5.22%），优先级最高；FRED 不可达时也能用。' },
    { env: 'QUANT_US10Y_ENDPOINT', title: 'US10Y 替代取数端点', fields: ['US10Y'],
      body: '指向返回 JSON 的端点（字段 value / yield / us10y / percent / level 任一）。' },
    { env: 'FRED_API_KEY', title: 'FRED 宏观通道', fields: ['US10Y'],
      body: '填入 FRED API Key 后 US10Y 走官方接口；留空则只走免 Key 的 fredgraph.csv 通道。' },
    { env: 'TUSHARE_TOKEN', title: 'Tushare Pro 财务快照', fields: ['PE / PB / 市值', '股息率', 'FCF', '商誉 / 净资产', '上市时间', '主力资金流'],
      body: '补齐全市场 PE / PB / 市值快照与部分财务字段；未配置时基本面回落到 akshare（百度估值 + 新浪财务摘要）。' },
    { env: 'QUANT_GPR_ENDPOINT', title: 'GPR 地缘风险指数（覆盖默认口径）', fields: ['GPR'],
      body: '默认走 Caldara-Iacoviello 官方月度指数；想换成自家口径时填这个端点。' },
    { env: 'QUANT_EU_SPREAD_ENDPOINT', title: '欧元区（法德）利差（覆盖默认口径）', fields: ['欧元区利差'],
      body: '默认走 ECB 10Y 收敛标准利率；想换成自家口径时填这个端点。' },
    { env: null, title: '技术面补全（MA200 / 主力资金流）', fields: ['MA200', '主力资金流', '历史行情'],
      body: '后端已接好历史行情（akshare 优先，Baostock / 同花顺连接器兜底）与东财主力资金流实测通道，并在 Stage3 复用已下载日线。' }
  ];

  function availReports() {
    var res = state.result;
    return (res && Array.isArray(res.reports)) ? res.reports : [];
  }

  function availChannelNames(group) {
    var s = state.sources || {};
    var list = Array.isArray(s[group]) ? s[group] : [];
    return list.map(function (i) { return i && i.name; }).filter(Boolean);
  }

  function availAvailableNames(group) {
    var s = state.sources || {};
    var list = Array.isArray(s[group]) ? s[group] : [];
    return list.filter(function (i) { return i && i.available; }).map(function (i) { return i.name; }).filter(Boolean);
  }

  function availCoverage(metricKey) {
    var reports = availReports();
    if (!reports.length) return null;
    var hits = 0;
    reports.forEach(function (r) {
      var m = (r && r.metrics) || {};
      var v = m[metricKey];
      if (v !== null && v !== undefined && v !== '') hits++;
    });
    return hits / reports.length;
  }

  function availMacroMissing() {
    var map = {};
    availReports().forEach(function (r) {
      (r && r.macro_missing || []).forEach(function (k) { map[k] = true; });
    });
    var res = state.result;
    var summary = (res && res.summary) || {};
    (summary.macro_missing || []).forEach(function (k) { map[k] = true; });
    return map;
  }

  function availOverrides() {
    var o = window.DATA_SOURCES;
    return (o && typeof o === 'object') ? o : {};
  }

  function availStatusOf(field, ctx) {
    var ov = ctx.overrides[field.key];
    if (ov && ov.status && AVAIL_STATUS[ov.status]) return ov.status;
    if (field.staticStatus) return field.staticStatus;
    if (field.macroKeys) {
      for (var i = 0; i < field.macroKeys.length; i++) {
        if (ctx.macroMissing[field.macroKeys[i]]) return 'missing';
      }
      return availAvailableNames('macro').length ? 'ok' : 'degraded';
    }
    if (field.metric) {
      var cov = availCoverage(field.metric);
      if (cov === null) return 'unknown';
      if (cov >= 0.999) return 'ok';
      if (cov > 0) return 'degraded';
      if (field.altMetric) {
        var alt = availCoverage(field.altMetric);
        if (alt !== null && alt > 0) return 'degraded';
      }
      return 'missing';
    }
    if (field.channel) {
      return availAvailableNames(field.channel).length ? 'ok' : 'missing';
    }
    return 'unknown';
  }

  function availSourceOf(field, ctx) {
    var ov = ctx.overrides[field.key];
    if (ov && ov.source) return ov.source;
    var base = field.sourceHint || '—';
    var names = field.channel ? availAvailableNames(field.channel) : [];
    var all = field.channel ? availChannelNames(field.channel) : [];
    if (field.macroKeys) {
      return base + (names.length ? '｜当前宏观通道：' + names.join(' / ') : '｜当前宏观通道全部不可用');
    }
    if (names.length) return names.join(' / ') + '（' + base + '）';
    if (all.length) return '无可用通道（' + base + '：' + all.join(' / ') + '）';
    return base + '（未探测到通道）';
  }

  function availNoteOf(field, ctx, status) {
    var ov = ctx.overrides[field.key];
    if (ov && ov.note) return ov.note;
    var parts = [];
    if (field.note) parts.push(field.note);
    if (field.metric) {
      var total = availReports().length;
      var cov = availCoverage(field.metric);
      if (total && cov !== null) parts.push('覆盖率 ' + Math.round(cov * total) + '/' + total + ' 只标的。');
      if (field.altMetric) {
        var altCov = availCoverage(field.altMetric);
        var altTotal = availReports().length;
        if (altTotal && altCov !== null && altCov < 1) {
          parts.push('备用口径 ' + field.altMetric + ' 覆盖 ' + Math.round(altCov * altTotal) + '/' + altTotal + '。');
        }
      }
    }
    if (field.macroKeys && status === 'missing') {
      parts.push('最近一次运行已记入 macro_missing，相关校准按铁律跳过。');
    }
    var extra = ctx.noteMatches[field.key] || [];
    parts = parts.concat(extra);
    return parts.join(' ');
  }

  function renderAvailability() {
    var ctx = {
      overrides: availOverrides(),
      macroMissing: availMacroMissing(),
      noteMatches: {}
    };

    /* 后端 notes → 字段备注回写（一条 note 可命中多个字段） */
    var notes = (state.sources && Array.isArray(state.sources.notes)) ? state.sources.notes : [];
    notes.forEach(function (n) {
      var s = String(n);
      AVAIL_NOTE_RULES.forEach(function (rule) {
        for (var i = 0; i < rule.keywords.length; i++) {
          if (s.indexOf(rule.keywords[i]) >= 0) {
            if (!ctx.noteMatches[rule.key]) ctx.noteMatches[rule.key] = [];
            ctx.noteMatches[rule.key].push('后端提示：' + s);
            break;
          }
        }
      });
    });

    var rows = AVAIL_FIELDS.map(function (f) {
      var status = availStatusOf(f, ctx);
      return { field: f, status: status, source: availSourceOf(f, ctx), note: availNoteOf(f, ctx, status) };
    });

    var counts = { ok: 0, degraded: 0, missing: 0, unknown: 0 };
    rows.forEach(function (r) { counts[r.status]++; });

    /* 概览卡片 */
    $('avail-summary').innerHTML = [
      { cls: 'is-ok', label: '可得', value: counts.ok, sub: '字段在最近一次运行中全部标的有值' },
      { cls: 'is-degraded', label: '降级', value: counts.degraded, sub: '有替代口径，但精度或口径下降' },
      { cls: 'is-missing', label: '不可得', value: counts.missing, sub: '当前取不到，相关规则按铁律跳过' }
    ].map(function (c) {
      return '<div class="avail-stat ' + c.cls + '">' +
        '<span class="avail-stat-label"><span class="dot ' + (c.cls === 'is-ok' ? 'dot-ok' : c.cls === 'is-degraded' ? 'dot-warn' : 'dot-err') + '" aria-hidden="true"></span>' +
        esc(c.label) + '</span>' +
        '<span class="avail-stat-value">' + c.value + '</span>' +
        '<span class="avail-stat-sub">' + esc(c.sub) + '</span></div>';
    }).join('') +
      '<div class="avail-stat"><span class="avail-stat-label">共检查字段</span>' +
      '<span class="avail-stat-value">' + rows.length + '</span>' +
      '<span class="avail-stat-sub">' + (counts.unknown ? counts.unknown + ' 项状态未知（尚无运行结果）' : '状态全部来自真实运行结果') + '</span></div>';

    /* 明细表 */
    $('avail-tbody').innerHTML = rows.map(function (r) {
      var st = AVAIL_STATUS[r.status] || AVAIL_STATUS.unknown;
      return '<tr>' +
        '<td class="avail-field">' + esc(r.field.name) + '<small>' + esc(r.field.sub || '') + '</small></td>' +
        '<td><span class="avail-status ' + st.cls + '"><span class="dot ' + st.dot + '" aria-hidden="true"></span>' + st.label + '</span></td>' +
        '<td class="avail-source">' + esc(r.source) + '</td>' +
        '<td class="avail-note">' + esc(r.note) + '</td>' +
        '</tr>';
    }).join('');

    /* 怎么补 */
    $('avail-fix').innerHTML = AVAIL_FIXES.map(function (f) {
      var envHtml = f.env
        ? '<code class="fix-env">' + esc(f.env) + '</code>'
        : '<code class="fix-env">无需配置</code>';
      return '<li><strong>' + esc(f.title) + '</strong> ' + envHtml + ' — ' + esc(f.body) +
        '<span class="fix-fields">影响字段：' + esc((f.fields || []).join('、')) + '</span></li>';
    }).join('');

    /* 后端 notes */
    $('avail-notes').innerHTML = notes.length
      ? notes.map(function (n) { return '<li>' + esc(n) + '</li>'; }).join('')
      : '<li>后端未返回 notes（接口不可达时为演示数据）。</li>';

    $('avail-summary-text').textContent = '状态按「可得 · 降级 · 不可得」三档统计，结论来自最近一次真实运行结果与后端 /api/sources 通道探测。';

    /* 顶栏快捷入口的状态点 */
    var dot = $('avail-quick-dot');
    if (dot) {
      var worst = counts.missing > 0 ? 'dot-err' : (counts.degraded > 0 ? 'dot-warn' : 'dot-ok');
      dot.className = 'dot ' + worst;
    }
  }

  /* ---------------------------------------------------------
     视图 5：运行台
     --------------------------------------------------------- */
  function logLine(stage, message, kind) {
    var list = $('run-log');
    var empty = q('.log-empty', list);
    if (empty) list.removeChild(empty);
    var li = document.createElement('li');
    if (kind) li.className = 'is-' + kind;
    li.innerHTML = '<span class="log-time">' + nowClock() + '</span>' +
      '<span class="log-stage">' + esc(stage || '') + '</span>' + esc(message || '');
    list.appendChild(li);
    list.scrollTop = list.scrollHeight;
    var n = qa('li', list).length;
    $('run-log-meta').textContent = n + ' 条';
  }

  function setProgress(stage, message, pct) {
    $('run-stage').textContent = stage || '运行中';
    $('run-msg').textContent = message || '';
    var p = Math.max(0, Math.min(100, isNum(pct) ? pct : 0));
    $('run-pct').textContent = Math.round(p) + '%';
    $('run-bar').style.width = p + '%';
    $('run-bar-outer').setAttribute('aria-valuenow', String(Math.round(p)));
  }

  function setRunning(running) {
    state.running = running;
    var btn = $('btn-run');
    btn.disabled = running;
    btn.textContent = running ? '运行中…' : '开始选股';
    $('run-hint').textContent = running ? '同一时刻只允许一个任务运行。' : '';
  }

  function updateExportButton() {
    var btn = $('btn-export');
    var meta = $('export-meta');
    if (!btn) return;
    if (state.demo) {
      btn.disabled = true;
      meta.textContent = '演示模式（后端未连接）无法导出真实 CSV。';
      return;
    }
    if (state.taskId) {
      btn.disabled = false;
      meta.textContent = '导出 task_id=' + state.taskId + ' 的结果 CSV。';
    } else {
      btn.disabled = true;
      meta.textContent = '运行一次选股后可导出结果。';
    }
  }

  function submitRun(ev) {
    ev.preventDefault();
    var errBox = $('run-error');
    errBox.hidden = true;

    var market = $('run-market').value;
    var top = parseInt($('run-top').value, 10);
    var enrich = parseInt($('run-enrich').value, 10);
    var deep = $('run-deep').checked;
    var us10yRaw = $('run-us10y').value.trim();
    var us10y = us10yRaw === '' ? null : parseFloat(us10yRaw);

    if (!isFinite(top) || top < 1 || top > 50) {
      errBox.hidden = false;
      errBox.innerHTML = '<strong>参数越界：</strong>Top N 必须在 1 – 50 之间。';
      return;
    }
    if (!isFinite(enrich) || enrich < 1 || enrich > 600) {
      errBox.hidden = false;
      errBox.innerHTML = '<strong>参数越界：</strong>基本面补全额度必须在 1 – 600 之间。';
      return;
    }
    if (us10y !== null && !isFinite(us10y)) {
      errBox.hidden = false;
      errBox.innerHTML = '<strong>参数错误：</strong>US10Y 必须是数字（小数，如 0.043）或留空。';
      return;
    }

    if (state.demo) {
      errBox.hidden = false;
      errBox.innerHTML = '<strong>无法启动任务：</strong>后端未连接（当前为演示数据）。启动服务后点击「刷新」再运行。';
      return;
    }

    setRunning(true);
    setProgress('提交中', '正在提交选股任务…', 0);

    // 市场状态：留空 = 后端自动探测；指定则覆盖（决定 Stage3 阈值与席位路由）
    var regimeSel = $('run-regime');
    var regimeState = regimeSel ? String(regimeSel.value || '').trim() : '';

    fetchJson('/api/run', {
      method: 'POST',
      body: {
        market: market,
        top: top,
        enrich_limit: enrich,
        deep_dive: deep,
        us10y: us10y,
        regime_state: regimeState || null
      }
    }).then(function (data) {
      state.taskId = data.task_id;
      $('run-task-id').textContent = 'task_id=' + data.task_id;
      logLine('submit', '任务已提交：market=' + market + ' top=' + top + ' enrich_limit=' + enrich +
        ' deep_dive=' + deep + ' regime=' + (regimeState || '自动探测'), 'done');
      startPolling(data.task_id);
    }).catch(function (err) {
      setRunning(false);
      if (err.status === 409) {
        errBox.hidden = false;
        errBox.innerHTML = '<strong>任务冲突（409）：</strong>' + esc(err.message) +
          '<br>已有任务在运行，请等待其完成后再提交。';
        logLine('conflict', err.message, 'error');
      } else {
        errBox.hidden = false;
        errBox.innerHTML = '<strong>启动失败：</strong>' + esc(err.message);
        logLine('error', err.message, 'error');
      }
    });
  }

  function startPolling(taskId) {
    stopPolling();
    pollTask(taskId);
    state.pollTimer = window.setInterval(function () { pollTask(taskId); }, 2000);
  }

  function stopPolling() {
    if (state.pollTimer) { window.clearInterval(state.pollTimer); state.pollTimer = null; }
  }

  function pollTask(taskId) {
    fetchJson('/api/run/' + encodeURIComponent(taskId)).then(function (s) {
      setProgress(s.stage || s.status, s.message, s.pct);
      logLine(s.stage || s.status, s.message || ('状态：' + s.status));
      if (s.status === 'done') {
        stopPolling();
        setRunning(false);
        logLine('done', '任务完成，耗时 ' + (isNum(s.elapsed_s) ? s.elapsed_s + 's' : DASH), 'done');
        loadTaskResult(taskId);
      } else if (s.status === 'error') {
        stopPolling();
        setRunning(false);
        var msg = (s.error && (s.error.message || s.error)) || s.message || '未知错误';
        $('run-error').hidden = false;
        $('run-error').innerHTML = '<strong>任务失败：</strong>' + esc(msg);
        logLine('error', String(msg), 'error');
      }
    }).catch(function (err) {
      stopPolling();
      setRunning(false);
      $('run-error').hidden = false;
      $('run-error').innerHTML = '<strong>进度查询失败：</strong>' + esc(err.message);
    });
  }

  function loadTaskResult(taskId) {
    fetchJson('/api/run/' + encodeURIComponent(taskId) + '/result').then(function (data) {
      state.result = data;
      renderResultViews();
      updateExportButton();
      switchView('results');
      logLine('result', '结果已刷新，已切换到「选股结果」。', 'done');
    }).catch(function (err) {
      $('run-error').hidden = false;
      $('run-error').innerHTML = '<strong>结果拉取失败：</strong>' + esc(err.message);
    });
  }

  function exportCsv() {
    if (!state.taskId) {
      $('export-meta').textContent = '缺少 task_id，无法导出。';
      return;
    }
    var url = buildUrl('/api/run/' + encodeURIComponent(state.taskId) + '/export.csv', resolvedBase);
    var a = document.createElement('a');
    a.href = url;
    a.setAttribute('download', 'defensive-quant-' + state.taskId + '.csv');
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    $('export-meta').textContent = '已请求导出 task_id=' + state.taskId + '。';
  }

  /* ---------------------------------------------------------
     视图切换 / 事件
     --------------------------------------------------------- */
  var VIEWS = ['overview', 'attack', 'results', 'transparency', 'availability', 'console'];

  function parseHash() {
    var raw = String(window.location.hash || '').replace(/^#/, '');
    var parts = raw.split('/');
    var view = parts[0] || 'overview';
    if (VIEWS.indexOf(view) < 0) view = 'overview';
    return { view: view, code: parts[1] ? decodeURIComponent(parts[1]) : null };
  }

  function switchView(view, fromHash) {
    if (VIEWS.indexOf(view) < 0) view = 'overview';
    state.view = view;
    qa('.nav-tab').forEach(function (tab) {
      var active = tab.getAttribute('data-view') === view;
      tab.classList.toggle('is-active', active);
      tab.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    qa('.view').forEach(function (sec) {
      sec.hidden = sec.id !== 'view-' + view;
    });
    if (view === 'attack') {
      renderAttack();
    }
    if (!fromHash) {
      var target = '#' + view;
      if (window.location.hash !== target) window.location.hash = target;
    }
    window.scrollTo(0, 0);
    // 顶栏标题跟随当前视图
    var active = qa('.nav-tab').filter(function (t) {
      return t.getAttribute('data-view') === view;
    })[0];
    if (active) {
      var title = $('page-title');
      var sub = $('page-sub');
      if (title && active.getAttribute('data-title')) {
        title.textContent = active.getAttribute('data-title');
      }
      if (sub && active.getAttribute('data-sub')) {
        sub.textContent = active.getAttribute('data-sub');
      }
    }
  }

  function applyHash() {
    var h = parseHash();
    switchView(h.view, true);
    if (h.code && h.view === 'results') {
      if (h.code === state.drawerCode) return;
      if (!state.booted) { pendingCode = h.code; return; }
      openDrawer(h.code);
    } else if (h.code && h.view === 'attack') {
      // #attack/<code>：直接选中标的（攻防态势视图里的单股重研）
      state.attack.code = h.code;
      renderAttackPicker();
    } else if (state.drawerCode) {
      closeDrawer(true);
    }
  }

  function bindEvents() {
    qa('.nav-tab').forEach(function (tab) {
      tab.addEventListener('click', function () { switchView(tab.getAttribute('data-view')); });
    });

    /* 单股攻防重研：选股 → 运行 → 看席位输出 */
    var attackCode = $('attack-code');
    if (attackCode) {
      attackCode.addEventListener('change', function () {
        state.attack.code = attackCode.value || null;
        var btn = $('btn-attack-run');
        if (btn) btn.disabled = !attackCode.value || state.attack.status === 'running';
        if (attackCode.value) previewReportSeats(attackCode.value);
      });
    }
    var attackRun = $('btn-attack-run');
    if (attackRun) {
      attackRun.addEventListener('click', function () { startAttackRun(); });
    }
    var drawerAttack = $('btn-drawer-attack');
    if (drawerAttack) {
      drawerAttack.addEventListener('click', function () {
        var code = state.drawerCode;
        if (!code) return;
        closeDrawer(true);
        state.attack.code = code;
        switchView('attack');
        renderAttackPicker();
        var sel = $('attack-code');
        if (sel) sel.value = code;
        window.location.hash = '#attack/' + code;
      });
    }

    /* 顶栏快捷入口 → 数据可得性视图 */
    var quickAvail = $('btn-goto-availability');
    if (quickAvail) {
      quickAvail.addEventListener('click', function () { switchView('availability'); });
    }

    window.addEventListener('hashchange', function () { applyHash(); });

    $('btn-refresh').addEventListener('click', function () {
      resolvedBase = null;
      state.booted = false;
      pendingCode = parseHash().code;
      setConn('idle', '连接中…');
      boot();
    });

    $('btn-toggle-status').addEventListener('click', function () {
      var extra = $('status-extra');
      var btn = $('btn-toggle-status');
      var show = extra.hidden;
      extra.hidden = !show;
      btn.setAttribute('aria-expanded', show ? 'true' : 'false');
      btn.textContent = show ? '收起缓存目录' : '展开缓存目录';
    });

    /* 结论筛选 */
    qa('#judgment-filter .seg-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        qa('#judgment-filter .seg-btn').forEach(function (b) {
          b.classList.remove('is-active');
          b.setAttribute('aria-pressed', 'false');
        });
        btn.classList.add('is-active');
        btn.setAttribute('aria-pressed', 'true');
        state.filters.judgment = btn.getAttribute('data-judgment');
        renderTable();
      });
    });

    $('industry-filter').addEventListener('change', function () {
      state.filters.industry = this.value;
      renderTable();
    });

    var searchTimer = null;
    $('search-input').addEventListener('input', function () {
      var v = this.value;
      if (searchTimer) window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(function () {
        state.filters.keyword = v.trim();
        renderTable();
      }, 160);
    });

    /* 表头排序 */
    qa('#results-table thead th[data-sort]').forEach(function (th) {
      th.querySelector('.th-sort').addEventListener('click', function () {
        var key = th.getAttribute('data-sort');
        if (state.filters.sortKey === key) {
          state.filters.sortDir = state.filters.sortDir === 'asc' ? 'desc' : 'asc';
        } else {
          state.filters.sortKey = key;
          state.filters.sortDir = (NUMERIC_SORTS.indexOf(key) >= 0) ? 'desc' : 'asc';
        }
        renderTable();
      });
    });

    /* 结果行点击 → 抽屉 */
    $('results-tbody').addEventListener('click', function (ev) {
      var tr = ev.target.closest ? ev.target.closest('tr[data-code]') : null;
      if (tr) openDrawer(tr.getAttribute('data-code'));
    });
    $('results-tbody').addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      var tr = ev.target.closest ? ev.target.closest('tr[data-code]') : null;
      if (tr) { ev.preventDefault(); openDrawer(tr.getAttribute('data-code')); }
    });

    /* 抽屉 */
    $('drawer-close').addEventListener('click', closeDrawer);
    $('drawer-scrim').addEventListener('click', closeDrawer);
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && !$('drawer').hidden) { closeDrawer(); }
      if (ev.key === 'Tab' && !$('drawer').hidden) trapFocus(ev);
    });

    /* 运行台 */
    $('run-form').addEventListener('submit', submitRun);
    $('btn-export').addEventListener('click', exportCsv);
  }

  function trapFocus(ev) {
    var drawer = $('drawer');
    var focusables = qa('a[href], button:not([disabled]), input, select, textarea, [tabindex]:not([tabindex="-1"])', drawer)
      .filter(function (n) { return n.offsetParent !== null; });
    if (!focusables.length) return;
    var first = focusables[0], last = focusables[focusables.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
  }

  /* ---------------------------------------------------------
     初始化
     --------------------------------------------------------- */
  function init() {
    bindEvents();
    applyHash();
    setProgress('尚未运行', '—', 0);
    updateExportButton();
    // 市场态势条：两个前端共用 regime.js；状态是确定性计算的，前端只呈现
    if (window.QuantRegime) {
      window.QuantRegime.load().then(function () {
        renderOverviewStats();
        if (state.view === 'attack') renderAttack();
      });
    }
    boot();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
