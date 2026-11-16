"""打包：同步配置 -> 构建 wheel/sdist -> 生成可直接解压运行的源码包。

用法::

    py -3 scripts/build_package.py            # 全部产物
    py -3 scripts/build_package.py --zip-only # 只出源码 zip

产物（dist/）：
    defensive_quant_picker-<ver>-py3-none-any.whl   可 pip install 的 wheel
    defensive-quant-picker-<ver>.tar.gz              sdist
    defensive-quant-picker-src-<ver>.zip             解压即用的完整源码包（含 .env.example）
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
PKG_CONFIG = ROOT / "src" / "quant_picker" / "config"
SRC_CONFIG = ROOT / "config"
CONFIG_FILES = ("agent_spec.yaml", "system_prompt.md", "regime.yaml")
# 席位人格文件（攻防自适应改造新增）：config/seats/*.md
CONFIG_DIRS = ("seats",)

# 源码包要带上的内容
INCLUDE_FILES = [
    "README.md",
    "requirements.txt",
    "pyproject.toml",
    "setup.py",
    "MANIFEST.in",
    ".env.example",
    ".gitignore",
    "install_windows.bat",
    "install.sh",
]
INCLUDE_DIRS = ["src", "config", "docs", "scripts", "tests"]
EXCLUDE_DIRS = {
    "__pycache__",
    ".pytest_cache",
    "cache",
    "reports",
    "dist",
    "build",
    ".git",
    ".venv",
    ".venv_test",
    ".venv_test2",
}
EXCLUDE_SUFFIX = {".pyc", ".pyo", ".pkl"}

# 默认关闭构建隔离：本机已有 setuptools 时无需联网拉构建依赖
USE_BUILD_ISOLATION = os.environ.get("QUANT_BUILD_ISOLATION", "0") == "1"


def sync_config() -> None:
    """把仓库根 config/ 同步进包内 config/。

    包内副本是 wheel 的 package-data 来源；仓库根那份才是运行时真相源。
    两边不一致 = 规约漂移，tests/test_core.py 有断言兜底。
    """
    PKG_CONFIG.mkdir(parents=True, exist_ok=True)
    for name in CONFIG_FILES:
        source = SRC_CONFIG / name
        if source.exists():
            shutil.copyfile(source, PKG_CONFIG / name)
            print(f"  同步配置: config/{name} -> src/quant_picker/config/{name}")
    for folder in CONFIG_DIRS:
        src_dir = SRC_CONFIG / folder
        if not src_dir.exists():
            continue
        dst_dir = PKG_CONFIG / folder
        dst_dir.mkdir(parents=True, exist_ok=True)
        for item in sorted(src_dir.glob("*.md")):
            shutil.copyfile(item, dst_dir / item.name)
            print(f"  同步配置: config/{folder}/{item.name} -> src/quant_picker/config/{folder}/{item.name}")
        # 源目录里已经没有的席位文件（例如被置换出局）不要留在包里，
        # 否则 wheel 安装后 loader 会把它们当成在编席位加载。
        # 不删除，移到 _retired/ 保留可追溯。
        for stale in sorted(dst_dir.glob("*.md")):
            if (src_dir / stale.name).exists():
                continue
            retired = dst_dir / "_retired"
            retired.mkdir(parents=True, exist_ok=True)
            shutil.move(str(stale), str(retired / stale.name))
            print(f"  归档配置: src/quant_picker/config/{folder}/{stale.name} -> _retired/")
        # 源目录里已经没有 _retired/（席位全部回编）→ 包内的退席副本移出，
        # 避免 wheel 里出现重复的席位文件。历史版本归档在 docs/archive/。
        retired_dst = dst_dir / "_retired"
        if retired_dst.exists() and not (src_dir / "_retired").exists():
            archive = ROOT / "docs" / "archive" / "seats-retired-20261112"
            archive.mkdir(parents=True, exist_ok=True)
            for item in sorted(retired_dst.glob("*.md")):
                shutil.move(str(item), str(archive / item.name))
                print(f"  移出配置: src/quant_picker/config/{folder}/_retired/{item.name} -> docs/archive/")
            try:
                retired_dst.rmdir()
            except OSError:
                pass


def run(cmd: List[str]) -> int:
    print("  $", " ".join(cmd))
    return subprocess.run(cmd, cwd=ROOT).returncode


def build_wheel() -> None:
    # 默认 --no-build-isolation：直接用本机已装的 setuptools，避免联网拉构建依赖
    cmd = [sys.executable, "-m", "pip", "wheel", ".", "--no-deps", "-w", str(DIST)]
    if not USE_BUILD_ISOLATION:
        cmd.append("--no-build-isolation")
    code = run(cmd)
    if code != 0:
        print("  ! wheel 构建失败（可改用 --zip-only）")


def build_sdist() -> None:
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "wheel",
        ".",
        "--no-deps",
        "-w",
        str(DIST),
        "--no-binary",
        ":all:",
    ]
    if not USE_BUILD_ISOLATION:
        cmd.append("--no-build-isolation")
    code = run(cmd)
    if code != 0:
        print("  ! sdist 构建失败（可忽略）")


def build_zip(version: str) -> Path:
    target = DIST / f"defensive-quant-picker-src-{version}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in INCLUDE_FILES:
            path = ROOT / name
            if path.exists():
                zf.write(path, f"defensive-quant-picker/{name}")
        for folder in INCLUDE_DIRS:
            base = ROOT / folder
            if not base.exists():
                continue
            for path in sorted(base.rglob("*")):
                if not path.is_file():
                    continue
                if any(part in EXCLUDE_DIRS for part in path.parts):
                    continue
                if any(part.endswith(".egg-info") for part in path.parts):
                    continue
                if path.suffix in EXCLUDE_SUFFIX:
                    continue
                zf.write(path, f"defensive-quant-picker/{path.relative_to(ROOT).as_posix()}")
    return target


def archive_stale(version: str) -> None:
    """把非当前版本的旧产物归档到 dist/_superseded/（不删除，避免误伤）。"""
    keep = {f"defensive_quant_picker-{version}-py3-none-any.whl",
            f"defensive-quant-picker-src-{version}.zip"}
    stale = [p for p in DIST.iterdir() if p.is_file() and p.name not in keep]
    if not stale:
        return
    archive = DIST / "_superseded"
    archive.mkdir(exist_ok=True)
    for item in stale:
        target = archive / item.name
        if target.exists():
            target = archive / f"{item.stem}-{item.suffix.lstrip('.')}.old{item.suffix}"
        item.rename(target)
        print(f"  归档旧产物: {item.name} -> _superseded/")


def main() -> int:
    parser = argparse.ArgumentParser(description="打包防守型量化选股系统")
    parser.add_argument("--zip-only", action="store_true", help="只生成源码 zip")
    parser.add_argument("--version", default="0.3.0", help="版本号")
    args = parser.parse_args()

    DIST.mkdir(parents=True, exist_ok=True)
    print("=== 0) 归档旧产物 ===")
    archive_stale(args.version)

    print("=== 1) 同步配置进包 ===")
    sync_config()

    if not args.zip_only:
        print("\n=== 2) 构建 wheel / sdist ===")
        build_wheel()
        build_sdist()

    print("\n=== 3) 生成源码包 ===")
    zip_path = build_zip(args.version)
    print(f"  源码包: {zip_path}  ({zip_path.stat().st_size / 1024:.0f} KB)")

    print("\n=== 产物清单 ===")
    for item in sorted(DIST.iterdir()):
        print(f"  {item.name:<58} {item.stat().st_size / 1024:8.1f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
