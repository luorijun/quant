"""看板服务守护进程：服务掉了自动拉起。

为什么需要它
------------
服务进程一旦被杀（机器休眠、会话清理、崩溃退出），浏览器标签页会停在
一种很难看的状态：**HTML 拿到了，样式表没拿到** —— 页面渲染成裸 HTML，
导航散成一行、按钮变成浏览器默认样式，看起来就是「画面崩了」，
而且不会自愈。本脚本负责让服务活着，前端再配一段样式表自愈脚本兜底。

用法::

    python scripts/serve.py --port 8848            # 守护模式（默认）
    python scripts/serve.py --port 8848 --max-restarts 0   # 只跑一次，不守护

Ctrl+C 退出。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _default_cache_dir() -> Path:
    """缓存目录：与 quant_picker.config.cache_dir 完全一致（含 .env 里的设置）。"""
    try:
        from quant_picker.config import cache_dir

        return Path(cache_dir())
    except Exception:  # noqa: BLE001
        env = os.environ.get("QUANT_CACHE_DIR")
        if env:
            return Path(env)
        return ROOT / "cache"


def _pid_alive(pid: int) -> bool:
    """进程是否还活着（Windows 上不能用 os.kill(pid, 0)，那会真的杀进程）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _acquire_lock(lock_path: Path) -> bool:
    """同一端口只允许一个守护进程。

    两个守护会抢着拉起：先起来的占住端口，后起来的反复 bind 失败，
    反而把服务搞得更不可靠。
    """
    if lock_path.exists():
        try:
            old = int(lock_path.read_text(encoding="utf-8").strip() or 0)
        except Exception:  # noqa: BLE001
            old = 0
        if old and old != os.getpid() and _pid_alive(old):
            print(f"[serve] 已有守护进程在跑 (pid={old})，退出", flush=True)
            return False
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(str(os.getpid()), encoding="utf-8")
    except OSError as exc:
        print(f"[serve] 锁文件写入失败（忽略）: {exc}", flush=True)
    return True


def _build_env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(SRC), env.get("PYTHONPATH", "")]
    ).strip(os.pathsep)
    return env


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/serve.py",
        description="防守型量化选股看板服务守护进程（退出即拉起）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8848, help="监听端口（默认 8848）")
    parser.add_argument(
        "--restart-delay", type=float, default=3.0, help="退出后等待多少秒再拉起（默认 3）"
    )
    parser.add_argument(
        "--max-restarts",
        type=int,
        default=0,
        help="最大重启次数，0 表示不限（默认 0）",
    )
    parser.add_argument(
        "--backoff",
        action="store_true",
        help="按连续失败次数递增重启间隔（最长 30 秒）",
    )
    parser.add_argument(
        "--lock-file",
        default="",
        help="单实例锁文件路径（默认 <cache>/serve_<port>.lock）",
    )
    args = parser.parse_args(argv)

    lock_path = (
        Path(args.lock_file)
        if args.lock_file
        else _default_cache_dir() / f"serve_{args.port}.lock"
    )
    if not _acquire_lock(lock_path):
        return 0

    cmd = [
        sys.executable,
        "-m",
        "quant_picker.web.server",
        "--host",
        args.host,
        "--port",
        str(args.port),
    ]
    env = _build_env()
    restarts = 0

    while True:
        print(f"[serve] 启动服务: {' '.join(cmd)}", flush=True)
        started = time.time()
        code = 0
        try:
            proc = subprocess.run(cmd, cwd=str(ROOT), env=env)
            code = proc.returncode
        except KeyboardInterrupt:
            print("[serve] 收到中断，退出守护", flush=True)
            return 0
        except Exception as exc:  # noqa: BLE001
            code = -1
            print(f"[serve] 启动异常: {exc}", flush=True)

        lived = time.time() - started
        if code == 0:
            print("[serve] 服务正常退出，不再拉起", flush=True)
            return 0

        restarts += 1
        if args.max_restarts and restarts > args.max_restarts:
            print(f"[serve] 超过最大重启次数 {args.max_restarts}，放弃", flush=True)
            return code or 1

        delay = args.restart_delay
        if args.backoff:
            delay = min(30.0, args.restart_delay * min(restarts, 10))
        print(
            f"[serve] 服务退出 rc={code}（存活 {lived:.0f}s），"
            f"{delay:.0f}s 后拉起（第 {restarts} 次）",
            flush=True,
        )
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            print("[serve] 收到中断，退出守护", flush=True)
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
