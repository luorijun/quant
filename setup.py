"""setuptools 构建钩子：构建前把仓库根的 config/ 同步进包内。

这样：
- 从仓库直接 `pip install .` 与 `pip wheel .` 得到的 wheel 都是自包含的；
- 仓库里的 `config/` 仍是唯一编辑入口（打包时同步，不会产生漂移）。
"""

from __future__ import annotations

import shutil
from pathlib import Path

from setuptools import setup

ROOT = Path(__file__).parent.resolve()
SRC_CONFIG = ROOT / "config"
PKG_CONFIG = ROOT / "src" / "quant_picker" / "config"
CONFIG_FILES = ("agent_spec.yaml", "system_prompt.md")


def sync_config() -> None:
    if not SRC_CONFIG.exists():
        return
    PKG_CONFIG.mkdir(parents=True, exist_ok=True)
    for name in CONFIG_FILES:
        source = SRC_CONFIG / name
        if source.exists():
            shutil.copyfile(source, PKG_CONFIG / name)


sync_config()
setup()
