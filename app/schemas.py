"""统一响应模型与业务错误码定义。"""

from enum import IntEnum

from pydantic import BaseModel


class ErrorCode(IntEnum):
    """HTTP 接口统一业务错误码。"""

    OK = 0
    EMPTY_REQUEST_BODY = 1001
    UNSUPPORTED_MEDIA_TYPE = 1002
    IMAGE_TOO_LARGE = 1003
    IMAGE_TOO_MANY_PIXELS = 1004
    IMAGE_DECODE_FAILED = 1005
    MULTILINE_NOT_SUPPORTED = 1006
    QUEUE_FULL = 2001
    MODEL_UNAVAILABLE = 2002
    REQUEST_TIMEOUT = 2003
    ENGINE_ERROR = 3001
    INTERNAL_ERROR = 9999


class APIResponse[T](BaseModel):
    """统一业务 JSON 响应包装。"""

    code: int
    message: str
    data: T | None = None


class OCRData(BaseModel):
    """单图识别结果数据。"""

    text: str
    confidence: float
    elapsed_ms: int


class OCRResponse(BaseModel):
    """POST /api/v1/ocr 成功响应。"""

    code: int = ErrorCode.OK
    message: str = "success"
    data: OCRData


class ErrorResponse(BaseModel):
    """统一失败响应。"""

    code: int
    message: str
    data: None = None


class HealthData(BaseModel):
    """GET /health 数据载荷。"""

    status: str
    model_loaded: bool
    uptime_seconds: int
    active_requests: int
    pending_requests: int
    total_requests: int
    success_requests: int
    failed_requests: int
    avg_elapsed_ms: float


class HealthResponse(BaseModel):
    """GET /health 响应。"""

    code: int = ErrorCode.OK
    message: str = "success"
    data: HealthData


class VersionData(BaseModel):
    """GET /version 数据载荷。"""

    version: str
    engine: str
    engine_version: str
    model_version: str
    runtime: str
    runtime_version: str


class VersionResponse(BaseModel):
    """GET /version 响应。"""

    code: int = ErrorCode.OK
    message: str = "success"
    data: VersionData
