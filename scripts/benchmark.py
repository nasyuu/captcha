"""Repeatable HTTP benchmark script for Captcha OCR Service using httpx2.

Records client round-trip time (RTT) separately from server-reported elapsed_ms.
No simulated pass numbers are emitted; all statistics come from live responses.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
import os
import platform
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import httpx2
    from PIL import Image, ImageDraw, ImageFont
except ModuleNotFoundError as exc:
    missing_name = exc.name or ""
    if missing_name in ("httpx2", "PIL") or missing_name.startswith("PIL."):
        print(
            f"缺少压测依赖 {missing_name} (Missing benchmark dependency '{missing_name}').\n"
            "生产发布包默认使用 --no-dev 且不含压测依赖，请在独立压测环境按锁文件同步 benchmark 依赖组：\n"
            "  UV_PROJECT_ENVIRONMENT=.venv-bench uv sync --locked --only-group benchmark\n"
            "  .venv-bench/bin/python scripts/benchmark.py --url http://<host>:8000 --mode normal --rate 5 --duration 30\n"
            "或在独立压测机上执行：\n"
            "  uv sync --locked --only-group benchmark\n"
            "  .venv/bin/python scripts/benchmark.py --url http://<host>:8000 --mode normal --rate 5 --duration 30",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    raise

DEFAULT_URL = os.environ.get("BENCH_URL", "http://127.0.0.1:8000")
DEFAULT_OCR_PATH = "/api/v1/ocr"
DEFAULT_HEALTH_PATH = "/health"
DEFAULT_VERSION_PATH = "/version"


@dataclass
class RequestSample:
    client_rtt_ms: float
    server_elapsed_ms: float | None = None
    http_status: int | None = None
    business_code: int | None = None
    error: str | None = None


@dataclass
class PhaseResult:
    mode: str
    target_rate_qps: float | None
    duration_seconds: float
    sent_requests: int
    completed_requests: int
    http_200_count: int
    business_ok_count: int
    rejected_2001_count: int
    timeout_2003_count: int
    other_business_error_count: int
    transport_or_http_error_count: int
    client_rtt_ms: dict[str, float | None]
    server_elapsed_ms: dict[str, float | None]
    actual_send_rate_qps: float
    completed_throughput_qps: float
    health_samples: list[dict[str, Any]] = field(default_factory=list)


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    sorted_vals = sorted(values)
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 3)
    rank = (len(sorted_vals) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(sorted_vals[low], 3)
    weight = rank - low
    interpolated = sorted_vals[low] * (1.0 - weight) + sorted_vals[high] * weight
    return round(interpolated, 3)


def summarize_ms(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"count": 0.0, "avg": None, "p50": None, "p95": None, "p99": None, "max": None}
    return {
        "count": float(len(values)),
        "avg": round(sum(values) / len(values), 3),
        "p50": percentile(values, 50.0),
        "p95": percentile(values, 95.0),
        "p99": percentile(values, 99.0),
        "max": round(max(values), 3),
    }


def synthesize_sample_image(text: str = "AbCd1234", width: int = 200, height: int = 60) -> bytes:
    """Create a plain single-line alphanumeric PNG in memory."""
    image = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=28)
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    x = max(4, (width - text_w) // 2)
    y = max(4, (height - text_h) // 2 - bbox[1])
    draw.text((x, y), text, fill=(0, 0, 0), font=font)

    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def load_image_payload(image_path: str | None) -> tuple[bytes, dict[str, Any]]:
    if image_path is not None:
        path = Path(image_path)
        payload = path.read_bytes()
        with Image.open(io.BytesIO(payload)) as img:
            meta: dict[str, Any] = {
                "source": str(path),
                "format": img.format,
                "width": img.width,
                "height": img.height,
                "bytes": len(payload),
            }
        return payload, meta

    payload = synthesize_sample_image()
    return payload, {
        "source": "synthesized:AbCd1234",
        "format": "PNG",
        "width": 200,
        "height": 60,
        "bytes": len(payload),
    }


async def send_ocr_request(
    client: httpx2.AsyncClient,
    url: str,
    payload: bytes,
) -> RequestSample:
    started = time.perf_counter()
    try:
        resp = await client.post(
            url,
            content=payload,
            headers={"Content-Type": "application/octet-stream"},
        )
        rtt_ms = (time.perf_counter() - started) * 1000.0
        body: dict[str, Any] = {}
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                body = parsed
        except Exception:
            body = {}

        code_val = body.get("code")
        business_code = int(code_val) if isinstance(code_val, int) else None
        data = body.get("data")
        server_elapsed: float | None = None
        if isinstance(data, dict) and isinstance(data.get("elapsed_ms"), (int, float)):
            server_elapsed = float(data["elapsed_ms"])

        return RequestSample(
            client_rtt_ms=rtt_ms,
            server_elapsed_ms=server_elapsed,
            http_status=resp.status_code,
            business_code=business_code,
        )
    except Exception as exc:
        rtt_ms = (time.perf_counter() - started) * 1000.0
        return RequestSample(client_rtt_ms=rtt_ms, error=type(exc).__name__)


def build_phase_result(
    mode: str,
    target_rate_qps: float | None,
    duration_seconds: float,
    samples: list[RequestSample],
    health_samples: list[dict[str, Any]] | None = None,
) -> PhaseResult:
    http_200 = sum(1 for s in samples if s.http_status == 200)
    business_ok = sum(1 for s in samples if s.http_status == 200 and s.business_code == 0)
    rejected_2001 = sum(1 for s in samples if s.business_code == 2001)
    timeout_2003 = sum(1 for s in samples if s.business_code == 2003)
    other_biz_err = sum(
        1 for s in samples if s.business_code is not None and s.business_code not in (0, 2001, 2003)
    )
    transport_or_http_err = sum(
        1
        for s in samples
        if s.error is not None or (s.http_status != 200 and s.business_code is None)
    )

    rtt_values = [s.client_rtt_ms for s in samples]
    server_values = [s.server_elapsed_ms for s in samples if s.server_elapsed_ms is not None]
    denom = max(duration_seconds, 1e-6)
    completed = len(samples)

    return PhaseResult(
        mode=mode,
        target_rate_qps=target_rate_qps,
        duration_seconds=round(duration_seconds, 3),
        sent_requests=completed,
        completed_requests=completed,
        http_200_count=http_200,
        business_ok_count=business_ok,
        rejected_2001_count=rejected_2001,
        timeout_2003_count=timeout_2003,
        other_business_error_count=other_biz_err,
        transport_or_http_error_count=transport_or_http_err,
        client_rtt_ms=summarize_ms(rtt_values),
        server_elapsed_ms=summarize_ms(server_values),
        actual_send_rate_qps=round(completed / denom, 3),
        completed_throughput_qps=round(business_ok / denom, 3),
        health_samples=health_samples or [],
    )


async def run_warmup(
    client: httpx2.AsyncClient,
    ocr_url: str,
    payload: bytes,
    warmup_requests: int,
) -> PhaseResult:
    samples: list[RequestSample] = []
    started = time.perf_counter()
    for _ in range(warmup_requests):
        samples.append(await send_ocr_request(client, ocr_url, payload))
    elapsed = time.perf_counter() - started
    return build_phase_result("warmup", None, elapsed, samples)


async def run_paced_load(
    client: httpx2.AsyncClient,
    mode: str,
    ocr_url: str,
    payload: bytes,
    rate_qps: float,
    duration_seconds: float,
) -> PhaseResult:
    if rate_qps <= 0:
        raise ValueError("rate must be greater than 0")
    if duration_seconds <= 0:
        raise ValueError("duration must be greater than 0")

    interval = 1.0 / rate_qps
    total_to_send = max(1, int(round(rate_qps * duration_seconds)))
    tasks: list[asyncio.Task[RequestSample]] = []
    started = time.perf_counter()

    for idx in range(total_to_send):
        scheduled = started + idx * interval
        delay = scheduled - time.perf_counter()
        if delay > 0:
            await asyncio.sleep(delay)
        tasks.append(asyncio.create_task(send_ocr_request(client, ocr_url, payload)))

    samples = await asyncio.gather(*tasks)
    elapsed = time.perf_counter() - started
    return build_phase_result(mode, rate_qps, elapsed, list(samples))


async def run_idle(
    client: httpx2.AsyncClient,
    health_url: str,
    duration_seconds: float,
    poll_interval: float = 10.0,
) -> PhaseResult:
    health_samples: list[dict[str, Any]] = []
    started = time.perf_counter()
    deadline = started + duration_seconds
    step = min(max(poll_interval, 1.0), max(duration_seconds, 1.0))

    while True:
        now = time.perf_counter()
        sample: dict[str, Any] = {"offset_s": round(now - started, 2)}
        try:
            resp = await client.get(health_url)
            sample["http_status"] = resp.status_code
            parsed = resp.json()
            if isinstance(parsed, dict):
                sample["data"] = parsed.get("data")
        except Exception as exc:
            sample["error"] = type(exc).__name__
        health_samples.append(sample)

        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            break
        await asyncio.sleep(min(step, remaining))

    elapsed = time.perf_counter() - started
    return build_phase_result("idle", 0.0, elapsed, [], health_samples=health_samples)


async def fetch_json(client: httpx2.AsyncClient, url: str) -> dict[str, Any]:
    try:
        resp = await client.get(url)
        data = resp.json()
        if isinstance(data, dict):
            return {"http_status": resp.status_code, "body": data}
        return {"http_status": resp.status_code, "body": None}
    except Exception as exc:
        return {"error": type(exc).__name__}


def print_phase_summary(result: PhaseResult) -> None:
    print(f"\n=== 模式: {result.mode} ===")
    print(
        f"持续时长: {result.duration_seconds:.3f}s | 目标速率: {result.target_rate_qps} QPS | "
        f"实际发送: {result.actual_send_rate_qps} QPS | 成功吞吐: {result.completed_throughput_qps} QPS"
    )
    print(
        f"请求总数: {result.sent_requests} | HTTP 200: {result.http_200_count} | "
        f"业务成功(0): {result.business_ok_count} | 拒绝(2001): {result.rejected_2001_count} | "
        f"超时(2003): {result.timeout_2003_count} | 其他业务错: {result.other_business_error_count} | "
        f"传输/HTTP错: {result.transport_or_http_error_count}"
    )
    print(f"客户端 RTT (ms): {json.dumps(result.client_rtt_ms, ensure_ascii=False)}")
    print(f"服务端 elapsed_ms: {json.dumps(result.server_elapsed_ms, ensure_ascii=False)}")
    if result.health_samples:
        print(f"空闲探活样本数: {len(result.health_samples)}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Benchmark Captcha OCR Service using httpx2")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"Base URL (default: {DEFAULT_URL})")
    parser.add_argument(
        "--mode",
        choices=("warmup", "normal", "burst", "idle", "all"),
        default="normal",
        help="Benchmark mode (default: normal)",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Duration in seconds for single-mode runs (normal/burst/idle); not allowed with --mode all",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=None,
        help="Target request rate in QPS for single-mode runs (normal/burst); not allowed with --mode all",
    )
    parser.add_argument(
        "--warmup-requests",
        type=int,
        default=10,
        help="Number of serial warmup requests (default: 10)",
    )
    parser.add_argument(
        "--image",
        default=None,
        help="Optional local image path (defaults to synthesized alphanumeric PNG)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="HTTP client timeout in seconds (default: 10.0)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional JSON report output path",
    )
    return parser


async def run_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    base_url = args.url.rstrip("/")
    ocr_url = f"{base_url}{DEFAULT_OCR_PATH}"
    health_url = f"{base_url}{DEFAULT_HEALTH_PATH}"
    version_url = f"{base_url}{DEFAULT_VERSION_PATH}"

    payload, image_meta = load_image_payload(args.image)
    limits = httpx2.Limits(max_connections=200, max_keepalive_connections=100)
    timeout = httpx2.Timeout(args.timeout)

    results: list[PhaseResult] = []
    async with httpx2.AsyncClient(limits=limits, timeout=timeout) as client:
        version_info = await fetch_json(client, version_url)
        health_before = await fetch_json(client, health_url)

        if args.mode in ("warmup", "all"):
            results.append(await run_warmup(client, ocr_url, payload, args.warmup_requests))

        if args.mode in ("normal", "all"):
            rate = args.rate if args.rate is not None and args.mode == "normal" else 5.0
            duration = (
                args.duration if args.duration is not None and args.mode == "normal" else 1800.0
            )
            results.append(await run_paced_load(client, "normal", ocr_url, payload, rate, duration))

        if args.mode in ("burst", "all"):
            rate = args.rate if args.rate is not None and args.mode == "burst" else 10.0
            duration = args.duration if args.duration is not None and args.mode == "burst" else 60.0
            results.append(await run_paced_load(client, "burst", ocr_url, payload, rate, duration))

        if args.mode in ("idle", "all"):
            duration = (
                args.duration if args.duration is not None and args.mode == "idle" else 1800.0
            )
            results.append(await run_idle(client, health_url, duration))

        health_after = await fetch_json(client, health_url)

    for res in results:
        print_phase_summary(res)

    return {
        "timestamp": datetime.now(UTC).isoformat(),
        "base_url": base_url,
        "mode": args.mode,
        "environment": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "sample_image": image_meta,
        "service_version": version_info,
        "health_before": health_before,
        "health_after": health_after,
        "phases": [res.__dict__ for res in results],
    }


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.mode == "all" and (args.duration is not None or args.rate is not None):
        parser.error(
            "--duration and --rate only apply to single-mode runs (normal/burst/idle); "
            "run each mode separately to override defaults and avoid unexpected long runs"
        )
    report = asyncio.run(run_benchmark(args))

    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nJSON 报告已写入: {output_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
