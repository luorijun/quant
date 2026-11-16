"""修复演示数据：PowerShell 5.1 发 JSON 时中文被按 ISO-8859-1 编码，策略名存成了 ?????。

用 UTF-8 正确地重建这两条演示策略。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quant_picker.app import auth, storage, strategies  # noqa: E402

NAMES = ["我的第一个策略", "均线突破策略"]
CODES = [
    'def initialize(context):\n'
    '    context.set_universe(["600519.SH", "000001.SZ"])\n'
    '    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])\n'
    '\n'
    '\n'
    'def handle_data(context, data):\n'
    '    order_target_percent("600519.SH", 0.5, reason="my own strategy")\n',
    'def initialize(context):\n'
    '    context.set_universe(["600519.SH"])\n'
    '    context.subscribe(frequency="1d", fields=["open", "high", "low", "close", "volume"])\n'
    '\n'
    '\n'
    'def handle_data(context, data):\n'
    '    order_target_percent("600519.SH", 0.4, reason="ma breakout")\n',
]


def main() -> int:
    storage.init_schema()
    user = storage.get_user_by_username("local")
    if user is None:
        user_id = storage.create_user(
            "local", auth.hash_password("local-" + os.urandom(16).hex()), role="admin"
        )
    else:
        user_id = int(user["id"])

    rows = [r for r in storage.list_strategies(owner_id=user_id, include_public=False)]
    for index, row in enumerate(rows):
        name = NAMES[index] if index < len(NAMES) else f"演示策略 {index + 1}"
        code = CODES[index] if index < len(CODES) else CODES[0]
        storage.update_strategy(
            strategy_id=int(row["id"]),
            owner_id=user_id,
            code=code,
            name=name,
            description="演示：用户自带策略在受限沙箱中编译",
            visibility="public",
        )
        print(f"  #{row['id']} -> {name}")

    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
