(() => {
  const WATCHES_KEY = "bidradar.watches.v1";
  const SAVED_KEY = "bidradar.saved.v1";

  const DEFAULT_WATCHES = [
    {
      name: "AI 与政务算力基建",
      keywords: ["人工智能", "算力", "大模型", "信息化"],
      regions: [],
      sources: [],
      exclude: ["废标", "终止公告"],
      min_amount: 1000000,
      enabled: true,
    },
    {
      name: "海外云合规与网络安全",
      keywords: ["Cloud", "Cybersecurity", "AI", "网络安全"],
      regions: [],
      sources: ["ted", "sam", "cebpub", "gd"],
      exclude: ["废标"],
      min_amount: 0,
      enabled: true,
    },
  ];

  const state = {
    sources: [],
    selectedSources: new Set(),
    tenders: [],
    currentDetail: null,
    watches: loadStorage(WATCHES_KEY, DEFAULT_WATCHES),
    saved: loadStorage(SAVED_KEY, []),
    lastWatchHits: [],
  };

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
      // Ignore storage quota errors
    }
  }

  function showToast(message) {
    const el = document.getElementById("toast");
    el.textContent = message;
    el.hidden = false;
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => {
      el.hidden = true;
    }, 2800);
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
    return '<span class="pill pill-fallback">回退</span>';
  }

  function isSaved(id) {
    return state.saved.some((item) => item.id === id);
  }

  function updateCounts() {
    document.getElementById("watch-count-badge").textContent = String(state.watches.length);
    document.getElementById("saved-count-badge").textContent = String(state.saved.length);
    document.getElementById("kpi-local").textContent = `${state.watches.length} / ${state.saved.length}`;
  }

  // ---- Tabs ----
  function initTabs() {
    const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
    const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'));

    function activate(tab) {
      tabs.forEach((t) => t.setAttribute("aria-selected", t === tab ? "true" : "false"));
      panels.forEach((p) => {
        p.hidden = p.getAttribute("aria-labelledby") !== tab.id;
      });
    }

    tabs.forEach((tab, idx) => {
      tab.addEventListener("click", () => activate(tab));
      tab.addEventListener("keydown", (e) => {
        if (e.key === "ArrowRight") {
          const next = tabs[(idx + 1) % tabs.length];
          next.focus();
          activate(next);
        } else if (e.key === "ArrowLeft") {
          const prev = tabs[(idx - 1 + tabs.length) % tabs.length];
          prev.focus();
          activate(prev);
        }
      });
    });
  }

  // ---- Light dismiss fallback for <dialog closedby="any"> ----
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

  // ---- Load Health & Sources ----
  async function loadMeta() {
    const [healthRes, srcRes] = await Promise.all([
      fetch("/api/health").then((r) => r.json()),
      fetch("/api/sources").then((r) => r.json()),
    ]);

    const envBox = document.getElementById("env-badges");
    envBox.innerHTML = "";
    const storageBadge =
      healthRes.storage?.backend === "sqlite_tmp"
        ? "SQLite (/tmp) + localStorage"
        : "SQLite + localStorage";
    const badges = [
      healthRes.serverless ? "Vercel Serverless" : "Local FastAPI",
      healthRes.optional_env?.SAM_API_KEY ? "SAM_API_KEY 已配置" : "SAM_API_KEY 未配置(自动回退)",
      healthRes.optional_env?.SEARXNG_URL ? "SearXNG 已配置" : "SearXNG 可选未启用",
      storageBadge,
    ];
    badges.forEach((text) => {
      const span = document.createElement("span");
      span.className = "pill pill-dark";
      span.textContent = text;
      envBox.appendChild(span);
    });

    state.sources = srcRes.sources || [];
    state.selectedSources = new Set(state.sources.map((s) => s.id));
    renderSourcePills();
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
      btn.textContent = `${src.region === "Global" ? "🌍" : "🇨🇳"} ${src.id} · ${src.label}`;
      btn.addEventListener("click", () => {
        if (state.selectedSources.has(src.id)) {
          if (state.selectedSources.size > 1) state.selectedSources.delete(src.id);
        } else {
          state.selectedSources.add(src.id);
        }
        renderSourcePills();
      });
      box.appendChild(btn);
    });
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
    const btn = document.getElementById("search-btn");
    btn.disabled = true;
    btn.textContent = "检索中…";
    try {
      const q = currentQueryParams();
      const params = new URLSearchParams();
      Object.entries(q).forEach(([k, v]) => {
        if (v !== "" && v !== 0 && v !== null && v !== undefined) {
          params.set(k, String(v));
        }
      });
      const res = await fetch(`/api/search?${params.toString()}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      state.tenders = data.tenders || [];
      renderSearchResult(data);
    } catch (err) {
      showToast(`检索失败: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "雷达搜索";
    }
  }

  function renderSearchResult(data) {
    const summary = data.summary || {};
    document.getElementById("kpi-total").textContent = String(data.total ?? 0);
    document.getElementById("kpi-live").textContent = String(summary.live_count ?? 0);
    document.getElementById("kpi-fallback").textContent = String(summary.fallback_count ?? 0);
    document.getElementById("elapsed-badge").textContent = `耗时 ${data.elapsed_ms ?? 0} ms`;

    const banner = document.getElementById("status-banner");
    const info = summary.banner || {};
    banner.className = `status-banner status-${info.level || "info"}`;
    document.getElementById("status-title").textContent = info.title || "雷达检索完成";
    document.getElementById("status-detail").textContent = info.detail || "";

    const healthBox = document.getElementById("source-health-list");
    healthBox.innerHTML = "";
    (data.sources_status || []).forEach((s) => {
      const chip = document.createElement("span");
      chip.className = "health-chip";
      const icon = s.status === "live" ? "● 实时" : s.status === "live_empty" ? "○ 在线" : "◐ 回退";
      chip.textContent = `${s.id}: ${icon} (${s.live_count + s.fallback_count})`;
      chip.title = s.message || "";
      healthBox.appendChild(chip);
    });

    renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
  }

  function renderTenderRows(tbody, items, isSavedView) {
    tbody.innerHTML = "";
    if (!items.length) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td colspan="6" class="empty-cell">${isSavedView ? "暂无已收藏标讯，可在检索结果中点击「收藏」。" : "未找到匹配的标讯，请放宽关键词、时间窗口或金额过滤条件。"}</td>`;
      tbody.appendChild(tr);
      return;
    }

    items.forEach((item) => {
      const tr = document.createElement("tr");

      const tdDate = document.createElement("td");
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
      const sub = document.createElement("div");
      sub.className = "tender-sub";
      sub.textContent = [item.buyer, item.summary].filter(Boolean).join(" · ").slice(0, 120);
      tdTitle.appendChild(titleBtn);
      tdTitle.appendChild(sub);

      const tdRegion = document.createElement("td");
      tdRegion.textContent = item.region || "-";

      const tdAmount = document.createElement("td");
      tdAmount.className = "amount-cell";
      tdAmount.textContent = formatAmount(item.amount, item.currency);

      const tdActions = document.createElement("td");
      tdActions.className = "actions-cell";

      const detailBtn = document.createElement("button");
      detailBtn.type = "button";
      detailBtn.className = "btn btn-sm btn-outline";
      detailBtn.textContent = "详情";
      detailBtn.addEventListener("click", () => openDetail(item));

      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn btn-sm btn-outline";
      if (isSavedView) {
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

      tdActions.appendChild(detailBtn);
      tdActions.appendChild(saveBtn);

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

  // ---- Detail Modal ----
  async function openDetail(item) {
    state.currentDetail = item;
    const dialog = document.getElementById("detail-dialog");
    renderDetailModal(item);
    dialog.showModal();

    if (!item.content && item.url) {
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
            renderDetailModal(data.tender);
          }
        }
      } catch {
        // Keep current item details
      }
    }
  }

  function renderDetailModal(item) {
    document.getElementById("detail-dialog-title").textContent = item.title || "标讯详情";
    document.getElementById("detail-badges").innerHTML = `
      <span class="pill pill-muted">${escapeHtml(item.source_label || item.source || "")}</span>
      ${originBadgeHtml(item.origin)}
      <span class="pill pill-muted">${escapeHtml(item.id || "")}</span>
    `;

    const metaRows = [
      ["发布日期", item.publish_date || "-"],
      ["截止时间", item.deadline || "详见原公告"],
      ["地区", item.region || "-"],
      ["预算金额", formatAmount(item.amount, item.currency)],
      ["采购人 / 招标人", item.buyer || "详见正文"],
      ["代理机构", item.agency || "-"],
      ["业务分类", item.category || "-"],
    ];
    const metaEl = document.getElementById("detail-meta");
    metaEl.innerHTML = metaRows
      .map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`)
      .join("");

    document.getElementById("detail-content").textContent =
      item.content || item.summary || "该上游公告列表暂未附带正文，可点击下方「前往原公告平台」查看原文。";

    const attWrap = document.getElementById("detail-attachments-wrap");
    const attList = document.getElementById("detail-attachments");
    const atts = item.attachments || [];
    if (atts.length) {
      attWrap.hidden = false;
      attList.innerHTML = atts
        .map((a) => {
          const label = escapeHtml(a.name || a.url || "附件");
          return a.url
            ? `<li><a href="${escapeHtml(a.url)}" target="_blank" rel="noopener noreferrer">${label}</a></li>`
            : `<li>${label}</li>`;
        })
        .join("");
    } else {
      attWrap.hidden = true;
      attList.innerHTML = "";
    }

    const link = document.getElementById("detail-external-link");
    if (item.url) {
      link.href = item.url;
      link.hidden = false;
    } else {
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
      URL.revokeObjectURL(url);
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
          <div>地区：${escapeHtml((w.regions || []).join("、") || "不限")} · 来源：${escapeHtml((w.sources || []).join(", ") || "全部启用源")}</div>
          <div>最低金额：${w.min_amount ? Number(w.min_amount).toLocaleString("zh-CN") : "不限"}</div>
        </div>
      `;
      const actions = document.createElement("div");
      actions.className = "watch-card-actions";

      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "btn btn-sm btn-outline";
      toggleBtn.textContent = w.enabled ? "暂停" : "启用";
      toggleBtn.addEventListener("click", () => {
        state.watches[idx].enabled = !state.watches[idx].enabled;
        saveStorage(WATCHES_KEY, state.watches);
        renderWatches();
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
      delBtn.addEventListener("click", () => {
        const removed = state.watches.splice(idx, 1)[0];
        saveStorage(WATCHES_KEY, state.watches);
        updateCounts();
        renderWatches();
        if (removed?.name) {
          fetch(`/api/watches/${encodeURIComponent(removed.name)}`, { method: "DELETE" }).catch(() => {});
        }
      });

      actions.append(toggleBtn, runOneBtn, delBtn);
      card.appendChild(actions);
      container.appendChild(card);
    });
  }

  async function runWatches(subset) {
    const targetWatches = subset || state.watches;
    const btn = document.getElementById("run-watches-btn");
    btn.disabled = true;
    btn.textContent = "扫描中…";
    try {
      const res = await fetch("/api/watches/run", {
        method: "POST",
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

      runs.forEach((run) => {
        const group = document.createElement("div");
        group.className = "watch-hit-group";
        group.innerHTML = `<strong>${escapeHtml(run.watch)}</strong> · 命中 <span class="pill pill-live">${run.matched} 条</span>`;
        const ul = document.createElement("ul");
        ul.className = "watch-hit-list";
        (run.tenders || []).forEach((t) => {
          state.lastWatchHits.push(t);
          const li = document.createElement("li");
          const linkBtn = document.createElement("button");
          linkBtn.type = "button";
          linkBtn.className = "tender-title-btn";
          linkBtn.textContent = `[${t.publish_date || "-"} · ${t.source}] ${t.title}`;
          linkBtn.addEventListener("click", () => openDetail(t));
          li.appendChild(linkBtn);
          ul.appendChild(li);
        });
        if (!(run.tenders || []).length) {
          const empty = document.createElement("p");
          empty.className = "muted-text";
          empty.textContent = "该规则在当前窗口内暂无命中。";
          group.appendChild(empty);
        } else {
          group.appendChild(ul);
        }
        content.appendChild(group);
      });
      showToast(`监控扫描完成，共命中 ${state.lastWatchHits.length} 条标讯`);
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

    document.querySelectorAll(".export-btn").forEach((btn) => {
      btn.addEventListener("click", () => exportRows(btn.dataset.fmt, state.tenders));
    });

    document.querySelectorAll(".saved-export-btn").forEach((btn) => {
      btn.addEventListener("click", () => exportRows(btn.dataset.fmt, state.saved));
    });

    document.getElementById("clear-saved-btn").addEventListener("click", () => {
      state.saved = [];
      saveStorage(SAVED_KEY, state.saved);
      updateCounts();
      renderSavedTable();
      renderTenderRows(document.getElementById("tenders-tbody"), state.tenders, false);
    });

    document.getElementById("detail-save-btn").addEventListener("click", () => {
      if (state.currentDetail) toggleSave(state.currentDetail);
    });
    document.getElementById("detail-export-json-btn").addEventListener("click", () => {
      if (state.currentDetail) exportRows("json", [state.currentDetail]);
    });

    const watchDialog = document.getElementById("watch-dialog");
    document.getElementById("new-watch-btn").addEventListener("click", () => {
      document.getElementById("watch-form").reset();
      watchDialog.showModal();
    });
    document.getElementById("watch-cancel-btn").addEventListener("click", () => watchDialog.close());

    document.getElementById("watch-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const splitList = (val) => val.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
      const rule = {
        name: document.getElementById("w-name").value.trim(),
        keywords: splitList(document.getElementById("w-keywords").value),
        regions: splitList(document.getElementById("w-regions").value),
        sources: splitList(document.getElementById("w-sources").value),
        exclude: splitList(document.getElementById("w-exclude").value),
        min_amount: Number(document.getElementById("w-min-amount").value || 0),
        enabled: true,
      };
      const existingIdx = state.watches.findIndex((w) => w.name === rule.name);
      if (existingIdx >= 0) state.watches[existingIdx] = rule;
      else state.watches.unshift(rule);
      saveStorage(WATCHES_KEY, state.watches);
      updateCounts();
      renderWatches();
      watchDialog.close();
      fetch("/api/watches", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(rule),
      }).catch(() => {});
      showToast(`已保存监控规则：${rule.name}`);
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
    try {
      await loadMeta();
    } catch {
      // Proceed even if meta fails
    }
    await runSearch();
  }

  boot();
})();
