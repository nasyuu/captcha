# Captcha OCR Service 0.1.0 架构设计

**状态：设计已确认，阶段 1 已完成，后续进度见[开发计划](development.md)。** 本文记录十轮讨论形成的目标。当前可运行功能与命令以 [README](../README.md) 为准。文中的响应值、版本目录和统计数字均为示例。

## 范围与约束

内部多个项目共享一个无状态的 HTTP 服务。一次接收一张小尺寸单行图片，识别目标为英文大小写字母及数字，区分大小写。优先保证识别效果、低资源占用和稳定性。安装可联网，运行期间不访问外部服务。服务不负责获取页面、登录或管理会话。

目标机器为 Linux x86_64、2 核 CPU、2 GB 内存，建议至少 5 GB 可用磁盘，日常负载 1～5 QPS。开发环境兼容 macOS ARM64。第一版无 GPU、Docker、数据库、Redis、消息队列、历史记录、批量接口和管理后台。

## 模块与依赖

```text
内网调用方 / 同源测试页
          ↓
FastAPI 接收请求、分配请求 ID、计时与容量检查
          ↓
读取原始字节 → 等待推理许可 → 解码图片 → RapidOCR → ONNX Runtime CPU
          ↓
统一 JSON 响应、运行统计和访问日志
```

| 目标路径 | 职责 |
|---|---|
| app/main.py | FastAPI 入口、lifespan、路由、请求日志和异常映射 |
| app/config.py | pydantic-settings 配置及启动校验 |
| app/engine.py | 普通 OCREngine 类、recognize 方法、推理调度和进程内统计 |
| app/images.py | Pillow 校验、解码及 NumPy 数组转换 |
| app/schemas.py | Pydantic 响应模型和统一错误码枚举 |
| static/ | index.html、style.css、app.js、离线 Swagger UI 资源及许可 |
| tests/ | conftest.py 及 API、引擎、图片、配置测试 |
| scripts/ | deploy.sh、build.sh、benchmark.py、captcha.service |

使用 Python 3.12、uv、FastAPI、Uvicorn 和 RapidOCR。沿用 rapidocr-onnxruntime 原生 opencv-python 依赖，部署时补齐系统库。避免同时安装提供同一 cv2 模块的 headless 发行包。通过 uv.lock 固定依赖和随包模型，启动时无需下载。只有一个引擎实现，暂不引入 Protocol、工厂或插件注册表。

## 接口契约

| 方法与路径 | 约定 |
|---|---|
| POST /api/v1/ocr | 单图同步响应，替代原型 /ocr，不保留别名 |
| GET /health | 不执行推理，返回可用状态和进程统计 |
| GET /version | 返回服务、引擎、模型和推理运行时版本 |
| GET / | 中文测试页，由 ENABLE_WEB_UI 控制 |
| GET /docs、GET /openapi.json | 本地 Swagger UI 与接口定义，由 ENABLE_DOCS 控制，关闭 ReDoc |

应用为请求生成 UUID，响应头返回 `X-Request-ID`。业务 JSON 统一包含 `code`、英文 `message` 和 `data`。HTML、静态资源和 OpenAPI 定义保持各自原生格式。

### 输入与结果

直接发送文件字节，推荐 `application/octet-stream`，也支持对应图片媒体类型。按实际内容校验 PNG、JPEG、WebP、BMP 和静态 GIF。拒绝动态 GIF、SVG、PDF、表单、Base64、URL 和文件路径。文件名与声明的类型不能代替解码校验。

```json
{
  "code": 0,
  "message": "success",
  "data": {"text": "Hello123", "confidence": 0.9865, "elapsed_ms": 23}
}
```

- 单行结果保留原始大小写、空格及范围外字符。多行返回 1006，不拼接。检测框数量不能单独作为行数判据。
- 未检测到文字时仍返回 HTTP 200、业务码 0、空字符串和 0.0 分数。confidence 表示模型分数，不能替代整图准确率。
- elapsed_ms 用单调时钟计算，从服务端开始接收请求到生成结果，包含读取、校验、排队、解码和推理。客户端另测往返时延。

### 失败响应

```json
{"code": 1003, "message": "Image exceeds the size limit", "data": null}
```

| HTTP | 业务码 | 触发条件 |
|---|---|---|
| 400 | 1001 | 空请求体 |
| 415 | 1002 | 不支持的媒体类型、图片格式或动态 GIF |
| 413 | 1003 | 文件超过字节上限 |
| 413 | 1004 | 图片超过像素上限 |
| 422 | 1005 | 图片损坏，或文本伪装成图片导致解码失败 |
| 422 | 1006 | 多行布局，HTTP 422 为建议映射 |
| 503 | 2001 | 等待容量已满 |
| 503 | 2002 | 模型不可用 |
| 503 | 2003 | 请求超时 |
| 500 | 3001 | 引擎执行异常 |
| 500 | 9999 | 未知内部异常 |

只在服务端记录异常堆栈。入口层提前拒绝的请求可能不会经过应用异常处理，部署验证应区分入口拒绝与业务码 2001。

### 健康与版本

`/health` 正常返回 HTTP 200，示例中的 data 如下。服务不可用返回 HTTP 503。探活不占用推理许可，模型已加载不能证明当前推理一定能完成。

```json
{
  "status": "healthy",
  "model_loaded": true,
  "uptime_seconds": 86400,
  "active_requests": 1,
  "pending_requests": 2,
  "total_requests": 1024,
  "success_requests": 1020,
  "failed_requests": 4,
  "avg_elapsed_ms": 32.5
}
```

统计仅覆盖识别请求，进程重启清零。按请求最终响应计一次结果，超时任务稍后结束时不重复计数。成功代表处理完成，包括空结果。统计中不保存文字或图片。

`/version` 的 data 包含 version、engine、engine_version、model_version、runtime、runtime_version。服务版本来自 pyproject.toml，首版 0.1.0，遵循语义化版本。引擎和运行时读取已安装版本，模型标识应能追溯到实际加载的模型文件。

## 执行与资源控制

1. 单个 Uvicorn worker 启动时校验配置，在 lifespan 中加载一份模型并预热。失败则退出，正常启动后全进程共享。
2. HTTP 异步接收。流式累计请求字节并限制容量，不能只信任 Content-Length。解码前检查像素总量，避免大量并发请求同时展开图片。
3. 同一时间仅一个任务在线程池中解码和推理。最多等待 10 个任务，超过容量立即拒绝。健康检查无需排队。不自动重试。
4. 请求共享 3 秒时间预算。等待时超时即退出队列。推理中超时可先返回 2003，但执行许可由实际工作任务持有，直到线程结束。客户端断开也遵循同一原则。
5. 关闭时优雅停止。底层推理永久阻塞时需人工重启，systemd 的异常退出重启策略无法自动发现仍存活的阻塞进程。

## 配置与日志

环境变量优先于 .env，最后使用代码默认值。提供 .env.example，实际 .env 不入库。配置变更后重启。端口超出 1～65535、非法日志级别、非正文件限制或超时等错误应在启动时指出字段并退出。启动入口须将监听参数实际传给 Uvicorn。

| 配置 | 默认值 | 含义 |
|---|---|---|
| APP_HOST | 127.0.0.1 | 默认仅本机 |
| APP_PORT | 8000 | HTTP 端口 |
| LOG_LEVEL | INFO | DEBUG、INFO、WARNING、ERROR、CRITICAL |
| MAX_IMAGE_SIZE | 4194304 | 输入上限，单位字节 |
| MAX_IMAGE_PIXELS | 4000000 | 宽乘高的上限 |
| REQUEST_TIMEOUT | 3 | 请求预算，单位秒 |
| MAX_PENDING_REQUESTS | 10 | 等待位，不含执行中的任务 |
| ENABLE_WEB_UI | true | 测试页面 |
| ENABLE_DOCS | true | 离线文档及 OpenAPI |

标准库 logging 输出文本至标准输出，由 journald 收集。关闭 Uvicorn 重复访问日志。每个业务请求一条访问日志，包含时间、级别和 request_id、ip、method、path、status、code、size、elapsed_ms。禁止记录图片、识别结果、完整请求头。

- DEBUG 记录阶段耗时、配置加载及正常的非业务访问。
- INFO 记录启动、模型初始化和正常业务请求。
- WARNING 记录输入错误、过载、超时及超过 300 ms 的慢请求，慢请求标记 slow_request=true。
- ERROR 记录推理与内部错误。CRITICAL 记录无法启动的错误。

CPU、内存由操作系统监测，不引入 psutil 或独立监控服务。

## 版本发布与恢复

首选 Ubuntu 24.04 LTS，兼容目标为 Ubuntu 22.04 LTS 和 Debian 12。Rocky Linux 9 按需适配，暂不支持 Windows。服务无鉴权，只向获准的内网来源开放。默认回环地址需按部署环境调整。

```text
/opt/captcha/
├── current -> releases/0.2.0/
├── releases/
│   ├── 0.1.0/           上一可用版本，保留独立 .venv
│   └── 0.2.0/           新版本，含应用、静态资源、项目清单和 .venv
├── shared/.env
└── deploy.sh
/etc/systemd/system/captcha.service
```

目标发布流程如下。脚本交付前使用 README 中的原型启动方式。

1. 通过 make build 生成带版本号的 tar.gz。传到服务器解压后执行 `sudo bash deploy.sh`。服务器无需 Git。安装阶段允许联网，发布包不包含开发机虚拟环境。
2. 检查权限、系统、架构、可用空间和系统库。安装缺少的 uv、Python 3.12 及依赖。创建无登录和 sudo 权限的 captcha 运行用户，确保能访问解释器和模型。
3. 在新版本最终目录执行 `uv sync --frozen --no-dev`。仅首次初始化 shared/.env，升级保留配置。重复部署不得原地破坏当前可用环境。准备阶段失败时保持现有服务。
4. 注册并启用 systemd 单元。工作目录指向 current，从共享配置读取参数，使用版本内虚拟环境启动单个 worker。异常退出等待 5 秒重启，60 秒内最多启动 5 次，启动超时 30 秒，优雅停止超时 15 秒。
5. 记录旧目标，切换 current 后重启。检查 /health 与 /version，确认就绪且版本正确。失败时恢复旧链接并重启复验，报告部署失败。首次部署没有旧版本时明确报告失败并保留诊断日志。成功后只保留当前和上一可用版本。
6. 验证断网启动、图片推理、页面和 Swagger UI 均可用。确认旧版本仍能读取共享配置。

部署后通过 `systemctl status captcha` 查看状态，通过 `journalctl -u captcha -n 100` 或 `journalctl -u captcha -f` 查看日志。配置更新后执行 `sudo systemctl restart captcha`。

## 验收清单

以下项目均需在目标实现上验证。原型的单机测试不能替代发布验收。

### 功能与质量

- [ ] pytest + HTTPX2 覆盖五种允许的格式、空白图、单行与多行、范围外字符和错误码表的所有分支。断言 HTTP 状态、JSON、Request ID，检查异常未暴露堆栈。
- [ ] 配置覆盖顺序、非法值、功能开关、初始化失败、预热与真实模型推理通过测试。
- [ ] 模拟队列已满、排队超时、执行中超时和客户端断开。验证不会同时运行两个推理任务，计数与许可最终恢复。
- [ ] make check 通过 Ruff 格式与静态检查、Pyright、pytest 和 pytest-cov。项目整体覆盖率至少 85%，配置、图片和接口模块参考目标 90%，引擎封装 80%。排除第三方代码。
- [ ] 准确率以人工标注的代表性单行图片为基准。逐张严格比较整串文字，区分大小写，不删除空格。报告样本量、完全匹配数、空结果、失败数和模型版本。以全部有效标注样本为分母，单字符指标仅作辅助。先建立基线，暂不设通过百分比。
- [ ] 在目标系统验证首次安装、重复部署、保留配置、开机启动、异常重启、失败回滚及断网运行。

### 测试页面人工验收

浅色背景、蓝色主色、中文界面，桌面左右分栏（保留响应式 CSS，但本项目仅面向内部桌面电脑浏览器访问；手机端使用、移动端适配、移动端浏览器测试及手机截图不属于项目交付范围，后续页面验收仅针对桌面浏览器）。使用原生 HTML、CSS、JavaScript，无 Node.js 构建和外部 CDN。

- [ ] 支持选择、拖拽、粘贴、预览、清空与重新选择图片。
- [ ] 识别中显示加载状态并防止重复提交，失败时显示可理解的错误并允许再次操作。
- [ ] 等宽显示文字，展示模型置信度、耗时、服务状态、版本和文档入口，支持复制结果与查看完整 JSON。
- [ ] 断网刷新页面无外部资源请求。分别关闭页面和文档开关，确认两者独立生效。

### 性能与稳定性

使用 Python + HTTPX2 独立脚本执行 make benchmark。记录机器、版本、样本尺寸与格式、请求数、负载和预热方式。典型小图用于时延验收，大图单独验证边界。分别报告客户端往返时间与服务端 elapsed_ms，统计时列明超时和拒绝数。

| 指标 | 目标 |
|---|---|
| 稳定吞吐量、正常负载服务错误率 | ≥ 5 QPS、< 0.1% |
| 平均、P95、P99 响应时间 | ≤ 100 ms、≤ 300 ms、≤ 500 ms |
| 冷启动至健康就绪 | ≤ 5 秒 |
| 空闲 CPU、常驻内存、峰值内存 | < 1%、≤ 300 MB、≤ 512 MB |

- [ ] 5 QPS 持续 30 分钟。报告平均、P50、P95、P99、吞吐量、错误率及内存趋势。
- [ ] 10 QPS 突发 1 分钟，记录拒绝数，回到正常负载后无需人工干预。
- [ ] 空闲观察 30 分钟。全程无崩溃，预热后无持续内存增长或任务堆积。

## 实施顺序

按功能采用 TDD，先验证失败，再完成最小实现和重构。以下均为目标命令。

| 阶段 | 交付与检查 |
|---|---|
| 1. 文档和工程 | 三份文档、Python 3.12、uv 项目与锁文件、Makefile。make install、make dev、make run |
| 2. 核心模块 | 配置、图片处理、引擎和并发测试 |
| 3. API | 接口、统一错误、日志和统计，验证旧路径迁移 |
| 4. 前端 | 中文测试页、离线文档和资源许可 |
| 5. 发布 | make build、部署脚本、systemd 和回滚演练 |
| 6. 验收 | make check、make benchmark、页面验收、实测报告并更新 README |

开发依赖随 uv sync 安装。日常使用 make test、make lint、make format、make typecheck。性能与部署测试独立执行。验收记录应注明测试环境、实际结果和未完成项。
