# 中文测试页与离线文档报告（Phase 4）

- **角色**：D · 前端与离线文档
- **测试时间**：2026-12-30
- **当前环境**：macOS ARM64 (`Darwin 27.3.0 arm64`)，无 Node.js 运行时（`node not found`），沙箱内无真实浏览器与运行中服务。
- **验证状态**：**部分验证（静态检查已通过；浏览器交互、开关组合与断网实测待验证）**

## 1. 页面结构与视觉设计

采用原生 HTML5、CSS3、ES2020 JavaScript 实现，无 Node.js 构建工具，无外部 CDN、字体或图片依赖。

| 文件 | 大小 | 职责 |
|---|---|---|
| [index.html](../static/index.html) | ~8.7 KB | 浅色中文测试页结构：顶栏状态/版本/文档入口、双栏工作区、底部运行时信息条 |
| [style.css](../static/style.css) | ~14 KB | 浅色背景（`#f3f6fb`）与蓝色主色（`#1d63dc`）、等宽结果显示、响应式布局与 `[hidden]` 规则 |
| [app.js](../static/app.js) | ~21 KB | 图片输入与预览、原始字节直传、并发防重/取消、错误处理、复制降级、状态/版本/文档探测 |

布局响应规则（**项目范围说明**：本项目仅用于内部电脑桌面浏览器访问，无手机端使用需求；移动端适配、手机端浏览器测试及手机端截图不属于当前项目交付范围，后续页面验收仅针对桌面浏览器；现有已正常工作的响应式 CSS 予以保留）：
- 桌面端（`> 860px`，唯一交付与验收范围）：左右等宽双栏（左：图片输入与预览；右：识别结果、指标、错误与 JSON）。
- 窄屏 / 小窗口（`<= 860px` / `<= 520px`，仅保留现有响应式 CSS，不作为交付验收项）：工作区自动切换为单列上下排列。

## 2. 交互实现与健壮性

- **输入方式**：支持点击选择（`<input type="file">` + `dropZone` 键盘回车/空格触发）、拖拽上传（`dragenter`/`dragover`/`dragleave`/`drop`）、剪贴板粘贴（全局 `paste` 事件，优先提取 `image/*` 项）。
- **本地预览与元信息**：使用 `URL.createObjectURL(file)` 生成本地预览并在更换/清空/卸载时 `URL.revokeObjectURL` 释放；展示文件名、MIME 类型、字节大小（自动换算 B/KB/MB）以及实际像素尺寸（`naturalWidth × naturalHeight`）。对非图片声明类型或无 MIME 类型给出温和提示，交由服务端按实际字节严格校验。
- **清空与重新选择**：选择图片后按钮文案切换为「重新选择」，「清空」按钮重置文件、预览、结果区、错误区和 JSON 面板，并取消进行中的请求。
- **原始字节直传**：通过同源 `fetch("/api/v1/ocr", { method: "POST", headers: { "Content-Type": file.type || "application/octet-stream" }, body: file })` 发送原始字节，不使用 `FormData` 或 Base64。
- **防重复提交与防乱序覆盖**：
  - 提交期间设置 `isSubmitting = true`，禁用「开始识别」按钮并显示加载动画。
  - 每次提交递增 `requestSeq` 并绑定独立 `AbortController`；用户更换图片、清空或卸载页面时主动 `abort()` 上一次请求，并在响应/异常返回时校验 `seq === requestSeq`，避免旧响应覆盖新图片状态。
- **成功结果与空结果**：
  - 以等宽字体（`--font-mono`）按纯文本显示 `data.text`，保留大小写和空格。
  - 展示模型置信度（百分比 + 4 位小数）、服务端 `elapsed_ms`、客户端往返耗时（`performance.now()` 差值）以及响应头 `X-Request-ID`。
  - 当 `data.text === ""` 时，展示非错误风格的友好提示「未检测到文字」，并禁用复制按钮。
- **失败处理**：
  - 覆盖业务错误码 `1001`～`1006`、`2001`～`2003`、`3001`、`9999` 的中文说明。
  - 同步展示 HTTP 状态码、业务错误码、服务端原始英文 `message` 及客户端往返耗时，允许用户直接重试或更换图片。
- **一键复制**：优先调用 `navigator.clipboard.writeText`，不可用或失败时降级到离屏 `<textarea>` + `document.execCommand("copy")`，并显示短暂的成功/失败提示。
- **完整 JSON 折叠查看**：使用原生 `<details>` 折叠面板，通过 `JSON.stringify(payload, null, 2)` 格式化并以 `textContent` 写入 `<pre>`。
- **启动状态探测**：页面加载时并行请求同源 `GET /health`、`GET /version`，并探测 `/docs`（`HEAD`，若返回 `405` 则回退 `GET`）。若 `/docs` 不可用（如 `ENABLE_DOCS=false` 返回 `404`），自动隐藏入口链接并显示「文档未启用」。

## 3. 安全与防 XSS 措施

- **零危险 DOM 注入**：`static/app.js` 全程仅使用 `textContent` 写入模型输出、错误消息、文件名、Request ID 和完整 JSON；不使用 `innerHTML`、`outerHTML`、`insertAdjacentHTML`、`document.write`、`eval` 或 `new Function`。
- **零外部请求**：HTML、CSS、JS 中不包含任何 `http://` 或 `https://` 外部资源链接；预览使用本地 `blob:` URL，接口调用均为同源相对路径。
- **链接属性**：离线文档新窗口链接携带 `rel="noopener noreferrer"`。
- **无敏感日志**：前端未输出图片字节、识别文字到 `console`。

## 4. 离线 Swagger UI 资源

已由主 Agent 下载并放置于 `static/swagger/`：

| 文件 | 大小 | 说明 |
|---|---|---|
| `static/swagger/swagger-ui-bundle.js` | 1.7 MB | 官方 `swagger-ui-dist@5.36.0` 脚本 |
| `static/swagger/swagger-ui.css` | 201 KB | 官方 `swagger-ui-dist@5.36.0` 样式 |
| `static/swagger/LICENSE` | 11 KB | Apache-2.0 许可证文本 |
| `static/swagger/package.json` | 559 B | 来源元数据（`name: swagger-ui-dist`, `version: 5.36.0`, `license: Apache-2.0`） |

## 5. 向后端（B）提交的挂载路径与开关约定

| 路径 | 行为与开关要求 |
|---|---|
| `GET /` | 当 `ENABLE_WEB_UI=true` 时返回 `static/index.html`（`text/html; charset=utf-8`）；为 `false` 时返回 `404` |
| `/static/*` | 挂载 `static/` 静态目录（`index.html` 引用 `/static/style.css`、`/static/app.js`） |
| `/static/swagger/*` | 离线 Swagger UI 资源目录（供 `/docs` 页面同源引用） |
| `GET /docs` | 当 `ENABLE_DOCS=true` 时返回使用本地 `/static/swagger/swagger-ui-bundle.js` 与 `/static/swagger/swagger-ui.css` 的 Swagger UI HTML，关闭 ReDoc（`redoc_url=None`）；为 `false` 时返回 `404` |
| `GET /openapi.json` | 受 `ENABLE_DOCS` 控制，开启时提供 OpenAPI 定义，关闭时返回 `404` |
| `GET /health` | 探活与状态统计，返回 JSON `{ code, message, data }` |
| `GET /version` | 返回服务、引擎、模型和运行时版本 JSON `{ code, message, data }` |
| `POST /api/v1/ocr` | 接收原始图片字节并返回 JSON `{ code, message, data }` 与 `X-Request-ID` 响应头 |

> 注：前端页面启动时通过同源 `HEAD /docs`（405 回退 `GET /docs`）探测文档开关状态；当 `ENABLE_WEB_UI=true` 且 `ENABLE_DOCS=false` 时，测试页会自动隐藏文档链接并提示「文档未启用」。

## 6. 静态自检结果

2026-12-30 执行静态检查：

1. **外部 URL 扫描**（`static/index.html`、`static/style.css`、`static/app.js`）：`0` 条 `http://` / `https://` 命中。
2. **危险 DOM 写入扫描**（`static/app.js`）：`innerHTML`、`outerHTML`、`insertAdjacentHTML`、`document.write`、`eval(`、`new Function` 均 `0` 命中。
3. **HTML/JS 元素 ID 交叉核对**：`index.html` 定义 47 个 ID，`app.js` 引用 45 个 ID，缺失 `0` 个。
4. **JavaScript 语法检查**：本机未安装 `node`，`node --check static/app.js` **未运行**。

## 7. 桌面浏览器验收记录与范围说明

> **项目范围说明**：本项目仅用于内部电脑桌面浏览器访问。无手机端使用需求、无移动端适配需求、无手机端浏览器测试需求、无手机端截图交付需求。现有已正常工作的响应式 CSS 保留不删，后续页面验收仅针对桌面浏览器。

Codex 独立验收已在 Chromium 151 完成真实浏览器验证（见 `dist/acceptance-0.1.0.md` 与 `dist/recheck/report.md`）：

- [x] 桌面视口左右分栏显示正常，浅色背景与蓝色主色视觉清晰，无横向溢出。
- [x] 点击选择、拖拽、剪贴板粘贴、清空与重新选择（含 `A → B → C → A` 重选同一路径文件，逐字节一致，FIX-006 通过）均正常。
- [x] 识别中显示加载态且拦截重复点击；请求中切换图片或清空不会导致旧响应覆盖新状态。
- [x] 正常单行图片识别成功、空白图提示、错误码（如 1005）恢复重试、一键复制、折叠/展开完整 JSON 均验证通过。
- [x] `ENABLE_WEB_UI` 与 `ENABLE_DOCS` 四种开关组合独立生效（自动化验收测试覆盖）。
- [x] 禁用 HTTP 缓存并拦截外部请求重新加载 `/` 与 `/docs`，确认零外部请求、文档展示 3 个操作。

## 8. 独立验收缺陷修复记录（FIX-006 / FIX-007）

- **修复时间**：2026-12-30
- **修改范围**：仅 `static/app.js`、`static/style.css`、`docs/ui-report.md`（未修改 `static/index.html` 及后端/脚本/测试文件）
- **验证状态**：**静态自检已通过；真实浏览器 7 视口截图与交互复验待主 Agent 在后端修复完成后统一执行**

### FIX-006 (P2)：图片重新选择可能提交错误文件

- **根因**：此前通过 `currentFile` 维护当前文件，但在 `change` 事件、拖拽、粘贴后未重置原生 `fileInput.value`。当用户执行「选择 A → 拖放 B → 粘贴 C → 再选同一路径 A」时，原生 `<input type="file">` 认为值未变化而不触发 `change`，导致预览和实际提交仍停留在 C。
- **修复**（`static/app.js`）：
  1. 将状态变量统一命名为 `selectedFile`，所有预览、按钮启用态和 `POST /api/v1/ocr` 请求体均以 `selectedFile` 为唯一来源，不再依赖 `fileInput.files`。
  2. 在 `fileInput` 的 `change` 处理器（`finally` 块）、`applySelectedFile()`（覆盖拖拽与粘贴）以及 `clearSelection()` 中均立即重置 `elements.fileInput.value = ""`，确保 A → B → C → A、连续选择同一文件、清空后重选原文件都能触发 `change` 并更新预览、元信息、`URL.revokeObjectURL` 与提交载荷。
  3. 用户打开文件选择器后点击“取消”（`change` 未触发或 `files.length === 0`）时，不调用 `applySelectedFile()`，不清空已有的 `selectedFile`。
  4. 保留 `requestSeq` + `AbortController`，并在 `submitImage()` 中将当前 `selectedFile` 固定到局部变量 `fileToSubmit` 后发送。

### FIX-007 (P2)：手机窄屏出现横向溢出

- **根因**：响应式断点 `@media (max-width: 860px)` / `@media (max-width: 520px)` 中使用了 `1fr`（等价于 `minmax(auto, 1fr)`），且 `.panel`、`.result-content`、`.json-details`、`.error-details` 等 Grid/Flex 容器与子项缺少 `min-width: 0; max-width: 100%;`，同时 `.request-id` 使用了 `white-space: nowrap`，导致成功结果渲染后 320px/360px/375px 视口被撑至 382px。
- **修复**（`static/style.css`）：
  1. 将响应式单列规则全部改为 `minmax(0, 1fr)`（覆盖 `.workspace-grid`、`.metrics-grid`、`.file-meta`、`.service-info-bar`、`.error-details`）。
  2. 为 `.header-inner`、`.brand`、`.brand-text`、`.header-status`、`.page-main`、`.workspace-grid`、`.panel`、`.panel-header`、`.drop-zone`、`.empty-prompt`、`.preview-container`、`.preview-frame`、`.file-meta`、`.meta-row`、`.action-bar`、`.result-content`、`.result-text-header`、`.copy-group`、`.ocr-text-box`、`.ocr-text-value`、`.metrics-grid`、`.metric-card`、`.error-details`、`.json-details`、`.service-info-bar`、`.info-item` 等补齐 `min-width: 0` / `max-width: 100%`。
  3. 为 `.request-id`、`.meta-row dd`、`.info-value`、`.ocr-text-value`、`.metric-card dd`、`.error-title`、`.error-hint`、`.error-details dd`、`.error-retry-tip`、`.tech-note` / `code` 等长文本添加 `overflow-wrap: anywhere; word-break: break-word;`，移除 `.request-id` 的 `white-space: nowrap`。
  4. 为 `.json-output` 设置 `max-width: 100%; overflow-x: auto; overflow-y: auto;`，允许长 JSON 在 `<pre>` 内部横向滚动。未使用 `body { overflow-x: hidden }` 掩盖布局问题。

### 本次修复后静态自检

- 外部 URL 扫描（`index.html`、`style.css`、`app.js`）：`0` 条 `http://` / `https://` 命中。
- 危险 DOM / 执行扫描（`app.js`）：`0` 命中。
- HTML / JS ID 交叉核对：`index.html` 定义 47 个 ID，`app.js` 引用 45 个 ID，`missing=[]`。
- CSS `overflow-x: hidden` 检查：`False`。
- `app.js` `currentFile` 残留：`False`；`selectedFile` 引用 `5` 处；`elements.fileInput.value = ""` 重置 `3` 处。
- `node --check static/app.js`：未运行（本机未安装 `node`）。
