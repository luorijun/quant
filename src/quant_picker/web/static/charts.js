/* ============================================================
   手绘 SVG 图表（零外部依赖）
   - funnel        : 筛选漏斗
   - allocations   : 风险平价权重条
   - donut         : 德尔菲共识度环形图
   - priceBand     : 水平价格带（买入/卖出/止损/现价）
   ============================================================ */
(function (global) {
  'use strict';

  var NS = 'http://www.w3.org/2000/svg';
  var FONT = "system-ui, -apple-system, 'Segoe UI', 'Microsoft YaHei', sans-serif";
  var MONO = "ui-monospace, SFMono-Regular, Consolas, 'Microsoft YaHei', monospace";
  var C = {
    text: '#E6EAF2', bright: '#F5F8FD', dim: '#96A1B4', border: '#242C3A',
    borderStrong: '#35425A',
    primary: '#38BDF8', primarySoft: '#8AD8FB',
    up: '#F4544C', down: '#21BA72', warn: '#F5A524',
    panel: '#131822'
  };

  function el(tag, attrs) {
    var node = document.createElementNS(NS, tag);
    if (attrs) {
      for (var k in attrs) {
        if (Object.prototype.hasOwnProperty.call(attrs, k) && attrs[k] !== null && attrs[k] !== undefined) {
          node.setAttribute(k, String(attrs[k]));
        }
      }
    }
    return node;
  }

  function text(str, attrs) {
    var t = el('text', attrs);
    t.textContent = str === null || str === undefined ? '' : String(str);
    return t;
  }

  function clear(host) {
    while (host && host.firstChild) { host.removeChild(host.firstChild); }
  }

  function empty(host, msg) {
    clear(host);
    var box = document.createElement('div');
    box.className = 'chart-empty';
    box.textContent = msg || '暂无数据';
    host.appendChild(box);
    return null;
  }

  function num(v) { return typeof v === 'number' && isFinite(v) ? v : null; }

  function fmtInt(v) {
    if (v === null || v === undefined) return '—';
    return String(Math.round(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  /* 粗略估算文本宽度：中文按 1em，西文按 0.56em */
  function textWidth(str, fontSize) {
    var s = String(str === null || str === undefined ? '' : str);
    var w = 0;
    for (var i = 0; i < s.length; i++) {
      w += s.charCodeAt(i) > 255 ? fontSize : fontSize * 0.56;
    }
    return w;
  }

  /* ---------------------------------------------------------
     简易标签避让：把标签放到不与已放置标签重叠的行
     --------------------------------------------------------- */
  function makePlacer(boxes) {
    return function place(x, baselineY, w, h) {
      var offsets = [0, -21, 21, -42, 42, -63, 63];
      for (var i = 0; i < offsets.length; i++) {
        var by = baselineY + offsets[i];
        var box = { x1: x - w / 2, x2: x + w / 2, y1: by - h, y2: by };
        var hit = false;
        for (var j = 0; j < boxes.length; j++) {
          var b = boxes[j];
          if (box.x1 < b.x2 && box.x2 > b.x1 && box.y1 < b.y2 && box.y2 > b.y1) { hit = true; break; }
        }
        if (!hit) { boxes.push(box); return by; }
      }
      boxes.push({ x1: x - w / 2, x2: x + w / 2, y1: baselineY - h, y2: baselineY });
      return baselineY;
    };
  }

  /* ---------------------------------------------------------
     漏斗图：对数刻度宽度（保留尾部收敛的可读性）
     layers: [{label, value, note}]
     --------------------------------------------------------- */
  function funnel(host, layers) {
    if (!host) return null;
    if (!layers || !layers.length) return empty(host, '暂无漏斗数据');

    var W = 780, LEFT = 344, RIGHT = 132;
    var plotW = W - LEFT - RIGHT;
    var cx = LEFT + plotW / 2;
    var layerH = 74;
    var H = layers.length * layerH + 14;

    var vals = layers.map(function (l) { return Math.max(0, num(l.value) || 0); });
    var maxV = Math.max.apply(null, vals.concat([1]));
    var minV = Math.min.apply(null, vals.concat([maxV]));
    var lMax = Math.log(maxV + 1), lMin = Math.log(minV + 1);
    var span = (lMax - lMin) || 1;

    var widths = vals.map(function (v) {
      var r = Math.log(v + 1) - lMin;
      var w = plotW * (0.12 + 0.88 * (r / span));
      return Math.max(plotW * 0.12, Math.min(plotW, w));
    });

    var svg = el('svg', {
      viewBox: '0 0 ' + W + ' ' + H,
      role: 'img',
      'aria-label': '筛选漏斗图：各阶段剩余标的数量'
    });

    for (var i = 0; i < layers.length; i++) {
      var L = layers[i];
      var yTop = i * layerH + 8;
      var yBot = (i + 1) * layerH + 8;
      var wTop = widths[i];
      var wBot = (i + 1 < widths.length) ? widths[i + 1] : widths[i] * 0.9;
      var isLast = i === layers.length - 1;

      var fill = isLast ? 'rgba(56,189,248,0.26)' : 'rgba(56,189,248,0.10)';
      var stroke = isLast ? 'rgba(56,189,248,0.80)' : 'rgba(56,189,248,0.34)';

      svg.appendChild(el('polygon', {
        points: [
          (cx - wTop / 2).toFixed(1) + ',' + yTop,
          (cx + wTop / 2).toFixed(1) + ',' + yTop,
          (cx + wBot / 2).toFixed(1) + ',' + yBot,
          (cx - wBot / 2).toFixed(1) + ',' + yBot
        ].join(' '),
        fill: fill, stroke: stroke, 'stroke-width': isLast ? 1.6 : 1.1
      }));

      /* 层级标题 */
      svg.appendChild(text(L.label, {
        x: 0, y: yTop + 20, fill: C.bright, 'font-size': 15, 'font-weight': 600, 'font-family': FONT
      }));
      /* 该层说明（细分） */
      if (L.note) {
        svg.appendChild(text(L.note, {
          x: 0, y: yTop + 41, fill: C.dim, 'font-size': 12.5, 'font-family': FONT
        }));
      }

      var midY = (yTop + yBot) / 2;
      svg.appendChild(text(fmtInt(L.value), {
        x: W, y: midY - 2, fill: isLast ? C.primary : C.bright,
        'font-size': 21, 'font-weight': 700, 'text-anchor': 'end', 'font-family': MONO
      }));

      var sub = '';
      if (i > 0 && vals[i - 1] > 0) {
        var drop = vals[i - 1] - vals[i];
        var pct = (drop / vals[i - 1]) * 100;
        sub = '淘汰 ' + fmtInt(drop) + '（' + pct.toFixed(1) + '%）';
      } else {
        sub = '基数';
      }
      svg.appendChild(text(sub, {
        x: W, y: midY + 19, fill: C.dim, 'font-size': 12.5, 'text-anchor': 'end', 'font-family': FONT
      }));

      /* 层间留白：虚线分隔 */
      if (i > 0) {
        svg.appendChild(el('line', {
          x1: 0, y1: yTop - 4, x2: W, y2: yTop - 4,
          stroke: 'rgba(53,66,90,0.55)', 'stroke-width': 1, 'stroke-dasharray': '3 5'
        }));
      }
    }

    clear(host);
    host.appendChild(svg);
    return svg;
  }

  /* ---------------------------------------------------------
     组合配置：横向风险平价权重条
     rows: [{ticker, name, weight, vol, contribution}]
     --------------------------------------------------------- */
  function allocations(host, rows) {
    if (!host) return null;
    if (!rows || !rows.length) return empty(host, '暂无配置数据');

    var W = 780, ROW = 44, LABEL = 176, BAR = 296, RIGHT = 250;
    var H = rows.length * ROW + 14;
    var maxW = rows.reduce(function (m, r) {
      var w = num(r.weight) || 0;
      return w > m ? w : m;
    }, 0) || 1;

    var svg = el('svg', {
      viewBox: '0 0 ' + W + ' ' + H,
      role: 'img',
      'aria-label': '组合风险平价权重图'
    });

    rows.forEach(function (r, i) {
      var y = i * ROW + 10;
      var w = num(r.weight) || 0;
      var vol = num(r.vol);
      var contrib = num(r.contribution);
      var barW = Math.max(2, (w / maxW) * BAR);

      svg.appendChild(text(r.ticker || '—', {
        x: 0, y: y + 15, fill: C.bright, 'font-size': 14, 'font-weight': 600, 'font-family': MONO
      }));
      svg.appendChild(text(r.name || '', {
        x: 0, y: y + 32, fill: C.dim, 'font-size': 12, 'font-family': FONT
      }));

      svg.appendChild(el('rect', {
        x: LABEL, y: y + 9, width: BAR, height: 12, rx: 4,
        fill: 'rgba(255,255,255,0.05)'
      }));
      svg.appendChild(el('rect', {
        x: LABEL, y: y + 9, width: barW, height: 12, rx: 4,
        fill: 'rgba(56,189,248,0.78)'
      }));
      if (contrib !== null && contrib > 0) {
        var cpos = LABEL + Math.max(0, Math.min(BAR, (contrib / maxW) * BAR));
        svg.appendChild(el('rect', {
          x: cpos - 1, y: y + 4, width: 2, height: 22, fill: C.warn, opacity: 0.9
        }));
      }

      svg.appendChild(text((w * 100).toFixed(1) + '%', {
        x: LABEL + BAR + 64, y: y + 16, fill: C.primary,
        'font-size': 15, 'font-weight': 700, 'text-anchor': 'end', 'font-family': MONO
      }));
      svg.appendChild(text('σ ' + (vol === null ? '—' : (vol * 100).toFixed(1) + '%'), {
        x: LABEL + BAR + 136, y: y + 16, fill: C.dim,
        'font-size': 12.5, 'text-anchor': 'end', 'font-family': MONO
      }));
      svg.appendChild(text('风险贡献 ' + (contrib === null ? '—' : (contrib * 100).toFixed(1) + '%'), {
        x: W, y: y + 16, fill: C.dim, 'font-size': 12.5, 'text-anchor': 'end', 'font-family': MONO
      }));
    });

    clear(host);
    host.appendChild(svg);
    return svg;
  }

  /* ---------------------------------------------------------
     环形图（德尔菲共识度）
     --------------------------------------------------------- */
  function donut(host, value, label) {
    if (!host) return null;
    var size = 104, r = 38, sw = 9;
    var c = size / 2;
    var pct = Math.max(0, Math.min(1, num(value) || 0));
    var circ = 2 * Math.PI * r;

    var svg = el('svg', {
      viewBox: '0 0 ' + size + ' ' + size,
      width: size, height: size,
      role: 'img', 'aria-label': (label || '共识度') + ' ' + (pct * 100).toFixed(1) + '%'
    });
    svg.appendChild(el('circle', {
      cx: c, cy: c, r: r, fill: 'none', stroke: C.border, 'stroke-width': sw
    }));
    svg.appendChild(el('circle', {
      cx: c, cy: c, r: r, fill: 'none',
      stroke: pct >= 0.75 ? C.primary : (pct >= 0.5 ? C.warn : C.dim),
      'stroke-width': sw, 'stroke-linecap': 'round',
      'stroke-dasharray': (circ * pct).toFixed(2) + ' ' + circ.toFixed(2),
      transform: 'rotate(-90 ' + c + ' ' + c + ')'
    }));
    svg.appendChild(text((pct * 100).toFixed(1) + '%', {
      x: c, y: c + 3, fill: C.bright, 'font-size': 20, 'font-weight': 700,
      'text-anchor': 'middle', 'font-family': MONO
    }));
    svg.appendChild(text(label || '', {
      x: c, y: c + 22, fill: C.dim, 'font-size': 11.5, 'text-anchor': 'middle', 'font-family': FONT
    }));

    clear(host);
    host.appendChild(svg);
    return svg;
  }

  /* ---------------------------------------------------------
     水平价格带
     data: {price, buyLow, buyHigh, sellLow, sellHigh, stopLoss}
     四档（现价/买入/卖出/止损）标签互不重叠
     --------------------------------------------------------- */
  function priceBand(host, data) {
    if (!host) return null;
    if (!data) return empty(host, '暂无价格数据');

    var W = 560, H = 202;
    var padL = 16, padR = 16;
    var bandY = 60, bandH = 28;

    var vals = [];
    ['price', 'buyLow', 'buyHigh', 'sellLow', 'sellHigh', 'stopLoss'].forEach(function (k) {
      var v = num(data[k]);
      if (v !== null) vals.push(v);
    });
    if (!vals.length) return empty(host, '暂无价格数据');

    var lo = Math.min.apply(null, vals);
    var hi = Math.max.apply(null, vals);
    var span = (hi - lo) || 1;
    var min = lo - span * 0.22;
    var max = hi + span * 0.22;
    var range = (max - min) || 1;
    function X(v) { return padL + ((v - min) / range) * (W - padL - padR); }

    var svg = el('svg', {
      viewBox: '0 0 ' + W + ' ' + H,
      role: 'img', 'aria-label': '价格带：现价、买入区间、卖出区间与止损位'
    });

    var price = num(data.price);
    var buyLow = num(data.buyLow), buyHigh = num(data.buyHigh);
    var sellLow = num(data.sellLow), sellHigh = num(data.sellHigh);
    var stop = num(data.stopLoss);

    function band(x1, x2, fill, stroke) {
      if (x1 === null || x2 === null) return;
      var a = Math.min(x1, x2), b = Math.max(x1, x2);
      if (b - a < 1) b = a + 1;
      svg.appendChild(el('rect', {
        x: a, y: bandY, width: b - a, height: bandH,
        fill: fill, stroke: stroke || 'none', 'stroke-width': stroke ? 1 : 0
      }));
    }

    band(padL, W - padR, 'rgba(255,255,255,0.045)', 'rgba(255,255,255,0.10)');
    if (stop !== null && buyLow !== null) band(X(stop), X(buyLow), 'rgba(33,186,114,0.16)');
    if (buyLow !== null && buyHigh !== null) band(X(buyLow), X(buyHigh), 'rgba(56,189,248,0.30)', 'rgba(56,189,248,0.75)');
    if (buyHigh !== null && sellLow !== null) band(X(buyHigh), X(sellLow), 'rgba(255,255,255,0.05)');
    if (sellLow !== null && sellHigh !== null) band(X(sellLow), X(sellHigh), 'rgba(244,84,76,0.24)', 'rgba(244,84,76,0.65)');

    /* 卖出区间括号（上） */
    if (sellLow !== null && sellHigh !== null) {
      var sx1 = X(sellLow), sx2 = X(sellHigh);
      svg.appendChild(el('path', {
        d: 'M' + sx1.toFixed(1) + ' ' + (bandY - 2) + ' L' + sx1.toFixed(1) + ' ' + (bandY - 10) +
           ' L' + sx2.toFixed(1) + ' ' + (bandY - 10) + ' L' + sx2.toFixed(1) + ' ' + (bandY - 2),
        fill: 'none', stroke: 'rgba(244,84,76,0.85)', 'stroke-width': 1.4
      }));
    }

    /* 买入区间括号（下） */
    if (buyLow !== null && buyHigh !== null) {
      var bx1 = X(buyLow), bx2 = X(buyHigh);
      svg.appendChild(el('path', {
        d: 'M' + bx1.toFixed(1) + ' ' + (bandY + bandH + 2) + ' L' + bx1.toFixed(1) + ' ' + (bandY + bandH + 10) +
           ' L' + bx2.toFixed(1) + ' ' + (bandY + bandH + 10) + ' L' + bx2.toFixed(1) + ' ' + (bandY + bandH + 2),
        fill: 'none', stroke: 'rgba(56,189,248,0.85)', 'stroke-width': 1.4
      }));
    }

    /* 止损刻度（贯穿价格带） */
    if (stop !== null) {
      var stx = X(stop);
      svg.appendChild(el('line', {
        x1: stx, y1: bandY - 6, x2: stx, y2: bandY + bandH + 6,
        stroke: '#21BA72', 'stroke-width': 2
      }));
    }

    /* 现价刻度 */
    if (price !== null) {
      var px = X(price);
      svg.appendChild(el('line', {
        x1: px, y1: bandY - 6, x2: px, y2: bandY + bandH + 6,
        stroke: C.bright, 'stroke-width': 1.8
      }));
    }

    /* ---- 四档标签：按优先级放置，自动避让 ---- */
    var boxes = [];
    var place = makePlacer(boxes);

    function label(str, anchorX, baseY, color, family, size, weight) {
      var w = textWidth(str, size);
      var x = anchorX;
      var anchor = 'middle';
      var half = w / 2;
      if (x - half < 2) { x = 2 + half; anchor = 'middle'; }
      if (x + half > W - 2) { x = W - 2 - half; anchor = 'middle'; }
      var y = place(x, baseY, w + 6, size + 4);
      svg.appendChild(text(str, {
        x: x, y: y, fill: color, 'font-size': size, 'font-weight': weight || 600,
        'text-anchor': anchor, 'font-family': family || FONT
      }));
      return { x: x, y: y };
    }

    function connector(x, yFrom, yTo, color) {
      svg.appendChild(el('line', {
        x1: x, y1: yFrom, x2: x, y2: yTo, stroke: color, 'stroke-width': 1, 'stroke-dasharray': '2 3', opacity: 0.8
      }));
    }

    /* 现价：最高优先级，放最上方 */
    if (price !== null) {
      var p = label('现价 ' + price.toFixed(2), X(price), 24, C.bright, MONO, 13.5, 700);
      connector(p.x, p.y + 4, bandY - 6, 'rgba(245,248,253,0.55)');
    }
    /* 卖出区间：上方第二行 */
    if (sellLow !== null && sellHigh !== null) {
      var sellMid = (X(sellLow) + X(sellHigh)) / 2;
      var s = label('卖出 ' + sellLow.toFixed(2) + '–' + sellHigh.toFixed(2), sellMid, 44, '#FF9A94', FONT, 12.5, 600);
      connector(s.x, s.y + 4, bandY - 10, 'rgba(244,84,76,0.6)');
    }
    /* 买入区间：下方第一行 */
    if (buyLow !== null && buyHigh !== null) {
      var buyMid = (X(buyLow) + X(buyHigh)) / 2;
      var b = label('买入 ' + buyLow.toFixed(2) + '–' + buyHigh.toFixed(2), buyMid, 120, C.primarySoft, FONT, 12.5, 600);
      connector(b.x, bandY + bandH + 10, b.y - 4, 'rgba(56,189,248,0.6)');
    }
    /* 止损：下方第二行 */
    if (stop !== null) {
      var st = label('止损 ' + stop.toFixed(2), X(stop), 146, '#7BE0AC', MONO, 13, 700);
      connector(st.x, bandY + bandH + 6, st.y - 4, 'rgba(33,186,114,0.6)');
    }

    /* 图例（两列两行） */
    function legend(x, y, color, labelText, value) {
      svg.appendChild(el('rect', { x: x, y: y - 9, width: 10, height: 10, rx: 2, fill: color }));
      svg.appendChild(text(labelText, { x: x + 16, y: y, fill: C.dim, 'font-size': 12, 'font-family': FONT }));
      svg.appendChild(text(value, { x: x + 68, y: y, fill: C.text, 'font-size': 12.5, 'font-family': MONO }));
    }

    legend(padL, 170, C.bright, '现价', price === null ? '—' : price.toFixed(2));
    legend(padL, 192, '#21BA72', '止损', stop === null ? '—' : stop.toFixed(2));
    legend(292, 170, '#38BDF8', '买入', (buyLow === null || buyHigh === null) ? '—' : buyLow.toFixed(2) + '–' + buyHigh.toFixed(2));
    legend(292, 192, '#F4544C', '卖出', (sellLow === null || sellHigh === null) ? '—' : sellLow.toFixed(2) + '–' + sellHigh.toFixed(2));

    clear(host);
    host.appendChild(svg);
    return svg;
  }

  global.QuantCharts = {
    funnel: funnel,
    allocations: allocations,
    donut: donut,
    priceBand: priceBand
  };
})(window);
