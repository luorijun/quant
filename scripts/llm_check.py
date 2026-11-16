"""LLM 连通性测试（不打印密钥）。

实现已收进包内 `quant_picker.cli`，本脚本只是仓库内的薄封装。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quant_picker.cli import cmd_llm_check  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(cmd_llm_check())
