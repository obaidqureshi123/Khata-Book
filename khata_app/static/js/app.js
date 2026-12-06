(function () {
  const { getLang, t, translateServerError, applyLanguage } = window.KhataI18n;

  const state = {
    csrfToken: document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "",
    user: null,
    karachiToday: "",
    activePage: "register",
    parties: [],
    entries: [],
    products: [],
    messages: [],
    analytics: null,
    pagination: { page: 1, per_page: 15, total_count: 0, total_pages: 1 },
    modalDirection: "LENA",
    deleteEntryId: null,
    statusPollTimer: null
  };

  function el(id) {
    return document.getElementById(id);
  }

  function formatMoneyPaisa(paisa) {
    const sign = paisa < 0 ? "-" : "";
    const absPaisa = Math.abs(Number(paisa || 0));
    const wholeRs = Math.floor(absPaisa / 100);
    const remPaisa = absPaisa % 100;
    const formattedRs = wholeRs.toLocaleString("en-PK");
    if (remPaisa === 0) return `${sign}Rs. ${formattedRs}`;
    return `${sign}Rs. ${formattedRs}.${String(remPaisa).padStart(2, "0")}`;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg) {
    const toast = el("toast");
    toast.textContent = msg;
    toast.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => toast.classList.add("hidden"), 2600);
  }

  function showBoxError(boxId, msg) {
    const box = el(boxId);
    if (!box) return;
    if (!msg) {
      box.textContent = "";
      box.classList.add("hidden");
    } else {
      box.textContent = msg;
      box.classList.remove("hidden");
    }
  }

  function setOfflineBanner(isOffline) {
    el("offline-banner").classList.toggle("hidden", !isOffline);
  }

  async function apiFetch(url, options = {}) {
    if (!navigator.onLine) {
      setOfflineBanner(true);
      throw new Error(t("offline_msg"));
    }

    const method = (options.method || "GET").toUpperCase();
    const headers = Object.assign({}, options.headers || {});
    if (method !== "GET" && method !== "HEAD") {
      headers["Content-Type"] = "application/json";
      headers["X-CSRF-Token"] = state.csrfToken;
    }

    let response;
    try {
      response = await fetch(url, {
        method,
        headers,
        body: options.body ? JSON.stringify(options.body) : undefined,
        credentials: "same-origin"
      });
    } catch (_networkErr) {
      setOfflineBanner(true);
      throw new Error(t("err_network"));
    }

    setOfflineBanner(false);
    const data = await response.json().catch(() => ({}));
    if (data && data.csrf_token) state.csrfToken = data.csrf_token;

    if (!response.ok) {
      if (response.status === 403 && (data.code === "shop_closed" || data.code === "shop_closed_unpaid")) {
        if (state.user && state.user.shop) {
          state.user.shop.shop_status = "Closed";
          state.user.shop.payment_status = data.code === "shop_closed_unpaid" ? "Unpaid" : "Paid";
          updateShutterUI(state.user.shop);
        }
      }
      const err = new Error(translateServerError(data));
      err.code = data.code || "";
      err.status = response.status;
      throw err;
    }
    return data;
  }

  const modalStack = [];

  function openModal(modalId) {
    const m = el(modalId);
    if (!m) return;
    m.classList.remove("hidden");
    if (!modalStack.includes(modalId)) {
      modalStack.push(modalId);
      history.pushState({ khataModal: modalId }, "");
    }
  }

  function closeModal(modalId, fromPopstate = false) {
    const m = el(modalId);
    if (m) m.classList.add("hidden");
    const idx = modalStack.lastIndexOf(modalId);
    if (idx !== -1) {
      modalStack.splice(idx, 1);
      if (!fromPopstate && history.state && history.state.khataModal === modalId) {
        history.back();
      }
    }
  }

  async function withSubmitLock(targetEl, fn) {
    if (!targetEl) return fn();
    const btn = targetEl.tagName === "FORM" ? targetEl.querySelector('button[type="submit"]') : targetEl;
    if (btn && btn.disabled) return;
    if (btn) btn.disabled = true;
    try {
      return await fn();
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function closeMobileDrawer() {
    el("side-navbar").classList.remove("is-open");
    el("sidebar-backdrop").classList.add("hidden");
  }

  function switchPage(pageName) {
    state.activePage = pageName;
    closeMobileDrawer();

    ["register", "today", "analytics", "settings"].forEach((p) => {
      const section = el(`page-${p}`);
      if (section) {
        section.classList.toggle("hidden", p !== pageName);
        if (p === "register" && p === pageName) {
          section.classList.remove("register-animate-open");
          void section.offsetWidth;
          section.classList.add("register-animate-open");
        }
      }
    });

    document.querySelectorAll("[data-nav-page]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-nav-page") === pageName);
    });

    if (pageName === "today") loadAnalyticsOverview();
    if (pageName === "analytics") {
      loadAnalyticsOverview();
      loadProducts();
    }
    if (pageName === "settings") {
      loadProfileFields();
      loadShopMessages(true);
    }
  }

  function updateShutterUI(shop) {
    const overlay = el("shop-shutter-overlay");
    if (!overlay || !shop) return;
    const isClosed = shop.shop_status === "Closed";
    const isUnpaid = shop.payment_status === "Unpaid";

    overlay.classList.toggle("is-closed", isClosed);
    overlay.setAttribute("aria-hidden", isClosed ? "false" : "true");

    if (isClosed) {
      el("shutter-title").textContent = isUnpaid ? t("shutter_unpaid_title") : t("shutter_closed_title");
      el("shutter-message").textContent = isUnpaid ? t("shutter_unpaid_msg") : t("shutter_closed_msg");
      loadShopMessages(false);
    }
  }

  function startStatusPolling() {
    stopStatusPolling();
    state.statusPollTimer = setInterval(pollShopStatus, 30000);
  }

  function stopStatusPolling() {
    if (state.statusPollTimer) {
      clearInterval(state.statusPollTimer);
      state.statusPollTimer = null;
    }
  }

  async function pollShopStatus() {
    if (!state.user || !navigator.onLine) return;
    try {
      const data = await apiFetch("/api/auth/me");
      if (!data.authenticated || !data.user) {
        stopStatusPolling();
        await refreshSession();
        return;
      }
      const prevClosed = state.user.shop.shop_status === "Closed";
      state.user = data.user;
      const nowClosed = state.user.shop.shop_status === "Closed";
      updateShutterUI(state.user.shop);

      if (prevClosed && !nowClosed) {
        showToast(t("shutter_reopened_toast"));
        await loadAllShopData();
      }
    } catch (_ignored) {}
  }

  async function refreshSession() {
    const data = await apiFetch("/api/auth/me");
    state.karachiToday = data.karachi_today || "";
    el("header-today-date").textContent = state.karachiToday || "—";

    if (data.authenticated && data.user) {
      state.user = data.user;
      if (data.user.preferred_lang) applyLanguage(data.user.preferred_lang);
      el("header-shop-name").textContent = data.user.shop.shop_name;
      el("sidebar-shop-summary").textContent = `${data.user.shop.owner_name} · ${data.user.shop.city || ""}`;
      el("logout-btn").classList.remove("hidden");
      el("menu-toggle-btn").classList.remove("hidden");
      el("auth-view").classList.add("hidden");
      el("app-view").classList.remove("hidden");
      updateShutterUI(data.user.shop);
      startStatusPolling();
      loadProfileFields();
      if (data.user.shop.shop_status !== "Closed") {
        await loadAllShopData();
      }
    } else {
      stopStatusPolling();
      state.user = null;
      el("header-shop-name").textContent = t("app_title");
      el("logout-btn").classList.add("hidden");
      el("menu-toggle-btn").classList.add("hidden");
      el("app-view").classList.add("hidden");
      el("auth-view").classList.remove("hidden");
    }
  }

  async function loadAllShopData() {
    await Promise.all([loadParties(), loadEntries(), loadAnalyticsOverview(), loadProducts(), loadShopMessages(false)]);
  }

  async function loadParties() {
    const data = await apiFetch("/api/parties");
    state.parties = data.parties || [];
    const sel = el("entry-party-id");
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = `<option value="">${escapeHtml(t("select_party_opt"))}</option>`;
    state.parties.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = String(p.id);
      opt.textContent = p.phone ? `${p.name} (${p.phone})` : p.name;
      if (String(p.id) === String(prev)) opt.selected = true;
      sel.appendChild(opt);
    });
  }

  async function loadEntries() {
    const params = new URLSearchParams();
    const q = el("filter-search").value.trim();
    const status = el("filter-status").value;
    const direction = el("filter-direction").value;
    const dateMode = el("filter-date-mode").value;
    const dateFrom = el("filter-date-from").value;
    const dateTo = el("filter-date-to").value;

    if (q) params.set("q", q);
    if (status && status !== "All") params.set("status", status);
    if (direction && direction !== "All") params.set("direction", direction);
    if (dateMode && dateMode !== "all") params.set("date_filter", dateMode);
    if (dateMode === "custom") {
      if (dateFrom) params.set("date_from", dateFrom);
      if (dateTo) params.set("date_to", dateTo);
    }
    params.set("page", String(state.pagination.page));
    params.set("per_page", String(state.pagination.per_page));

    const data = await apiFetch(`/api/entries?${params.toString()}`);
    state.entries = data.entries || [];
    state.pagination = data.pagination || state.pagination;
    renderLedger();
  }

  function translateStatusLabel(status) {
    if (status === "Cash") return t("mode_cash");
    if (status === "Udhar") return t("status_udhar");
    if (status === "Partial") return t("status_partial");
    if (status === "Received") return t("status_received");
    if (status === "Paid") return t("status_paid");
    return status;
  }

  function statusBadgeClass(status) {
    if (status === "Cash") return "badge-cash";
    if (status === "Udhar") return "badge-udhar";
    if (status === "Partial") return "badge-partial";
    return "badge-settled";
  }

  function renderLedger() {
    const list = el("ledger-list");
    const empty = el("ledger-empty");
    const pagBar = el("pagination-bar");
    el("ledger-count-badge").textContent = String(state.pagination.total_count || 0);

    if (!state.entries.length) {
      list.innerHTML = "";
      empty.classList.remove("hidden");
      pagBar.classList.add("hidden");
      return;
    }

    empty.classList.add("hidden");
    list.innerHTML = state.entries
      .map((entry) => {
        const dirBadgeClass = entry.direction === "LENA" ? "badge-lena" : "badge-dena";
        const dirText = entry.direction === "LENA" ? t("dir_lena_short") : t("dir_dena_short");
        const stBadgeClass = statusBadgeClass(entry.status);
        const stText = translateStatusLabel(entry.status);
        const partyLabel = entry.party_name || t("cash_sale_badge");
        const qtyPrefix = entry.quantity_text ? `${escapeHtml(entry.quantity_text)} · ` : "";
        const canPay = entry.balance_paisa > 0;

        return `
          <article class="ledger-row" data-entry-id="${entry.id}">
            <div class="ledger-row-top">
              <div class="serial-date">
                <span class="serial-badge">#${entry.serial_no}</span>
                <span>${escapeHtml(entry.entry_date)}</span>
              </div>
              <div style="display:flex;gap:5px;flex-wrap:wrap;">
                <span class="badge ${dirBadgeClass}">${escapeHtml(dirText)}</span>
                <span class="badge ${stBadgeClass}">${escapeHtml(stText)}</span>
              </div>
            </div>

            <div class="ledger-party-name">${escapeHtml(partyLabel)}</div>
            <div class="ledger-item-line">
              ${qtyPrefix}<strong>${escapeHtml(entry.title)}</strong>
              ${entry.description ? ` — ${escapeHtml(entry.description)}` : ""}
            </div>

            <div class="ledger-amounts-grid">
              <div>
                <span class="amt-cell-label">${escapeHtml(t("col_total"))}</span>
                <span class="amt-cell-val">${formatMoneyPaisa(entry.amount_paisa)}</span>
              </div>
              <div>
                <span class="amt-cell-label">${escapeHtml(t("col_paid"))}</span>
                <span class="amt-cell-val">${formatMoneyPaisa(entry.paid_paisa)}</span>
              </div>
              <div>
                <span class="amt-cell-label">${escapeHtml(t("col_balance"))}</span>
                <span class="amt-cell-val ${entry.direction === "LENA" ? "text-lena" : "text-dena"}">${formatMoneyPaisa(entry.balance_paisa)}</span>
              </div>
            </div>

            <div class="ledger-actions">
              ${
                canPay
                  ? `<button type="button" class="btn btn-primary btn-sm" data-action="pay" data-id="${entry.id}">${escapeHtml(t("btn_pay"))}</button>`
                  : ""
              }
              <button type="button" class="btn btn-outline btn-sm" data-action="edit" data-id="${entry.id}">${escapeHtml(t("btn_edit"))}</button>
              <button type="button" class="btn btn-outline btn-sm" data-action="history" data-id="${entry.id}">${escapeHtml(t("btn_history"))}</button>
              <button type="button" class="btn btn-outline btn-sm" data-action="readout" data-id="${entry.id}">${escapeHtml(t("sunayein_btn"))}</button>
              <button type="button" class="btn btn-danger-outline btn-sm" data-action="delete" data-id="${entry.id}">${escapeHtml(t("btn_delete"))}</button>
            </div>
          </article>
        `;
      })
      .join("");

    if (state.pagination.total_pages > 1) {
      pagBar.classList.remove("hidden");
      el("page-info").textContent = `${state.pagination.page} / ${state.pagination.total_pages}`;
      el("page-prev-btn").disabled = state.pagination.page <= 1;
      el("page-next-btn").disabled = state.pagination.page >= state.pagination.total_pages;
    } else {
      pagBar.classList.add("hidden");
    }
  }

  async function loadAnalyticsOverview() {
    try {
      const data = await apiFetch("/api/analytics/overview");
      state.analytics = data;
      const td = data.today || {};
      const yd = data.yesterday || {};
      const diff = data.net_difference_paisa || 0;

      el("today-pkt-date-badge").textContent = data.karachi_today || "—";
      el("kpi-today-sales").textContent = formatMoneyPaisa(td.sales_paisa || 0);
      el("kpi-today-cash").textContent = formatMoneyPaisa(td.cash_sales_paisa || 0);
      el("kpi-today-collected").textContent = formatMoneyPaisa(td.udhar_collected_paisa || 0);

      el("cmp-yesterday-sales").textContent = formatMoneyPaisa(yd.sales_paisa || 0);
      el("cmp-today-sales").textContent = formatMoneyPaisa(td.sales_paisa || 0);
      const diffEl = el("cmp-net-diff");
      diffEl.textContent = (diff > 0 ? "+" : "") + formatMoneyPaisa(diff);
      diffEl.className = "kpi-value " + (diff >= 0 ? "text-lena" : "text-dena");
      el("cmp-udhar-given").textContent = formatMoneyPaisa(td.udhar_given_paisa || 0);

      drawSalesChart(data.daily_series || []);
    } catch (_ignored) {}
  }

  function drawSalesChart(series) {
    const canvas = el("sales-chart-canvas");
    if (!canvas || !canvas.getContext) return;
    const ctx = canvas.getContext("2d");
    const width = canvas.width;
    const height = canvas.height;
    ctx.clearRect(0, 0, width, height);

    const padLeft = 56;
    const padRight = 18;
    const padTop = 26;
    const padBottom = 34;
    const plotW = width - padLeft - padRight;
    const plotH = height - padTop - padBottom;

    const maxRs = Math.max(100, ...series.map((d) => Math.ceil((d.sales_paisa || 0) / 100)));

    // Grid lines
    ctx.strokeStyle = "#E2E8F0";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#64748B";
    ctx.font = "12px sans-serif";
    for (let i = 0; i <= 4; i++) {
      const y = padTop + (plotH * i) / 4;
      ctx.beginPath();
      ctx.moveTo(padLeft, y);
      ctx.lineTo(width - padRight, y);
      ctx.stroke();
      const val = Math.round(maxRs * (1 - i / 4));
      ctx.fillText(val.toLocaleString("en-PK"), 4, y + 4);
    }

    if (!series.length) return;
    const barSlot = plotW / series.length;
    const barW = Math.min(48, barSlot * 0.56);

    series.forEach((d, idx) => {
      const rs = Math.round((d.sales_paisa || 0) / 100);
      const barH = Math.max(2, (rs / maxRs) * plotH);
      const x = padLeft + idx * barSlot + (barSlot - barW) / 2;
      const y = padTop + plotH - barH;

      ctx.fillStyle = idx === series.length - 1 ? "#0F766E" : "#38BDF8";
      ctx.fillRect(x, y, barW, barH);

      ctx.fillStyle = "#0F172A";
      ctx.font = "bold 11px sans-serif";
      ctx.textAlign = "center";
      if (rs > 0) {
        ctx.fillText(rs.toLocaleString("en-PK"), x + barW / 2, Math.max(14, y - 6));
      }

      ctx.fillStyle = "#475569";
      ctx.font = "11px sans-serif";
      ctx.fillText(String(d.date || "").slice(5), x + barW / 2, height - 10);
    });
    ctx.textAlign = "start";
  }

  async function loadProducts() {
    try {
      const data = await apiFetch("/api/products");
      state.products = data.products || [];
      renderProducts(data.low_stock_count || 0);
    } catch (_ignored) {}
  }

  function renderProducts(lowCount) {
    const list = el("stock-list");
    const empty = el("stock-empty");
    const badge = el("low-stock-count-badge");

    if (lowCount > 0) {
      badge.textContent = `${lowCount} ${t("stock_low_badge")}`;
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }

    if (!state.products.length) {
      list.innerHTML = "";
      empty.classList.remove("hidden");
      return;
    }

    empty.classList.add("hidden");
    list.innerHTML = state.products
      .map(
        (p) => `
        <div class="stock-item ${p.is_low_stock ? "is-low-stock" : ""}">
          <div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <strong>${escapeHtml(p.name)}</strong>
              <span class="badge ${p.is_low_stock ? "badge-low-stock" : "badge-in-stock"}">
                ${escapeHtml(p.is_low_stock ? t("stock_low_badge") : t("stock_ok_badge"))}
              </span>
            </div>
            <div class="muted-text">
              <strong>${p.stock_qty}</strong> ${escapeHtml(p.unit)}
              (Alert &le; ${p.low_stock_threshold})
            </div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button type="button" class="btn btn-outline btn-sm" data-prod-adj="-1" data-prod-id="${p.id}">${escapeHtml(t("stock_deduct_btn"))}</button>
            <button type="button" class="btn btn-outline btn-sm" data-prod-adj="1" data-prod-id="${p.id}">${escapeHtml(t("stock_restock_btn"))}</button>
            <button type="button" class="btn btn-danger-outline btn-sm" data-prod-del="${p.id}">${escapeHtml(t("btn_delete"))}</button>
          </div>
        </div>
      `
      )
      .join("");
  }

  function loadProfileFields() {
    if (!state.user || !state.user.shop) return;
    el("prof-owner-name").value = state.user.shop.owner_name || "";
    el("prof-shop-name").value = state.user.shop.shop_name || "";
    el("prof-city").value = state.user.shop.city || "";
    el("prof-phone").value = state.user.shop.phone || "";
  }

  async function loadShopMessages(markRead = false) {
    try {
      const data = await apiFetch(`/api/messages?mark_read=${markRead ? "1" : "0"}`);
      state.messages = data.messages || [];
      const unread = data.unread_from_admin || 0;
      const badge = el("shop-unread-badge");
      if (unread > 0) {
        badge.textContent = String(unread);
        badge.classList.remove("hidden");
      } else {
        badge.classList.add("hidden");
      }
      renderMessageThread("settings-message-thread");
      renderMessageThread("shutter-message-thread");
    } catch (_ignored) {}
  }

  function renderMessageThread(containerId) {
    const box = el(containerId);
    if (!box) return;
    if (!state.messages.length) {
      box.innerHTML = `<div class="muted-text" style="text-align:center;">${escapeHtml(t("no_messages"))}</div>`;
      return;
    }
    box.innerHTML = state.messages
      .map(
        (m) => `
        <div class="msg-bubble ${m.sender_type === "shop" ? "msg-from-shop" : "msg-from-admin"}">
          <div>${escapeHtml(m.message)}</div>
          <div class="msg-meta">${escapeHtml(m.sender_type === "admin" ? "Supreme Admin" : "You")} · ${escapeHtml(String(m.created_at).slice(0, 16).replace("T", " "))}</div>
        </div>
      `
      )
      .join("");
    box.scrollTop = box.scrollHeight;
  }

  function updateDirectionPills(containerId, activeDir) {
    const group = el(containerId);
    if (!group) return;
    group.querySelectorAll(".dir-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-dir") === activeDir);
    });
  }

  function openNewEntryModal(editEntry = null) {
    showBoxError("entry-modal-error", "");
    el("inline-party-box").classList.add("hidden");
    if (editEntry) {
      el("entry-modal-title").textContent = t("edit_entry_modal_title");
      el("entry-edit-id").value = String(editEntry.id);
      el("entry-party-id").value = editEntry.party_id ? String(editEntry.party_id) : "";
      el("entry-mode").value = editEntry.mode || "Udhar";
      state.modalDirection = editEntry.direction;
      updateDirectionPills("modal-direction-group", state.modalDirection);
      el("entry-amount").value = String(editEntry.amount_paisa / 100);
      el("entry-qty").value = editEntry.quantity_text || "";
      el("entry-date").value = editEntry.entry_date;
      el("entry-title").value = editEntry.title;
      el("entry-description").value = editEntry.description || "";
    } else {
      el("entry-modal-title").textContent = t("new_entry_modal_title");
      el("entry-edit-id").value = "";
      el("entry-party-id").value = "";
      el("entry-mode").value = "Udhar";
      state.modalDirection = "LENA";
      updateDirectionPills("modal-direction-group", "LENA");
      el("entry-amount").value = "";
      el("entry-qty").value = "";
      el("entry-date").value = state.karachiToday || "";
      el("entry-title").value = "";
      el("entry-description").value = "";
    }
    openModal("entry-modal");
  }

  function openPaymentModal(entry) {
    showBoxError("payment-modal-error", "");
    el("payment-entry-id").value = String(entry.id);
    el("payment-amount").value = "";
    el("payment-date").value = state.karachiToday || "";
    el("payment-note").value = "";
    el("pay-full-btn").dataset.fullRs = String(entry.balance_paisa / 100);
    el("payment-entry-summary").innerHTML = `
      <div><strong>#${entry.serial_no} — ${escapeHtml(entry.party_name || t("cash_sale_badge"))}</strong> (${escapeHtml(entry.title)})</div>
      <div style="margin-top:4px;">
        ${escapeHtml(t("col_total"))}: <strong>${formatMoneyPaisa(entry.amount_paisa)}</strong> |
        ${escapeHtml(t("col_balance"))}: <strong>${formatMoneyPaisa(entry.balance_paisa)}</strong>
      </div>
    `;
    openModal("payment-modal");
  }

  async function openHistoryModal(entryId) {
    const content = el("history-content");
    content.innerHTML = "...";
    openModal("history-modal");
    try {
      const data = await apiFetch(`/api/entries/${entryId}/history`);
      const e = data.entry;
      const payments = data.payments || [];
      const audits = data.audit_log || [];
      const pHtml = payments.length
        ? payments.map((p) => `<div class="history-item"><strong>${formatMoneyPaisa(p.amount_paisa)}</strong> — ${escapeHtml(p.payment_date)} ${p.note ? `(${escapeHtml(p.note)})` : ""}</div>`).join("")
        : `<p class="muted-text">${escapeHtml(t("no_payments"))}</p>`;
      const aHtml = audits.length
        ? audits.map((a) => `<div class="history-item"><strong>${escapeHtml(a.action)}</strong> · <span class="muted-text">${escapeHtml(a.created_at)}</span></div>`).join("")
        : `<p class="muted-text">${escapeHtml(t("no_audits"))}</p>`;
      content.innerHTML = `
        <div class="summary-box"><strong>#${e.serial_no} — ${escapeHtml(e.party_name || t("cash_sale_badge"))}</strong> (${escapeHtml(e.title)})</div>
        <div class="history-section-title">${escapeHtml(t("payments_heading"))}</div>${pHtml}
        <div class="history-section-title">${escapeHtml(t("audit_heading"))}</div>${aHtml}
      `;
    } catch (err) {
      content.innerHTML = `<div class="alert-box alert-error">${escapeHtml(err.message)}</div>`;
    }
  }

  function openDeleteModal(entry) {
    state.deleteEntryId = entry.id;
    showBoxError("delete-modal-error", "");
    el("delete-confirm-text").textContent = t("delete_confirm_prompt", {
      serial: entry.serial_no,
      party: entry.party_name || t("cash_sale_badge")
    });
    openModal("delete-modal");
  }

  function bindEvents() {
    window.addEventListener("online", () => setOfflineBanner(false));
    window.addEventListener("offline", () => setOfflineBanner(true));
    setOfflineBanner(!navigator.onLine);

    el("offline-retry-btn")?.addEventListener("click", async () => {
      try {
        const res = await fetch("/health", { cache: "no-store" });
        if (res.ok) {
          setOfflineBanner(false);
          await refreshSession();
        }
      } catch (_e) {
        setOfflineBanner(true);
      }
    });

    window.addEventListener("popstate", () => {
      if (modalStack.length > 0) {
        closeModal(modalStack[modalStack.length - 1], true);
      }
    });

    document.addEventListener("focusin", (e) => {
      if (e.target && e.target.matches("input, select, textarea")) {
        setTimeout(() => e.target.scrollIntoView({ block: "center", behavior: "smooth" }), 220);
      }
    });

    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }

    // Sidebar Drawer & Nav
    el("menu-toggle-btn").addEventListener("click", () => {
      const nav = el("side-navbar");
      const open = !nav.classList.contains("is-open");
      nav.classList.toggle("is-open", open);
      el("sidebar-backdrop").classList.toggle("hidden", !open);
    });
    el("sidebar-backdrop").addEventListener("click", closeMobileDrawer);
    document.querySelectorAll("[data-nav-page]").forEach((btn) => {
      btn.addEventListener("click", () => switchPage(btn.getAttribute("data-nav-page")));
    });

    const changeLanguage = async (nextLang) => {
      applyLanguage(nextLang);
      if (state.user) {
        updateShutterUI(state.user.shop);
        renderLedger();
        try {
          await apiFetch("/api/auth/language", { method: "POST", body: { lang: nextLang } });
        } catch (_ignored) {}
      }
    };

    el("lang-toggle-btn").addEventListener("click", () => changeLanguage(getLang() === "en" ? "ur" : "en"));
    el("set-lang-en").addEventListener("click", () => changeLanguage("en"));
    el("set-lang-ur").addEventListener("click", () => changeLanguage("ur"));

    // Auth Tabs
    el("tab-login").addEventListener("click", () => {
      el("tab-login").classList.add("active");
      el("tab-register").classList.remove("active");
      el("login-form").classList.remove("hidden");
      el("register-form").classList.add("hidden");
      showBoxError("auth-error", "");
    });
    el("tab-register").addEventListener("click", () => {
      el("tab-register").classList.add("active");
      el("tab-login").classList.remove("active");
      el("register-form").classList.remove("hidden");
      el("login-form").classList.add("hidden");
      showBoxError("auth-error", "");
    });

    el("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await withSubmitLock(e.currentTarget, async () => {
        showBoxError("auth-error", "");
        try {
          const res = await apiFetch("/api/auth/login", {
            method: "POST",
            body: { username: el("login-username").value.trim(), password: el("login-password").value }
          });
          state.user = res.user;
          el("login-password").value = "";
          await refreshSession();
        } catch (err) {
          showBoxError("auth-error", err.message);
        }
      });
    });

    el("register-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await withSubmitLock(e.currentTarget, async () => {
        showBoxError("auth-error", "");
        try {
          await apiFetch("/api/auth/register", {
            method: "POST",
            body: {
              shop_name: el("reg-shop-name").value.trim(),
              owner_name: el("reg-owner-name").value.trim(),
              city: el("reg-city").value.trim(),
              phone: el("reg-phone").value.trim(),
              username: el("reg-username").value.trim(),
              password: el("reg-password").value,
              preferred_lang: getLang()
            }
          });
          el("reg-password").value = "";
          await refreshSession();
        } catch (err) {
          showBoxError("auth-error", err.message);
        }
      });
    });

    const performLogout = async () => {
      stopStatusPolling();
      try {
        await apiFetch("/api/auth/logout", { method: "POST", body: {} });
      } catch (_ignored) {}
      await refreshSession();
    };
    el("logout-btn").addEventListener("click", performLogout);
    el("shutter-logout-btn").addEventListener("click", performLogout);

    // Entry Modal & Inline Party
    el("open-new-entry-btn").addEventListener("click", () => openNewEntryModal(null));
    el("modal-direction-group").addEventListener("click", (e) => {
      const btn = e.target.closest(".dir-pill");
      if (!btn) return;
      state.modalDirection = btn.getAttribute("data-dir");
      updateDirectionPills("modal-direction-group", state.modalDirection);
    });
    el("toggle-inline-party").addEventListener("click", () => el("inline-party-box").classList.toggle("hidden"));
    el("save-inline-party-btn").addEventListener("click", async () => {
      showBoxError("entry-modal-error", "");
      try {
        const res = await apiFetch("/api/parties", {
          method: "POST",
          body: { name: el("inline-party-name").value.trim(), phone: el("inline-party-phone").value.trim() }
        });
        el("inline-party-name").value = "";
        el("inline-party-phone").value = "";
        el("inline-party-box").classList.add("hidden");
        await loadParties();
        el("entry-party-id").value = String(res.party.id);
        showToast(t("party_saved_toast"));
      } catch (err) {
        showBoxError("entry-modal-error", err.message);
      }
    });

    el("entry-modal-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await withSubmitLock(e.currentTarget, async () => {
        showBoxError("entry-modal-error", "");
        const editId = el("entry-edit-id").value;
        const pidVal = el("entry-party-id").value;
        const payload = {
          party_id: pidVal ? Number(pidVal) : null,
          mode: el("entry-mode").value,
          direction: state.modalDirection,
          amount: el("entry-amount").value.trim(),
          quantity_text: el("entry-qty").value.trim(),
          entry_date: el("entry-date").value,
          title: el("entry-title").value.trim(),
          description: el("entry-description").value.trim(),
          lang: getLang()
        };
        try {
          if (editId) {
            await apiFetch(`/api/entries/${editId}`, { method: "PUT", body: payload });
          } else {
            await apiFetch("/api/entries", { method: "POST", body: payload });
            state.pagination.page = 1;
          }
          closeModal("entry-modal");
          showToast(t("saved_toast"));
          await loadAllShopData();
        } catch (err) {
          showBoxError("entry-modal-error", err.message);
        }
      });
    });

    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.getAttribute("data-close-modal")));
    });

    // Ledger Actions
    el("ledger-list").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.getAttribute("data-action");
      const entry = state.entries.find((it) => it.id === Number(btn.getAttribute("data-id")));
      if (!entry) return;
      if (action === "pay") openPaymentModal(entry);
      if (action === "edit") openNewEntryModal(entry);
      if (action === "history") openHistoryModal(entry.id);
      if (action === "readout" && window.KhataVoice) window.KhataVoice.triggerReadout("entry", entry.id);
      if (action === "delete") openDeleteModal(entry);
    });

    el("pay-full-btn").addEventListener("click", () => {
      el("payment-amount").value = el("pay-full-btn").dataset.fullRs || "";
    });
    el("payment-modal-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await withSubmitLock(e.currentTarget, async () => {
        showBoxError("payment-modal-error", "");
        try {
          await apiFetch(`/api/entries/${el("payment-entry-id").value}/payments`, {
            method: "POST",
            body: {
              amount: el("payment-amount").value.trim(),
              payment_date: el("payment-date").value,
              note: el("payment-note").value.trim()
            }
          });
          closeModal("payment-modal");
          showToast(t("payment_saved_toast"));
          await loadAllShopData();
        } catch (err) {
          showBoxError("payment-modal-error", err.message);
        }
      });
    });

    el("confirm-delete-btn").addEventListener("click", async (e) => {
      await withSubmitLock(e.currentTarget, async () => {
        if (!state.deleteEntryId) return;
        try {
          await apiFetch(`/api/entries/${state.deleteEntryId}`, { method: "DELETE", body: {} });
          closeModal("delete-modal");
          state.deleteEntryId = null;
          showToast(t("deleted_toast"));
          await loadAllShopData();
        } catch (err) {
          showBoxError("delete-modal-error", err.message);
        }
      });
    });

    // Filters & Pagination
    let searchTimer = null;
    el("filter-search").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.pagination.page = 1;
        loadEntries();
      }, 220);
    });
    ["filter-status", "filter-direction", "filter-date-from", "filter-date-to"].forEach((id) => {
      el(id).addEventListener("change", () => {
        state.pagination.page = 1;
        loadEntries();
      });
    });
    el("filter-date-mode").addEventListener("change", (e) => {
      el("custom-date-range").classList.toggle("hidden", e.target.value !== "custom");
      state.pagination.page = 1;
      loadEntries();
    });
    el("page-prev-btn").addEventListener("click", () => {
      if (state.pagination.page > 1) {
        state.pagination.page -= 1;
        loadEntries();
      }
    });
    el("page-next-btn").addEventListener("click", () => {
      if (state.pagination.page < state.pagination.total_pages) {
        state.pagination.page += 1;
        loadEntries();
      }
    });

    // Stock Management
    el("stock-add-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await withSubmitLock(e.currentTarget, async () => {
        showBoxError("stock-error", "");
        try {
          await apiFetch("/api/products", {
            method: "POST",
            body: {
              name: el("prod-name").value.trim(),
              stock_qty: el("prod-qty").value,
              unit: el("prod-unit").value.trim(),
              low_stock_threshold: el("prod-threshold").value
            }
          });
          el("stock-add-form").reset();
          el("prod-unit").value = "kilo";
          el("prod-threshold").value = "10";
          showToast(t("saved_toast"));
          await loadProducts();
        } catch (err) {
          showBoxError("stock-error", err.message);
        }
      });
    });

    el("stock-list").addEventListener("click", async (e) => {
      const adjBtn = e.target.closest("button[data-prod-adj]");
      if (adjBtn) {
        const id = adjBtn.getAttribute("data-prod-id");
        const delta = Number(adjBtn.getAttribute("data-prod-adj"));
        try {
          await apiFetch(`/api/products/${id}/adjust`, { method: "POST", body: { delta } });
          await loadProducts();
        } catch (err) {
          showBoxError("stock-error", err.message);
        }
        return;
      }
      const delBtn = e.target.closest("button[data-prod-del]");
      if (delBtn) {
        try {
          await apiFetch(`/api/products/${delBtn.getAttribute("data-prod-del")}`, { method: "DELETE", body: {} });
          showToast(t("deleted_toast"));
          await loadProducts();
        } catch (err) {
          showBoxError("stock-error", err.message);
        }
      }
    });

    // Profile Save
    el("profile-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await withSubmitLock(e.currentTarget, async () => {
        showBoxError("profile-error", "");
        try {
          const res = await apiFetch("/api/auth/profile", {
            method: "PUT",
            body: {
              owner_name: el("prof-owner-name").value.trim(),
              shop_name: el("prof-shop-name").value.trim(),
              city: el("prof-city").value.trim(),
              phone: el("prof-phone").value.trim()
            }
          });
          state.user.shop = Object.assign(state.user.shop, res.shop);
          el("header-shop-name").textContent = res.shop.shop_name;
          el("sidebar-shop-summary").textContent = `${res.shop.owner_name} · ${res.shop.city || ""}`;
          showToast(t("saved_toast"));
        } catch (err) {
          showBoxError("profile-error", err.message);
        }
      });
    });

    // Shop -> Admin Messages (Settings + Shutter Lock Screen)
    const bindMsgForm = (formId, inputId) => {
      el(formId)?.addEventListener("submit", async (e) => {
        e.preventDefault();
        await withSubmitLock(e.currentTarget, async () => {
          const inp = el(inputId);
          const msg = inp.value.trim();
          if (!msg) return;
          try {
            await apiFetch("/api/messages", { method: "POST", body: { message: msg } });
            inp.value = "";
            await loadShopMessages(true);
            showToast(t("saved_toast"));
          } catch (err) {
            showToast(err.message);
          }
        });
      });
    };
    bindMsgForm("settings-message-form", "settings-message-input");
    bindMsgForm("shutter-message-form", "shutter-message-input");
  }

  document.addEventListener("DOMContentLoaded", async () => {
    applyLanguage(getLang());
    bindEvents();
    if (window.KhataVoice) {
      window.KhataVoice.init({
        apiFetch,
        getState: () => state,
        reloadData: loadAllShopData,
        showToast,
        openModal,
        closeModal,
        formatMoneyPaisa,
        escapeHtml,
        handleShopClosed: (code) => {
          if (state.user && state.user.shop) {
            state.user.shop.shop_status = "Closed";
            state.user.shop.payment_status = code === "shop_closed_unpaid" ? "Unpaid" : "Paid";
            updateShutterUI(state.user.shop);
          }
        }
      });
    }
    try {
      await refreshSession();
    } catch (err) {
      showToast(err.message);
    }
  });
})();
