"""本地 Web 服务入口：静态看板 + API。

启动方式::

    python -m quant_picker.web.server --host 127.0.0.1 --port 8848

只绑定本机（默认 127.0.0.1），无鉴权；前端静态资源放在同目录的 static/ 下。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# 支持 `python src/quant_picker/web/server.py` 直接运行
if __package__ in (None, ""):  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402

from ..config import load_dotenv_if_present  # noqa: E402
from .api import Utf8JSONResponse, router  # noqa: E402
from .platform_api import router as platform_router  # noqa: E402

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"

PLACEHOLDER_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>防守型量化选股 · 本地看板</title>
<style>
  body { background:#0b1220; color:#e2e8f0; font-family: "Microsoft YaHei", system-ui, sans-serif;
         display:flex; align-items:center; justify-content:center; height:100vh; margin:0; }
  .card { max-width:560px; padding:32px 40px; background:#111c33; border:1px solid #1e3a5f;
          border-radius:12px; line-height:1.9; }
  h1 { font-size:20px; color:#38bdf8; margin:0 0 12px; }
  code { background:#0b1220; padding:2px 6px; border-radius:4px; color:#7dd3fc; }
  ul { padding-left:20px; }
</style>
</head>
<body>
  <div class="card">
    <h1>前端资源尚未就绪</h1>
    <p>后端服务已正常启动，但 <code>quant_picker/web/static/</code> 下还没有前端文件。</p>
    <ul>
      <li>前端工程师把 <code>index.html</code> / <code>app.js</code> / <code>styles.css</code> 放进该目录后刷新本页即可。</li>
      <li>接口已可用，可先用 <code>/api/ping</code>、<code>/api/health</code>、<code>/api/spec</code>、<code>/api/sources</code> 自检。</li>
      <li>完整接口契约见 <code>docs/delivery/api-contract.md</code>。</li>
    </ul>
  </div>
</body>
</html>
"""


def _error_body(code: str, message: str) -> Dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def _register_error_handlers(app: FastAPI) -> None:
    """把框架异常统一成契约里的错误格式。"""

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        code = {
            400: "bad_request",
            404: "not_found",
            405: "method_not_allowed",
            409: "conflict",
        }.get(exc.status_code, "http_error")
        detail = exc.detail if isinstance(exc.detail, str) else "请求处理失败"
        return Utf8JSONResponse(status_code=exc.status_code, content=_error_body(code, detail))

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in (first.get("loc") or []))
        message = f"参数不合法：{loc or 'body'} {first.get('msg', '')}".strip()
        return Utf8JSONResponse(status_code=400, content=_error_body("invalid_params", message))

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        log.exception("未处理异常: %s %s", request.method, request.url.path)
        return Utf8JSONResponse(
            status_code=500,
            content=_error_body("internal_error", f"服务内部错误：{type(exc).__name__}"),
        )


def create_app() -> FastAPI:
    """装配 FastAPI 应用：API 路由 + 静态看板。"""
    from .. import __version__

    load_dotenv_if_present()
    app = FastAPI(
        title="防守型量化选股看板",
        description="本地单用户服务：选股任务编排、结果查询、数据源健康与规约摘要",
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        default_response_class=Utf8JSONResponse,
    )
    app.include_router(router)
    app.include_router(platform_router)
    _register_error_handlers(app)

    # 静态目录不存在时先建出来（前端工程师稍后放入 index.html 等）
    STATIC_DIR.mkdir(parents=True, exist_ok=True)

    @app.get("/", include_in_schema=False)
    def index() -> Any:
        """首页：防守型量化选股看板（优先返回前端 index.html）。"""
        index_file = STATIC_DIR / "index.html"
        if index_file.exists():
            return FileResponse(index_file)
        return HTMLResponse(PLACEHOLDER_HTML, status_code=200)

    @app.get("/platform", include_in_schema=False)
    def platform_app() -> Any:
        """AI 策略平台入口（QuantDinger 式：策略工作台 / 策略选股 / 因子研究 / 回测）。

        与防守型看板是**两个独立前端**：各自导航、各自页面、各自脚本，
        但共用同一套后端内核与缓存。
        """
        platform_file = STATIC_DIR / "platform.html"
        if platform_file.exists():
            return FileResponse(platform_file)
        return HTMLResponse(PLACEHOLDER_HTML, status_code=200)

    # 挂载顺序放在首页路由之后："/" 命中上面的路由，其余静态资源走这里
    app.mount("/", NoCacheStaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    return app


class NoCacheStaticFiles(StaticFiles):
    """静态资源不缓存。

    看板是本地开发/使用场景，HTML/JS/CSS 改动必须立刻可见；
    浏览器若缓存了旧 app.js，新增的视图与路由会静默失效。
    """

    def file_response(self, *args: Any, **kwargs: Any) -> Any:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        return response


def _banner(host: str, port: int, log_path: Optional[Path] = None) -> None:
    """启动横幅（print 只在这里用）。"""
    url = f"http://{host}:{port}/"
    print("=" * 62)
    print("  防守型量化选股 · 本地 Web 看板已启动")
    print(f"  防守型看板: {url}")
    print(f"  AI 策略平台: {url}platform")
    print(f"  静态目录: {STATIC_DIR}")
    print(f"  接口文档: http://{host}:{port}/api/docs")
    if log_path is not None:
        print(f"  开发日志: {log_path}")
    print("=" * 62, flush=True)


def main(argv: Optional[List[str]] = None) -> int:
    """命令行入口。"""
    parser = argparse.ArgumentParser(
        prog="python -m quant_picker.web.server",
        description="防守型量化选股本地看板服务（默认只绑定 127.0.0.1）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1，仅本机）")
    parser.add_argument("--port", type=int, default=8848, help="监听端口（默认 8848）")
    parser.add_argument("--reload", action="store_true", help="开发模式：代码变更自动重载")
    parser.add_argument("--log-level", default="info", help="日志级别（默认 info）")
    args = parser.parse_args(argv)

    load_dotenv_if_present()

    from ..logging_setup import configure_logging  # noqa: PLC0415

    log_path = configure_logging(
        "web", level=os.environ.get("QUANT_LOG_LEVEL", args.log_level).upper()
    )

    # 系统配了本地代理但代理进程没跑时，改走直连，
    # 否则每一次数据请求都会 ProxyError，看板一片空白。
    try:
        from ..data.providers import sanitize_proxy_env

        sanitize_proxy_env()
    except Exception:  # noqa: BLE001
        pass

    _banner(args.host, args.port, log_path=log_path)

    import uvicorn

    run_kwargs: Dict[str, Any] = {
        "host": args.host,
        "port": args.port,
        "log_level": "info",
    }
    if log_path is not None:
        run_kwargs["log_config"] = None

    if args.reload:
        # reload 模式需要用导入字符串，工厂函数在子进程里重建应用
        uvicorn.run(
            "quant_picker.web.server:create_app",
            factory=True,
            reload=True,
            **run_kwargs,
        )
    else:
        uvicorn.run(create_app(), **run_kwargs)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
