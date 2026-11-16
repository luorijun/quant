/* ============================================================
   演示数据（Mock）
   仅在后端接口不可达时使用，供 UI 离线评审与前端自检。
   字段严格对齐 docs/delivery/api-contract.md 契约。
   ============================================================ */
(function (global) {
  'use strict';

  var MOCK = {};

  /* ---------------- 基础标的数据 ---------------- */
  var BASE = [
    { code: '600096', name: '云天化',   industry: '基础化工', price: 24.10, pe: 12.4, pb: 1.62, debt: 0.512, roe: 0.186, garch: 0.0218, ma200: 22.80, outflow: -0.012, judgment: 'fairly_valued', conf: 0.5362, buy: [21.90, 24.40], sell: [28.75, 32.00], stop: 20.75, stage: 3, dividend: 0.0312, fcf: null, mv: 48600000000, rev: -0.0312 },
    { code: '600066', name: '宇通客车', industry: '汽车',     price: 31.85, pe: 14.8, pb: 1.85, debt: 0.468, roe: 0.164, garch: 0.0231, ma200: 30.20, outflow: -0.008, judgment: 'undervalued',  conf: 0.6712, buy: [27.50, 30.90], sell: [36.20, 39.80], stop: 26.40, stage: 3, dividend: 0.0451, fcf: 3200000000, mv: 71200000000, rev: 0.0724 },
    { code: '600210', name: '紫江企业', industry: '轻工制造', price: 8.92,  pe: 18.6, pb: 1.24, debt: 0.395, roe: 0.092, garch: 0.0287, ma200: 8.75,  outflow: -0.021, judgment: 'fairly_valued', conf: 0.4785, buy: [8.30, 9.10],   sell: [10.60, 11.40], stop: 7.95,  stage: 2, dividend: 0.0188, fcf: null, mv: 11300000000, rev: 0.0143 },
    { code: '600251', name: '光正生物', industry: '医药生物', price: 6.34,  pe: 22.1, pb: 1.41, debt: 0.523, roe: 0.061, garch: 0.0352, ma200: 6.51,  outflow: 0.034,  judgment: 'overvalued',   conf: 0.3921, buy: [5.60, 6.05],   sell: [7.20, 7.80],   stop: 5.35,  stage: 1, dividend: null,     fcf: null, mv: 5200000000,  rev: -0.0488 },
    { code: '600060', name: '海信视像', industry: '家用电器', price: 18.66, pe: 13.2, pb: 1.18, debt: 0.441, roe: 0.152, garch: 0.0246, ma200: 17.90, outflow: -0.006, judgment: 'undervalued',  conf: 0.6104, buy: [16.20, 17.80], sell: [21.50, 23.20], stop: 15.60, stage: 3, dividend: 0.0523, fcf: 4100000000, mv: 39800000000, rev: 0.0891 },
    { code: '600064', name: '宁沪高速', industry: '交通运输', price: 9.87,  pe: 11.9, pb: 1.55, debt: 0.389, roe: 0.171, garch: 0.0168, ma200: 9.62,  outflow: -0.004, judgment: 'fairly_valued', conf: 0.5843, buy: [9.20, 9.75],   sell: [11.30, 12.10], stop: 8.85,  stage: 3, dividend: 0.0476, fcf: 6800000000, mv: 73600000000, rev: 0.0322 },
    { code: '600282', name: '南钢股份', industry: '钢铁',     price: 3.94,  pe: 15.7, pb: 0.78, debt: 0.562, roe: 0.078, garch: 0.0318, ma200: 4.05,  outflow: 0.019,  judgment: 'fairly_valued', conf: 0.4136, buy: [3.70, 4.00],   sell: [4.55, 4.95],   stop: 3.52,  stage: 2, dividend: 0.0234, fcf: null, mv: 31500000000, rev: -0.0917 },
    { code: '600256', name: '广汇能源', industry: '石油石化', price: 6.52,  pe: 10.4, pb: 1.02, debt: 0.498, roe: 0.134, garch: 0.0274, ma200: 6.31,  outflow: -0.014, judgment: 'undervalued',  conf: 0.5518, buy: [5.95, 6.40],   sell: [7.60, 8.20],   stop: 5.70,  stage: 3, dividend: 0.0298, fcf: 5200000000, mv: 66200000000, rev: 0.0455 },
    { code: '600023', name: '浙能电力', industry: '公用事业', price: 4.78,  pe: 12.9, pb: 1.11, debt: 0.512, roe: 0.108, garch: 0.0192, ma200: 4.66,  outflow: -0.009, judgment: 'fairly_valued', conf: 0.4427, buy: [4.50, 4.72],   sell: [5.60, 6.00],   stop: 4.28,  stage: 3, dividend: null,     fcf: 3800000000, mv: 84100000000, rev: 0.0138 },
    { code: '600219', name: '南山铝业', industry: '有色金属', price: 3.42,  pe: 16.8, pb: 0.94, debt: 0.338, roe: 0.118, garch: 0.0293, ma200: 3.51,  outflow: 0.011,  judgment: 'overvalued',   conf: 0.3695, buy: [3.10, 3.32],   sell: [3.95, 4.25],   stop: 2.96,  stage: 2, dividend: 0.0146, fcf: null, mv: 21400000000, rev: 0.0264 }
  ];

  var RESEARCH_ROLES = [
    ['R01', '估值纪律'], ['R02', '资产负债表安全'], ['R03', '盈利质量'], ['R04', '现金流真实性'],
    ['R05', '分红可持续性'], ['R06', '护城河持久性'], ['R07', '行业周期位置'], ['R08', '成长可见度'],
    ['R09', '政策与监管'], ['R10', '地缘敞口'], ['R11', '管理层资本配置'], ['R12', '股本与摊薄'],
    ['R13', '技术与资金面'], ['R14', '下行情景与尾部风险'], ['R15', '宏观敏感度']
  ];

  var VOTING_ROLES = [
    ['V01', '巴菲特式质量价值'], ['V02', '芒格式逆向'], ['V03', '格雷厄姆深度价值'], ['V04', '成长派'],
    ['V05', '空头怀疑者'], ['V06', '风控官'], ['V07', '量化因子'], ['V08', '行业专家'],
    ['V09', '宏观择时'], ['V10', '合成主席']
  ];

  var JUDGE_CN = { undervalued: '低估', fairly_valued: '合理', overvalued: '高估' };

  var MACRO_SKIPPED = [
    'US10Y 数据不可用，跳过折现率调整',
    '法德利差数据不可用，跳过',
    'GPR 数据不可用，跳过地缘风控调整',
    'DOUGHCON 哨兵数据不可用',
    '华强北现货数据不可用'
  ];

  function lcg(seed) {
    var s = seed % 2147483647;
    if (s <= 0) { s += 2147483646; }
    return function () { s = (s * 16807) % 2147483647; return (s - 1) / 2147483646; };
  }

  function seedOf(code) {
    var n = 0;
    for (var i = 0; i < code.length; i++) { n = (n * 31 + code.charCodeAt(i)) % 100000; }
    return n + 7;
  }

  function r2(x) { return Math.round(x * 100) / 100; }
  function r3(x) { return Math.round(x * 1000) / 1000; }

  function buildResearch(stock, rnd) {
    var out = [];
    for (var i = 0; i < RESEARCH_ROLES.length; i++) {
      var id = RESEARCH_ROLES[i][0];
      var score = r2(0.30 + rnd() * 0.62);
      var confidence = r2(0.25 + rnd() * 0.70);
      if (id === 'R14' && stock.garch > 0.03) { confidence = r2(confidence * 0.6); }
      var ev = [];
      ev.push('PE(TTM) ' + stock.pe.toFixed(1) + '，PB ' + stock.pb.toFixed(2) + '，资产负债率 ' + (stock.debt * 100).toFixed(1) + '%');
      ev.push('3 年 ROE ' + (stock.roe * 100).toFixed(1) + '%，GARCH 日波动率预测 ' + (stock.garch * 100).toFixed(2) + '%');
      if (rnd() > 0.55) {
        ev.push('现价 ' + stock.price.toFixed(2) + ' 对比 MA200 ' + stock.ma200.toFixed(2) + '，主力资金 5 日净流出比 ' + (stock.outflow * 100).toFixed(1) + '%');
      }
      out.push({
        agent_id: id,
        role: RESEARCH_ROLES[i][1],
        score: score,
        confidence: confidence,
        evidence_list: ev,
        stage_context: stock.stage
      });
    }
    return out;
  }

  function buildVotes(stock, rnd) {
    var out = [];
    for (var i = 0; i < VOTING_ROLES.length; i++) {
      var id = VOTING_ROLES[i][0];
      var bias = 1 + (rnd() - 0.5) * 0.12;
      var buyLow = r2(stock.buy[0] * bias);
      var buyHigh = r2(stock.buy[1] * (2 - bias));
      var sellLow = r2(stock.sell[0] * bias);
      var sellHigh = r2(stock.sell[1] * (2 - bias));
      var stop = r2(stock.stop * (1 + (rnd() - 0.5) * 0.06));
      var judgment = stock.judgment;
      if (id === 'V05' && rnd() > 0.6) { judgment = 'overvalued'; }
      if (id === 'V04' && rnd() > 0.6) { judgment = 'undervalued'; }
      out.push({
        voter_id: id,
        buy_low: buyLow,
        buy_high: buyHigh,
        sell_low: sellLow,
        sell_high: sellHigh,
        stop_loss: stop,
        judgment: judgment,
        confidence: r2(0.35 + rnd() * 0.6),
        rationale: id + ' ' + VOTING_ROLES[i][1] + '：基于 ' + stock.name + ' 的 PE ' + stock.pe.toFixed(1) +
          '、ROE ' + (stock.roe * 100).toFixed(1) + '% 与波动率 ' + (stock.garch * 100).toFixed(2) + '% 给出「' +
          (JUDGE_CN[judgment] || judgment) + '」判断。'
      });
    }
    return out;
  }

  function buildDetail(stock) {
    var rnd = lcg(seedOf(stock.code));
    var evidence = [
      'Stage ' + stock.stage + ' 判定规则命中：' + (stock.stage === 1 ? '资本开支强度/在手订单覆盖度' : stock.stage === 2 ? '订阅式收入增速与新叙事证据' : '营收增速跑赢人员增速，经营杠杆转正'),
      'ROE(3Y) ' + (stock.roe * 100).toFixed(1) + '% ，负债率 ' + (stock.debt * 100).toFixed(1) + '% ，未触发硬排除',
      'GARCH 日波动率预测 ' + (stock.garch * 100).toFixed(2) + '% ' + (stock.garch > 0.05 ? '（超阈值，已剔除）' : '（低于 5% 防暴雷阈值）')
    ];
    return {
      ticker: stock.code,
      name: stock.name,
      stage: {
        stage_id: stock.stage,
        confidence: r2(0.20 + rnd() * 0.60),
        evidence: evidence
      },
      research: buildResearch(stock, rnd),
      votes: buildVotes(stock, rnd),
      delphi: {
        rounds: 1,
        consensus_score: r2(0.82 + rnd() * 0.17),
        source: 'local'
      },
      calibration: {
        applied: [],
        skipped: MACRO_SKIPPED.slice(),
        multipliers: {}
      },
      metrics: {
        price: stock.price,
        pe_ttm: stock.pe,
        pb: stock.pb,
        debt_ratio: stock.debt,
        roe_3yr: stock.roe,
        dividend_yield: stock.dividend,
        fcf: stock.fcf,
        total_mv: stock.mv,
        rev_growth: stock.rev,
        garch_vol_forecast: stock.garch,
        ma200: stock.ma200,
        main_outflow_5d_ratio: stock.outflow,
        industry: stock.industry,
        sw_l1: stock.industry
      }
    };
  }

  function buildResult() {
    var reports = BASE.map(function (s) {
      return {
        ticker: s.code,
        name: s.name,
        final_judgment: s.judgment,
        final_confidence: s.conf,
        buy_zone: { low: s.buy[0], high: s.buy[1] },
        sell_zone: { low: s.sell[0], high: s.sell[1] },
        stop_loss: s.stop,
        macro_warnings: MACRO_SKIPPED.slice(),
        stage_id: s.stage,
        portfolio_action: 'NEW',
        stage_detail: {
          stage_id: s.stage,
          confidence: r2(0.2 + (s.roe * 1.6)),
          evidence: [
            'Stage ' + s.stage + ' 规则命中',
            'ROE(3Y) ' + (s.roe * 100).toFixed(1) + '%',
            'GARCH σ ' + (s.garch * 100).toFixed(2) + '%'
          ]
        },
        delphi: {
          rounds: 1,
          consensus_score: r2(0.85 + (s.roe * 0.5)),
          source: 'local',
          research_count: 15,
          vote_count: 10
        },
        calibration: {
          applied: [],
          skipped: MACRO_SKIPPED.slice(),
          multipliers: {}
        },
        macro_missing: ['us10y', 'gpr_percentile', 'eu_spread_bp', 'pizzint_level'],
        metrics: {
          price: s.price,
          pe_ttm: s.pe,
          pb: s.pb,
          debt_ratio: s.debt,
          roe_3yr: s.roe,
          dividend_yield: s.dividend,
          fcf: s.fcf,
          total_mv: s.mv,
          rev_growth: s.rev,
          garch_vol_forecast: s.garch,
          ma200: s.ma200,
          main_outflow_5d_ratio: s.outflow,
          industry: s.industry,
          sw_l1: s.industry
        }
      };
    });

    // 风险平价：权重 ∝ 1/波动率，风险贡献归一化（与内核算法一致）
    var vols = BASE.map(function (s) { return s.garch; });
    var inv = vols.map(function (v) { return 1 / v; });
    var total = inv.reduce(function (a, b) { return a + b; }, 0);
    var weights = inv.map(function (x) { return x / total; });
    var wv = weights.map(function (w, i) { return w * vols[i]; });
    var portVol = Math.sqrt(wv.reduce(function (a, b) { return a + b * b; }, 0));

    var allocations = BASE.map(function (s, i) {
      return {
        ticker: s.code,
        weight: r3(weights[i]),
        expected_volatility: r3(vols[i]),
        risk_parity_contribution: r3(portVol > 0 ? wv[i] / portVol : 0)
      };
    });

    return {
      screen: {
        stage1: 43,
        stage2: 19,
        stage3: 10,
        notes: [
          'Stage1 输入：全市场 A 股约 5,000 只',
          '硬排除 195 只（ST / IPO<1年 / 负债率>60% / 商誉占比>30%）',
          '中位 PE 23.40，PE 阈值 18.72（中位数 × 0.8）',
          'Stage1 输出 Top 43',
          '宏观指标缺失：us10y, gpr_percentile, eu_spread_bp, pizzint_level（相关校准跳过）',
          'US10Y 数据不可得，跳过该项折现率调整',
          'GPR 数据不可得，跳过该项排除规则',
          'Stage2 输出 Top 19',
          'Stage3 前排除 2 只：600062 跌破 MA200 且放量、600233 历史行情缺失',
          'Stage3 输出 Top 10'
        ],
        codes: BASE.map(function (s) { return s.code; })
      },
      reports: reports,
      allocations: allocations,
      summary: {
        task_id: 'mock-task-0001',
        market: 'cn',
        top: 10,
        universe: 5000,
        avg_confidence: r3(reports.reduce(function (a, r) { return a + r.final_confidence; }, 0) / reports.length)
      }
    };
  }

  function buildStocks() {
    var map = {};
    BASE.forEach(function (s) { map[s.code] = buildDetail(s); });
    return map;
  }

  /* ---------------- health ---------------- */
  MOCK.health = {
    status: 'ok',
    version: '0.3.0',
    python: '3.14.6',
    market: 'cn',
    llm: {
      configured: true,
      reachable: true,
      model: 'MiniMax-M3.1-Flash',
      latency_ms: 842
    },
    cache_dir: 'D:\\ai\\cache',
    market_date: '2026-11-02'
  };

  /* ---------------- sources ---------------- */
  MOCK.sources = {
    realtime: [
      { name: 'Hengsheng', available: true },
      { name: 'akshare', available: false },
      { name: 'Tushare Pro', available: false }
    ],
    history: [
      { name: 'Hengsheng', available: true },
      { name: 'Baostock', available: false },
      { name: 'Tushare Pro', available: false }
    ],
    fundamentals: [
      { name: '百度估值', available: true },
      { name: '新浪财务摘要', available: true },
      { name: '巨潮行业', available: true },
      { name: 'Tushare Pro', available: false }
    ],
    macro: [
      { name: 'fred', available: false },
      { name: 'tradingview', available: false },
      { name: 'DOUGHCON', available: false }
    ],
    notes: [
      'FRED 超时，US10Y 不可得，相关宏观校准被跳过',
      'Tushare token 未配置，基本面回落到百度/新浪',
      '东方财富系接口不可达'
    ]
  };

  /* ---------------- spec ---------------- */
  MOCK.spec = {
    iron_rules: [
      'MUST invoke local CLI for Delphi valuation before generating any final verdict.',
      'MUST NOT let LLM override quantitative rules in filtering stages.',
      'FORBIDDEN: Altering `final_judgment` direction during macro calibration. Only bounds and confidence can be adjusted.',
      'MUST cross-validate data; if conflict, drop confidence to 0.'
    ],
    thresholds: {
      ipo_min_days: 365,
      debt_ratio_max: 0.60,
      goodwill_equity_max: 0.30,
      pe_vs_median: 0.8,
      stage1_output: 200,
      stage2_output: 50,
      stage3_output: 10,
      us10y_high: 0.05,
      gpr_high_percentile: 60,
      foreign_debt_high: 0.50,
      volume_spike_ratio: 2.0,
      main_outflow_5d_ratio: 0.05,
      garch_vol_max: 0.05,
      ma_window: 200,
      dividend_high_quartile: 0.75,
      tech_industries: ['电子', '半导体', '计算机', '通信', '国防军工'],
      excluded_gpr_industries: ['航空机场', '旅游酒店', '酒店餐饮', '旅游及景区']
    },
    scoring_weights: {
      dividend_yield: 0.3,
      ROE_3yr: 0.3,
      FCF: 0.2,
      PE_percentile: 0.2
    },
    stages: [
      {
        stage: 1,
        name: 'stage_1_quant_filter',
        rules: [
          '硬排除：ST / IPO<1年 / 停牌 / 负债率>60% / 商誉占权益>30%',
          '打分权重：股息率 0.3、3年ROE 0.3、FCF 0.2、PE 分位 0.2',
          '动态阈值：PE < 全市场中位 PE × 0.8',
          '输出 Top 200'
        ]
      },
      {
        stage: 2,
        name: 'stage_2_macro_filter',
        rules: [
          'IF macro.us10y > 5.0% THEN 降低科技股权重 或 提升红利股权重',
          'IF macro.gpr_index > 60 分位 THEN 排除航空、旅游、高外债行业',
          '申万一级行业最多保留 1 只',
          '输出 Top 50'
        ]
      },
      {
        stage: 3,
        name: 'stage_3_technical_filter',
        rules: [
          '收盘价跌破 MA200 且放量 → 剔除',
          '主力资金 5 日净流出比 > 5% → 剔除',
          'GARCH 波动率预测 > 5% → 剔除（防暴雷）',
          '输出 Top 10'
        ]
      }
    ],
    indicators: [
      { name: 'us_treasury', condition: '10Y > 5.0% AND stage_id == 2', action: 'buy_zone_multiplier 0.95 / stop_loss_multiplier 0.95（US10Y折现率压制）' },
      { name: 'eu_debt_spread', condition: 'France_Germany_spread > 150bp', action: 'defensive_expert_weight_multiplier 1.10（欧元区尾部风险预警）' },
      { name: 'geopolitical_gpr', condition: 'GPR > 60_percentile', action: 'stop_loss_multiplier 0.90 / buy_high_multiplier 0.95（地缘风险风控收紧）' },
      { name: 'pizzint_sentinel', condition: 'DOUGHCON_level jumps up', action: 'geopolitical_agent_confidence_multiplier 0.80（极端事件早期预警，仅降置信度）' },
      { name: 'huaqiangbei_spot', condition: 'spot_price_divergence == true AND industry IN [electronics]', action: 'industry_cycle_confidence_multiplier 0.85（现货与合约价背离）' }
    ]
  };

  MOCK.result = buildResult();
  MOCK.stocks = buildStocks();

  global.MOCK_DATA = MOCK;

  /* ------------------------------------------------------------------
     可选：注入「数据可得性」的前端覆盖表（优先级最高）。
     未定义时前端用 app.js 里的默认表 + 后端 /api/sources 的 notes 推断。
     用法：
       window.DATA_SOURCES = {
         'us10y':   { status: 'ok', source: '自建行情服务', note: '已接内部 US10Y 曲线' },
         'dividend_yield': { status: 'degraded', note: '仅覆盖近 3 年' }
       };
     ------------------------------------------------------------------ */
})(window);
