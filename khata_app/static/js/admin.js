(function () {
  const { getLang, t, translateServerError, applyLanguage } = window.KhataI18n;

  const state = {
    csrfToken: document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "",
    adminEnabled: false,
    authenticated: false,
    activePage: "shops",
    filterMode: "all",
    shops: [],
    threads: [],
    activeThreadShopId: null,
    pendingConfirm: null,
    pollTimer: null
  };

  function el(id) {
    return document.getElementById(id);
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatMoneyPaisa(paisa) {
    const absPaisa = Math.abs(Number(paisa || 0));
    const wholeRs = Math.floor(absPaisa / 100);
    const remPaisa = absPaisa % 100;
    const formattedRs = wholeRs.toLocaleString("en-PK");
    if (remPaisa === 0) return `Rs. ${formattedRs}`;
    return `Rs. ${formattedRs}.${String(remPaisa).padStart(2, "0")}`;
  }

  function formatShortDate(iso) {
    if (!iso) return t("admin_never");
    return String(iso).replace("T", " ").slice(0, 10);
  }

  function showToast(msg) {
    const toast = el("toast");
    toast.textContent = msg;
    toast.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => toast.classList.add("hidden"), 2500);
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
    } catch (_e) {
      setOfflineBanner(true);
      throw new Error(t("err_network"));
    }
    setOfflineBanner(false);
    const data = await response.json().catch(() => ({}));
    if (data && data.csrf_token) state.csrfToken = data.csrf_token;
    if (!response.ok) {
      const err = new Error(translateServerError(data));
      err.code = data.code || "";
      throw err;
    }
    return data;
  }

  function openModal(id) {
    el(id).classList.remove("hidden");
  }

  function closeModal(id) {
    el(id).classList.add("hidden");
  }

  function closeDrawer() {
    el("admin-side-navbar")?.classList.remove("is-open");
    el("admin-sidebar-backdrop")?.classList.add("hidden");
  }

  function switchAdminPage(pageName) {
    state.activePage = pageName;
    closeDrawer();
    el("admin-page-shops").classList.toggle("hidden", pageName !== "shops");
    el("admin-page-messages").classList.toggle("hidden", pageName !== "messages");
    document.querySelectorAll("[data-admin-page]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-admin-page") === pageName);
    });
    if (pageName === "messages") loadMessageThreads();
  }

  function updateUnreadNavbarAlert(totalUnread) {
    const msgBtn = el("admin-nav-messages-btn");
    const badge = el("admin-unread-badge");
    if (!msgBtn || !badge) return;
    if (totalUnread > 0) {
      msgBtn.classList.add("nav-alert-red");
      badge.textContent = String(totalUnread);
      badge.classList.remove("hidden");
    } else {
      msgBtn.classList.remove("nav-alert-red");
      badge.classList.add("hidden");
    }
  }

  function drawPaidUnpaidChart(paidCount, unpaidCount) {
    const canvas = el("admin-paid-chart");
    if (!canvas || !canvas.getContext) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    const total = paidCount + unpaidCount;
    el("admin-paid-share-label").textContent = total ? `${paidCount} Paid / ${unpaidCount} Unpaid` : "0 Shops";

    const cx = 92;
    const cy = h / 2;
    const r = 62;

    if (total === 0) {
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.strokeStyle = "#E2E8F0";
      ctx.lineWidth = 22;
      ctx.stroke();
      return;
    }

    const paidAngle = (paidCount / total) * Math.PI * 2;
    ctx.lineWidth = 24;

    if (paidCount > 0) {
      ctx.beginPath();
      ctx.arc(cx, cy, r, -Math.PI / 2, -Math.PI / 2 + paidAngle);
      ctx.strokeStyle = "#15803D";
      ctx.stroke();
    }
    if (unpaidCount > 0) {
      ctx.beginPath();
      ctx.arc(cx, cy, r, -Math.PI / 2 + paidAngle, -Math.PI / 2 + Math.PI * 2);
      ctx.strokeStyle = "#DC2626";
      ctx.stroke();
    }

    ctx.fillStyle = "#0F172A";
    ctx.font = "bold 18px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(String(total), cx, cy + 6);
    ctx.textAlign = "start";

    // Legend
    ctx.font = "bold 13px sans-serif";
    ctx.fillStyle = "#15803D";
    ctx.fillRect(190, 56, 14, 14);
    ctx.fillStyle = "#0F172A";
    ctx.fillText(`Paid: ${paidCount}`, 212, 68);

    ctx.fillStyle = "#DC2626";
    ctx.fillRect(190, 90, 14, 14);
    ctx.fillStyle = "#0F172A";
    ctx.fillText(`Unpaid: ${unpaidCount}`, 212, 102);
  }

  async function refreshAdminSession() {
    const data = await apiFetch("/api/admin/me");
    state.adminEnabled = Boolean(data.admin_enabled);
    state.authenticated = Boolean(data.authenticated);
    el("admin-today-date").textContent = data.karachi_today || "—";

    el("admin-disabled-box").classList.toggle("hidden", state.adminEnabled);
    el("admin-login-form").classList.toggle("hidden", !state.adminEnabled || state.authenticated);

    if (state.authenticated) {
      el("admin-user-label").textContent = `Admin: ${data.admin_user || ""}`;
      el("admin-login-view").classList.add("hidden");
      el("admin-dashboard-view").classList.remove("hidden");
      el("admin-logout-btn").classList.remove("hidden");
      el("admin-menu-toggle").classList.remove("hidden");
      await loadShops();
      clearInterval(state.pollTimer);
      state.pollTimer = setInterval(() => {
        if (state.authenticated && navigator.onLine) loadShops();
      }, 15000);
    } else {
      clearInterval(state.pollTimer);
      el("admin-logout-btn").classList.add("hidden");
      el("admin-menu-toggle").classList.add("hidden");
      el("admin-dashboard-view").classList.add("hidden");
      el("admin-login-view").classList.remove("hidden");
    }
  }

  async function loadShops() {
    const params = new URLSearchParams();
    const q = el("admin-search").value.trim();
    if (q) params.set("q", q);
    if (state.filterMode && state.filterMode !== "all") params.set("filter", state.filterMode);

    const data = await apiFetch(`/api/admin/shops?${params.toString()}`);
    const sum = data.summary || {};
    el("admin-sum-total").textContent = String(sum.total_shops || 0);
    el("admin-sum-open").textContent = String(sum.open_shops || 0);
    el("admin-sum-closed").textContent = String(sum.closed_shops || 0);
    el("admin-sum-unpaid").textContent = String(sum.unpaid_shops || 0);

    drawPaidUnpaidChart(sum.paid_shops || 0, sum.unpaid_shops || 0);
    updateUnreadNavbarAlert(sum.total_unread_messages || 0);

    state.shops = data.shops || [];
    renderShops();
  }

  function renderShops() {
    const list = el("admin-shops-list");
    const empty = el("admin-shops-empty");
    if (!state.shops.length) {
      list.innerHTML = "";
      empty.classList.remove("hidden");
      return;
    }
    empty.classList.add("hidden");
    list.innerHTML = state.shops
      .map((s) => {
        const isPaid = s.payment_status === "Paid";
        const isClosed = s.shop_status === "Closed";
        return `
          <article class="card" data-shop-id="${s.shop_id}">
            <div class="section-header" style="margin-bottom:6px;">
              <div>
                <div class="ledger-party-name">${escapeHtml(s.shop_name)}</div>
                <div class="muted-text">${escapeHtml(t("admin_col_owner"))}: <strong>${escapeHtml(s.owner_name)}</strong></div>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                ${s.unread_from_shop > 0 ? `<span class="badge badge-dena">${s.unread_from_shop} new msg</span>` : ""}
                <span class="badge ${isPaid ? "badge-cash" : "badge-udhar"}">${escapeHtml(s.payment_status)}</span>
                <span class="badge ${isClosed ? "badge-dena" : "badge-lena"}">${escapeHtml(s.shop_status)}</span>
              </div>
            </div>

            <div class="admin-shop-meta">
              <div><span class="amt-cell-label">${escapeHtml(t("admin_col_city"))}</span><strong>${escapeHtml(s.city || "—")}</strong></div>
              <div><span class="amt-cell-label">${escapeHtml(t("admin_col_phone"))}</span><strong>${escapeHtml(s.phone || "—")}</strong></div>
              <div><span class="amt-cell-label">${escapeHtml(t("admin_col_plan"))}</span><strong>${escapeHtml(s.plan_name)}</strong></div>
              <div><span class="amt-cell-label">${escapeHtml(t("admin_col_amount"))}</span><strong>${formatMoneyPaisa(s.monthly_fee_paisa)}</strong></div>
              <div><span class="amt-cell-label">${escapeHtml(t("admin_col_due"))}</span><strong>${escapeHtml(s.due_date || "—")}</strong></div>
              <div><span class="amt-cell-label">${escapeHtml(t("admin_col_last_pay"))}</span><strong>${escapeHtml(formatShortDate(s.last_payment_at))}</strong></div>
            </div>

            <div class="admin-controls-row">
              <button type="button" class="btn btn-outline btn-sm" data-action="edit-plan" data-id="${s.shop_id}">${escapeHtml(t("admin_btn_edit_plan"))}</button>
              <button type="button" class="btn btn-outline btn-sm" data-action="toggle-payment" data-next="${isPaid ? "Unpaid" : "Paid"}" data-id="${s.shop_id}">
                ${escapeHtml(isPaid ? t("admin_btn_mark_unpaid") : t("admin_btn_mark_paid"))}
              </button>
              <button type="button" class="btn ${isClosed ? "btn-primary" : "btn-danger"} btn-sm" data-action="toggle-shop" data-next="${isClosed ? "Open" : "Closed"}" data-id="${s.shop_id}">
                ${escapeHtml(isClosed ? t("admin_btn_open_shop") : t("admin_btn_close_shop"))}
              </button>
              <button type="button" class="btn btn-outline btn-sm" data-action="message" data-id="${s.shop_id}">${escapeHtml(t("admin_btn_message"))}</button>
              <button type="button" class="btn btn-danger-outline btn-sm" data-action="delete-shop" data-id="${s.shop_id}">${escapeHtml(t("admin_btn_delete"))}</button>
            </div>
          </article>
        `;
      })
      .join("");
  }

  async function loadMessageThreads() {
    const data = await apiFetch("/api/admin/messages");
    state.threads = data.threads || [];
    updateUnreadNavbarAlert(data.total_unread || 0);
    renderThreadsList();
    if (state.activeThreadShopId) {
      await openThread(state.activeThreadShopId);
    }
  }

  function renderThreadsList() {
    const box = el("admin-threads-list");
    if (!box) return;
    box.innerHTML = state.threads
      .map(
        (th) => `
        <button type="button" class="nav-item ${state.activeThreadShopId === th.shop_id ? "active" : ""}" data-thread-shop="${th.shop_id}" style="border-bottom:1px solid var(--border);border-radius:0;">
          <div style="text-align:start;min-width:0;flex:1;">
            <div style="font-weight:700;">${escapeHtml(th.shop_name)}</div>
            <div class="muted-text" style="font-size:0.78rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(th.last_message || th.owner_name)}</div>
          </div>
          ${th.unread_count > 0 ? `<span class="nav-badge">${th.unread_count}</span>` : ""}
        </button>
      `
      )
      .join("");
  }

  async function openThread(shopId) {
    state.activeThreadShopId = shopId;
    const data = await apiFetch(`/api/admin/shops/${shopId}/messages`);
    updateUnreadNavbarAlert(data.total_unread || 0);
    el("admin-active-thread-title").textContent = `${data.shop.shop_name} (${data.shop.owner_name})`;

    const box = el("admin-inbox-thread");
    const msgs = data.messages || [];
    box.innerHTML = msgs.length
      ? msgs
          .map(
            (m) => `
            <div class="msg-bubble ${m.sender_type === "admin" ? "msg-from-shop" : "msg-from-admin"}">
              <div>${escapeHtml(m.message)}</div>
              <div class="msg-meta">${escapeHtml(m.sender_type === "admin" ? "Supreme Admin" : data.shop.shop_name)} · ${escapeHtml(String(m.created_at).slice(0, 16).replace("T", " "))}</div>
            </div>
          `
          )
          .join("")
      : `<div class="muted-text" style="text-align:center;">${escapeHtml(t("no_messages"))}</div>`;
    box.scrollTop = box.scrollHeight;

    state.threads.forEach((th) => {
      if (th.shop_id === shopId) th.unread_count = 0;
    });
    renderThreadsList();
  }

  function openPlanModal(shop) {
    showBoxError("plan-modal-error", "");
    el("plan-shop-id").value = String(shop.shop_id);
    el("plan-name-input").value = shop.plan_name || "Monthly Basic";
    el("plan-amount-input").value = String((shop.monthly_fee_paisa || 0) / 100);
    openModal("plan-modal");
  }

  function openConfirmAction(shop, kind, nextVal) {
    showBoxError("admin-confirm-error", "");
    state.pendingConfirm = { shopId: shop.shop_id, kind, nextVal };
    let msg = "";
    if (kind === "payment") {
      msg = t(nextVal === "Paid" ? "admin_confirm_paid" : "admin_confirm_unpaid", { shop: shop.shop_name });
    } else if (kind === "shop") {
      msg = t(nextVal === "Closed" ? "admin_confirm_close" : "admin_confirm_open", { shop: shop.shop_name });
    } else if (kind === "delete") {
      msg = t("admin_confirm_delete", { shop: shop.shop_name });
    }
    el("admin-confirm-text").textContent = msg;
    el("admin-confirm-ok-btn").className = kind === "delete" || nextVal === "Closed" ? "btn btn-danger" : "btn btn-primary";
    openModal("admin-confirm-modal");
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
          await refreshAdminSession();
        }
      } catch (_e) {
        setOfflineBanner(true);
      }
    });

    el("admin-menu-toggle")?.addEventListener("click", () => {
      const nav = el("admin-side-navbar");
      const open = !nav.classList.contains("is-open");
      nav.classList.toggle("is-open", open);
      el("admin-sidebar-backdrop").classList.toggle("hidden", !open);
    });
    el("admin-sidebar-backdrop")?.addEventListener("click", closeDrawer);

    document.querySelectorAll("[data-admin-page]").forEach((btn) => {
      btn.addEventListener("click", () => switchAdminPage(btn.getAttribute("data-admin-page")));
    });

    el("lang-toggle-btn").addEventListener("click", () => {
      applyLanguage(getLang() === "en" ? "ur" : "en");
      if (state.authenticated) renderShops();
    });

    el("admin-login-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBoxError("admin-auth-error", "");
      try {
        await apiFetch("/api/admin/login", {
          method: "POST",
          body: { username: el("admin-username").value.trim(), password: el("admin-password").value }
        });
        el("admin-password").value = "";
        await refreshAdminSession();
      } catch (err) {
        showBoxError("admin-auth-error", err.message);
      }
    });

    el("admin-logout-btn").addEventListener("click", async () => {
      try {
        await apiFetch("/api/admin/logout", { method: "POST", body: {} });
      } catch (_ignored) {}
      await refreshAdminSession();
    });

    let searchTimer = null;
    el("admin-search")?.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadShops(), 220);
    });

    el("admin-filter-pills")?.addEventListener("click", (e) => {
      const chip = e.target.closest("button[data-filter]");
      if (!chip) return;
      state.filterMode = chip.getAttribute("data-filter");
      el("admin-filter-pills").querySelectorAll(".filter-chip").forEach((c) => {
        c.classList.toggle("active", c === chip);
      });
      loadShops();
    });

    el("admin-shops-list")?.addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.getAttribute("data-action");
      const shopId = Number(btn.getAttribute("data-id"));
      const shop = state.shops.find((s) => s.shop_id === shopId);
      if (!shop) return;

      if (action === "edit-plan") openPlanModal(shop);
      if (action === "toggle-payment") openConfirmAction(shop, "payment", btn.getAttribute("data-next"));
      if (action === "toggle-shop") openConfirmAction(shop, "shop", btn.getAttribute("data-next"));
      if (action === "delete-shop") openConfirmAction(shop, "delete", "DELETE");
      if (action === "message") {
        state.activeThreadShopId = shopId;
        switchAdminPage("messages");
      }
    });

    el("admin-threads-list")?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-thread-shop]");
      if (!btn) return;
      openThread(Number(btn.getAttribute("data-thread-shop")));
    });

    el("admin-inbox-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.activeThreadShopId) return;
      const inp = el("admin-inbox-input");
      const msg = inp.value.trim();
      if (!msg) return;
      try {
        await apiFetch(`/api/admin/shops/${state.activeThreadShopId}/messages`, {
          method: "POST",
          body: { message: msg }
        });
        inp.value = "";
        await openThread(state.activeThreadShopId);
        showToast(t("saved_toast"));
      } catch (err) {
        showToast(err.message);
      }
    });

    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.getAttribute("data-close-modal")));
    });

    el("plan-modal-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      showBoxError("plan-modal-error", "");
      const shopId = el("plan-shop-id").value;
      try {
        await apiFetch(`/api/admin/shops/${shopId}/plan`, {
          method: "PUT",
          body: { plan_name: el("plan-name-input").value.trim(), amount: el("plan-amount-input").value.trim() }
        });
        closeModal("plan-modal");
        showToast(t("saved_toast"));
        await loadShops();
      } catch (err) {
        showBoxError("plan-modal-error", err.message);
      }
    });

    el("admin-confirm-ok-btn").addEventListener("click", async () => {
      if (!state.pendingConfirm) return;
      showBoxError("admin-confirm-error", "");
      const { shopId, kind, nextVal } = state.pendingConfirm;
      try {
        if (kind === "payment") {
          await apiFetch(`/api/admin/shops/${shopId}/payment-status`, { method: "POST", body: { payment_status: nextVal } });
        } else if (kind === "shop") {
          await apiFetch(`/api/admin/shops/${shopId}/shop-status`, { method: "POST", body: { shop_status: nextVal } });
        } else if (kind === "delete") {
          await apiFetch(`/api/admin/shops/${shopId}`, { method: "DELETE", body: { confirm: true } });
        }
        closeModal("admin-confirm-modal");
        state.pendingConfirm = null;
        showToast(t("saved_toast"));
        await loadShops();
      } catch (err) {
        showBoxError("admin-confirm-error", err.message);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", async () => {
    applyLanguage(getLang());
    bindEvents();
    try {
      await refreshAdminSession();
    } catch (err) {
      showToast(err.message);
    }
  });
})();
