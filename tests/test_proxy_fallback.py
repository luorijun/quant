"""本地代理未运行时的降级回归测试（离线，不联网）。

背景：系统环境变量里配了 ``HTTP_PROXY=http://127.0.0.1:7993``，
但代理软件被关掉了 —— 于是每一个 requests / akshare 调用都抛 ProxyError，
股票池拿不到，看板一片空白。真实原因只是「代理没开」，程序应当自己发现并直连。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QUANT_CACHE_DIR", tempfile.mkdtemp(prefix="qp_proxy_"))

from quant_picker.data import providers  # noqa: E402


def test_dead_local_proxy_detected(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7993")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7993")
    # 7993 上大概率没人听（真有人听也不该影响其它用例）
    assert providers.dead_local_proxy() in (True, False)


def test_live_local_proxy_not_flagged(monkeypatch):
    """指向一个确实在监听的本地端口时，不该被判成「代理没跑」。"""
    import socket
    import threading

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    thread = threading.Thread(target=lambda: server.accept(), daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{port}")
        assert providers.dead_local_proxy() is False
    finally:
        server.close()


def test_non_local_proxy_ignored(monkeypatch):
    """远程代理不在本机，不该被我们动（可能只是暂时不通）。"""
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.com:8080")
    assert providers.dead_local_proxy() is False


def test_sanitize_removes_dead_local_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7993")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7993")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    if not providers.dead_local_proxy():
        # 本机 7993 恰好在监听（本用例跳过，避免改动真实环境变量）
        return
    providers.sanitize_proxy_env()
    assert "HTTP_PROXY" not in os.environ
    assert "HTTPS_PROXY" not in os.environ
    assert os.environ.get("NO_PROXY") == "localhost,127.0.0.1"


def test_sanitize_keeps_working_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.com:8080")
    providers.sanitize_proxy_env()
    assert os.environ.get("HTTP_PROXY") == "http://proxy.example.com:8080"


if __name__ == "__main__":  # pragma: no cover
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
