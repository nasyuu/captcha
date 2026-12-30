# Captcha OCR Service · 独立测试与验收报告

- **当前阶段**：Phase 3 & Phase 4 集成验收（旧原型 `main.py` / `test_main.py` 已移除，已切换为 `app.main:app` 0.1.0）
- **责任角色**：C · 独立测试与缺陷复验
- **测试时间**：2026-12-30（本地时间）
- **结论**：通过（v1 API、并发控制、离线文档开关及历史缺陷复测共 52 项全部通过；`BUG-001` 与 `OBS-001` 均已复验关闭；浏览器人工验收、Linux 部署回滚与性能压测待后续阶段/目标环境验证）

## 1. 测试环境与执行结果

| 项目 | 实测环境 |
|---|---|
| 操作系统与架构 | Darwin 27.3.0 arm64（macOS ARM64） |
| Python | 3.12.16（`.venv/bin/python`） |
| uv | 0.14.0 (Homebrew 2026-12-17 aarch64-apple-darwin) |
| 测试方式 | 进程内 `fastapi.testclient.TestClient` 与 `httpx2.AsyncClient(ASGITransport)`（使用 `create_app` 注入可控引擎替身验证并发，保留真实模型集成测试） |
| 覆盖率说明 | 按共享目录规则未写入共享 `.coverage`；整体覆盖率由主 Agent 通过 `make check` 核验 |

### 执行命令与结果

| 命令 | 结果 |
|---|---|
| `.venv/bin/python -m pytest -p no:cacheprovider tests/acceptance` | `52 passed in 2.29s` |
| `.venv/bin/ruff format --check tests/acceptance` | `1 file already formatted` |
| `.venv/bin/ruff check tests/acceptance` | `All checks passed!` |

> 变更说明：已移除旧的 `tests/acceptance/test_prototype.py`，替换为 `tests/acceptance/test_api_v1.py`。未修改业务代码、共享 fixture、配置文件或开发者测试。

## 2. 缺陷复验结论

### BUG-001（P2）：极端宽高比合法尺寸图片触发 `ResizeImgError` — **已关闭**

- **复测方法**：向 `POST /api/v1/ocr` 发送 `4096×1`、`4096×32` 与 `4096×64` 纯白 PNG（`Content-Type: application/octet-stream`）。
- **修复机制**：`app/engine.py` 的 `_pad_extreme_aspect_ratio` 对极端宽高比图片在推理前补白边，避免 RapidOCR `reduce_max_side` 缩放后边长归零。
- **复测结果**：`4096×1`、`4096×32`、`4096×64` 均稳定返回 HTTP 200、`code=0`、`data.text=""`、`data.confidence=0.0`，不再报 500。

### OBS-001：Pillow 在 DEBUG 级别输出 PNG chunk 元数据噪音 — **已关闭**

- **复测方法**：`caplog.at_level(logging.DEBUG)` 下调用 `POST /api/v1/ocr` 处理 PNG。
- **修复机制**：`app/main.py` 的 `_configure_logging` 将 `logging.getLogger("PIL")` 限制为 `WARNING`。
- **复测结果**：`caplog` 中 `PIL.*` 的低级别调试记录为空，无 chunk 元数据噪音，且全部日志不含图片字节与识别文字。

## 3. 验收矩阵（对照 `docs/architecture.md#验收清单`）

### 3.1 已自动验收通过项（`tests/acceptance/test_api_v1.py` · 52 项）

| 类别 | 验收点 | 状态 | 用例与说明 |
|---|---|---|---|
| 旧路径迁移 | 旧 `POST /ocr` 返回 404 且带合法 `X-Request-ID` | 已通过 | `test_old_prototype_ocr_path_removed` |
| 五种允许格式与 MIME | PNG、JPEG、WebP、BMP、静态 GIF；`octet-stream`、各对应 MIME、大写/带参数 MIME；声明 `image/png` 实传 JPEG 仍按内容解码 | 已通过 | `test_ocr_supported_formats_and_media_types`（9 组参数） |
| 空白图 | 5 种格式空白图均返回 HTTP 200、`code=0`、`message="success"`、`text=""`、`confidence=0.0`、`elapsed_ms >= 0` | 已通过 | `test_ocr_blank_image_returns_empty_success`（5 组参数） |
| 空请求体 | 空 body 返回 400、`code=1001`、英文消息、无堆栈 | 已通过 | `test_ocr_empty_body_returns_1001` |
| 不支持媒体类型 | JSON、纯文本、表单、`image/svg+xml`、`application/pdf` 返回 415、`code=1002` | 已通过 | `test_ocr_unsupported_media_type_returns_1002`（6 组参数） |
| 动态 GIF | 多帧 GIF 返回 415、`code=1002` | 已通过 | `test_ocr_animated_gif_returns_1002` |
| 损坏 / 伪装图片 | 垃圾字节、HTML、纯文本、SVG、PDF、截断 PNG/JPEG 返回 422、`code=1005` | 已通过 | `test_ocr_corrupted_or_disguised_image_returns_1005`（7 组参数） |
| 字节上限边界 | 恰好 `4 MiB` 不触发 413（落入 1005/422）；`4 MiB + 1` 返回 413、`code=1003` | 已通过 | `test_ocr_byte_limit_boundary` |
| 像素与单边上限 + BUG-001 | `2000×2000`、`4096×64`、`4096×32`、`4096×1` 返回 200；`2001×2000`、`4097×1`、`1×4097` 返回 413、`code=1004` | 已通过 | `test_ocr_pixel_and_extreme_aspect_boundaries`（7 组参数） |
| 多行布局 | 真实模型双行合成图及可控后端替身均返回 422、`code=1006` | 已通过 | `test_ocr_multiline_real_model_returns_1006`、`test_ocr_multiline_stub_returns_1006` |
| 单行大小写/数字效果（单列） | `AbCd1234`、`OCR2026`、`aB9xY3`、`Hello World` 区分 HTTP 200 与严格整串匹配 | 已通过（4/4） | `test_ocr_printed_text_case_effect` |
| 健康检查与版本 | `GET /health` 字段完整、200/503 状态正确；`GET /version` 字段完整且 `version` 与 `pyproject.toml` 一致 | 已通过 | `test_health_and_version_fields`、`test_health_503_when_model_unavailable` |
| 页面与离线文档开关 | `ENABLE_WEB_UI` 与 `ENABLE_DOCS` 四种组合独立生效；`/static/swagger/swagger-ui-bundle.js` 与 `swagger-ui.css` 返回 200 且无外部 CDN；`/redoc` 返回 404 | 已通过 | `test_feature_switches_and_offline_docs`（4 组参数） |
| 并发、超时、探活不排队、许可释放 | `MAX_PENDING_REQUESTS=1`、`REQUEST_TIMEOUT=0.25s` 下：阻塞期间 `/health` 立刻 200；满队立即 2001/503；执行中超时与排队超时返回 2003/503；`max_in_flight == 1`；线程结束后许可归零且 `total_requests == 3` 不重复计数 | 已通过 | `test_concurrency_queue_full_timeout_health_nonblocking_and_release` |
| 访问日志与脱敏 + OBS-001 | 单条 `app.access` 日志含全部约定字段（`request_id`/`ip`/`method`/`path`/`status`/`code`/`size`/`elapsed_ms`）；不含原文、识别文字与 PNG 原始字节；无 `PIL.*` DEBUG 噪音 | 已通过 | `test_access_log_single_entry_sanitized_and_no_pil_debug_noise` |

### 3.2 未验证项（待对应阶段与目标环境）

- [x] **Phase 4 测试页面桌面浏览器验收**：桌面浏览器布局、文件选择/拖拽/粘贴/预览/清空与重选、加载态防重复提交、复制与 JSON 查看、断网清缓存无外部请求（已由 Codex 独立验收在 Chromium 151 验证通过；注：移动端不属于本项目交付范围，后续仅验收桌面浏览器）。
- [ ] **Phase 5 发布与回滚**：`make build` 源码包清单校验，目标 Linux（Ubuntu 24.04/22.04、Debian 12）首次安装、重复部署、配置保留、systemd 自启、异常重启、失败回滚与断网运行（由 E 负责输出 `docs/release-report.md`）。
- [ ] **Phase 6 性能、稳定性与准确率基线**：2 核 2 GB Linux 上执行 `make benchmark`（5 QPS 持续 30 分钟、10 QPS 突发 1 分钟、空闲 30 分钟），以及人工标注代表性单行样本严格整串匹配准确率基线。
- [ ] **全量质量门禁**：整体 `make check`（Ruff、Pyright、全量 pytest 及 ≥ 85% 覆盖率门槛，由主 Agent 执行确认）。

## Codex 独立验收修复回归（2026-12-30）

已完成 FIX-001 至 FIX-010 全部修复，完整逐项记录、原始 TCP 慢上传与 `/health` 统计复现、隔离部署测试与压测四模式复测结果见 [docs/fix-report.md](fix-report.md)。最新全量测试 **164 passed**（覆盖率 **94.95%**）。

## Codex 第二次独立验收修复回归（2026-12-30）

已完成剩余 4 项问题（**FIX-001** 全阶段客户端断开监听、**FIX-002** 无验证标记旧版部署兼容与回滚、**FIX-005** 线程池提交失败许可归还与统计、**FIX-010** 独立 `benchmark` 依赖组与全新目录四模式实测）的修复与回归验证。全量测试 **181 passed**，整体代码覆盖率提升至 **95.34%**。完整复现证据见 [docs/fix-report-round2.md](fix-report-round2.md)。
