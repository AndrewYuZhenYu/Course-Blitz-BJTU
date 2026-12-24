(() => {
  const API_BASE = "http://127.0.0.1:8765";

  function normClassNo(val) {
    const s = String(val || "").trim();
    if (!s) return "";
    const stripped = s.replace(/^0+/, "");
    return stripped || "0";
  }

  function showFloatingBanner(text, isSuccess = true) {
    let el = document.getElementById("bjtu-battle-banner");
    if (!el) {
      el = document.createElement("div");
      el.id = "bjtu-battle-banner";
      Object.assign(el.style, {
        position: "fixed",
        top: "14px",
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: "999999",
        padding: "12px 20px",
        borderRadius: "10px",
        fontSize: "14px",
        fontWeight: "700",
        boxShadow: "0 10px 30px rgba(0,0,0,0.35)",
        fontFamily: "-apple-system, BlinkMacSystemFont, 'PingFang SC', sans-serif",
        cursor: "pointer",
        maxWidth: "85vw",
      });
      el.addEventListener("click", () => el.remove());
      document.body.appendChild(el);
    }
    el.style.background = isSuccess ? "#10b981" : "#f59e0b";
    el.style.color = "#052e1c";
    el.textContent = text;
  }

  async function fetchBackendState() {
    const res = await fetch(`${API_BASE}/api/state`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  }

  async function reportToBackend(courseCode, classNo, submitted, message) {
    try {
      await fetch(`${API_BASE}/api/auto-select/report`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          course_code: courseCode,
          class_no: classNo,
          submitted,
          message,
        }),
      });
    } catch (err) {
      console.warn("[选课战役助手] 上报本地服务失败:", err);
    }
  }

  function checkBoxReliably(cb) {
    if (cb.checked) return true;
    // Try standard click first
    cb.click();
    if (!cb.checked) {
      // Handle iCheck / custom checkbox wrappers
      const parent = cb.parentElement;
      const helper = parent ? parent.querySelector(".iCheck-helper, ins") : null;
      if (helper) helper.click();
    }
    if (!cb.checked) {
      cb.checked = true;
      cb.dispatchEvent(new Event("input", { bubbles: true }));
      cb.dispatchEvent(new Event("change", { bubbles: true }));
    }
    return cb.checked;
  }

  function findSubmitButton() {
    const candidates = Array.from(
      document.querySelectorAll(
        'button, input[type="submit"], input[type="button"], a.btn, a[onclick]'
      )
    );
    // Filter out sidebar links; prefer visible elements containing "提交"
    for (const el of candidates) {
      if (el.offsetParent === null) continue;
      const txt = (el.innerText || el.value || "").replace(/\s+/g, "").trim();
      if (!txt) continue;
      if (txt.includes("提交")) {
        return el;
      }
    }
    return null;
  }

  function findCourseRow(courseCode, classNo) {
    const targetCode = String(courseCode || "").trim().toUpperCase();
    const targetCls = normClassNo(classNo);
    const rows = Array.from(document.querySelectorAll("table tr"));

    for (const row of rows) {
      const cells = row.querySelectorAll("td");
      if (cells.length < 3) continue;
      const rowText = (row.innerText || "").replace(/\s+/g, " ").trim();
      const titleText = (cells[1].innerText || "").replace(/\s+/g, " ").trim();
      if (!titleText.toUpperCase().includes(targetCode) && !rowText.toUpperCase().includes(targetCode)) {
        continue;
      }

      if (targetCls) {
        const tokens = titleText.split(/[\s:：()（）]+/);
        const hasCls = tokens.some((t) => /^\d{1,3}$/.test(t) && normClassNo(t) === targetCls);
        if (!hasCls) continue;
      }

      const cb = cells[0].querySelector('input[type="checkbox"]') || row.querySelector('input[type="checkbox"]');
      if (cb && !cb.disabled) {
        return { row, checkbox: cb, titleText };
      }
    }
    return null;
  }

  function findModalTextInput(existingSet) {
    // 1) Look inside visible modal/dialog containers first
    const modalSelectors = [
      '.modal.in input[type="text"]',
      '.modal.show input[type="text"]',
      '.modal input[type="text"]',
      '.bootbox input[type="text"]',
      '.layui-layer input[type="text"]',
      '[role="dialog"] input[type="text"]',
      '.ui-dialog input[type="text"]',
    ];
    for (const sel of modalSelectors) {
      const found = Array.from(document.querySelectorAll(sel)).find(
        (el) => el.offsetParent !== null && !el.disabled && !el.readOnly
      );
      if (found) return { input: found, doc: document };
    }

    // 2) Check newly appeared visible text inputs on the main document
    const allInputs = Array.from(
      document.querySelectorAll('input[type="text"], input:not([type])')
    ).filter((el) => el.offsetParent !== null && !el.disabled && !el.readOnly);
    const newlyAppeared = allInputs.find((el) => !existingSet.has(el));
    if (newlyAppeared) return { input: newlyAppeared, doc: document };

    // 3) Check same-origin iframes (e.g. layui-layer iframe modal)
    for (const frame of Array.from(document.querySelectorAll("iframe"))) {
      try {
        const fdoc = frame.contentDocument;
        if (!fdoc) continue;
        const finput = Array.from(
          fdoc.querySelectorAll('input[type="text"], input:not([type])')
        ).find((el) => el.offsetParent !== null && !el.disabled && !el.readOnly);
        if (finput) return { input: finput, doc: fdoc };
      } catch (_) {}
    }
    return null;
  }

  function focusConfirmDialogInput(existingSet) {
    let attempts = 0;
    const timer = setInterval(() => {
      attempts += 1;
      const hit = findModalTextInput(existingSet);
      if (hit) {
        const { input, doc } = hit;
        const applyFocus = () => {
          try {
            window.focus();
            input.click();
            input.focus();
          } catch (_) {}
        };
        applyFocus();
        // Re-apply after modal fade-in animation so Bootstrap doesn't steal focus
        setTimeout(applyFocus, 250);
        setTimeout(applyFocus, 600);

        if (!input.dataset.bjtuEnterBound) {
          input.dataset.bjtuEnterBound = "1";
          input.addEventListener("keydown", (e) => {
            if (e.key === "Enter" && input.value.trim()) {
              const confirmBtn = Array.from(
                doc.querySelectorAll(
                  'button, a.btn, input[type="button"], input[type="submit"]'
                )
              ).find((b) => {
                if (b.offsetParent === null) return false;
                const txt = (b.innerText || b.value || "").replace(/\s+/g, "");
                return txt.includes("确定") || txt.includes("确认");
              });
              if (confirmBtn) {
                e.preventDefault();
                confirmBtn.click();
              }
            }
          });
        }
        clearInterval(timer);
      } else if (attempts >= 35) {
        clearInterval(timer);
      }
    }, 150);
  }

  async function executeAutoSelect(targets, sourceLabel = "自动触发") {
    const matched = [];
    for (const t of targets) {
      const found = findCourseRow(t.course_code, t.class_no);
      if (found) {
        matched.push({ ...t, ...found });
      }
    }

    if (matched.length === 0) {
      const names = targets.map((t) => `${t.course_code} ${t.class_no || ""}`.trim()).join("、");
      const msg = `[${sourceLabel}] 当前网上选课页未发现可选空框: ${names}`;
      showFloatingBanner(`⚠️ ${msg}`, false);
      if (targets.length === 1) {
        await reportToBackend(targets[0].course_code, targets[0].class_no || "", false, msg);
      }
      return false;
    }

    // 1. Highlight & check all matched selectable courses
    for (const m of matched) {
      m.row.style.outline = "3px solid #10b981";
      m.row.style.background = "rgba(16, 185, 129, 0.22)";
      checkBoxReliably(m.checkbox);
    }

    // 2. Scroll to the very top of the page
    window.scrollTo({ top: 0, behavior: "instant" });
    document.documentElement.scrollTop = 0;
    document.body.scrollTop = 0;

    // 3. Click Submit and STOP for human confirmation/verification
    const summary = matched.map((m) => m.titleText).join("；");
    const primary = matched[0];
    setTimeout(async () => {
      const submitBtn = findSubmitButton();
      if (submitBtn) {
        const existingInputs = new Set(
          Array.from(document.querySelectorAll('input[type="text"], input:not([type])'))
        );
        submitBtn.click();
        focusConfirmDialogInput(existingInputs);
        const msg = `已自动勾选 [${summary}] 并点击顶部「提交」，请直接输入确认并按回车！`;
        showFloatingBanner(`✅ ${msg}`, true);
        await reportToBackend(primary.course_code, primary.class_no || "", true, msg);
      } else {
        const msg = `已自动勾选 [${summary}] 并滑到顶部，但未找到「提交」按钮，请手动点击提交！`;
        showFloatingBanner(`⚠️ ${msg}`, false);
        await reportToBackend(primary.course_code, primary.class_no || "", false, msg);
      }
    }, 250);

    return true;
  }

  function mountControlWidget() {
    if (document.getElementById("bjtu-battle-widget")) return;
    const wrap = document.createElement("div");
    wrap.id = "bjtu-battle-widget";
    Object.assign(wrap.style, {
      position: "fixed",
      right: "16px",
      bottom: "16px",
      zIndex: "99999",
      display: "flex",
      alignItems: "center",
      gap: "8px",
      padding: "8px 12px",
      borderRadius: "10px",
      background: "#0f172a",
      color: "#e2e8f0",
      border: "1px solid #10b981",
      fontSize: "12px",
      fontWeight: "600",
      boxShadow: "0 6px 20px rgba(0,0,0,0.35)",
      fontFamily: "-apple-system, BlinkMacSystemFont, 'PingFang SC', sans-serif",
    });

    const label = document.createElement("span");
    label.id = "bjtu-battle-status";
    label.style.color = "#34d399";
    label.textContent = "⚡ 选课战役助手已就绪";

    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "立即勾选自选并提交";
    Object.assign(btn.style, {
      background: "#10b981",
      color: "#052e1c",
      border: "none",
      borderRadius: "6px",
      padding: "5px 10px",
      fontSize: "12px",
      fontWeight: "700",
      cursor: "pointer",
    });

    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "检测中...";
      try {
        const st = await fetchBackendState();
        const enabled = (st.watchlist || [])
          .filter((x) => x.enabled)
          .map((x) => ({
            course_code: x.course_code || x.query_kch,
            class_no: x.class_no || "",
          }));
        if (enabled.length === 0) {
          showFloatingBanner("⚠️ 自选监控池里没有启用的课程", false);
        } else {
          await executeAutoSelect(enabled, "手动一键触发");
        }
      } catch (err) {
        showFloatingBanner(`⚠️ 无法连接本地监控台 (127.0.0.1:8765): ${err.message}`, false);
      } finally {
        btn.disabled = false;
        btn.textContent = "立即勾选自选并提交";
      }
    });

    wrap.appendChild(label);
    wrap.appendChild(btn);
    document.body.appendChild(wrap);
  }

  async function handleAutoRun() {
    // Case 1: Explicitly triggered via URL hash #auto_select=CODE:CLASS_NO
    const hash = window.location.hash || "";
    const match = hash.match(/auto_select=([^&]+)/i);
    if (match) {
      const rawSpec = decodeURIComponent(match[1]);
      try {
        history.replaceState(null, "", window.location.pathname + window.location.search);
      } catch (_) {}
      const [course_code, class_no = ""] = rawSpec.split(":");
      if (course_code) {
        await executeAutoSelect([{ course_code, class_no }], "放课自动触发");
        return;
      }
    }

    // Case 2: Page opened/refreshed while auto_select_submit is ON in local backend
    try {
      const st = await fetchBackendState();
      const statusEl = document.getElementById("bjtu-battle-status");
      const enabled = (st.watchlist || []).filter((x) => x.enabled);
      const autoOn = !!st?.settings?.notifications?.auto_select_submit;
      if (statusEl) {
        statusEl.textContent = autoOn
          ? `⚡ 自动提交已开（自选 ${enabled.length} 门）`
          : `⚡ 助手已就绪（自选 ${enabled.length} 门，自动提交未开）`;
      }
      if (!autoOn || enabled.length === 0) return;

      const availableTargets = enabled
        .map((x) => ({
          course_code: x.course_code || x.query_kch,
          class_no: x.class_no || "",
        }))
        .filter((t) => {
          const key = `bjtu_autosel_${t.course_code}_${t.class_no}`;
          const last = parseInt(sessionStorage.getItem(key) || "0", 10);
          return Date.now() - last > 60000; // 60s dedup per tab
        });

      const actuallyFound = availableTargets.filter((t) =>
        Boolean(findCourseRow(t.course_code, t.class_no))
      );
      if (actuallyFound.length > 0) {
        for (const t of actuallyFound) {
          sessionStorage.setItem(`bjtu_autosel_${t.course_code}_${t.class_no}`, String(Date.now()));
        }
        await executeAutoSelect(actuallyFound, "页面检测自动触发");
      }
    } catch (_) {
      // Backend not running; keep silent
    }
  }

  mountControlWidget();
  handleAutoRun();
  window.addEventListener("hashchange", handleAutoRun);
})();
