(() => {
  "use strict";

  const ERROR_HINTS = {
    1001: "请求体为空，请重新选择有效的图片文件。",
    1002: "不支持的媒体类型或图片格式。仅支持 PNG、JPEG、WebP、BMP 和静态 GIF（不支持动态 GIF、SVG、PDF 或表单）。",
    1003: "图片文件大小超过服务端限制，请压缩或裁剪后重试。",
    1004: "图片像素总量超过服务端限制，请缩小分辨率后重试。",
    1005: "图片文件已损坏，或内容并非有效图片，无法解码。",
    1006: "检测到多行文字布局。当前服务仅支持单行文字图片，请裁剪为单行后重试。",
    2001: "当前等待队列已满，服务繁忙，请稍后再试。",
    2002: "识别模型当前不可用，请检查服务状态或联系管理员。",
    2003: "请求处理超时，推理可能仍在收尾，请稍后重试。",
    3001: "识别引擎执行异常，请稍后重试或查看服务端日志。",
    9999: "服务端发生未知内部错误，请查看服务端日志。"
  };

  const elements = {
    healthBadge: document.getElementById("healthBadge"),
    healthText: document.getElementById("healthText"),
    versionBadge: document.getElementById("versionBadge"),
    docsLink: document.getElementById("docsLink"),
    docsDisabledHint: document.getElementById("docsDisabledHint"),
    infoModelLoaded: document.getElementById("infoModelLoaded"),
    infoEngine: document.getElementById("infoEngine"),
    infoModelVersion: document.getElementById("infoModelVersion"),
    infoRuntime: document.getElementById("infoRuntime"),

    dropZone: document.getElementById("dropZone"),
    fileInput: document.getElementById("fileInput"),
    emptyPrompt: document.getElementById("emptyPrompt"),
    previewContainer: document.getElementById("previewContainer"),
    previewImage: document.getElementById("previewImage"),
    metaName: document.getElementById("metaName"),
    metaType: document.getElementById("metaType"),
    metaSize: document.getElementById("metaSize"),
    metaDimensions: document.getElementById("metaDimensions"),
    inputNotice: document.getElementById("inputNotice"),

    selectBtn: document.getElementById("selectBtn"),
    clearBtn: document.getElementById("clearBtn"),
    submitBtn: document.getElementById("submitBtn"),
    submitSpinner: document.getElementById("submitSpinner"),
    submitText: document.getElementById("submitText"),

    requestIdBadge: document.getElementById("requestIdBadge"),
    resultIdle: document.getElementById("resultIdle"),
    resultLoading: document.getElementById("resultLoading"),
    resultSuccess: document.getElementById("resultSuccess"),
    resultError: document.getElementById("resultError"),

    ocrTextBox: document.getElementById("ocrTextBox"),
    ocrTextValue: document.getElementById("ocrTextValue"),
    emptyResultNotice: document.getElementById("emptyResultNotice"),
    copyBtn: document.getElementById("copyBtn"),
    copyFeedback: document.getElementById("copyFeedback"),
    metricConfidence: document.getElementById("metricConfidence"),
    metricServerMs: document.getElementById("metricServerMs"),
    metricClientMs: document.getElementById("metricClientMs"),

    errorTitle: document.getElementById("errorTitle"),
    errorHint: document.getElementById("errorHint"),
    errorHttpStatus: document.getElementById("errorHttpStatus"),
    errorCode: document.getElementById("errorCode"),
    errorMessage: document.getElementById("errorMessage"),
    errorClientMs: document.getElementById("errorClientMs"),

    jsonDetails: document.getElementById("jsonDetails"),
    jsonOutput: document.getElementById("jsonOutput")
  };

  let selectedFile = null;
  let currentObjectUrl = null;
  let activeController = null;
  let requestSeq = 0;
  let isSubmitting = false;
  let lastRecognizedText = "";
  let copyTimer = null;

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) {
      return "--";
    }
    if (bytes < 1024) {
      return `${bytes} B`;
    }
    if (bytes < 1024 * 1024) {
      return `${(bytes / 1024).toFixed(1)} KB (${bytes} B)`;
    }
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB (${bytes} B)`;
  }

  function formatConfidence(score) {
    if (typeof score !== "number" || !Number.isFinite(score)) {
      return "--";
    }
    return `${(score * 100).toFixed(2)}% (${score.toFixed(4)})`;
  }

  function formatMs(ms) {
    if (typeof ms !== "number" || !Number.isFinite(ms)) {
      return "--";
    }
    return `${Math.round(ms)} ms`;
  }

  function showInputNotice(message) {
    elements.inputNotice.textContent = message;
    elements.inputNotice.hidden = false;
  }

  function hideInputNotice() {
    elements.inputNotice.textContent = "";
    elements.inputNotice.hidden = true;
  }

  function revokePreviewUrl() {
    if (currentObjectUrl) {
      URL.revokeObjectURL(currentObjectUrl);
      currentObjectUrl = null;
    }
  }

  function setCopyFeedback(text, isError) {
    if (copyTimer) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
    if (!text) {
      elements.copyFeedback.textContent = "";
      elements.copyFeedback.classList.remove("error");
      elements.copyFeedback.hidden = true;
      return;
    }
    elements.copyFeedback.textContent = text;
    elements.copyFeedback.classList.toggle("error", Boolean(isError));
    elements.copyFeedback.hidden = false;
    copyTimer = setTimeout(() => {
      elements.copyFeedback.hidden = true;
      elements.copyFeedback.textContent = "";
      copyTimer = null;
    }, 2200);
  }

  function setResultState(state) {
    elements.resultIdle.hidden = state !== "idle";
    elements.resultLoading.hidden = state !== "loading";
    elements.resultSuccess.hidden = state !== "success";
    elements.resultError.hidden = state !== "error";
  }

  function updateRequestId(requestId) {
    if (requestId) {
      elements.requestIdBadge.textContent = `Request ID: ${requestId}`;
      elements.requestIdBadge.title = requestId;
      elements.requestIdBadge.hidden = false;
    } else {
      elements.requestIdBadge.textContent = "";
      elements.requestIdBadge.hidden = true;
    }
  }

  function updateJsonOutput(payload) {
    if (payload === null || payload === undefined) {
      elements.jsonOutput.textContent = "";
      elements.jsonDetails.hidden = true;
      elements.jsonDetails.open = false;
      return;
    }
    if (typeof payload === "string") {
      elements.jsonOutput.textContent = payload;
    } else {
      elements.jsonOutput.textContent = JSON.stringify(payload, null, 2);
    }
    elements.jsonDetails.hidden = false;
  }

  function updateActionButtons() {
    const hasFile = selectedFile !== null;
    elements.clearBtn.disabled = !hasFile && !isSubmitting;
    elements.submitBtn.disabled = !hasFile || isSubmitting;
    elements.selectBtn.textContent = hasFile ? "重新选择" : "选择图片";
    elements.submitSpinner.hidden = !isSubmitting;
    elements.submitText.textContent = isSubmitting ? "识别中…" : "开始识别";
  }

  function abortInFlight() {
    requestSeq += 1;
    if (activeController) {
      activeController.abort();
      activeController = null;
    }
    isSubmitting = false;
  }

  function resetResultView() {
    lastRecognizedText = "";
    elements.copyBtn.disabled = true;
    setCopyFeedback("", false);
    updateRequestId("");
    updateJsonOutput(null);
    elements.ocrTextValue.textContent = "";
    elements.ocrTextBox.classList.remove("is-empty");
    elements.emptyResultNotice.hidden = true;
    elements.metricConfidence.textContent = "--";
    elements.metricServerMs.textContent = "--";
    elements.metricClientMs.textContent = "--";
    setResultState("idle");
  }

  function clearSelection() {
    abortInFlight();
    revokePreviewUrl();
    selectedFile = null;
    elements.fileInput.value = "";
    elements.previewImage.removeAttribute("src");
    elements.previewContainer.hidden = true;
    elements.emptyPrompt.hidden = false;
    elements.metaName.textContent = "--";
    elements.metaType.textContent = "--";
    elements.metaSize.textContent = "--";
    elements.metaDimensions.textContent = "--";
    hideInputNotice();
    resetResultView();
    updateActionButtons();
  }

  function applySelectedFile(file, sourceLabel) {
    if (!file) {
      return;
    }
    abortInFlight();
    hideInputNotice();

    if (file.type && !file.type.startsWith("image/")) {
      showInputNotice(
        `所选文件声明类型为 ${file.type}，可能不是图片。服务端将按实际字节内容进行严格校验。`
      );
    } else if (!file.type) {
      showInputNotice(
        "未检测到 MIME 类型，将按 application/octet-stream 发送原始字节交由服务端校验。"
      );
    }

    revokePreviewUrl();
    selectedFile = file;
    elements.fileInput.value = "";
    currentObjectUrl = URL.createObjectURL(file);

    const displayName = file.name || (sourceLabel === "paste" ? "剪贴板图片" : "未命名图片");
    elements.metaName.textContent = displayName;
    elements.metaName.title = displayName;
    elements.metaType.textContent = file.type || "application/octet-stream";
    elements.metaSize.textContent = formatBytes(file.size);
    elements.metaDimensions.textContent = "读取中…";

    const expectedUrl = currentObjectUrl;
    elements.previewImage.onload = () => {
      if (currentObjectUrl !== expectedUrl) {
        return;
      }
      elements.metaDimensions.textContent =
        `${elements.previewImage.naturalWidth} × ${elements.previewImage.naturalHeight} px`;
    };
    elements.previewImage.onerror = () => {
      if (currentObjectUrl !== expectedUrl) {
        return;
      }
      elements.metaDimensions.textContent = "浏览器无法预览";
      showInputNotice("浏览器无法预览该文件，仍可提交由服务端返回具体错误码。");
    };
    elements.previewImage.src = currentObjectUrl;

    elements.emptyPrompt.hidden = true;
    elements.previewContainer.hidden = false;

    resetResultView();
    updateActionButtons();
  }

  function renderSuccess(payload, clientElapsedMs) {
    const data = payload && typeof payload.data === "object" && payload.data !== null
      ? payload.data
      : {};
    const text = typeof data.text === "string" ? data.text : "";

    lastRecognizedText = text;
    if (text.length === 0) {
      elements.ocrTextBox.classList.add("is-empty");
      elements.ocrTextValue.textContent = "（未检测到文字）";
      elements.emptyResultNotice.hidden = false;
      elements.copyBtn.disabled = true;
    } else {
      elements.ocrTextBox.classList.remove("is-empty");
      elements.ocrTextValue.textContent = text;
      elements.emptyResultNotice.hidden = true;
      elements.copyBtn.disabled = false;
    }

    elements.metricConfidence.textContent = formatConfidence(data.confidence);
    elements.metricServerMs.textContent = formatMs(data.elapsed_ms);
    elements.metricClientMs.textContent = formatMs(clientElapsedMs);
    updateJsonOutput(payload);
    setResultState("success");
  }

  function renderError(httpStatus, code, message, clientElapsedMs, rawPayload) {
    const hasCode = typeof code === "number" && Number.isFinite(code);
    const hint = hasCode && Object.prototype.hasOwnProperty.call(ERROR_HINTS, code)
      ? ERROR_HINTS[code]
      : "请求未成功完成，请根据状态码和原始英文消息排查。";

    elements.errorTitle.textContent = hasCode ? `识别失败（业务码 ${code}）` : "识别失败";
    elements.errorHint.textContent = hint;
    elements.errorHttpStatus.textContent = httpStatus === null ? "网络异常" : String(httpStatus);
    elements.errorCode.textContent = hasCode ? String(code) : "--";
    elements.errorMessage.textContent = message || "Unknown error";
    elements.errorClientMs.textContent = formatMs(clientElapsedMs);

    updateJsonOutput(rawPayload !== undefined ? rawPayload : null);
    setResultState("error");
  }

  async function submitImage() {
    const fileToSubmit = selectedFile;
    if (!fileToSubmit || isSubmitting) {
      return;
    }

    const seq = ++requestSeq;
    const controller = new AbortController();
    activeController = controller;
    isSubmitting = true;
    setCopyFeedback("", false);
    updateRequestId("");
    updateJsonOutput(null);
    setResultState("loading");
    updateActionButtons();

    const startTime = performance.now();
    const contentType = fileToSubmit.type || "application/octet-stream";

    try {
      const response = await fetch("/api/v1/ocr", {
        method: "POST",
        headers: {
          "Content-Type": contentType
        },
        body: fileToSubmit,
        signal: controller.signal
      });

      const clientElapsedMs = performance.now() - startTime;
      if (seq !== requestSeq) {
        return;
      }

      const requestId = response.headers.get("X-Request-ID") || "";
      updateRequestId(requestId);

      const rawText = await response.text();
      if (seq !== requestSeq) {
        return;
      }

      let payload = null;
      let parsedJson = false;
      if (rawText) {
        try {
          payload = JSON.parse(rawText);
          parsedJson = true;
        } catch {
          payload = null;
        }
      }

      if (response.ok && parsedJson && payload && payload.code === 0) {
        renderSuccess(payload, clientElapsedMs);
      } else if (parsedJson && payload && typeof payload === "object") {
        renderError(
          response.status,
          typeof payload.code === "number" ? payload.code : null,
          typeof payload.message === "string" ? payload.message : `HTTP ${response.status}`,
          clientElapsedMs,
          payload
        );
      } else {
        renderError(
          response.status,
          null,
          rawText ? rawText.slice(0, 300) : `HTTP ${response.status} ${response.statusText}`,
          clientElapsedMs,
          rawText || undefined
        );
      }
    } catch (err) {
      if (seq !== requestSeq || (err && err.name === "AbortError")) {
        return;
      }
      const clientElapsedMs = performance.now() - startTime;
      const errMsg = err instanceof Error ? err.message : String(err);
      renderError(null, null, `Network error: ${errMsg}`, clientElapsedMs, undefined);
    } finally {
      if (seq === requestSeq) {
        activeController = null;
        isSubmitting = false;
        updateActionButtons();
      }
    }
  }

  function fallbackCopyText(text) {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.top = "-9999px";
    textarea.style.left = "-9999px";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);
    textarea.focus();
    textarea.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    } finally {
      document.body.removeChild(textarea);
    }
    return ok;
  }

  async function copyResultText() {
    if (!lastRecognizedText) {
      return;
    }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(lastRecognizedText);
        setCopyFeedback("已复制", false);
        return;
      } catch {
        // Fall through to textarea copy fallback
      }
    }
    if (fallbackCopyText(lastRecognizedText)) {
      setCopyFeedback("已复制", false);
    } else {
      setCopyFeedback("复制失败，请手动选择文字", true);
    }
  }

  function setHealthBadge(state, text, title) {
    elements.healthBadge.classList.remove("status-loading", "status-healthy", "status-unhealthy");
    elements.healthBadge.classList.add(state);
    elements.healthText.textContent = text;
    if (title) {
      elements.healthBadge.title = title;
    }
  }

  async function loadHealth() {
    try {
      const response = await fetch("/health", { cache: "no-store" });
      let payload = null;
      try {
        payload = await response.json();
      } catch {
        payload = null;
      }
      const data = payload && typeof payload.data === "object" && payload.data !== null
        ? payload.data
        : null;

      if (response.ok && data) {
        const statusLabel = data.status === "healthy" ? "服务正常" : String(data.status || "已响应");
        setHealthBadge(
          "status-healthy",
          statusLabel,
          `model_loaded=${String(data.model_loaded)}, active=${String(data.active_requests)}, pending=${String(data.pending_requests)}`
        );
        elements.infoModelLoaded.textContent = data.model_loaded ? "已加载" : "未加载";
      } else {
        setHealthBadge("status-unhealthy", `服务不可用 (${response.status})`, "GET /health 返回非 200 状态");
        elements.infoModelLoaded.textContent = data && data.model_loaded === false ? "未加载" : "未知";
      }
    } catch {
      setHealthBadge("status-unhealthy", "无法连接服务", "请求 /health 失败");
      elements.infoModelLoaded.textContent = "连接失败";
    }
  }

  async function loadVersion() {
    try {
      const response = await fetch("/version", { cache: "no-store" });
      if (!response.ok) {
        elements.versionBadge.textContent = `版本：获取失败 (${response.status})`;
        return;
      }
      const payload = await response.json();
      const data = payload && typeof payload.data === "object" && payload.data !== null
        ? payload.data
        : null;
      if (!data) {
        elements.versionBadge.textContent = "版本：未知";
        return;
      }
      const versionText = data.version ? String(data.version) : "未知";
      elements.versionBadge.textContent = `版本：${versionText}`;
      elements.infoEngine.textContent = [data.engine, data.engine_version].filter(Boolean).join(" ") || "--";
      elements.infoModelVersion.textContent = data.model_version ? String(data.model_version) : "--";
      elements.infoRuntime.textContent = [data.runtime, data.runtime_version].filter(Boolean).join(" ") || "--";
    } catch {
      elements.versionBadge.textContent = "版本：连接失败";
    }
  }

  async function probeDocs() {
    try {
      let response = await fetch("/docs", { method: "HEAD", cache: "no-store" });
      if (response.status === 405) {
        response = await fetch("/docs", { method: "GET", cache: "no-store" });
      }
      if (response.ok) {
        elements.docsLink.hidden = false;
        elements.docsDisabledHint.hidden = true;
      } else {
        elements.docsLink.hidden = true;
        elements.docsDisabledHint.hidden = false;
      }
    } catch {
      elements.docsLink.hidden = true;
      elements.docsDisabledHint.hidden = false;
    }
  }

  function handleDrop(event) {
    event.preventDefault();
    event.stopPropagation();
    elements.dropZone.classList.remove("drag-over");
    const files = event.dataTransfer && event.dataTransfer.files;
    if (files && files.length > 0) {
      applySelectedFile(files[0], "drop");
    }
  }

  function handlePaste(event) {
    const clipboardData = event.clipboardData;
    if (!clipboardData) {
      return;
    }

    if (clipboardData.items && clipboardData.items.length > 0) {
      for (let i = 0; i < clipboardData.items.length; i += 1) {
        const item = clipboardData.items[i];
        if (item.kind === "file" && item.type.startsWith("image/")) {
          const blob = item.getAsFile();
          if (blob) {
            event.preventDefault();
            applySelectedFile(blob, "paste");
            return;
          }
        }
      }
    }

    if (clipboardData.files && clipboardData.files.length > 0) {
      event.preventDefault();
      applySelectedFile(clipboardData.files[0], "paste");
    }
  }

  function bindEvents() {
    elements.dropZone.addEventListener("click", () => {
      elements.fileInput.click();
    });

    elements.dropZone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        elements.fileInput.click();
      }
    });

    elements.selectBtn.addEventListener("click", () => {
      elements.fileInput.click();
    });

    elements.fileInput.addEventListener("change", () => {
      const files = elements.fileInput.files;
      const nextFile = files && files.length > 0 ? files[0] : null;
      try {
        if (nextFile) {
          applySelectedFile(nextFile, "picker");
        }
      } finally {
        elements.fileInput.value = "";
      }
    });

    elements.dropZone.addEventListener("dragenter", (event) => {
      event.preventDefault();
      event.stopPropagation();
      elements.dropZone.classList.add("drag-over");
    });

    elements.dropZone.addEventListener("dragover", (event) => {
      event.preventDefault();
      event.stopPropagation();
      elements.dropZone.classList.add("drag-over");
    });

    elements.dropZone.addEventListener("dragleave", (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (!elements.dropZone.contains(event.relatedTarget)) {
        elements.dropZone.classList.remove("drag-over");
      }
    });

    elements.dropZone.addEventListener("drop", handleDrop);

    document.addEventListener("paste", handlePaste);

    elements.clearBtn.addEventListener("click", clearSelection);
    elements.submitBtn.addEventListener("click", submitImage);
    elements.copyBtn.addEventListener("click", copyResultText);

    window.addEventListener("beforeunload", () => {
      abortInFlight();
      revokePreviewUrl();
    });
  }

  function init() {
    bindEvents();
    updateActionButtons();
    loadHealth();
    loadVersion();
    probeDocs();
  }

  init();
})();
