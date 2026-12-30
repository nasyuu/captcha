"""Captcha OCR Service FastAPI 入口。"""

import argparse
import asyncio
import logging
import sys
import time
import tomllib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect

from app.config import Settings, load_settings
from app.engine import OCREngine, OCRError
from app.images import SUPPORTED_MEDIA_TYPES, ImageError, validate_media_type
from app.schemas import (
    ErrorCode,
    ErrorResponse,
    HealthData,
    HealthResponse,
    OCRData,
    OCRResponse,
    VersionData,
    VersionResponse,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT_PATH = PROJECT_ROOT / "pyproject.toml"
STATIC_DIR = PROJECT_ROOT / "static"
SWAGGER_DIR = STATIC_DIR / "swagger"

SLOW_REQUEST_THRESHOLD_MS = 300
_WARNING_CODES = frozenset(
    {
        ErrorCode.EMPTY_REQUEST_BODY,
        ErrorCode.UNSUPPORTED_MEDIA_TYPE,
        ErrorCode.IMAGE_TOO_LARGE,
        ErrorCode.IMAGE_TOO_MANY_PIXELS,
        ErrorCode.IMAGE_DECODE_FAILED,
        ErrorCode.MULTILINE_NOT_SUPPORTED,
        ErrorCode.QUEUE_FULL,
        ErrorCode.REQUEST_TIMEOUT,
    }
)
_ERROR_CODES = frozenset(
    {
        ErrorCode.MODEL_UNAVAILABLE,
        ErrorCode.ENGINE_ERROR,
        ErrorCode.INTERNAL_ERROR,
    }
)

logger = logging.getLogger("app.main")
access_logger = logging.getLogger("app.access")


def _read_app_version() -> str:
    """从 pyproject.toml 读取服务版本号。"""
    data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _configure_logging(log_level: str) -> None:
    """配置标准输出文本日志并抑制 PIL DEBUG 噪音。"""
    level = getattr(logging, log_level.upper(), logging.INFO)
    app_logger = logging.getLogger("app")
    app_logger.setLevel(level)
    if not any(getattr(h, "_captcha_stdout_handler", False) for h in app_logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        handler._captcha_stdout_handler = True  # type: ignore[attr-defined]
        app_logger.addHandler(handler)
    # 抑制 Pillow 插件解析时的 DEBUG 日志噪音
    logging.getLogger("PIL").setLevel(logging.WARNING)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


def _log_access(
    *,
    request: Request,
    request_id: str,
    status_code: int,
    elapsed_ms: int,
) -> None:
    path = request.url.path
    method = request.method
    ip = _client_ip(request)
    is_ocr = path == "/api/v1/ocr"

    if is_ocr:
        code = int(getattr(request.state, "ocr_code", ErrorCode.OK if status_code < 400 else 9999))
        size = int(getattr(request.state, "ocr_size", 0))
        is_slow = elapsed_ms > SLOW_REQUEST_THRESHOLD_MS

        if code in _ERROR_CODES or (status_code >= 500 and code not in _WARNING_CODES):
            level = logging.ERROR
        elif code in _WARNING_CODES or is_slow:
            level = logging.WARNING
        else:
            level = logging.INFO

        extra_flag = " slow_request=true" if is_slow else ""
        access_logger.log(
            level,
            "request_id=%s ip=%s method=%s path=%s status=%d code=%d size=%d elapsed_ms=%d%s",
            request_id,
            ip,
            method,
            path,
            status_code,
            code,
            size,
            elapsed_ms,
            extra_flag,
        )
    else:
        access_logger.debug(
            "request_id=%s ip=%s method=%s path=%s status=%d elapsed_ms=%d",
            request_id,
            ip,
            method,
            path,
            status_code,
            elapsed_ms,
        )


def _error_response(
    *,
    status_code: int,
    code: int,
    message: str,
    request_id: str | None = None,
) -> JSONResponse:
    headers = {"X-Request-ID": request_id} if request_id else None
    payload = ErrorResponse(code=code, message=message).model_dump()
    return JSONResponse(status_code=status_code, content=payload, headers=headers)


def create_app(
    settings: Settings | None = None,
    engine: OCREngine | None = None,
) -> FastAPI:
    """创建并配置 FastAPI 应用实例。"""
    cfg = settings if settings is not None else load_settings()
    _configure_logging(cfg.LOG_LEVEL)
    app_version = _read_app_version()

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        managed_engine = (
            engine
            if engine is not None
            else OCREngine(
                max_pending_requests=cfg.MAX_PENDING_REQUESTS,
                request_timeout=cfg.REQUEST_TIMEOUT,
                max_image_size=cfg.MAX_IMAGE_SIZE,
                max_image_pixels=cfg.MAX_IMAGE_PIXELS,
            )
        )
        should_load = engine is None or not bool(managed_engine.stats().get("model_loaded", False))
        if should_load:
            try:
                managed_engine.load()
            except Exception:
                logger.critical("Failed to initialize OCR engine on startup", exc_info=True)
                raise

        fastapi_app.state.settings = cfg
        fastapi_app.state.engine = managed_engine
        logger.info(
            "Service started: version=%s host=%s port=%d web_ui=%s docs=%s",
            app_version,
            cfg.APP_HOST,
            cfg.APP_PORT,
            cfg.ENABLE_WEB_UI,
            cfg.ENABLE_DOCS,
        )
        yield
        managed_engine.close()
        logger.info("Service stopped")

    app = FastAPI(
        title="Captcha OCR Service",
        version=app_version,
        docs_url=None,
        redoc_url=None,
        openapi_url="/openapi.json" if cfg.ENABLE_DOCS else None,
        lifespan=lifespan,
    )
    app.state.settings = cfg
    if engine is not None:
        app.state.engine = engine

    @app.middleware("http")
    async def request_context_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        start_time = time.monotonic()
        request_id = str(uuid.uuid4())
        request.state.request_id = request_id
        request.state.start_time = start_time
        request.state.ocr_size = 0

        try:
            response = await call_next(request)
        except Exception:
            logger.exception("Unhandled exception: request_id=%s", request_id)
            request.state.ocr_code = ErrorCode.INTERNAL_ERROR
            response = _error_response(
                status_code=500,
                code=ErrorCode.INTERNAL_ERROR,
                message="Internal server error",
                request_id=request_id,
            )
        else:
            response.headers["X-Request-ID"] = request_id

        elapsed_ms = int((time.monotonic() - start_time) * 1000)
        _log_access(
            request=request,
            request_id=request_id,
            status_code=response.status_code,
            elapsed_ms=elapsed_ms,
        )
        return response

    @app.exception_handler(ImageError)
    async def image_error_handler(request: Request, exc: ImageError) -> JSONResponse:
        request.state.ocr_code = exc.code
        return _error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request_id=getattr(request.state, "request_id", None),
        )

    @app.exception_handler(OCRError)
    async def ocr_error_handler(request: Request, exc: OCRError) -> JSONResponse:
        request.state.ocr_code = exc.code
        return _error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request_id=getattr(request.state, "request_id", None),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = exc.detail if isinstance(exc.detail, str) else "HTTP error"
        return _error_response(
            status_code=exc.status_code,
            code=exc.status_code,
            message=message,
            request_id=getattr(request.state, "request_id", None),
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, _exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.exception("Unhandled exception: request_id=%s", request_id)
        request.state.ocr_code = ErrorCode.INTERNAL_ERROR
        return _error_response(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="Internal server error",
            request_id=request_id,
        )

    @app.post(
        "/api/v1/ocr",
        response_model=OCRResponse,
        responses={
            400: {"model": ErrorResponse, "description": "Empty request body (code 1001)"},
            413: {
                "model": ErrorResponse,
                "description": "Image exceeds size (1003) or pixel (1004) limit",
            },
            415: {"model": ErrorResponse, "description": "Unsupported media type (code 1002)"},
            422: {
                "model": ErrorResponse,
                "description": "Invalid image (1005) or multi-line layout (1006)",
            },
            500: {"model": ErrorResponse, "description": "Engine (3001) or internal (9999) error"},
            503: {
                "model": ErrorResponse,
                "description": "Queue full (2001), model unavailable (2002), or timeout (2003)",
            },
        },
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    mime: {"schema": {"type": "string", "format": "binary"}}
                    for mime in SUPPORTED_MEDIA_TYPES
                },
            }
        },
    )
    async def ocr(request: Request) -> OCRResponse | JSONResponse:
        start_time = float(getattr(request.state, "start_time", time.monotonic()))
        current_settings: Settings = request.app.state.settings
        current_engine: OCREngine = request.app.state.engine
        deadline = start_time + current_settings.REQUEST_TIMEOUT
        engine_entered = False
        request_succeeded = False
        data = bytearray()

        try:
            validate_media_type(request.headers.get("content-type"))
            current_engine.check_ready_and_capacity()

            stream_iter = request.stream()
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise OCRError(
                            code=ErrorCode.REQUEST_TIMEOUT,
                            message="Request timed out",
                            status_code=503,
                        )
                    try:
                        chunk = await asyncio.wait_for(anext(stream_iter), timeout=remaining)
                    except StopAsyncIteration:
                        break
                    except TimeoutError as exc:
                        raise OCRError(
                            code=ErrorCode.REQUEST_TIMEOUT,
                            message="Request timed out",
                            status_code=503,
                        ) from exc

                    if len(data) + len(chunk) > current_settings.MAX_IMAGE_SIZE:
                        request.state.ocr_size = len(data) + len(chunk)
                        raise ImageError(
                            code=ErrorCode.IMAGE_TOO_LARGE,
                            message="Image exceeds the size limit",
                            status_code=413,
                        )
                    data.extend(chunk)
            finally:
                aclose = getattr(stream_iter, "aclose", None)
                if aclose is not None:
                    with suppress(Exception):
                        await aclose()

            request.state.ocr_size = len(data)
            if not data:
                raise ImageError(
                    code=ErrorCode.EMPTY_REQUEST_BODY,
                    message="Request body is empty",
                    status_code=400,
                )

            disconnect_event = asyncio.Event()

            async def _watch_disconnect() -> None:
                try:
                    message = await request.receive()
                    if message.get("type") == "http.disconnect":
                        disconnect_event.set()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    return

            watcher_task = asyncio.create_task(_watch_disconnect())
            try:
                engine_entered = True
                result = await current_engine.recognize(
                    data,
                    start_time=start_time,
                    allow_multiline=False,
                    disconnect_event=disconnect_event,
                )
            finally:
                if not watcher_task.done():
                    watcher_task.cancel()
                with suppress(asyncio.CancelledError):
                    await watcher_task

            request_succeeded = True
            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            request.state.ocr_code = ErrorCode.OK
            return OCRResponse(
                data=OCRData(
                    text=result.text,
                    confidence=float(result.confidence),
                    elapsed_ms=elapsed_ms,
                )
            )
        except ClientDisconnect:
            request.state.ocr_size = len(data)
            request.state.ocr_code = ErrorCode.REQUEST_TIMEOUT
            return _error_response(
                status_code=499,
                code=ErrorCode.REQUEST_TIMEOUT,
                message="Client disconnected",
                request_id=getattr(request.state, "request_id", None),
            )
        finally:
            if not request_succeeded and not engine_entered:
                elapsed_ms_float = (time.monotonic() - start_time) * 1000
                current_engine.record_request(success=False, elapsed_ms=elapsed_ms_float)

    @app.get(
        "/health",
        response_model=HealthResponse,
        responses={503: {"model": HealthResponse, "description": "Model unavailable"}},
    )
    def health(request: Request) -> JSONResponse:
        current_engine: OCREngine = request.app.state.engine
        raw_stats: dict[str, Any] = current_engine.stats()
        model_loaded = bool(raw_stats["model_loaded"])
        health_data = HealthData(
            status="healthy" if model_loaded else "unhealthy",
            model_loaded=model_loaded,
            uptime_seconds=int(raw_stats["uptime_seconds"]),
            active_requests=int(raw_stats["active_requests"]),
            pending_requests=int(raw_stats["pending_requests"]),
            total_requests=int(raw_stats["total_requests"]),
            success_requests=int(raw_stats["success_requests"]),
            failed_requests=int(raw_stats["failed_requests"]),
            avg_elapsed_ms=float(raw_stats["avg_elapsed_ms"]),
        )
        if model_loaded:
            payload = HealthResponse(data=health_data).model_dump()
            return JSONResponse(status_code=200, content=payload)
        payload = HealthResponse(
            code=ErrorCode.MODEL_UNAVAILABLE,
            message="OCR model is not available",
            data=health_data,
        ).model_dump()
        return JSONResponse(status_code=503, content=payload)

    @app.get("/version", response_model=VersionResponse)
    def version(request: Request) -> VersionResponse:
        current_engine: OCREngine = request.app.state.engine
        info = current_engine.version_info()
        return VersionResponse(
            data=VersionData(
                version=app_version,
                engine=info["engine"],
                engine_version=info["engine_version"],
                model_version=info["model_version"],
                runtime=info["runtime"],
                runtime_version=info["runtime_version"],
            )
        )

    if cfg.ENABLE_DOCS:

        @app.api_route("/docs", methods=["GET", "HEAD"], include_in_schema=False)
        async def swagger_ui() -> HTMLResponse:
            return get_swagger_ui_html(
                openapi_url="/openapi.json",
                title="Captcha OCR Service - Docs",
                swagger_js_url="/static/swagger/swagger-ui-bundle.js",
                swagger_css_url="/static/swagger/swagger-ui.css",
                swagger_favicon_url="",
            )

    if cfg.ENABLE_WEB_UI:

        @app.get("/", include_in_schema=False)
        async def web_ui() -> Response:
            index_file = STATIC_DIR / "index.html"
            if not index_file.is_file():
                return _error_response(status_code=404, code=404, message="Not Found")
            return FileResponse(index_file, media_type="text/html; charset=utf-8")

        if STATIC_DIR.is_dir():
            app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    elif cfg.ENABLE_DOCS and SWAGGER_DIR.is_dir():
        app.mount("/static/swagger", StaticFiles(directory=SWAGGER_DIR), name="swagger")

    return app


def run(argv: list[str] | None = None) -> None:
    """使用配置中的主机与端口启动 Uvicorn 单 worker 服务。"""
    parser = argparse.ArgumentParser(description="Run Captcha OCR Service")
    parser.add_argument(
        "--reload",
        action="store_true",
        default=False,
        help="Enable auto-reload for development",
    )
    args = parser.parse_args(argv)
    settings = load_settings()
    _configure_logging(settings.LOG_LEVEL)
    logger.info(
        "Starting server: host=%s port=%d log_level=%s reload=%s",
        settings.APP_HOST,
        settings.APP_PORT,
        settings.LOG_LEVEL,
        args.reload,
    )
    if args.reload:
        uvicorn.run(
            "app.main:app",
            host=settings.APP_HOST,
            port=settings.APP_PORT,
            log_level=settings.LOG_LEVEL.lower(),
            reload=True,
            access_log=False,
            limit_concurrency=32,
        )
    else:
        uvicorn.run(
            "app.main:app",
            host=settings.APP_HOST,
            port=settings.APP_PORT,
            log_level=settings.LOG_LEVEL.lower(),
            workers=1,
            access_log=False,
            limit_concurrency=32,
        )


app = create_app()


if __name__ == "__main__":
    run()
