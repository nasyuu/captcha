# 0.1.0 独立代码审查报告

- **审查角色**：子 Agent F（独立代码审查，只读，未参与实现）
- **审查日期**：2026-12-30
- **审查结论**：**未发现 P0 或 P1 严重问题**。共发现 **P2 问题 5 条、P3 问题 4 条**，全部已完成修复与定向回归验证。

## 审查范围与核心路径结论

审查覆盖 `pyproject.toml`、`Makefile`、`.env.example`、`app/{config,images,engine,schemas,main}.py`、`static/{index.html,style.css,app.js}`、`static/swagger/`、`scripts/{build.sh,deploy.sh,captcha.service,benchmark.py}` 及 `tests/test_{config,images,engine,api}.py`。

- **并发与许可保护**：`app/engine.py` 使用 `ThreadPoolExecutor(max_workers=1)` 与锁保护的 `deque` FIFO 等待队列；超时或取消唤醒竞态通过 `waiter.granted` 移交许可；工作线程结束时在 `finally` 中释放许可，调用方只计数一次。
- **输入与安全边界**：流式读取字节限制不信任 `Content-Length`；`decode_image` 先校验格式与动态 GIF，解码前校验像素和单边上限；未知异常统一返回 9999，不泄漏堆栈；`app.access` 单条访问日志不含图片、识别文字或请求头；`PIL` DEBUG 日志已压制。
- **契约与离线前端**：`/api/v1/ocr`、`/health`、`/version`、`/docs`、`/openapi.json` 及四种开关组合符合 `docs/architecture.md`；`static/` 无外部 URL、无 `innerHTML`/`eval`，并具备防乱序竞态保护。
- **发布打包**：`scripts/build.sh` 白名单打包并排除敏感文件、开发环境与测试数据，包含本地 `static/swagger/`。

## 问题清单与修复状态

| 编号 | 级别 | 位置 | 问题描述 | 责任人 | 状态 |
|---|---|---|---|---|---|
| F-01 | P2 | `scripts/deploy.sh` | `uv` 位于 `/root/.local/bin` 等私有目录时，`captcha` 用户执行报权限拒绝 | E | 已修复：`su` 前检查可执行性，必要时 `install -m 755` 至 `/usr/local/bin/uv`（语法检查通过，Linux 实机待验） |
| F-02 | P2 | `app/engine.py` | `asyncio.shield(future)` 超时/取消后后台异常未检索，可能产生 `Future exception was never retrieved` | A | 已修复：添加 `_consume_future_exception` 回调，并新增 `test_timeout_future_exception_is_retrieved_f02` |
| F-03 | P2 | `app/engine.py` | 2001/2002 快速拒绝未累加耗时，导致 `avg_elapsed_ms` 分子分母口径不一致 | A | 已修复：快速拒绝分支同步累加耗时，并新增 `test_fast_fail_records_elapsed_ms_f03` |
| F-04 | P2 | `scripts/benchmark.py` | `--mode all` 下 `--duration`/`--rate` 参数语义易混淆，可能导致意外超长运行 | E | 已修复：明确仅单模式生效，并在 `--mode all` 传参时直接报错拒绝 |
| F-05 | P2 | `tests/test_api.py` | 注释声称覆盖“伪造小 `Content-Length`”，但原测试仅发送 chunked 流 | B | 已修复：修正注释并新增 `test_ocr_forged_small_content_length_still_rejected_413`（ASGI 直调） |
| F-06 | P3 | `app/main.py` | `/docs` 仅支持 `GET`，导致前端 `HEAD /docs` 探测先触发 405 | B | 已修复：改为 `@app.api_route("/docs", methods=["GET", "HEAD"], include_in_schema=False)` 并补充断言 |
| F-07 | P3 | `scripts/deploy.sh` | `read_env_value` 未处理单/双引号包裹和行尾 `#` 注释 | E | 已修复：改用 `python3` 解析并去除引号、注释与首尾空白 |
| F-08 | P3 | `app/engine.py` | `close()` 未主动唤醒排队等待者，轻微拖慢优雅停止 | A | 已修复：锁内清空队列并在锁外唤醒等待者立即返回 2002，新增 `test_close_wakes_pending_waiters_immediately_f08` |
| F-09 | P3 | `docs/release-report.md` | 发布包精简不含 `scripts/benchmark.py`，需文档说明 | E | 已修复：在报告中明确压测脚本需从源码仓库单独上传或执行 |

## 复检说明

- 本轮修复后由主 Agent 统一执行 `make check`、`make build` 和 `uv lock --check` 做最终回归确认。
- 因当前为 macOS 开发机，无隔离 2 核 2 GB Linux 虚拟机、真实浏览器及外部压测环境，部署/回滚实机演练、浏览器断网验收与性能压测仍标记为未验证项。
