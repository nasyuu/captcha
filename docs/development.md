# 0.1.0 分阶段开发计划

以[架构设计](architecture.md)为需求基线，[README](../README.md)描述当前可执行命令。每阶段按外部可观察行为做小步测试，先确认失败，再最小实现，最后重构并执行 `make check`。只有完成验收并记录证据后才勾选任务。环境缺失时标明未验证。

| 阶段 | 状态 | 交付边界 |
|---|---|---|
| 1 工程初始化 | 已完成 | uv 锁文件、开发命令、质量检查 |
| 2 核心模块 | 已完成 | `app/config.py`、`app/images.py`、`app/engine.py` 与单元测试 |
| 3 API | 已完成 | `app/schemas.py`、`app/main.py`、v1 契约、日志与功能开关 |
| 4 交互页面 | 已完成（桌面浏览器已由独立验收验证） | 原生中文测试页与离线 Swagger UI 资源就绪（仅桌面端范围） |
| 5 发布 | 部分完成（待 Linux 实机演练） | 打包、部署、systemd 与压测脚本就绪 |
| 6 验收 | 部分完成（待目标机压测与样本基线） | 自动化测试、独立验收与代码审查完成，目标机指标待验 |

## 阶段 1 · 可复现的开发环境

- [x] 以 Python 3.12 建立 uv 应用项目。运行依赖与 dev 组分离，移除旧 requirements.txt。
- [x] 将 Ruff、Pyright、pytest、pytest-cov 和 HTTPX2 纳入锁文件。
- [x] 提供 install、dev、run、format、lint、typecheck、test、check 等 Make 目标。
- [x] 验证锁文件、新建环境安装、生产依赖隔离、两种启动方式和既有接口测试。

**本地记录**　macOS ARM64，Python 3.12.16，uv 0.14.0。基线 `make check` 通过（4 passed，覆盖率 98.21%）。

## 阶段 2 · 拆分核心模块

- [x] 建立 `app` 包与 `tests` 目录，确认 pytest 自动发现全部用例且覆盖率报告包含所有应用模块。
- [x] `app/config.py` 和 `.env.example` 实现九项配置、优先级与启动校验。
- [x] `app/images.py` 实现 PNG/JPEG/WebP/BMP/静态 GIF 校验与解码，拒绝动态 GIF、损坏/伪装与字节/像素超限。
- [x] `app/engine.py` 封装 `OCREngine`，实现单线程执行、FIFO 等待、超时/取消许可保护、不重复计数及 BUG-001 极端宽高比修复。
- [x] 用真实模型做集成测试，确认日志不含图片字节和识别文字。

**本地记录**　A 交付 68 项测试（含真实 RapidOCR 集成与 BUG-001 回归）；全库覆盖率达 94.31%。

## 阶段 3 · 切换 HTTP 契约

- [x] `app/schemas.py` 实现全部响应模型与业务错误码枚举（0, 1001–1006, 2001–2003, 3001, 9999）。
- [x] 入口切换至 `app/main.py`，移除旧 `main.py` / `test_main.py` 及 `/ocr` 别名，同步更新 `Makefile` 与 `README.md`。
- [x] 实现 `/health`（不排队、200/503、统计字段）与 `/version`（服务版本读自 `pyproject.toml`，模型标识追溯至 ONNX 文件 SHA-256 摘要）。
- [x] 实现 UUID `X-Request-ID`、英文错误消息、`app.access` 单条访问日志与 `slow_request=true` 标记，压制 `PIL` DEBUG 噪音（OBS-001）。

**本地记录**　B 交付 `tests/test_api.py`（25 passed，含真实伪造小 `Content-Length` 流式拦截回归）；C 交付 [tests/acceptance/test_api_v1.py](../tests/acceptance/test_api_v1.py)（52 passed，BUG-001 与 OBS-001 已关闭）。

## 阶段 4 · 测试页面及离线文档

- [x] 在 `static/` 下实现同源原生 HTML、CSS、JavaScript 中文测试页（上传、拖拽、粘贴、预览、清空、防重复、防乱序、纯文本渲染、复制、JSON 折叠、状态与版本查询）。
- [x] 随包提供官方 `swagger-ui-dist@5.36.0`（Apache-2.0）离线资源与许可证，禁用 ReDoc，通过四种开关组合自动化测试。
- [x] 在桌面浏览器完成[人工验收](architecture.md#测试页面人工验收)，断网/禁用缓存拦截外部请求后加载 `/` 和 `/docs` 无外部请求（已由 Codex 独立验收 Chromium 151 验证通过；注：本项目仅用于内部桌面电脑浏览器访问，移动端不属于交付与验收范围，现有响应式 CSS 保留）。

**记录**　详见 [docs/ui-report.md](ui-report.md)。

## 阶段 5 · 发布与回滚

- [x] 提供 `scripts/build.sh`、`make build` 和版本化源码包 `dist/captcha-0.1.0.tar.gz`，核对清单含锁文件及离线资源，排除 `.env`、开发环境、缓存和测试样本。
- [x] 编写 `scripts/deploy.sh` 与 `scripts/captcha.service`，完成 `bash -n` 语法检查与 F-01/F-07 审查修复。
- [ ] 在目标 Linux（Ubuntu 24.04/22.04、Debian 12）上演练首次安装、重复部署、配置保留、自启、失败回滚与断网启动（当前为 macOS 开发机）。

**记录**　详见 [docs/release-report.md](release-report.md)。

## 阶段 6 · 发布验收

- [x] 增加 `scripts/benchmark.py` 和 `make benchmark`（基于 `httpx2`，分开记录客户端 RTT 与服务端 `elapsed_ms`）。
- [x] 完成独立代码审查（F），无 P0/P1，全部 5 条 P2 与 4 条 P3 均已修复，见 [docs/review-report.md](review-report.md)。
- [x] 复跑最终 `make check`、`make build` 与 `uv lock --check`（见 [docs/fix-report.md](fix-report.md)）。
- [x] 按 Codex 独立验收报告完成首轮 10 项问题（4 P1 + 6 P2）修复与回归验证（164 passed，覆盖率 94.95%），见 [docs/fix-report.md](fix-report.md)。
- [x] 按 Codex 第二次独立验收报告完成剩余 4 项问题（FIX-001、FIX-002、FIX-005、FIX-010）彻底修复与全量验证（**181 passed，覆盖率 95.34%**），见 [docs/fix-report-round2.md](fix-report-round2.md)。
- [ ] 在 2 核 2 GB Linux 上执行 5 QPS×30min、10 QPS×1min、空闲 30min 压测并记录 CPU/内存趋势。
- [ ] 以人工标注的代表性单行样本建立严格整串匹配准确率基线（当前仅用 4 张本地合成印刷文字样本冒烟）。
