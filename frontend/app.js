const state = {
  capacity: 20,
  status: {},
  settings: {},
  watchlist: [],
  alerts: [],
  logs: [],
  filter: "all",
  filterQuery: "",
  searchResults: [],
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str = "") {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg, type = "info") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  $("toastContainer").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

// Synthesized urgent chime using Web Audio API (no external mp3 required)
function playBrowserAlarm() {
  if (!state.settings?.notifications?.browser_sound) return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    const ctx = new AudioCtx();
    const notes = [880, 1174.66, 1318.5, 1760];
    notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "triangle";
      osc.frequency.setValueAtTime(freq, ctx.currentTime + idx * 0.13);
      gain.gain.setValueAtTime(0.001, ctx.currentTime + idx * 0.13);
      gain.gain.exponentialRampToValueAtTime(0.28, ctx.currentTime + idx * 0.13 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + idx * 0.13 + 0.25);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(ctx.currentTime + idx * 0.13);
      osc.stop(ctx.currentTime + idx * 0.13 + 0.26);
    });
  } catch (err) {
    console.warn("WebAudio blocked:", err);
  }
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `请求失败 (${res.status})`);
  }
  return data;
}

function renderSparkline(history = []) {
  if (!history || history.length < 2) {
    return `<span style="color:var(--text-muted);font-size:11px;">—</span>`;
  }
  const w = 78;
  const h = 24;
  const maxVal = Math.max(1, ...history);
  const pts = history
    .map((v, i) => {
      const x = (i / (history.length - 1)) * (w - 4) + 2;
      const y = h - 3 - (v / maxVal) * (h - 6);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  const stroke = history[history.length - 1] > 0 ? "#34d399" : "#475569";
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
    <polyline fill="none" stroke="${stroke}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="${pts}" />
  </svg>`;
}

function buildRemainsUrl(kch) {
  const params = new URLSearchParams({
    college: "",
    skxq: "",
    skjc: "",
    is_ug_task: "",
    jsh: "",
    kch: kch || "",
    has_advance_query: "",
  });
  return `https://aa.bjtu.edu.cn/course_selection/courseselecttask/remains/?${params.toString()}`;
}

function renderStatus() {
  const s = state.status || {};
  const pill = $("statusPill");
  const btn = $("btnToggleMonitor");

  if (s.running) {
    pill.className = "pill pill-running";
    pill.textContent = `● 实时监控中 (每 ${s.poll_interval_sec || 8}s)`;
    btn.className = "btn btn-danger";
    btn.textContent = "⏸ 暂停监控";
  } else {
    pill.className = "pill pill-idle";
    pill.textContent = "○ 已暂停";
    btn.className = "btn btn-primary";
    btn.textContent = "▶ 开始监控";
  }

  const authPill = $("authPill");
  if (s.auth_status === "demo") {
    authPill.className = "pill pill-warn clickable";
    authPill.textContent = "模拟演示模式";
  } else if (s.auth_status === "ok") {
    authPill.className = "pill pill-ok clickable";
    authPill.textContent = "✓ 教务 Cookie 有效";
  } else if (s.auth_status === "expired") {
    authPill.className = "pill pill-error clickable";
    authPill.textContent = "⚠ Cookie 已失效，点击更新";
  } else if (s.auth_status === "missing") {
    authPill.className = "pill pill-warn clickable";
    authPill.textContent = "未配置 Cookie（点击配置）";
  } else {
    authPill.className = "pill pill-ok clickable";
    authPill.textContent = "已填入 Cookie";
  }

  $("cycleInfo").textContent = s.last_cycle_at
    ? `第 #${s.cycle_count || 0} 轮 · ${s.last_cycle_at.slice(11)}`
    : "尚未巡检";

  const count = state.watchlist.length;
  $("capacityText").textContent = `${count} / ${state.capacity}`;
  $("capacityFill").style.width = `${Math.min(100, (count / state.capacity) * 100)}%`;

  $("demoBar").classList.toggle("hidden", !s.demo_mode);
}

function renderAlertBanner() {
  const available = state.watchlist.filter(
    (x) => x.enabled && (x.last_ug_remains || 0) > 0
  );
  const banner = $("alertBanner");
  if (available.length === 0) {
    banner.classList.add("hidden");
    return;
  }
  banner.classList.remove("hidden");
  $("alertBannerList").innerHTML = available
    .map((item) => {
      const url = buildRemainsUrl(item.course_code || item.query_kch);
      return `<div class="alert-chip">
        <span>${escapeHtml(item.course_code || item.query_kch)} ${escapeHtml(item.course_name)} ${item.class_no ? `(${escapeHtml(item.class_no)})` : ""}</span>
        <strong>余 ${item.last_ug_remains}</strong>
        <a class="btn btn-outline btn-sm" href="${url}" target="_blank" rel="noopener">查余量 ↗</a>
      </div>`;
    })
    .join("");
}

function statusLabel(st) {
  const map = {
    available: "🚨 有余量!",
    watching: "监控中",
    idle: "待巡检",
    paused: "已暂停",
    not_found: "未匹配课堂",
    error: "请求失败",
    auth_expired: "Cookie失效",
  };
  return map[st] || st;
}

function renderWatchlist() {
  const tbody = $("watchlistBody");
  const empty = $("emptyWatchlist");

  const q = state.filterQuery.trim().toLowerCase();
  const filtered = state.watchlist.filter((item) => {
    if (state.filter === "available" && !(item.enabled && (item.last_ug_remains || 0) > 0))
      return false;
    if (state.filter === "watching" && !item.enabled) return false;
    if (state.filter === "paused" && item.enabled) return false;
    if (q) {
      const hay = `${item.course_code} ${item.query_kch} ${item.course_name} ${item.class_no} ${item.teacher} ${item.note}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (state.watchlist.length === 0) {
    tbody.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;padding:28px;color:var(--text-muted);">当前筛选条件下没有匹配的课程</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((item) => {
      const rem = item.last_ug_remains;
      const cap = item.last_ug_capacity;
      const isPos = rem !== null && rem !== undefined && rem > 0;
      const delta =
        rem !== null && item.prev_ug_remains !== null && rem > item.prev_ug_remains
          ? `<span class="delta-up">▲ +${rem - item.prev_ug_remains}</span>`
          : "";
      const rowCls = !item.enabled
        ? "row-paused"
        : isPos
        ? "row-available"
        : "";
      const url = buildRemainsUrl(item.course_code || item.query_kch);

      return `<tr class="${rowCls}">
        <td>
          <div class="ticker-code">
            <span>${escapeHtml(item.course_code || item.query_kch)}</span>
            <span class="class-badge">${item.class_no ? escapeHtml(item.class_no) : "全部"}</span>
          </div>
          ${item.note ? `<span class="note-tag">${escapeHtml(item.note)}</span>` : ""}
        </td>
        <td>
          <div class="course-title">${escapeHtml(item.course_name || item.query_kch)}</div>
          <div class="course-sub">
            ${item.teacher ? `教师: ${escapeHtml(item.teacher)}` : ""}
            ${item.college ? ` · ${escapeHtml(item.college)}` : ""}
            ${item.schedule ? `<br/>${escapeHtml(item.schedule)}` : ""}
          </div>
        </td>
        <td class="remains-cell">
          <div class="remains-num ${isPos ? "positive" : ""}">
            ${rem !== null && rem !== undefined ? rem : "—"}${delta}
          </div>
          <div class="remains-cap">
            ${cap !== null && cap !== undefined ? `容量 ${cap}` : "等待首次检测"}
          </div>
        </td>
        <td style="text-align:center;">${renderSparkline(item.history)}</td>
        <td>
          <div class="status-text status-${item.status}">${statusLabel(item.status)}</div>
          <div class="check-time">${item.last_checked_at ? item.last_checked_at.slice(11) : "--:--:--"}</div>
        </td>
        <td>
          <div class="row-actions">
            <button class="icon-btn" title="${item.enabled ? "暂停此课程监控" : "恢复此课程监控"}" onclick="toggleItem('${item.id}', ${!item.enabled})">
              ${item.enabled ? "⏸" : "▶"}
            </button>
            <a class="icon-btn" href="https://aa.bjtu.edu.cn/course_selection/courseselecttask/selects/#auto_select=${encodeURIComponent((item.course_code || item.query_kch) + ':' + (item.class_no || ''))}" target="_blank" rel="noopener" title="立即在网上选课页自动勾选此课程并提交（停在人工确认）">⚡</a>
            <a class="icon-btn" href="${url}" target="_blank" rel="noopener" title="打开教务系统课余量页面">↗</a>
            <button class="icon-btn danger" title="移出自选池" onclick="removeItem('${item.id}')">🗑</button>
          </div>
        </td>
      </tr>`;
    })
    .join("");
}

function renderSearchResults() {
  const box = $("searchResults");
  if (!state.searchResults.length) {
    box.innerHTML = "";
    return;
  }
  box.innerHTML = state.searchResults
    .map((r, idx) => {
      const exists = state.watchlist.some(
        (w) =>
          w.course_code.toUpperCase() === (r.course_code || "").toUpperCase() &&
          w.class_no === (r.class_no || "")
      );
      const isFull = state.watchlist.length >= state.capacity;
      return `<div class="result-card">
        <div class="result-info">
          <div class="result-title">
            <span style="color:#93c5fd;font-family:var(--mono);">${escapeHtml(r.course_code)}</span>
            ${escapeHtml(r.course_name)}
            <span class="class-badge">${escapeHtml(r.class_no || "-")}</span>
          </div>
          <div class="result-meta">
            ${escapeHtml(r.teacher || "未知教师")} · ${escapeHtml(r.college || "")} · ${escapeHtml(r.schedule || "")}
          </div>
        </div>
        <div class="result-right">
          <div class="result-rem ${r.ug_remains > 0 ? "pos" : "zero"}">本科余 ${r.ug_remains}/${r.ug_capacity}</div>
          <button class="btn btn-sm ${exists ? "btn-ghost" : "btn-primary"}"
            ${exists || isFull ? "disabled" : ""}
            onclick="addSearchResult(${idx})">
            ${exists ? "✓ 已在自选" : isFull ? "池已满" : "+ 加入自选"}
          </button>
        </div>
      </div>`;
    })
    .join("");
}

function renderFeeds() {
  $("alertCountBadge").textContent = state.alerts.length;
  $("feedAlerts").innerHTML = state.alerts.length
    ? state.alerts
        .map(
          (a) => `<div class="feed-item alert">
            <div><span class="feed-time">${escapeHtml(a.timestamp.slice(11))}</span>
              <strong>${escapeHtml(a.course_code)} ${escapeHtml(a.course_name)} (${escapeHtml(a.class_no || "-")})</strong>
              本科余量 <strong style="color:#34d399;">${a.ug_remains}/${a.ug_capacity}</strong>
            </div>
            <div class="course-sub" style="margin-top:3px;">
              已推送: ${escapeHtml((a.channels_sent || []).join("、") || "前端页面")} ·
              <a href="${a.remains_url}" target="_blank" rel="noopener" style="color:#60a5fa;">直达页面 ↗</a>
            </div>
          </div>`
        )
        .join("")
    : `<div class="helper-text" style="text-align:center;padding:24px 0;">暂无放课记录，检测到本科生余量 &gt; 0 时将立刻显示在这里。</div>`;

  $("feedLogs").innerHTML = state.logs.length
    ? state.logs
        .map(
          (l) => `<div class="feed-item ${l.level}">
            <span class="feed-time">${escapeHtml(l.timestamp.slice(11))}</span>
            <span>${escapeHtml(l.message)}</span>
          </div>`
        )
        .join("")
    : `<div class="helper-text" style="text-align:center;padding:24px 0;">暂无日志</div>`;
}

function renderAll() {
  renderStatus();
  renderAlertBanner();
  renderWatchlist();
  renderSearchResults();
  renderFeeds();
}

// Actions exposed to inline onclick
window.toggleItem = async (id, enabled) => {
  try {
    await api(`/api/watchlist/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    });
  } catch (e) {
    showToast(e.message, "error");
  }
};

window.removeItem = async (id) => {
  try {
    await api(`/api/watchlist/${id}`, { method: "DELETE" });
    showToast("已移出自选监控池", "success");
  } catch (e) {
    showToast(e.message, "error");
  }
};

window.addSearchResult = async (idx) => {
  const r = state.searchResults[idx];
  if (!r) return;
  try {
    await api("/api/watchlist", {
      method: "POST",
      body: JSON.stringify({
        query_kch: r.course_code || r.course_name,
        course_code: r.course_code,
        course_name: r.course_name,
        class_no: r.class_no,
        teacher: r.teacher,
        schedule: r.schedule,
        college: r.college,
        restriction: r.restriction,
        hours_credits: r.hours_credits,
      }),
    });
    showToast(`已加入自选池: ${r.course_code} ${r.course_name} (${r.class_no})`, "success");
  } catch (e) {
    showToast(e.message, "error");
  }
};

// Settings Modal helpers
const EMAIL_PRESETS = {
  qq: { host: "smtp.qq.com", port: 465, ssl: true },
  163: { host: "smtp.163.com", port: 465, ssl: true },
  126: { host: "smtp.126.com", port: 465, ssl: true },
  gmail: { host: "smtp.gmail.com", port: 465, ssl: true },
  outlook: { host: "smtp-mail.outlook.com", port: 587, ssl: false },
};

function openSettings() {
  const s = state.settings || {};
  const n = s.notifications || {};
  $("cfgDemoMode").checked = !!s.demo_mode;
  $("cfgCheckSelectsPage").checked = s.check_selects_page ?? true;
  $("cfgCookie").value = s.cookie || "";
  $("cfgPollInterval").value = s.poll_interval_sec ?? 8;
  $("cfgPollJitter").value = s.poll_jitter_sec ?? 2;
  $("cfgAlertCooldown").value = s.alert_cooldown_sec ?? 60;
  $("cfgMacosPopup").checked = n.macos_popup ?? true;
  $("cfgMacosSound").checked = n.macos_sound ?? true;
  $("cfgMacosSoundName").value = n.macos_sound_name || "Glass";
  $("cfgBrowserSound").checked = n.browser_sound ?? true;
  $("cfgAutoOpen").checked = n.auto_open_browser ?? true;
  $("cfgAutoOpenTarget").value = n.auto_open_target || "remains";
  $("cfgAutoSelectSubmit").checked = !!n.auto_select_submit;
  $("cfgEmailEnabled").checked = !!n.email_enabled;
  $("cfgEmailPreset").value = n.email_preset || "qq";
  $("cfgSmtpHost").value = n.smtp_host || "smtp.qq.com";
  $("cfgSmtpPort").value = n.smtp_port ?? 465;
  $("cfgSmtpUseSsl").checked = n.smtp_use_ssl ?? true;
  $("cfgSmtpUser").value = n.smtp_user || "";
  $("cfgSmtpPassword").value = n.smtp_password || "";
  $("cfgEmailTo").value = n.email_to || "";
  $("emailTestResult").textContent = "";
  $("cfgBarkUrl").value = n.bark_url || "";
  $("cfgBarkCall").checked = n.bark_call ?? true;
  $("cfgServerchanKey").value = n.serverchan_key || "";
  $("cfgWebhookUrl").value = n.webhook_url || "";
  $("cfgWebhookType").value = n.webhook_type || "auto";
  $("cookieVerifyResult").textContent = "";
  $("settingsModal").classList.remove("hidden");
}

function closeSettings() {
  $("settingsModal").classList.add("hidden");
}

function collectSettingsFromModal() {
  return {
    cookie: $("cfgCookie").value.trim(),
    demo_mode: $("cfgDemoMode").checked,
    check_selects_page: $("cfgCheckSelectsPage").checked,
    poll_interval_sec: Math.max(3, parseInt($("cfgPollInterval").value, 10) || 8),
    poll_jitter_sec: Math.max(0, parseInt($("cfgPollJitter").value, 10) || 2),
    alert_cooldown_sec: Math.max(5, parseInt($("cfgAlertCooldown").value, 10) || 60),
    notifications: {
      macos_popup: $("cfgMacosPopup").checked,
      macos_sound: $("cfgMacosSound").checked,
      macos_sound_name: $("cfgMacosSoundName").value,
      browser_sound: $("cfgBrowserSound").checked,
      auto_open_browser: $("cfgAutoOpen").checked,
      auto_open_target: $("cfgAutoOpenTarget").value,
      auto_select_submit: $("cfgAutoSelectSubmit").checked,
      email_enabled: $("cfgEmailEnabled").checked,
      email_preset: $("cfgEmailPreset").value,
      smtp_host: $("cfgSmtpHost").value.trim(),
      smtp_port: parseInt($("cfgSmtpPort").value, 10) || 465,
      smtp_use_ssl: $("cfgSmtpUseSsl").checked,
      smtp_user: $("cfgSmtpUser").value.trim(),
      smtp_password: $("cfgSmtpPassword").value.trim(),
      email_to: $("cfgEmailTo").value.trim(),
      bark_url: $("cfgBarkUrl").value.trim(),
      bark_call: $("cfgBarkCall").checked,
      serverchan_key: $("cfgServerchanKey").value.trim(),
      webhook_url: $("cfgWebhookUrl").value.trim(),
      webhook_type: $("cfgWebhookType").value,
    },
  };
}

async function init() {
  $("watchlistFilterInput").value = "";
  state.filterQuery = "";
  const data = await api("/api/state");
  state.capacity = data.capacity || 20;
  state.status = data.status || {};
  state.settings = data.settings || {};
  state.watchlist = data.watchlist || [];
  state.alerts = data.alerts || [];
  state.logs = data.logs || [];
  renderAll();

  // Connect SSE for live updates
  const es = new EventSource("/api/events");
  es.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.type === "status") {
        state.status = msg.data;
        renderStatus();
      } else if (msg.type === "watchlist") {
        state.watchlist = msg.data;
        renderWatchlist();
        renderAlertBanner();
        renderSearchResults();
        renderStatus();
      } else if (msg.type === "alert") {
        state.alerts.unshift(msg.data);
        state.alerts = state.alerts.slice(0, 50);
        renderFeeds();
        playBrowserAlarm();
        showToast(
          `🚨 放课啦！${msg.data.course_name} (${msg.data.class_no || "-"}) 本科生余量 ${msg.data.ug_remains}`,
          "alert"
        );
      } else if (msg.type === "log") {
        state.logs.unshift(msg.data);
        state.logs = state.logs.slice(0, 80);
        renderFeeds();
      }
    } catch (err) {
      console.error("SSE parse error:", err);
    }
  };
}

// Event Bindings
$("btnToggleMonitor").addEventListener("click", async () => {
  try {
    if (state.status.running) {
      state.status = await api("/api/monitor/stop", { method: "POST" });
    } else {
      state.status = await api("/api/monitor/start", { method: "POST" });
    }
    renderStatus();
  } catch (e) {
    showToast(e.message, "error");
  }
});

$("btnPollNow").addEventListener("click", async () => {
  try {
    const res = await api("/api/monitor/poll-now", { method: "POST" });
    state.status = res.status;
    renderStatus();
    showToast(`已完成立即巡检（检测 ${res.result.checked} 门）`, "success");
  } catch (e) {
    showToast(e.message, "error");
  }
});

async function runTestNotification() {
  try {
    playBrowserAlarm();
    const res = await api("/api/notifications/test", { method: "POST" });
    showToast(
      `测试通知已发送：${(res.channels || []).join("、") || "浏览器提示音"}`,
      "success"
    );
  } catch (e) {
    showToast(e.message, "error");
  }
}

$("btnTestNotify").addEventListener("click", runTestNotification);
$("btnModalTestNotify").addEventListener("click", runTestNotification);

$("cfgEmailPreset").addEventListener("change", (e) => {
  const preset = EMAIL_PRESETS[e.target.value];
  if (preset) {
    $("cfgSmtpHost").value = preset.host;
    $("cfgSmtpPort").value = preset.port;
    $("cfgSmtpUseSsl").checked = preset.ssl;
  }
});

$("btnTestEmail").addEventListener("click", async () => {
  const payload = collectSettingsFromModal().notifications;
  $("emailTestResult").textContent = "正在连接 SMTP 服务器发信...";
  $("btnTestEmail").disabled = true;
  try {
    const res = await api("/api/notifications/test-email", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    $("emailTestResult").textContent = res.message;
    showToast(res.message, "success");
  } catch (e) {
    const msg =
      e.message === "Not Found"
        ? "后端还是旧版本，请先在终端按 Ctrl+C 停止后重新运行 ./start.sh"
        : e.message;
    $("emailTestResult").textContent = msg;
    showToast(msg, "error");
  } finally {
    $("btnTestEmail").disabled = false;
  }
});

$("btnOpenSettings").addEventListener("click", openSettings);
$("authPill").addEventListener("click", openSettings);
$("btnEmptyOpenSettings").addEventListener("click", openSettings);
$("btnCloseSettings").addEventListener("click", closeSettings);
$("btnCancelSettings").addEventListener("click", closeSettings);

$("btnSaveSettings").addEventListener("click", async () => {
  try {
    const payload = collectSettingsFromModal();
    state.settings = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    const fresh = await api("/api/state");
    state.status = fresh.status;
    renderAll();
    closeSettings();
    showToast("设置已保存", "success");
  } catch (e) {
    showToast(e.message, "error");
  }
});

$("btnVerifyCookie").addEventListener("click", async () => {
  const raw = $("cfgCookie").value.trim();
  if (!raw) {
    $("cookieVerifyResult").textContent = "请先粘贴 Cookie 或 cURL 命令";
    return;
  }
  $("cookieVerifyResult").textContent = "正在连接 aa.bjtu.edu.cn 验证...";
  try {
    const res = await api("/api/cookie/verify", {
      method: "POST",
      body: JSON.stringify({ raw_input: raw }),
    });
    $("cookieVerifyResult").textContent = res.message;
    if (res.ok) {
      $("cfgDemoMode").checked = false;
      const fresh = await api("/api/state");
      state.settings = fresh.settings;
      state.status = fresh.status;
      renderStatus();
      showToast("Cookie 验证成功并已保存！", "success");
    } else {
      showToast(res.message, "error");
    }
  } catch (e) {
    $("cookieVerifyResult").textContent = e.message;
    showToast(e.message, "error");
  }
});

// Quick Demo Mode
$("btnQuickEnableDemo").addEventListener("click", async () => {
  try {
    const next = { ...state.settings, demo_mode: true };
    state.settings = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify(next),
    });
    $("searchKch").value = "C211004B";
    $("searchForm").dispatchEvent(new Event("submit"));
    const fresh = await api("/api/state");
    state.status = fresh.status;
    renderAll();
    showToast("已开启模拟演示模式，右侧已为你搜出示例课程！", "success");
  } catch (e) {
    showToast(e.message, "error");
  }
});

$("btnDisableDemo").addEventListener("click", async () => {
  const next = { ...state.settings, demo_mode: false };
  state.settings = await api("/api/settings", {
    method: "PUT",
    body: JSON.stringify(next),
  });
  const fresh = await api("/api/state");
  state.status = fresh.status;
  renderAll();
  openSettings();
});

$("btnSimulateRelease").addEventListener("click", async () => {
  try {
    // Ensure C211004B 01 is in watchlist if pool is empty
    if (state.watchlist.length === 0) {
      await api("/api/watchlist", {
        method: "POST",
        body: JSON.stringify({
          query_kch: "C211004B",
          course_code: "C211004B",
          course_name: "视频媒体创意设计",
          class_no: "01",
          teacher: "易雨潇,史清源",
        }),
      });
    }
    await api("/api/demo/simulate-release", {
      method: "POST",
      body: JSON.stringify({
        course_code: "C211004B",
        class_no: "01",
        ug_remains: 3,
      }),
    });
  } catch (e) {
    showToast(e.message, "error");
  }
});

// Search Form
$("searchForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const kch = $("searchKch").value.trim();
  const jsh = $("searchJsh").value.trim();
  if (!kch && !jsh) {
    showToast("请输入课程号、课程名或教师名", "error");
    return;
  }
  $("btnSearch").disabled = true;
  $("searchStatus").textContent = "正在查询教务系统...";
  try {
    const res = await api(
      `/api/search?kch=${encodeURIComponent(kch)}&jsh=${encodeURIComponent(jsh)}`
    );
    state.searchResults = res.records || [];
    $("searchStatus").textContent = res.count
      ? `找到 ${res.count} 个课堂${res.demo_mode ? "（模拟数据）" : ""}，点击右侧加入自选池：`
      : "未找到匹配的课堂，请检查关键词或尝试缩短名称。";
    renderSearchResults();
  } catch (err) {
    state.searchResults = [];
    renderSearchResults();
    $("searchStatus").textContent = err.message;
    showToast(err.message, "error");
  } finally {
    $("btnSearch").disabled = false;
  }
});

// Manual Add Form
$("manualForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const query_kch = $("manualKch").value.trim();
  const class_no = $("manualClassNo").value.trim();
  const teacher = $("manualTeacher").value.trim();
  const note = $("manualNote").value.trim();
  const looksLikeCode = /^[A-Za-z0-9_-]{4,16}$/.test(query_kch) && /\d/.test(query_kch);

  try {
    await api("/api/watchlist", {
      method: "POST",
      body: JSON.stringify({
        query_kch,
        course_code: looksLikeCode ? query_kch.toUpperCase() : "",
        course_name: looksLikeCode ? "" : query_kch,
        class_no,
        teacher,
        note,
      }),
    });
    $("manualForm").reset();
    showToast("已加入自选监控池", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

// Filter & Tab Switching
$("watchlistFilters").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-filter]");
  if (!btn) return;
  state.filter = btn.dataset.filter;
  document.querySelectorAll("#watchlistFilters .filter-tab").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  renderWatchlist();
});

$("watchlistFilterInput").addEventListener("input", (e) => {
  state.filterQuery = e.target.value;
  renderWatchlist();
});

document.querySelectorAll("[data-add-tab]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tab = btn.dataset.addTab;
    document.querySelectorAll("[data-add-tab]").forEach((b) => b.classList.toggle("active", b === btn));
    $("addTabSearch").classList.toggle("hidden", tab !== "search");
    $("addTabManual").classList.toggle("hidden", tab !== "manual");
  });
});

document.querySelectorAll("[data-feed-tab]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tab = btn.dataset.feedTab;
    document.querySelectorAll("[data-feed-tab]").forEach((b) => b.classList.toggle("active", b === btn));
    $("feedAlerts").classList.toggle("hidden", tab !== "alerts");
    $("feedLogs").classList.toggle("hidden", tab !== "logs");
  });
});

$("btnClearAlerts").addEventListener("click", async () => {
  await api("/api/alerts", { method: "DELETE" });
  state.alerts = [];
  renderFeeds();
});

init().catch((err) => showToast(`初始化失败: ${err.message}`, "error"));
