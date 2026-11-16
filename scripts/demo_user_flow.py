"""端到端验证：注册 -> 保存策略 -> 回测该策略 -> 列表带归属。"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

BASE = "http://127.0.0.1:8848/api/platform"


def call(method: str, path: str, body=None, token: str = ""):
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"__http_error__": exc.code, "body": raw}


user = f"tester_{uuid.uuid4().hex[:6]}"
print(f"=== 1. 注册用户 {user} ===")
reg = call("POST", "/auth/register", {"username": user, "password": "test123456", "email": "t@example.com"})
token = reg.get("token", "")
print(f"  token 长度={len(token)}  用户={reg.get('user', {}).get('username')}")

print()
print("=== 2. 保存一个用户自有策略 ===")
code = (
    "import numpy as np\n"
    "\n"
    "\n"
    "def initialize(context):\n"
    '    context.set_universe(["000568"])\n'
    '    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])\n'
    "    context.set_warmup(20)\n"
    "\n"
    "\n"
    "def handle_data(context, data):\n"
    '    frames = data.history(["000568"], 20, "close")\n'
    "    frame = frames['000568']\n"
    "    if frame is None or len(frame) < 20:\n"
    "        return\n"
    "    closes = frame['close']\n"
    "    ma = float(np.mean(closes))\n"
    "    price = float(closes.iloc[-1])\n"
    "    if price > ma:\n"
    '        order_target_percent("000568", 0.5, reason="above MA20")\n'
    "    else:\n"
    '        order_target_percent("000568", 0.0, reason="below MA20")\n'
)
created = call(
    "POST",
    "/strategies",
    {"name": "我的均线策略", "code": code, "description": "端到端验证", "visibility": "public"},
    token,
)
strategy = created.get("strategy", {})
sid = strategy.get("id")
print(f"  策略 id={sid}  slug={strategy.get('slug')}  类型={(strategy.get('manifest') or {}).get('strategyType')}")

print()
print("=== 3. 回测这个策略 ===")
bt = call("POST", f"/strategies/{sid}/backtest", {"initialCapital": 1000000}, token)
if "__http_error__" in bt:
    print("  ERR", bt)
else:
    m = bt.get("metrics", {})
    print(f"  区间 {bt.get('startDate')[:10]} ~ {bt.get('endDate')[:10]}  bar={bt.get('barCount')}")
    print(f"  标的 {bt.get('symbols')}")
    print(f"  总收益={m.get('totalReturn')}  夏普={m.get('sharpeRatio')}  回撤={m.get('maxDrawdown')}")
    print(f"  胜率={m.get('winRate')}  交易={m.get('totalTrades')}  观察日={m.get('observationDays')}")
    trades = bt.get("trades") or []
    for t in trades[:3]:
        print(f"    {t['symbol']} {t['entryDate'][:10]} 入{t['entryPrice']:.2f} -> {t['exitDate'][:10]} 出{t['exitPrice']:.2f}  {t['pnl']*100:+.2f}%  {t['reason']}")

print()
print("=== 4. 策略列表（应带归属与回测按钮数据） ===")
listing = call("GET", "/strategies", token=token)
for s in listing.get("strategies", []):
    print(f"  #{s['id']} {s['name']}  owner={s.get('owner_id')}  可见性={s.get('visibility')}  类型={(s.get('manifest') or {}).get('strategyType')}")

print()
print("=== 5. 未登录时写操作应被拒（开启鉴权模式才生效） ===")
print(f"  当前 QUANT_PLATFORM_AUTH 未开启 -> 本地模式，写操作落到 local 用户（设计如此）")
status = call("GET", "/status")
print(f"  status.auth = {status.get('auth')}   status.user = {(status.get('user') or {}).get('username')}")
