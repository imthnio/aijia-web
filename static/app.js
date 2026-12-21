/* Aijia Web frontend — vanilla JS, hls.js and qrcode-generator (both vendored). */
(function () {
  "use strict";

  const $ = (sel, root) => (root || document).querySelector(sel);
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const SVG = {
    cam: '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8.5A2.5 2.5 0 0 1 5.5 6h8A2.5 2.5 0 0 1 16 8.5v7a2.5 2.5 0 0 1-2.5 2.5h-8A2.5 2.5 0 0 1 3 15.5z"/><path d="M16 10.2l4.1-2.3a.8.8 0 0 1 1.2.7v6.8a.8.8 0 0 1-1.2.7L16 13.8z"/></svg>',
    volume: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M16 9a4.2 4.2 0 0 1 0 6"/><path d="M18.6 6.5a7.8 7.8 0 0 1 0 11"/></svg>',
    mute: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M16.5 9.5l5 5M21.5 9.5l-5 5"/></svg>',
    expand: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H3v5M16 3h5v5M8 21H3v-5M16 21h5v-5"/></svg>',
    stop: '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>',
    play: '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M8 5.5v13l11-6.5z"/></svg>',
    clock: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2" stroke-linecap="round"/></svg>'
  };

  const state = {
    csrf: null,
    account: { logged_in: false },
    cameras: [],
    cards: new Map(),
    autoStarted: false,
    qr: { active: false, id: null, expiresAt: 0, pollTimer: null, tickTimer: null, polling: false },
    pb: { cam: null, hls: null, streamId: null, segments: [], activeIndex: -1, seq: 0, starting: false }
  };

  function toast(message, kind, timeout) {
    const root = $("#toasts");
    const node = document.createElement("div");
    node.className = "toast" + (kind ? " " + kind : "");
    node.textContent = message;
    root.appendChild(node);
    setTimeout(() => { node.style.opacity = "0"; node.style.transition = "opacity .2s"; setTimeout(() => node.remove(), 220); }, timeout || 3600);
  }

  async function api(path, options) {
    const opts = Object.assign({ credentials: "same-origin", headers: { "Accept": "application/json" } }, options || {});
    if (opts.body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const method = (opts.method || "GET").toUpperCase();
    if (method !== "GET" && state.csrf) opts.headers["X-CSRF-Token"] = state.csrf;
    let resp;
    try {
      resp = await fetch(path, opts);
    } catch (e) {
      const err = new Error("无法连接服务器，请检查网络后重试");
      err.network = true;
      throw err;
    }
    let data = null;
    try { data = await resp.json(); } catch (e) { data = null; }
    if (!resp.ok) {
      const info = data && data.error ? data.error : {};
      const err = new Error(info.message || ("请求失败（" + resp.status + "）"));
      err.status = resp.status;
      err.code = info.code || "";
      if (resp.status === 401 && path !== "/api/auth/login" && path !== "/api/auth/status") {
        state.csrf = null;
        showGate();
      }
      throw err;
    }
    return data;
  }

  // ------------------------------------------------------------ routing/views
  function hideAll() {
    ["gate", "link", "app"].forEach((id) => $("#" + id).classList.add("hidden"));
  }

  function showGate() {
    stopQr();
    hideAll();
    $("#gate").classList.remove("hidden");
    $("#gate-password").value = "";
    $("#gate-error").textContent = "";
    setTimeout(() => { try { $("#gate-password").focus(); } catch (e) {} }, 60);
  }

  function showLink() {
    hideAll();
    $("#link").classList.remove("hidden");
    startQr();
  }

  function showApp() {
    stopQr();
    hideAll();
    $("#app").classList.remove("hidden");
    $("#account-phone").textContent = state.account.phone || "已绑定";
    loadCameras(false);
  }

  async function boot() {
    try {
      const status = await api("/api/auth/status");
      state.csrf = status.csrf || null;
      state.account = status.account || { logged_in: false };
      if (!status.authenticated) { showGate(); return; }
      if (status.account && status.account.logged_in) showApp(); else showLink();
    } catch (e) {
      showGate();
      $("#gate-error").textContent = e.message || "初始化失败";
    }
  }

  // ------------------------------------------------------------------ gate
  $("#gate-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const password = $("#gate-password").value;
    if (!password) { $("#gate-error").textContent = "请输入访问密码"; return; }
    const btn = $("#gate-submit");
    btn.classList.add("loading"); btn.disabled = true; $("#gate-error").textContent = "";
    try {
      const result = await api("/api/auth/login", { method: "POST", body: { password: password } });
      state.csrf = result.csrf;
      state.account = result.account || { logged_in: false };
      if (state.account.logged_in) showApp(); else showLink();
    } catch (e) {
      $("#gate-error").textContent = e.message || "登录失败";
      $("#gate-password").select();
    } finally {
      btn.classList.remove("loading"); btn.disabled = false;
    }
  });
  $("#gate-eye").addEventListener("click", () => {
    const input = $("#gate-password");
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    $("#gate-eye").textContent = show ? "隐藏" : "显示";
  });

  // -------------------------------------------------------------------- QR
  function stopQr() {
    state.qr.active = false;
    clearInterval(state.qr.pollTimer); clearInterval(state.qr.tickTimer);
    state.qr.pollTimer = null; state.qr.tickTimer = null;
  }

  function drawQr(text) {
    const canvas = $("#qr-canvas");
    const qr = qrcode(0, "M");
    qr.addData(text);
    qr.make();
    const count = qr.getModuleCount();
    const quiet = 4;
    const total = count + quiet * 2;
    const cell = Math.max(2, Math.floor(536 / total));
    const pixels = cell * total;
    canvas.width = pixels; canvas.height = pixels;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#ffffff"; ctx.fillRect(0, 0, pixels, pixels);
    ctx.fillStyle = "#06141b";
    for (let row = 0; row < count; row++) {
      for (let col = 0; col < count; col++) {
        if (qr.isDark(row, col)) ctx.fillRect((col + quiet) * cell, (row + quiet) * cell, cell, cell);
      }
    }
  }

  function setQrStatus(text, isError) {
    $("#qr-status").textContent = text;
    $("#qr-dot").classList.toggle("error", !!isError);
  }

  function qrExpire(message) {
    stopQr();
    setQrStatus(message || "二维码已过期，请刷新", true);
    $("#qr-dim").classList.remove("hidden");
    $("#qr-count").textContent = "";
  }

  function updateQrCount() {
    if (!state.qr.expiresAt) return;
    const left = Math.max(0, Math.ceil((state.qr.expiresAt - Date.now()) / 1000));
    const m = String(Math.floor(left / 60)).padStart(2, "0");
    const s = String(left % 60).padStart(2, "0");
    $("#qr-count").textContent = "二维码有效期 " + m + ":" + s;
    if (left <= 0 && state.qr.active) qrExpire("二维码已过期，请点击刷新");
  }

  async function startQr() {
    stopQr();
    const refresh = $("#qr-refresh");
    refresh.classList.add("loading"); refresh.disabled = true;
    $("#qr-dim").classList.add("hidden");
    setQrStatus("正在生成二维码…", false);
    $("#qr-count").textContent = "";
    try {
      const data = await api("/api/account/qr", { method: "POST", body: {} });
      drawQr(data.qr_url);
      state.qr.active = true;
      state.qr.id = data.id;
      state.qr.expiresAt = Date.now() + (data.expires_in || 600) * 1000;
      state.qr.polling = false;
      setQrStatus("等待手机扫码", false);
      updateQrCount();
      state.qr.tickTimer = setInterval(updateQrCount, 250);
      state.qr.pollTimer = setInterval(pollQr, 1600);
    } catch (e) {
      if (e.status === 401) return;
      setQrStatus(e.message || "二维码生成失败", true);
      $("#qr-dim").classList.remove("hidden");
      $("#qr-dim").firstElementChild.textContent = "生成失败，请刷新";
    } finally {
      refresh.classList.remove("loading"); refresh.disabled = false;
    }
  }

  async function pollQr() {
    if (!state.qr.active || state.qr.polling) return;
    if (Date.now() > state.qr.expiresAt) { qrExpire("二维码已过期，请点击刷新"); return; }
    state.qr.polling = true;
    const id = state.qr.id;
    try {
      const result = await api("/api/account/qr/" + encodeURIComponent(id));
      if (!state.qr.active || state.qr.id !== id) return;
      if (result.state === "success") {
        stopQr();
        state.account = result.account || { logged_in: true };
        toast("爱家账号已连接", "success");
        showApp();
      } else if (result.state === "expired") {
        qrExpire(result.message || "二维码已过期，请刷新");
      } else if (result.state === "error") {
        qrExpire(result.message || "登录失败，请刷新二维码");
      } else {
        setQrStatus(result.message || "等待手机扫码确认", false);
      }
    } catch (e) {
      if (state.qr.active && e.status !== 401) setQrStatus("网络波动，正在重试…", false);
    } finally {
      state.qr.polling = false;
    }
  }

  $("#qr-refresh").addEventListener("click", startQr);
  $("#link-lock").addEventListener("click", lockApp);

  // -------------------------------------------------------------- dashboard
  function notice(message, isError) {
    const el = $("#notice");
    if (!message) { el.classList.add("hidden"); return; }
    el.textContent = message;
    el.classList.toggle("error", !!isError);
    el.classList.remove("hidden");
  }

  function updateStats() {
    $("#stat-total").textContent = String(state.cameras.length);
    $("#stat-online").textContent = String(state.cameras.filter((c) => c.online).length);
    let viewing = 0;
    state.cards.forEach((card) => { if (card.phase === "live") viewing++; });
    $("#stat-viewing").textContent = String(viewing);
  }

  function setBtnLoading(btn, loading) {
    btn.classList.toggle("loading", loading);
    btn.disabled = loading;
  }

  async function loadCameras(isRefresh) {
    const refreshBtn = $("#btn-refresh");
    if (isRefresh) { await stopAllStreams(); state.autoStarted = false; }
    setBtnLoading(refreshBtn, true);
    notice("正在读取摄像头列表…", false);
    try {
      const data = await api("/api/cameras");
      state.cameras = Array.isArray(data.cameras) ? data.cameras : [];
      renderCameras();
      notice("", false);
    } catch (e) {
      if (e.status === 401) return;
      notice("读取摄像头失败：" + e.message, true);
      if (!state.cards.size) {
        $("#empty").classList.remove("hidden");
        $("#empty-title").textContent = "读取设备失败";
        $("#empty-text").textContent = e.message;
      }
    } finally {
      setBtnLoading(refreshBtn, false);
    }
  }

  function makeCard(cam) {
    const article = document.createElement("article");
    article.className = "camera-card";
    article.innerHTML =
      '<div class="cam-head"><div class="cam-main"><div class="cam-title"></div><div class="cam-meta"></div></div><span class="status-pill"></span></div>' +
      '<div class="viewer">' +
        '<video playsinline muted autoplay preload="none"></video>' +
        '<div class="viewer-placeholder"><div class="cam-glyph">' + SVG.cam + '</div><p class="hint-main">点击查看实时画面</p><p class="hint-sub">通过服务器安全转码播放</p></div>' +
        '<div class="viewer-busy hidden"><span class="spinner"></span><p class="busy-text">正在建立安全视频流…</p></div>' +
        '<div class="viewer-error hidden"><strong>视频暂时无法播放</strong><span class="error-text"></span><button class="btn btn-soft btn-small retry-btn">重新连接</button></div>' +
        '<div class="live-badge hidden"><i></i>直播中</div>' +
        '<div class="viewer-tools hidden"><button class="tool-btn mute-btn" title="取消静音" aria-label="取消静音"></button><button class="tool-btn fullscreen-btn" title="全屏" aria-label="全屏">' + SVG.expand + '</button><button class="tool-btn stop-btn" title="停止直播" aria-label="停止直播">' + SVG.stop + '</button></div>' +
      '</div>' +
      '<div class="cam-foot"><div class="cam-tags"><span class="mini-tag tag-model"></span><span class="mini-tag">H.264 转码</span></div><div class="cam-actions"><button class="btn btn-soft live-btn">观看直播</button><button class="btn btn-soft playback-btn">' + SVG.clock + '云回放</button></div></div>' +
      '<div class="ptz-panel hidden"><div class="ptz-label"><strong>云台控制</strong>按住方向键转动镜头</div><div class="dpad"><button class="up" data-dir="1" aria-label="向上">▲</button><button class="left" data-dir="3" aria-label="向左">◀</button><button class="down" data-dir="2" aria-label="向下">▼</button><button class="right" data-dir="4" aria-label="向右">▶</button></div></div>';
    $(".cam-title", article).textContent = cam.name;
    $(".cam-meta", article).textContent = cam.model + " · ID " + String(cam.id).slice(-6).toUpperCase();
    const pill = $(".status-pill", article);
    pill.textContent = cam.online ? "在线" : "离线";
    pill.classList.add(cam.online ? "online" : "offline");
    $(".tag-model", article).textContent = cam.model;
    if (!cam.online) {
      $(".viewer-offline-note") || $(".hint-sub", article).insertAdjacentHTML("afterend", '<span class="viewer-offline-note">设备显示为离线，仍可尝试连接</span>');
    }
    const card = {
      cam: cam, article: article, phase: "idle", streamId: null, hls: null, errorMsg: "", muted: true, ptzTimer: null, ptzBusy: false,
      els: {
        video: $("video", article), viewer: $(".viewer", article), placeholder: $(".viewer-placeholder", article), busy: $(".viewer-busy", article), busyText: $(".busy-text", article),
        errorBox: $(".viewer-error", article), errorText: $(".error-text", article), retry: $(".retry-btn", article), liveBadge: $(".live-badge", article), tools: $(".viewer-tools", article),
        mute: $(".mute-btn", article), fullscreen: $(".fullscreen-btn", article), stop: $(".stop-btn", article), liveBtn: $(".live-btn", article), playbackBtn: $(".playback-btn", article), ptz: $(".ptz-panel", article)
      }
    };
    $(".viewer-placeholder", article).addEventListener("click", () => { if (card.phase === "idle" || card.phase === "error") startLive(card); });
    card.els.retry.addEventListener("click", (e) => { e.stopPropagation(); startLive(card); });
    card.els.liveBtn.addEventListener("click", () => { if (card.phase === "starting" || card.phase === "live") stopLive(card); else startLive(card); });
    card.els.stop.addEventListener("click", (e) => { e.stopPropagation(); stopLive(card); });
    card.els.mute.addEventListener("click", (e) => { e.stopPropagation(); card.muted = !card.muted; card.els.video.muted = card.muted; updateMuteIcon(card); });
    card.els.fullscreen.addEventListener("click", (e) => { e.stopPropagation(); toggleFullscreen(card); });
    card.els.playbackBtn.addEventListener("click", () => openPlayback(card.cam));
    card.els.video.addEventListener("dblclick", () => toggleFullscreen(card));
    if (cam.support_ptz) bindPtz(card);
    updateMuteIcon(card);
    return card;
  }

  function updateMuteIcon(card) {
    card.els.mute.innerHTML = card.muted ? SVG.mute : SVG.volume;
    card.els.mute.title = card.muted ? "取消静音" : "静音";
  }

  function renderCameras() {
    const grid = $("#camera-grid");
    grid.replaceChildren();
    state.cards.clear();
    const empty = $("#empty");
    if (!state.cameras.length) {
      empty.classList.remove("hidden");
      $("#empty-title").textContent = "还没有找到摄像头";
      $("#empty-text").textContent = "请确认移动爱家账号下已绑定摄像头，然后点击重新读取设备。";
      updateStats();
      return;
    }
    empty.classList.add("hidden");
    state.cameras.forEach((cam, index) => {
      const card = makeCard(cam);
      card.article.style.animationDelay = Math.min(index * 55, 330) + "ms";
      state.cards.set(cam.id, card);
      grid.appendChild(card.article);
      updateCard(card);
    });
    updateStats();
    if (!state.autoStarted) {
      state.autoStarted = true;
      const first = state.cameras.find((c) => c.online) || state.cameras[0];
      if (first) setTimeout(() => { const card = state.cards.get(first.id); if (card && card.phase === "idle") startLive(card); }, 280);
    }
  }

  function updateCard(card) {
    const e = card.els, phase = card.phase;
    e.placeholder.classList.toggle("hidden", phase === "starting" || phase === "live" || phase === "error");
    e.placeholder.classList.toggle("clickable", phase === "idle");
    e.busy.classList.toggle("hidden", phase !== "starting");
    e.errorBox.classList.toggle("hidden", phase !== "error");
    e.errorText.textContent = card.errorMsg || "";
    e.liveBadge.classList.toggle("hidden", phase !== "live");
    e.tools.classList.toggle("hidden", phase !== "live" && phase !== "starting");
    e.ptz.classList.toggle("hidden", !card.cam.support_ptz || phase !== "live");
    card.article.classList.toggle("is-live", phase === "live");
    e.liveBtn.disabled = false;
    e.liveBtn.classList.remove("loading");
    if (phase === "starting") { e.liveBtn.textContent = "停止连接"; e.busyText.textContent = "正在建立安全视频流…"; }
    else if (phase === "live") { e.liveBtn.textContent = "停止直播"; }
    else if (phase === "error") { e.liveBtn.textContent = "重试直播"; }
    else { e.liveBtn.textContent = "观看直播"; }
    e.playbackBtn.disabled = phase === "starting";
    updateStats();
  }

  function destroyHls(hls) {
    if (!hls) return;
    try { hls.destroy(); } catch (e) {}
  }

  function resetVideo(video) {
    try { video.pause(); } catch (e) {}
    video.removeAttribute("src");
    try { video.load(); } catch (e) {}
  }

  async function startLive(card) {
    if (card.phase === "starting" || card.phase === "live") return;
    destroyHls(card.hls); card.hls = null;
    resetVideo(card.els.video);
    card.phase = "starting"; card.errorMsg = ""; card.streamId = null; card.muted = true; card.els.video.muted = true; updateMuteIcon(card);
    updateCard(card);
    let streamId = null;
    try {
      const started = await api("/api/cameras/" + encodeURIComponent(card.cam.id) + "/live", { method: "POST", body: {} });
      streamId = started.id;
      if (card.phase !== "starting") { api("/api/streams/" + streamId + "/stop", { method: "POST", body: {} }).catch(() => {}); return; }
      card.streamId = streamId;
      let ready = null;
      for (let i = 0; i < 48; i++) {
        if (card.phase !== "starting" || card.streamId !== streamId) return;
        const status = await api("/api/streams/" + streamId);
        if (status.state === "running") { ready = status; break; }
        if (status.state === "error" || status.state === "ended") throw new Error("视频流启动失败，请确认摄像头在线后重试");
        await sleep(650);
      }
      if (!ready) throw new Error("等待视频流超时，请稍后重试");
      if (card.phase !== "starting" || card.streamId !== streamId) return;
      attachLive(card, ready);
    } catch (e) {
      if (card.phase === "starting") {
        card.phase = "error"; card.errorMsg = e.message || "连接失败"; card.streamId = null;
        if (streamId) api("/api/streams/" + streamId + "/stop", { method: "POST", body: {} }).catch(() => {});
        updateCard(card);
      }
    }
  }

  function attachLive(card, info) {
    const video = card.els.video;
    card.phase = "live"; updateCard(card);
    if (window.Hls && Hls.isSupported()) {
      let mediaRetries = 0, networkRetries = 0;
      const hls = new Hls({
        liveSyncDurationCount: 2, liveMaxLatencyDurationCount: 6, maxBufferLength: 8, backBufferLength: 12,
        manifestLoadingTimeOut: 18000, fragLoadingTimeOut: 20000, manifestLoadingMaxRetry: 2, fragLoadingMaxRetry: 2
      });
      card.hls = hls;
      hls.on(Hls.Events.MANIFEST_PARSED, () => { if (card.hls === hls) video.play().catch(() => {}); });
      hls.on(Hls.Events.ERROR, (evt, data) => {
        if (!data.fatal || card.hls !== hls) return;
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR && mediaRetries < 2) { mediaRetries++; hls.recoverMediaError(); return; }
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR && networkRetries < 2) { networkRetries++; setTimeout(() => { if (card.hls === hls) hls.startLoad(); }, 900); return; }
        failLive(card, "画面连接中断，请点击重新连接");
      });
      hls.loadSource(info.hls + "?v=" + Date.now());
      hls.attachMedia(video);
    } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = info.hls + "?v=" + Date.now();
      video.addEventListener("error", function onErr() { video.removeEventListener("error", onErr); if (card.phase === "live") failLive(card, "画面播放失败，请重新连接"); });
      video.play().catch(() => {});
    } else {
      failLive(card, "当前浏览器不支持 HLS 视频播放，请更换 Chrome、Edge、Firefox 或 Safari");
    }
  }

  function failLive(card, message) {
    destroyHls(card.hls); card.hls = null;
    resetVideo(card.els.video);
    card.phase = "error"; card.errorMsg = message || "播放失败"; card.streamId = null;
    updateCard(card);
  }

  async function stopLive(card) {
    const id = card.streamId;
    destroyHls(card.hls); card.hls = null;
    resetVideo(card.els.video);
    card.phase = "idle"; card.errorMsg = ""; card.streamId = null;
    stopPtz(card);
    updateCard(card);
    if (id) {
      try { await api("/api/streams/" + id + "/stop", { method: "POST", body: {} }); } catch (e) {}
    } else if (card.cam && card.cam.id) {
      try { await api("/api/cameras/" + encodeURIComponent(card.cam.id) + "/stop", { method: "POST", body: {} }); } catch (e) {}
    }
  }

  async function stopAllStreams() {
    const jobs = [];
    state.cards.forEach((card) => { if (card.phase !== "idle") jobs.push(stopLive(card)); });
    await Promise.allSettled(jobs);
  }

  async function playAll() {
    const jobs = [];
    state.cards.forEach((card) => { if (card.cam.online && card.phase !== "live" && card.phase !== "starting") jobs.push(startLive(card)); });
    if (!jobs.length) toast("没有可播放的在线摄像头");
    await Promise.allSettled(jobs);
  }

  function toggleFullscreen(card) {
    const viewer = card.els.viewer;
    if (document.fullscreenElement) { document.exitFullscreen().catch(() => {}); return; }
    if (viewer.requestFullscreen) viewer.requestFullscreen().catch(() => {});
    else if (card.els.video.webkitEnterFullscreen) card.els.video.webkitEnterFullscreen();
  }

  // ------------------------------------------------------------------- PTZ
  function bindPtz(card) {
    const buttons = card.article.querySelectorAll(".dpad button");
    buttons.forEach((btn) => {
      const direction = Number(btn.dataset.dir);
      const release = () => { btn.classList.remove("pressed"); if (card.ptzDir === direction) stopPtz(card); };
      btn.addEventListener("pointerdown", (e) => {
        e.preventDefault();
        if (card.phase !== "live") return;
        try { btn.setPointerCapture(e.pointerId); } catch (err) {}
        btn.classList.add("pressed"); card.ptzDir = direction;
        sendPtz(card, direction);
        clearInterval(card.ptzTimer);
        card.ptzTimer = setInterval(() => sendPtz(card, direction), 450);
      });
      btn.addEventListener("pointerup", release);
      btn.addEventListener("pointercancel", release);
      btn.addEventListener("lostpointercapture", release);
      btn.addEventListener("contextmenu", (e) => e.preventDefault());
    });
  }

  function stopPtz(card) {
    clearInterval(card.ptzTimer); card.ptzTimer = null; card.ptzDir = 0;
    if (card.article) card.article.querySelectorAll(".dpad button.pressed").forEach((b) => b.classList.remove("pressed"));
  }

  async function sendPtz(card, direction) {
    if (card.ptzBusy || card.phase !== "live") return;
    card.ptzBusy = true;
    try { await api("/api/cameras/" + encodeURIComponent(card.cam.id) + "/ptz", { method: "POST", body: { direction: direction, action: "start" } }); }
    catch (e) { if (e.status !== 401) toast("云台控制失败：" + e.message, "error"); stopPtz(card); }
    finally { card.ptzBusy = false; }
  }

  // -------------------------------------------------------------- playback
  function localDateString(date) {
    return date.getFullYear() + "-" + String(date.getMonth() + 1).padStart(2, "0") + "-" + String(date.getDate()).padStart(2, "0");
  }
  function fmtClock(sec) {
    const d = new Date(sec * 1000);
    return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, "0")).join(":");
  }
  function fmtDuration(sec) {
    const s = Math.max(0, Math.round(sec));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    return (h ? h + ":" : "") + String(m).padStart(2, "0") + ":" + String(r).padStart(2, "0");
  }

  function resetPbVideo() {
    const video = $("#pb-video");
    destroyHls(state.pb.hls); state.pb.hls = null;
    resetVideo(video);
    $("#pb-loading").classList.add("hidden");
    $("#pb-placeholder").classList.remove("hidden");
    $("#pb-stop").classList.add("hidden");
  }

  function openPlayback(cam) {
    state.pb.cam = cam;
    state.pb.segments = []; state.pb.activeIndex = -1; state.pb.streamId = null; state.pb.starting = false;
    $("#pb-title").textContent = cam.name + " · 云回放";
    $("#pb-date").value = localDateString(new Date());
    $("#pb-list").replaceChildren();
    $("#pb-status").textContent = "云回放由爱家云端提供";
    resetPbVideo();
    $("#playback-modal").classList.remove("hidden");
    document.body.style.overflow = "hidden";
    querySegments();
  }

  async function closePlayback() {
    if (!state.pb.cam) return;
    const id = state.pb.streamId;
    state.pb.seq++;
    state.pb.starting = false;
    resetPbVideo();
    state.pb.streamId = null; state.pb.cam = null;
    $("#playback-modal").classList.add("hidden");
    document.body.style.overflow = "";
    if (id) { try { await api("/api/streams/" + id + "/stop", { method: "POST", body: {} }); } catch (e) {} }
  }

  async function querySegments() {
    if (!state.pb.cam) return;
    const value = $("#pb-date").value;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) { toast("请选择日期", "error"); return; }
    const parts = value.split("-").map(Number);
    const start = Math.floor(new Date(parts[0], parts[1] - 1, parts[2], 0, 0, 0, 0).getTime() / 1000);
    const seq = ++state.pb.seq;
    const list = $("#pb-list"); list.replaceChildren();
    $("#pb-hint").textContent = "正在查询当天的云录像…";
    const btn = $("#pb-search"); setBtnLoading(btn, true);
    try {
      const data = await api("/api/cameras/" + encodeURIComponent(state.pb.cam.id) + "/playback?start=" + start + "&end=" + (start + 86400));
      if (seq !== state.pb.seq) return;
      state.pb.segments = data.segments || [];
      $("#pb-hint").textContent = state.pb.segments.length ? "共 " + state.pb.segments.length + " 段录像 · 点击播放" : "当天暂无云录像";
      state.pb.segments.forEach((seg, idx) => {
        const b = document.createElement("button");
        b.className = "pb-seg"; b.type = "button";
        b.innerHTML = SVG.play + '<span><span class="seg-time"></span><small class="seg-dur"></small></span>';
        $(".seg-time", b).textContent = fmtClock(seg.start) + " – " + fmtClock(seg.end);
        $(".seg-dur", b).textContent = "时长 " + fmtDuration(seg.end - seg.start);
        b.addEventListener("click", () => playSegment(idx));
        list.appendChild(b);
      });
    } catch (e) {
      if (seq !== state.pb.seq || e.status === 401) return;
      $("#pb-hint").textContent = "查询失败：" + e.message;
    } finally { if (seq === state.pb.seq) setBtnLoading(btn, false); }
  }

  async function playSegment(index) {
    if (!state.pb.cam || state.pb.starting) return;
    const seg = state.pb.segments[index];
    if (!seg) return;
    const oldId = state.pb.streamId;
    state.pb.streamId = null; state.pb.starting = true; state.pb.activeIndex = index;
    resetPbVideo();
    if (oldId) api("/api/streams/" + oldId + "/stop", { method: "POST", body: {} }).catch(() => {});
    Array.from($("#pb-list").children).forEach((el, i) => el.classList.toggle("active", i === index));
    $("#pb-loading").classList.remove("hidden");
    $("#pb-status").textContent = "正在创建回放会话…";
    const camId = state.pb.cam.id;
    let streamId = null;
    try {
      const started = await api("/api/cameras/" + encodeURIComponent(camId) + "/playback", { method: "POST", body: { start: seg.start, end: seg.end } });
      streamId = started.id;
      if (state.pb.activeIndex !== index || !state.pb.cam) { api("/api/streams/" + streamId + "/stop", { method: "POST", body: {} }).catch(() => {}); return; }
      state.pb.streamId = streamId;
      let ready = null;
      for (let i = 0; i < 60; i++) {
        if (state.pb.activeIndex !== index || state.pb.streamId !== streamId) return;
        const status = await api("/api/streams/" + streamId);
        if (status.state === "running" || status.state === "ended") { ready = status; break; }
        if (status.state === "error") throw new Error("回放视频加载失败，该时段录像可能已失效");
        await sleep(650);
      }
      if (!ready) throw new Error("等待回放视频超时，请稍后重试");
      if (state.pb.activeIndex !== index || state.pb.streamId !== streamId) return;
      attachPlayback(ready, index);
    } catch (e) {
      if (state.pb.activeIndex !== index) return;
      state.pb.starting = false;
      $("#pb-loading").classList.add("hidden");
      $("#pb-placeholder").classList.remove("hidden");
      $("#pb-status").textContent = e.message || "回放加载失败";
      if (e.status !== 401) toast("回放失败：" + (e.message || "未知错误"), "error");
      if (streamId) { api("/api/streams/" + streamId + "/stop", { method: "POST", body: {} }).catch(() => {}); state.pb.streamId = null; }
    }
  }

  function attachPlayback(info, index) {
    const video = $("#pb-video");
    state.pb.starting = false;
    $("#pb-status").textContent = "正在载入回放…";
    $("#pb-stop").classList.remove("hidden");
    const onPlaying = () => { $("#pb-loading").classList.add("hidden"); $("#pb-placeholder").classList.add("hidden"); $("#pb-status").textContent = "云回放播放中"; };
    video.addEventListener("playing", onPlaying, { once: true });
    const startPlay = () => {
      video.muted = false;
      const p = video.play();
      if (p && p.catch) p.catch(() => { video.muted = true; video.play().catch(() => {}); });
    };
    if (window.Hls && Hls.isSupported()) {
      const hls = new Hls({ maxBufferLength: 30, backBufferLength: 30, manifestLoadingTimeOut: 20000, fragLoadingTimeOut: 30000 });
      state.pb.hls = hls;
      hls.on(Hls.Events.MANIFEST_PARSED, () => { if (state.pb.hls === hls) startPlay(); });
      hls.on(Hls.Events.ERROR, (evt, data) => {
        if (!data.fatal || state.pb.hls !== hls) return;
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR) { hls.recoverMediaError(); return; }
        if (state.pb.activeIndex === index) { $("#pb-loading").classList.add("hidden"); $("#pb-status").textContent = "回放播放中断，请重新选择该时段"; toast("回放播放中断", "error"); }
      });
      hls.loadSource(info.hls + "?v=" + Date.now());
      hls.attachMedia(video);
    } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = info.hls + "?v=" + Date.now();
      startPlay();
    } else {
      $("#pb-loading").classList.add("hidden");
      $("#pb-status").textContent = "当前浏览器不支持 HLS 回放";
    }
  }

  $("#pb-close").addEventListener("click", closePlayback);
  $("#playback-modal").addEventListener("click", (e) => { if (e.target.dataset && e.target.dataset.close) closePlayback(); });
  $("#pb-search").addEventListener("click", querySegments);
  $("#pb-date").addEventListener("change", querySegments);
  $("#pb-stop").addEventListener("click", async () => {
    const id = state.pb.streamId; state.pb.streamId = null; state.pb.activeIndex = -1; state.pb.starting = false; state.pb.seq++;
    resetPbVideo(); $("#pb-status").textContent = "回放已停止";
    Array.from($("#pb-list").children).forEach((el) => el.classList.remove("active"));
    if (id) { try { await api("/api/streams/" + id + "/stop", { method: "POST", body: {} }); } catch (e) {} }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.pb.cam) closePlayback();
  });

  // --------------------------------------------------------------- account
  async function lockApp() {
    await stopAllStreams();
    try { await api("/api/auth/logout", { method: "POST", body: {} }); } catch (e) {}
    state.csrf = null;
    showGate();
  }

  $("#btn-lock").addEventListener("click", lockApp);
  $("#btn-refresh").addEventListener("click", () => loadCameras(true));
  $("#empty-refresh").addEventListener("click", () => loadCameras(true));
  $("#btn-play-all").addEventListener("click", playAll);
  $("#btn-stop-all").addEventListener("click", async () => { await stopAllStreams(); toast("已停止全部视频流"); });
  $("#btn-logout").addEventListener("click", async () => {
    if (!window.confirm("退出爱家账号后，服务器保存的登录凭据会被清除，下次需要重新扫码。确定退出吗？")) return;
    const btn = $("#btn-logout"); btn.disabled = true;
    try {
      await stopAllStreams();
      await api("/api/account/logout", { method: "POST", body: {} });
      state.account = { logged_in: false };
      toast("已退出爱家账号");
      showLink();
    } catch (e) { if (e.status !== 401) toast(e.message || "退出失败", "error"); }
    finally { btn.disabled = false; }
  });

  window.addEventListener("DOMContentLoaded", boot);
})();
