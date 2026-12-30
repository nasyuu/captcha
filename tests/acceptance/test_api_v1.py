import asyncio
import logging
import threading
import time
import tomllib
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx2
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from app.config import Settings
from app.engine import OCREngine
from app.main import app, create_app
from app.schemas import ErrorCode

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
MAX_BYTES = 4 * 1024 * 1024
MAX_PIXELS = 4_000_000
MAX_SIDE = 4096


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as session:
        yield session


def make_image(
    fmt: str = "PNG",
    text: str = "",
    size: tuple[int, int] = (500, 100),
    font_size: int = 44,
    position: tuple[int, int] = (30, 20),
    lines: list[str] | None = None,
) -> bytes:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=font_size)
    if lines:
        y = position[1]
        for line in lines:
            draw.text((position[0], y), line, font=font, fill="black")
            y += font_size + 36
    elif text:
        draw.text(position, text, font=font, fill="black")
    buf = BytesIO()
    image.save(buf, fmt)
    return buf.getvalue()


def make_animated_gif() -> bytes:
    frame1 = Image.new("RGB", (80, 40), "white")
    frame2 = Image.new("RGB", (80, 40), "black")
    buf = BytesIO()
    frame1.save(
        buf,
        format="GIF",
        save_all=True,
        append_images=[frame2],
        duration=100,
        loop=0,
    )
    return buf.getvalue()


def assert_uuid(value: str | None) -> None:
    assert value is not None
    parsed = uuid.UUID(value)
    assert str(parsed) == value


def assert_error_envelope(
    response: Any,
    *,
    expected_status: int,
    expected_code: int,
) -> dict[str, Any]:
    assert response.status_code == expected_status
    assert_uuid(response.headers.get("X-Request-ID"))
    body = response.json()
    assert body["code"] == expected_code
    assert isinstance(body["message"], str) and body["message"]
    assert body["data"] is None
    assert "Traceback" not in body["message"]
    return body


def test_old_prototype_ocr_path_removed(client: TestClient) -> None:
    response = client.post(
        "/ocr",
        content=make_image("PNG"),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 404
    assert_uuid(response.headers.get("X-Request-ID"))


@pytest.mark.parametrize(
    ("fmt", "mime"),
    [
        ("PNG", "application/octet-stream"),
        ("PNG", "image/png"),
        ("JPEG", "application/octet-stream"),
        ("JPEG", "image/jpeg"),
        ("WEBP", "image/webp"),
        ("BMP", "image/bmp"),
        ("GIF", "image/gif"),
        ("PNG", "IMAGE/PNG; charset=binary"),
        # 声明错误的允许 MIME，实际按文件内容解码通过
        ("JPEG", "image/png"),
    ],
)
def test_ocr_supported_formats_and_media_types(client: TestClient, fmt: str, mime: str) -> None:
    payload = make_image(fmt=fmt, text="Hello World", size=(520, 110))
    response = client.post(
        "/api/v1/ocr",
        content=payload,
        headers={"Content-Type": mime},
    )
    assert response.status_code == 200
    assert_uuid(response.headers.get("X-Request-ID"))
    body = response.json()
    assert body["code"] == ErrorCode.OK
    assert body["message"] == "success"
    data = body["data"]
    assert isinstance(data["text"], str)
    assert 0.0 <= data["confidence"] <= 1.0
    assert isinstance(data["elapsed_ms"], int) and data["elapsed_ms"] >= 0
    assert data["text"].replace(" ", "") == "HelloWorld"


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP", "BMP", "GIF"])
def test_ocr_blank_image_returns_empty_success(client: TestClient, fmt: str) -> None:
    payload = make_image(fmt=fmt, text="", size=(300, 80))
    response = client.post(
        "/api/v1/ocr",
        content=payload,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 200
    assert_uuid(response.headers.get("X-Request-ID"))
    body = response.json()
    assert body["code"] == ErrorCode.OK
    assert body["message"] == "success"
    assert body["data"]["text"] == ""
    assert body["data"]["confidence"] == 0.0
    assert isinstance(body["data"]["elapsed_ms"], int) and body["data"]["elapsed_ms"] >= 0


def test_ocr_empty_body_returns_1001(client: TestClient) -> None:
    response = client.post(
        "/api/v1/ocr",
        content=b"",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert_error_envelope(
        response,
        expected_status=400,
        expected_code=ErrorCode.EMPTY_REQUEST_BODY,
    )


@pytest.mark.parametrize(
    "content_type",
    [
        "application/json",
        "text/plain",
        "multipart/form-data",
        "application/x-www-form-urlencoded",
        "image/svg+xml",
        "application/pdf",
    ],
)
def test_ocr_unsupported_media_type_returns_1002(client: TestClient, content_type: str) -> None:
    response = client.post(
        "/api/v1/ocr",
        content=b"placeholder",
        headers={"Content-Type": content_type},
    )
    assert_error_envelope(
        response,
        expected_status=415,
        expected_code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    )


def test_ocr_animated_gif_returns_1002(client: TestClient) -> None:
    response = client.post(
        "/api/v1/ocr",
        content=make_animated_gif(),
        headers={"Content-Type": "image/gif"},
    )
    assert_error_envelope(
        response,
        expected_status=415,
        expected_code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    )


@pytest.mark.parametrize(
    ("mime", "payload"),
    [
        ("application/octet-stream", b"not-an-image"),
        ("image/png", b"<html><body>fake png</body></html>"),
        ("image/jpeg", b"plain text disguised as jpeg"),
        ("image/png", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'),
        ("application/octet-stream", b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"),
        ("image/png", make_image("PNG", "ABC")[:24]),
        ("image/jpeg", make_image("JPEG", "ABC")[:24]),
    ],
)
def test_ocr_corrupted_or_disguised_image_returns_1005(
    client: TestClient, mime: str, payload: bytes
) -> None:
    response = client.post("/api/v1/ocr", content=payload, headers={"Content-Type": mime})
    assert_error_envelope(
        response,
        expected_status=422,
        expected_code=ErrorCode.IMAGE_DECODE_FAILED,
    )


def test_ocr_byte_limit_boundary(client: TestClient) -> None:
    at_limit = client.post(
        "/api/v1/ocr",
        content=b"x" * MAX_BYTES,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert_error_envelope(
        at_limit,
        expected_status=422,
        expected_code=ErrorCode.IMAGE_DECODE_FAILED,
    )

    over_limit = client.post(
        "/api/v1/ocr",
        content=b"x" * (MAX_BYTES + 1),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert_error_envelope(
        over_limit,
        expected_status=413,
        expected_code=ErrorCode.IMAGE_TOO_LARGE,
    )


@pytest.mark.parametrize(
    ("size", "expected_status", "expected_code"),
    [
        ((2000, 2000), 200, ErrorCode.OK),
        ((MAX_SIDE, 64), 200, ErrorCode.OK),
        # BUG-001 复验：极端宽高比合法尺寸不再触发 500
        ((MAX_SIDE, 32), 200, ErrorCode.OK),
        ((MAX_SIDE, 1), 200, ErrorCode.OK),
        ((2001, 2000), 413, ErrorCode.IMAGE_TOO_MANY_PIXELS),
        ((MAX_SIDE + 1, 1), 413, ErrorCode.IMAGE_TOO_MANY_PIXELS),
        ((1, MAX_SIDE + 1), 413, ErrorCode.IMAGE_TOO_MANY_PIXELS),
    ],
)
def test_ocr_pixel_and_extreme_aspect_boundaries(
    client: TestClient,
    size: tuple[int, int],
    expected_status: int,
    expected_code: int,
) -> None:
    assert MAX_PIXELS == 4_000_000
    payload = make_image(fmt="PNG", text="", size=size)
    response = client.post(
        "/api/v1/ocr",
        content=payload,
        headers={"Content-Type": "application/octet-stream"},
    )
    if expected_status == 200:
        assert response.status_code == 200
        assert_uuid(response.headers.get("X-Request-ID"))
        body = response.json()
        assert body["code"] == ErrorCode.OK
        assert body["data"]["text"] == ""
        assert body["data"]["confidence"] == 0.0
    else:
        assert_error_envelope(
            response,
            expected_status=expected_status,
            expected_code=expected_code,
        )


def test_ocr_multiline_real_model_returns_1006(client: TestClient) -> None:
    payload = make_image(
        fmt="PNG",
        size=(520, 220),
        font_size=40,
        position=(30, 20),
        lines=["LineOne1", "LineTwo2"],
    )
    response = client.post(
        "/api/v1/ocr",
        content=payload,
        headers={"Content-Type": "image/png"},
    )
    assert_error_envelope(
        response,
        expected_status=422,
        expected_code=ErrorCode.MULTILINE_NOT_SUPPORTED,
    )


def test_ocr_multiline_stub_returns_1006() -> None:
    def fake_backend(_img: Any):
        return (
            [
                ([[0, 0], [80, 0], [80, 20], [0, 20]], "Top", 0.99),
                ([[0, 60], [80, 60], [80, 80], [0, 80]], "Bottom", 0.98),
            ],
            None,
        )

    engine = OCREngine(ocr_backend=fake_backend)
    settings = Settings(_env_file=None, ENABLE_WEB_UI=False, ENABLE_DOCS=False)  # type: ignore[call-arg]
    test_app = create_app(settings=settings, engine=engine)
    with TestClient(test_app) as session:
        response = session.post(
            "/api/v1/ocr",
            content=make_image("PNG", ""),
            headers={"Content-Type": "image/png"},
        )
    assert_error_envelope(
        response,
        expected_status=422,
        expected_code=ErrorCode.MULTILINE_NOT_SUPPORTED,
    )


@pytest.mark.parametrize(
    "expected_text",
    [
        "AbCd1234",
        "OCR2026",
        "aB9xY3",
        "Hello World",
    ],
)
def test_ocr_printed_text_case_effect(client: TestClient, expected_text: str) -> None:
    """效果测试：区分 HTTP 200 协议成功与严格大小写整串匹配。"""
    payload = make_image(fmt="PNG", text=expected_text, size=(520, 110), font_size=44)
    response = client.post(
        "/api/v1/ocr",
        content=payload,
        headers={"Content-Type": "image/png"},
    )
    assert response.status_code == 200
    assert_uuid(response.headers.get("X-Request-ID"))
    body = response.json()
    assert body["code"] == ErrorCode.OK
    assert body["data"]["text"] == expected_text, (
        f"Expected exact text {expected_text!r}, got {body['data']['text']!r} "
        f"(confidence={body['data']['confidence']!r})"
    )


def test_health_and_version_fields(client: TestClient) -> None:
    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert_uuid(health_resp.headers.get("X-Request-ID"))
    h_body = health_resp.json()
    assert h_body["code"] == ErrorCode.OK
    assert h_body["message"] == "success"
    h_data = h_body["data"]
    expected_health_keys = {
        "status",
        "model_loaded",
        "uptime_seconds",
        "active_requests",
        "pending_requests",
        "total_requests",
        "success_requests",
        "failed_requests",
        "avg_elapsed_ms",
    }
    assert expected_health_keys.issubset(h_data.keys())
    assert h_data["status"] == "healthy"
    assert h_data["model_loaded"] is True

    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    expected_version = pyproject["project"]["version"]

    ver_resp = client.get("/version")
    assert ver_resp.status_code == 200
    assert_uuid(ver_resp.headers.get("X-Request-ID"))
    v_body = ver_resp.json()
    assert v_body["code"] == ErrorCode.OK
    v_data = v_body["data"]
    assert v_data["version"] == expected_version
    for key in ("engine", "engine_version", "model_version", "runtime", "runtime_version"):
        assert isinstance(v_data[key], str) and v_data[key]


def test_health_503_when_model_unavailable() -> None:
    engine = OCREngine(ocr_backend=lambda _img: ([], None))
    settings = Settings(_env_file=None, ENABLE_WEB_UI=False, ENABLE_DOCS=False)  # type: ignore[call-arg]
    test_app = create_app(settings=settings, engine=engine)
    with TestClient(test_app) as session:
        engine.close()
        response = session.get("/health")
    assert response.status_code == 503
    assert_uuid(response.headers.get("X-Request-ID"))
    body = response.json()
    assert body["code"] == ErrorCode.MODEL_UNAVAILABLE
    assert body["data"]["status"] == "unhealthy"
    assert body["data"]["model_loaded"] is False


@pytest.mark.parametrize(
    ("enable_web_ui", "enable_docs"),
    [
        (True, True),
        (True, False),
        (False, True),
        (False, False),
    ],
)
def test_feature_switches_and_offline_docs(enable_web_ui: bool, enable_docs: bool) -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ENABLE_WEB_UI=enable_web_ui,
        ENABLE_DOCS=enable_docs,
    )
    engine = OCREngine(ocr_backend=lambda _img: ([], None))
    test_app = create_app(settings=settings, engine=engine)
    with TestClient(test_app) as session:
        ui_resp = session.get("/")
        assert ui_resp.status_code == (200 if enable_web_ui else 404)
        if enable_web_ui:
            assert "cdn." not in ui_resp.text.lower()
            assert "https://" not in ui_resp.text.lower()

        docs_resp = session.get("/docs")
        openapi_resp = session.get("/openapi.json")
        assert docs_resp.status_code == (200 if enable_docs else 404)
        assert openapi_resp.status_code == (200 if enable_docs else 404)
        if enable_docs:
            assert "/static/swagger/swagger-ui-bundle.js" in docs_resp.text
            assert "/static/swagger/swagger-ui.css" in docs_resp.text
            assert "cdn.jsdelivr.net" not in docs_resp.text
            assert "unpkg.com" not in docs_resp.text
            assert session.get("/static/swagger/swagger-ui-bundle.js").status_code == 200
            assert session.get("/static/swagger/swagger-ui.css").status_code == 200

        assert session.get("/redoc").status_code == 404


def test_concurrency_queue_full_timeout_health_nonblocking_and_release() -> None:
    entered = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0

    def blocking_backend(_img: Any):
        nonlocal in_flight, max_in_flight
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        entered.set()
        release.wait(timeout=2.0)
        with lock:
            in_flight -= 1
        return ([([[0, 0], [10, 0], [10, 10], [0, 10]], "OK", 0.99)], None)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        MAX_PENDING_REQUESTS=1,
        REQUEST_TIMEOUT=0.25,
        ENABLE_WEB_UI=False,
        ENABLE_DOCS=False,
    )
    engine = OCREngine(
        max_pending_requests=1,
        request_timeout=0.25,
        ocr_backend=blocking_backend,
    )
    test_app = create_app(settings=settings, engine=engine)
    payload = make_image("PNG", "")

    async def scenario() -> None:
        transport = httpx2.ASGITransport(app=test_app)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as async_client:
            # 1) 启动第一个会阻塞的推理任务（占满执行位）
            t1 = asyncio.create_task(
                async_client.post(
                    "/api/v1/ocr",
                    content=payload,
                    headers={"Content-Type": "image/png"},
                )
            )
            await asyncio.to_thread(entered.wait, 1.0)
            assert entered.is_set()

            # 2) 探活不排队，在推理阻塞期间仍立刻返回 200
            health_resp = await async_client.get("/health")
            assert health_resp.status_code == 200
            assert health_resp.json()["data"]["active_requests"] == 1

            # 3) 第二个请求进入等待位（MAX_PENDING_REQUESTS=1）
            t2 = asyncio.create_task(
                async_client.post(
                    "/api/v1/ocr",
                    content=payload,
                    headers={"Content-Type": "image/png"},
                )
            )
            await asyncio.sleep(0.05)

            # 4) 第三个请求队列已满，立即返回 2001/503
            r3 = await async_client.post(
                "/api/v1/ocr",
                content=payload,
                headers={"Content-Type": "image/png"},
            )
            assert_error_envelope(
                r3,
                expected_status=503,
                expected_code=ErrorCode.QUEUE_FULL,
            )

            # 5) t1（执行中超时）和 t2（排队超时）均返回 2003/503
            r1, r2 = await asyncio.gather(t1, t2)
            assert_error_envelope(
                r1,
                expected_status=503,
                expected_code=ErrorCode.REQUEST_TIMEOUT,
            )
            assert_error_envelope(
                r2,
                expected_status=503,
                expected_code=ErrorCode.REQUEST_TIMEOUT,
            )

            # 6) 放行阻塞线程，等待许可释放
            release.set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                stats = engine.stats()
                if stats["active_requests"] == 0 and stats["pending_requests"] == 0:
                    break
                await asyncio.sleep(0.02)

            stats = engine.stats()
            assert max_in_flight == 1
            assert stats["active_requests"] == 0
            assert stats["pending_requests"] == 0
            # 三次请求均只计一次，超时工作线程结束不重复计数
            assert stats["total_requests"] == 3
            assert stats["failed_requests"] == 3
            assert stats["success_requests"] == 0

    with TestClient(test_app):
        asyncio.run(scenario())


def test_access_log_single_entry_sanitized_and_no_pil_debug_noise(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    secret_text = "SecretCase987"
    payload = make_image(fmt="PNG", text=secret_text, size=(560, 110), font_size=44)

    with caplog.at_level(logging.DEBUG):
        response = client.post(
            "/api/v1/ocr",
            content=payload,
            headers={"Content-Type": "image/png"},
        )

    assert response.status_code == 200
    request_id = response.headers["X-Request-ID"]
    recognized = response.json()["data"]["text"]
    assert recognized

    access_records = [r for r in caplog.records if r.name == "app.access"]
    assert len(access_records) == 1
    access_msg = access_records[0].getMessage()
    for token in (
        f"request_id={request_id}",
        "ip=",
        "method=POST",
        "path=/api/v1/ocr",
        "status=200",
        "code=0",
        f"size={len(payload)}",
        "elapsed_ms=",
    ):
        assert token in access_msg

    # 全部日志不得泄漏原文、识别文字和图片字节
    combined = "\n".join(r.getMessage() for r in caplog.records)
    assert secret_text not in combined
    assert recognized not in combined
    assert repr(payload[:16]) not in combined
    assert "\\x89PNG" not in combined

    # OBS-001 复验：PIL 插件不再输出 DEBUG chunk 噪音
    pil_debug_records = [
        r for r in caplog.records if r.name.startswith("PIL.") and r.levelno < logging.WARNING
    ]
    assert pil_debug_records == []


def test_entry_failures_counted_in_health_stats(client: TestClient) -> None:
    """FIX-005 验收：空体(1001)、错误类型(1002)、超限(1003) 计入 /health 统计。"""
    before = client.get("/health").json()["data"]

    r_empty = client.post(
        "/api/v1/ocr",
        content=b"",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert_error_envelope(
        r_empty,
        expected_status=400,
        expected_code=ErrorCode.EMPTY_REQUEST_BODY,
    )

    r_mime = client.post(
        "/api/v1/ocr",
        content=b"placeholder",
        headers={"Content-Type": "application/json"},
    )
    assert_error_envelope(
        r_mime,
        expected_status=415,
        expected_code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    )

    r_big = client.post(
        "/api/v1/ocr",
        content=b"x" * (MAX_BYTES + 1),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert_error_envelope(
        r_big,
        expected_status=413,
        expected_code=ErrorCode.IMAGE_TOO_LARGE,
    )

    after = client.get("/health").json()["data"]
    assert after["total_requests"] == before["total_requests"] + 3
    assert after["failed_requests"] == before["failed_requests"] + 3
    assert after["success_requests"] == before["success_requests"]
    assert after["total_requests"] == after["success_requests"] + after["failed_requests"]


def test_slow_upload_timeout_returns_2003_before_body_completes() -> None:
    """FIX-001 验收：声明 2 字节仅发 1 字节并挂起，在超时后立即返回 503/2003。"""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        REQUEST_TIMEOUT=0.2,
        ENABLE_WEB_UI=False,
        ENABLE_DOCS=False,
    )
    engine = OCREngine(
        request_timeout=0.2,
        ocr_backend=lambda _img: ([], None),
    )
    test_app = create_app(settings=settings, engine=engine)

    async def invoke() -> tuple[int, dict[str, str], dict[str, Any]]:
        sent_first = False
        hang = asyncio.Event()
        sent_status = 0
        resp_headers: dict[str, str] = {}
        resp_body = bytearray()

        async def receive() -> dict[str, Any]:
            nonlocal sent_first
            if not sent_first:
                sent_first = True
                return {"type": "http.request", "body": b"a", "more_body": True}
            await hang.wait()
            return {"type": "http.request", "body": b"b", "more_body": False}

        async def send(message: Any) -> None:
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
        await asyncio.wait_for(test_app(scope, receive, send), timeout=1.5)
        hang.set()
        import json

        return sent_status, resp_headers, json.loads(resp_body.decode("utf-8"))

    with TestClient(test_app):
        status, headers, body = asyncio.run(invoke())
        stats = engine.stats()

    assert status == 503
    assert_uuid(headers.get("x-request-id"))
    assert body["code"] == ErrorCode.REQUEST_TIMEOUT
    assert body["data"] is None
    assert stats["active_requests"] == 0
    assert stats["pending_requests"] == 0
    assert stats["total_requests"] == 1
    assert stats["failed_requests"] == 1


def test_executor_submit_failure_does_not_leak_permit_and_counts_once_fix_005() -> None:
    """FIX-005 二次验收回归：真实 OCREngine 线程池提交异常不泄漏许可、计 1 次失败且后续恢复正常。"""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ENABLE_WEB_UI=False,
        ENABLE_DOCS=False,
    )
    engine = OCREngine()
    test_app = create_app(settings=settings, engine=engine)
    payload = make_image(fmt="PNG", text="AbCd1234", size=(520, 110), font_size=44)

    with TestClient(test_app, raise_server_exceptions=False) as session:
        assert engine._executor is not None
        with patch.object(engine._executor, "submit", side_effect=RuntimeError("boom")):
            failed_resp = session.post(
                "/api/v1/ocr",
                content=payload,
                headers={"Content-Type": "image/png"},
            )
            body = assert_error_envelope(
                failed_resp,
                expected_status=500,
                expected_code=ErrorCode.INTERNAL_ERROR,
            )
            assert body["message"] == "Internal server error"
            assert "boom" not in failed_resp.text

            h_failed = session.get("/health").json()["data"]
            assert h_failed["active_requests"] == 0
            assert h_failed["pending_requests"] == 0
            assert h_failed["total_requests"] == 1
            assert h_failed["failed_requests"] == 1
            assert h_failed["success_requests"] == 0

        ok_resp = session.post(
            "/api/v1/ocr",
            content=payload,
            headers={"Content-Type": "image/png"},
        )
        assert ok_resp.status_code == 200
        assert_uuid(ok_resp.headers.get("X-Request-ID"))
        assert ok_resp.json()["code"] == ErrorCode.OK
        assert ok_resp.json()["data"]["text"] == "AbCd1234"

        h_recovered = session.get("/health").json()["data"]
        assert h_recovered["active_requests"] == 0
        assert h_recovered["pending_requests"] == 0
        assert h_recovered["total_requests"] == 2
        assert h_recovered["success_requests"] == 1
        assert h_recovered["failed_requests"] == 1


def test_queued_client_disconnect_removed_before_inference_fix_001() -> None:
    """FIX-001 二次验收回归：排队等待期间客户端断开连接立即移出等待队列，绝不继续执行推理。"""
    import json

    entered = threading.Event()
    release = threading.Event()
    executed_widths: list[int] = []

    def slow_backend(img: Any) -> tuple[Any, Any]:
        width = int(img.shape[1])
        executed_widths.append(width)
        if width == 100:
            entered.set()
            release.wait(timeout=2.0)
        return ([([[0, 0], [20, 0], [20, 10], [0, 10]], f"W{width}", 0.99)], None)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        REQUEST_TIMEOUT=2.0,
        MAX_PENDING_REQUESTS=4,
        ENABLE_WEB_UI=False,
        ENABLE_DOCS=False,
    )
    engine = OCREngine(
        max_pending_requests=4,
        request_timeout=2.0,
        ocr_backend=slow_backend,
    )
    test_app = create_app(settings=settings, engine=engine)

    img1 = make_image("PNG", "", size=(100, 40))
    img2 = make_image("PNG", "", size=(200, 40))
    img3 = make_image("PNG", "", size=(300, 40))

    async def invoke_asgi(payload: bytes, disc_evt: asyncio.Event) -> tuple[int, dict[str, Any]]:
        sent_body = False
        status_code = 0
        raw = bytearray()

        async def receive() -> dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": payload, "more_body": False}
            await disc_evt.wait()
            return {"type": "http.disconnect"}

        async def send(message: Any) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            elif message["type"] == "http.response.body":
                raw.extend(message.get("body", b""))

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
        await test_app(scope, receive, send)
        return status_code, json.loads(raw.decode("utf-8"))

    async def scenario() -> None:
        d1, d2, d3 = asyncio.Event(), asyncio.Event(), asyncio.Event()
        t1 = asyncio.create_task(invoke_asgi(img1, d1))
        await asyncio.to_thread(entered.wait, 1.0)
        t2 = asyncio.create_task(invoke_asgi(img2, d2))
        await asyncio.sleep(0.02)
        t3 = asyncio.create_task(invoke_asgi(img3, d3))
        await asyncio.sleep(0.02)

        assert engine.stats()["active_requests"] == 1
        assert engine.stats()["pending_requests"] == 2

        d3.set()
        s3, b3 = await asyncio.wait_for(t3, timeout=0.5)
        assert s3 == 499
        assert b3["code"] == ErrorCode.REQUEST_TIMEOUT
        assert engine.stats()["pending_requests"] == 1

        release.set()
        (s1, b1), (s2, b2) = await asyncio.gather(t1, t2)
        assert s1 == 200 and b1["data"]["text"] == "W100"
        assert s2 == 200 and b2["data"]["text"] == "W200"

    with TestClient(test_app):
        try:
            asyncio.run(scenario())
        finally:
            release.set()
        stats = engine.stats()

    assert executed_widths == [100, 200]
    assert stats["active_requests"] == 0
    assert stats["pending_requests"] == 0
    assert stats["total_requests"] == 3
    assert stats["success_requests"] == 2
    assert stats["failed_requests"] == 1
