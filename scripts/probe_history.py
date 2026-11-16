"""排查单只历史行情拉取失败的原因。"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.data.hengsheng import HengshengClient, to_symbol  # noqa: E402

logging.basicConfig(level=logging.WARNING)


def main() -> None:
    client = HengshengClient(timeout=45)
    for code in ["600000", "600004", "600007", "600519"]:
        symbol = to_symbol(code)
        start = time.time()
        try:
            payload = client.daily_bars(code, start="2025-01-01", end="2026-10-28")
            items = payload.get("items") or []
            print(f"{symbol} -> rows={len(items)} status={payload.get('status')} "
                  f"cache={payload.get('cacheStatus')} errors={payload.get('errors')} "
                  f"({time.time() - start:.1f}s)")
        except Exception as exc:  # noqa: BLE001
            print(f"{symbol} -> ERROR {type(exc).__name__}: {str(exc)[:220]}")


if __name__ == "__main__":
    main()
