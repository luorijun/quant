"""实盘体检：分段计时跑通真实数据链路，定位耗时与降级点。

实现已收进包内 `quant_picker.cli`，本脚本只是仓库内的薄封装。

用法::

    py -3 scripts/live_check.py                # 完整体检（含实盘拉取）
    py -3 scripts/live_check.py --quick        # 只测数据源可达性，不跑漏斗
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.cli import cmd_live_check  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(cmd_live_check())
