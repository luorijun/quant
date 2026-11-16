/* ==========================================================
   平台视图：因子研究 / 回测 / 策略
   ------------------------------------------------------------
   对应后端 /api/platform/*（蒸馏自 QuantDinger 的能力）。
   约定与 app.js 一致：零构建、零 CDN、纯原生 JS + 手写 SVG。
   ========================================================== */
(function (global) {
  'use strict';

  var BASE = '/api/platform';
  var FONT = "system-ui, -apple-system, 'Segoe UI', 'Microsoft YaHei', sans-serif";
  var MONO = "ui-monospace, SFMono-Regular, Consolas, 'Microsoft YaHei', monospace";
  var C = {
    text: '#E6EAF2', bright: '#F5F8FD', dim: '#96A1B4', border: '#242C3A',
    borderStrong: '#35425A', primary: '#38BDF8', primarySoft: '#8AD8FB',
    up: '#F4544C', down: '#21BA72', warn: '#F5A524', panel: '#161C28'
  };

  var state = { factors: null, backtest: null, strategies: null, status: null, loaded: {},
                user: null, authRequired: false, authMode: 'login' };

  var TOKEN_KEY = 'qd_auth_token';

  function getToken() {
    try { return window.localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; }
  }

  function setToken(token) {
    try {
      if (token) window.localStorage.setItem(TOKEN_KEY, token);
      else window.localStorage.removeItem(TOKEN_KEY);
    } catch (e) { /* 隐私模式下忽略 */ }
  }

  /* ---------------------------------------------------------
     工具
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

  function fmtNum(v, digits) {
    if (!isNum(v)) return '—';
    return v.toFixed(digits === undefined ? 2 : digits);
  }

  function fmtPct(v, digits) {
    if (!isNum(v)) return '—';
    return (v * 100).toFixed(digits === undefined ? 2 : digits) + '%';
  }

  function fmtSigned(v, digits) {
    if (!isNum(v)) return '—';
    var s = (v * 100).toFixed(digits === undefined ? 2 : digits) + '%';
    return v > 0 ? '+' + s : s;
  }

  function show(el, on) { if (el) el.hidden = !on; }

  function setText(id, text) { var el = $(id); if (el) el.textContent = text; }

  /* 注意：调用点自带 BASE（api(BASE + '/strategies')），这里不要再加一次 */
  function api(path, options) {
    return apiFull(path, options);
  }

  /* 不加 BASE 前缀的请求（平台页要调防守型内核的 /api/*） */
  function apiFull(path, options) {
    var opts = options || {};
    var headers = { 'Accept': 'application/json' };
    var init = { method: opts.method || 'GET', headers: headers, cache: 'no-store' };
    var token = getToken();
    if (token) headers['Authorization'] = 'Bearer ' + token;
    if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    return fetch(path, init).then(function (resp) {
      return resp.text().then(function (raw) {
        var data = null;
        try { data = raw ? JSON.parse(raw) : null; } catch (e) { data = null; }
        if (!resp.ok) {
          var err = new Error('请求失败');
          err.status = resp.status;
          err.code = (data && data.error && data.error.code) || ('http_' + resp.status);
          err.detail = (data && data.error && data.error.message) || ('HTTP ' + resp.status);
          if (resp.status === 401) {
            // 令牌无效或缺失：清掉本地令牌并弹登录框
            setToken('');
            state.user = null;
            renderUserArea();
            openAuth('login', '请先登录后再操作');
          }
          throw err;
        }
        return data;
      });
    });
  }

  /* ---------------------------------------------------------
     SVG 图表
     --------------------------------------------------------- */
  function svgEl(tag, attrs) {
    var node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    if (attrs) {
      for (var k in attrs) {
        if (Object.prototype.hasOwnProperty.call(attrs, k) && attrs[k] !== null && attrs[k] !== undefined) {
          node.setAttribute(k, String(attrs[k]));
        }
      }
    }
    return node;
  }

  function svgText(str, attrs) {
    var node = svgEl('text', attrs);
    node.textContent = str;
    return node;
  }

  function clearHost(host) {
    while (host.firstChild) host.removeChild(host.firstChild);
  }

  /** 分位收益条形图：按分组收益正负着色（红涨绿跌）。 */
  function barChart(host, rows) {
    clearHost(host);
    if (!rows || !rows.length) {
      host.innerHTML = '<div class="state-inline">暂无数据。</div>';
      return;
    }
    var W = 640, H = 220, padL = 56, padR = 20, padT = 18, padB = 34;
    var values = rows.map(function (r) { return r.value || 0; });
    var max = Math.max.apply(null, values);
    var min = Math.min.apply(null, values.concat([0]));
    if (max === min) { max = max + 0.01; min = min - 0.01; }
    var span = max - min;
    var zeroY = padT + (max / span) * (H - padT - padB);
    var svg = svgEl('svg', { viewBox: '0 0 ' + W + ' ' + H, width: '100%', height: H, role: 'img' });

    svg.appendChild(svgEl('line', {
      x1: padL, y1: zeroY, x2: W - padR, y2: zeroY,
      stroke: C.borderStrong, 'stroke-width': 1
    }));
    svg.appendChild(svgText('0%', {
      x: padL - 8, y: zeroY + 4, fill: C.dim, 'font-size': 11,
      'text-anchor': 'end', 'font-family': MONO
    }));

    var slot = (W - padL - padR) / rows.length;
    var barW = Math.min(72, slot * 0.6);
    rows.forEach(function (row, i) {
      var value = row.value || 0;
      var y = value >= 0 ? zeroY - (value / span) * (H - padT - padB) : zeroY;
      var h = Math.max(2, Math.abs((value / span) * (H - padT - padB)));
      var x = padL + slot * i + (slot - barW) / 2;
      svg.appendChild(svgEl('rect', {
        x: x, y: y, width: barW, height: h, rx: 3,
        fill: value >= 0 ? C.up : C.down, opacity: 0.88
      }));
      svg.appendChild(svgText(fmtSigned(value, 1), {
        x: x + barW / 2, y: value >= 0 ? y - 6 : y + h + 14,
        fill: value >= 0 ? C.up : C.down, 'font-size': 11.5,
        'text-anchor': 'middle', 'font-family': MONO
      }));
      svg.appendChild(svgText(row.label, {
        x: x + barW / 2, y: H - 12, fill: C.dim, 'font-size': 12,
        'text-anchor': 'middle', 'font-family': FONT
      }));
    });
    host.appendChild(svg);
  }

  /** 净值曲线。points: [{x, y}] */
  function lineChart(host, points) {
    clearHost(host);
    if (!points || points.length < 2) {
      host.innerHTML = '<div class="state-inline">净值样本不足。</div>';
      return;
    }
    var W = 640, H = 220, padL = 62, padR = 18, padT = 16, padB = 26;
    var ys = points.map(function (p) { return p.y; });
    var min = Math.min.apply(null, ys);
    var max = Math.max.apply(null, ys);
    if (max === min) { max = max + Math.abs(max || 1) * 0.001; min = min - Math.abs(min || 1) * 0.001; }
    var span = max - min;
    var svg = svgEl('svg', { viewBox: '0 0 ' + W + ' ' + H, width: '100%', height: H, role: 'img' });

    function X(i) { return padL + (i / (points.length - 1)) * (W - padL - padR); }
    function Y(v) { return padT + (1 - (v - min) / span) * (H - padT - padB); }

    [0, 0.5, 1].forEach(function (f) {
      var v = min + span * f;
      var y = Y(v);
      svg.appendChild(svgEl('line', {
        x1: padL, y1: y, x2: W - padR, y2: y,
        stroke: C.border, 'stroke-width': 1, 'stroke-dasharray': '3 4'
      }));
      svg.appendChild(svgText(fmtThousands(v), {
        x: padL - 8, y: y + 4, fill: C.dim, 'font-size': 11,
        'text-anchor': 'end', 'font-family': MONO
      }));
    });

    var d = points.map(function (p, i) {
      return (i === 0 ? 'M' : 'L') + X(i).toFixed(2) + ' ' + Y(p.y).toFixed(2);
    }).join(' ');
    svg.appendChild(svgEl('path', {
      d: d, fill: 'none', stroke: C.primary, 'stroke-width': 2,
      'stroke-linejoin': 'round', 'stroke-linecap': 'round'
    }));

    var base = points[0].y;
    var last = points[points.length - 1].y;
    var color = last >= base ? C.up : C.down;
    svg.appendChild(svgEl('circle', {
      cx: X(points.length - 1), cy: Y(last), r: 4, fill: color
    }));
    svg.appendChild(svgText('起点 ' + fmtThousands(base), {
      x: padL, y: H - 8, fill: C.dim, 'font-size': 11, 'font-family': MONO
    }));
    svg.appendChild(svgText('终点 ' + fmtThousands(last) + '  ' + fmtSigned(last / base - 1, 2), {
      x: W - padR, y: H - 8, fill: color, 'font-size': 11.5,
      'text-anchor': 'end', 'font-family': MONO
    }));
    host.appendChild(svg);
  }

  function fmtThousands(v) {
    if (!isNum(v)) return '—';
    return Math.round(v).toLocaleString('zh-CN');
  }

  function kpiCards(host, cards) {
    host.innerHTML = cards.map(function (c) {
      return '<div class="kpi-card' + (c.primary ? ' is-primary' : '') + '">' +
        '<div class="kpi-label">' + esc(c.label) + '</div>' +
        '<div class="kpi-value">' + esc(c.value) + '</div>' +
        '<div class="kpi-sub">' + esc(c.sub || '') + '</div></div>';
    }).join('');
  }

  /* ---------------------------------------------------------
     视图 1：因子研究
     --------------------------------------------------------- */
  function loadFactors() {
    show($('factor-loading'), true);
    show($('factor-error'), false);
    show($('factor-empty'), false);
    show($('factor-body'), false);

    var holding = parseInt(($('factor-holding') || {}).value || '20', 10);
    var bench = api(BASE + '/factors/benchmark', { method: 'POST', body: { holdingDays: holding } });
    var research = api(BASE + '/factors/research', { method: 'POST', body: { holdingDays: holding } });

    Promise.all([
      research.then(function (d) { return { ok: true, data: d }; })
        .catch(function (e) { return { ok: false, error: e }; }),
      bench.then(function (d) { return { ok: true, data: d }; })
        .catch(function (e) { return { ok: false, error: e }; })
    ]).then(function (parts) {
      show($('factor-loading'), false);
      var r = parts[0], b = parts[1];
      if (!r.ok) {
        if (r.error.status === 404) { show($('factor-empty'), true); return; }
        // 样本不足是「还没到能算的时候」，不是故障：
        // 给引导（先跑一次带深度尽调的选股），别弹红色报错框。
        if (r.error.code === 'insufficient_samples') {
          show($('factor-empty'), true);
          var hint = $('factor-empty-hint');
          if (hint) {
            hint.textContent = '当前样本不够算 IC。'
              + 'IC 需要至少 3 只「有最终置信度 + 有前瞻收益」的标的：'
              + '请到「运行台」勾选「运行深度尽调」跑一次选股，再回来点「重新计算」。';
          }
          return;
        }
        show($('factor-error'), true);
        $('factor-error').textContent = '因子研究失败：' + r.error.detail;
        return;
      }
      state.factors = { research: r.data, benchmark: b.ok ? b.data : null };
      renderFactors();
    });
  }

  function renderFactors() {
    var pack = state.factors;
    if (!pack) return;
    var data = pack.research || {};
    var stats = data.statistics || {};

    show($('factor-body'), true);
    show($('factor-empty'), false);

    kpiCards($('factor-kpis'), [
      { label: 'IC', value: fmtNum(stats.ic, 4), sub: '皮尔逊相关（评分 vs 前瞻收益）', primary: true },
      { label: 'Rank-IC', value: fmtNum(stats.rank_ic, 4), sub: '斯皮尔曼相关（对异常值稳健）', primary: true },
      { label: '样本数', value: String(stats.sample_count || 0), sub: '同时具备评分与前瞻收益' },
      { label: '覆盖率', value: fmtPct(stats.coverage, 0), sub: '有效样本占比' }
    ]);
    setText('factor-meta', '持有期 ' + (($('factor-holding') || {}).value || '20') + ' 日');

    var buckets = data.quantileReturns || [];
    barChart($('factor-quantile-chart'), buckets.map(function (row) {
      return { label: 'Q' + row.quantile, value: row.mean_return };
    }));
    setText('factor-quantile-note',
      '按最终置信度分成 ' + buckets.length + ' 组，组内平均前瞻收益。单调上升说明排序真的有预测力。');

    var bench = pack.benchmark;
    var tbody = $('factor-bench-tbody');
    if (!bench || !(bench.rows || []).length) {
      tbody.innerHTML = '<tr><td colspan="7" class="state-inline">暂无因子基准结果。</td></tr>';
      setText('factor-bench-note', '');
      return;
    }
    tbody.innerHTML = bench.rows.map(function (row) {
      var cls = row.classification === 'significant' ? 'is-good'
        : row.classification === 'insufficient_data' ? 'is-muted' : '';
      var dir = row.direction === 'negative' ? '反向（高分跌）'
        : row.direction === 'positive' ? '正向（高分涨）' : '—';
      return '<tr>' +
        '<td>' + esc(row.factorId) + '</td>' +
        '<td class="num">' + esc(row.sampleCount) + '</td>' +
        '<td class="num">' + esc(fmtNum(row.rankIc, 4)) + '</td>' +
        '<td class="num">' + esc(fmtNum(row.pValue, 4)) + '</td>' +
        '<td class="num">' + esc(fmtNum(row.qValue, 4)) + '</td>' +
        '<td>' + esc(dir) + '</td>' +
        '<td class="' + cls + '">' + esc(classLabel(row.classification)) + '</td>' +
        '</tr>';
    }).join('');
    setText('factor-bench-note',
      'BH-FDR 校正；alpha=' + (bench.summary ? bench.summary.fdrAlpha : '—') +
      '，显著 ' + (bench.summary ? bench.summary.significantCount : 0) +
      ' 个，有方向但不显著 ' + (bench.summary ? bench.summary.directionalCount : 0) + ' 个。');
  }

  function classLabel(cls) {
    if (cls === 'significant') return '显著';
    if (cls === 'directional') return '有方向';
    if (cls === 'insufficient_data') return '数据不足';
    if (cls === 'null') return '无信号';
    return cls || '—';
  }

  /* ---------------------------------------------------------
     视图 2：回测
     --------------------------------------------------------- */
  function loadBacktest() {
    show($('bt-loading'), true);
    show($('bt-error'), false);
    show($('bt-empty'), false);
    show($('bt-body'), false);

    var holding = parseInt(($('bt-holding') || {}).value || '20', 10);
    api(BASE + '/backtest', { method: 'POST', body: { holdingDays: holding } })
      .then(function (data) {
        show($('bt-loading'), false);
        state.backtest = data;
        renderBacktest();
      })
      .catch(function (err) {
        show($('bt-loading'), false);
        if (err.status === 404) { show($('bt-empty'), true); return; }
        show($('bt-error'), true);
        $('bt-error').textContent = '回测失败：' + err.detail;
      });
  }

  function renderBacktest() {
    var data = state.backtest;
    if (!data) return;
    var metrics = data.metrics || {};

    show($('bt-body'), true);
    show($('bt-empty'), false);

    kpiCards($('bt-kpis'), [
      { label: '总收益', value: fmtSigned(metrics.totalReturn, 2), sub: '扣佣金与滑点', primary: true },
      { label: '夏普比率', value: fmtNum(metrics.sharpeRatio, 2), sub: '日频年化（√252）' },
      { label: '最大回撤', value: fmtPct(metrics.maxDrawdown, 2), sub: '逐日盯市口径' },
      { label: '胜率', value: fmtPct(metrics.winRate, 1), sub: '盈利交易占比' },
      { label: '盈亏比', value: fmtNum(metrics.profitFactor, 2), sub: '总盈利 / 总亏损' },
      { label: '交易 / 观察日', value: (metrics.totalTrades || 0) + ' / ' + (metrics.observationDays || 0), sub: '样本量偏小，结论需谨慎' }
    ]);
    setText('bt-meta', '持有期 ' + (($('bt-holding') || {}).value || '20') + ' 日');

    var curve = data.equityCurve || [];
    var dates = data.equityDates || [];
    lineChart($('bt-curve-chart'), curve.map(function (v, i) {
      return { x: i, y: v, label: dates[i] };
    }));
    setText('bt-curve-note', '逐日盯市净值；成本：佣金 ' +
      fmtPct(data.costModel ? data.costModel.commission : null, 3) +
      ' + 滑点 ' + fmtPct(data.costModel ? data.costModel.slippage : null, 3) + '（单边）。');

    var tbody = $('bt-trades-tbody');
    var trades = data.trades || [];
    tbody.innerHTML = trades.length ? trades.map(function (t) {
      var cls = t.pnl > 0 ? 'is-up' : (t.pnl < 0 ? 'is-down' : '');
      return '<tr>' +
        '<td>' + esc(t.ticker) + '</td>' +
        '<td class="num">' + esc(fmtNum(t.entryPrice, 2)) + '</td>' +
        '<td class="num">' + esc(fmtNum(t.exitPrice, 2)) + '</td>' +
        '<td>' + esc(exitLabel(t.exitReason)) + '</td>' +
        '<td class="num ' + cls + '">' + esc(fmtSigned(t.pnl, 2)) + '</td>' +
        '<td class="num">' + esc(fmtPct(t.weight, 1)) + '</td>' +
        '</tr>';
    }).join('') : '<tr><td colspan="6" class="state-inline">没有产生交易。</td></tr>';

    var skipped = data.skipped || [];
    var reasons = {};
    skipped.forEach(function (s) { reasons[s.reason] = (reasons[s.reason] || 0) + 1; });
    var parts = Object.keys(reasons).map(function (k) { return k + ' ×' + reasons[k]; });
    setText('bt-skipped-note', skipped.length ? ('未成交 ' + skipped.length + ' 只：' + parts.join('，')) : '全部标的都产生了交易。');
  }

  function exitLabel(reason) {
    if (reason === 'sell_zone') return '进入卖出区间';
    if (reason === 'stop_loss') return '触发止损';
    if (reason === 'time_exit') return '持到期';
    return reason || '—';
  }

  /* ---------------------------------------------------------
     视图 3：策略（用户自带策略）
     --------------------------------------------------------- */
  var STRATEGY_TEMPLATE = [
    'def initialize(context):',
    '    context.set_universe(["600519.SH", "000001.SZ"])',
    '    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])',
    '',
    '',
    'def handle_data(context, data):',
    '    order_target_percent("600519.SH", 0.3, reason="我的策略")'
  ].join('\n');

  function loadStrategies() {
    show($('strategy-loading'), true);
    show($('strategy-error'), false);

    Promise.all([
      api(BASE + '/status').then(function (d) { return { ok: true, data: d }; })
        .catch(function (e) { return { ok: false, error: e }; }),
      api(BASE + '/strategies').then(function (d) { return { ok: true, data: d }; })
        .catch(function (e) { return { ok: false, error: e }; })
    ]).then(function (parts) {
      show($('strategy-loading'), false);
      var st = parts[0], sg = parts[1];
      if (st.ok) { state.status = st.data; renderPlatformStatus(); }
      if (sg.ok) { state.strategies = sg.data.strategies || []; renderStrategies(); }
      else {
        show($('strategy-error'), true);
        $('strategy-error').textContent = '策略列表加载失败：' + sg.error.detail;
      }
    });
  }

  function renderPlatformStatus() {
    var s = state.status || {};
    var f = s.factors || {};
    var g = s.strategy || {};
    var store = s.storage || {};
    var cards = [
      { label: '因子库', value: f.available ? String(f.factorCount) : '未就绪', sub: '蒸馏自 QuantDinger', primary: true },
      { label: '策略契约', value: g.available ? '就绪' : '未就绪', sub: 'Strategy API V2 + 沙箱', primary: true },
      { label: '存储', value: store.available ? 'SQLite' : '未就绪', sub: store.dbPath || '' },
      { label: '鉴权模式', value: (s.auth && s.auth.required) ? '强制' : '本地免鉴权', sub: 'QUANT_PLATFORM_AUTH' },
      { label: '最近结果', value: s.latestResult ? '有' : '无', sub: '选股结果' },
      { label: '行情缓存', value: String(s.cachedHistories || 0), sub: '只股票的历史行情' }
    ];
    kpiCards($('platform-status-cards'), cards);
    setText('platform-status-note', '多用户策略平台能力自检');
  }

  function renderStrategies() {
    var rows = state.strategies || [];
    var tbody = $('strategy-tbody');
    show($('strategy-table-wrap'), true);
    tbody.innerHTML = rows.length ? rows.map(function (s) {
      var m = s.manifest || {};
      var universe = m.universe && m.universe.instruments ? m.universe.instruments.length : 0;
      var mine = state.user && Number(s.owner_id) === Number(state.user.id);
      return '<tr>' +
        '<td>' + esc(s.name) + (mine ? ' <span class="tag-own">我的</span>' : '') + '</td>' +
        '<td>' + esc(s.slug) + '</td>' +
        '<td>' + esc(m.strategyType || '—') + '</td>' +
        '<td>' + esc(s.visibility === 'public' ? '公开' : '私有') + '</td>' +
        '<td class="num">' + esc(universe) + '</td>' +
        '<td>' + esc(s.builtin ? '内置' : '用户') + '</td>' +
        '<td>' + esc((s.updated_at || '').replace('T', ' ').replace('Z', '')) + '</td>' +
        '<td><button type="button" class="btn btn-ghost btn-sm" data-run-strategy="' + esc(s.id) + '">回测</button></td>' +
        '</tr>';
    }).join('') : '<tr><td colspan="8" class="state-inline">还没有策略。</td></tr>';
    setText('strategy-list-meta', rows.length + ' 个策略可见');

    qa('[data-run-strategy]', tbody).forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = parseInt(btn.getAttribute('data-run-strategy'), 10);
        runStrategyBacktest(id);
      });
    });
  }

  function strategyFormPayload() {
    return {
      name: ($('strategy-name') || {}).value || '',
      code: ($('strategy-code') || {}).value || '',
      visibility: ($('strategy-visibility') || {}).value || 'private'
    };
  }

  function verifyStrategy() {
    var payload = strategyFormPayload();
    show($('strategy-form-error'), false);
    show($('strategy-manifest'), false);
    if (!payload.code.trim()) {
      show($('strategy-form-error'), true);
      $('strategy-form-error').textContent = '请先粘贴策略代码。';
      return;
    }
    setText('strategy-form-note', '正在沙箱中编译…');
    api(BASE + '/strategies/verify', { method: 'POST', body: { code: payload.code } })
      .then(function (data) {
        setText('strategy-form-note', data.valid ? '校验通过' : '校验未通过');
        if (data.manifest) {
          var pre = $('strategy-manifest');
          pre.hidden = false;
          pre.textContent = JSON.stringify(data.manifest, null, 2);
        }
      })
      .catch(function (err) {
        setText('strategy-form-note', '校验失败');
        show($('strategy-form-error'), true);
        $('strategy-form-error').textContent = err.detail || '编译失败';
      });
  }

  function saveStrategy() {
    var payload = strategyFormPayload();
    show($('strategy-form-error'), false);
    show($('strategy-manifest'), false);
    if (!payload.name.trim()) {
      show($('strategy-form-error'), true);
      $('strategy-form-error').textContent = '请填写策略名称。';
      return;
    }
    if (!payload.code.trim()) {
      show($('strategy-form-error'), true);
      $('strategy-form-error').textContent = '请先粘贴策略代码。';
      return;
    }
    setText('strategy-form-note', '正在编译并保存…');
    api(BASE + '/strategies', { method: 'POST', body: payload })
      .then(function (data) {
        setText('strategy-form-note', '已保存：' + (data.strategy ? data.strategy.slug : ''));
        if (data.strategy && data.strategy.manifest) {
          var pre = $('strategy-manifest');
          pre.hidden = false;
          pre.textContent = JSON.stringify(data.strategy.manifest, null, 2);
        }
        loadStrategies();
      })
      .catch(function (err) {
        setText('strategy-form-note', '保存失败');
        show($('strategy-form-error'), true);
        $('strategy-form-error').textContent = err.detail || '保存失败';
      });
  }

  /* ---------------------------------------------------------
     鉴权：登录 / 注册 / 当前用户
     --------------------------------------------------------- */
  function openAuth(mode, message) {
    state.authMode = mode === 'register' ? 'register' : 'login';
    qa('#auth-mode .seg-btn').forEach(function (btn) {
      var active = btn.getAttribute('data-mode') === state.authMode;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    show($('auth-email-row'), state.authMode === 'register');
    setText('auth-title', state.authMode === 'register' ? '注册' : '登录');
    setText('auth-note', message || (state.authMode === 'register'
      ? '注册后自动登录，你的策略会归属到你名下。'
      : '登录后，你的策略会归属到你名下。'));
    show($('auth-error'), false);
    show($('auth-modal'), true);
    show($('auth-scrim'), true);
    var input = $('auth-username');
    if (input) { try { input.focus(); } catch (e) { /* 忽略 */ } }
  }

  function closeAuth() {
    show($('auth-modal'), false);
    show($('auth-scrim'), false);
    show($('auth-error'), false);
  }

  function submitAuth() {
    var username = (($('auth-username') || {}).value || '').trim();
    var password = (($('auth-password') || {}).value || '');
    var email = (($('auth-email') || {}).value || '').trim();
    if (!username || !password) {
      show($('auth-error'), true);
      $('auth-error').textContent = '请填写用户名与密码。';
      return;
    }
    var path = state.authMode === 'register' ? '/auth/register' : '/auth/login';
    var body = { username: username, password: password };
    if (state.authMode === 'register' && email) body.email = email;
    setText('auth-note', state.authMode === 'register' ? '正在注册…' : '正在登录…');
    api(BASE + path, { method: 'POST', body: body })
      .then(function (data) {
        setToken(data.token);
        state.user = data.user;
        closeAuth();
        renderUserArea();
        setText('strategy-form-note', '已登录：' + (data.user ? data.user.username : ''));
        loadStrategies();
      })
      .catch(function (err) {
        show($('auth-error'), true);
        $('auth-error').textContent = err.detail || '操作失败';
        setText('auth-note', '');
      });
  }

  function logout() {
    setToken('');
    state.user = null;
    renderUserArea();
    setText('strategy-form-note', '已退出登录');
    loadStrategies();
  }

  function renderUserArea() {
    var pill = $('user-pill');
    if (!pill) return;
    if (state.user) {
      pill.innerHTML =
        '<span class="user-name" title="' + esc(state.user.username) + '">' +
        esc(state.user.username) + '</span>' +
        '<span class="user-role">' + esc(state.user.role || '') + '</span>' +
        '<button type="button" class="btn btn-ghost btn-sm" id="btn-auth-logout">退出</button>';
      var out = $('btn-auth-logout');
      if (out) out.addEventListener('click', logout);
    } else {
      pill.innerHTML = '<button type="button" class="btn btn-ghost btn-sm" id="btn-auth-open">登录</button>';
      var open = $('btn-auth-open');
      if (open) open.addEventListener('click', function () { openAuth('login'); });
    }
  }

  function checkAuth() {
    return api(BASE + '/status').then(function (data) {
      state.status = data;
      state.authRequired = !!(data.auth && data.auth.required);
      state.user = data.user || null;
      renderUserArea();
      renderPlatformStatus();
      return data;
    }).catch(function () { return null; });
  }

  /* ---------------------------------------------------------
     策略回测：把用户写的代码真正跑起来
     --------------------------------------------------------- */
  function renderStrategyRun(result) {
    var host = $('strategy-run-result');
    if (!host) return;
    var metrics = result.metrics || {};
    var trades = result.trades || [];
    var cards = [
      { label: '总收益', value: fmtSigned(metrics.totalReturn, 2), sub: '扣佣金与滑点', primary: true },
      { label: '夏普比率', value: fmtNum(metrics.sharpeRatio, 2), sub: '日频年化（√252）' },
      { label: '最大回撤', value: fmtPct(metrics.maxDrawdown, 2), sub: '逐日盯市口径' },
      { label: '胜率', value: fmtPct(metrics.winRate, 1), sub: '盈利交易占比' },
      { label: '交易 / 观察日', value: (metrics.totalTrades || 0) + ' / ' + (metrics.observationDays || 0), sub: '样本量偏小，结论需谨慎' }
    ];
    var rows = trades.slice(0, 30).map(function (t) {
      var cls = t.pnl > 0 ? 'is-up' : (t.pnl < 0 ? 'is-down' : '');
      return '<tr>' +
        '<td>' + esc(t.symbol) + '</td>' +
        '<td>' + esc(String(t.entryDate || '').slice(0, 10)) + '</td>' +
        '<td class="num">' + esc(fmtNum(t.entryPrice, 2)) + '</td>' +
        '<td>' + esc(String(t.exitDate || '').slice(0, 10)) + '</td>' +
        '<td class="num">' + esc(fmtNum(t.exitPrice, 2)) + '</td>' +
        '<td class="num ' + cls + '">' + esc(fmtSigned(t.pnl, 2)) + '</td>' +
        '<td>' + esc(t.reason || '—') + '</td>' +
        '</tr>';
    }).join('');
    host.hidden = false;
    host.innerHTML =
      '<h2>策略回测结果</h2>' +
      '<span class="panel-note">' + esc(result.startDate || '') + ' ~ ' + esc(result.endDate || '') +
      '，' + esc(result.barCount || 0) + ' 根 bar，标的 ' + esc((result.symbols || []).join(', ')) + '</span>' +
      '<div class="kpi-grid">' + cards.map(function (c) {
        return '<div class="kpi-card' + (c.primary ? ' is-primary' : '') + '">' +
          '<div class="kpi-label">' + esc(c.label) + '</div>' +
          '<div class="kpi-value">' + esc(c.value) + '</div>' +
          '<div class="kpi-sub">' + esc(c.sub || '') + '</div></div>';
      }).join('') + '</div>' +
      '<h2>交易明细</h2>' +
      '<div class="table-wrap"><table class="data-table">' +
      '<thead><tr><th scope="col">标的</th><th scope="col">买入日</th><th scope="col" class="num">买入价</th>' +
      '<th scope="col">卖出日</th><th scope="col" class="num">卖出价</th>' +
      '<th scope="col" class="num">净收益</th><th scope="col">原因</th></tr></thead>' +
      '<tbody>' + (rows || '<tr><td colspan="7" class="state-inline">没有产生交易。</td></tr>') + '</tbody>' +
      '</table></div>' +
      (trades.length > 30 ? '<p class="table-hint">仅显示前 30 笔，共 ' + trades.length + ' 笔。</p>' : '');
  }

  function runStrategyBacktest(strategyId) {
    var body = {};
    if (strategyId === undefined || strategyId === null) {
      var code = (($('strategy-code') || {}).value || '').trim();
      if (!code) {
        show($('strategy-form-error'), true);
        $('strategy-form-error').textContent = '请先粘贴策略代码。';
        return;
      }
      body.code = code;
      setText('strategy-form-note', '正在沙箱中编译并回测…');
      show($('strategy-form-error'), false);
      api(BASE + '/strategies/preview-backtest', { method: 'POST', body: body })
        .then(function (data) {
          setText('strategy-form-note', '回测完成');
          renderStrategyRun(data);
        })
        .catch(function (err) {
          setText('strategy-form-note', '回测失败');
          show($('strategy-form-error'), true);
          $('strategy-form-error').textContent = err.detail || '回测失败';
        });
      return;
    }
    setText('strategy-form-note', '正在回测策略 #' + strategyId + '…');
    api(BASE + '/strategies/' + strategyId + '/backtest', { method: 'POST', body: body })
      .then(function (data) {
        setText('strategy-form-note', '回测完成');
        renderStrategyRun(data);
      })
      .catch(function (err) {
        setText('strategy-form-note', '回测失败');
        show($('strategy-form-error'), true);
        $('strategy-form-error').textContent = err.detail || '回测失败';
      });
  }

  function loadAvailableSymbols() {
    return api(BASE + '/market-data/codes').then(function (data) {
      var list = data.symbols || [];
      var el = $('ai-symbols');
      if (el) {
        el.textContent = list.length
          ? ('可回测标的（' + list.length + ' 只，AI 只会从这些里选）：' + list.join('、'))
          : '当前没有行情缓存，先到「运行台」跑一次选股，AI 才有标的可用。';
      }
      return list;
    }).catch(function () {
      var el = $('ai-symbols');
      if (el) el.textContent = '可回测标的读取失败。';
      return [];
    });
  }

  /* ---------------------------------------------------------
     AI 策略助手（对话式 + diff 高亮）
     --------------------------------------------------------- */
  var aiHistory = [];

  function renderAiChat() {
    var host = $('ai-chat');
    if (!host) return;
    if (!aiHistory.length) {
      host.innerHTML = '<li class="ai-chat-empty">还没有对话。提问或直接描述你要的策略。</li>';
      return;
    }
    host.innerHTML = aiHistory.map(function (m) {
      var cls = m.role === 'user' ? 'ai-msg-user' : 'ai-msg-ai';
      var who = m.role === 'user' ? '你' : 'AI';
      return '<li class="ai-msg ' + cls + '"><span class="ai-msg-who">' + who + '</span>' +
        '<span class="ai-msg-text">' + esc(m.content) + '</span></li>';
    }).join('');
    host.scrollTop = host.scrollHeight;
  }

  function renderAiDiff(diff) {
    var host = $('ai-diff');
    if (!host) return;
    if (!diff || !diff.length) { host.innerHTML = ''; host.hidden = true; return; }
    host.hidden = false;
    host.innerHTML = '<div class="ai-diff-title">改动预览（绿=新增，红=删除）</div>' +
      '<pre class="ai-diff-body">' + diff.map(function (d) {
        var mark = d.op === 'add' ? '+' : (d.op === 'del' ? '-' : ' ');
        var cls = d.op === 'add' ? 'ai-diff-add' : (d.op === 'del' ? 'ai-diff-del' : '');
        return '<span class="' + cls + '">' + mark + ' ' + esc(d.text) + '</span>';
      }).join('\n') + '</pre>';
  }

  function generateWithAI(useCurrentCode) {
    var instruction = (($('ai-instruction') || {}).value || '').trim();
    if (!instruction) {
      show($('ai-error'), true);
      $('ai-error').textContent = '请先描述你的需求。';
      return;
    }
    show($('ai-error'), false);
    show($('ai-result'), false);
    var current = '';
    if (useCurrentCode) {
      current = (($('strategy-code') || {}).value || '').trim();
      if (!current) {
        show($('ai-error'), true);
        $('ai-error').textContent = '当前没有代码可改。';
        return;
      }
    }

    aiHistory.push({ role: 'user', content: instruction });
    renderAiChat();
    var input = $('ai-instruction');
    if (input) input.value = '';
    setText('ai-note', 'AI 正在思考…');

    var body = { instruction: instruction, history: aiHistory.slice(0, -1) };
    if (useCurrentCode) body.currentCode = current;

    api(BASE + '/strategies/ai-generate', { method: 'POST', body: body })
      .then(function (data) {
        aiHistory.push({ role: 'assistant', content: data.reply || data.explanation || '' });
        renderAiChat();
        setText('ai-note', data.valid
          ? (data.intent === 'ask'
            ? '已回答（未改代码）'
            : ('已生成' + (data.changed ? '并更新代码' : '') + '，通过沙箱校验' +
               (data.model ? '（' + data.model + '）' : '')))
          : '已生成，但未通过沙箱校验');

        if (data.intent === 'edit' && data.code) {
          var editor = $('strategy-code');
          if (editor) editor.value = data.code;
        }
        var result = $('ai-result');
        if (result) result.hidden = false;
        setText('ai-explanation', data.explanation || '');
        var notes = $('ai-notes');
        if (notes) {
          notes.innerHTML = (data.notes || []).map(function (n) {
            return '<li>' + esc(n) + '</li>';
          }).join('');
        }
        renderAiDiff(data.diff);
        if (!data.valid && data.error) {
          show($('ai-error'), true);
          $('ai-error').textContent = '沙箱校验未通过：' + (data.error.message || data.error.code);
        }
      })
      .catch(function (err) {
        setText('ai-note', 'AI 调用失败');
        show($('ai-error'), true);
        $('ai-error').textContent = err.detail || 'AI 调用失败';
      });
  }

  function clearAiChat() {
    aiHistory = [];
    renderAiChat();
    show($('ai-result'), false);
    show($('ai-error'), false);
    renderAiDiff([]);
    setText('ai-note', '');
  }

  /* ---------------------------------------------------------
     绑定
     --------------------------------------------------------- */
  /* ---------------------------------------------------------
     平台自带导航（不依赖防守型的 app.js，两个 app 各自独立）
     --------------------------------------------------------- */
  var VIEWS = ['strategies', 'screener', 'factors', 'backtest'];

  function parseHash() {
    var raw = String(global.location.hash || '').replace(/^#/, '');
    var view = raw.split('/')[0] || 'strategies';
    if (VIEWS.indexOf(view) < 0) view = 'strategies';
    return view;
  }

  function switchView(view, fromHash) {
    if (VIEWS.indexOf(view) < 0) view = 'strategies';
    qa('.nav-tab').forEach(function (tab) {
      var active = tab.getAttribute('data-view') === view;
      tab.classList.toggle('is-active', active);
      tab.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    qa('.view').forEach(function (sec) {
      sec.hidden = sec.id !== 'view-' + view;
    });
    if (!fromHash && global.location.hash !== '#' + view) {
      global.location.hash = view;
    }
    global.__QD_CURRENT_VIEW__ = view;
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
    global.QD_PLATFORM.onView(view);
  }

  /* ---------------------------------------------------------
     策略选股：用户的策略给选股流水线加第 4 道关
     --------------------------------------------------------- */
  var screenState = { taskId: null, timer: null };

  /* 规范符号（000568.SZ）-> 纯代码（000568） */
  function bare(sym) {
    var text = String(sym === null || sym === undefined ? '' : sym).trim();
    var dot = text.indexOf('.');
    if (dot > 0 && /^\d+$/.test(text.slice(0, dot))) return text.slice(0, dot);
    return text;
  }

  function setScreenProgress(stage, message, pct) {
    setText('screen-stage', stage || '—');
    setText('screen-msg', message || '—');
    var pctNum = isNum(pct) ? Math.max(0, Math.min(100, pct)) : 0;
    setText('screen-pct', pctNum + '%');
    var bar = $('screen-bar');
    if (bar) bar.style.width = pctNum + '%';
    var outer = $('screen-bar-outer');
    if (outer) outer.setAttribute('aria-valuenow', String(Math.round(pctNum)));
  }

  function resetScreenButton() {
    var btn = $('btn-screen-run');
    if (btn) { btn.disabled = false; btn.textContent = '开始策略选股'; }
  }

  function loadScreenStrategies() {
    var sel = $('screen-strategy');
    if (!sel) return;
    api(BASE + '/strategies').then(function (data) {
      var rows = (data && data.strategies) || [];
      sel.innerHTML = rows.length
        ? rows.map(function (r) {
            var tag = r.visibility === 'public' ? ' · 公开' : '';
            var label = (r.name || ('策略 #' + r.id)) + tag;
            return '<option value="' + esc(String(r.id)) + '">' + esc(label) + '</option>';
          }).join('')
        : '<option value="">（还没有策略，先去策略工作台写一个）</option>';
      setText('screen-note', rows.length ? ('共 ' + rows.length + ' 个可用策略') : '');
    }).catch(function (e) {
      sel.innerHTML = '<option value="">策略列表加载失败</option>';
      setText('screen-note', '策略列表加载失败：' + (e.detail || e.message || ''));
    });
  }

  function runScreen() {
    var errBox = $('screen-error');
    show(errBox, false);
    var sel = $('screen-strategy');
    var sid = sel && sel.value ? parseInt(sel.value, 10) : null;
    var mode = ($('screen-mode') || {}).value || 'filter';
    var top = parseInt(($('screen-top') || {}).value, 10);
    var deep = !!($('screen-deep') || {}).checked;

    if (!sid || !isFinite(sid)) {
      show(errBox, true);
      errBox.textContent = '请先选择一个策略。';
      return;
    }
    if (!isFinite(top) || top < 1 || top > 50) {
      show(errBox, true);
      errBox.textContent = 'Top N 必须在 1 – 50 之间。';
      return;
    }

    var btn = $('btn-screen-run');
    if (btn) { btn.disabled = true; btn.textContent = '运行中…'; }
    setScreenProgress('提交中', '正在提交策略选股任务…', 0);

    apiFull('/api/run', {
      method: 'POST',
      body: {
        market: 'cn',
        top: top,
        enrich_limit: 200,
        deep_dive: deep,
        us10y: null,
        strategy_id: sid,
        strategy_mode: mode
      }
    }).then(function (data) {
      screenState.taskId = data.task_id;
      setText('screen-task-id', 'task_id=' + data.task_id);
      pollScreen(data.task_id);
    }).catch(function (e) {
      show(errBox, true);
      errBox.textContent = '启动失败：' + (e.detail || e.message || '');
      resetScreenButton();
    });
  }

  function pollScreen(taskId) {
    if (screenState.timer) { global.clearTimeout(screenState.timer); screenState.timer = null; }
    apiFull('/api/run/' + encodeURIComponent(taskId)).then(function (s) {
      setScreenProgress(s.stage || s.status, s.message || ('状态：' + s.status), s.pct);
      if (s.status === 'done') {
        loadScreenResult(taskId);
      } else if (s.status === 'error') {
        show($('screen-error'), true);
        $('screen-error').textContent = '任务失败：' + (s.error || '未知错误');
        resetScreenButton();
      } else {
        screenState.timer = global.setTimeout(function () { pollScreen(taskId); }, 2500);
      }
    }).catch(function (e) {
      show($('screen-error'), true);
      $('screen-error').textContent = '查询进度失败：' + (e.detail || e.message || '');
      resetScreenButton();
    });
  }

  function loadScreenResult(taskId) {
    apiFull('/api/run/' + encodeURIComponent(taskId) + '/result').then(function (data) {
      resetScreenButton();
      renderScreenResult(data);
    }).catch(function (e) {
      show($('screen-error'), true);
      $('screen-error').textContent = '读取结果失败：' + (e.detail || e.message || '');
    });
  }

  /* 打开页面就把上一次的结果带出来：策略选股是个「看一眼上次战果」的地方，
     空白页等于让人重新跑一遍才知道上次筛出了什么。 */
  function loadLatestScreenResult() {
    apiFull('/api/latest').then(function (data) {
      if (!data) return;
      var screen = data.screen || {};
      var stage4 = screen.stage4 || {};
      if (!stage4.enabled) return;
      renderScreenResult(data);
      setText('screen-task-id', '上次结果 task_id=' + (data.task_id || '—'));
      setScreenProgress('完成', '已载入上一次策略选股的结果', 100);
    }).catch(function () {
      /* 没有历史结果是正常状态，忽略 */
    });
  }

  function renderScreenResult(data) {
    var screen = data.screen || {};
    var stage4 = screen.stage4 || {};
    var reports = data.reports || [];
    var allocs = {};
    (data.allocations || []).forEach(function (a) { allocs[a.ticker] = a.weight; });
    var sw = {};
    Object.keys(stage4.weights || {}).forEach(function (sym) {
      sw[bare(sym)] = stage4.weights[sym];
    });

    var tbody = $('screen-tbody');
    var wrap = $('screen-table-wrap');
    var empty = $('screen-empty');
    if (!reports.length) {
      show(wrap, false);
      show(empty, true);
      setText('screen-meta', '策略把关后没有候选');
      return;
    }
    show(wrap, true);
    show(empty, false);
    tbody.innerHTML = reports.map(function (r) {
      var m = r.metrics || {};
      var strategyWeight = sw[bare(r.ticker)];
      return '<tr>' +
        '<td class="col-ticker">' + esc(r.ticker) + '</td>' +
        '<td>' + esc(r.name || '—') + '</td>' +
        '<td class="num">' + (isNum(m.price) ? m.price.toFixed(2) : '—') + '</td>' +
        '<td class="num">' + (isNum(m.pe_ttm) ? m.pe_ttm.toFixed(2) : '—') + '</td>' +
        '<td class="col-industry">' + esc(m.sw_l1 || m.industry || '—') + '</td>' +
        '<td class="num col-sw">' + (isNum(strategyWeight) ? fmtPct(strategyWeight, 1) : '—') + '</td>' +
        '<td class="num">' + (isNum(allocs[r.ticker]) ? fmtPct(allocs[r.ticker], 1) : '—') + '</td>' +
        '</tr>';
    }).join('');
    setText('screen-meta', reports.length + ' 只 · 策略：' + (stage4.name || '—') + ' · 模式 ' + (stage4.mode || '—'));
  }

  function bind() {
    var btnRefresh = $('btn-factor-refresh');
    if (btnRefresh) btnRefresh.addEventListener('click', function () { loadFactors(); });

    var btnBt = $('btn-bt-refresh');
    if (btnBt) btnBt.addEventListener('click', function () { loadBacktest(); });

    var btnVerify = $('btn-strategy-verify');
    if (btnVerify) btnVerify.addEventListener('click', verifyStrategy);

    var btnSave = $('btn-strategy-save');
    if (btnSave) btnSave.addEventListener('click', saveStrategy);

    var btnRun = $('btn-strategy-run');
    if (btnRun) btnRun.addEventListener('click', function () { runStrategyBacktest(null); });

    var btnAi = $('btn-ai-generate');
    if (btnAi) btnAi.addEventListener('click', function () { generateWithAI(false); });

    var btnAiRefine = $('btn-ai-refine');
    if (btnAiRefine) btnAiRefine.addEventListener('click', function () { generateWithAI(true); });

    var btnAiClear = $('btn-ai-clear');
    if (btnAiClear) btnAiClear.addEventListener('click', clearAiChat);

    /* 鉴权弹层 */
    var btnOpen = $('btn-auth-open');
    if (btnOpen) btnOpen.addEventListener('click', function () { openAuth('login'); });

    var btnClose = $('btn-auth-close');
    if (btnClose) btnClose.addEventListener('click', closeAuth);

    var scrim = $('auth-scrim');
    if (scrim) scrim.addEventListener('click', closeAuth);

    var btnSubmit = $('btn-auth-submit');
    if (btnSubmit) btnSubmit.addEventListener('click', submitAuth);

    qa('#auth-mode .seg-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        openAuth(btn.getAttribute('data-mode'));
      });
    });

    var pwd = $('auth-password');
    if (pwd) {
      pwd.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') { ev.preventDefault(); submitAuth(); }
      });
    }

    var code = $('strategy-code');
    if (code && !code.value.trim()) code.value = STRATEGY_TEMPLATE;

    /* 平台自带导航 */
    qa('.nav-tab').forEach(function (tab) {
      tab.addEventListener('click', function () {
        switchView(tab.getAttribute('data-view'));
      });
    });
    global.addEventListener('hashchange', function () {
      switchView(parseHash(), true);
    });

    /* 策略选股 */
    var btnScreen = $('btn-screen-run');
    if (btnScreen) btnScreen.addEventListener('click', runScreen);

    renderUserArea();
    checkAuth();
    loadAvailableSymbols();
    switchView(parseHash(), true);
    // 市场态势条：与防守型看板共用 regime.js（同一份数据、同一套组件）
    if (global.QuantRegime) {
      global.QuantRegime.load();
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bind);
  } else {
    bind();
  }

  global.QD_PLATFORM = {
    onView: function (view) {
      if (view === 'factors' && !state.loaded.factors) { state.loaded.factors = true; loadFactors(); }
      if (view === 'backtest' && !state.loaded.backtest) { state.loaded.backtest = true; loadBacktest(); }
      if (view === 'strategies' && !state.loaded.strategies) { state.loaded.strategies = true; loadStrategies(); }
      if (view === 'screener' && !state.loaded.screener) {
        state.loaded.screener = true;
        loadScreenStrategies();
        loadLatestScreenResult();
      }
    },
    reload: function () {
      state.loaded = {};
      global.QD_PLATFORM.onView(global.__QD_CURRENT_VIEW__ || 'strategies');
    }
  };
})(window);
