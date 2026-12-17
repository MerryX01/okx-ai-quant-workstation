from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api import routes_analysis, routes_backtests, routes_market, routes_paper, routes_risk, routes_strategies, routes_stream, routes_system
from .config import Settings, load_settings
from .core.clock import iso
from .core.errors import AppError, NotFound
from .core.logging_setup import setup_logging
from .state import APP_VERSION, build_state

log = logging.getLogger("app.main")


def _envelope_error(request: Request, status_code: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    rid = getattr(request.state, "request_id", None) or str(uuid.uuid4())
    return JSONResponse(status_code=status_code, content={"success": False, "data": None, "error": {"code": code, "message": message, "details": details or {}},
                                                          "request_id": rid, "server_time": iso()})


def create_app(settings: Settings) -> FastAPI:
    setup_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = build_state(settings)
        app.state.services = state
        app.state.settings = settings
        log.info("quant service starting", extra={"context": {"version": APP_VERSION, "data_dir": str(settings.data_dir), "background": settings.enable_background}})
        if settings.enable_background:
            state.boot_task = asyncio.create_task(state.boot(), name="app-boot")
        yield
        if state.boot_task and not state.boot_task.done():
            state.boot_task.cancel()
            try:
                await state.boot_task
            except (asyncio.CancelledError, Exception):
                pass
        await state.shutdown()
        log.info("quant service stopped")

    app = FastAPI(title="OKX AI Quant Workstation - Local Quant Service", version=APP_VERSION, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request.state.request_id = str(uuid.uuid4())
        try:
            response = await call_next(request)
        except Exception as exc:  # last-resort guard; specific handlers below handle AppError
            log.exception("unhandled error on %s: %s", request.url.path, exc)
            response = _envelope_error(request, 500, "INTERNAL_ERROR", "服务内部错误")
        response.headers["X-Request-Id"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError):
        return _envelope_error(request, exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException):
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 401: "UNAUTHORIZED"}.get(exc.status_code, "HTTP_ERROR")
        return _envelope_error(request, exc.status_code, code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        return _envelope_error(request, 422, "VALIDATION_ERROR", "请求参数校验失败", {"errors": [{"loc": list(e.get("loc", [])), "msg": e.get("msg", "")} for e in exc.errors()[:10]]})

    @app.exception_handler(Exception)
    async def generic_error_handler(request: Request, exc: Exception):
        log.exception("exception handler: %s", exc)
        return _envelope_error(request, 500, "INTERNAL_ERROR", "服务内部错误")

    for r in (routes_system.router, routes_market.router, routes_analysis.router, routes_strategies.router, routes_backtests.router,
              routes_paper.router, routes_risk.router, routes_risk.live_router, routes_stream.router):
        app.include_router(r)

    # ---- static SPA (built Vue app) ---------------------------------------
    dist = Path(settings.frontend_dist)
    assets = dist / "assets"
    if (dist / "index.html").exists():
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa(full_path: str):
            if full_path.startswith("api/"):
                raise NotFound("接口不存在")
            if full_path:
                candidate = (dist / full_path).resolve()
                if str(candidate).startswith(str(dist.resolve())) and candidate.is_file():
                    return FileResponse(candidate)
            # Inject the per-launch session token into the loopback-served HTML (never bundled into JS assets).
            html = (dist / "index.html").read_text(encoding="utf-8")
            inject = f'<script>window.__QUANT_TOKEN__={json.dumps(settings.api_token)};</script>'
            html = html.replace("<!--QUANT_TOKEN-->", inject) if "<!--QUANT_TOKEN-->" in html else html.replace("</head>", inject + "</head>", 1)
            return HTMLResponse(html, headers={"Cache-Control": "no-store"})
    else:
        @app.get("/", include_in_schema=False)
        async def root_placeholder():
            return JSONResponse({"service": "okx-quant-service", "version": APP_VERSION, "message": "前端尚未构建（apps/desktop/dist 不存在）。API 位于 /api/v1/*，需要 X-API-Token。"})

    return app


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _serve(args) -> None:
    overrides = {}
    if args.data_dir:
        overrides["data_dir"] = Path(args.data_dir)
    if args.port is not None:
        overrides["port"] = int(args.port)
    if args.no_background:
        overrides["enable_background"] = False
    settings = load_settings(**overrides)
    port = settings.port
    if port == 0:
        port = find_free_port()
        settings.port = port
    app = create_app(settings)
    import uvicorn
    config = uvicorn.Config(app, host=settings.host, port=port, log_config=None, access_log=False, lifespan="on")
    server = uvicorn.Server(config)
    app.state.server_ref = server

    async def write_runtime():
        # wait until startup completes
        for _ in range(100):
            if getattr(app.state, "services", None) is not None:
                break
            await asyncio.sleep(0.05)
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {"port": port, "host": settings.host, "pid": os.getpid(), "token": settings.api_token, "base_url": f"http://{settings.host}:{port}",
                   "started_at": iso(), "version": APP_VERSION}
        tmp = settings.runtime_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(settings.runtime_file)
        try:
            os.chmod(settings.runtime_file, 0o600)
        except Exception:
            pass

    runtime_task = asyncio.create_task(write_runtime())
    try:
        await server.serve()
    finally:
        runtime_task.cancel()
        try:
            settings.runtime_file.unlink(missing_ok=True)
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="OKX AI Quant Workstation local quant service")
    parser.add_argument("--port", type=int, default=None, help="listen port on 127.0.0.1 (0 = auto free port)")
    parser.add_argument("--data-dir", type=str, default=None)
    parser.add_argument("--no-background", action="store_true", help="disable background jobs / OKX network loops (for tests)")
    args = parser.parse_args()
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass
    asyncio.run(_serve(args))


if __name__ == "__main__":
    main()