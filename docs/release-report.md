# 0.1.0 发布、部署与性能验证报告

**状态：部分验证（脚本与离线打包已验证，目标 Linux 部署与性能压测未验证）**

- **负责人**：子 Agent E（发布、性能与恢复演练）
- **当前阶段**：Phase 5（发布脚本准备与离线检查）
- **测试时间**：2026-12-30
- **当前环境**：macOS ARM64 (`Darwin 27.3.0 arm64`)、`Python 3.12.16`、`uv 0.14.0`、`bsdtar 3.5.3`、`httpx2 2.18.4`
- **目标环境（未接入）**：Linux x86_64、2 核 CPU、2 GB 内存、至少 5 GB 可用磁盘

---

## 1. 脚本设计与交付清单

| 文件路径 | 职责 | 关键设计 |
|---|---|---|
| `scripts/build.sh` | 版本化源码发布包构建 | 从 `pyproject.toml` 解析版本号（不写死 `0.1.0`），输出 `dist/captcha-<version>.tar.gz`；使用 `COPYFILE_DISABLE=1` 及 bsdtar `--no-xattrs --no-mac-metadata` 兼容 macOS 与 GNU tar；排除 `.env`、`.venv*`、`.uv-cache`、`.python`、`.git`、`__pycache__`、测试缓存、覆盖率文件、`dist/`、`tests/`、`test_*.py`、凭据文件及非 `static/` 下的测试图片。 |
| `scripts/captcha.service` | systemd 单元模板 | 使用 `__SERVICE_NAME__`、`__RUN_USER__`、`__RUN_GROUP__`、`__INSTALL_ROOT__` 占位符，由 `scripts/deploy.sh` 通过 `python3` 安全渲染（避免 `sed` 分隔符注入），默认值为 `/opt/captcha`、`captcha`、`captcha`、`captcha`。保持单 worker、`--no-access-log`、`--limit-concurrency 32`、`Restart=on-failure`、`RestartSec=5`、`StartLimitIntervalSec=60`、`StartLimitBurst=5`、`TimeoutStartSec=30`、`TimeoutStopSec=15`、`NoNewPrivileges=true`、`PrivateTmp=true`。 |
| `scripts/deploy.sh` | 可重复部署、权限隔离与自动回滚 | 检查 root、Linux、架构、磁盘与 `libGL`/`libglib-2.0` 动态库；严格校验 `--install-root`、`--user`、`--group`、`--service-name`、`--service-path` 参数；在修改任何现有服务或配置前严格区分 6 种部署状态（校验 `current` 软链指向 `releases/` 直接子目录、必要运行文件与权限完整且无软链逃逸；对无 `.deploy-verified` 的历史旧版进一步校验 systemd 单元路径归属、`is-active` 运行状态及实时 `/health`、`/version` JSON 后安全迁移验证标记，无法确认时保持现状并立即中止）；以 root 执行 `uv sync --frozen --no-dev` 后将版本目录设为 `root:<group>` 只读（目录 `0755`、文件 `0644`、可执行文件 `0755`）；将受信任的 `deploy.sh` 与渲染后的单元保存在 `${INSTALL_ROOT}/admin/`（`root:root 0755`），单元备份保存在 `admin/backups/`（`root:root 0700`）；仅在 `/health`（JSON `code == 0` 且 `status == "healthy"`）与 `/version` 双通过后写入 root 只读验证标记 `.deploy-verified` 与 `state/verified-version`；回滚时恢复 `current` 与旧单元、`daemon-reload`、保留原自启 `enable` 状态、`reset-failed`、`restart` 并双重校验 `/health` 与 `/version`；仅真正的首次安装失败时停止并 disable 服务、移除错误 `current` 软链并保留 `shared/.env` 与日志。 |
| `scripts/benchmark.py` | 可重复 HTTP 压测脚本 | 基于 `httpx2.AsyncClient` 与 Pillow 本地合成单行英文数字 PNG（也支持 `--image`）；支持 `BENCH_URL` 环境变量与 `--url` 参数（`--url` 优先）；缺少 `httpx2` 或 `PIL`（Pillow）时统一给出 `--only-group benchmark` 独立压测环境安装提示；分开统计客户端 RTT 与服务端 `elapsed_ms`。无任何模拟通过数据。 |

---

## 2. 建议接入 `Makefile` 的命令

主 Agent 可在 `Makefile` 中新增以下目标（保持与现有 `UV`、`RUN` 变量风格一致）：

```makefile
.PHONY: build benchmark

build:
	bash scripts/build.sh

benchmark:
	$(RUN) python scripts/benchmark.py --url http://127.0.0.1:8000 --mode all --output dist/benchmark-report.json
```

---

## 3. 已执行的离线检查与打包验证

### 3.1 语法、静态检查与类型检查

| 命令 | 结果 |
|---|---|
| `bash -n scripts/build.sh` | 通过（exit 0） |
| `bash -n scripts/deploy.sh` | 通过（exit 0） |
| `.venv/bin/ruff format --check scripts/benchmark.py` | 格式化后通过（exit 0） |
| `.venv/bin/ruff check scripts/benchmark.py` | 通过（`All checks passed!`） |
| `.venv/bin/pyright --pythonpath .venv/bin/python scripts/benchmark.py` | 通过（`0 errors, 0 warnings, 0 informations`） |
| `.venv/bin/python scripts/benchmark.py --help` | 通过（exit 0） |
| 本地图片合成与分位数计算冒烟检查 | 通过（`benchmark unit smoke OK`） |

### 3.2 源码打包验证（Phase 5 阶段快照）

执行 `bash scripts/build.sh` 的实际输出摘要：

- **产物路径**：`dist/captcha-0.1.0.tar.gz`
- **版本号**：`0.1.0`
- **包大小**：`32K`（`32238 bytes`）
- **SHA-256**：`54e54567a21715bf10218f180b6d2e296d9859b1c4f25c936de94f56530a7d5d`
- **条目数**：11
- **包含内容**：
  - `pyproject.toml`、`uv.lock`、`.python-version`、`.env.example`、`README.md`
  - `scripts/deploy.sh`、`scripts/captcha.service`
  - `app/`（含当前已创建的 `app/__init__.py`）
- **说明**：执行本次打包时 `app/` 与 `static/` 仍在并行开发中（脚本已正确跳过尚不存在的 `static/` 并给出警告）。待 Phase 6 所有代码与离线静态资源就绪后，需由主 Agent 重新执行 `make build` 生成最终发布包并复核清单。
- **排除规则确认**：包内不含 `.env`、`.venv`、`.uv-cache`、`.python`、`.git`、`__pycache__`、`.pytest_cache`、`.ruff_cache`、`.coverage`、`dist`、`tests/`、`test_main.py`。生产发布包保持精简，**不包含** `scripts/benchmark.py`（压测脚本需从源码仓库单独上传或执行）。

---

## 4. 目标 Linux 部署与回滚操作步骤

> [!IMPORTANT]
> 当前开发机为 macOS ARM64，**未实际执行** `sudo bash scripts/deploy.sh`。以下步骤供隔离的 Linux 测试机（首选 Ubuntu 24.04 LTS）执行。

### 4.1 首次部署 / 常规升级

```sh
# 1. 在开发机生成版本包
make build

# 2. 上传到目标 Linux 并解压
scp dist/captcha-0.1.0.tar.gz <user>@<linux-host>:/tmp/
ssh <user>@<linux-host>
cd /tmp && tar -xzf captcha-0.1.0.tar.gz
cd captcha-0.1.0

# 3. 执行部署（首次会初始化 /opt/captcha/shared/.env，升级会保留原配置）
sudo bash scripts/deploy.sh

# 4. 如需修改监听地址或参数，编辑共享配置并重启
sudo vim /opt/captcha/shared/.env
sudo systemctl restart captcha

# 5. 查看运行状态与日志
systemctl status captcha
journalctl -u captcha -n 100
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/version
```

### 4.2 故障与回滚演练清单

在隔离 Linux 虚拟机中按以下场景演练：

1. **重复部署同一版本**：再次运行 `sudo bash scripts/deploy.sh`，确认生成独立版本目录，现有服务不中断，`/opt/captcha/shared/.env` 未被覆盖。
2. **模拟依赖安装失败**：临时断网或制造无效锁文件执行部署，确认脚本在切换 `current` 前中止，旧服务仍保持 `healthy`。
3. **模拟切换后探活失败**：注入错误端口或无法启动的变更后运行部署，确认脚本自动将 `/opt/captcha/current` 恢复至上一可用版本、重启服务并验证 `/health` 返回 HTTP 200，同时以非零码报告部署失败。
4. **断网启动与开机自启**：断开外网执行 `sudo reboot` 或 `sudo systemctl restart captcha`，确认服务在无外网环境下可加载随包模型并就绪。

---

## 5. 独立压测环境与压测命令参考

生产发布包 `dist/captcha-<version>.tar.gz` 默认精简且使用 `--no-dev` 安装，**不包含** `scripts/benchmark.py`、测试图片或 `httpx2`。项目在 `pyproject.toml` 中专门定义了轻量级压测依赖组 `[dependency-groups].benchmark`（仅含 `httpx2` 与 `pillow==13.0.0`），无需依赖生产 `.venv`，也不会安装重型推理依赖或开发检查工具。

### 5.1 准备独立压测环境（可复现）

**环境要求**：`Python 3.12`（`>=3.12,<3.13`）与 `uv`（若系统未预装 Python 3.12，`uv` 可在联网同步时按 `.python-version` 自动获取）。

在独立压测机或任意单独目录中，仅需复制以下 **4 个文件**（保持 `scripts/benchmark.py` 的相对子目录结构）：

- `pyproject.toml`
- `uv.lock`
- `.python-version`
- `scripts/benchmark.py`

按锁文件创建独立压测虚拟环境 `.venv-bench`（不会污染生产环境 `.venv`）：

```sh
UV_PROJECT_ENVIRONMENT=.venv-bench uv sync --locked --only-group benchmark
```

### 5.2 验证压测环境轻量化隔离

执行以下命令，确认 `.venv-bench` 仅安装了轻量压测客户端依赖（`httpx2` + `Pillow`），且**未安装**任何重型 OCR 推理包（`rapidocr_onnxruntime`、`onnxruntime`、`cv2` 导入均不存在）：

```sh
.venv-bench/bin/python -c '
import importlib.util
assert importlib.util.find_spec("httpx2") is not None, "missing httpx2"
assert importlib.util.find_spec("PIL") is not None, "missing Pillow"
for heavy_pkg in ("rapidocr_onnxruntime", "onnxruntime", "cv2"):
    assert importlib.util.find_spec(heavy_pkg) is None, f"unexpected {heavy_pkg}"
print("benchmark env verified: httpx2 + Pillow only, no heavy OCR runtime packages")
'
```

### 5.3 目标地址指定方式（本机默认与远程服务）

脚本默认请求本机 `http://127.0.0.1:8000`，可通过环境变量 `BENCH_URL` 或命令行 `--url` 指向远程服务（`--url` 优先级高于 `BENCH_URL`）：

```sh
# 1. 默认压测本机服务（http://127.0.0.1:8000）
.venv-bench/bin/python scripts/benchmark.py --mode warmup --warmup-requests 10

# 2. 通过环境变量 BENCH_URL 指定远程服务
BENCH_URL="http://10.0.0.12:8000" .venv-bench/bin/python scripts/benchmark.py --mode normal --rate 5 --duration 30

# 3. 通过 --url 参数指定远程服务（覆盖 BENCH_URL）
.venv-bench/bin/python scripts/benchmark.py --url http://10.0.0.12:8000 --mode normal --rate 5 --duration 30
```

### 5.4 四种压测模式命令与报告输出

`--duration` 与 `--rate` 仅支持单模式（`normal` / `burst` / `idle`），避免 `--mode all` 意外触发超长运行。通过 `--output <path>` 将包含环境信息、样本元数据、服务版本、前后 `/health` 快照及客户端 RTT / 服务端 `elapsed_ms` 分位统计的 JSON 报告保存到指定路径（例如 `dist/` 目录）：

```sh
export BENCH_URL="http://127.0.0.1:8000"  # 远程压测时改为 http://<host>:8000

# 一、开发短测 / 快速冒烟（验证脚本与链路连通，不代表最终 30 分钟验收）
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode warmup --warmup-requests 5 --output dist/smoke-warmup.json
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode normal --rate 5 --duration 15 --output dist/smoke-normal.json
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode burst --rate 10 --duration 10 --output dist/smoke-burst.json
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode idle --duration 15 --output dist/smoke-idle.json

# 二、正式长测 / 架构验收命令（2 核 2 GB Linux 目标机，报告保存至 dist/bench-*.json）
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode warmup --warmup-requests 10 --output dist/bench-warmup.json
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode normal --rate 5 --duration 1800 --output dist/bench-normal.json
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode burst --rate 10 --duration 60 --output dist/bench-burst.json
.venv-bench/bin/python scripts/benchmark.py --url "${BENCH_URL}" --mode idle --duration 1800 --output dist/bench-idle.json
```

> 若在未同步 `benchmark` 依赖组的 Python 环境中直接执行 `scripts/benchmark.py`（缺少 `httpx2` 或 `PIL`），脚本会打印 `UV_PROJECT_ENVIRONMENT=.venv-bench uv sync --locked --only-group benchmark` 安装提示并以非零退出码终止。

---

## 6. 未验证项

| 项目 | 原因 | 所需环境 | 下一步验证命令 |
|---|---|---|---|
| `scripts/deploy.sh` 实际执行与首次安装 | 当前为 macOS ARM64 开发机，禁止在开发机修改系统服务 | 隔离的 Ubuntu 24.04 LTS（2 核 2 GB，x86_64） | `sudo bash scripts/deploy.sh` |
| `scripts/captcha.service` 注册、自启、崩溃重启与优雅停止 | 无 Linux systemd 环境 | 同上 | `systemctl status captcha`、`journalctl -u captcha -n 100` |
| 重复部署、配置保留、依赖失败与探活失败自动回滚 | 无隔离 Linux 虚拟机 | 同上 | 见第 4.2 节演练清单 |
| 断网启动与离线模型加载 | 无隔离 Linux 虚拟机 | 同上 | 断网后 `sudo systemctl restart captcha && curl -fsS http://127.0.0.1:8000/health` |
| 5 QPS 持续 30 分钟、10 QPS 突发 1 分钟、空闲 30 分钟与 CPU/内存趋势 | 缺少目标 2 核 2 GB Linux 且 Phase 3 v1 接口尚未就绪 | 隔离 Linux + 已部署的 0.1.0 服务 | 见第 5 节完整压测命令（结合 `ps`/`systemctl status`/系统监控记录 RSS 与 CPU） |
| 最终发布包内容核验（含完整 `app/` 与 `static/`） | 编写报告时 `app/` 与 `static/` 尚在并行开发中 | 主 Agent 完成 Phase 3 & Phase 4 后 | `make build && tar -tzf dist/captcha-0.1.0.tar.gz` |
