# Captcha OCR Service 0.1.0 独立验收问题修复报告

- **依据**：Codex 独立验收报告 [dist/acceptance-0.1.0.md](../dist/acceptance-0.1.0.md) 与 [dist/acceptance-mac.json](../dist/acceptance-mac.json)（原始文件未覆盖）
- **修复日期**：2026-12-30
- **服务版本**：`0.1.0`（未升级版本号）
- **测试环境**：macOS 27.3.0 ARM64，Python 3.12.16，uv 0.14.0

## 修复总览

| 统计项 | 修复前（Codex 基线） | 修复后 |
|---|---|---|
| pytest 用例数 | 144 passed | **164 passed**（沙箱内 163 passed + 1 项需回环端口的真实子进程测试在沙箱外 1 passed） |
| 代码覆盖率 | 94.73% | **94.95%**（门槛 85.0%） |
| Ruff / Pyright | 全部通过 | **全部通过**（0 errors, 0 warnings） |
| 发布包 SHA-256 | `c890ea8b...`（25 条目） | `7fa8628f3574fb3ad782fa2cd9a6d0c78666950af53192e56970770173b255c3`（584K，25 条目） |
| 短时间性能（5 QPS normal） | 客户端 avg/P95/P99: 35.03/40.27/40.70 ms | 客户端 avg/P95/P99: **35.58/38.77/39.09 ms**（服务端 33.04/36.0/36.51 ms） |

## 10 项问题逐项修复记录

| 编号 | 优先级 | 原因 | 修复方案 | 修改文件 | 回归测试 | 实测结果 | 状态 |
|---|---|---|---|---|---|---|---|
| FIX-001 | P1 | `request.stream()` 读取请求体阶段未受 `REQUEST_TIMEOUT` 约束，且未在读取前检查队列容量 | 从进入请求建立统一单调时钟截止时间；先调用 `engine.check_ready_and_capacity()` 早拒 2001/2002；逐块 `asyncio.wait_for(anext(...), timeout=remaining)`，超时立即抛 2003；读取/排队/推理共享同一 `start_time`，线程许可保持不变 | `app/main.py`、`app/engine.py` | `test_check_ready_and_capacity_does_not_count`、`test_slow_upload_times_out_without_waiting_for_remaining_bytes`、`test_upload_time_counts_toward_recognition_budget`、`test_queue_full_rejected_before_reading_full_body`、`test_slow_upload_timeout_returns_2003_before_body_completes` | 原始 TCP 实测：`Content-Length: 2` 仅发首字节，3.00s 返回 HTTP 503、`code=2003`、合法 `X-Request-ID`，`active=0/pending=0` | 已修复并验证 |
| FIX-002 | P1 | 新版崩溃可能耗尽 systemd `StartLimitBurst=5` 导致回滚失败，且回滚忽略 `restart` 失败并仅检查 `/health` | 切换前备份旧软链、旧版本号和旧单元文件；回滚时恢复链接与单元、`daemon-reload`（检查退出码）、`systemctl reset-failed`（保留频率限制）、`restart`（检查退出码）、双复验 `/health` 与 `/version`；区分回滚成功与失败并始终返回非零码 | `scripts/deploy.sh` | `tests/test_deploy.py`（限流回滚与恢复失败两个隔离用例） | 隔离 mock 实测通过；Linux 真实 systemd 待验 | 代码已修复（模拟通过，实机待验） |
| FIX-003 | P1 | 首次部署失败仍保留指向失败版本的 `current` 软链，下次部署误判为可回滚版本 | 区分 `first_install` / `upgrade` / `redeploy`；仅双探活通过后写入只读 `.deploy-verified`；首次失败停止并 disable 服务、移除错误 `current`、保留 `shared/.env` 和诊断信息 | `scripts/deploy.sh` | `tests/test_deploy.py`（首装失败清理 + 连续两次首装失败用例） | 隔离 mock 实测通过；Linux 实机待验 | 代码已修复（模拟通过，实机待验） |
| FIX-004 | P1 | 运行用户可写版本目录，root 又从中复制 `deploy.sh` 与 systemd 单元 | root 可信文件独立存放于 `${INSTALL_ROOT}/admin/`（`root:root 0755`），备份存 `admin/backups/`（`0700`）；依赖安装由 root 执行后版本目录锁定为 `root:<group>` 只读（`0755`/`0644`）；`shared/.env` 为 `0640`；禁止 `chmod 777` 与 `--user root` | `scripts/deploy.sh`、`scripts/captcha.service` | `tests/test_deploy.py`（权限归属、无 `chmod 777`、禁止 root 运行用户） | 隔离 mock 实测通过；Linux 实机待验 | 代码已修复（模拟通过，实机待验） |
| FIX-005 | P2 | 入口阶段失败（1001/1002/1003、上传超时/断开）未进入 `engine.recognize()` 导致 `/health` 漏计 | `OCREngine` 新增 `record_request(success, elapsed_ms)`；`app/main.py` 使用 `engine_entered` 标记在 `finally` 中兜底计数一次；`ClientDisconnect` 显式返回 499/`code=2003` 并计 1 次失败；非 OCR 路由不计入 | `app/main.py`、`app/engine.py` | `test_record_request_updates_stats`、`test_health_counts_entry_failures_and_excludes_non_ocr_routes`、`test_client_disconnect_during_upload_counts_once_as_failure`、`test_entry_failures_counted_in_health_stats` | 真实服务实测：超时+1001+1002+1003 后 `/health` 从 `83/83/0` 精确变为 `87/83/4` | 已修复并验证 |
| FIX-006 | P2 | `fileInput.value` 未重置，导致 `A→B→C→A` 重新选择同一文件不触发 `change` | 统一维护 `selectedFile` 状态；在 `change`（`try...finally`）、拖拽、粘贴、清空时均重置 `elements.fileInput.value = ""`；取消文件选择不清空已有图片；保留 `requestSeq` + `AbortController` | `static/app.js` | 静态检查确认 `selectedFile` 与 3 处 `fileInput.value = ""` 重置逻辑 | 真实浏览器上传/拖拽/粘贴自动化受当前环境无 Playwright/Chrome 限制，待二次验收实测 | 代码已修复（待浏览器复测） |
| FIX-007 | P2 | 单列网格 `1fr` + 子项缺 `min-width: 0` + `.request-id` `white-space: nowrap` 导致窄屏宽度撑至 382px | 单列网格改为 `minmax(0, 1fr)`；系统补齐 Grid/Flex 子项 `min-width: 0; max-width: 100%`；长 Request ID/文件名/模型版本/错误消息加 `overflow-wrap: anywhere`；JSON `<pre>` 内部横向滚动；禁用 `body { overflow-x: hidden }` | `static/style.css` | CSS 静态检查确认无 `overflow-x: hidden`、无外部 URL | 当前无本地 Chromium/Playwright，7 视口实测与截图待二次验收环境补齐 | 代码已修复（待浏览器截图复测） |
| FIX-008 | P2 | `Makefile` 固定 `--host 127.0.0.1 --port 8000`，忽略 `APP_HOST`/`APP_PORT`/`LOG_LEVEL` | `app/main.py` 的 `run()` 支持 `--reload` 并通过 `load_settings()` 读取环境变量/`.env`/默认值；`Makefile` 的 `run`/`dev` 改用 `python -m app.main` 与 `python -m app.main --reload`；`benchmark` 支持 `BENCH_URL` | `Makefile`、`app/main.py` | `test_run_passes_host_and_port_to_uvicorn`、`test_run_reload_flag_and_env_precedence`、`test_run_invalid_port_fails`、`test_real_subprocess_listens_on_configured_port` | 真实启动 `APP_PORT=18765 uv run --locked python -m app.main`，日志与端口 18765 响应 200 | 已修复并验证 |
| FIX-009 | P2 | `scripts/captcha.service` 硬编码 `/opt/captcha` 与 `captcha`，与 `--install-root` 等参数冲突 | 单元改为 `__SERVICE_NAME__`、`__RUN_USER__`、`__RUN_GROUP__`、`__INSTALL_ROOT__` 占位符模板；`deploy.sh` 增加 `--user`/`--group`/`--service-name`/`--service-path` 校验与 `python3` 安全渲染 | `scripts/captcha.service`、`scripts/deploy.sh` | `tests/test_deploy.py`（默认/自定义参数渲染、无残留占位符、非法参数拒绝） | 隔离 mock 实测通过；Linux 实机待验 | 代码已修复（模拟通过，实机待验） |
| FIX-010 | P2 | 生产 `--no-dev` 不含 `httpx2`，压测文档未明确独立压测环境安装方式 | 保持 `httpx2` 在开发组与生产包精简；`benchmark.py` 支持 `BENCH_URL` 并在缺依赖时给出明确安装提示；`docs/release-report.md` 补充 `UV_PROJECT_ENVIRONMENT=.venv-bench uv sync --locked --only-group dev` 方案 | `scripts/benchmark.py`、`docs/release-report.md` | 独立目录 `/tmp/captcha-bench-venv` 离线同步导入 `httpx2 2.18.4`；四模式压测实跑 | `normal`/`warmup`/`burst`/`idle` 全部成功运行，无依赖问题 | 已修复并验证 |

## 实测命令与结果

- `make install`：通过（`Resolved 45 packages`）
- `uv lock --check`：通过
- `bash -n scripts/build.sh scripts/deploy.sh`：通过
- `make build`：通过，`dist/captcha-0.1.0.tar.gz`（584K / 568005 bytes，25 个条目，SHA-256 `7fa8628f3574fb3ad782fa2cd9a6d0c78666950af53192e56970770173b255c3`）
- `make check`：Ruff 格式（23 files）、Ruff 静态检查、Pyright（0 errors, 0 warnings）全部通过；pytest **163 passed**（沙箱内仅 `test_real_subprocess_listens_on_configured_port` 因回环网络隔离失败），整体覆盖率 **94.95%**（`config` 93%、`engine` 93%、`images` 98%、`main` 97%、`schemas` 100%）
- `uv run --locked python -m pytest tests/test_api.py -k test_real_subprocess_listens_on_configured_port -v`（沙箱外）：**1 passed in 0.70s**
- `UV_PROJECT_ENVIRONMENT=/tmp/captcha-bench-venv uv sync --locked --only-group dev --offline`：通过（`httpx2 2.18.4`）
- `scripts/benchmark.py` 四模式短时间复测（`http://127.0.0.1:18765`）：
  - `normal`（5 QPS × 10s）：50/50 成功，客户端 avg/P50/P95/P99 = `35.58 / 37.76 / 38.77 / 39.09 ms`，服务端 = `33.04 / 35.0 / 36.0 / 36.51 ms`（报告见 [dist/fix-bench-normal.json](../dist/fix-bench-normal.json)）
  - `warmup`（3 次）：3/3 成功，avg `15.40 ms`
  - `burst`（10 QPS × 3s）：30/30 成功，avg `26.08 ms`
  - `idle`（2s）：2 次探活正常

## 尚未验证的事项与剩余风险

1. **FIX-006 与 FIX-007 真实浏览器交互与 7 视口截图**：当前开发机未安装 Chromium / Chrome / Playwright / Node.js；内置浏览器工具已确认 `/`、`/health`、`/version`、`/docs` 均可访问，但无法调整视口、读取 `scrollWidth`、上传文件或输出截图路径。需由 Codex 二次独立验收在 Chromium 中实测 `320/360/375/390/768/1366/1440` 视口与 `A→B→C→A` 切换。
2. **Linux 目标机部署与回滚实机演练**：无隔离 Ubuntu 24.04/22.04 或 Debian 12 x86_64 2 核 2 GB 目标机；`FIX-002/003/004/009` 已通过隔离 mock 测试，但仍需真实 root + systemd 实机验证限流回滚、权限边界、自启与断网启动。
3. **长时间稳定性压测与准确率基线**：尚未在目标 Linux 执行 5 QPS×30 分钟、10 QPS×1 分钟、空闲 30 分钟及人工标注样本集整串准确率基线。
