"""OCR 引擎封装与并发控制测试。"""

import asyncio
import threading
import time
from typing import Any, Literal
from unittest.mock import patch

import pytest
from starlette.requests import ClientDisconnect

from app.engine import OCREngine, OCRError, OCRResult
from tests.conftest import make_image_bytes


class FakeBackend:
    """用于测试排队、超时、断开、行聚类和异常路径的普通替身。"""

    def __init__(self, result: Any = None, *, error: Exception | None = None) -> None:
        self._result = result
        self._error = error

    def __call__(self, image: Any) -> tuple[Any, Any]:
        if self._error is not None:
            raise self._error
        return self._result, None


def _box(x1: float, y1: float, x2: float, y2: float) -> list[list[float]]:
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


def test_model_not_loaded_returns_2002() -> None:
    engine = OCREngine(ocr_backend=FakeBackend())
    data = make_image_bytes(size=(80, 40))

    with pytest.raises(OCRError) as exc_info:
        asyncio.run(engine.recognize(data))
    assert exc_info.value.code == 2002
    assert exc_info.value.status_code == 503

    stats = engine.stats()
    assert stats["model_loaded"] is False
    assert stats["total_requests"] == 1
    assert stats["failed_requests"] == 1
    assert stats["success_requests"] == 0


def test_same_line_boxes_joined_left_to_right() -> None:
    # 两个水平相邻、垂直重叠的框，乱序返回，应按左到右合并为单行。
    rows = [
        [_box(120, 12, 200, 48), "World", 0.90],
        [_box(10, 10, 100, 46), "Hello ", 0.95],
    ]
    engine = OCREngine(ocr_backend=FakeBackend(result=rows))
    engine.load()
    try:
        res = asyncio.run(engine.recognize(make_image_bytes(size=(240, 60))))
    finally:
        engine.close()

    assert isinstance(res, OCRResult)
    assert res.text == "Hello World"
    assert len(res.lines) == 2
    assert 0.9 <= res.confidence <= 0.96


def test_multiline_returns_1006_unless_allowed() -> None:
    rows = [
        [_box(10, 10, 100, 40), "Line1", 0.9],
        [_box(10, 60, 100, 90), "Line2", 0.85],
    ]
    engine = OCREngine(ocr_backend=FakeBackend(result=rows))
    engine.load()
    try:
        data = make_image_bytes(size=(200, 120))
        with pytest.raises(OCRError) as exc_info:
            asyncio.run(engine.recognize(data))
        assert exc_info.value.code == 1006
        assert exc_info.value.status_code == 422

        legacy = asyncio.run(engine.recognize(data, allow_multiline=True))
        assert legacy.text == "Line1\nLine2"
        assert len(legacy.lines) == 2
    finally:
        engine.close()


def test_empty_detection_counts_as_success() -> None:
    engine = OCREngine(ocr_backend=FakeBackend(result=None))
    engine.load()
    try:
        res = asyncio.run(engine.recognize(make_image_bytes(size=(80, 40))))
        stats = engine.stats()
    finally:
        engine.close()

    assert res.text == ""
    assert res.confidence == 0.0
    assert res.lines == []
    assert stats["total_requests"] == 1
    assert stats["success_requests"] == 1
    assert stats["failed_requests"] == 0


def test_backend_exception_maps_to_3001() -> None:
    engine = OCREngine(ocr_backend=FakeBackend(error=RuntimeError("boom")))
    engine.load()
    try:
        with pytest.raises(OCRError) as exc_info:
            asyncio.run(engine.recognize(make_image_bytes(size=(80, 40))))
        stats = engine.stats()
    finally:
        engine.close()

    assert exc_info.value.code == 3001
    assert exc_info.value.status_code == 500
    assert stats["failed_requests"] == 1


def test_queue_full_returns_2001() -> None:
    entered = threading.Event()
    release = threading.Event()

    def slow_backend(image: Any) -> tuple[Any, Any]:
        entered.set()
        release.wait(timeout=2.0)
        return [[_box(0, 0, 50, 20), "OK", 0.99]], None

    engine = OCREngine(
        ocr_backend=slow_backend,
        max_pending_requests=1,
        request_timeout=2.0,
    )
    engine.load()
    data = make_image_bytes(size=(80, 40))

    async def scenario() -> None:
        t1 = asyncio.create_task(engine.recognize(data))
        await asyncio.to_thread(entered.wait, 1.0)
        t2 = asyncio.create_task(engine.recognize(data))
        await asyncio.sleep(0.05)

        with pytest.raises(OCRError) as exc_info:
            await engine.recognize(data)
        assert exc_info.value.code == 2001
        assert exc_info.value.status_code == 503

        release.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1.text == "OK"
        assert r2.text == "OK"

    try:
        asyncio.run(scenario())
        stats = engine.stats()
    finally:
        release.set()
        engine.close()

    assert stats["active_requests"] == 0
    assert stats["pending_requests"] == 0
    assert stats["total_requests"] == 3
    assert stats["success_requests"] == 2
    assert stats["failed_requests"] == 1


def test_queue_timeout_returns_2003_and_frees_pending_slot() -> None:
    entered = threading.Event()
    release = threading.Event()

    def slow_backend(image: Any) -> tuple[Any, Any]:
        entered.set()
        release.wait(timeout=2.0)
        return [[_box(0, 0, 50, 20), "OK", 0.99]], None

    engine = OCREngine(
        ocr_backend=slow_backend,
        max_pending_requests=1,
        request_timeout=0.15,
    )
    engine.load()
    data = make_image_bytes(size=(80, 40))

    async def scenario() -> None:
        t1 = asyncio.create_task(engine.recognize(data))
        await asyncio.to_thread(entered.wait, 1.0)

        with pytest.raises(OCRError) as exc_info:
            await engine.recognize(data)
        assert exc_info.value.code == 2003
        assert exc_info.value.status_code == 503

        assert engine.stats()["pending_requests"] == 0

        release.set()
        with pytest.raises(OCRError) as t1_exc:
            await t1
        assert t1_exc.value.code == 2003

    try:
        asyncio.run(scenario())
        stats = engine.stats()
    finally:
        release.set()
        engine.close()

    assert stats["active_requests"] == 0
    assert stats["pending_requests"] == 0
    assert stats["total_requests"] == 2
    assert stats["failed_requests"] == 2
    assert stats["success_requests"] == 0


def test_execution_timeout_and_disconnect_keep_permit_until_worker_finishes() -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0

    def controlled_backend(image: Any) -> tuple[Any, Any]:
        nonlocal in_flight, max_in_flight
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        started.set()
        try:
            release.wait(timeout=2.0)
            return [[_box(0, 0, 50, 20), "Done", 0.99]], None
        finally:
            with lock:
                in_flight -= 1
            finished.set()

    engine = OCREngine(
        ocr_backend=controlled_backend,
        max_pending_requests=1,
        request_timeout=0.1,
    )
    engine.load()
    data = make_image_bytes(size=(80, 40))

    async def scenario() -> None:
        # 1) 执行中超时：调用方收到 2003，但工作线程仍持有许可
        with pytest.raises(OCRError) as exc_info:
            await engine.recognize(data)
        assert exc_info.value.code == 2003
        assert started.is_set()
        assert not finished.is_set()
        assert engine.stats()["active_requests"] == 1

        # 2) 在旧线程未结束时，新请求不能并发进入后端
        with pytest.raises(OCRError) as exc_info2:
            await engine.recognize(data)
        assert exc_info2.value.code == 2003
        assert max_in_flight == 1

        # 释放旧线程并等待其完全退出
        release.set()
        await asyncio.to_thread(finished.wait, 1.0)
        await asyncio.sleep(0.05)

        assert engine.stats()["active_requests"] == 0
        # 旧线程结束不能重复计数
        stats_after_release = engine.stats()
        assert stats_after_release["total_requests"] == 2
        assert stats_after_release["failed_requests"] == 2
        assert stats_after_release["success_requests"] == 0

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        engine.close()


def test_client_disconnect_keeps_permit_and_does_not_double_count() -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow_backend(image: Any) -> tuple[Any, Any]:
        started.set()
        try:
            release.wait(timeout=2.0)
            return [[_box(0, 0, 50, 20), "Done", 0.99]], None
        finally:
            finished.set()

    engine = OCREngine(
        ocr_backend=slow_backend,
        max_pending_requests=1,
        request_timeout=2.0,
    )
    engine.load()
    data = make_image_bytes(size=(80, 40))

    async def scenario() -> None:
        task = asyncio.create_task(engine.recognize(data))
        await asyncio.to_thread(started.wait, 1.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert engine.stats()["active_requests"] == 1
        release.set()
        await asyncio.to_thread(finished.wait, 1.0)
        await asyncio.sleep(0.05)

        stats = engine.stats()
        assert stats["active_requests"] == 0
        assert stats["total_requests"] == 1
        assert stats["failed_requests"] == 1
        assert stats["success_requests"] == 0

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        engine.close()


def test_real_engine_integration_and_version_info() -> None:
    engine = OCREngine()
    t0 = time.monotonic()
    engine.load()
    try:
        assert engine.stats()["model_loaded"] is True
        info = engine.version_info()
        assert info["engine"] == "rapidocr-onnxruntime"
        assert info["engine_version"]
        assert info["model_version"]
        assert info["runtime"] == "onnxruntime"
        assert info["runtime_version"]

        img = make_image_bytes(fmt="PNG", text="Ab12", size=(300, 100))
        res = asyncio.run(engine.recognize(img, start_time=t0))
        assert res.text.strip().replace(" ", "") == "Ab12"
        assert 0.0 <= res.confidence <= 1.0
    finally:
        engine.close()
    assert engine.stats()["model_loaded"] is False


@pytest.mark.parametrize("size", [(4096, 1), (4096, 32), (1, 4096), (32, 4096)])
def test_extreme_aspect_ratio_does_not_crash_bug_001(size: tuple[int, int]) -> None:
    engine = OCREngine()
    engine.load()
    try:
        res = asyncio.run(engine.recognize(make_image_bytes(fmt="PNG", size=size)))
        assert res.text == ""
        assert res.confidence == 0.0
    finally:
        engine.close()


def test_timeout_future_exception_is_retrieved_f02() -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def failing_slow_backend(image: Any) -> tuple[Any, Any]:
        started.set()
        try:
            release.wait(timeout=2.0)
            raise RuntimeError("late worker failure")
        finally:
            finished.set()

    engine = OCREngine(
        ocr_backend=failing_slow_backend,
        max_pending_requests=1,
        request_timeout=0.05,
    )
    engine.load()
    data = make_image_bytes(size=(80, 40))

    async def scenario() -> None:
        with pytest.raises(OCRError) as exc_info:
            await engine.recognize(data)
        assert exc_info.value.code == 2003
        assert started.is_set()

        release.set()
        await asyncio.to_thread(finished.wait, 1.0)
        await asyncio.sleep(0.05)

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        engine.close()


def test_fast_fail_records_elapsed_ms_f03() -> None:
    engine = OCREngine(ocr_backend=FakeBackend())
    data = make_image_bytes(size=(80, 40))
    early_start = time.monotonic() - 0.05

    with pytest.raises(OCRError) as exc_info:
        asyncio.run(engine.recognize(data, start_time=early_start))
    assert exc_info.value.code == 2002

    stats = engine.stats()
    assert stats["total_requests"] == 1
    assert stats["failed_requests"] == 1
    assert stats["avg_elapsed_ms"] >= 40.0


def test_close_wakes_pending_waiters_immediately_f08() -> None:
    started = threading.Event()
    release = threading.Event()

    def slow_backend(image: Any) -> tuple[Any, Any]:
        started.set()
        release.wait(timeout=5.0)
        return [[_box(0, 0, 50, 20), "OK", 0.99]], None

    engine = OCREngine(
        ocr_backend=slow_backend,
        max_pending_requests=1,
        request_timeout=5.0,
    )
    engine.load()
    data = make_image_bytes(size=(80, 40))

    async def scenario() -> None:
        t1 = asyncio.create_task(engine.recognize(data))
        await asyncio.to_thread(started.wait, 1.0)
        t2 = asyncio.create_task(engine.recognize(data))
        await asyncio.sleep(0.05)

        t_close = time.monotonic()
        engine.close()
        with pytest.raises(OCRError) as exc_info:
            await asyncio.wait_for(t2, timeout=1.0)
        assert exc_info.value.code == 2002
        assert time.monotonic() - t_close < 1.0

        release.set()
        await t1

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        engine.close()


def test_check_ready_and_capacity_does_not_count() -> None:
    unloaded = OCREngine(ocr_backend=FakeBackend())
    with pytest.raises(OCRError) as exc_unloaded:
        unloaded.check_ready_and_capacity()
    assert exc_unloaded.value.code == 2002
    assert exc_unloaded.value.status_code == 503
    assert unloaded.stats()["total_requests"] == 0

    started = threading.Event()
    release = threading.Event()

    def slow_backend(image: Any) -> tuple[Any, Any]:
        started.set()
        release.wait(timeout=2.0)
        return [[_box(0, 0, 50, 20), "OK", 0.99]], None

    engine = OCREngine(
        ocr_backend=slow_backend,
        max_pending_requests=0,
        request_timeout=2.0,
    )
    engine.load()
    try:
        # 空闲且 max_pending_requests=0 时仍允许进入执行位
        engine.check_ready_and_capacity()

        async def scenario() -> None:
            task = asyncio.create_task(engine.recognize(make_image_bytes(size=(80, 40))))
            await asyncio.to_thread(started.wait, 1.0)
            with pytest.raises(OCRError) as exc_full:
                engine.check_ready_and_capacity()
            assert exc_full.value.code == 2001
            assert exc_full.value.status_code == 503
            # 轻量检查不计数
            assert engine.stats()["total_requests"] == 0
            release.set()
            await task

        asyncio.run(scenario())
    finally:
        release.set()
        engine.close()


def test_record_request_updates_stats() -> None:
    engine = OCREngine(ocr_backend=FakeBackend())
    engine.record_request(success=False, elapsed_ms=25.0)
    engine.record_request(success=True, elapsed_ms=15.0)
    stats = engine.stats()
    assert stats["total_requests"] == 2
    assert stats["success_requests"] == 1
    assert stats["failed_requests"] == 1
    assert stats["avg_elapsed_ms"] == pytest.approx(20.0)


def test_executor_submit_failure_releases_permit_counts_failure_and_unblocks_waiters() -> None:
    """FIX-005: executor.submit 抛异常时立即释放执行许可、记录 1 次失败，且不阻塞后续排队请求。"""
    entered = threading.Event()
    release = threading.Event()

    def controlled_backend(image: Any) -> tuple[Any, Any]:
        entered.set()
        release.wait(timeout=2.0)
        return [[_box(0, 0, 50, 20), "OK", 0.99]], None

    engine = OCREngine(
        ocr_backend=controlled_backend,
        max_pending_requests=4,
        request_timeout=2.0,
    )
    engine.load()
    data = make_image_bytes(size=(80, 40))

    try:
        assert engine._executor is not None
        orig_submit = engine._executor.submit

        # 1) 连续两次直接获取许可后 executor.submit 失败：无许可泄漏、每次准确计 1 次失败
        with patch.object(engine._executor, "submit", side_effect=RuntimeError("boom")):
            for _ in range(2):
                with pytest.raises(RuntimeError, match="boom"):
                    asyncio.run(engine.recognize(data))

        stats_after_fail = engine.stats()
        assert stats_after_fail["active_requests"] == 0
        assert stats_after_fail["pending_requests"] == 0
        assert stats_after_fail["total_requests"] == 2
        assert stats_after_fail["failed_requests"] == 2
        assert stats_after_fail["success_requests"] == 0

        # 2) 恢复后存在排队请求，中间获授许可的请求 submit 抛错时必须把许可移交给后续等待者
        release.clear()
        entered.clear()

        async def queued_handoff_scenario() -> None:
            assert engine._executor is not None
            t1 = asyncio.create_task(engine.recognize(data))
            await asyncio.to_thread(entered.wait, 1.0)

            t2 = asyncio.create_task(engine.recognize(data))
            await asyncio.sleep(0.02)
            t3 = asyncio.create_task(engine.recognize(data))
            await asyncio.sleep(0.02)
            assert engine.stats()["pending_requests"] == 2

            call_count = 0

            def fail_once_submit(*args: Any, **kwargs: Any) -> Any:
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    raise RuntimeError("queued-submit-boom")
                return orig_submit(*args, **kwargs)

            with patch.object(engine._executor, "submit", side_effect=fail_once_submit):
                release.set()
                r1 = await t1
                assert r1.text == "OK"
                with pytest.raises(RuntimeError, match="queued-submit-boom"):
                    await t2
                r3 = await asyncio.wait_for(t3, timeout=1.0)
                assert r3.text == "OK"

        asyncio.run(queued_handoff_scenario())
        final_stats = engine.stats()
        assert final_stats["active_requests"] == 0
        assert final_stats["pending_requests"] == 0
        assert final_stats["total_requests"] == 5
        assert final_stats["success_requests"] == 2
        assert final_stats["failed_requests"] == 3
    finally:
        release.set()
        engine.close()


def test_disconnect_event_all_stages_and_no_leaked_tasks() -> None:
    """FIX-001: 覆盖入队前、排队中、获授许可临界竞态及推理执行中四个阶段的断开处理与零遗留任务。"""
    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    executed_widths: list[int] = []
    first_started = threading.Event()
    first_release = threading.Event()
    exec_started = threading.Event()
    exec_release = threading.Event()
    exec_finished = threading.Event()
    phase = "queue"

    def tracked_backend(image: Any) -> tuple[Any, Any]:
        nonlocal in_flight, max_in_flight
        width = int(image.shape[1])
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            executed_widths.append(width)
        try:
            if phase == "queue" and width == 101:
                first_started.set()
                first_release.wait(timeout=2.0)
            elif phase == "race" and width == 201:
                first_started.set()
                first_release.wait(timeout=2.0)
            elif phase == "executing" and width == 301:
                exec_started.set()
                exec_release.wait(timeout=2.0)
            return [[_box(0, 0, 40, 20), f"W{width}", 0.99]], None
        finally:
            with lock:
                in_flight -= 1
            if phase == "executing" and width == 301:
                exec_finished.set()

    engine = OCREngine(
        ocr_backend=tracked_backend,
        max_pending_requests=5,
        request_timeout=2.0,
    )
    engine.load()

    img_pre = make_image_bytes(size=(90, 40))
    img_101 = make_image_bytes(size=(101, 40))
    img_102 = make_image_bytes(size=(102, 40))
    img_103 = make_image_bytes(size=(103, 40))
    img_104 = make_image_bytes(size=(104, 40))
    img_201 = make_image_bytes(size=(201, 40))
    img_202 = make_image_bytes(size=(202, 40))
    img_203 = make_image_bytes(size=(203, 40))
    img_301 = make_image_bytes(size=(301, 40))
    img_302 = make_image_bytes(size=(302, 40))

    async def scenario() -> None:
        nonlocal phase
        # 阶段 A：入队前已断开 -> 不入队、不推理、计 1 次失败
        pre_disc = asyncio.Event()
        pre_disc.set()
        with pytest.raises(ClientDisconnect):
            await engine.recognize(img_pre, disconnect_event=pre_disc)
        assert executed_widths == []
        assert engine.stats()["total_requests"] == 1
        assert engine.stats()["failed_requests"] == 1

        # 阶段 B：排队中断开 -> pending_requests 立即减 1、不执行推理、其余请求严格 FIFO 完成
        phase = "queue"
        t1 = asyncio.create_task(engine.recognize(img_101, disconnect_event=asyncio.Event()))
        await asyncio.to_thread(first_started.wait, 1.0)

        d2, d3, d4 = asyncio.Event(), asyncio.Event(), asyncio.Event()
        t2 = asyncio.create_task(engine.recognize(img_102, disconnect_event=d2))
        await asyncio.sleep(0.01)
        t3 = asyncio.create_task(engine.recognize(img_103, disconnect_event=d3))
        await asyncio.sleep(0.01)
        t4 = asyncio.create_task(engine.recognize(img_104, disconnect_event=d4))
        await asyncio.sleep(0.02)
        assert engine.stats()["pending_requests"] == 3

        d3.set()
        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(t3, timeout=0.5)
        assert engine.stats()["pending_requests"] == 2

        first_release.set()
        r1, r2, r4 = await asyncio.gather(t1, t2, t4)
        assert (r1.text, r2.text, r4.text) == ("W101", "W102", "W104")
        assert executed_widths == [101, 102, 104]

        # 阶段 C：获授许可与 disconnect_event 同时触发的临界竞态 -> 许可移交下一等待者且不泄漏
        phase = "race"
        first_started.clear()
        first_release.clear()
        rt1 = asyncio.create_task(engine.recognize(img_201, disconnect_event=asyncio.Event()))
        await asyncio.to_thread(first_started.wait, 1.0)

        rd2, rd3 = asyncio.Event(), asyncio.Event()
        rt2 = asyncio.create_task(engine.recognize(img_202, disconnect_event=rd2))
        await asyncio.sleep(0.01)
        rt3 = asyncio.create_task(engine.recognize(img_203, disconnect_event=rd3))
        await asyncio.sleep(0.02)

        # 阻塞当前事件循环线程片刻，确保工作线程已完成 _release_active（waiter.granted=True 已置位）且同一循环 tick 内 rd2 同时触发
        first_release.set()
        time.sleep(0.03)
        rd2.set()

        assert (await rt1).text == "W201"
        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(rt2, timeout=0.5)
        assert (await asyncio.wait_for(rt3, timeout=1.0)).text == "W203"
        assert 202 not in executed_widths

        # 阶段 D：推理执行中断开 -> 调用方立即退出并计 1 次失败，但工作线程结束前一直持有唯一许可
        phase = "executing"
        ed1 = asyncio.Event()
        et1 = asyncio.create_task(engine.recognize(img_301, disconnect_event=ed1))
        await asyncio.to_thread(exec_started.wait, 1.0)

        ed1.set()
        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(et1, timeout=0.5)
        assert engine.stats()["active_requests"] == 1
        assert not exec_finished.is_set()

        et2 = asyncio.create_task(engine.recognize(img_302, disconnect_event=asyncio.Event()))
        await asyncio.sleep(0.03)
        assert engine.stats()["pending_requests"] == 1
        assert max_in_flight == 1

        exec_release.set()
        await asyncio.to_thread(exec_finished.wait, 1.0)
        assert (await asyncio.wait_for(et2, timeout=1.0)).text == "W302"
        assert max_in_flight == 1

        # 检查当前事件循环中无任何遗留辅助 Task
        leftover = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert leftover == []

    try:
        asyncio.run(scenario())
        stats = engine.stats()
    finally:
        first_release.set()
        exec_release.set()
        engine.close()

    assert stats["active_requests"] == 0
    assert stats["pending_requests"] == 0
    assert stats["total_requests"] == 10
    assert stats["success_requests"] == 6
    assert stats["failed_requests"] == 4


def test_pre_submit_expired_budget_and_queued_task_cancel_release_permit() -> None:
    """获取许可后但提交线程前预算已耗尽，或排队任务被取消时，必须正确归还许可/等待位并计数一次。"""
    started = threading.Event()
    release = threading.Event()

    def slow_backend(_img: Any) -> tuple[Any, Any]:
        started.set()
        release.wait(timeout=2.0)
        return [], None

    engine = OCREngine(ocr_backend=slow_backend, max_pending_requests=4, request_timeout=0.5)
    engine.load()
    img = make_image_bytes(size=(60, 40))

    async def scenario() -> None:
        # 1) 快路径刚拿到许可时预算已耗尽 -> 立即归还 active_requests 并抛 2003
        expired_start = time.monotonic() - 1.0
        with pytest.raises(OCRError) as exc_info:
            await engine.recognize(img, start_time=expired_start)
        assert exc_info.value.code == 2003
        assert engine.stats()["active_requests"] == 0

        # 2) 排队等待期间协程被取消 -> 立即移出队列并计 1 次失败
        t1 = asyncio.create_task(engine.recognize(img))
        await asyncio.to_thread(started.wait, 1.0)

        t2 = asyncio.create_task(engine.recognize(img, disconnect_event=asyncio.Event()))
        await asyncio.sleep(0.02)
        assert engine.stats()["pending_requests"] == 1

        t2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t2
        assert engine.stats()["pending_requests"] == 0

        release.set()
        await t1

    try:
        asyncio.run(scenario())
        stats = engine.stats()
    finally:
        release.set()
        engine.close()

    assert stats["active_requests"] == 0
    assert stats["pending_requests"] == 0
    assert stats["total_requests"] == 3
    assert stats["success_requests"] == 1
    assert stats["failed_requests"] == 2


def test_cancellation_during_waiter_cleanup_returns_granted_permit() -> None:
    """许可已移交，清理断连监听时被取消，后续请求仍能执行。"""
    release = threading.Event()
    started = threading.Event()
    watching = asyncio.Event()

    def backend(_img: Any) -> tuple[Any, None]:
        started.set()
        release.wait(2)
        return [], None

    engine = OCREngine(ocr_backend=backend, request_timeout=1)
    image = make_image_bytes(size=(80, 40))

    async def scenario() -> None:
        class CancelOnCleanup(asyncio.Event):
            async def wait(self) -> Literal[True]:
                watching.set()
                try:
                    return await super().wait()
                finally:
                    queued.cancel()

        first = asyncio.create_task(engine.recognize(image))
        assert await asyncio.to_thread(started.wait, 1)
        queued = asyncio.create_task(engine.recognize(image, disconnect_event=CancelOnCleanup()))
        await asyncio.wait_for(watching.wait(), 1)
        release.set()
        await first
        with pytest.raises(asyncio.CancelledError):
            await queued
        assert engine.stats()["active_requests"] == 0
        assert engine.stats()["pending_requests"] == 0
        await engine.recognize(image)
        assert engine.stats()["success_requests"] == 2
        assert engine.stats()["failed_requests"] == 1

    engine.load()
    try:
        asyncio.run(scenario())
    finally:
        release.set()
        engine.close()
