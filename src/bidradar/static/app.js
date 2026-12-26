(() => {
  const WATCHES_KEY = "bidradar.watches.v1";
  const SAVED_KEY = "bidradar.saved.v1";
  const LAST_SEARCH_KEY = "bidradar.last_search.v1";
  const MAX_WATCHES = 20;
  const AUTH_ERROR_FALLBACK = "统一账号登录未完成，请稍后重试";
  const AUTH_ERROR_MESSAGES = Object.freeze({
    access_denied: "已取消统一账号授权登录",
    login_required: "请先登录奇点序列统一账号后再试",
    consent_required: "需要完成账号授权确认后方可登录",
    interaction_required: "请重新发起登录以完成安全验证",
    invalid_request: "登录请求参数无效，请重新发起登录",
    invalid_scope: "登录授权范围配置异常，请稍后重试",
    unauthorized_client: "当前应用尚未完成统一账号授权配置",
    unsupported_response_type: "登录授权方式不受支持，请稍后重试",
    server_error: "统一账号服务暂不可用，请稍后重试",
    temporarily_unavailable: "统一账号服务繁忙，请稍后重试",
    oauth_error: "统一账号登录未完成，请稍后重试",
    login_init_failed: "登录发起失败，请稍后重试",
  });

  const DEFAULT_WATCHES = [
    {
      name: "AI 与政务算力基建",
      keywords: ["人工智能", "算力", "大模型", "信息化", "Software"],
      regions: [],
      sources: [],
      exclude: ["废标", "终止公告"],
      min_amount: 0,
      enabled: true,
    },
    {
      name: "海外云合规与网络安全",
      keywords: ["Cloud", "Cybersecurity", "AI", "Digital", "网络安全"],
      regions: [],
      sources: ["ted", "worldbank", "ggzy", "gd"],
      exclude: ["废标"],
      min_amount: 0,
      enabled: true,
    },
  ];

  const state = {
    sources: [],
    selectedSources: new Set(),
    tenders: [],
    lastSearchSummary: null,
    currentDetail: null,
    watches: loadStorage(WATCHES_KEY, DEFAULT_WATCHES),
    saved: loadStorage(SAVED_KEY, []),
    lastWatchHits: [],
    storageBackend: null,
    auth: {
      authenticated: false,
      user: null,
      balance: [],
      product_code: "bidradar",
      plans_url: "https://platform.singseq.com/account?product=bidradar&view=plans",
    },
  };
  let activeSearchController = null;
  let searchSeq = 0;

  function safeHttpUrl(raw) {
    if (!raw || typeof raw !== "string") return null;
    const trimmed = raw.trim();
    if (!trimmed) return null;
    try {
      const parsed = new URL(trimmed, window.location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return parsed.href;
      }
    } catch {
      return null;
    }
    return null;
  }

  function loadStorage(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      if (!raw) return structuredClone(fallback);
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : structuredClone(fallback);
    } catch {
      return structuredClone(fallback);
    }
  }

  function saveStorage(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      showToast("本地存储空间不足，请先导出备份并清理部分旧收藏");
    }
  }

  function showToast(message) {
    const el = document.getElementById("toast");
    if (!el) return;
    const text = String(message || "");
    el.textContent = text;
    el.hidden = false;
    const dwellMs = Math.max(4200, Math.min(9000, text.length * 160 + 2200));
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => {
      el.hidden = true;
    }, dwellMs);
  }

  function formatAmount(amount, currency) {
    if (amount === null || amount === undefined || amount === 0) return "未公布";
    const num = Number(amount);
    if (Number.isNaN(num)) return String(amount);
    if (currency === "CNY" && num >= 10000) {
      return `${(num / 10000).toFixed(num % 10000 === 0 ? 0 : 1)} 万元`;
    }
    return `${num.toLocaleString("zh-CN")} ${currency || "CNY"}`;
  }

  function originBadgeHtml(origin) {
    if (origin === "live") return '<span class="pill pill-live">实时</span>';
    if (origin === "cached") return '<span class="pill pill-cached">缓存</span>';
    return '<span class="pill pill-muted">公开快照</span>';
  }

  function isSaved(id) {
    return state.saved.some((item) => item.id === id);
  }

  function matchingWatches(item) {
    const title = String(item.title || "");
    const haystack = `${title} ${item.region || ""} ${item.buyer || ""} ${item.summary || ""} ${item.category || ""}`.toLowerCase();
    return state.watches.filter((w) => {
      if (!w.enabled) return false;
      const exclude = w.exclude || [];
      const titleLower = title.toLowerCase();
      if (exclude.some((ex) => ex && titleLower.includes(String(ex).toLowerCase()))) return false;
      if (w.sources && w.sources.length && !w.sources.includes(item.source)) return false;
      if (w.regions && w.regions.length) {
        const regText = `${item.region || ""} ${item.buyer || ""} ${title}`.toLowerCase();
        if (!w.regions.some((r) => r && regText.includes(String(r).toLowerCase()))) return false;
      }
      if (w.min_amount && Number(item.amount || 0) < Number(w.min_amount)) return false;
      const kws = w.keywords || [];
      return kws.some((k) => k && haystack.includes(String(k).toLowerCase()));
    });
  }

  function updateCounts() {
    document.getElementById("watch-count-badge").textContent = String(state.watches.length);
    document.getElementById("saved-count-badge").textContent = String(state.saved.length);
    document.getElementById("kpi-local").textContent = `${state.saved.length} / ${state.watches.length}`;
  }

  // ---- Tabs ----
  function initTabs() {
    const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
    const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'));

    function activate(tab) {
      tabs.forEach((t) => {
        const active = t === tab;
        t.setAttribute("aria-selected", active ? "true" : "false");
        t.setAttribute("tabindex", active ? "0" : "-1");
      });
      panels.forEach((p) => {
        p.hidden = p.getAttribute("aria-labelledby") !== tab.id;
      });
    }

    const initial = tabs.find((t) => t.getAttribute("aria-selected") === "true") || tabs[0];
    if (initial) activate(initial);

    tabs.forEach((tab, idx) => {
      tab.addEventListener("click", () => activate(tab));
      tab.addEventListener("keydown", (e) => {
        if (e.key === "ArrowRight") {
          e.preventDefault();
          const next = tabs[(idx + 1) % tabs.length];
          activate(next);
          next.focus();
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          const prev = tabs[(idx - 1 + tabs.length) % tabs.length];
          activate(prev);
          prev.focus();
        } else if (e.key === "Home") {
          e.preventDefault();
          activate(tabs[0]);
          tabs[0].focus();
        } else if (e.key === "End") {
          e.preventDefault();
          const last = tabs[tabs.length - 1];
          activate(last);
          last.focus();
        }
      });
    });
  }

  // ---- Dialogs & Drawer ----
  function initDialogs() {
    const dialogs = Array.from(document.querySelectorAll("dialog"));
    dialogs.forEach((dialog) => {
      dialog.addEventListener("close", () => {
        dialog.returnValue = "";
      });
    });

    if (!("closedBy" in HTMLDialogElement.prototype)) {
      const outside = (e, dialog) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      dialogs.forEach((dialog) => {
        let pressedOutside = false;
        dialog.addEventListener("pointerdown", (e) => {
          pressedOutside = outside(e, dialog);
        });
        dialog.addEventListener("pointerup", (e) => {
          if (pressedOutside && outside(e, dialog)) dialog.close();
        });
      });
    }
  }

  // ---- SingSeq Platform Unified Account (Cookie BFF, zero tokens in localStorage) ----
  function currentReturnTo() {
    return `${window.location.pathname || "/"}${window.location.search || ""}`;
  }

  function isDurableWatchStorage() {
    return Boolean(
      state.storageBackend &&
      state.storageBackend !== "sqlite_tmp" &&
      state.storageBackend !== "sqlite_memory"
    );
  }

  function updateWatchStorageNote() {
    const note = document.getElementById("watch-storage-note");
    if (!note) return;
    if (state.storageBackend === "sqlite_tmp" || state.storageBackend === "sqlite_memory") {
      note.textContent = "当前为无状态云端演示环境，监控规则保存在本机浏览器（登录奇点序列账号可同步身份与额度）；可通过「备份规则与收藏」导出 JSON 备份。";
    } else if (isDurableWatchStorage() && state.auth?.authenticated) {
      note.textContent = "已登录奇点序列统一账号 · 监控规则已启用服务端持久化同步，并保留当前浏览器本地缓存。";
    } else if (isDurableWatchStorage()) {
      note.textContent = "当前规则保存在本机浏览器本地；登录奇点序列统一账号后可启用服务端持久化同步，也可随时导出 JSON 备份。";
    } else {
      note.textContent = "监控规则保存在本机浏览器，支持随时导出 JSON 备份。";
    }
  }

  async function loadHealth() {
    try {
      const res = await fetch("/api/health", { credentials: "same-origin" });
      if (!res.ok) return;
      const data = await res.json();
      const backend = data?.storage?.backend;
      if (backend) {
        state.storageBackend = String(backend);
        updateWatchStorageNote();
      }
    } catch {
      // Keep current storageBackend state
    }
  }

  async function hydrateCloudWatches() {
    if (!state.auth?.authenticated || !isDurableWatchStorage()) return;
    try {
      const res = await fetch("/api/watches", { credentials: "same-origin" });
      if (!res.ok) return;
      const data = await res.json();
      if (data?.storage && (data.storage === "sqlite_tmp" || data.storage === "sqlite_memory" || data.storage === "browser_local")) {
        return;
      }
      const cloudWatches = Array.isArray(data.watches) ? data.watches : [];
      if (!cloudWatches.length) return;
      const byName = new Map();
      cloudWatches.forEach((cw) => {
        if (!cw || typeof cw.name !== "string" || !cw.name.trim()) return;
        const name = cw.name.trim();
        byName.set(name, {
          name,
          keywords: Array.isArray(cw.keywords) ? cw.keywords.map(String) : [],
          regions: Array.isArray(cw.regions) ? cw.regions.map(String) : [],
          sources: Array.isArray(cw.sources) ? cw.sources.map(String) : [],
          exclude: Array.isArray(cw.exclude) ? cw.exclude.map(String) : [],
          min_amount: Math.max(0, Number(cw.min_amount) || 0),
          enabled: cw.enabled !== false,
        });
      });
      state.watches.forEach((lw) => {
        if (byName.size >= MAX_WATCHES) return;
        const name = typeof lw?.name === "string" ? lw.name.trim() : "";
        if (!name || byName.has(name)) return;
        byName.set(name, lw);
      });
      state.watches = Array.from(byName.values()).slice(0, MAX_WATCHES);
      saveStorage(WATCHES_KEY, state.watches);
      updateCounts();
      renderWatches();
      renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
    } catch {
      // Keep local watches on network error
    }
  }

  function renderAuthSlot() {
    const slot = document.getElementById("auth-slot");
    if (!slot) return;
    slot.innerHTML = "";
    const auth = state.auth || {};
    if (auth.authenticated && auth.user) {
      const displayName = auth.user.display_name || auth.user.user_id || "奇点序列用户";
      const chip = document.createElement("span");
      chip.className = "auth-user-chip";
      chip.title = auth.user.email || displayName;
      const nameEl = document.createElement("span");
      nameEl.className = "auth-user-name";
      nameEl.textContent = displayName;
      chip.appendChild(nameEl);

      const plansLink = document.createElement("a");
      plansLink.className = "btn btn-topbar";
      plansLink.href = safeHttpUrl(auth.plans_url) || "https://platform.singseq.com/account?product=bidradar&view=plans";
      plansLink.target = "_blank";
      plansLink.rel = "noopener noreferrer";
      plansLink.textContent = "账户与方案";

      const logoutBtn = document.createElement("button");
      logoutBtn.type = "button";
      logoutBtn.className = "btn btn-topbar";
      logoutBtn.id = "auth-logout-btn";
      logoutBtn.textContent = "退出登录";
      logoutBtn.addEventListener("click", async () => {
        logoutBtn.disabled = true;
        try {
          const res = await fetch("/api/auth/session", {
            method: "DELETE",
            credentials: "same-origin",
          });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const data = await res.json().catch(() => null);
          state.auth = data || {
            authenticated: false,
            user: null,
            balance: [],
            product_code: "bidradar",
            plans_url: "https://platform.singseq.com/account?product=bidradar&view=plans",
          };
          renderAuthSlot();
          showToast("已退出奇点序列统一账号");
        } catch {
          logoutBtn.disabled = false;
          showToast("退出登录请求失败，请稍后重试");
        }
      });

      slot.append(chip, plansLink, logoutBtn);
    } else {
      const loginLink = document.createElement("a");
      loginLink.className = "btn btn-topbar btn-auth-login";
      loginLink.id = "auth-login-btn";
      loginLink.href = `/api/auth/login?return_to=${encodeURIComponent(currentReturnTo())}`;
      loginLink.textContent = "奇点序列统一账号";
      slot.appendChild(loginLink);
    }
    updateWatchStorageNote();
  }

  async function loadAuthSession() {
    const params = new URLSearchParams(window.location.search);
    const authError = params.get("auth_error");
    if (authError) {
      const code = authError.trim().toLowerCase();
      const message = Object.prototype.hasOwnProperty.call(AUTH_ERROR_MESSAGES, code)
        ? AUTH_ERROR_MESSAGES[code]
        : AUTH_ERROR_FALLBACK;
      showToast(message);
      params.delete("auth_error");
      const nextSearch = params.toString();
      const nextUrl = `${window.location.pathname}${nextSearch ? `?${nextSearch}` : ""}${window.location.hash || ""}`;
      window.history.replaceState({}, "", nextUrl);
    }
    try {
      const res = await fetch("/api/auth/session", { credentials: "same-origin" });
      if (res.ok) {
        const data = await res.json();
        state.auth = data;
        if (data?.storage?.backend && !state.storageBackend) {
          state.storageBackend = String(data.storage.backend);
        }
      }
    } catch {
      // Keep default unauthenticated state
    }
    renderAuthSlot();
  }

  // ---- Load Sources ----
  async function loadSources() {
    const srcRes = await fetch("/api/sources").then((r) => r.json());
    const allSources = srcRes.sources || [];
    // Hide unconfigured optional connectors from default UI pills
    state.sources = allSources.filter((s) => !s.optional || s.key_configured);
    state.selectedSources = new Set(
      state.sources.filter((s) => s.enabled !== false).map((s) => s.id)
    );
    if (!state.selectedSources.size && state.sources.length) {
      state.selectedSources = new Set(state.sources.map((s) => s.id));
    }
    renderSourcePills();
  }

  function updateFilterSummary() {
    const hint = document.getElementById("filter-summary-hint");
    if (!hint) return;
    const daysEl = document.getElementById("days-select");
    const daysText = daysEl?.selectedOptions?.[0]?.textContent || "最近 30 天";
    const region = document.getElementById("region-input")?.value.trim();
    const minAmt = Number(document.getElementById("min-amount-select")?.value || 0);
    const since = document.getElementById("since-input")?.value.trim();
    const until = document.getElementById("until-input")?.value.trim();
    const parts = [daysText, `已选 ${state.selectedSources.size} 个公开信源`];
    if (region) parts.push(`地区: ${region}`);
    if (minAmt > 0) parts.push(`预算 ≥ ${Math.round(minAmt / 10000)} 万`);
    if (since && until) parts.push(`日期: ${since} ~ ${until}`);
    else if (since) parts.push(`起始: ${since}`);
    else if (until) parts.push(`截止: ${until}`);
    hint.textContent = parts.join(" · ");
  }

  function renderSourcePills() {
    const box = document.getElementById("source-pills");
    box.innerHTML = "";
    state.sources.forEach((src) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "source-pill";
      const active = state.selectedSources.has(src.id);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.title = src.description || src.label;

      const tag = document.createElement("span");
      tag.className = "region-tag";
      tag.textContent = src.region === "Global" ? "Global" : "CN";

      const txt = document.createElement("span");
      txt.textContent = `${src.id} · ${src.label}`;

      btn.append(tag, txt);
      btn.addEventListener("click", () => {
        if (state.selectedSources.has(src.id)) {
          if (state.selectedSources.size > 1) state.selectedSources.delete(src.id);
        } else {
          state.selectedSources.add(src.id);
        }
        renderSourcePills();
        updateFilterSummary();
      });
      box.appendChild(btn);
    });
    updateFilterSummary();
  }

  // ---- Search ----
  function currentQueryParams() {
    return {
      keyword: document.getElementById("kw-input").value.trim(),
      days: Number(document.getElementById("days-select").value || 30),
      region: document.getElementById("region-input").value.trim(),
      min_amount: Number(document.getElementById("min-amount-select").value || 0),
      since: document.getElementById("since-input").value,
      until: document.getElementById("until-input").value,
      mode: document.getElementById("mode-select").value,
      sources: Array.from(state.selectedSources).join(","),
    };
  }

  async function runSearch() {
    if (activeSearchController) {
      activeSearchController.abort();
    }
    const controller = new AbortController();
    activeSearchController = controller;
    const seq = ++searchSeq;

    const btn = document.getElementById("search-btn");
    const refreshBtn = document.getElementById("refresh-btn");
    btn.disabled = true;
    refreshBtn.disabled = true;
    btn.textContent = "检索中…";
    try {
      const q = currentQueryParams();
      const params = new URLSearchParams();
      Object.entries(q).forEach(([k, v]) => {
        if (v !== "" && v !== 0 && v !== null && v !== undefined) {
          params.set(k, String(v));
        }
      });
      const res = await fetch(`/api/search?${params.toString()}`, {
        signal: controller.signal,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (seq !== searchSeq) return;
      state.tenders = data.tenders || [];
      try {
        if (!q.keyword && !q.region && !q.min_amount) {
          localStorage.setItem(LAST_SEARCH_KEY, JSON.stringify(data));
        }
      } catch {
        // ignore storage quota errors
      }
      renderSearchResult(data);
    } catch (err) {
      if (err?.name === "AbortError" || seq !== searchSeq) return;
      showToast(`检索请求失败: ${err.message}`);
    } finally {
      if (seq === searchSeq) {
        if (activeSearchController === controller) {
          activeSearchController = null;
        }
        btn.disabled = false;
        refreshBtn.disabled = false;
        btn.textContent = "雷达搜索";
      }
    }
  }

  function renderSearchResult(data) {
    const summary = data.summary || {};
    state.lastSearchSummary = summary;
    const statuses = data.sources_status || [];
    const onlineCount = summary.online_sources_count ?? statuses.filter((s) => s.online).length;
    const totalSources = summary.total_sources_count ?? statuses.length;
    const recent7d = summary.recent_7d_count ?? 0;

    document.getElementById("kpi-total").textContent = String(data.total ?? 0);
    document.getElementById("kpi-online-sources").textContent = `${onlineCount} / ${totalSources}`;
    document.getElementById("kpi-recent-7d").textContent = String(recent7d);
    document.getElementById("elapsed-badge").textContent = `${data.elapsed_ms ?? 0} ms`;

    const syncLabel = document.querySelector("#live-sync-badge span:last-child");
    if (syncLabel) {
      syncLabel.textContent = `${onlineCount} 个公开信源在线`;
    }

    const banner = document.getElementById("status-banner");
    const info = summary.banner || {};
    banner.className = `status-banner status-${info.level === "live" ? "live" : "info"}`;
    document.getElementById("status-title").textContent = info.title || "实时多源检索完成";
    const detailEl = document.getElementById("status-detail");
    const detailText = info.detail || "";
    detailEl.textContent = detailText;
    detailEl.hidden = !detailText;

    const healthBox = document.getElementById("source-health-list");
    healthBox.innerHTML = "";
    statuses.forEach((s) => {
      const chip = document.createElement("span");
      const isOnline = Boolean(s.online);
      chip.className = isOnline ? "health-chip" : "health-chip health-chip-muted";

      const dot = document.createElement("span");
      dot.className = `dot ${isOnline ? "dot-online" : "dot-offline"}`;
      dot.setAttribute("aria-hidden", "true");

      const count = (s.live_count || 0) + (s.fallback_count || 0);
      const text = document.createElement("span");
      const statusLabel = s.display_status || (isOnline ? "在线" : "暂不可达");
      text.textContent = count > 0 ? `${s.id} · ${statusLabel} (${count})` : `${s.id} · ${statusLabel}`;

      chip.title = s.message || "";
      chip.append(dot, text);
      healthBox.appendChild(chip);
    });

    renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
  }

  function renderTenderRows(tbody, items, isSavedView) {
    tbody.innerHTML = "";
    if (!items.length) {
      const tr = document.createElement("tr");
      let emptyMsg = "当前筛选条件下未找到匹配标讯，请尝试调整关键词、地区或时间窗口。";
      if (isSavedView) {
        emptyMsg = "暂无已收藏标讯，可在检索结果中点击「收藏」。";
      } else {
        const minAmt = Number(document.getElementById("min-amount-select")?.value || 0);
        const excludedUnannounced = Number(state.lastSearchSummary?.min_amount_excluded_unannounced || 0);
        if (minAmt > 0) {
          emptyMsg = excludedUnannounced > 0
            ? `已因最低预算筛选排除了 ${excludedUnannounced} 条预算「未公布」的标讯；公开招标列表常不披露预算，建议将「最低预算」调回「不限金额」后重试。`
            : "当前最低预算筛选会排除预算「未公布」的标讯，建议调低预算门槛或改选「不限金额」后重试。";
        }
      }
      tr.innerHTML = `<td colspan="6" class="empty-cell">${escapeHtml(emptyMsg)}</td>`;
      tbody.appendChild(tr);
      return;
    }

    items.forEach((item) => {
      const tr = document.createElement("tr");

      const tdDate = document.createElement("td");
      tdDate.className = "date-cell";
      tdDate.textContent = item.publish_date || "-";

      const tdSource = document.createElement("td");
      tdSource.innerHTML = `
        <div><strong>${escapeHtml(item.source || "")}</strong> ${isSavedView ? "" : originBadgeHtml(item.origin)}</div>
        <div class="tender-sub">${escapeHtml(item.category || "")}</div>
      `;

      const tdTitle = document.createElement("td");
      const titleBtn = document.createElement("button");
      titleBtn.type = "button";
      titleBtn.className = "tender-title-btn";
      titleBtn.textContent = item.title || "(无标题)";
      titleBtn.addEventListener("click", () => openDetail(item));
      tdTitle.appendChild(titleBtn);

      const subText = [item.buyer, item.summary].filter(Boolean).join(" · ").slice(0, 120);
      if (subText) {
        const sub = document.createElement("div");
        sub.className = "tender-sub";
        sub.textContent = subText;
        tdTitle.appendChild(sub);
      }

      const matched = matchingWatches(item);
      if (matched.length) {
        const tags = document.createElement("div");
        tags.className = "row-watch-tags";
        matched.slice(0, 2).forEach((w) => {
          const pill = document.createElement("span");
          pill.className = "pill pill-watch";
          pill.textContent = `命中: ${w.name}`;
          tags.appendChild(pill);
        });
        tdTitle.appendChild(tags);
      }

      const tdRegion = document.createElement("td");
      tdRegion.textContent = item.region || "-";

      const tdAmount = document.createElement("td");
      tdAmount.className = "amount-cell";
      tdAmount.textContent = formatAmount(item.amount, item.currency);

      const tdActions = document.createElement("td");
      tdActions.className = "actions-cell";
      const actionsGroup = document.createElement("div");
      actionsGroup.className = "actions-group";

      const detailBtn = document.createElement("button");
      detailBtn.type = "button";
      detailBtn.className = "btn btn-sm btn-outline";
      detailBtn.textContent = "详情";
      detailBtn.addEventListener("click", () => openDetail(item));

      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn btn-sm btn-outline";
      if (isSavedView) {
        const statusSelect = document.createElement("select");
        statusSelect.className = "saved-status-select";
        statusSelect.setAttribute("aria-label", "跟进状态");
        ["待评估", "已跟进", "已投标", "已放弃"].forEach((st) => {
          const opt = document.createElement("option");
          opt.value = st;
          opt.textContent = st;
          if ((item.follow_status || "待评估") === st) opt.selected = true;
          statusSelect.appendChild(opt);
        });
        statusSelect.addEventListener("change", () => {
          item.follow_status = statusSelect.value;
          saveStorage(SAVED_KEY, state.saved);
          showToast(`已将标讯状态更新为「${statusSelect.value}」`);
        });
        actionsGroup.appendChild(statusSelect);

        saveBtn.textContent = "移除";
        saveBtn.addEventListener("click", () => {
          state.saved = state.saved.filter((s) => s.id !== item.id);
          saveStorage(SAVED_KEY, state.saved);
          updateCounts();
          renderSavedTable();
          renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
        });
      } else {
        saveBtn.textContent = isSaved(item.id) ? "已收藏" : "收藏";
        saveBtn.addEventListener("click", () => toggleSave(item));
      }

      actionsGroup.append(detailBtn, saveBtn);
      tdActions.appendChild(actionsGroup);
      tr.append(tdDate, tdSource, tdTitle, tdRegion, tdAmount, tdActions);
      tbody.appendChild(tr);
    });
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toggleSave(item) {
    if (isSaved(item.id)) {
      state.saved = state.saved.filter((s) => s.id !== item.id);
      showToast("已取消收藏");
    } else {
      state.saved = [item, ...state.saved];
      showToast("已收藏到浏览器本地");
    }
    saveStorage(SAVED_KEY, state.saved);
    updateCounts();
    renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
    renderSavedTable();
    if (state.currentDetail && state.currentDetail.id === item.id) {
      document.getElementById("detail-save-btn").textContent = isSaved(item.id) ? "取消收藏" : "收藏标讯";
    }
  }

  // ---- Detail Drawer ----
  async function openDetail(item) {
    state.currentDetail = item;
    const dialog = document.getElementById("detail-dialog");
    const shouldEnrich = Boolean(!item.content && safeHttpUrl(item.url));
    renderDetailDrawer(item, { loading: shouldEnrich });
    dialog.showModal();

    if (shouldEnrich) {
      try {
        const res = await fetch("/api/detail", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: item.id, tender: item, enrich: true }),
        });
        if (res.ok) {
          const data = await res.json();
          if (data.tender && state.currentDetail?.id === item.id) {
            state.currentDetail = data.tender;
            renderDetailDrawer(data.tender, { loading: false });
            return;
          }
        }
      } catch {
        // Keep current item details
      }
      if (state.currentDetail?.id === item.id) {
        renderDetailDrawer(state.currentDetail, { loading: false });
      }
    }
  }

  function renderDetailDrawer(item, options = {}) {
    const isLoading = Boolean(options.loading);
    const loadingEl = document.getElementById("detail-loading");
    if (loadingEl) {
      loadingEl.hidden = !isLoading;
    }
    document.getElementById("detail-dialog-title").textContent = item.title || "标讯详情";
    const idLabel = item.external_id || item.id || "";
    document.getElementById("detail-badges").innerHTML = `
      <span class="pill pill-muted">${escapeHtml(item.source_label || item.source || "")}</span>
      ${originBadgeHtml(item.origin)}
      <span class="pill pill-muted pill-id" title="${escapeHtml(idLabel)}">${escapeHtml(idLabel)}</span>
    `;

    const metaRows = [
      ["发布日期", item.publish_date || "-"],
      ["截止时间", item.deadline || "详见原公告"],
      ["地区 / 国家", item.region || "-"],
      ["预算金额", formatAmount(item.amount, item.currency)],
      ["采购人 / 招标人", item.buyer || "详见正文"],
      ["代理机构", item.agency || "-"],
      ["业务分类", item.category || "-"],
    ];
    const metaEl = document.getElementById("detail-meta");
    metaEl.innerHTML = metaRows
      .map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`)
      .join("");

    const matchedWrap = document.getElementById("detail-watch-matches-wrap");
    const matchedBox = document.getElementById("detail-watch-matches");
    const matched = matchingWatches(item);
    if (matched.length) {
      matchedWrap.hidden = false;
      matchedBox.innerHTML = matched
        .map((w) => `<span class="pill pill-watch">${escapeHtml(w.name)}</span>`)
        .join("");
    } else {
      matchedWrap.hidden = true;
      matchedBox.innerHTML = "";
    }

    document.getElementById("detail-content").textContent =
      item.content || item.summary || "该上游公告列表暂未附带正文，可点击下方「前往原公告平台」查看原文。";

    const attWrap = document.getElementById("detail-attachments-wrap");
    const attList = document.getElementById("detail-attachments");
    const atts = Array.isArray(item.attachments) ? item.attachments : [];
    attList.innerHTML = "";
    if (atts.length) {
      attWrap.hidden = false;
      atts.forEach((a) => {
        const li = document.createElement("li");
        const label = String(a?.name || a?.url || "附件");
        const safeAttUrl = safeHttpUrl(a?.url);
        if (safeAttUrl) {
          const anchor = document.createElement("a");
          anchor.href = safeAttUrl;
          anchor.target = "_blank";
          anchor.rel = "noopener noreferrer";
          anchor.textContent = label;
          li.appendChild(anchor);
        } else {
          li.textContent = label;
        }
        attList.appendChild(li);
      });
    } else {
      attWrap.hidden = true;
    }

    const link = document.getElementById("detail-external-link");
    const safeItemUrl = safeHttpUrl(item.url);
    if (safeItemUrl) {
      link.href = safeItemUrl;
      link.hidden = false;
    } else {
      link.removeAttribute("href");
      link.hidden = true;
    }

    document.getElementById("detail-save-btn").textContent = isSaved(item.id) ? "取消收藏" : "收藏标讯";
  }

  // ---- Stateless Export ----
  async function exportRows(fmt, rows) {
    if (!rows || !rows.length) {
      showToast("当前没有可导出的标讯行");
      return;
    }
    try {
      const res = await fetch("/api/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ format: fmt, rows }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      const ext = fmt === "excel" ? "xlsx" : fmt;
      a.href = url;
      a.download = `bidradar_export.${ext}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1500);
      showToast(`已导出 ${rows.length} 条记录（${ext.toUpperCase()}）`);
    } catch (err) {
      showToast(`导出失败: ${err.message}`);
    }
  }

  // ---- Watch Rules ----
  function renderWatches() {
    const container = document.getElementById("watches-list");
    container.innerHTML = "";
    if (!state.watches.length) {
      container.innerHTML = '<p class="muted-text">暂无监控规则，点击右上角「+ 新建监控规则」添加。</p>';
      return;
    }

    state.watches.forEach((w, idx) => {
      const card = document.createElement("article");
      card.className = "watch-card";
      card.innerHTML = `
        <div class="watch-card-head">
          <h3>${escapeHtml(w.name)}</h3>
          <span class="pill ${w.enabled ? "pill-live" : "pill-muted"}">${w.enabled ? "启用" : "已暂停"}</span>
        </div>
        <div class="watch-meta">
          <div>关键词：${escapeHtml((w.keywords || []).join("、") || "-")}</div>
          <div>地区：${escapeHtml((w.regions || []).join("、") || "不限")} · 信源：${escapeHtml((w.sources || []).join(", ") || "全部启用信源")}</div>
          <div>最低预算：${w.min_amount ? Number(w.min_amount).toLocaleString("zh-CN") : "不限"}</div>
        </div>
      `;
      const actions = document.createElement("div");
      actions.className = "watch-card-actions";

      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "btn btn-sm btn-outline";
      toggleBtn.textContent = w.enabled ? "暂停" : "启用";
      toggleBtn.addEventListener("click", async () => {
        state.watches[idx].enabled = !state.watches[idx].enabled;
        const updated = state.watches[idx];
        saveStorage(WATCHES_KEY, state.watches);
        renderWatches();
        renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
        const verb = updated.enabled ? "启用" : "暂停";
        if (state.auth?.authenticated && isDurableWatchStorage()) {
          try {
            let res = await fetch(`/api/watches/${encodeURIComponent(updated.name)}`, {
              method: "PATCH",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ enabled: updated.enabled }),
            });
            if (res.status === 404) {
              res = await fetch("/api/watches", {
                method: "POST",
                credentials: "same-origin",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(updated),
              });
            }
            if (!res.ok) {
              throw new Error(`HTTP ${res.status}`);
            }
            showToast(`已${verb}规则并同步服务端：${updated.name}`);
          } catch (err) {
            showToast(`已在本机${verb}规则，但服务端同步失败：${err.message || "网络异常"}`);
          }
        } else {
          showToast(`已在本机浏览器${verb}规则：${updated.name}`);
        }
      });

      const runOneBtn = document.createElement("button");
      runOneBtn.type = "button";
      runOneBtn.className = "btn btn-sm btn-outline";
      runOneBtn.textContent = "立即测试";
      runOneBtn.addEventListener("click", () => runWatches([w]));

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-sm btn-danger-outline";
      delBtn.textContent = "删除";
      delBtn.addEventListener("click", async () => {
        const removed = state.watches.splice(idx, 1)[0];
        saveStorage(WATCHES_KEY, state.watches);
        updateCounts();
        renderWatches();
        renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
        if (removed?.name && state.auth?.authenticated && isDurableWatchStorage()) {
          try {
            const res = await fetch(`/api/watches/${encodeURIComponent(removed.name)}`, {
              method: "DELETE",
              credentials: "same-origin",
            });
            if (!res.ok) {
              throw new Error(`HTTP ${res.status}`);
            }
            showToast(`已删除监控规则并同步服务端：${removed.name}`);
          } catch (err) {
            showToast(`已从本机删除规则，但服务端同步失败：${err.message || "网络异常"}`);
          }
        } else if (removed?.name) {
          showToast(`已从本机浏览器删除监控规则：${removed.name}`);
        }
      });

      actions.append(toggleBtn, runOneBtn, delBtn);
      card.appendChild(actions);
      container.appendChild(card);
    });
  }

  async function runWatches(subset) {
    const targetWatches = (
      subset ? subset.filter((w) => w.enabled) : state.watches.filter((w) => w.enabled)
    ).slice(0, MAX_WATCHES);
    const btn = document.getElementById("run-watches-btn");
    btn.disabled = true;
    btn.textContent = "扫描中…";
    try {
      const res = await fetch("/api/watches/run", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          watches: targetWatches,
          mode: document.getElementById("mode-select").value,
          days: 30,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const runs = data.runs || [];
      const box = document.getElementById("watch-results-box");
      const content = document.getElementById("watch-results-content");
      box.hidden = false;
      content.innerHTML = "";
      state.lastWatchHits = [];

      if (!runs.length) {
        content.innerHTML = '<p class="muted-text">没有已启用的监控规则。</p>';
        return;
      }

      const seenHitIds = new Set();
      let totalMatched = 0;
      let hasPreviewCap = false;

      runs.forEach((run) => {
        const matchedCount = Number(run.matched || 0);
        const previewTenders = run.tenders || [];
        totalMatched += matchedCount;
        if (matchedCount > previewTenders.length) {
          hasPreviewCap = true;
        }
        const capNote = matchedCount > previewTenders.length
          ? ` <span class="muted-text">（预览前 ${previewTenders.length} 条）</span>`
          : "";
        const group = document.createElement("div");
        group.className = "watch-hit-group";
        group.innerHTML = `<strong>${escapeHtml(run.watch)}</strong> · 命中 <span class="pill pill-live">${matchedCount} 条</span>${capNote}`;
        const ul = document.createElement("ul");
        ul.className = "watch-hit-list";
        previewTenders.forEach((t) => {
          const hitKey = String(t.id || `${t.source || ""}:${t.title || ""}`);
          if (!seenHitIds.has(hitKey)) {
            seenHitIds.add(hitKey);
            state.lastWatchHits.push(t);
          }
          const li = document.createElement("li");
          const linkBtn = document.createElement("button");
          linkBtn.type = "button";
          linkBtn.className = "tender-title-btn";
          linkBtn.textContent = `[${t.publish_date || "-"} · ${t.source}] ${t.title}`;
          linkBtn.addEventListener("click", () => openDetail(t));
          li.appendChild(linkBtn);
          ul.appendChild(li);
        });
        if (!previewTenders.length) {
          const empty = document.createElement("p");
          empty.className = "muted-text";
          empty.textContent = "该规则在当前时间窗口内暂无命中。";
          group.appendChild(empty);
        } else {
          group.appendChild(ul);
        }
        content.appendChild(group);
      });
      if (hasPreviewCap) {
        showToast(`监控扫描完成，规则累计命中 ${totalMatched} 条（去重预览 ${state.lastWatchHits.length} 条，每条规则最多预览 25 条）`);
      } else if (totalMatched !== state.lastWatchHits.length) {
        showToast(`监控扫描完成，规则累计命中 ${totalMatched} 条（去重后 ${state.lastWatchHits.length} 条标讯）`);
      } else {
        showToast(`监控扫描完成，共命中 ${totalMatched} 条标讯`);
      }
    } catch (err) {
      showToast(`扫描失败: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "立即扫描命中";
    }
  }

  function renderSavedTable() {
    renderTenderRows(document.getElementById("saved-tbody"), state.saved, true);
  }

  // ---- Wire Events ----
  function initEvents() {
    document.getElementById("search-form").addEventListener("submit", (e) => {
      e.preventDefault();
      runSearch();
    });

    document.getElementById("refresh-btn").addEventListener("click", () => {
      runSearch();
    });

    document.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        document.getElementById("kw-input").value = chip.dataset.kw || "";
        runSearch();
      });
    });

    document.getElementById("src-all-btn").addEventListener("click", () => {
      state.selectedSources = new Set(state.sources.map((s) => s.id));
      renderSourcePills();
    });
    document.getElementById("src-cn-btn").addEventListener("click", () => {
      state.selectedSources = new Set(state.sources.filter((s) => s.region !== "Global").map((s) => s.id));
      renderSourcePills();
    });
    document.getElementById("src-global-btn").addEventListener("click", () => {
      state.selectedSources = new Set(state.sources.filter((s) => s.region === "Global").map((s) => s.id));
      renderSourcePills();
    });
    ["days-select", "region-input", "min-amount-select", "since-input", "until-input"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", updateFilterSummary);
      document.getElementById(id)?.addEventListener("input", updateFilterSummary);
    });

    document.querySelectorAll(".export-btn").forEach((btn) => {
      btn.addEventListener("click", () => exportRows(btn.dataset.fmt, state.tenders));
    });

    document.querySelectorAll(".saved-export-btn").forEach((btn) => {
      btn.addEventListener("click", () => exportRows(btn.dataset.fmt, state.saved));
    });

    document.getElementById("clear-saved-btn").addEventListener("click", () => {
      if (!state.saved.length) {
        showToast("当前没有已收藏标讯");
        return;
      }
      if (!window.confirm(`确定清空全部 ${state.saved.length} 条已收藏标讯吗？建议先导出备份。`)) return;
      state.saved = [];
      saveStorage(SAVED_KEY, state.saved);
      updateCounts();
      renderSavedTable();
      renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
      showToast("已清空收藏列表");
    });

    document.getElementById("backup-workspace-btn")?.addEventListener("click", () => {
      const payload = {
        schema: "bidradar-workspace-v1",
        exported_at: new Date().toISOString(),
        watches: state.watches,
        saved: state.saved,
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `bidradar_workspace_${new Date().toISOString().slice(0, 10)}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      showToast(`已导出 ${state.watches.length} 条规则与 ${state.saved.length} 条收藏备份`);
    });

    const restoreInput = document.getElementById("restore-workspace-input");
    document.getElementById("restore-workspace-btn")?.addEventListener("click", () => restoreInput?.click());
    restoreInput?.addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      e.target.value = "";
      if (!file) return;
      if (file.size > 5 * 1024 * 1024) {
        showToast("备份文件过大（上限 5 MB），请检查文件是否正确");
        return;
      }
      try {
        const parsed = JSON.parse(await file.text());
        if (!parsed || typeof parsed !== "object") throw new Error("无效 JSON 对象");
        const cleanList = (arr) => {
          if (!Array.isArray(arr)) return [];
          const seen = new Set();
          const out = [];
          for (const item of arr) {
            const cleaned = String(item ?? "").trim();
            if (cleaned && !seen.has(cleaned)) {
              seen.add(cleaned);
              out.push(cleaned);
            }
          }
          return out;
        };
        let addedWatches = 0;
        let skippedInvalidWatches = 0;
        let skippedCappedWatches = 0;
        let addedSaved = 0;
        const importedWatches = [];
        if (Array.isArray(parsed.watches)) {
          const existingNames = new Set(
            state.watches.map((x) => String(x?.name || "").trim()).filter(Boolean)
          );
          for (const w of parsed.watches) {
            if (!w || typeof w !== "object") {
              skippedInvalidWatches += 1;
              continue;
            }
            const trimmedName = typeof w.name === "string" ? String(w.name || "").trim() : "";
            if (!trimmedName || trimmedName.length > 120 || trimmedName.includes("/")) {
              skippedInvalidWatches += 1;
              continue;
            }
            const keywords = cleanList(w.keywords);
            if (!keywords.length) {
              skippedInvalidWatches += 1;
              continue;
            }
            if (existingNames.has(trimmedName)) {
              continue;
            }
            if (state.watches.length >= MAX_WATCHES) {
              skippedCappedWatches += 1;
              continue;
            }
            existingNames.add(trimmedName);
            const importedRule = {
              name: trimmedName,
              keywords,
              regions: cleanList(w.regions),
              sources: cleanList(w.sources),
              exclude: cleanList(w.exclude),
              min_amount: Math.max(0, Number(w.min_amount) || 0),
              enabled: w.enabled !== false,
            };
            state.watches.push(importedRule);
            importedWatches.push(importedRule);
            addedWatches += 1;
          }
          saveStorage(WATCHES_KEY, state.watches);
        }
        if (Array.isArray(parsed.saved)) {
          for (const s of parsed.saved) {
            if (!s || !s.id || !s.title) continue;
            if (!state.saved.some((x) => x.id === s.id)) {
              const sanitized = {
                ...s,
                url: safeHttpUrl(s.url) || "",
                attachments: Array.isArray(s.attachments) ? s.attachments : [],
              };
              state.saved.push(sanitized);
              addedSaved += 1;
            }
          }
          saveStorage(SAVED_KEY, state.saved);
        }
        updateCounts();
        renderWatches();
        renderSavedTable();
        renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
        let syncedCloudWatches = 0;
        let failedCloudWatches = 0;
        if (importedWatches.length && state.auth?.authenticated && isDurableWatchStorage()) {
          for (const rule of importedWatches) {
            try {
              const res = await fetch("/api/watches", {
                method: "POST",
                credentials: "same-origin",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(rule),
              });
              if (res.ok) syncedCloudWatches += 1;
              else failedCloudWatches += 1;
            } catch {
              failedCloudWatches += 1;
            }
          }
        }
        const skipNotes = [];
        if (skippedInvalidWatches > 0) skipNotes.push(`跳过 ${skippedInvalidWatches} 条无效规则`);
        if (skippedCappedWatches > 0) skipNotes.push(`超出 ${MAX_WATCHES} 条上限跳过 ${skippedCappedWatches} 条规则`);
        if (syncedCloudWatches > 0) skipNotes.push(`已同步 ${syncedCloudWatches} 条至服务端`);
        if (failedCloudWatches > 0) skipNotes.push(`${failedCloudWatches} 条服务端同步失败`);
        const skipSuffix = skipNotes.length ? `（${skipNotes.join("，")}）` : "";
        showToast(`备份导入完成：新增 ${addedWatches} 条规则、${addedSaved} 条收藏${skipSuffix}`);
      } catch (err) {
        showToast(`备份导入失败：${err.message || "格式不正确"}`);
      }
    });

    window.addEventListener("keydown", (e) => {
      if (e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey) {
        if (document.querySelector("dialog[open]")) return;
        const tag = (e.target && e.target.tagName) || "";
        if (!/^(INPUT|TEXTAREA|SELECT)$/.test(tag) && !(e.target && e.target.isContentEditable)) {
          e.preventDefault();
          const radarPanel = document.getElementById("panel-radar");
          if (radarPanel && radarPanel.hidden) {
            document.getElementById("tab-radar")?.click();
          }
          const input = document.getElementById("kw-input");
          input?.focus();
          input?.select();
        }
      }
    });

    document.getElementById("detail-save-btn").addEventListener("click", () => {
      if (state.currentDetail) toggleSave(state.currentDetail);
    });
    document.getElementById("detail-export-json-btn").addEventListener("click", () => {
      if (state.currentDetail) exportRows("json", [state.currentDetail]);
    });

    const watchDialog = document.getElementById("watch-dialog");
    const watchFormError = document.getElementById("watch-form-error");
    const setWatchFormError = (msg) => {
      if (!watchFormError) return;
      if (msg) {
        watchFormError.textContent = msg;
        watchFormError.hidden = false;
      } else {
        watchFormError.textContent = "";
        watchFormError.hidden = true;
      }
    };
    document.getElementById("new-watch-btn").addEventListener("click", () => {
      document.getElementById("watch-form").reset();
      setWatchFormError("");
      watchDialog.showModal();
    });
    document.getElementById("watch-cancel-btn").addEventListener("click", () => {
      setWatchFormError("");
      watchDialog.close();
    });
    ["w-name", "w-keywords"].forEach((id) => {
      document.getElementById(id)?.addEventListener("input", () => setWatchFormError(""));
    });

    document.getElementById("watch-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const splitList = (val) => val.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
      const nameInput = document.getElementById("w-name");
      const keywordsInput = document.getElementById("w-keywords");
      const rule = {
        name: nameInput.value.trim(),
        keywords: splitList(keywordsInput.value),
        regions: splitList(document.getElementById("w-regions").value),
        sources: splitList(document.getElementById("w-sources").value),
        exclude: splitList(document.getElementById("w-exclude").value),
        min_amount: Number(document.getElementById("w-min-amount").value || 0),
        enabled: true,
      };
      if (!rule.name || rule.name.includes("/")) {
        const msg = rule.name ? "规则名称不能包含斜杠（/）" : "请填写有效的监控规则名称（不能仅为空白）";
        setWatchFormError(msg);
        nameInput.focus();
        return;
      }
      if (rule.name.length > 120) {
        setWatchFormError("规则名称长度不能超过 120 个字符");
        nameInput.focus();
        return;
      }
      if (!rule.keywords.length) {
        const msg = "请至少填写一个有效关键词（不能仅为空白或分隔符）";
        setWatchFormError(msg);
        keywordsInput.focus();
        return;
      }
      const existingIdx = state.watches.findIndex((w) => w.name === rule.name);
      if (existingIdx < 0 && state.watches.length >= MAX_WATCHES) {
        setWatchFormError(`最多支持 ${MAX_WATCHES} 条监控规则，请先删除或编辑已有规则`);
        nameInput.focus();
        return;
      }
      setWatchFormError("");
      if (existingIdx >= 0) state.watches[existingIdx] = rule;
      else state.watches.unshift(rule);
      saveStorage(WATCHES_KEY, state.watches);
      updateCounts();
      renderWatches();
      renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
      watchDialog.close();
      if (state.auth?.authenticated && isDurableWatchStorage()) {
        try {
          const res = await fetch("/api/watches", {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(rule),
          });
          if (!res.ok) {
            let errDetail = `HTTP ${res.status}`;
            try {
              const errBody = await res.json();
              if (errBody?.detail) errDetail = String(errBody.detail);
            } catch {
              // ignore non-json error body
            }
            throw new Error(errDetail);
          }
          showToast(`已保存监控规则并同步服务端：${rule.name}`);
        } catch (err) {
          showToast(`规则已保存在本机浏览器，但服务端同步失败：${err.message || "网络异常"}`);
        }
      } else {
        showToast(`已保存监控规则到本机浏览器：${rule.name}`);
      }
    });

    document.getElementById("run-watches-btn").addEventListener("click", () => runWatches());
    document.getElementById("export-watch-hits-btn").addEventListener("click", () => {
      exportRows("csv", state.lastWatchHits);
    });
  }

  async function boot() {
    initTabs();
    initDialogs();
    initEvents();
    updateCounts();
    renderWatches();
    renderSavedTable();

    // Instant hydration from real cached search only (never flash synthetic fallback rows)
    try {
      const cachedRaw = localStorage.getItem(LAST_SEARCH_KEY);
      if (cachedRaw) {
        const cachedData = JSON.parse(cachedRaw);
        if (cachedData && Array.isArray(cachedData.tenders) && cachedData.tenders.length) {
          state.tenders = cachedData.tenders;
          renderSearchResult(cachedData);
        }
      }
    } catch {
      // ignore malformed cache
    }

    // Run health, auth session, sources & search in parallel so cold start never serializes behind /api/sources
    await Promise.allSettled([
      loadHealth(),
      loadAuthSession(),
      loadSources().catch(() => {
        showToast("公开信源列表加载缓慢，正在直接拉取标讯");
      }),
      runSearch(),
    ]);
    if (state.auth?.authenticated && isDurableWatchStorage()) {
      await hydrateCloudWatches();
    }
  }

  boot();
})();
