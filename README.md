# Captcha OCR Service

面向内部项目的本地单行英文/数字图片文字识别服务。FastAPI 接收图片文件的原始字节，RapidOCR 通过 ONNX Runtime 在 CPU 上推理。模型与 Swagger UI 均随项目本地提供，运行时无需访问外部网络。

**0.1.0 应用代码、测试页、离线文档与发布脚本已就绪。** 阶段进度与未验证项见[开发与验收进度](docs/development.md)，设计基线见[架构与验收标准](docs/architecture.md)。

| 接口 / 路径 | 说明 |
|---|---|
| `POST /api/v1/ocr` | 单图同步识别，替代已移除的原型 `/ocr` |
| `GET /health` | 不排队的健康检查与进程内统计（就绪 200，未就绪 503） |
| `GET /version` | 返回服务、引擎、模型与运行时版本信息 |
| `GET /` | 原生中文测试页（由 `ENABLE_WEB_UI` 控制，仅面向内部桌面浏览器） |
| `GET /docs`、`GET /openapi.json` | 离线 Swagger UI 与 OpenAPI 定义（由 `ENABLE_DOCS` 控制，ReDoc 禁用） |

## 本地启动

在 macOS 或 Linux 安装 `uv` 和 `make`，在项目根目录执行：

```sh
make install
make dev
```

开发模式支持热重载。单进程运行请先停止开发服务，再执行 `make run`。无 `make` 时可执行：

```sh
uv sync --locked
uv run --locked python -m app.main
```

启动参数读取 `.env` 或进程环境变量（`APP_HOST`、`APP_PORT`、`LOG_LEVEL`）。配置模板见 [.env.example](.env.example)。

## 调用示例

健康检查与版本查询：

```sh
curl -sS http://127.0.0.1:8000/health
curl -sS http://127.0.0.1:8000/version
```

提交图片原始字节（支持 PNG、JPEG、WebP、BMP、静态 GIF；不要使用表单、JSON 或 Base64）：

```sh
curl -sS -i -H 'Content-Type: application/octet-stream' \
  --data-binary @sample.png http://127.0.0.1:8000/api/v1/ocr
```

成功响应示例（每个响应均返回 UUID `X-Request-ID` 响应头）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "text": "Hello123",
    "confidence": 0.9865,
    "elapsed_ms": 23
  }
}
```

空白图返回 HTTP 200、`code: 0`、`text: ""`、`confidence: 0.0`。单行结果保留大小写、空格和范围外字符；多行返回 HTTP 422 与业务码 `1006`。

### 业务错误码

| HTTP | 业务码 | 说明 |
|---|---|---|
| 400 | 1001 | 空请求体 |
| 415 | 1002 | 不支持的媒体类型、图片格式或动态 GIF |
| 413 | 1003 | 文件超过 `MAX_IMAGE_SIZE`（默认 4 MiB） |
| 413 | 1004 | 图片超过 `MAX_IMAGE_PIXELS`（默认 400 万）或单边超过 4096 |
| 422 | 1005 | 图片损坏、截断或非图片伪装 |
| 422 | 1006 | 多行布局（不支持拼接） |
| 503 | 2001 | 等待队列已满 |
| 503 | 2002 | 模型不可用 |
| 503 | 2003 | 上传、排队或执行超时 |
| 500 | 3001 | 引擎执行异常 |
| 500 | 9999 | 未知内部异常 |

## 开发与检查命令

| 命令 | 用途 |
|---|---|
| `make install` | 按 `uv.lock` 同步环境 |
| `make dev` | 启动热重载开发服务 |
| `make run` | 启动单 worker 服务 |
| `make format` | 使用 Ruff 格式化代码 |
| `make lint` | Ruff 格式与静态检查 |
| `make typecheck` | Pyright 类型检查 |
| `make test` | 运行 pytest 并检查 85% 覆盖率门槛 |
| `make check` | 依次执行 `lint`、`typecheck`、`test` |
| `make build` | 在 `dist/` 构建版本化源码发布包 |
| `make benchmark` | 使用 `BENCH_URL`（默认 `http://127.0.0.1:8000`）运行压测脚本 |

## 独立压测环境与性能压测

生产环境使用 `uv sync --frozen --no-dev` 部署，且生产发布包不包含 `scripts/benchmark.py` 或测试图片。压测脚本仅依赖独立依赖组 `benchmark`（`httpx2` 与 `Pillow`），无需安装 OCR 引擎、ONNX Runtime 或 OpenCV。

### 1. 准备独立压测目录（要求 Python 3.12 与 uv）

将以下 4 个文件复制到独立压测机或单独目录：

- `pyproject.toml`
- `uv.lock`
- `.python-version`
- `scripts/benchmark.py`

按锁文件创建独立压测虚拟环境 `.venv-bench`（不依赖、不污染生产 `.venv`）：

```sh
UV_PROJECT_ENVIRONMENT=.venv-bench uv sync --locked --only-group benchmark
.venv-bench/bin/python scripts/benchmark.py --help
```

确认压测环境未依赖生产虚拟环境（`httpx2` 与 `PIL` 可导入，推理依赖不存在）：

```sh
.venv-bench/bin/python -c "import httpx2, PIL, importlib.util as u; assert u.find_spec('rapidocr_onnxruntime') is None and u.find_spec('onnxruntime') is None; print('Isolated benchmark env OK')"
```

### 2. 执行压测（本机与远程、四种模式与报告输出）

默认连接 `http://127.0.0.1:8000`；可通过 `BENCH_URL` 环境变量或 `--url` 参数指定远程服务地址（`--url` 优先），通过 `--output` 保存 JSON 报告：

```sh
# 开发环境快捷执行（默认完整模式输出至 dist/benchmark-report.json）
make benchmark
BENCH_URL=http://192.168.1.10:8000 make benchmark

# 独立压测环境四种模式（快速冒烟示例）
export BENCH_URL="http://127.0.0.1:8000"
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode warmup --warmup-requests 3 --output dist/bench-warmup.json
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode normal --rate 5 --duration 15 --output dist/bench-normal.json
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode burst --rate 10 --duration 5 --output dist/bench-burst.json
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode idle --duration 5 --output dist/bench-idle.json

# 正式架构验收长压测（2 核 2 GB Linux 目标机：预热 + 5 QPS×30min + 10 QPS×1min + 空闲 30min）
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode all --output dist/benchmark-report.json
```

## Linux 部署与回滚

目标环境为 Ubuntu 24.04 LTS x86_64。准备 Python 3、curl、systemd 和 OpenCV 所需的 libGL、GLib。首次安装依赖需要联网。服务无鉴权，默认仅监听回环地址，开放内网访问时请限制来源。

1. 在开发机运行 `make build`，将 `dist/captcha-0.1.0.tar.gz` 上传到目标主机。在安装目录之外、运行账户不可写的新目录中解压，核对发布包摘要。
2. 进入解压后的 `captcha-0.1.0` 目录，执行 `sudo bash scripts/deploy.sh`。首次部署创建运行账户、初始化 `/opt/captcha/shared/.env` 并启用开机自启。后续升级保留配置和自启策略。
3. 脚本在独立版本目录安装生产依赖，切换 `current` 并重启，检查 `/health` 和 `/version`。升级失败时恢复旧链接及服务单元，清除启动限流后重启并复验旧版本。部署失败时命令返回非零，查看输出确认回滚结果。
4. 配置变更后执行 `sudo systemctl restart captcha`。用 `systemctl status captcha`、`systemctl is-enabled captcha` 和 `journalctl -u captcha -n 100` 核对运行状态、自启策略及日志。

### 首次迁移历史版本

如果当前版本目录由 root 持有，使用常规部署命令。若历史版本由服务运行账户持有且没有 `.deploy-verified` 标记，从新发布包的解压目录执行以下一次性迁移命令。

```sh
sudo bash scripts/deploy.sh --migrate-legacy
```

自定义部署需沿用原有 `--install-root`、`--service-name`、`--user` 和 `--group`。脚本核对目录归属、服务单元、运行状态、健康和版本。校验失败时停止部署，先排查实际服务和目录权限。迁移使用新发布包重建环境，保留旧目录用于回滚，不在运行账户持有的旧目录中写标记或改变权限。迁移成功后恢复使用常规部署命令。
