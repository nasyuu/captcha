# Captcha OCR Service 0.1.0 第二轮独立验收修复报告

- **依据**：Codex 第二次独立验收报告 [dist/recheck/report.md](../dist/recheck/report.md) 及原始证据（`disconnect.txt`、`exception.txt`、`legacy.txt`、`http.txt`），首轮报告 [docs/fix-report.md](fix-report.md) 与 Codex 原始材料均完整保留未修改。
- **修复日期**：2026-12-30
- **服务版本**：`0.1.0`（保持不变）
- **测试环境**：macOS 27.3.0 ARM64，Python 3.12.16，uv 0.14.0
- **项目前端范围确认**：本项目仅面向内部桌面电脑浏览器访问（移动端不属于交付与验收范围；未修改前端代码，保留现有响应式 CSS，已同步更新维护文档）。

---

## 一、逐项修复汇总表

| 编号 | 原因 | 修复方案 | 修改文件 | 新增测试 | 实测结果 | 状态 |
|---|---|---|---|---|---|---|
| FIX-001 | 请求体读完（`more_body=False`）后 Uvicorn 暂停读取客户端 socket，`ocr()` 未调用 `request.receive()`，无法感知排队或推理期间的 TCP 断开，导致已断开请求继续执行推理并计为成功 | `app/main.py` 在 `stream_iter` 完整关闭后启动单次纯事件驱动 `await request.receive()` 监听协程（`finally` 中取消并 `await`，零轮询、零遗留 Task）；`app/engine.py` 在入队前、排队等待、获授许可临界竞态与推理执行四阶段接入 `disconnect_event`，排队断开立即移出 `_waiters` 并减 `pending_requests`，执行中断开保持工作线程持有许可至结束，统一单次计入失败 | `app/main.py`、`app/engine.py`、`tests/test_engine.py`、`tests/test_api.py`、`tests/acceptance/test_api_v1.py` | `test_disconnect_event_all_stages_and_no_leaked_tasks`、`test_pre_submit_expired_budget_and_queued_task_cancel_release_permit`、`test_asgi_queued_and_executing_client_disconnect`、`test_real_subprocess_queued_client_disconnect_cancels_pending_inference`、`test_queued_client_disconnect_removed_before_inference_fix_001` | 真实 TCP 3 连接 `1800×1800` PNG 并发实测：关闭第 3 条连接 100ms 后 `pending_requests` 从 `2` 降至 `1`、`failed_requests` +1，最终 `success_requests` +2（非 +3）、`active=0/pending=0` | 已修复并验证 |
| FIX-002 | `scripts/deploy.sh` 将缺少 `.deploy-verified` 的旧版部署脚本安装目录直接归为 `first_install`，升级失败时执行 `stop`/`disable` 并删除 `current`，导致原可用旧服务丢失 | 在改动任何服务/配置前执行只读 6 态分类；对存在 `current` 但无 `.deploy-verified` 的部署强制核验路径位于 `releases/` 直接子目录、无 `0002` 写位、运行文件与 `.venv` 完整、systemd 单元实例匹配、`systemctl is-active` 通过、`/health` 与 `/version` JSON 严格匹配 `pyproject.toml` 版本，核验通过后安全迁移验证标记作为回滚目标，无法确认时保持现状并中止；回滚保留 `systemctl is-enabled` 自启状态 | `scripts/deploy.sh`、`tests/test_deploy.py`、`docs/release-report.md` | `test_legacy_unmarked_healthy_release_upgrades_successfully` 等 9 项隔离模拟测试（共 17 项 `test_deploy.py` 全绿） | 隔离目录完整复现 `legacy.txt` 场景通过：无标记 `0.1.0` 升级 `0.2.0` 失败后成功恢复 `0.1.0`，未调用 `stop`/`disable`；异常路径/不可确认状态安全中止；Linux 实机待验 | 代码已修复（隔离模拟通过，Linux 实机待验） |
| FIX-005 | `executor.submit` 在工作线程启动前抛出 `RuntimeError`，`_run_sync` 的 `finally` 未执行导致 `active_requests=1` 永久泄漏，且 `app/main.py` 已将计数责任交给引擎导致失败漏计 | 明确 `has_permit` 与 `worker_submitted` 6 阶段许可所有权及幂等单次计数闭包 `_record_once`；直接调用 `executor.submit(...)`，若抛任何 `BaseException` 立即调用 `_release_active()` 归还/移交许可给下一 FIFO 等待者、计 1 次失败并上抛异常（返回 HTTP 500、`code=9999`、不暴露堆栈）；提交成功后才将许可释放责任交给工作线程 `finally` | `app/engine.py`、`tests/test_engine.py`、`tests/test_api.py`、`tests/acceptance/test_api_v1.py` | `test_executor_submit_failure_releases_permit_counts_failure_and_unblocks_waiters`、`test_real_engine_executor_submit_failure_releases_permit_and_recovers`、`test_executor_submit_failure_does_not_leak_permit_and_counts_once_fix_005` | 真实 RapidOCR `OCREngine` 注入 `executor.submit` `RuntimeError("boom")`：返回 500/9999 且带 UUID `X-Request-ID`，`/health` 为 `active=0, pending=0, total=1, failed=1`，恢复后下一请求返回 HTTP 200 | 已修复并验证 |
| FIX-010 | `scripts/benchmark.py` 依赖 `httpx2` 和 `Pillow`，而 `Pillow` 仅在主运行依赖中，执行 `--only-group dev` 时报 `ModuleNotFoundError: No module named 'PIL'` | 通过 `uv add --group benchmark` 在 `pyproject.toml` 新增独立 `benchmark` 依赖组（`httpx2` + `pillow==13.0.0`）并更新 `uv.lock`；`scripts/benchmark.py` 统一捕获 `httpx2`/`PIL` 缺失并提示 `--only-group benchmark`；同步更新 `README.md` 与 `docs/release-report.md` | `pyproject.toml`、`uv.lock`、`scripts/benchmark.py`、`README.md`、`docs/release-report.md` | 全新临时目录 `/tmp/captcha-round2-clean-bench` 仅复制 4 个文件独立安装与四模式实测 | 全新环境 `/tmp/captcha-round2-clean-bench/.venv-bench/bin/python` 仅安装 8 个轻量包（无 `rapidocr`/`onnxruntime`/`cv2`），`--help` 及 `warmup`/`normal`/`burst`/`idle` 四种模式与 JSON 报告全部通过 | 已修复并验证 |

---

## 二、测试数量与覆盖率变化

| 指标 | 第二轮修复前基线 | 第二轮修复后 |
|---|---|---|
| 全量 pytest 通过数 | 164 passed | **181 passed**（新增 17 项回归测试，0 失败，0 跳过） |
| 整体代码覆盖率 | 94.95% | **95.34%**（门槛 85.0%） |
| 各模块覆盖率 | `config` 93% / `engine` 93% / `images` 98% / `main` 97% / `schemas` 100% | `config` **93%** / `engine` **94%** / `images` **98%** / `main` **96%** / `schemas` **100%** |
| Ruff 格式与静态检查 | 23 files passed | **24 files already formatted / All checks passed!** |
| Pyright 类型检查 | 0 errors, 0 warnings | **0 errors, 0 warnings, 0 informations** |

---

## 三、四项问题的失败复现与修复后实测对比证据

### 1. FIX-001：真实 TCP 客户端排队断开对比（对照 `dist/recheck/disconnect.txt`）

- **修复前原始失败证据（`dist/recheck/disconnect.txt`）**：
  ```text
  before {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 122, 'active_requests': 0, 'pending_requests': 0, 'total_requests': 60, 'success_requests': 54, 'failed_requests': 6, 'avg_elapsed_ms': 156.1}
  before close {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 122, 'active_requests': 1, 'pending_requests': 2, 'total_requests': 60, 'success_requests': 54, 'failed_requests': 6, 'avg_elapsed_ms': 156.1}
  after close {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 122, 'active_requests': 1, 'pending_requests': 2, 'total_requests': 60, 'success_requests': 54, 'failed_requests': 6, 'avg_elapsed_ms': 156.1}
  final {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 124, 'active_requests': 0, 'pending_requests': 0, 'total_requests': 63, 'success_requests': 57, 'failed_requests': 6, 'avg_elapsed_ms': 195.97}
  ```
- **修复后真实 TCP 3 连接 `1800×1800` PNG 实测输出（本机 `127.0.0.1:18766` 真实 Uvicorn + RapidOCR）**：
  ```text
  before {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 70, 'active_requests': 0, 'pending_requests': 0, 'total_requests': 128, 'success_requests': 128, 'failed_requests': 0, 'avg_elapsed_ms': 27.41}
  before close {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 70, 'active_requests': 1, 'pending_requests': 2, 'total_requests': 128, 'success_requests': 128, 'failed_requests': 0, 'avg_elapsed_ms': 27.41}
  after close (100ms) {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 70, 'active_requests': 1, 'pending_requests': 1, 'total_requests': 129, 'success_requests': 128, 'failed_requests': 1, 'avg_elapsed_ms': 27.35}
  final {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 71, 'active_requests': 0, 'pending_requests': 0, 'total_requests': 131, 'success_requests': 130, 'failed_requests': 1, 'avg_elapsed_ms': 39.1}
  ```
  关闭第 3 条等待连接 100ms 后，`pending_requests` 已从 `2` 减为 `1` 且 `failed_requests` 增加 `1`；断开请求未执行推理，其余 2 个请求按 FIFO 正常返回 HTTP 200，最终 `total_requests` +3（`success` +2、`failed` +1）。

### 2. FIX-005：真实 `OCREngine` `executor.submit` 故障注入对比（对照 `dist/recheck/exception.txt`）

- **修复前原始失败证据（`dist/recheck/exception.txt`）**：
  ```text
  failure 500 {'code': 9999, 'message': 'Internal server error', 'data': None} {'code': 0, 'message': 'success', 'data': {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 0, 'active_requests': 1, 'pending_requests': 0, 'total_requests': 0, 'success_requests': 0, 'failed_requests': 0, 'avg_elapsed_ms': 0.0}}
  ```
- **修复后真实 `OCREngine` 故障注入与恢复实测输出**：
  ```text
  after_fault: 500 {'code': 9999, 'message': 'Internal server error', 'data': None} req_id= True {'code': 0, 'message': 'success', 'data': {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 0, 'active_requests': 0, 'pending_requests': 0, 'total_requests': 1, 'success_requests': 0, 'failed_requests': 1, 'avg_elapsed_ms': 0.85}}
  after_recover: 200 0 'AbCd12' {'status': 'healthy', 'model_loaded': True, 'uptime_seconds': 0, 'active_requests': 0, 'pending_requests': 0, 'total_requests': 2, 'success_requests': 1, 'failed_requests': 1, 'avg_elapsed_ms': 8.53}
  ```
  提交失败后 `active_requests` 立即归零，`total_requests=1, failed_requests=1`，响应不泄漏 `"boom"` 或堆栈；解除故障注入后下一请求立即成功执行。

### 3. FIX-002：无验证标记旧版升级与回滚模拟结果（对照 `dist/recheck/legacy.txt`）

- **修复前原始失败证据（`dist/recheck/legacy.txt`）**：无标记 `0.1.0` 升级 `0.2.0` 失败时触发 `首次部署失败：已停止并 disable 服务 captcha，已移除错误的 .../current`。
- **修复后隔离测试结果**（`.venv/bin/python -m pytest tests/test_deploy.py` → **`17 passed`**）：
  - 无标记健康 `0.1.0` 升级 `0.2.0` 成功：自动完成旧版验证标记迁移并保留 `shared/.env`。
  - 无标记健康 `0.1.0` 升级 `0.2.0` 失败：自动回滚至 `0.1.0`、恢复旧单元、`reset-failed`、复验 `/health` 与 `/version == 0.1.0`、保留 `enable` 自启与 `shared/.env`，全程不调用 `stop` / `disable`。
  - 无法确认状态的无标记部署（服务非 active、`/health` 非 healthy JSON、`/version` 不匹配、单元 `WorkingDirectory` 指向其他实例）以及 7 类路径/软链逃逸/标记篡改异常：全部在改动任何状态前安全中止部署。

### 4. FIX-010：全新独立 `benchmark` 环境安装与四模式执行记录

在全新临时目录 `/tmp/captcha-round2-clean-bench` **仅复制 4 个文件**（`pyproject.toml`、`uv.lock`、`.python-version`、`scripts/benchmark.py`）：

- **创建环境命令**：`UV_PROJECT_ENVIRONMENT=.venv-bench uv sync --locked --only-group benchmark`
- **实际 Python 解释器路径**：`/tmp/captcha-round2-clean-bench/.venv-bench/bin/python`（CPython `3.12.16`）
- **实际安装的依赖组与全部包（共 8 个）**：`benchmark` 组 → `anyio==4.17.0`、`h11==0.16.0`、`httpcore2==2.18.4`、`httpx2==2.18.4`、`idna==3.22`、`pillow==13.0.0`、`truststore==0.10.5`、`typing-extensions==4.16.0`。
- **隔离校验**：确认 `httpx2 2.18.4` 与 `Pillow 13.0.0` 可正常导入，且 `rapidocr_onnxruntime`、`onnxruntime`、`cv2`、`fastapi`、`uvicorn` 均未安装（`importlib.util.find_spec(...) is None`）；`.venv-bench/bin/python scripts/benchmark.py --help` 正常退出（exit 0）。
- **连接真实服务 `http://127.0.0.1:18766` 四模式实测结果**：
  - `warmup`（3 次）：`3/3` 成功，客户端 RTT avg `17.408 ms` / 服务端 `16.0 ms`，生成 `reports/warmup.json`（校验通过）。
  - `normal`（5 QPS × 15s）：`75/75` 成功，实际吞吐 `5.054 QPS`，客户端 RTT avg/P50/P95/P99 = `33.36 / 32.908 / 39.953 / 41.091 ms`，服务端 = `30.973 / 30.0 / 37.0 / 38.52 ms`，生成 `reports/normal.json`（校验通过）。
  - `burst`（10 QPS × 5s）：`50/50` 成功，实际吞吐 `10.149 QPS`，客户端 RTT avg/P50/P95/P99 = `23.593 / 24.42 / 25.817 / 26.246 ms`，服务端 = `21.88 / 23.0 / 24.0 / 24.51 ms`，生成 `reports/burst.json`（校验通过）。
  - `idle`（5s）：`2` 次空闲健康探活全部 HTTP 200，生成 `reports/idle.json`（校验通过）。

---

## 四、最终发布包一致性核验与 SHA-256

在全部代码、配置与 `README.md` 修改定稿后执行 `make build`：

- **产物路径**：`dist/captcha-0.1.0.tar.gz`
- **版本号**：`0.1.0`
- **文件大小**：`584K`（`573200 bytes`）
- **最终 SHA-256**：`a016490de42749bc444cfbcfabcdc24dbe2563d0152e57fd22b75613229d8f05`
- **归档条目数**：25 个条目（5 个目录 + 20 个文件）
- **解压逐文件字节对比结果**：将 `dist/captcha-0.1.0.tar.gz` 解压至临时目录后，对包内全部 **20 个交付文件**（`pyproject.toml`、`uv.lock`、`.python-version`、`.env.example`、`README.md`、`scripts/deploy.sh`、`scripts/captcha.service`、`app/{__init__,config,engine,images,main,schemas}.py`、`static/{index.html,style.css,app.js}`、`static/swagger/{LICENSE,package.json,swagger-ui-bundle.js,swagger-ui.css}`）与当前工作区逐字节比对，**20/20 全部 100% 一致**。
- **排除规则确认**：包内不含 `.env`、`.venv`、`.venv-bench`、缓存、`scripts/benchmark.py`、`scripts/build.sh`、`tests/`、`docs/`、`dist/` 或测试样本图片。

---

## 五、未验证事项与剩余风险

1. **Linux 目标机 root + systemd 实机部署与回滚演练**：当前为 macOS ARM64 开发机，未在真实 Ubuntu 24.04/22.04 或 Debian 12（x86_64，2 核 2 GB）上以 root 执行 `scripts/deploy.sh`。`FIX-002`、`FIX-003`、`FIX-004`、`FIX-009` 虽已通过 17 项隔离模拟测试，但真实 Linux 用户权限读取解释器/模型、`systemd` 启动限流与 `reset-failed` 回滚、开机自启和断网重启仍需在目标机实测。
2. **目标 Linux 长时间性能稳定性压测**：尚未在 2 核 2 GB Linux 目标机执行 5 QPS×30 分钟、10 QPS×1 分钟、空闲 30 分钟长测及 CPU/RSS 内存趋势记录。
3. **人工标注代表性样本准确率基线**：当前仅包含本地合成印刷文字样本测试，尚缺人工标注代表性单行样本集的严格整串匹配准确率基线。
