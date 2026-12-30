"""Phase 3 API 契约、错误处理、功能开关与日志测试。"""

import asyncio
import json
import logging
import socket
import subprocess
import sys
import threading
import time
import tomllib
import uuid
from collections.abc import MutableMapping
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx2
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from pydantic import ValidationError

from app.config import Settings
from app.engine import OCREngine, OCRError, OCRLine, OCRResult
from app.images import SUPPORTED_MEDIA_TYPES, ImageError
from app.main import create_app, run
from app.schemas import ErrorCode

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    data = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _make_image(
    fmt: str = "PNG",
    text: str = "",
    size: tuple[int, int] = (500, 100),
) -> bytes:
    image = Image.new("RGB", size, "white")
    if text:
        draw = ImageDraw.Draw(image)
        draw.text((30, 20), text, font=ImageFont.load_default(size=44), fill="black")
    buf = BytesIO()
    image.save(buf, fmt)
    return buf.getvalue()


def _make_animated_gif() -> bytes:
    frame1 = Image.new("RGB", (40, 20), "white")
    frame2 = Image.new("RGB", (40, 20), "black")
    buf = BytesIO()
    frame1.save(buf, format="GIF", save_all=True, append_images=[frame2], duration=100, loop=0)
    return buf.getvalue()


def _test_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "APP_HOST": "127.0.0.1",
        "APP_PORT": 8000,
        "LOG_LEVEL": "DEBUG",
        "MAX_IMAGE_SIZE": 4_194_304,
        "MAX_IMAGE_PIXELS": 4_000_000,
        "REQUEST_TIMEOUT": 3.0,
        "MAX_PENDING_REQUESTS": 10,
        "ENABLE_WEB_UI": True,
        "ENABLE_DOCS": True,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)  # type: ignore[call-arg]


class FakeEngine(OCREngine):
    """可控测试引擎，用于验证全部错误码、慢请求、未就绪与异常路径。"""

    def __init__(
        self,
        *,
        loaded: bool = True,
        result: OCRResult | None = None,
        error: Exception | None = None,
        delay_seconds: float = 0.0,
        load_error: Exception | None = None,
        stats_override: dict[str, int | float | bool] | None = None,
    ) -> None:
        super().__init__()
        self._fake_loaded = loaded
        self._fake_result = result or OCRResult(
            text="Abc123",
            confidence=0.9876,
            lines=[OCRLine(text="Abc123", confidence=0.9876)],
        )
        self._fake_error = error
        self._delay_seconds = delay_seconds
        self._load_error = load_error
        self._stats_override = stats_override
        self.load_called = False
        self.close_called = False
        self.last_data: bytes = b""
        self.last_allow_multiline: bool | None = None

    def load(self) -> None:
        self.load_called = True
        if self._load_error is not None:
            raise self._load_error
        self._fake_loaded = True

    def close(self) -> None:
        self.close_called = True
        self._fake_loaded = False

    def version_info(self) -> dict[str, str]:
        return {
            "engine": "rapidocr-onnxruntime",
            "engine_version": "1.4.4",
            "model_version": "fake-model@abc123def456",
            "runtime": "onnxruntime",
            "runtime_version": "1.32.0",
        }

    def check_ready_and_capacity(self) -> None:
        if not self._fake_loaded:
            raise OCRError(code=2002, message="OCR model is not available", status_code=503)

    def stats(self) -> dict[str, int | float | bool]:
        if self._stats_override is not None:
            return dict(self._stats_override)
        return {
            "model_loaded": self._fake_loaded,
            "uptime_seconds": 42,
            "active_requests": 0,
            "pending_requests": 0,
            "total_requests": 10,
            "success_requests": 8,
            "failed_requests": 2,
            "avg_elapsed_ms": 15.5,
        }

    async def recognize(
        self,
        data: bytes | bytearray,
        *,
        start_time: float | None = None,
        allow_multiline: bool = False,
        disconnect_event: asyncio.Event | None = None,
    ) -> OCRResult:
        self.last_data = bytes(data)
        self.last_allow_multiline = allow_multiline
        if self._delay_seconds > 0:
            time.sleep(self._delay_seconds)
        if self._fake_error is not None:
            raise self._fake_error
        return self._fake_result


def _assert_valid_uuid(value: str | None) -> None:
    assert value is not None
    parsed = uuid.UUID(value)
    assert str(parsed) == value


def test_old_ocr_route_removed() -> None:
    app = create_app(settings=_test_settings(), engine=FakeEngine())
    with TestClient(app) as client:
        resp = client.post("/ocr", content=_make_image(text="Hi"))
    assert resp.status_code == 404
    _assert_valid_uuid(resp.headers.get("X-Request-ID"))
    body = resp.json()
    assert body["data"] is None
    assert "message" in body


@pytest.mark.parametrize(
    ("fmt", "mime"),
    [
        ("PNG", "image/png"),
        ("JPEG", "image/jpeg"),
        ("WEBP", "image/webp"),
        ("BMP", "image/bmp"),
        ("GIF", "image/gif"),
    ],
)
def test_ocr_success_all_supported_formats(fmt: str, mime: str) -> None:
    engine = FakeEngine(
        result=OCRResult(
            text="HeLLo 99!",
            confidence=0.9512,
            lines=[OCRLine(text="HeLLo 99!", confidence=0.9512)],
        )
    )
    app = create_app(settings=_test_settings(), engine=engine)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/ocr", content=_make_image(fmt=fmt), headers={"Content-Type": mime}
        )

    assert resp.status_code == 200
    _assert_valid_uuid(resp.headers.get("X-Request-ID"))
    assert engine.last_allow_multiline is False
    body = resp.json()
    assert body["code"] == ErrorCode.OK
    assert body["message"] == "success"
    assert body["data"]["text"] == "HeLLo 99!"
    assert body["data"]["confidence"] == pytest.approx(0.9512)
    assert isinstance(body["data"]["elapsed_ms"], int)
    assert body["data"]["elapsed_ms"] >= 0


def test_ocr_empty_text_returns_200_code_0() -> None:
    engine = FakeEngine(result=OCRResult(text="", confidence=0.0, lines=[]))
    app = create_app(settings=_test_settings(), engine=engine)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/ocr",
            content=_make_image(),
            headers={"Content-Type": "application/octet-stream"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert body["message"] == "success"
    assert body["data"]["text"] == ""
    assert body["data"]["confidence"] == 0.0


def test_ocr_error_codes_from_real_decoder() -> None:
    settings = _test_settings(MAX_IMAGE_SIZE=1024, MAX_IMAGE_PIXELS=1000)
    app = create_app(
        settings=settings,
        engine=OCREngine(
            max_image_size=settings.MAX_IMAGE_SIZE,
            max_image_pixels=settings.MAX_IMAGE_PIXELS,
            ocr_backend=lambda _img: ([], None),
        ),
    )
    with TestClient(app) as client:
        # 1001: empty body
        r_empty = client.post("/api/v1/ocr")
        assert r_empty.status_code == 400
        assert r_empty.json()["code"] == ErrorCode.EMPTY_REQUEST_BODY
        assert r_empty.json()["data"] is None
        _assert_valid_uuid(r_empty.headers.get("X-Request-ID"))

        # 1002: unsupported content-type
        r_mime = client.post("/api/v1/ocr", json={"a": 1})
        assert r_mime.status_code == 415
        assert r_mime.json()["code"] == ErrorCode.UNSUPPORTED_MEDIA_TYPE
        assert r_mime.json()["data"] is None

        # 1002: animated GIF
        r_gif = client.post(
            "/api/v1/ocr",
            content=_make_animated_gif(),
            headers={"Content-Type": "image/gif"},
        )
        assert r_gif.status_code == 415
        assert r_gif.json()["code"] == ErrorCode.UNSUPPORTED_MEDIA_TYPE

        # 1003: too large (streaming / chunked without Content-Length)
        big_data = b"x" * (settings.MAX_IMAGE_SIZE + 1)

        def gen() -> Any:
            yield big_data[:512]
            yield big_data[512:]

        r_big = client.post(
            "/api/v1/ocr",
            content=gen(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert r_big.status_code == 413
        assert r_big.json()["code"] == ErrorCode.IMAGE_TOO_LARGE
        assert r_big.json()["data"] is None

        # 1004: too many pixels
        r_px = client.post(
            "/api/v1/ocr",
            content=_make_image(size=(100, 20)),
            headers={"Content-Type": "image/png"},
        )
        assert r_px.status_code == 413
        assert r_px.json()["code"] == ErrorCode.IMAGE_TOO_MANY_PIXELS
        assert r_px.json()["data"] is None

        # 1005: corrupted image bytes
        r_bad = client.post(
            "/api/v1/ocr",
            content=b"not-an-image",
            headers={"Content-Type": "image/png"},
        )
        assert r_bad.status_code == 422
        assert r_bad.json()["code"] == ErrorCode.IMAGE_DECODE_FAILED
        assert r_bad.json()["data"] is None


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_code"),
    [
        (
            ImageError(ErrorCode.IMAGE_TOO_MANY_PIXELS, "Image exceeds the pixel limit", 413),
            413,
            1004,
        ),
        (
            OCRError(ErrorCode.MULTILINE_NOT_SUPPORTED, "Multi-line images are not supported", 422),
            422,
            1006,
        ),
        (
            OCRError(ErrorCode.QUEUE_FULL, "Service is busy, pending queue is full", 503),
            503,
            2001,
        ),
        (
            OCRError(ErrorCode.MODEL_UNAVAILABLE, "OCR model is not available", 503),
            503,
            2002,
        ),
        (
            OCRError(ErrorCode.REQUEST_TIMEOUT, "Request timed out", 503),
            503,
            2003,
        ),
        (
            OCRError(ErrorCode.ENGINE_ERROR, "OCR engine execution failed", 500),
            500,
            3001,
        ),
    ],
)
def test_ocr_engine_error_mapping(
    exc: Exception,
    expected_status: int,
    expected_code: int,
) -> None:
    app = create_app(settings=_test_settings(), engine=FakeEngine(error=exc))
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/ocr",
            content=_make_image(),
            headers={"Content-Type": "image/png"},
        )
    assert resp.status_code == expected_status
    _assert_valid_uuid(resp.headers.get("X-Request-ID"))
    body = resp.json()
    assert body["code"] == expected_code
    assert body["data"] is None
    assert isinstance(body["message"], str)
    assert body["message"]


def test_unhandled_exception_hides_traceback() -> None:
    secret_msg = "SUPER_SECRET_INTERNAL_DETAIL_12345"
    app = create_app(
        settings=_test_settings(),
        engine=FakeEngine(error=RuntimeError(secret_msg)),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            "/api/v1/ocr",
            content=_make_image(),
            headers={"Content-Type": "image/png"},
        )
    assert resp.status_code == 500
    _assert_valid_uuid(resp.headers.get("X-Request-ID"))
    body = resp.json()
    assert body == {"code": 9999, "message": "Internal server error", "data": None}
    assert secret_msg not in resp.text
    assert "Traceback" not in resp.text


def test_health_ready_and_unready() -> None:
    ready_engine = FakeEngine(loaded=True)
    app_ready = create_app(settings=_test_settings(), engine=ready_engine)
    with TestClient(app_ready) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    _assert_valid_uuid(resp.headers.get("X-Request-ID"))
    body = resp.json()
    assert body["code"] == 0
    assert body["message"] == "success"
    data = body["data"]
    assert data == {
        "status": "healthy",
        "model_loaded": True,
        "uptime_seconds": 42,
        "active_requests": 0,
        "pending_requests": 0,
        "total_requests": 10,
        "success_requests": 8,
        "failed_requests": 2,
        "avg_elapsed_ms": 15.5,
    }

    unready_engine = FakeEngine(
        loaded=True,
        stats_override={
            "model_loaded": False,
            "uptime_seconds": 0,
            "active_requests": 0,
            "pending_requests": 0,
            "total_requests": 0,
            "success_requests": 0,
            "failed_requests": 0,
            "avg_elapsed_ms": 0.0,
        },
    )
    app_unready = create_app(settings=_test_settings(), engine=unready_engine)
    with TestClient(app_unready) as client:
        resp_unready = client.get("/health")
    assert resp_unready.status_code == 503
    unready_body = resp_unready.json()
    assert unready_body["code"] == ErrorCode.MODEL_UNAVAILABLE
    assert unready_body["data"]["status"] == "unhealthy"
    assert unready_body["data"]["model_loaded"] is False


def test_version_reads_pyproject_version() -> None:
    app = create_app(settings=_test_settings(), engine=FakeEngine())
    with TestClient(app) as client:
        resp = client.get("/version")
    assert resp.status_code == 200
    _assert_valid_uuid(resp.headers.get("X-Request-ID"))
    body = resp.json()
    assert body["code"] == 0
    assert body["message"] == "success"
    assert body["data"] == {
        "version": _pyproject_version(),
        "engine": "rapidocr-onnxruntime",
        "engine_version": "1.4.4",
        "model_version": "fake-model@abc123def456",
        "runtime": "onnxruntime",
        "runtime_version": "1.32.0",
    }


def test_lifespan_load_failure_raises_and_logs_critical(caplog: pytest.LogCaptureFixture) -> None:
    failing_engine = FakeEngine(loaded=False, load_error=RuntimeError("boom"))
    app = create_app(settings=_test_settings(), engine=failing_engine)
    with caplog.at_level(logging.CRITICAL):
        with pytest.raises(RuntimeError, match="boom"):
            with TestClient(app):
                pass
    assert failing_engine.load_called is True
    assert any(record.levelno == logging.CRITICAL for record in caplog.records)


@pytest.mark.parametrize(
    ("enable_web_ui", "enable_docs"),
    [
        (True, True),
        (True, False),
        (False, True),
        (False, False),
    ],
)
def test_feature_flag_combinations(enable_web_ui: bool, enable_docs: bool) -> None:
    app = create_app(
        settings=_test_settings(ENABLE_WEB_UI=enable_web_ui, ENABLE_DOCS=enable_docs),
        engine=FakeEngine(),
    )
    with TestClient(app) as client:
        # ReDoc is always disabled
        assert client.get("/redoc").status_code == 404

        docs_resp = client.get("/docs")
        docs_head_resp = client.head("/docs")
        openapi_resp = client.get("/openapi.json")
        if enable_docs:
            assert docs_resp.status_code == 200
            assert docs_head_resp.status_code == 200
            assert "/static/swagger/swagger-ui-bundle.js" in docs_resp.text
            assert "/static/swagger/swagger-ui.css" in docs_resp.text
            assert "cdn.jsdelivr.net" not in docs_resp.text
            assert "unpkg.com" not in docs_resp.text
            assert openapi_resp.status_code == 200
            schema = openapi_resp.json()
            assert "/api/v1/ocr" in schema["paths"]
            assert "/health" in schema["paths"]
            assert "/version" in schema["paths"]
            assert "/ocr" not in schema["paths"]
            content = schema["paths"]["/api/v1/ocr"]["post"]["requestBody"]["content"]
            assert set(content.keys()) == set(SUPPORTED_MEDIA_TYPES)
        else:
            assert docs_resp.status_code == 404
            assert docs_head_resp.status_code == 404
            assert openapi_resp.status_code == 404

        root_resp = client.get("/")
        if not enable_web_ui:
            assert root_resp.status_code == 404
        else:
            # 若 static/index.html 尚未创建，返回 404；若已创建则返回 200
            index_exists = (PROJECT_ROOT / "static" / "index.html").is_file()
            assert root_resp.status_code == (200 if index_exists else 404)


def test_logging_single_access_log_redaction_and_slow_request(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_text = "SecretCaptcha99"
    engine = FakeEngine(
        result=OCRResult(
            text=secret_text,
            confidence=0.99,
            lines=[OCRLine(text=secret_text, confidence=0.99)],
        ),
        delay_seconds=0.35,
    )
    app = create_app(settings=_test_settings(LOG_LEVEL="DEBUG"), engine=engine)

    with caplog.at_level(logging.DEBUG):
        with TestClient(app) as client:
            logging.getLogger("PIL.PngImagePlugin").debug("noisy pil debug message")
            resp = client.post(
                "/api/v1/ocr",
                content=_make_image(),
                headers={"Content-Type": "image/png", "X-Custom-Secret": "top-secret-header"},
            )
            client.get("/health")

    assert resp.status_code == 200
    request_id = resp.headers["X-Request-ID"]

    ocr_logs = [
        r for r in caplog.records if r.name == "app.access" and "/api/v1/ocr" in r.getMessage()
    ]
    assert len(ocr_logs) == 1
    msg = ocr_logs[0].getMessage()
    assert ocr_logs[0].levelno == logging.WARNING
    assert f"request_id={request_id}" in msg
    assert "slow_request=true" in msg
    assert "method=POST" in msg
    assert "path=/api/v1/ocr" in msg
    assert "status=200" in msg
    assert "code=0" in msg
    assert "size=" in msg
    assert "elapsed_ms=" in msg
    assert secret_text not in msg
    assert "top-secret-header" not in msg

    health_logs = [r for r in caplog.records if "path=/health" in r.getMessage()]
    assert len(health_logs) == 1
    assert health_logs[0].levelno == logging.DEBUG

    pil_logs = [r for r in caplog.records if r.name.startswith("PIL")]
    assert pil_logs == []


def test_ocr_forged_small_content_length_still_rejected_413() -> None:
    """直接通过 ASGI 发送伪造小 Content-Length (10) 与超限字节流，仍应返回 413 / 1003。"""
    settings = _test_settings(MAX_IMAGE_SIZE=1024)
    app = create_app(settings=settings, engine=FakeEngine())

    async def invoke() -> tuple[int, dict[str, str], bytes]:
        chunks = [b"a" * 600, b"b" * 600]
        sent_status = 0
        resp_headers: dict[str, str] = {}
        resp_body = bytearray()

        async def receive() -> dict[str, Any]:
            if chunks:
                body = chunks.pop(0)
                return {"type": "http.request", "body": body, "more_body": bool(chunks)}
            return {"type": "http.disconnect"}

        async def send(message: MutableMapping[str, Any]) -> None:
            nonlocal sent_status
            if message["type"] == "http.response.start":
                sent_status = int(message["status"])
                for key, value in message.get("headers", []):
                    resp_headers[key.decode("latin-1").lower()] = value.decode("latin-1")
            elif message["type"] == "http.response.body":
                resp_body.extend(message.get("body", b""))

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/ocr",
            "raw_path": b"/api/v1/ocr",
            "query_string": b"",
            "headers": [
                (b"content-type", b"application/octet-stream"),
                (b"content-length", b"10"),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }
        await app(scope, receive, send)
        return sent_status, resp_headers, bytes(resp_body)

    status, headers, raw_body = asyncio.run(invoke())
    assert status == 413
    _assert_valid_uuid(headers.get("x-request-id"))
    payload = json.loads(raw_body.decode("utf-8"))
    assert payload["code"] == ErrorCode.IMAGE_TOO_LARGE
    assert payload["data"] is None


def test_run_passes_host_and_port_to_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_uvicorn_run(app_target: str, **kwargs: Any) -> None:
        captured["app"] = app_target
        captured.update(kwargs)

    monkeypatch.setenv("APP_HOST", "0.0.0.0")
    monkeypatch.setenv("APP_PORT", "9123")
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setattr("app.main.uvicorn.run", fake_uvicorn_run)

    run([])

    assert captured["app"] == "app.main:app"
    assert captured["host"] == "0.0.0.0"
    assert captured["port"] == 9123
    assert captured["log_level"] == "warning"
    assert captured["workers"] == 1
    assert "reload" not in captured
    assert captured["access_log"] is False
    assert captured["limit_concurrency"] == 32


def test_run_reload_flag_and_env_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_uvicorn_run(app_target: str, **kwargs: Any) -> None:
        captured["app"] = app_target
        captured.update(kwargs)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "APP_HOST=127.0.0.2\nAPP_PORT=19001\nLOG_LEVEL=DEBUG\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APP_HOST", raising=False)
    monkeypatch.delenv("APP_PORT", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.setattr("app.main.uvicorn.run", fake_uvicorn_run)

    run(["--reload"])

    assert captured["host"] == "127.0.0.2"
    assert captured["port"] == 19001
    assert captured["log_level"] == "debug"
    assert captured["reload"] is True
    assert "workers" not in captured
    assert captured["access_log"] is False
    assert captured["limit_concurrency"] == 32

    # 环境变量优先于 .env
    captured.clear()
    monkeypatch.setenv("APP_PORT", "19002")
    run(["--reload"])
    assert captured["host"] == "127.0.0.2"
    assert captured["port"] == 19002


def test_run_invalid_port_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_PORT", "99999")
    with pytest.raises(ValidationError):
        run([])


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_real_subprocess_listens_on_configured_port() -> None:
    port = _find_free_port()
    env = {"APP_HOST": "127.0.0.1", "APP_PORT": str(port), "LOG_LEVEL": "WARNING"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.main"],
        cwd=str(PROJECT_ROOT),
        env={**dict(__import__("os").environ), **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20.0
        healthy = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stdout, stderr = proc.communicate()
                raise AssertionError(
                    f"Server exited early with code {proc.returncode}: stdout={stdout} stderr={stderr}"
                )
            try:
                resp = httpx2.get(f"http://127.0.0.1:{port}/health", timeout=1.0)
                if resp.status_code == 200:
                    healthy = True
                    break
            except httpx2.HTTPError:
                time.sleep(0.1)
        assert healthy is True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)


def test_slow_upload_times_out_without_waiting_for_remaining_bytes() -> None:
    """FIX-001: 声明 2 字节仅发 1 字节并挂起，无需补发第 2 字节即返回 503/2003。"""
    settings = _test_settings(REQUEST_TIMEOUT=0.2)
    engine = OCREngine(
        request_timeout=settings.REQUEST_TIMEOUT,
        ocr_backend=lambda _img: ([], None),
    )
    engine.load()
    app = create_app(settings=settings, engine=engine)

    async def invoke() -> tuple[int, dict[str, str], bytes, float]:
        sent_first = False
        hang = asyncio.Event()
        sent_status = 0
        resp_headers: dict[str, str] = {}
        resp_body = bytearray()

        async def receive() -> dict[str, Any]:
            nonlocal sent_first
            if not sent_first:
                sent_first = True
                return {"type": "http.request", "body": b"x", "more_body": True}
            await hang.wait()
            return {"type": "http.request", "body": b"y", "more_body": False}

        async def send(message: MutableMapping[str, Any]) -> None:
            nonlocal sent_status
            if message["type"] == "http.response.start":
                sent_status = int(message["status"])
                for key, value in message.get("headers", []):
                    resp_headers[key.decode("latin-1").lower()] = value.decode("latin-1")
            elif message["type"] == "http.response.body":
                resp_body.extend(message.get("body", b""))

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/ocr",
            "raw_path": b"/api/v1/ocr",
            "query_string": b"",
            "headers": [
                (b"content-type", b"application/octet-stream"),
                (b"content-length", b"2"),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }
        t0 = time.monotonic()
        await asyncio.wait_for(app(scope, receive, send), timeout=1.5)
        elapsed = time.monotonic() - t0
        hang.set()
        return sent_status, resp_headers, bytes(resp_body), elapsed

    try:
        status, headers, raw_body, elapsed = asyncio.run(invoke())
        stats = engine.stats()
    finally:
        engine.close()

    assert status == 503
    assert elapsed < 1.0
    _assert_valid_uuid(headers.get("x-request-id"))
    payload = json.loads(raw_body.decode("utf-8"))
    assert payload["code"] == ErrorCode.REQUEST_TIMEOUT
    assert payload["data"] is None
    assert stats["active_requests"] == 0
    assert stats["pending_requests"] == 0
    assert stats["total_requests"] == 1
    assert stats["failed_requests"] == 1
    assert stats["success_requests"] == 0


def test_upload_time_counts_toward_recognition_budget() -> None:
    """FIX-001: 读取耗时计入统一时间预算，后续推理不得重新获得完整超时时间。"""
    settings = _test_settings(REQUEST_TIMEOUT=0.25)
    release = threading.Event()
    finished = threading.Event()

    def slow_backend(_img: Any) -> tuple[Any, Any]:
        try:
            release.wait(timeout=1.0)
            return [], None
        finally:
            finished.set()

    engine = OCREngine(
        request_timeout=settings.REQUEST_TIMEOUT,
        ocr_backend=slow_backend,
    )
    engine.load()
    app = create_app(settings=settings, engine=engine)
    image_bytes = _make_image(size=(80, 40))

    async def invoke() -> tuple[int, bytes, float]:
        sent_first = False
        sent_status = 0
        resp_body = bytearray()

        async def receive() -> dict[str, Any]:
            nonlocal sent_first
            if not sent_first:
                sent_first = True
                return {"type": "http.request", "body": image_bytes[:32], "more_body": True}
            await asyncio.sleep(0.15)
            return {"type": "http.request", "body": image_bytes[32:], "more_body": False}

        async def send(message: MutableMapping[str, Any]) -> None:
            nonlocal sent_status
            if message["type"] == "http.response.start":
                sent_status = int(message["status"])
            elif message["type"] == "http.response.body":
                resp_body.extend(message.get("body", b""))

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/ocr",
            "raw_path": b"/api/v1/ocr",
            "query_string": b"",
            "headers": [
                (b"content-type", b"image/png"),
                (b"content-length", str(len(image_bytes)).encode("ascii")),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }
        t0 = time.monotonic()
        await asyncio.wait_for(app(scope, receive, send), timeout=1.0)
        elapsed = time.monotonic() - t0
        release.set()
        await asyncio.to_thread(finished.wait, 1.0)
        await asyncio.sleep(0.05)
        return sent_status, bytes(resp_body), elapsed

    try:
        status, raw_body, elapsed = asyncio.run(invoke())
        stats = engine.stats()
    finally:
        release.set()
        engine.close()

    assert status == 503
    assert elapsed < 0.4
    payload = json.loads(raw_body.decode("utf-8"))
    assert payload["code"] == ErrorCode.REQUEST_TIMEOUT
    assert stats["active_requests"] == 0
    assert stats["pending_requests"] == 0
    assert stats["total_requests"] == 1
    assert stats["failed_requests"] == 1


def test_queue_full_rejected_before_reading_full_body() -> None:
    """FIX-001: 等待队列已满时，无需读完挂起请求体即返回 503/2001。"""
    settings = _test_settings(MAX_PENDING_REQUESTS=0, REQUEST_TIMEOUT=2.0)
    entered = threading.Event()
    release = threading.Event()

    def slow_backend(_img: Any) -> tuple[Any, Any]:
        entered.set()
        release.wait(timeout=2.0)
        return [], None

    engine = OCREngine(
        max_pending_requests=0,
        request_timeout=2.0,
        ocr_backend=slow_backend,
    )
    engine.load()
    app = create_app(settings=settings, engine=engine)
    image_bytes = _make_image(size=(80, 40))

    async def invoke() -> tuple[int, dict[str, str], bytes]:
        blocker = asyncio.create_task(engine.recognize(image_bytes))
        await asyncio.to_thread(entered.wait, 1.0)

        receive_called = False
        sent_status = 0
        resp_headers: dict[str, str] = {}
        resp_body = bytearray()

        async def receive() -> dict[str, Any]:
            nonlocal receive_called
            receive_called = True
            await asyncio.sleep(5.0)
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: MutableMapping[str, Any]) -> None:
            nonlocal sent_status
            if message["type"] == "http.response.start":
                sent_status = int(message["status"])
                for key, value in message.get("headers", []):
                    resp_headers[key.decode("latin-1").lower()] = value.decode("latin-1")
            elif message["type"] == "http.response.body":
                resp_body.extend(message.get("body", b""))

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/ocr",
            "raw_path": b"/api/v1/ocr",
            "query_string": b"",
            "headers": [
                (b"content-type", b"application/octet-stream"),
                (b"content-length", b"100"),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }
        await asyncio.wait_for(app(scope, receive, send), timeout=1.0)
        assert receive_called is False
        release.set()
        await blocker
        return sent_status, resp_headers, bytes(resp_body)

    try:
        status, headers, raw_body = asyncio.run(invoke())
        stats = engine.stats()
    finally:
        release.set()
        engine.close()

    assert status == 503
    _assert_valid_uuid(headers.get("x-request-id"))
    payload = json.loads(raw_body.decode("utf-8"))
    assert payload["code"] == ErrorCode.QUEUE_FULL
    assert stats["total_requests"] == 2
    assert stats["success_requests"] == 1
    assert stats["failed_requests"] == 1


def test_health_counts_entry_failures_and_excludes_non_ocr_routes() -> None:
    """FIX-005: 空体(1001)、错误类型(1002)、超限(1003) 均准确计入失败统计。"""
    settings = _test_settings(MAX_IMAGE_SIZE=128)
    engine = OCREngine(
        max_image_size=settings.MAX_IMAGE_SIZE,
        ocr_backend=lambda _img: ([], None),
    )
    app = create_app(settings=settings, engine=engine)
    with TestClient(app) as client:
        # 非 OCR 路由不计入统计
        client.get("/health")
        client.get("/version")
        client.get("/")
        client.get("/docs")
        client.get("/openapi.json")
        before = client.get("/health").json()["data"]
        assert before["total_requests"] == 0
        assert before["failed_requests"] == 0
        assert before["success_requests"] == 0

        r_empty = client.post("/api/v1/ocr")
        assert r_empty.json()["code"] == ErrorCode.EMPTY_REQUEST_BODY

        r_mime = client.post("/api/v1/ocr", json={"a": 1})
        assert r_mime.json()["code"] == ErrorCode.UNSUPPORTED_MEDIA_TYPE

        r_big = client.post(
            "/api/v1/ocr",
            content=b"x" * (settings.MAX_IMAGE_SIZE + 1),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert r_big.json()["code"] == ErrorCode.IMAGE_TOO_LARGE

        after = client.get("/health").json()["data"]
        assert after["total_requests"] == 3
        assert after["failed_requests"] == 3
        assert after["success_requests"] == 0
        assert after["total_requests"] == after["success_requests"] + after["failed_requests"]


def test_client_disconnect_during_upload_counts_once_as_failure() -> None:
    """FIX-005: 上传阶段客户端断开计为 1 次失败请求。"""
    settings = _test_settings(REQUEST_TIMEOUT=2.0)
    engine = OCREngine(ocr_backend=lambda _img: ([], None))
    engine.load()
    app = create_app(settings=settings, engine=engine)

    async def invoke() -> None:
        sent_first = False

        async def receive() -> dict[str, Any]:
            nonlocal sent_first
            if not sent_first:
                sent_first = True
                return {"type": "http.request", "body": b"partial", "more_body": True}
            return {"type": "http.disconnect"}

        async def send(message: MutableMapping[str, Any]) -> None:
            return None

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/ocr",
            "raw_path": b"/api/v1/ocr",
            "query_string": b"",
            "headers": [
                (b"content-type", b"application/octet-stream"),
                (b"content-length", b"100"),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }
        await app(scope, receive, send)

    try:
        asyncio.run(invoke())
        stats = engine.stats()
    finally:
        engine.close()

    assert stats["total_requests"] == 1
    assert stats["failed_requests"] == 1
    assert stats["success_requests"] == 0


def test_real_engine_executor_submit_failure_releases_permit_and_recovers() -> None:
    """FIX-005: 真实 OCREngine 下 executor.submit 抛 RuntimeError 不泄漏许可、准确计失败且恢复后正常识别。"""
    real_engine = OCREngine()
    app = create_app(settings=_test_settings(), engine=real_engine)
    image_bytes = _make_image(fmt="PNG", text="Ab12", size=(300, 100))

    with TestClient(app, raise_server_exceptions=False) as client:
        assert real_engine._executor is not None
        with patch.object(real_engine._executor, "submit", side_effect=RuntimeError("boom")):
            r1 = client.post(
                "/api/v1/ocr",
                content=image_bytes,
                headers={"Content-Type": "image/png"},
            )
            assert r1.status_code == 500
            _assert_valid_uuid(r1.headers.get("X-Request-ID"))
            assert r1.json() == {
                "code": ErrorCode.INTERNAL_ERROR,
                "message": "Internal server error",
                "data": None,
            }
            assert "boom" not in r1.text
            assert "Traceback" not in r1.text

            h1 = client.get("/health")
            assert h1.status_code == 200
            d1 = h1.json()["data"]
            assert d1["active_requests"] == 0
            assert d1["pending_requests"] == 0
            assert d1["total_requests"] == 1
            assert d1["failed_requests"] == 1
            assert d1["success_requests"] == 0

            r2 = client.post(
                "/api/v1/ocr",
                content=image_bytes,
                headers={"Content-Type": "image/png"},
            )
            assert r2.status_code == 500
            d2 = client.get("/health").json()["data"]
            assert d2["active_requests"] == 0
            assert d2["pending_requests"] == 0
            assert d2["total_requests"] == 2
            assert d2["failed_requests"] == 2
            assert d2["success_requests"] == 0

        # 恢复正常 submit 后，下一个请求可正常获取许可并完成真实识别
        r_ok = client.post(
            "/api/v1/ocr",
            content=image_bytes,
            headers={"Content-Type": "image/png"},
        )
        assert r_ok.status_code == 200
        _assert_valid_uuid(r_ok.headers.get("X-Request-ID"))
        ok_body = r_ok.json()
        assert ok_body["code"] == ErrorCode.OK
        assert ok_body["data"]["text"].strip().replace(" ", "") == "Ab12"

        d_ok = client.get("/health").json()["data"]
        assert d_ok["active_requests"] == 0
        assert d_ok["pending_requests"] == 0
        assert d_ok["total_requests"] == 3
        assert d_ok["success_requests"] == 1
        assert d_ok["failed_requests"] == 2


def test_asgi_queued_and_executing_client_disconnect() -> None:
    """FIX-001: 请求体读完后，排队中断开立即移出队列且不推理；执行中断开保持许可至线程退出且不重复计数。"""
    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    executed_widths: list[int] = []
    req1_entered = threading.Event()
    req1_release = threading.Event()
    req2_entered = threading.Event()
    req2_release = threading.Event()
    req2_finished = threading.Event()

    def controlled_backend(image: Any) -> tuple[Any, Any]:
        nonlocal in_flight, max_in_flight
        width = int(image.shape[1])
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            executed_widths.append(width)
        try:
            if width == 110:
                req1_entered.set()
                req1_release.wait(timeout=2.0)
            elif width == 120:
                req2_entered.set()
                req2_release.wait(timeout=2.0)
            return [[[0, 0], [40, 0], [40, 20], [0, 20]], f"W{width}", 0.99], None
        finally:
            with lock:
                in_flight -= 1
            if width == 120:
                req2_finished.set()

    # 修正返回结构为 list[row]
    def backend_wrapper(image: Any) -> tuple[Any, Any]:
        row, _ = controlled_backend(image)
        return [row], None

    settings = _test_settings(REQUEST_TIMEOUT=2.0, MAX_PENDING_REQUESTS=4)
    engine = OCREngine(
        max_pending_requests=4,
        request_timeout=2.0,
        ocr_backend=backend_wrapper,
    )
    engine.load()
    app = create_app(settings=settings, engine=engine)

    img1 = _make_image(size=(110, 40))
    img2 = _make_image(size=(120, 40))
    img3 = _make_image(size=(130, 40))

    async def send_ocr_asgi(
        payload: bytes,
        disconnect_trigger: asyncio.Event,
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        body_sent = False
        sent_status = 0
        resp_headers: dict[str, str] = {}
        resp_body = bytearray()

        async def receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": payload, "more_body": False}
            await disconnect_trigger.wait()
            return {"type": "http.disconnect"}

        async def send(message: MutableMapping[str, Any]) -> None:
            nonlocal sent_status
            if message["type"] == "http.response.start":
                sent_status = int(message["status"])
                for key, value in message.get("headers", []):
                    resp_headers[key.decode("latin-1").lower()] = value.decode("latin-1")
            elif message["type"] == "http.response.body":
                resp_body.extend(message.get("body", b""))

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/ocr",
            "raw_path": b"/api/v1/ocr",
            "query_string": b"",
            "headers": [
                (b"content-type", b"image/png"),
                (b"content-length", str(len(payload)).encode("ascii")),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }
        await app(scope, receive, send)
        return sent_status, resp_headers, json.loads(resp_body.decode("utf-8"))

    async def scenario() -> None:
        d1, d2, d3 = asyncio.Event(), asyncio.Event(), asyncio.Event()
        t1 = asyncio.create_task(send_ocr_asgi(img1, d1))
        await asyncio.to_thread(req1_entered.wait, 1.0)

        t2 = asyncio.create_task(send_ocr_asgi(img2, d2))
        await asyncio.sleep(0.02)
        t3 = asyncio.create_task(send_ocr_asgi(img3, d3))
        await asyncio.sleep(0.02)

        assert engine.stats()["active_requests"] == 1
        assert engine.stats()["pending_requests"] == 2

        # 1) 排队中的 t3 断开：立即从等待队列移除且绝不进入推理
        d3.set()
        s3, h3, b3 = await asyncio.wait_for(t3, timeout=0.5)
        assert s3 == 499
        _assert_valid_uuid(h3.get("x-request-id"))
        assert b3["code"] == ErrorCode.REQUEST_TIMEOUT
        assert engine.stats()["pending_requests"] == 1

        # 2) 放行 t1，t1 成功完成，t2 进入推理执行
        req1_release.set()
        s1, _h1, b1 = await asyncio.wait_for(t1, timeout=1.0)
        assert s1 == 200
        assert b1["code"] == ErrorCode.OK
        assert b1["data"]["text"] == "W110"

        await asyncio.to_thread(req2_entered.wait, 1.0)
        assert engine.stats()["active_requests"] == 1

        # 3) 执行中的 t2 断开：立即返回 499 并计 1 次失败，但工作线程结束前仍持有许可
        d2.set()
        s2, _h2, b2 = await asyncio.wait_for(t2, timeout=0.5)
        assert s2 == 499
        assert b2["code"] == ErrorCode.REQUEST_TIMEOUT
        assert engine.stats()["active_requests"] == 1
        assert not req2_finished.is_set()

        req2_release.set()
        await asyncio.to_thread(req2_finished.wait, 1.0)
        await asyncio.sleep(0.03)

        assert executed_widths == [110, 120]
        assert max_in_flight == 1
        leftover = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert leftover == []

    try:
        asyncio.run(scenario())
        stats = engine.stats()
    finally:
        req1_release.set()
        req2_release.set()
        engine.close()

    assert stats["active_requests"] == 0
    assert stats["pending_requests"] == 0
    assert stats["total_requests"] == 3
    assert stats["success_requests"] == 1
    assert stats["failed_requests"] == 2


def test_real_subprocess_queued_client_disconnect_cancels_pending_inference() -> None:
    """FIX-001 真实 TCP 子进程验证：3 张大图并发入队，关闭最后一条排队连接后立即移出队列且不执行第 3 次推理。"""
    port = _find_free_port()
    env = {
        "APP_HOST": "127.0.0.1",
        "APP_PORT": str(port),
        "LOG_LEVEL": "WARNING",
        "REQUEST_TIMEOUT": "10",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.main"],
        cwd=str(PROJECT_ROOT),
        env={**dict(__import__("os").environ), **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    sockets: list[socket.socket] = []
    try:
        deadline = time.monotonic() + 20.0
        healthy = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stdout, stderr = proc.communicate()
                raise AssertionError(
                    f"Server exited early with code {proc.returncode}: stdout={stdout} stderr={stderr}"
                )
            try:
                resp = httpx2.get(f"http://127.0.0.1:{port}/health", timeout=1.0)
                if resp.status_code == 200:
                    healthy = True
                    break
            except httpx2.HTTPError:
                time.sleep(0.1)
        assert healthy is True

        large_png = _make_image(fmt="PNG", size=(1800, 1800))
        raw_request = (
            "POST /api/v1/ocr HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Content-Type: image/png\r\n"
            f"Content-Length: {len(large_png)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii") + large_png

        for idx in range(3):
            sock = socket.create_connection(("127.0.0.1", port), timeout=10.0)
            sockets.append(sock)
            sock.sendall(raw_request)
            if idx < 2:
                time.sleep(0.015)

        # 轮询确认 active_requests == 1 且 pending_requests == 2
        queue_deadline = time.monotonic() + 2.0
        observed_queued = False
        while time.monotonic() < queue_deadline:
            h_data = httpx2.get(f"http://127.0.0.1:{port}/health", timeout=1.0).json()["data"]
            if h_data["active_requests"] == 1 and h_data["pending_requests"] == 2:
                observed_queued = True
                break
            time.sleep(0.01)
        assert observed_queued is True

        # 主动关闭最后一个排队连接的 TCP 套接字
        sockets[2].close()

        # 短暂轮询确认排队中的第 3 个请求被及时移除并计入失败（而非等前两个跑完后继续执行推理）
        remove_deadline = time.monotonic() + 0.15
        removed_promptly = False
        while time.monotonic() < remove_deadline:
            h_after = httpx2.get(f"http://127.0.0.1:{port}/health", timeout=1.0).json()["data"]
            if h_after["pending_requests"] <= 1 and h_after["failed_requests"] == 1:
                removed_promptly = True
                break
            time.sleep(0.01)
        assert removed_promptly is True

        # 读取前两个正常连接响应
        for sock in sockets[:2]:
            chunks: list[bytes] = []
            while True:
                buf = sock.recv(4096)
                if not buf:
                    break
                chunks.append(buf)
            raw_resp = b"".join(chunks)
            assert b"HTTP/1.1 200 OK" in raw_resp

        # 等待全部执行结束并核对最终统计：success_requests == 2（不是 3！），failed_requests == 1
        finish_deadline = time.monotonic() + 10.0
        final_data: dict[str, Any] = {}
        while time.monotonic() < finish_deadline:
            final_data = httpx2.get(f"http://127.0.0.1:{port}/health", timeout=1.0).json()["data"]
            if final_data["active_requests"] == 0 and final_data["pending_requests"] == 0:
                break
            time.sleep(0.02)

        assert final_data["active_requests"] == 0
        assert final_data["pending_requests"] == 0
        assert final_data["total_requests"] == 3
        assert final_data["success_requests"] == 2
        assert final_data["failed_requests"] == 1
    finally:
        for sock in sockets:
            with __import__("contextlib").suppress(Exception):
                sock.close()
        proc.terminate()
        try:
            proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
