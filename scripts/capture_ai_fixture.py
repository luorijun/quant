"""抓一次真实的 AI 响应存成 fixture，用于前后端契约测试。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quant_picker.app import ai_author  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "ai_response.json"
OUT.parent.mkdir(parents=True, exist_ok=True)

sw = time.monotonic()
result = ai_author.chat(
    "写一个在 601088.SH 上的双均线策略：20日均线上穿60日均线用50%仓位买入，"
    "下穿清仓，止损8%、止盈25%",
    available_symbols=["000568.SZ", "601088.SH", "600519.SH"],
)
elapsed = time.monotonic() - sw

payload = dict(result)
payload["_elapsedSeconds"] = round(elapsed, 1)
OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

print(f"耗时 {elapsed:.1f}s")
print(f"model={result['model']} intent={result['intent']} valid={result['valid']}")
print(f"code {len((result['code'] or '').splitlines())} 行，diff {len(result['diff'])} 项")
print(f"notes {len(result['notes'])} 条，reply {len(result['reply'])} 字")
print(f"已保存 -> {OUT}")
