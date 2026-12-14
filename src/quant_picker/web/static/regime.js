/* ============================================================
   市场态势条（两个前端共用）
   ------------------------------------------------------------
   数据来自 GET /api/regime（确定性计算：ERP + 趋势 + 波动率三票、
   否决升级、2 日滞回）。前端只负责呈现，**不允许改写状态**。

   用法：
     <div class="ds-regime-strip" data-regime-strip></div>
     <script src="regime.js"></script>
     <script>QuantRegime.load();</script>
   ============================================================ */
(function (global) {
  'use strict';

  var STATE_LABEL = {
    OFFENSIVE: '全攻',
    CAUTIOUS_OFFENSIVE: '谨慎进攻',
    CAUTIOUS_DEFENSIVE: '谨慎防守',
    DEFENSIVE: '全守'
  };

  var SIGNAL_LABEL = {
    erp: 'ERP',
    trend: '趋势',
    vol: '波动率'
  };

  var DIRECTION_LABEL = {
    offense: '偏进攻',
    defense: '偏防守',
    neutral: '中性'
  };

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function pct(value, digits) {
    if (value == null || isNaN(value)) return '—';
    return (Number(value) * 100).toFixed(digits == null ? 0 : digits) + '%';
  }

  function num(value, digits) {
    if (value == null || isNaN(value)) return '—';
    return Number(value).toFixed(digits == null ? 2 : digits);
  }

  function isOffensiveState(state) {
    return state === 'OFFENSIVE' || state === 'CAUTIOUS_OFFENSIVE';
  }

  function stateClass(state) {
    if (isOffensiveState(state)) return 'is-offensive';
    if (state === 'DEFENSIVE' || state === 'CAUTIOUS_DEFENSIVE') return 'is-defense';
    return 'is-neutral';
  }

  function badgeClass(state) {
    if (isOffensiveState(state)) return 'offense';
    if (state === 'DEFENSIVE' || state === 'CAUTIOUS_DEFENSIVE') return 'defense';
    return '';
  }

  function renderVotes(votes) {
    if (!votes || !votes.length) {
      return '<span class="ds-vote">三票不可得</span>';
    }
    return votes.map(function (vote) {
      var dir = vote.direction || 'neutral';
      var cls = dir === 'offense' ? ' is-offense' : (dir === 'defense' ? ' is-defense' : '');
      var label = SIGNAL_LABEL[vote.signal_type] || vote.signal_type;
      var strength = typeof vote.strength === 'number' ? vote.strength : null;
      var bar = strength == null ? '' :
        '<span class="ds-vote-gauge" title="攻/防强度 0（极防守）→ 1（极进攻）">' +
        '<i style="width:' + Math.max(0, Math.min(100, strength * 100)).toFixed(0) + '%"></i></span>';
      return '<span class="ds-vote' + cls + '">' + esc(label) + ' <b>' +
        esc(DIRECTION_LABEL[dir] || dir) + '</b> · ' + esc(num(vote.value, 3)) + bar + '</span>';
    }).join('');
  }

  /* 三票强度（0 极防守 → 1 极进攻）——用于「攻/防仪表盘」的大条 */
  function renderStrengthBar(vote) {
    var s = typeof vote.strength === 'number' ? vote.strength : null;
    if (s == null) return '<div class="ds-dash-empty">强度不可得</div>';
    var pct = Math.max(0, Math.min(100, s * 100));
    var cls = s >= 0.66 ? 'is-offense' : (s <= 0.34 ? 'is-defense' : 'is-neutral');
    return '<span class="ds-dash-gauge ' + cls + '"><i style="width:' + pct.toFixed(0) + '%"></i>' +
      '<em style="left:' + pct.toFixed(0) + '%"></em></span>';
  }

  /* 攻/防包权重（2026-11-12：进攻包 / 防守包按行情切换，缠论为两包共用的共享席）。
     routing = {offensive: {seats, weight}, defensive: {...}, shared: {...}} */
  function renderRoster(routing) {
    var off = (routing && routing.offensive) || {};
    var def = (routing && routing.defensive) || {};
    var shared = (routing && routing.shared) || {};
    function row(name, weight, cls) {
      var pctWidth = Math.max(0, Math.min(100, weight * 100));
      return '<div class="ds-packbar' + (cls || '') + '"><span>' + esc(name) + '</span>' +
        '<span class="ds-packbar-track"><i class="ds-packbar-fill" style="width:' +
        pctWidth.toFixed(0) + '%"></i></span><b>' + pct(weight) + '</b></div>';
    }
    var sharedSeats = (shared.seats || []).join(' / ') || '—';
    return '<div class="ds-packbars">' +
      row('进攻包', Number(off.weight || 0), ' is-offense') +
      row('防守包', Number(def.weight || 0), '') +
      '</div>' +
      '<div class="ds-regime-meta" style="margin-top:4px;line-height:1.5">' +
      '共享席 ' + esc(sharedSeats) + ' · 权重 ' + esc(pct(shared.weight)) +
      ' · 缠论持一票否决权</div>';
  }

  function renderBudget(budget) {
    if (!budget) {
      return '<div class="ds-budget-legend"><span>风险预算不可得</span></div>';
    }
    var eq = Number(budget.equity_risk || 0);
    var bond = Number(budget.bond_cash_risk || 0);
    var hedge = Number(budget.hedge_budget || 0);
    return '<div class="ds-budget-bar">' +
      '<span class="ds-budget-seg equity" style="width:' + (eq * 100).toFixed(1) + '%"></span>' +
      '<span class="ds-budget-seg bond" style="width:' + (bond * 100).toFixed(1) + '%"></span>' +
      '<span class="ds-budget-seg hedge" style="width:' + (hedge * 100).toFixed(1) + '%"></span>' +
      '</div>' +
      '<div class="ds-budget-legend">' +
      '<span><i style="background:var(--primary)"></i>股票 ' + pct(eq) + '</span>' +
      '<span><i style="background:#4b5a74"></i>债券现金 ' + pct(bond) + '</span>' +
      '<span><i style="background:var(--warn)"></i>对冲 ' + pct(hedge) + '</span>' +
      '</div>';
  }

  function renderHedge(hedge) {
    if (!hedge) {
      return '<div class="ds-regime-meta">对冲方案不可得</div>';
    }
    var tools = (hedge.instruments || []).join(' + ') || '—';
    return '<div class="ds-regime-state" style="font-size:15px">' + esc(tools) + '</div>' +
      '<div class="ds-regime-meta">对冲比例 ' + pct(hedge.hedge_ratio) +
      ' · 预估成本 ' + pct(hedge.estimated_cost, 2) +
      (hedge.gate_triggered ? ' · <span style="color:var(--warn-text)">已触发闸门</span>' : '') +
      '</div>';
  }

  function renderStrip(host, data) {
    if (!host) return;
    if (!data) {
      host.classList.add('is-hidden');
      return;
    }
    var unavailable = data.available === false || !data.state;
    var state = unavailable ? 'UNAVAILABLE' : data.state;
    var label = unavailable ? '市场状态不可得' : (STATE_LABEL[state] || state);
    var note = unavailable
      ? (data.error || '指数或宏观信号缺失，无法探测市场状态')
      : (data.veto_triggered ? '波动率否决升级生效'
        : (data.hysteresis_pending ? '新状态待确认（2 日滞回）' : '三票多数 + 2 日滞回'));

    host.classList.remove('is-hidden');
    host.innerHTML =
      '<div class="ds-regime-cell ds-regime-main">' +
        '<span class="ds-cell-label">市场状态</span>' +
        '<span class="ds-regime-state ' + (unavailable ? '' : stateClass(state)) + '">' +
          '<span class="ds-regime-dot"></span>' + esc(label) +
        '</span>' +
        '<span class="ds-regime-meta">' + esc(state) + ' · ' + esc(note) +
          (data.date ? ' · ' + esc(data.date) : '') + '</span>' +
      '</div>' +
      '<div class="ds-regime-cell ds-regime-votes">' +
        '<span class="ds-cell-label">三票</span>' +
        '<div class="ds-vote-row">' + renderVotes(data.votes) + '</div>' +
      '</div>' +
      '<div class="ds-regime-cell ds-regime-packs">' +
        '<span class="ds-cell-label">攻/防包权重</span>' +
        renderRoster(data.routing) +
      '</div>' +
      '<div class="ds-regime-cell ds-regime-budget">' +
        '<span class="ds-cell-label">风险预算</span>' +
        renderBudget(data.risk_budget) +
      '</div>' +
      '<div class="ds-regime-cell ds-regime-hedge">' +
        '<span class="ds-cell-label">对冲</span>' +
        renderHedge(data.hedge_plan) +
      '</div>';
  }

  function renderRailBadge(data) {
    var badge = document.getElementById('rail-regime');
    if (!badge) return;
    if (!data || data.available === false || !data.state) {
      badge.textContent = '状态不可得';
      badge.className = 'ds-badge warn';
      return;
    }
    var state = data.state;
    badge.textContent = (STATE_LABEL[state] || state) + ' · ' + state;
    badge.className = 'ds-badge mono ' + badgeClass(state);
  }

  var QuantRegime = {
    state: null,
    loading: false,

    // 供外部面板复用（强度条 / 状态色）
    renderStrengthBar: renderStrengthBar,
    signalLabel: function (type) { return SIGNAL_LABEL[type] || type; },
    directionLabel: function (dir) { return DIRECTION_LABEL[dir] || dir; },

    load: function () {
      var self = this;
      if (self.loading) return Promise.resolve(self.state);
      self.loading = true;
      return fetch('/api/regime', { headers: { 'Accept': 'application/json' } })
        .then(function (res) {
          if (!res.ok) throw new Error('HTTP ' + res.status);
          return res.json();
        })
        .then(function (data) {
          self.state = data;
          self.render();
          return data;
        })
        .catch(function (err) {
          if (global.console) console.warn('[regime] 读取失败', err);
          self.render();
          return null;
        })
        .then(function (data) {
          self.loading = false;
          return data;
        });
    },

    render: function () {
      var hosts = document.querySelectorAll('[data-regime-strip]');
      for (var i = 0; i < hosts.length; i++) {
        renderStrip(hosts[i], this.state);
      }
      renderRailBadge(this.state);
    },

    label: function (state) {
      return STATE_LABEL[state || (this.state && this.state.state)] || state || '';
    },

    isOffensive: function () {
      return isOffensiveState(this.state && this.state.state);
    }
  };

  global.QuantRegime = QuantRegime;
})(window);
