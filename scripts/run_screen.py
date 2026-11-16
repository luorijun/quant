"""命令行入口：跑通「漏斗 -> 阶段分类 -> 德尔菲 -> 宏观校准 -> 组合配置」。

实现已收进包内 `quant_picker.cli`，本脚本只是仓库内的薄封装（保持旧命令可用）。

用法::

    py -3 scripts/run_screen.py --market cn --top 10 --out report.json
    py -3 scripts/run_screen.py --synthetic          # 离线合成数据，不联网
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.cli import cmd_screen  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(cmd_screen())
