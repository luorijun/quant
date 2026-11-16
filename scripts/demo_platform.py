"""用真实产出跑一遍平台接口，打印可读结果。"""

from __future__ import annotations

import json
import urllib.request

BASE = "http://127.0.0.1:8848/api/platform"


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return {"__http_error__": exc.code, "body": exc.read().decode("utf-8", "replace")}


def get(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def pct(value):
    return "None" if value is None else f"{value * 100:.2f}%"


def num(value, digits=4):
    return "None" if value is None else f"{value:.{digits}f}"


print("=== 因子研究 ===")
research = post("/factors/research", {})
if "__http_error__" in research:
    print("  ERR", research)
else:
    stats = research["statistics"]
    print(f"  样本 {len(research.get('sampleCodes') or [])} 只")
    print(f"  IC={num(stats.get('ic'))}  Rank-IC={num(stats.get('rank_ic'))}  覆盖率={stats.get('coverage')}")
    for row in research.get("quantileReturns") or []:
        print(f"    Q{row['quantile']}  平均前瞻收益 {pct(row.get('mean_return'))}  (n={row.get('count')})")

print()
print("=== FDR 基准 ===")
bench = post("/factors/benchmark", {"holdingDays": 20, "fdrAlpha": 0.10})
if "__http_error__" in bench:
    print("  ERR", bench)
else:
    summary = bench["summary"]
    print(
        f"  alpha={summary.get('fdrAlpha')}  显著={summary.get('significantCount')}"
        f"  有方向但不显著={summary.get('directionalCount')}"
    )
    for row in bench.get("rows") or []:
        print(
            f"    {row['factorId']:<24} n={row.get('sampleCount'):<3}"
            f" rankIC={num(row.get('rankIc')):<9} p={num(row.get('pValue')):<8}"
            f" q={num(row.get('qValue')):<8} {row.get('classification'):<18} {row.get('direction')}"
        )

print()
print("=== 回测 ===")
bt = post("/backtest", {"holdingDays": 20, "initialCapital": 1_000_000})
if "__http_error__" in bt:
    print("  ERR", bt)
else:
    metrics = bt["metrics"]
    print(f"  状态={bt['resultStatus']}  交易={len(bt.get('trades') or [])}  跳过={len(bt.get('skipped') or [])}")
    print(f"  总收益={pct(metrics.get('totalReturn'))}  夏普={num(metrics.get('sharpeRatio'), 3)}")
    print(f"  最大回撤={pct(metrics.get('maxDrawdown'))}  胜率={pct(metrics.get('winRate'))}")
    print(f"  盈亏比={num(metrics.get('profitFactor'), 2)}  交易笔数={metrics.get('totalTrades')}")
    for trade in (bt.get("trades") or [])[:10]:
        print(
            f"    {trade['ticker']} 入{trade['entryPrice']:.2f} 出{trade['exitPrice']:.2f}"
            f" {trade['exitReason']:<10} 净{pct(trade['pnl']):>9}  权重{pct(trade['weight'])}"
        )
    skipped = bt.get("skipped") or []
    if skipped:
        reasons: dict[str, int] = {}
        for item in skipped:
            reasons[item["reason"]] = reasons.get(item["reason"], 0) + 1
        print("  跳过原因:", ", ".join(f"{k}x{v}" for k, v in reasons.items()))
