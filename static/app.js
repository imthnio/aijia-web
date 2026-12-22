/* Aijia Web — UI v2 “Quiet Signal”
 * Vanilla JS rewritten for the new information architecture. Backend contract is unchanged.
 */
(function () {
  "use strict";

  const $ = (selector, root) => (root || document).querySelector(selector);
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const icon = (name) => '<svg class="icon" aria-hidden="true"><use href="#i-' + name + '"></use></svg>';
  const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const state = {
    csrf: null,
    account: { logged_in: false },
    cameras: [],
    cards: new Map(),
    autoStarted: false,
    currentId: null,
    loadSeq: 0,
    lastUpdated: 0,
    qr: { active: false, id: null, expiresAt: 0, pollTimer: null, tickTimer: null, polling: false, seq: 0 },
    menuOpen: false,
    confirm: { busy: false, onAccept: null },
    pb: { cam: null, hls: null, streamId: null, segments: [], activeIndex: -1, querySeq: 0, runId: 0, starting: false, source: "auto" }
  };

  // ---------------------------------------------------------------- feedback
  function toast(message, kind, duration) {
    const region = $("#toasts");
    const type = kind || "info";
    const node = document.createElement("div");
    node.className = "toast";
    node.dataset.kind = type;
    node.setAttribute("role", type === "error" ? "alert" : "status");
    const iconName = type === "success" ? "check" : type === "error" ? "alert" : "info";
    node.innerHTML = '<span class="toast-icon" aria-hidden="true">' + icon(iconName) + '</span><span class="toast-message"></span><button class="toast-close" type="button" aria-label="关闭通知">' + icon("close") + '</button>';
    $(".toast-message", node).textContent = message;
    region.appendChild(node);
    const life = duration || (type === "error" ? 6200 : 4200);
    let remaining = life, startedAt = Date.now(), timer = null;
    const dismiss = () => {
      if (node.dataset.leaving) return;
      node.dataset.leaving = "1";
      clearTimeout(timer);
      node.classList.add("is-leaving");
      setTimeout(() => node.remove(), 220);
    };
    const play = () => { startedAt = Date.now(); timer = setTimeout(dismiss, remaining); };
    const pause = () => { if (node.dataset.leaving) return; clearTimeout(timer); remaining -= Date.now() - startedAt; if (remaining < 800) remaining = 800; };
    $(".toast-close", node).addEventListener("click", dismiss);
    node.addEventListener("pointerenter", pause);
    node.addEventListener("pointerleave", play);
    node.addEventListener("focusin", pause);
    node.addEventListener("focusout", (event) => { if (!node.contains(event.relatedTarget)) play(); });
    play();
    while (region.children.length > 3) region.firstElementChild.remove();
  }

  function setBusy(button, busy) {
    if (!button) return;
    button.classList.toggle("loading", !!busy);
    button.disabled = !!busy;
    button.setAttribute("aria-busy", busy ? "true" : "false");
  }

  function notice(message, isError) {
    const el = $("#notice");
    if (!message) { el.hidden = true; return; }
    el.textContent = message;
    el.classList.toggle("is-error", !!isError);
    el.hidden = false;
  }

  // --------------------------------------------------------------------- API
  async function api(path, options) {
    const opts = Object.assign({ credentials: "same-origin", headers: { "Accept": "application/json" } }, options || {});
    if (opts.body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const method = (opts.method || "GET").toUpperCase();
    if (method !== "GET" && state.csrf) opts.headers["X-CSRF-Token"] = state.csrf;
    let response;
    try {
      response = await fetch(path, opts);
    } catch (e) {
      const error = new Error("连接不到服务器，请检查网络后再试");
      error.network = true;
      throw error;
    }
    let data = null;
    try { data = await response.json(); } catch (e) { data = null; }
    if (!response.ok) {
      const info = data && data.error ? data.error : {};
      const error = new Error(info.message || ("请求没有成功（" + response.status + "）"));
      error.status = response.status;
      error.code = info.code || "";
      if (response.status === 401 && path !== "/api/auth/login" && path !== "/api/auth/status") {
        if (info.code === "not_logged_in") {
          showLink();
        } else {
          state.csrf = null;
          showGate();
        }
      }
      throw error;
    }
    return data;
  }

  // ------------------------------------------------------------------ views
  function hideViews() { ["gate", "link", "app"].forEach((id) => { $("#" + id).hidden = true; }); }

  function destroyAllLocalStreams() {
    state.cards.forEach((card) => {
      destroyCardMedia(card);
      closePtzWs(card);
      clearWatch(card);
      stopPtz(card);
      resetVideo(card.els.video);
      card.phase = "idle";
      card.streamId = null;
      card.runId++;
    });
    state.cameras = [];
    state.cards.clear();
    state.currentId = null;
    state.autoStarted = false;
    updatePtzDock();
  }

  function showGate() {
    stopQr();
    closeMenu(false);
    destroyAllLocalStreams();
    forceClosePlayback();
    if ($("#confirm-dialog").open) $("#confirm-dialog").close();
    hideViews();
    const gate = $("#gate");
    gate.hidden = false;
    const input = $("#gate-password");
    input.value = "";
    input.type = "password";
    input.removeAttribute("aria-invalid");
    $("#gate-eye").setAttribute("aria-label", "显示密码");
    $("#gate-eye").setAttribute("aria-pressed", "false");
    $("#gate-eye").innerHTML = icon("eye");
    setGateError("");
    setBusy($("#gate-submit"), false);
    setTimeout(() => { try { input.focus({ preventScroll: true }); } catch (e) {} }, 60);
  }

  function showLink() {
    stopQr();
    closeMenu(false);
    destroyAllLocalStreams();
    forceClosePlayback();
    if ($("#confirm-dialog").open) $("#confirm-dialog").close();
    hideViews();
    $("#link").hidden = false;
    startQr();
  }

  function showApp() {
    stopQr();
    closeMenu(false);
    hideViews();
    $("#app").hidden = false;
    renderAccount();
    loadCameras(false);
  }

  async function boot() {
    try {
      const status = await api("/api/auth/status");
      state.csrf = status.csrf || null;
      state.account = status.account || { logged_in: false };
      if (!status.authenticated) { showGate(); return; }
      if (state.account.logged_in) showApp(); else showLink();
    } catch (e) {
      showGate();
      setGateError(e.message || "页面初始化失败，请刷新重试");
    }
  }

  // ------------------------------------------------------------------- gate
  function setGateError(message) {
    const input = $("#gate-password");
    $("#gate-error").textContent = message || "";
    if (message) input.setAttribute("aria-invalid", "true"); else input.removeAttribute("aria-invalid");
  }

  $("#gate-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("#gate-password");
    const password = input.value;
    if (!password) { setGateError("请输入访问密码"); input.focus(); return; }
    const button = $("#gate-submit");
    setGateError("");
    setBusy(button, true);
    try {
      const result = await api("/api/auth/login", { method: "POST", body: { password: password } });
      state.csrf = result.csrf;
      state.account = result.account || { logged_in: false };
      setBusy(button, false);
      if (state.account.logged_in) showApp(); else showLink();
    } catch (e) {
      setGateError(e.message || "登录没有成功，请重试");
      setBusy(button, false);
      input.focus();
      try { input.select(); } catch (err) {}
    }
  });
  $("#gate-password").addEventListener("input", () => { if ($("#gate-error").textContent) setGateError(""); });
  $("#gate-eye").addEventListener("click", () => {
    const input = $("#gate-password");
    const reveal = input.type === "password";
    input.type = reveal ? "text" : "password";
    const button = $("#gate-eye");
    button.setAttribute("aria-label", reveal ? "隐藏密码" : "显示密码");
    button.setAttribute("aria-pressed", reveal ? "true" : "false");
    button.innerHTML = icon(reveal ? "eye-off" : "eye");
    input.focus({ preventScroll: true });
  });

  // --------------------------------------------------------------------- QR
  function stopQr() {
    state.qr.active = false;
    state.qr.seq++;
    clearInterval(state.qr.pollTimer);
    clearInterval(state.qr.tickTimer);
    state.qr.pollTimer = null;
    state.qr.tickTimer = null;
  }

  function drawQr(text) {
    const canvas = $("#qr-canvas");
    const code = qrcode(0, "M");
    code.addData(text);
    code.make();
    const count = code.getModuleCount();
    const quiet = 4;
    const total = count + quiet * 2;
    const cell = Math.max(2, Math.floor(552 / total));
    const pixels = total * cell;
    canvas.width = pixels;
    canvas.height = pixels;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, pixels, pixels);
    ctx.fillStyle = "#0F172A";
    for (let row = 0; row < count; row++) {
      for (let col = 0; col < count; col++) {
        if (code.isDark(row, col)) ctx.fillRect((col + quiet) * cell, (row + quiet) * cell, cell, cell);
      }
    }
  }

  function setQrStatus(text, isError) {
    $("#qr-status").textContent = text;
    $("#qr-dot").classList.toggle("is-error", !!isError);
  }

  function qrExpire(title, detail) {
    stopQr();
    const canvas = $("#qr-canvas");
    canvas.classList.add("is-loading");
    $("#qr-skeleton").hidden = true;
    setQrStatus(title || "二维码已过期", true);
    $("#qr-dim-title").textContent = title || "二维码已过期";
    $("#qr-dim span").textContent = detail || "点击下方按钮重新生成";
    $("#qr-dim").hidden = false;
    $("#qr-count").textContent = "";
  }

  function updateQrCountdown() {
    if (!state.qr.expiresAt) return;
    const left = Math.max(0, Math.ceil((state.qr.expiresAt - Date.now()) / 1000));
    const minutes = String(Math.floor(left / 60)).padStart(2, "0");
    const seconds = String(left % 60).padStart(2, "0");
    $("#qr-count").textContent = "剩余 " + minutes + ":" + seconds;
    if (left <= 0 && state.qr.active) qrExpire("二维码已过期", "点击下方按钮重新生成");
  }

  async function startQr() {
    stopQr();
    const seq = state.qr.seq;
    const refresh = $("#qr-refresh");
    setBusy(refresh, true);
    const canvas = $("#qr-canvas");
    canvas.classList.add("is-loading");
    $("#qr-skeleton").hidden = false;
    $("#qr-dim").hidden = true;
    $("#qr-count").textContent = "";
    setQrStatus("正在生成二维码…", false);
    try {
      const data = await api("/api/account/qr", { method: "POST", body: {} });
      if (seq !== state.qr.seq || $("#link").hidden) return;
      drawQr(data.qr_url);
      canvas.classList.remove("is-loading");
      $("#qr-skeleton").hidden = true;
      state.qr.active = true;
      state.qr.id = data.id;
      state.qr.expiresAt = Date.now() + (data.expires_in || 600) * 1000;
      state.qr.polling = false;
      setQrStatus("等待手机扫码", false);
      updateQrCountdown();
      state.qr.tickTimer = setInterval(updateQrCountdown, 250);
      state.qr.pollTimer = setInterval(pollQr, 1600);
    } catch (e) {
      if (seq !== state.qr.seq || e.status === 401) return;
      qrExpire("二维码生成失败", e.message || "请检查服务器网络后重试");
    } finally {
      if (seq === state.qr.seq && !$("#link").hidden) setBusy(refresh, false);
    }
  }

  async function pollQr() {
    if (!state.qr.active || state.qr.polling) return;
    if (Date.now() > state.qr.expiresAt) { qrExpire("二维码已过期", "点击下方按钮重新生成"); return; }
    state.qr.polling = true;
    const { id, seq } = state.qr;
    try {
      const result = await api("/api/account/qr/" + encodeURIComponent(id));
      if (!state.qr.active || state.qr.id !== id || seq !== state.qr.seq) return;
      if (result.state === "success") {
        stopQr();
        state.account = result.account || { logged_in: true };
        toast("爱家账号已连接", "success");
        showApp();
      } else if (result.state === "expired") {
        qrExpire(result.message || "二维码已过期", "点击下方按钮重新生成");
      } else if (result.state === "error") {
        qrExpire("绑定没有完成", result.message || "请刷新二维码后重试");
      } else {
        setQrStatus(result.message || "等待手机扫码确认", false);
      }
    } catch (e) {
      if (state.qr.active && seq === state.qr.seq && e.status !== 401) setQrStatus("网络波动，正在重试…", false);
    } finally {
      state.qr.polling = false;
    }
  }

  $("#qr-refresh").addEventListener("click", startQr);
  $("#link-lock").addEventListener("click", lockApp);

  // ---------------------------------------------------------------- account
  function renderAccount() {
    const phone = state.account.phone || "已连接";
    $("#side-phone").textContent = phone;
  }

  async function lockApp() {
    closeMenu(false);
    await stopAllStreams();
    try {
      await api("/api/auth/logout", { method: "POST", body: {} });
    } catch (e) {
      if (e.status !== 401) {
        toast("锁定没有完成：" + (e.message || "请重试"), "error");
        return;
      }
    }
    state.csrf = null;
    state.account = { logged_in: false };
    showGate();
  }

  // ------------------------------------------------------------- camera view
  function updateStats() {
    const online = state.cameras.filter((camera) => camera.online).length;
    let viewing = 0;
    state.cards.forEach((card) => { if (isWatching(card.phase)) viewing++; });
    $("#stat-total").textContent = String(state.cameras.length);
    $("#stat-online").textContent = String(online);
    $("#stat-viewing").textContent = String(viewing);
    $("#side-count").textContent = String(state.cameras.length);
    const updated = $("#last-updated");
    if (state.lastUpdated) {
      updated.textContent = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(new Date(state.lastUpdated));
    } else {
      updated.textContent = "尚未读取";
    }
  }

  function renderSkeleton(count) {
    const grid = $("#camera-grid");
    grid.setAttribute("aria-busy", "true");
    grid.replaceChildren();
    $("#empty").hidden = true;
    $("#mobile-channels").hidden = true;
    $("#channel-nav").replaceChildren();
    const total = Math.max(2, Math.min(count || 2, 4));
    for (let i = 0; i < total; i++) {
      const article = document.createElement("article");
      article.className = "channel-card skeleton-card";
      article.setAttribute("aria-hidden", "true");
      article.innerHTML = '<div class="skeleton-head"><div class="skeleton-block skeleton-line w-40"></div><div class="skeleton-block skeleton-line w-24"></div></div><div class="skeleton-block skeleton-screen"></div><div class="skeleton-foot"><div class="skeleton-block skeleton-line w-24"></div><div class="skeleton-block skeleton-chip"></div></div>';
      grid.appendChild(article);
    }
  }

  function showLoadError(message) {
    const grid = $("#camera-grid");
    grid.replaceChildren();
    grid.setAttribute("aria-busy", "false");
    state.cards.clear();
    state.currentId = null;
    updatePtzDock();
    const empty = $("#empty");
    empty.hidden = false;
    empty.classList.add("is-error");
    $(".state-icon", empty).innerHTML = icon("alert");
    $("#empty-title").textContent = "读取设备失败";
    $("#empty-text").textContent = (message || "服务器没有响应") + "。请检查服务器网络后重试。";
    $("#mobile-channels").hidden = true;
    $("#channel-nav").replaceChildren();
    updateStats();
  }

  async function loadCameras(isRefresh) {
    if (isRefresh) {
      await stopAllStreams();
      state.autoStarted = false;
    }
    const seq = ++state.loadSeq;
    const refreshBtn = $("#btn-refresh");
    setBusy(refreshBtn, true);
    notice("");
    $("#empty").hidden = true;
    renderSkeleton(state.cameras.length || 2);
    try {
      const data = await api("/api/cameras");
      if (seq !== state.loadSeq) return;
      state.cameras = Array.isArray(data.cameras) ? data.cameras : [];
      state.lastUpdated = Date.now();
      renderCameras();
    } catch (e) {
      if (seq !== state.loadSeq || e.status === 401) return;
      state.cameras = [];
      state.lastUpdated = 0;
      showLoadError(e.message);
    } finally {
      if (seq === state.loadSeq) {
        setBusy(refreshBtn, false);
        $("#camera-grid").setAttribute("aria-busy", "false");
      }
    }
  }

  function pad2(value) { return String(value).padStart(2, "0"); }

  function makeCard(cam, index) {
    const article = document.createElement("article");
    article.className = "channel-card";
    article.id = "camera-" + String(index + 1).padStart(2, "0");
    article.dataset.id = cam.id;
    article.dataset.phase = "idle";
    article.tabIndex = -1;
    article.style.setProperty("--stagger", Math.min(index * 45, 225) + "ms");
    article.innerHTML =
      '<header class="channel-head">' +
        '<div class="channel-ident"><span class="ident-index" aria-hidden="true"></span><div class="channel-copy"><h2 class="cam-title"></h2><p class="cam-model"></p></div></div>' +
        '<span class="status-pill"></span>' +
      '</header>' +
      '<div class="screen">' +
        '<video playsinline muted autoplay preload="metadata"></video>' +
        '<button class="screen-idle" type="button" aria-label="开始观看直播">' +
          '<span class="idle-glyph" aria-hidden="true">' + icon("camera") + '</span>' +
          '<span class="idle-title">点击画面，查看实时监控</span>' +
          '<span class="idle-hint">服务器会转码为浏览器可直接播放的画面</span>' +
          '<span class="idle-offline" hidden>设备当前离线，仍可尝试连接</span>' +
        '</button>' +
        '<div class="screen-overlay is-connecting" hidden><div class="connecting-visual" aria-hidden="true"><span></span><span></span><span></span></div><strong>正在连接摄像头</strong><p>从爱家云端取流，并建立浏览器可播放的转码通道…</p></div>' +
        '<div class="screen-overlay is-buffering" hidden><span class="overlay-spinner" aria-hidden="true"></span><span>画面缓冲中…</span></div>' +
        '<div class="screen-overlay is-error" hidden><span class="error-glyph" aria-hidden="true">' + icon("alert") + '</span><strong>画面没有连上</strong><p class="error-detail"></p><button class="btn btn-small retry-btn" type="button">' + icon("refresh") + '<span class="btn-label">重新连接</span></button></div>' +
        '<div class="screen-badge live-badge" hidden><span class="live-dot"></span>LIVE</div>' +
        '<span class="watch-time" hidden>已观看 00:00</span>' +
        '<div class="screen-tools" hidden>' +
          '<button class="screen-tool mute-btn" type="button" aria-label="取消静音"></button>' +
          '<button class="screen-tool fullscreen-btn" type="button" aria-label="全屏观看">' + icon("expand") + '</button>' +
          '<button class="screen-tool stop-btn" type="button" aria-label="停止直播">' + icon("stop") + '</button>' +
        '</div>' +
      '</div>' +
      '<footer class="channel-foot"><span class="channel-meta"></span><div class="channel-actions"><button class="btn btn-secondary live-btn" type="button"><span class="live-icon">' + icon("play") + '</span><span class="live-label">观看直播</span></button><button class="btn btn-secondary playback-btn" type="button">' + icon("history") + '<span class="btn-label">回放</span></button></div></footer>';
    const indexLabel = pad2(index + 1);
    $(".ident-index", article).textContent = "CH " + indexLabel;
    cardVideoLabel(article, cam.name);
    $(".cam-title", article).textContent = cam.name;
    $(".cam-model", article).textContent = cam.model + " · ID " + String(cam.id).slice(-6).toUpperCase();
    const pill = $(".status-pill", article);
    pill.classList.add(cam.online ? "is-online" : "is-offline");
    pill.innerHTML = icon(cam.online ? "eye" : "eye-off") + '<span>' + (cam.online ? "在线" : "离线") + '</span>';
    if (!cam.online) $(".idle-offline", article).hidden = false;

    const card = {
      cam, index, article, phase: "idle", streamId: null, hls: null, mseAbort: null, mseUrl: null, mseTimer: null, streamMode: "hls", errorMsg: "", muted: true, watchStart: 0, watchTimer: null, runId: 0,
      ptzDir: 0, ptzTimer: null, ptzBusy: false, ptzChain: Promise.resolve(), useBrowserPtz: cam.ptz_mode === "wsrelay", ptzWs: null, ptzWsReady: false, ptzWsPing: null, ptzWsCmdId: 0, ptzWsCfg: null,
      els: {
        video: $("video", article), screen: $(".screen", article), idle: $(".screen-idle", article), connecting: $(".is-connecting", article), buffering: $(".is-buffering", article), errorBox: $(".is-error", article), errorDetail: $(".error-detail", article), retry: $(".retry-btn", article),
        liveBadge: $(".live-badge", article), watchTime: $(".watch-time", article), tools: $(".screen-tools", article), mute: $(".mute-btn", article), fullscreen: $(".fullscreen-btn", article), stop: $(".stop-btn", article),
        meta: $(".channel-meta", article), liveBtn: $(".live-btn", article), liveIcon: $(".live-icon use", article), liveLabel: $(".live-label", article), playbackBtn: $(".playback-btn", article)
      }
    };

    card.els.idle.addEventListener("click", () => startLive(card));
    card.els.retry.addEventListener("click", () => startLive(card));
    card.els.liveBtn.addEventListener("click", () => { if (isActive(card.phase)) stopLive(card); else startLive(card); });
    card.els.stop.addEventListener("click", stopLive.bind(null, card));
    card.els.mute.addEventListener("click", () => { card.muted = !card.muted; card.els.video.muted = card.muted; updateMute(card); });
    card.els.fullscreen.addEventListener("click", () => toggleFullscreen(card));
    card.els.playbackBtn.addEventListener("click", () => openPlayback(card));
    card.els.video.addEventListener("dblclick", () => { if (card.phase === "live" || card.phase === "buffering") toggleFullscreen(card); });
    card.els.video.addEventListener("playing", () => {
      if (!isActive(card.phase) && card.phase !== "buffering") return;
      if (card.phase === "connecting" || card.phase === "buffering") { card.phase = "live"; }
      if (!card.watchStart) { card.watchStart = Date.now(); startWatch(card); }
      updateCard(card);
    });
    card.els.video.addEventListener("waiting", () => { if (card.phase === "live") { card.phase = "buffering"; updateCard(card); } });
    card.els.video.addEventListener("stalled", () => { if (card.phase === "live" && card.els.video.readyState < 3) { card.phase = "buffering"; updateCard(card); } });
    card.els.video.addEventListener("timeupdate", () => {
      if (card.phase === "buffering" && !card.els.video.paused && card.els.video.readyState >= 3) {
        card.phase = "live";
        updateCard(card);
      }
    });
    card.els.video.addEventListener("error", () => {
      if (isActive(card.phase)) failLive(card, "浏览器没有成功解码画面，请重新连接");
    });
    card.article.addEventListener("focusin", () => setCurrentChannel(cam.id, false));
    updateMute(card);
    return card;
  }

  function cardVideoLabel(article, name) { const video = $("video", article); if (video) video.setAttribute("aria-label", name + " 实时画面"); }

  function isActive(phase) { return phase === "connecting" || phase === "live" || phase === "buffering"; }
  function isWatching(phase) { return phase === "live" || phase === "buffering"; }

  function updateMute(card) {
    card.els.mute.innerHTML = icon(card.muted ? "mute" : "volume");
    card.els.mute.setAttribute("aria-label", card.muted ? "取消静音" : "静音");
  }

  function updateCard(card) {
    const e = card.els, phase = card.phase;
    card.article.dataset.phase = phase;
    e.idle.hidden = phase !== "idle";
    e.connecting.hidden = phase !== "connecting";
    e.buffering.hidden = phase !== "buffering";
    e.errorBox.hidden = phase !== "error";
    e.errorDetail.textContent = card.errorMsg || "请稍后重试。";
    e.liveBadge.hidden = !isWatching(phase);
    e.tools.hidden = !isActive(phase);
    e.mute.disabled = !isWatching(phase);
    e.fullscreen.disabled = !isWatching(phase);
    e.watchTime.hidden = !isWatching(phase) || !card.watchStart;
    if (phase === "idle") {
      e.meta.textContent = card.cam.online ? "等待观看" : "设备离线 · 可尝试连接";
      e.liveIcon.setAttribute("href", "#i-play"); e.liveLabel.textContent = "观看直播";
      e.liveBtn.classList.remove("is-active");
    } else if (phase === "connecting") {
      e.meta.textContent = "正在建立视频流…";
      e.liveIcon.setAttribute("href", "#i-stop"); e.liveLabel.textContent = "停止连接";
      e.liveBtn.classList.add("is-active");
    } else if (phase === "live") {
      e.meta.textContent = card.streamMode === "fmp4" ? "实时画面 · 低延迟直推" : "实时画面 · H.264 转码";
      e.liveIcon.setAttribute("href", "#i-stop"); e.liveLabel.textContent = "停止直播";
      e.liveBtn.classList.add("is-active");
    } else if (phase === "buffering") {
      e.meta.textContent = "画面正在缓冲…";
      e.liveIcon.setAttribute("href", "#i-stop"); e.liveLabel.textContent = "停止直播";
      e.liveBtn.classList.add("is-active");
    } else {
      e.meta.textContent = "播放已中断";
      e.liveIcon.setAttribute("href", "#i-refresh"); e.liveLabel.textContent = "重试连接";
      e.liveBtn.classList.remove("is-active");
    }
    e.playbackBtn.disabled = phase === "connecting";
    updateStats();
    updatePtzDock();
  }

  function buildNavigation() {
    const desktop = $("#channel-nav");
    const mobile = $("#mobile-channels");
    desktop.replaceChildren();
    mobile.replaceChildren();
    state.cameras.forEach((cam, index) => {
      const item = document.createElement("button");
      item.type = "button"; item.className = "channel-item"; item.dataset.id = cam.id; item.setAttribute("aria-current", "false");
      item.innerHTML = '<span class="channel-index" aria-hidden="true">' + pad2(index + 1) + '</span><span class="channel-copy"><span class="channel-name"></span><span class="channel-model"></span></span><span class="device-state"></span>';
      $(".channel-name", item).textContent = cam.name;
      $(".channel-model", item).textContent = cam.model;
      const ds = $(".device-state", item);
      ds.textContent = cam.online ? "在线" : "离线";
      ds.classList.add(cam.online ? "is-online" : "is-offline");
      item.addEventListener("click", () => { setCurrentChannel(cam.id, true); focusCard(cam.id); });
      desktop.appendChild(item);

      const chip = document.createElement("button");
      chip.type = "button"; chip.className = "channel-chip"; chip.dataset.id = cam.id; chip.setAttribute("aria-current", "false");
      chip.innerHTML = '<span class="chip-index" aria-hidden="true">' + pad2(index + 1) + '</span><span class="chip-label"></span>';
      $(".chip-label", chip).textContent = cam.name;
      chip.addEventListener("click", () => { setCurrentChannel(cam.id, true); focusCard(cam.id); });
      mobile.appendChild(chip);
    });
    mobile.hidden = !state.cameras.length;
    if (state.cameras.length) setCurrentChannel(state.cameras[0].id, false);
  }

  function setCurrentChannel(id, updateFocus) {
    if (state.currentId && state.currentId !== id) {
      const previous = state.cards.get(state.currentId);
      if (previous && previous.ptzDir) stopPtz(previous, true);
    }
    state.currentId = id;
    document.querySelectorAll(".channel-item, .channel-chip").forEach((el) => el.setAttribute("aria-current", el.dataset.id === id ? "true" : "false"));
    if (updateFocus) {
      const card = state.cards.get(id);
      if (card) card.article.focus({ preventScroll: true });
    }
    updatePtzDock();
  }

  function updatePtzDock() {
    const dock = $("#ptz-dock");
    const card = state.cards.get(state.currentId);
    const show = !!(card && card.cam.support_ptz);
    dock.hidden = !show;
    if (show) $("#ptz-name").textContent = card.cam.name;
    if (!show) document.querySelectorAll("#ptz-dock .dpad button").forEach((button) => button.classList.remove("is-pressed"));
  }

  function focusCard(id) {
    const card = state.cards.get(id);
    if (!card) return;
    card.article.scrollIntoView({ behavior: reducedMotion() ? "auto" : "smooth", block: "start" });
  }

  function renderCameras() {
    const grid = $("#camera-grid");
    grid.replaceChildren();
    state.cards.clear();
    const empty = $("#empty");
    empty.classList.remove("is-error");
    $(".state-icon", empty).innerHTML = icon("camera");
    $("#empty-refresh .btn-label").textContent = "重新读取设备";
    if (!state.cameras.length) {
      empty.hidden = false;
      $("#empty-title").textContent = "还没有找到摄像头";
      $("#empty-text").textContent = "请确认移动爱家账号下已绑定摄像头，然后重新读取设备。";
      $("#mobile-channels").hidden = true;
      $("#channel-nav").replaceChildren();
      updateStats();
      return;
    }
    empty.hidden = true;
    buildNavigation();
    state.cameras.forEach((cam, index) => {
      const card = makeCard(cam, index);
      state.cards.set(cam.id, card);
      grid.appendChild(card.article);
      updateCard(card);
    });
    updateStats();
    if (!state.autoStarted) {
      state.autoStarted = true;
      const first = state.cameras.find((camera) => camera.online) || state.cameras[0];
      if (first && !reducedMotion()) {
        setTimeout(() => {
          if ($("#app").hidden) return;
          const card = state.cards.get(first.id);
          if (card && card.phase === "idle") startLive(card);
        }, 280);
      }
    }
  }

  function destroyHls(hls) { if (hls) { try { hls.destroy(); } catch (e) {} } }
  function destroyCardMedia(card) {
    if (card.hls) destroyHls(card.hls);
    card.hls = null;
    if (card.mseAbort) { try { card.mseAbort.abort(); } catch (e) {} }
    card.mseAbort = null;
    if (card.mseTimer) { clearInterval(card.mseTimer); card.mseTimer = null; }
    if (card.mseUrl) { try { URL.revokeObjectURL(card.mseUrl); } catch (e) {} }
    card.mseUrl = null;
  }
  function supportsFmp4Mse() {
    return !!(window.MediaSource && typeof MediaSource.isTypeSupported === "function" && MediaSource.isTypeSupported('video/mp4; codecs="avc1.4D401F"'));
  }
  function resetVideo(video) { try { video.pause(); } catch (e) {} video.removeAttribute("src"); try { video.load(); } catch (e) {} }

  function startWatch(card) {
    clearWatch(card, true);
    const tick = () => {
      if (!card.watchStart) return;
      const elapsed = Math.max(0, Math.floor((Date.now() - card.watchStart) / 1000));
      const h = Math.floor(elapsed / 3600), m = Math.floor((elapsed % 3600) / 60), s = elapsed % 60;
      card.els.watchTime.textContent = "已观看 " + (h ? h + ":" : "") + pad2(m) + ":" + pad2(s);
    };
    tick();
    card.watchTimer = setInterval(tick, 1000);
  }
  function clearWatch(card, keepStart) {
    clearInterval(card.watchTimer); card.watchTimer = null;
    if (!keepStart) { card.watchStart = 0; card.els.watchTime.textContent = "已观看 00:00"; }
  }

  async function startLive(card) {
    if (isActive(card.phase)) return;
    const run = ++card.runId;
    destroyCardMedia(card);
    clearWatch(card);
    resetVideo(card.els.video);
    card.streamId = null; card.errorMsg = ""; card.muted = true; card.els.video.muted = true;
    const wantMode = supportsFmp4Mse() ? "fmp4" : "hls";
    card.streamMode = wantMode;
    updateMute(card);
    card.phase = "connecting";
    setCurrentChannel(card.cam.id, false);
    updateCard(card);
    let streamId = null;
    try {
      const started = await api("/api/cameras/" + encodeURIComponent(card.cam.id) + "/live", { method: "POST", body: { mode: wantMode } });
      streamId = started.id;
      if (run !== card.runId || card.phase !== "connecting") { api("/api/streams/" + streamId + "/stop", { method: "POST", body: {} }).catch(() => {}); return; }
      card.streamId = streamId;
      let ready = null;
      for (let i = 0; i < 80; i++) {
        if (run !== card.runId || card.phase !== "connecting") return;
        const status = await api("/api/streams/" + streamId);
        if (run !== card.runId || card.phase !== "connecting") return;
        if (status.state === "running") { ready = status; break; }
        if (status.state === "error" || status.state === "ended") throw new Error("视频流没有成功启动，请确认摄像头在线后再试");
        await sleep(300);
      }
      if (!ready) throw new Error("等待视频流超时，请重新连接");
      if (run !== card.runId || card.phase !== "connecting") return;
      attachLive(card, ready, run);
    } catch (e) {
      if (run !== card.runId || card.phase !== "connecting") return;
      card.phase = "error"; card.errorMsg = e.message || "连接失败，请重试"; card.streamId = null; clearWatch(card); updateCard(card);
      if (streamId) api("/api/streams/" + streamId + "/stop", { method: "POST", body: {} }).catch(() => {});
    }
  }

  function attachFmp4Live(card, info, run) {
    const video = card.els.video;
    const ms = new MediaSource();
    const url = URL.createObjectURL(ms);
    card.mseUrl = url;
    const abort = new AbortController();
    card.mseAbort = abort;
    video.src = url;

    ms.addEventListener("sourceopen", async () => {
      if (run !== card.runId) return;
      let sb;
      try {
        sb = ms.addSourceBuffer('video/mp4; codecs="avc1.4D401F"');
        sb.mode = "segments";
      } catch (e) {
        failLive(card, "浏览器不支持低延迟播放，请点击重试");
        return;
      }
      const pending = [];
      let flushing = false;
      const flush = () => {
        if (flushing || sb.updating || !pending.length || ms.readyState !== "open" || run !== card.runId) return;
        flushing = true;
        const chunk = pending.shift();
        try {
          sb.appendBuffer(chunk);
        } catch (e) {
          flushing = false;
          if (e && e.name === "QuotaExceededError") {
            try {
              if (sb.buffered.length) sb.remove(sb.buffered.start(0), Math.max(sb.buffered.start(0), video.currentTime - 1));
            } catch (_) {}
          }
        }
      };
      sb.addEventListener("updateend", () => {
        flushing = false;
        if (run !== card.runId) return;
        if (video.paused && sb.buffered.length) video.play().catch(() => {});
        if (sb.buffered.length) {
          const end = sb.buffered.end(sb.buffered.length - 1);
          const start = sb.buffered.start(0);
          if (end - video.currentTime > 1.2) {
            try { video.currentTime = Math.max(start, end - 0.25); } catch (_) {}
          }
          if (!sb.updating && video.currentTime - start > 8) {
            try { sb.remove(start, video.currentTime - 3); return; } catch (_) {}
          }
        }
        flush();
      });

      card.mseTimer = setInterval(() => {
        if (run !== card.runId || !video.buffered.length) return;
        const end = video.buffered.end(video.buffered.length - 1);
        if (end - video.currentTime > 1.2) {
          try { video.currentTime = Math.max(0, end - 0.25); } catch (_) {}
        }
      }, 1500);

      try {
        const resp = await fetch(info.fmp4 + "?v=" + Date.now(), { credentials: "same-origin", signal: abort.signal });
        if (!resp.ok || !resp.body) throw new Error("stream_http_" + resp.status);
        const reader = resp.body.getReader();
        while (run === card.runId) {
          const { done, value } = await reader.read();
          if (done) break;
          if (value && value.byteLength) {
            if (pending.length > 30) pending.splice(0, pending.length - 10);
            pending.push(value);
            flush();
          }
        }
        if (run === card.runId && isActive(card.phase)) {
          failLive(card, "画面连接中断，请点击重新连接");
        }
      } catch (e) {
        if (abort.signal.aborted || run !== card.runId) return;
        failLive(card, "画面连接中断，请点击重新连接");
      }
    });
  }

  function attachLive(card, info, run) {
    if (info.mode === "fmp4" && info.fmp4 && supportsFmp4Mse()) {
      card.streamMode = "fmp4";
      attachFmp4Live(card, info, run);
      return;
    }
    card.streamMode = "hls";
    const video = card.els.video;
    if (window.Hls && Hls.isSupported()) {
      let mediaRetries = 0, networkRetries = 0;
      const hls = new Hls({
        lowLatencyMode: true,
        liveSyncDurationCount: 1,
        liveMaxLatencyDurationCount: 2.5,
        maxLiveSyncPlaybackRate: 1.5,
        maxBufferLength: 3,
        maxMaxBufferLength: 6,
        backBufferLength: 4,
        manifestLoadingTimeOut: 18000,
        fragLoadingTimeOut: 20000,
        manifestLoadingMaxRetry: 2,
        fragLoadingMaxRetry: 2
      });
      card.hls = hls;
      hls.on(Hls.Events.MANIFEST_PARSED, () => { if (card.hls === hls && run === card.runId) video.play().catch(() => {}); });
      hls.on(Hls.Events.ERROR, (event, data) => {
        if (!data.fatal || card.hls !== hls || run !== card.runId) return;
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR && mediaRetries < 2) { mediaRetries++; hls.recoverMediaError(); return; }
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR && networkRetries < 2) {
          networkRetries++;
          if (card.phase === "live") { card.phase = "buffering"; updateCard(card); }
          setTimeout(() => { if (card.hls === hls && run === card.runId) hls.startLoad(); }, 900);
          return;
        }
        failLive(card, "画面连接中断，请点击重新连接");
      });
      hls.loadSource(info.hls + "?v=" + Date.now());
      hls.attachMedia(video);
    } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = info.hls + "?v=" + Date.now();
      video.play().catch(() => {});
    } else {
      failLive(card, "当前浏览器不支持 HLS 播放，请使用新版 Chrome、Edge、Firefox 或 Safari");
    }
  }

  function failLive(card, message) {
    const id = card.streamId;
    card.runId++;
    destroyCardMedia(card);
    resetVideo(card.els.video);
    clearWatch(card);
    stopPtz(card, true);
    card.phase = "error"; card.errorMsg = message || "画面中断，请重新连接"; card.streamId = null;
    updateCard(card);
    if (id) api("/api/streams/" + id + "/stop", { method: "POST", body: {} }).catch(() => {});
  }

  async function stopLive(card) {
    const id = card.streamId;
    card.runId++;
    destroyCardMedia(card);
    resetVideo(card.els.video);
    clearWatch(card);
    stopPtz(card, true);
    card.phase = "idle"; card.streamId = null; card.errorMsg = "";
    updateCard(card);
    if (id) { try { await api("/api/streams/" + id + "/stop", { method: "POST", body: {} }); } catch (e) {} }
  }

  async function stopAllStreams() {
    const jobs = [];
    state.cards.forEach((card) => { if (isActive(card.phase)) jobs.push(stopLive(card)); });
    await Promise.allSettled(jobs);
  }

  async function playAll() {
    const jobs = [];
    state.cards.forEach((card) => { if (card.cam.online && (card.phase === "idle" || card.phase === "error")) jobs.push(startLive(card)); });
    if (!jobs.length) {
      toast(state.cameras.some((camera) => camera.online) ? "在线摄像头已经在播放" : "当前没有在线摄像头", "info");
      return;
    }
    await Promise.allSettled(jobs);
  }

  function toggleFullscreen(card) {
    const screen = card.els.screen;
    if (document.fullscreenElement) { document.exitFullscreen().catch(() => {}); return; }
    if (screen.requestFullscreen) screen.requestFullscreen().catch(() => {});
    else if (card.els.video.webkitEnterFullscreen) card.els.video.webkitEnterFullscreen();
  }

  bindPtzDock();
  $("#btn-refresh").addEventListener("click", () => loadCameras(true));
  $("#empty-refresh").addEventListener("click", () => loadCameras(true));
  $("#btn-play-all").addEventListener("click", playAll);
  $("#btn-stop-all").addEventListener("click", async () => { await stopAllStreams(); toast("已停止全部视频流", "info"); });
  $("#btn-lock").addEventListener("click", lockApp);

  // -------------------------------------------------------------- overflow menu
  function openMenu(focusFirst) {
    state.menuOpen = true;
    $("#overflow-menu").hidden = false;
    $("#btn-more").setAttribute("aria-expanded", "true");
    if (focusFirst) { const first = $("#overflow-menu .menu-item"); if (first) first.focus(); }
  }
  function closeMenu(returnFocus) {
    if (!state.menuOpen) return;
    state.menuOpen = false;
    $("#overflow-menu").hidden = true;
    $("#btn-more").setAttribute("aria-expanded", "false");
    if (returnFocus) $("#btn-more").focus();
  }
  $("#btn-more").addEventListener("click", () => { if (state.menuOpen) closeMenu(false); else openMenu(false); });
  document.addEventListener("pointerdown", (event) => {
    if (state.menuOpen && !$("#overflow-menu").contains(event.target) && !$("#btn-more").contains(event.target)) closeMenu(false);
  });
  document.addEventListener("keydown", (event) => {
    if (!state.menuOpen) return;
    if (event.key === "Escape") { event.preventDefault(); closeMenu(true); return; }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const items = Array.from(document.querySelectorAll("#overflow-menu .menu-item"));
      const current = items.indexOf(document.activeElement);
      let next = current + (event.key === "ArrowDown" ? 1 : -1);
      if (next < 0) next = items.length - 1; if (next >= items.length) next = 0;
      event.preventDefault(); items[next].focus();
    }
  });
  $("#overflow-menu").addEventListener("click", (event) => {
    const item = event.target.closest("[data-menu-action]");
    if (!item) return;
    const action = item.dataset.menuAction;
    closeMenu(false);
    if (action === "refresh") loadCameras(true);
    else if (action === "lock") lockApp();
    else if (action === "logout") requestLogout();
  });

  // ----------------------------------------------------------------------- PTZ
  function activePtzCard() {
    const card = state.cards.get(state.currentId);
    return card && card.cam.support_ptz ? card : null;
  }

  function bindPtzDock() {
    document.querySelectorAll("#ptz-dock .dpad button").forEach((button) => {
      const direction = Number(button.dataset.dir);
      let heldCard = null;
      const release = () => {
        button.classList.remove("is-pressed");
        const card = heldCard;
        heldCard = null;
        if (card && card.ptzDir === direction) stopPtz(card, true);
      };
      const press = () => {
        const card = activePtzCard();
        if (!card) return;
        heldCard = card;
        button.classList.add("is-pressed"); card.ptzDir = direction;
        sendPtz(card, direction);
        clearInterval(card.ptzTimer);
        card.ptzTimer = setInterval(() => sendPtz(card, direction), 450);
      };
      button.addEventListener("pointerdown", (event) => {
        event.preventDefault();
        if (!activePtzCard()) return;
        try { button.setPointerCapture(event.pointerId); } catch (e) {}
        press();
      });
      button.addEventListener("pointerup", release);
      button.addEventListener("pointercancel", release);
      button.addEventListener("lostpointercapture", release);
      button.addEventListener("contextmenu", (event) => event.preventDefault());
      button.addEventListener("keydown", (event) => {
        if ((event.key === "Enter" || event.key === " ") && !event.repeat) { event.preventDefault(); press(); }
      });
      button.addEventListener("keyup", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); release(); } });
      button.addEventListener("blur", release);
    });
  }

  function closePtzWs(card) {
    if (!card) return;
    if (card.ptzWsPing) { clearInterval(card.ptzWsPing); card.ptzWsPing = null; }
    card.ptzWsReady = false;
    if (card.ptzWs) { try { card.ptzWs.close(); } catch (e) {} }
    card.ptzWs = null;
  }

  function ensureBrowserPtzWs(card) {
    if (card.ptzWs && card.ptzWs.readyState === WebSocket.OPEN && card.ptzWsReady) {
      return Promise.resolve(card.ptzWs);
    }
    return Promise.resolve()
      .then(() => card.ptzWsCfg ? card.ptzWsCfg : api("/api/cameras/" + encodeURIComponent(card.cam.id) + "/ptz-relay"))
      .then((cfg) => {
        card.ptzWsCfg = cfg;
        closePtzWs(card);
        card.ptzWsCmdId = 0;
        return new Promise((resolve, reject) => {
          let settled = false;
          const finish = (fn, val) => { if (!settled) { settled = true; clearTimeout(timer); fn(val); } };
          const ws = new WebSocket(cfg.ws_url);
          ws.binaryType = "arraybuffer";
          card.ptzWs = ws;
          const timer = setTimeout(() => {
            closePtzWs(card);
            finish(reject, new Error("浏览器直连云台通道超时，请检查本地网络是否放行 wsrelay.blurams.cn:50843"));
          }, 8000);
          ws.onopen = () => {
            // Same identity format as the official WebPlayer: the relay only
            // routes sessions whose client id is WEBCLIENT_H5_<timestamp>.
            ws.send(JSON.stringify({
              type: 1,
              token: cfg.token,
              deviceId: "WEBCLIENT_H5_" + Date.now(),
              channelName: "websocket",
              userName: "",
              productKey: cfg.product_key
            }));
          };
          ws.onmessage = async (event) => {
            if (card.ptzWs !== ws) return;
            let raw = event.data;
            try {
              if (raw instanceof Blob) raw = await raw.text();
              else if (raw instanceof ArrayBuffer) raw = new TextDecoder("utf-8").decode(raw);
            } catch (e) { return; }
            if (card.ptzWs !== ws) return;
            let data = null;
            try { data = typeof raw === "string" ? JSON.parse(raw) : null; } catch (e) { return; }
            if (!data) return;
            if (data.type === 100) {
              if (data.result && data.result !== 0) {
                closePtzWs(card);
                card.ptzWsCfg = null;
                if (!card.ptzWsCfgRetried) {
                  card.ptzWsCfgRetried = true;
                  finish(resolve, ensureBrowserPtzWs(card));
                  return;
                }
                card.ptzWsCfgRetried = false;
                finish(reject, new Error("云台通道认证失败（" + data.result + "）"));
                return;
              }
              card.ptzWsCfgRetried = false;
              card.ptzWsReady = true;
              card.ptzWsPing = setInterval(() => {
                if (ws.readyState === WebSocket.OPEN) {
                  ws.send(JSON.stringify({ type: 7, cmdId: ++card.ptzWsCmdId }));
                }
              }, 10000);
              finish(resolve, ws);
            }
          };
          ws.onerror = () => {
            closePtzWs(card);
            finish(reject, new Error("浏览器无法连接云台通道 wsrelay.blurams.cn:50843（如开了代理请将其设为直连）"));
          };
          ws.onclose = () => {
            if (card.ptzWs === ws) closePtzWs(card);
            finish(reject, new Error("云台通道连接已断开"));
          };
        });
      });
  }

  async function sendBrowserPtz(card, direction) {
    const dirMap = { 1: 3, 2: 4, 3: 1, 4: 2 };
    const value = dirMap[direction];
    if (value === undefined) return;
    const ws = await ensureBrowserPtzWs(card);
    const cfg = card.ptzWsCfg;
    // Field-for-field copy of WebPlayer.setPtz(): cmdId is always 1, every
    // step gets a fresh random msgSession and single-channel cameras send
    // channelNo 0.
    const payload = {
      cmdId: 1,
      type: 3,
      cameraId: cfg.camera_id,
      channelNo: Number(cfg.channel_no) || 0,
      msg: {
        msgSession: Math.floor(Math.random() * 1e9),
        msgSequence: 0,
        msgTimeStamp: Date.now(),
        msgCategory: "camera",
        msgContent: { request: 1793, requestParams: { value: value }, subRequest: 5 }
      }
    };
    try {
      if (ws.readyState !== WebSocket.OPEN) throw new Error("云台通道连接已断开");
      ws.send(JSON.stringify(payload));
    } catch (e) {
      closePtzWs(card);
      throw new Error("云台通道连接已断开");
    }
  }

  function queuePtz(card, direction, action) {
    if (card.useBrowserPtz) {
      if (action === "stop") return Promise.resolve({ ok: true });
      const run = card.ptzChain.catch(() => {}).then(() => sendBrowserPtz(card, direction));
      card.ptzChain = run.catch(() => {});
      return run;
    }
    const run = card.ptzChain.catch(() => {}).then(() => api("/api/cameras/" + encodeURIComponent(card.cam.id) + "/ptz", { method: "POST", body: { direction: direction, action: action } }));
    card.ptzChain = run.catch(() => {});
    return run;
  }

  function stopPtz(card, notify) {
    const direction = card.ptzDir;
    clearInterval(card.ptzTimer); card.ptzTimer = null; card.ptzDir = 0;
    document.querySelectorAll("#ptz-dock .dpad button.is-pressed").forEach((button) => button.classList.remove("is-pressed"));
    if (notify && direction && card.cam && card.cam.id && !card.useBrowserPtz) queuePtz(card, direction, "stop").catch(() => {});
  }

  async function sendPtz(card, direction) {
    if (card.ptzBusy || !card.cam.support_ptz) return;
    card.ptzBusy = true;
    try {
      if (card.useBrowserPtz) {
        try {
          await sendBrowserPtz(card, direction);
          return;
        } catch (wsErr) {
          // Direct browser access failed: try the server-side relay socket.
          card.useBrowserPtz = false;
          try {
            const res = await queuePtz(card, direction, "start");
            if (res && res.fallback === "wsrelay") {
              card.useBrowserPtz = true;
              const both = new Error(wsErr.message + "；服务器线路同样无法连接云台中继");
              both.browserMessage = wsErr.message;
              throw both;
            }
            return;
          } catch (serverErr) {
            card.useBrowserPtz = true;
            if (serverErr && serverErr.browserMessage) throw serverErr;
            if (serverErr && (serverErr.fallback === "wsrelay" || serverErr.code === "wsrelay_unreachable" || serverErr.status === 502)) throw wsErr;
            throw serverErr;
          }
        }
      }
      let res;
      try {
        res = await queuePtz(card, direction, "start");
      } catch (e) {
        if (e.code === "wsrelay_unreachable" || e.status === 502) {
          card.useBrowserPtz = true;
          await sendBrowserPtz(card, direction);
          return;
        }
        throw e;
      }
      if (res && res.fallback === "wsrelay") {
        card.useBrowserPtz = true;
        await sendBrowserPtz(card, direction);
      }
    } catch (e) {
      if (e.status !== 401) toast("云台没有响应：" + e.message, "error");
      stopPtz(card, false);
    } finally {
      card.ptzBusy = false;
    }
  }

  // ------------------------------------------------------------------- logout
  function requestLogout() {
    state.confirm.onAccept = performLogout;
    state.confirm.busy = false;
    $("#confirm-title").textContent = "退出爱家账号？";
    $("#confirm-desc").textContent = "服务器将删除保存的登录凭据，正在观看的直播会立即停止。下次使用需要重新扫码。";
    $("#confirm-accept .btn-label").textContent = "退出并清除凭据";
    setBusy($("#confirm-accept"), false);
    setBusy($("#confirm-cancel"), false);
    const dialog = $("#confirm-dialog");
    if (!dialog.open) dialog.showModal();
    $("#confirm-cancel").focus();
  }

  async function performLogout() {
    await stopAllStreams();
    try {
      await api("/api/account/logout", { method: "POST", body: {} });
      state.account = { logged_in: false };
      state.cameras = [];
      if ($("#confirm-dialog").open) $("#confirm-dialog").close();
      toast("已退出爱家账号，登录凭据已清除", "success");
      showLink();
    } catch (e) {
      if (e.status !== 401) toast(e.message || "退出没有完成，请重试", "error");
    }
  }

  $("#btn-logout").addEventListener("click", requestLogout);
  $("#confirm-cancel").addEventListener("click", () => { if (!state.confirm.busy) $("#confirm-dialog").close(); });
  $("#confirm-dialog").addEventListener("cancel", (event) => { event.preventDefault(); if (!state.confirm.busy) $("#confirm-dialog").close(); });
  $("#confirm-accept").addEventListener("click", async () => {
    if (state.confirm.busy || !state.confirm.onAccept) return;
    state.confirm.busy = true;
    setBusy($("#confirm-cancel"), true);
    setBusy($("#confirm-accept"), true);
    try { await state.confirm.onAccept(); }
    finally { state.confirm.busy = false; setBusy($("#confirm-cancel"), false); setBusy($("#confirm-accept"), false); }
  });

  // ----------------------------------------------------------------- playback
  function localDate(value) { return value.getFullYear() + "-" + pad2(value.getMonth() + 1) + "-" + pad2(value.getDate()); }
  function clock(seconds) { const d = new Date(seconds * 1000); return pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds()); }
  function duration(seconds) { const value = Math.max(0, Math.round(seconds)); const h = Math.floor(value / 3600), m = Math.floor((value % 3600) / 60), s = value % 60; return (h ? h + ":" : "") + pad2(m) + ":" + pad2(s); }

  function destroyPbMedia() {
    if (state.pb.hls) destroyHls(state.pb.hls);
    state.pb.hls = null;
    const video = $("#pb-video");
    resetVideo(video);
    video.onplaying = null; video.onended = null;
    $("#pb-loading").hidden = true;
    $("#pb-stop").hidden = true;
  }

  function setPbPlaceholder(show) { $("#pb-placeholder").hidden = !show; }

  function updatePbSourceButtons(source) {
    $("#pb-src-sd").setAttribute("aria-pressed", source === "sd" ? "true" : "false");
    $("#pb-src-cloud").setAttribute("aria-pressed", source === "cloud" ? "true" : "false");
    $("#pb-kicker").textContent = source === "sd" ? "内存卡录像" : "云端录像";
  }

  function openPlayback(card) {
    if (!card || $("#confirm-dialog").open) return;
    const pb = state.pb;
    pb.cam = card.cam; pb.segments = []; pb.activeIndex = -1; pb.streamId = null; pb.starting = false; pb.querySeq++; pb.runId++; pb.source = "auto";
    $("#pb-title").textContent = card.cam.name + " · 录像回放";
    $("#pb-date").value = localDate(new Date());
    $("#pb-list").replaceChildren();
    $("#pb-hint").textContent = "正在查询当天的录像…";
    $("#pb-status").textContent = "等待选择录像片段";
    updatePbSourceButtons("sd");
    setBusy($("#pb-search"), false);
    destroyPbMedia(); setPbPlaceholder(true);
    const dialog = $("#playback-dialog");
    dialog.showModal();
    document.body.classList.add("modal-open");
    querySegments("auto");
  }

  async function stopPbPlayback(updateStatus) {
    const pb = state.pb;
    const id = pb.streamId;
    pb.runId++; pb.starting = false; pb.activeIndex = -1; pb.streamId = null;
    destroyPbMedia(); setPbPlaceholder(true);
    if (updateStatus) $("#pb-status").textContent = "回放已停止";
    document.querySelectorAll(".pb-segment").forEach((button) => button.setAttribute("aria-pressed", "false"));
    if (id) { try { await api("/api/streams/" + id + "/stop", { method: "POST", body: {} }); } catch (e) {} }
  }

  async function closePlayback() {
    const pb = state.pb;
    if (!pb.cam) return;
    const id = pb.streamId;
    pb.runId++; pb.starting = false; pb.streamId = null; pb.cam = null; pb.querySeq++;
    destroyPbMedia(); setPbPlaceholder(true);
    const dialog = $("#playback-dialog");
    if (dialog.open) dialog.close();
    document.body.classList.remove("modal-open");
    if (id) { try { await api("/api/streams/" + id + "/stop", { method: "POST", body: {} }); } catch (e) {} }
  }

  function forceClosePlayback() {
    const pb = state.pb;
    pb.runId++; pb.starting = false; pb.streamId = null; pb.cam = null; pb.querySeq++;
    destroyPbMedia(); setPbPlaceholder(true);
    const dialog = $("#playback-dialog");
    if (dialog.open) dialog.close();
    document.body.classList.remove("modal-open");
  }

  async function querySegments(requestedSource) {
    const pb = state.pb;
    if (!pb.cam) return;
    const value = $("#pb-date").value;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) { toast("请选择一个有效日期", "error"); return; }
    const src = requestedSource || pb.source || "auto";
    const parts = value.split("-").map(Number);
    const start = Math.floor(new Date(parts[0], parts[1] - 1, parts[2], 0, 0, 0, 0).getTime() / 1000);
    const seq = ++pb.querySeq;
    const list = $("#pb-list");
    list.innerHTML = '<div class="pb-list-skeleton" aria-hidden="true"><span></span><span></span><span></span></div>';
    $("#pb-hint").textContent = src === "sd" ? "正在查询当天的内存卡录像…" : src === "cloud" ? "正在查询当天的云录像…" : "正在查询当天的录像…";
    const button = $("#pb-search"); setBusy(button, true);
    try {
      const data = await api("/api/cameras/" + encodeURIComponent(pb.cam.id) + "/playback?start=" + start + "&end=" + (start + 86400) + "&source=" + encodeURIComponent(src));
      if (seq !== pb.querySeq) return;
      pb.segments = data.segments || [];
      pb.source = data.source || (src === "auto" ? "cloud" : src);
      updatePbSourceButtons(pb.source);
      const label = pb.source === "sd" ? "内存卡录像" : "云端录像";
      list.replaceChildren();
      $("#pb-hint").textContent = pb.segments.length ? "共 " + pb.segments.length + " 段" + label + "，选择一段播放" : "当天没有" + label;
      if (!pb.segments.length) {
        const empty = document.createElement("p"); empty.className = "pb-empty-inline"; empty.textContent = "这一天没有可回放的" + label + "。可以切换来源或换一个日期再查。"; list.appendChild(empty);
        return;
      }
      pb.segments.forEach((segment, index) => {
        const item = document.createElement("button");
        item.type = "button"; item.className = "pb-segment"; item.setAttribute("aria-pressed", pb.activeIndex === index ? "true" : "false");
        item.innerHTML = '<span class="seg-glyph" aria-hidden="true">' + icon("play") + '</span><span class="seg-copy"><span class="seg-time"></span><span class="seg-duration"></span></span>';
        $(".seg-time", item).textContent = clock(segment.start) + " – " + clock(segment.end);
        $(".seg-duration", item).textContent = "时长 " + duration(segment.end - segment.start);
        item.addEventListener("click", () => playSegment(index));
        list.appendChild(item);
      });
    } catch (e) {
      if (seq !== pb.querySeq || e.status === 401) return;
      list.replaceChildren();
      const error = document.createElement("p"); error.className = "pb-empty-inline"; error.textContent = "查询没有成功：" + e.message; list.appendChild(error);
      $("#pb-hint").textContent = "录像查询失败";
    } finally {
      if (seq === pb.querySeq) setBusy(button, false);
    }
  }

  $("#pb-src-sd").addEventListener("click", () => { state.pb.source = "sd"; updatePbSourceButtons("sd"); querySegments("sd"); });
  $("#pb-src-cloud").addEventListener("click", () => { state.pb.source = "cloud"; updatePbSourceButtons("cloud"); querySegments("cloud"); });

  async function playSegment(index) {
    const pb = state.pb;
    if (!pb.cam || pb.starting) return;
    const segment = pb.segments[index];
    if (!segment) return;
    const run = ++pb.runId;
    const oldId = pb.streamId;
    pb.starting = true; pb.activeIndex = index; pb.streamId = null;
    destroyPbMedia();
    if (oldId) api("/api/streams/" + oldId + "/stop", { method: "POST", body: {} }).catch(() => {});
    document.querySelectorAll(".pb-segment").forEach((button, i) => button.setAttribute("aria-pressed", i === index ? "true" : "false"));
    setPbPlaceholder(false);
    $("#pb-loading").hidden = false;
    $("#pb-status").textContent = "正在创建回放会话…";
    const camId = pb.cam.id;
    let streamId = null;
    try {
      const started = await api("/api/cameras/" + encodeURIComponent(camId) + "/playback", { method: "POST", body: { start: segment.start, end: segment.end, source: pb.source === "sd" ? "sd" : "cloud" } });
      streamId = started.id;
      if (run !== pb.runId || pb.activeIndex !== index) { api("/api/streams/" + streamId + "/stop", { method: "POST", body: {} }).catch(() => {}); return; }
      pb.streamId = streamId;
      let ready = null;
      for (let i = 0; i < 60; i++) {
        if (run !== pb.runId || pb.activeIndex !== index) return;
        const status = await api("/api/streams/" + streamId);
        if (run !== pb.runId || pb.activeIndex !== index) return;
        if (status.state === "running" || status.state === "ended") { ready = status; break; }
        if (status.state === "error") throw new Error("回放视频没有成功载入，该时段录像可能已经失效");
        await sleep(650);
      }
      if (!ready) throw new Error("等待回放视频超时，请稍后再试");
      if (run !== pb.runId || pb.activeIndex !== index) return;
      attachPlayback(ready, index, run);
    } catch (e) {
      if (run !== pb.runId || pb.activeIndex !== index) return;
      pb.starting = false;
      $("#pb-loading").hidden = true; setPbPlaceholder(true);
      $("#pb-status").textContent = e.message || "回放载入失败";
      if (e.status !== 401) toast("回放没有成功载入：" + (e.message || "未知错误"), "error");
      if (streamId) { api("/api/streams/" + streamId + "/stop", { method: "POST", body: {} }).catch(() => {}); pb.streamId = null; }
    }
  }

  function attachPlayback(info, index, run) {
    const pb = state.pb;
    const video = $("#pb-video");
    pb.starting = false;
    $("#pb-status").textContent = "正在载入回放…";
    $("#pb-stop").hidden = false;
    video.onplaying = () => {
      if (pb.runId !== run || pb.activeIndex !== index) return;
      $("#pb-loading").hidden = true; setPbPlaceholder(false);
      $("#pb-status").textContent = "云回放播放中";
    };
    video.onended = () => { if (pb.runId === run) $("#pb-status").textContent = "回放播放结束"; };
    const startPlay = () => {
      video.muted = false;
      const attempt = video.play();
      if (attempt && attempt.catch) attempt.catch(() => { video.muted = true; video.play().catch(() => {}); });
    };
    if (window.Hls && Hls.isSupported()) {
      let networkRetries = 0;
      const hls = new Hls({ maxBufferLength: 30, backBufferLength: 30, manifestLoadingTimeOut: 20000, fragLoadingTimeOut: 30000 });
      pb.hls = hls;
      hls.on(Hls.Events.MANIFEST_PARSED, () => { if (pb.hls === hls && pb.runId === run) startPlay(); });
      hls.on(Hls.Events.ERROR, (event, data) => {
        if (!data.fatal || pb.hls !== hls || pb.runId !== run) return;
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR) { hls.recoverMediaError(); return; }
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR && networkRetries < 2) { networkRetries++; $("#pb-status").textContent = "回放缓冲中…"; setTimeout(() => { if (pb.hls === hls && pb.runId === run) hls.startLoad(); }, 900); return; }
        if (pb.runId === run) {
          $("#pb-loading").hidden = true; setPbPlaceholder(true); $("#pb-status").textContent = "回放播放中断，请重新选择该时段";
          toast("回放播放中断，请重新选择该时段", "error");
        }
      });
      hls.loadSource(info.hls + "?v=" + Date.now());
      hls.attachMedia(video);
    } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = info.hls + "?v=" + Date.now();
      startPlay();
    } else {
      $("#pb-loading").hidden = true; setPbPlaceholder(true); $("#pb-status").textContent = "当前浏览器不支持 HLS 回放";
    }
  }

  $("#pb-close").addEventListener("click", closePlayback);
  $("#pb-search").addEventListener("click", querySegments);
  $("#pb-date").addEventListener("change", querySegments);
  $("#pb-stop").addEventListener("click", () => stopPbPlayback(true));
  $("#playback-dialog").addEventListener("cancel", (event) => { event.preventDefault(); closePlayback(); });
  $("#playback-dialog").addEventListener("click", (event) => {
    const dialog = event.currentTarget;
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closePlayback();
  });
  $("#confirm-dialog").addEventListener("click", (event) => { if (event.target === event.currentTarget) event.preventDefault(); });

  window.addEventListener("DOMContentLoaded", boot);
})();
