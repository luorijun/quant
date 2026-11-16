"""用真实缓存行情跑一个用户策略，验证 runtime。"""

from __future__ import annotations

import pickle
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quant_picker.app import runtime  # noqa: E402

CACHE = Path(r"D:\ai\cache\history\_batch.pkl")

with CACHE.open("rb") as fh:
    histories = pickle.load(fh)

print(f"行情缓存: {len(histories)} 只标的")
codes = list(histories)[:6]
print("可用代码:", codes)
print()

STRATEGY = '''
import numpy as np


def initialize(context):
    context.set_universe(["{c0}"])
    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])
    context.set_warmup(20)


def handle_data(context, data):
    frames = data.history(["{c0}"], 20, "close")
    frame = frames["{c0}"] if isinstance(frames, dict) else frames
    if frame is None or len(frame) < 20:
        return
    closes = frame["close"]
    ma = float(np.mean(closes))
    price = float(closes.iloc[-1])
    if price > ma:
        order_target_percent("{c0}", 0.5, reason="above MA20")
    else:
        order_target_percent("{c0}", 0.0, reason="below MA20")
'''.format(c0=codes[0])

try:
    result = runtime.run_strategy_backtest(
        STRATEGY, histories, initial_capital=1_000_000.0, commission=0.0005, slippage=0.0005
    )
except runtime.StrategyRuntimeError as exc:
    print(f"运行失败: {exc.code} | {exc.message}")
    raise SystemExit(1)

metrics = result["metrics"]
print("=== 回测结果 ===")
print(f"  标的      : {result['symbols']}")
print(f"  区间      : {result['startDate']} ~ {result['endDate']}  ({result['barCount']} 根 bar)")
print(f"  类型      : {result['manifest'].get('strategyType')}")
print(f"  总收益    : {metrics.get('totalReturn')}")
print(f"  夏普      : {metrics.get('sharpeRatio')}")
print(f"  最大回撤  : {metrics.get('maxDrawdown')}")
print(f"  胜率      : {metrics.get('winRate')}")
print(f"  交易笔数  : {metrics.get('totalTrades')}")
print(f"  观察日    : {metrics.get('observationDays')}")
print()
print("=== 交易明细（前 6 笔） ===")
for t in result["trades"][:6]:
    print(
        f"  {t['symbol']} {t['entryDate'][:10]} 入{t['entryPrice']:.2f} -> "
        f"{t['exitDate'][:10]} 出{t['exitPrice']:.2f}  收益={t['pnl']*100:+.2f}%  {t['reason']}"
    )
print()
print("=== 净值曲线首尾 ===")
eq = result["equityCurve"]
print(f"  {len(eq)} 个点，起点={eq[0]:,.0f} 终点={eq[-1]:,.0f}")
