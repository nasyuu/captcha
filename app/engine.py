"""OCR 引擎封装、并发排队与进程内统计模块。"""

import asyncio
import hashlib
import importlib.metadata
import logging
import math
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR
from starlette.requests import ClientDisconnect

from app.images import ImageError, decode_image

logger = logging.getLogger(__name__)


class OCRError(Exception):
    """OCR 推理与调度失败异常。"""

    def __init__(self, code: int, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class OCRLine:
    """单个检测框对应的识别文本与置信度。"""

    text: str
    confidence: float


@dataclass(frozen=True)
class OCRResult:
    """单次识别结果。"""

    text: str
    confidence: float
    lines: list[OCRLine]


def _extract_model_paths(backend: Any) -> list[Path]:
    """从 RapidOCR 实例读取实际加载的 ONNX 模型文件路径。"""
    candidates: list[Any] = []
    text_det = getattr(backend, "text_det", None)
    if text_det is not None:
        det_infer = getattr(text_det, "infer", None)
        det_sess = getattr(det_infer, "session", None)
        candidates.append(getattr(det_sess, "_model_path", None))
    text_rec = getattr(backend, "text_rec", None)
    if text_rec is not None:
        rec_sess = getattr(text_rec, "session", None)
        rec_inner = getattr(rec_sess, "session", None)
        candidates.append(getattr(rec_inner, "_model_path", None))
    text_cls = getattr(backend, "text_cls", None)
    if text_cls is not None:
        cls_infer = getattr(text_cls, "infer", None)
        cls_sess = getattr(cls_infer, "session", None)
        candidates.append(getattr(cls_sess, "_model_path", None))

    paths: list[Path] = []
    for raw in candidates:
        if isinstance(raw, (str, Path)):
            path = Path(raw)
            if path.is_file():
                paths.append(path)
    return paths


def _compute_model_version(backend: Any) -> str:
    """生成可追溯到实际模型文件的版本标识。"""
    paths = _extract_model_paths(backend)
    if not paths:
        return "custom"
    digest = hashlib.sha256()
    names: list[str] = []
    for path in sorted(paths, key=lambda p: p.name):
        names.append(path.name)
        digest.update(path.name.encode("utf-8"))
        digest.update(path.read_bytes())
    short_hash = digest.hexdigest()[:12]
    joined = ",".join(names)
    return f"{joined}@{short_hash}"


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _consume_future_exception(fut: Any) -> None:
    """读取已完成 Future 的异常，避免超时或取消后出现未检索异常告警。"""
    if not fut.cancelled():
        fut.exception()


def _pad_extreme_aspect_ratio(image: np.ndarray, max_side_len: int = 2000) -> np.ndarray:
    """对极端宽高比图片补白边，避免 RapidOCR 缩放后边长归零抛出 ResizeImgError。"""
    h, w = image.shape[:2]
    max_side = max(h, w)
    if max_side <= max_side_len:
        return image
    # reduce_max_side 按 max_side_len 缩放并四舍五入到 32 的倍数；保证缩放后短边 >= 32。
    min_required = math.ceil(32 * (max_side / max_side_len))
    pad_h = max(0, min_required - h)
    pad_w = max(0, min_required - w)
    if pad_h == 0 and pad_w == 0:
        return image
    return np.pad(image, ((0, pad_h), (0, pad_w), (0, 0)), mode="constant", constant_values=255)


def _cluster_lines(rows: list[Any]) -> list[list[tuple[float, str, float]]]:
    """按检测框垂直位置聚类为文本行，行内按左到右排序。"""
    items: list[tuple[float, float, float, float, float, str, float]] = []
    for row in rows:
        if len(row) < 3:
            continue
        box, text, score = row[0], str(row[1]), float(row[2])
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        x_min = min(xs)
        y_min = min(ys)
        y_max = max(ys)
        height = max(y_max - y_min, 1.0)
        y_center = (y_min + y_max) / 2.0
        items.append((y_center, y_min, y_max, height, x_min, text, score))

    items.sort(key=lambda item: (item[0], item[4]))
    clusters: list[dict[str, Any]] = []
    for y_center, y_min, y_max, height, x_min, text, score in items:
        placed = False
        for cluster in clusters:
            min_h = min(height, cluster["height"])
            overlap = min(y_max, cluster["y_max"]) - max(y_min, cluster["y_min"])
            center_dist = abs(y_center - cluster["y_center"])
            if overlap >= 0.5 * min_h or center_dist <= 0.5 * min_h:
                cluster["items"].append((x_min, text, score))
                cluster["y_min"] = min(cluster["y_min"], y_min)
                cluster["y_max"] = max(cluster["y_max"], y_max)
                cluster["height"] = max(cluster["y_max"] - cluster["y_min"], 1.0)
                cluster["y_center"] = (cluster["y_min"] + cluster["y_max"]) / 2.0
                placed = True
                break
        if not placed:
            clusters.append(
                {
                    "y_min": y_min,
                    "y_max": y_max,
                    "height": height,
                    "y_center": y_center,
                    "items": [(x_min, text, score)],
                }
            )

    grouped: list[list[tuple[float, str, float]]] = []
    for cluster in clusters:
        line_items: list[tuple[float, str, float]] = sorted(
            cluster["items"], key=lambda entry: entry[0]
        )
        grouped.append(line_items)
    return grouped


@dataclass
class _Waiter:
    loop: asyncio.AbstractEventLoop
    event: asyncio.Event
    granted: bool = False
    cancelled: bool = False


class OCREngine:
    """单进程单模型 OCR 引擎封装，支持有限等待和执行许可保护。"""

    def __init__(
        self,
        *,
        max_pending_requests: int = 10,
        request_timeout: float = 3.0,
        max_image_size: int = 4_194_304,
        max_image_pixels: int = 4_000_000,
        ocr_backend: Any = None,
    ) -> None:
        self._max_pending_requests = max_pending_requests
        self._request_timeout = request_timeout
        self._max_image_size = max_image_size
        self._max_image_pixels = max_image_pixels
        self._injected_backend = ocr_backend
        self._backend: Any = None
        self._executor: ThreadPoolExecutor | None = None

        self._state_lock = threading.Lock()
        self._model_loaded = False
        self._started_at: float | None = None
        self._active_requests = 0
        self._pending_requests = 0
        self._waiters: deque[_Waiter] = deque()

        self._total_requests = 0
        self._success_requests = 0
        self._failed_requests = 0
        self._total_elapsed_ms = 0.0

        self._version_info: dict[str, str] = {
            "engine": "rapidocr-onnxruntime",
            "engine_version": _package_version("rapidocr-onnxruntime"),
            "model_version": "unloaded",
            "runtime": "onnxruntime",
            "runtime_version": _package_version("onnxruntime"),
        }

    def load(self) -> None:
        """初始化模型并执行白图预热。"""
        if self._injected_backend is not None:
            backend = self._injected_backend
        else:
            cv2.setNumThreads(1)
            backend = RapidOCR(
                intra_op_num_threads=1,
                inter_op_num_threads=1,
                det_limit_type="max",
                det_limit_side_len=960,
            )
            warmup = np.full((64, 64, 3), 255, dtype=np.uint8)
            backend(warmup)

        model_version = _compute_model_version(backend)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr-worker")
        with self._state_lock:
            self._backend = backend
            self._model_loaded = True
            self._started_at = time.monotonic()
            self._version_info = {
                "engine": "rapidocr-onnxruntime",
                "engine_version": _package_version("rapidocr-onnxruntime"),
                "model_version": model_version,
                "runtime": "onnxruntime",
                "runtime_version": _package_version("onnxruntime"),
            }
        logger.info("OCR engine loaded: model_version=%s", model_version)

    def close(self) -> None:
        """释放引擎资源、标记模型不可用并唤醒所有等待者。"""
        with self._state_lock:
            self._model_loaded = False
            self._backend = None
            executor = self._executor
            self._executor = None
            waiters = list(self._waiters)
            self._waiters.clear()
            self._pending_requests = 0
        for waiter in waiters:
            try:
                waiter.loop.call_soon_threadsafe(waiter.event.set)
            except RuntimeError:
                continue
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=False)

    def version_info(self) -> dict[str, str]:
        """返回引擎、模型与运行时版本信息。"""
        with self._state_lock:
            return dict(self._version_info)

    def stats(self) -> dict[str, int | float | bool]:
        """返回进程内统计指标（不包含图片或识别文字）。"""
        with self._state_lock:
            uptime = 0
            if self._started_at is not None and self._model_loaded:
                uptime = int(max(0.0, time.monotonic() - self._started_at))
            avg_elapsed = (
                round(self._total_elapsed_ms / self._total_requests, 2)
                if self._total_requests > 0
                else 0.0
            )
            return {
                "model_loaded": self._model_loaded,
                "uptime_seconds": uptime,
                "active_requests": self._active_requests,
                "pending_requests": self._pending_requests,
                "total_requests": self._total_requests,
                "success_requests": self._success_requests,
                "failed_requests": self._failed_requests,
                "avg_elapsed_ms": avg_elapsed,
            }

    def check_ready_and_capacity(self) -> None:
        """轻量检查模型是否可用及等待队列是否还有容量（不占用许可、不计数）。"""
        with self._state_lock:
            if not self._model_loaded or self._executor is None:
                raise OCRError(code=2002, message="OCR model is not available", status_code=503)
            if (
                self._active_requests != 0 or self._pending_requests != 0
            ) and self._pending_requests >= self._max_pending_requests:
                raise OCRError(
                    code=2001,
                    message="Service is busy, pending queue is full",
                    status_code=503,
                )

    def record_request(self, *, success: bool, elapsed_ms: float) -> None:
        """记录一次在引擎外部完成终态判定的 OCR 请求结果。"""
        self._record_result(success=success, elapsed_ms=elapsed_ms)

    def _record_result(self, *, success: bool, elapsed_ms: float) -> None:
        with self._state_lock:
            self._total_requests += 1
            if success:
                self._success_requests += 1
            else:
                self._failed_requests += 1
            self._total_elapsed_ms += max(0.0, elapsed_ms)

    def _release_active_locked(self) -> None:
        while self._waiters:
            waiter = self._waiters.popleft()
            self._pending_requests = max(0, self._pending_requests - 1)
            if waiter.cancelled:
                continue
            waiter.granted = True
            try:
                waiter.loop.call_soon_threadsafe(waiter.event.set)
                self._active_requests = 1
                return
            except RuntimeError:
                waiter.granted = False
                continue
        self._active_requests = 0

    def _release_active(self) -> None:
        with self._state_lock:
            self._release_active_locked()

    def _run_sync(self, data: bytes | bytearray, allow_multiline: bool) -> OCRResult:
        try:
            with self._state_lock:
                backend = self._backend
            if backend is None:
                raise OCRError(code=2002, message="OCR model is not available", status_code=503)

            image = decode_image(
                data,
                max_bytes=self._max_image_size,
                max_pixels=self._max_image_pixels,
            )
            image = _pad_extreme_aspect_ratio(image)
            rows, _ = backend(image)
            if not rows:
                return OCRResult(text="", confidence=0.0, lines=[])

            grouped = _cluster_lines(list(rows))
            if not grouped:
                return OCRResult(text="", confidence=0.0, lines=[])

            if len(grouped) > 1 and not allow_multiline:
                raise OCRError(
                    code=1006,
                    message="Multi-line images are not supported",
                    status_code=422,
                )

            ocr_lines: list[OCRLine] = []
            line_texts: list[str] = []
            scores: list[float] = []
            for group in grouped:
                line_texts.append("".join(text for _, text, _ in group))
                for _, text, score in group:
                    ocr_lines.append(OCRLine(text=text, confidence=score))
                    scores.append(score)

            full_text = "\n".join(line_texts)
            avg_confidence = sum(scores) / len(scores) if scores else 0.0
            return OCRResult(text=full_text, confidence=avg_confidence, lines=ocr_lines)
        except (ImageError, OCRError):
            raise
        except Exception as exc:
            logger.exception("OCR engine execution failed")
            raise OCRError(
                code=3001,
                message="OCR engine execution failed",
                status_code=500,
            ) from exc
        finally:
            self._release_active()

    async def recognize(
        self,
        data: bytes | bytearray,
        *,
        start_time: float | None = None,
        allow_multiline: bool = False,
        disconnect_event: asyncio.Event | None = None,
    ) -> OCRResult:
        """执行带容量控制、排队、断开取消和共享超时预算的 OCR 识别。"""
        req_start = time.monotonic() if start_time is None else start_time
        loop = asyncio.get_running_loop()
        waiter: _Waiter | None = None
        recorded = False
        has_permit = False
        worker_submitted = False

        def _record_once(success: bool) -> None:
            nonlocal recorded
            if not recorded:
                recorded = True
                self._record_result(
                    success=success,
                    elapsed_ms=(time.monotonic() - req_start) * 1000,
                )

        try:
            if disconnect_event is not None and disconnect_event.is_set():
                _record_once(False)
                raise ClientDisconnect()

            early_error: OCRError | None = None
            with self._state_lock:
                if not self._model_loaded or self._executor is None:
                    early_error = OCRError(
                        code=2002,
                        message="OCR model is not available",
                        status_code=503,
                    )
                elif self._active_requests == 0 and self._pending_requests == 0:
                    self._active_requests = 1
                    has_permit = True
                elif self._pending_requests >= self._max_pending_requests:
                    early_error = OCRError(
                        code=2001,
                        message="Service is busy, pending queue is full",
                        status_code=503,
                    )
                else:
                    self._pending_requests += 1
                    waiter = _Waiter(loop=loop, event=asyncio.Event())
                    self._waiters.append(waiter)

            if early_error is not None:
                _record_once(False)
                raise early_error

            if waiter is not None:
                remaining = self._request_timeout - (time.monotonic() - req_start)
                done: set[asyncio.Task[Any]] = set()
                if remaining > 0 and not (
                    disconnect_event is not None and disconnect_event.is_set()
                ):
                    wait_tasks: list[asyncio.Task[Any]] = [asyncio.create_task(waiter.event.wait())]
                    if disconnect_event is not None:
                        wait_tasks.append(asyncio.create_task(disconnect_event.wait()))
                    try:
                        done, _ = await asyncio.wait(
                            wait_tasks,
                            timeout=remaining,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    except BaseException:
                        self._cancel_waiter(waiter)
                        _record_once(False)
                        raise
                    finally:
                        for aux_task in wait_tasks:
                            if not aux_task.done():
                                aux_task.cancel()
                        await asyncio.gather(*wait_tasks, return_exceptions=True)

                if disconnect_event is not None and disconnect_event.is_set():
                    self._cancel_waiter(waiter)
                    _record_once(False)
                    raise ClientDisconnect()
                if not done:
                    self._cancel_waiter(waiter)
                    _record_once(False)
                    raise OCRError(code=2003, message="Request timed out", status_code=503)
                if not waiter.granted:
                    self._cancel_waiter(waiter)
                    _record_once(False)
                    raise OCRError(
                        code=2002,
                        message="OCR model is not available",
                        status_code=503,
                    )
                has_permit = True

            if disconnect_event is not None and disconnect_event.is_set():
                self._release_active()
                has_permit = False
                _record_once(False)
                raise ClientDisconnect()

            remaining = self._request_timeout - (time.monotonic() - req_start)
            if remaining <= 0:
                self._release_active()
                has_permit = False
                _record_once(False)
                raise OCRError(code=2003, message="Request timed out", status_code=503)

            with self._state_lock:
                model_loaded = self._model_loaded
                executor = self._executor
            if not model_loaded or executor is None:
                self._release_active()
                has_permit = False
                _record_once(False)
                raise OCRError(
                    code=2002,
                    message="OCR model is not available",
                    status_code=503,
                )

            try:
                concurrent_future = executor.submit(self._run_sync, data, allow_multiline)
            except BaseException:
                self._release_active()
                has_permit = False
                _record_once(False)
                raise
            worker_submitted = True
            has_permit = False
            future = asyncio.wrap_future(concurrent_future, loop=loop)

            exec_waitables: list[asyncio.Future[Any]] = [future]
            disc_exec_task: asyncio.Task[Any] | None = None
            if disconnect_event is not None:
                disc_exec_task = asyncio.create_task(disconnect_event.wait())
                exec_waitables.append(disc_exec_task)
            try:
                await asyncio.wait(
                    exec_waitables,
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            except BaseException:
                future.add_done_callback(_consume_future_exception)
                _record_once(False)
                raise
            finally:
                if disc_exec_task is not None and not disc_exec_task.done():
                    disc_exec_task.cancel()
                    await asyncio.gather(disc_exec_task, return_exceptions=True)

            if future.done():
                result = future.result()
                _record_once(True)
                return result

            future.add_done_callback(_consume_future_exception)
            _record_once(False)
            if disconnect_event is not None and disconnect_event.is_set():
                raise ClientDisconnect()
            raise OCRError(code=2003, message="Request timed out", status_code=503)
        finally:
            if has_permit and not worker_submitted:
                self._release_active()
                has_permit = False
            if not recorded:
                _record_once(False)

    def _cancel_waiter(self, waiter: _Waiter) -> None:
        with self._state_lock:
            if waiter.cancelled:
                return
            waiter.cancelled = True
            if waiter.granted:
                waiter.granted = False
                self._release_active_locked()
            else:
                try:
                    self._waiters.remove(waiter)
                    self._pending_requests = max(0, self._pending_requests - 1)
                except ValueError:
                    pass
