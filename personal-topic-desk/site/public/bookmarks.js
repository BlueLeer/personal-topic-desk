/* ==========================================================================
   Personal Topic Desk — Bookmarks & Learning Tags Shared Store + UI
   Shared by index.html, article.html, and the manual ingest modal.
   ========================================================================== */
(function (global) {
  "use strict";

  var CACHE_KEY = "ptd_bookmarks_cache_v1";
  var LEGACY_KEY = "ai_hot_saved";
  var MIGRATED_KEY = "ptd_legacy_migrated_v1";
  var STRIP_PARAMS = { ref: 1, s: 1, t: 1, fbclid: 1, gclid: 1 };

  var apiBase = (location.protocol === "http:" || location.protocol === "https:") ? "" : "http://127.0.0.1:8787";
  var state = {
    revision: -1,
    totalCount: 0,
    uncategorizedCount: 0,
    tags: [],
    list: [],
    byUrl: {}
  };
  var listeners = [];
  var toastTimer = null;
  var activePopState = null;

  function esc(s) {
    return String(s || "").replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function cleanTag(raw) {
    var s = String(raw || "").replace(/\s+/g, " ").trim().replace(/^#+/, "").trim();
    return s.slice(0, 32);
  }

  function normalizeUrl(url) {
    if (!url) return "";
    var u = String(url).trim();
    try {
      var parsed = new URL(u);
      var scheme = (parsed.protocol || "https:").replace(/:$/, "").toLowerCase();
      var host = (parsed.hostname || "").toLowerCase();
      if (host.indexOf("www.") === 0) host = host.slice(4);
      if (host === "twitter.com" || host === "mobile.twitter.com" || host === "mobile.x.com") host = "x.com";
      var port = parsed.port ? (":" + parsed.port) : "";
      var path = (parsed.pathname || "").replace(/\/+$/, "");
      var kept = [];
      parsed.searchParams.forEach(function (v, k) {
        var kl = k.toLowerCase();
        if (kl.indexOf("utm_") === 0 || STRIP_PARAMS[kl]) return;
        kept.push([k, v]);
      });
      var qs = kept.map(function (kv) {
        return encodeURIComponent(kv[0]) + "=" + encodeURIComponent(kv[1]);
      }).join("&");
      return scheme + "://" + host + port + path + (qs ? ("?" + qs) : "");
    } catch (e) {
      return u.replace(/\/+$/, "");
    }
  }

  function buildSnapshot(article) {
    if (!article || typeof article !== "object") return {};
    return {
      id: article.id || "",
      title: article.title || article.url || "",
      author: article.author || "未知来源",
      handle: article.handle || "",
      bio: article.bio || "已收藏",
      date: article.date || "",
      tag: article.tag || "",
      brief: article.brief || "",
      summary: article.summary || article.brief || "",
      channels: Array.isArray(article.channels) ? article.channels.slice() : ["Web"],
      metric: article.metric || "",
      sourceTier: article.sourceTier || "",
      sourceTierLabel: article.sourceTierLabel || "",
      score: article.score != null ? article.score : null,
      scoringMode: article.scoringMode || "",
      contentType: article.contentType || "",
      relatedSources: Array.isArray(article.relatedSources) ? article.relatedSources.slice() : [],
      sectionTitle: article._secTitle || article.sectionTitle || "",
      ink: article._ink || article.ink || "vermilion",
      url: article.url || ""
    };
  }

  function rebuildDerived() {
    var list = Object.keys(state.byUrl).map(function (k) { return state.byUrl[k]; });
    list.sort(function (a, b) {
      return String(b.savedAt || "").localeCompare(String(a.savedAt || ""));
    });
    state.list = list;
    state.totalCount = list.length;

    var tagMap = {};
    var uncat = 0;
    list.forEach(function (rec) {
      var lt = Array.isArray(rec.learningTags) ? rec.learningTags : [];
      if (!lt.length) {
        uncat++;
        return;
      }
      var upd = rec.updatedAt || rec.savedAt || "";
      lt.forEach(function (t) {
        var ct = cleanTag(t);
        if (!ct) return;
        var low = ct.toLowerCase();
        if (!tagMap[low]) {
          tagMap[low] = { name: ct, count: 1, lastUsedAt: upd };
        } else {
          tagMap[low].count++;
          if (upd > tagMap[low].lastUsedAt) tagMap[low].lastUsedAt = upd;
        }
      });
    });
    var tags = Object.keys(tagMap).map(function (k) { return tagMap[k]; });
    tags.sort(function (a, b) {
      if (b.count !== a.count) return b.count - a.count;
      if (b.lastUsedAt !== a.lastUsedAt) return String(b.lastUsedAt).localeCompare(String(a.lastUsedAt));
      return a.name.toLowerCase().localeCompare(b.name.toLowerCase());
    });
    state.tags = tags;
    state.uncategorizedCount = uncat;
  }

  function persistCache() {
    try {
      localStorage.setItem(CACHE_KEY, JSON.stringify({
        revision: state.revision,
        bookmarks: state.list
      }));
    } catch (e) {}
  }

  function hydrateCache() {
    try {
      var raw = localStorage.getItem(CACHE_KEY);
      if (!raw) return;
      var data = JSON.parse(raw);
      if (data && Array.isArray(data.bookmarks)) {
        state.byUrl = {};
        data.bookmarks.forEach(function (rec) {
          var norm = rec.normalizedUrl || normalizeUrl(rec.url);
          if (norm) state.byUrl[norm] = rec;
        });
        if (typeof data.revision === "number") state.revision = data.revision;
        rebuildDerived();
      }
    } catch (e) {}
  }

  function notify() {
    persistCache();
    listeners.forEach(function (fn) {
      try { fn(state); } catch (e) {}
    });
  }

  function applyServerPayload(data) {
    if (!data || !Array.isArray(data.bookmarks)) return;
    state.byUrl = {};
    data.bookmarks.forEach(function (rec) {
      var norm = rec.normalizedUrl || normalizeUrl(rec.url);
      if (norm) state.byUrl[norm] = rec;
    });
    if (typeof data.revision === "number") state.revision = data.revision;
    rebuildDerived();
    notify();
  }

  function applySingleRecord(rec, rev) {
    if (!rec) return;
    var norm = rec.normalizedUrl || normalizeUrl(rec.url);
    if (!norm) return;
    state.byUrl[norm] = rec;
    if (typeof rev === "number") state.revision = rev;
    rebuildDerived();
    notify();
  }

  async function load() {
    try {
      var res = await fetch(apiBase + "/api/bookmarks", { cache: "no-store" });
      if (!res.ok) return false;
      var data = await res.json();
      applyServerPayload(data);
      return true;
    } catch (e) {
      return false;
    }
  }

  async function syncRevision(serverRev) {
    if (typeof serverRev !== "number") return false;
    if (serverRev === state.revision) return false;
    return load();
  }

  async function migrateLegacyIfNeeded() {
    try {
      var legacyRaw = localStorage.getItem(LEGACY_KEY);
      if (!legacyRaw) return;
      var legacyObj = JSON.parse(legacyRaw);
      if (!legacyObj || typeof legacyObj !== "object") return;
      var migratedMap = {};
      try { migratedMap = JSON.parse(localStorage.getItem(MIGRATED_KEY) || "{}") || {}; } catch (e) {}
      var pending = Object.keys(legacyObj).filter(function (k) {
        return legacyObj[k] && !migratedMap[k];
      });
      if (!pending.length) return;

      var res = await fetch(apiBase + "/api/bookmarks/migrate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ keys: pending })
      });
      if (!res.ok) return;
      var data = await res.json();
      if (Array.isArray(data.resolvedKeys)) {
        data.resolvedKeys.forEach(function (k) { migratedMap[k] = true; });
        try { localStorage.setItem(MIGRATED_KEY, JSON.stringify(migratedMap)); } catch (e) {}
      }
      if (data.migratedCount > 0) {
        await load();
      }
    } catch (e) {}
  }

  function isSaved(url) {
    var norm = normalizeUrl(url);
    return !!(norm && state.byUrl[norm]);
  }

  function get(url) {
    var norm = normalizeUrl(url);
    return (norm && state.byUrl[norm]) || null;
  }

  function getTags(url) {
    var rec = get(url);
    return rec && Array.isArray(rec.learningTags) ? rec.learningTags.slice() : [];
  }

  // --- Toast UI ---
  function ensureToastEl() {
    var el = document.getElementById("bmToast");
    if (el) return el;
    el = document.createElement("div");
    el.id = "bmToast";
    el.className = "bm-toast";
    el.setAttribute("role", "status");
    el.setAttribute("aria-live", "polite");
    document.body.appendChild(el);
    return el;
  }

  function hideToast() {
    if (toastTimer) { clearTimeout(toastTimer); toastTimer = null; }
    var el = document.getElementById("bmToast");
    if (el) el.classList.remove("open");
  }

  function showToast(msg, actions, durationMs) {
    var el = ensureToastEl();
    if (toastTimer) clearTimeout(toastTimer);
    el.innerHTML = '<span class="bm-toast-msg">' + esc(msg) + '</span>';
    (actions || []).forEach(function (act) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bm-toast-act" + (act.primary ? " primary" : "");
      btn.textContent = act.label;
      btn.addEventListener("click", function () {
        hideToast();
        if (act.onClick) act.onClick();
      });
      el.appendChild(btn);
    });
    el.classList.add("open");
    toastTimer = setTimeout(hideToast, durationMs || 4200);
  }

  // --- Core CRUD ---
  async function saveBookmark(article, opts) {
    opts = opts || {};
    var url = (article && article.url) ? String(article.url).trim() : "";
    var norm = normalizeUrl(url);
    if (!norm) return null;

    var nowIso = new Date().toISOString();
    var snap = buildSnapshot(article);
    var prev = state.byUrl[norm] ? JSON.parse(JSON.stringify(state.byUrl[norm])) : null;
    var nextTags = prev ? (prev.learningTags || []).slice() : [];
    if (Array.isArray(opts.learningTags)) nextTags = opts.learningTags.slice();
    if (Array.isArray(opts.addTags)) {
      opts.addTags.forEach(function (t) {
        var ct = cleanTag(t);
        if (ct && !nextTags.some(function (x) { return x.toLowerCase() === ct.toLowerCase(); })) {
          nextTags.push(ct);
        }
      });
    }
    if (Array.isArray(opts.removeTags)) {
      var remSet = {};
      opts.removeTags.forEach(function (t) { remSet[cleanTag(t).toLowerCase()] = true; });
      nextTags = nextTags.filter(function (x) { return !remSet[x.toLowerCase()]; });
    }

    // Optimistic local state update
    var optimistic = prev ? Object.assign({}, prev, {
      learningTags: nextTags,
      updatedAt: nowIso
    }) : {
      normalizedUrl: norm,
      url: url,
      sourceItemId: article.id || "",
      savedAt: opts.savedAt || nowIso,
      updatedAt: nowIso,
      version: 1,
      learningTags: nextTags,
      archiveDeleted: false,
      snapshot: snap,
      card: Object.assign({}, snap, { translation: article.translation || { status: "idle" } })
    };
    state.byUrl[norm] = optimistic;
    rebuildDerived();
    notify();

    var body = {
      url: url,
      sourceItemId: article.id || (prev && prev.sourceItemId) || "",
      snapshot: snap
    };
    if (Array.isArray(opts.addTags) && opts.addTags.length) body.addTags = opts.addTags;
    if (Array.isArray(opts.removeTags) && opts.removeTags.length) body.removeTags = opts.removeTags;
    if (Array.isArray(opts.learningTags)) body.learningTags = opts.learningTags;
    if (opts.restore) {
      body.restore = true;
      if (opts.savedAt) body.savedAt = opts.savedAt;
    }

    try {
      var res = await fetch(apiBase + "/api/bookmarks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body)
      });
      if (!res.ok) throw new Error("HTTP " + res.status);
      var data = await res.json();
      if (data.bookmark) applySingleRecord(data.bookmark, data.revision);
      return data.bookmark || optimistic;
    } catch (e) {
      showToast("后端离线，已暂存至本机", [], 2600);
      return optimistic;
    }
  }

  async function removeBookmark(url, opts) {
    opts = opts || {};
    var norm = normalizeUrl(url);
    if (!norm || !state.byUrl[norm]) return false;
    var removedLocal = JSON.parse(JSON.stringify(state.byUrl[norm]));
    delete state.byUrl[norm];
    rebuildDerived();
    notify();

    var serverRemoved = removedLocal;
    try {
      var res = await fetch(apiBase + "/api/bookmarks?url=" + encodeURIComponent(removedLocal.url || url), {
        method: "DELETE"
      });
      if (res.ok) {
        var data = await res.json();
        if (typeof data.revision === "number") state.revision = data.revision;
        if (data.removed) serverRemoved = data.removed;
        persistCache();
      }
    } catch (e) {}

    if (opts.showUndo !== false) {
      showToast("已取消收藏", [
        {
          label: "撤销",
          primary: true,
          onClick: function () {
            var snap = serverRemoved.snapshot || (removedLocal.card || {});
            saveBookmark(Object.assign({}, snap, { url: serverRemoved.url || removedLocal.url, id: serverRemoved.sourceItemId || "" }), {
              restore: true,
              savedAt: serverRemoved.savedAt || removedLocal.savedAt,
              learningTags: serverRemoved.learningTags || removedLocal.learningTags || []
            });
          }
        }
      ], 5000);
    }
    return true;
  }

  // --- Shared Popover / Bottom Sheet ---
  function ensurePopEls() {
    var mask = document.getElementById("bmPopMask");
    var pop = document.getElementById("bmPop");
    if (!mask) {
      mask = document.createElement("div");
      mask.id = "bmPopMask";
      mask.className = "bm-pop-mask";
      mask.addEventListener("click", closeEditor);
      document.body.appendChild(mask);
    }
    if (!pop) {
      pop = document.createElement("div");
      pop.id = "bmPop";
      pop.className = "bm-pop";
      pop.setAttribute("role", "dialog");
      pop.setAttribute("aria-modal", "true");
      document.body.appendChild(pop);
    }
    return { mask: mask, pop: pop };
  }

  function positionPop(pop, anchorEl) {
    if (window.innerWidth <= 720) return; // CSS handles bottom sheet
    var vw = window.innerWidth;
    var vh = window.innerHeight;
    var popW = 280;
    var popH = pop.offsetHeight || 300;
    var left = Math.round((vw - popW) / 2);
    var top = Math.round((vh - popH) / 2);
    if (anchorEl && anchorEl.getBoundingClientRect) {
      var rect = anchorEl.getBoundingClientRect();
      left = Math.round(rect.right - popW);
      if (left < 12) left = Math.round(rect.left);
      if (left + popW > vw - 12) left = vw - popW - 12;
      if (left < 12) left = 12;
      top = Math.round(rect.bottom + 8);
      if (top + popH > vh - 12) {
        top = Math.round(rect.top - popH - 8);
      }
      if (top < 12) top = 12;
    }
    pop.style.left = left + "px";
    pop.style.top = top + "px";
  }

  function closeEditor() {
    activePopState = null;
    var mask = document.getElementById("bmPopMask");
    var pop = document.getElementById("bmPop");
    if (mask) mask.classList.remove("open");
    if (pop) pop.classList.remove("open");
  }

  function renderTagEditorPop() {
    if (!activePopState) return;
    var els = ensurePopEls();
    var pop = els.pop;
    var mode = activePopState.mode; // "bookmark" | "draft" | "filter"
    var qRaw = activePopState.query || "";
    var qTrim = cleanTag(qRaw);
    var qLow = qTrim.toLowerCase();

    var selectedList = [];
    if (mode === "bookmark") {
      selectedList = getTags(activePopState.article.url);
    } else if (mode === "draft") {
      selectedList = activePopState.selectedTags.slice();
    }
    var selectedMap = {};
    selectedList.forEach(function (t) { selectedMap[t.toLowerCase()] = t; });

    // Build combined tag pool (all library tags + selected tags)
    var poolMap = {};
    state.tags.forEach(function (t) {
      poolMap[t.name.toLowerCase()] = { name: t.name, count: t.count, selected: !!selectedMap[t.name.toLowerCase()] };
    });
    selectedList.forEach(function (t) {
      var low = t.toLowerCase();
      if (!poolMap[low]) {
        poolMap[low] = { name: t, count: mode === "draft" ? 0 : 1, selected: true };
      }
    });

    var options = Object.keys(poolMap).map(function (k) { return poolMap[k]; });
    if (qLow) {
      options = options.filter(function (o) { return o.name.toLowerCase().indexOf(qLow) !== -1; });
    }
    // Pin selected tags at top
    options.sort(function (a, b) {
      if (a.selected !== b.selected) return a.selected ? -1 : 1;
      if (b.count !== a.count) return b.count - a.count;
      return a.name.toLowerCase().localeCompare(b.name.toLowerCase());
    });

    var exactExists = qLow && !!poolMap[qLow];
    var titleText = mode === "filter" ? "选择学习标签" : (mode === "draft" ? "选择学习标签（收编后生效）" : "学习标签");
    var placeholder = mode === "filter" ? "搜索标签…" : "搜索或新建标签（回车添加）…";

    var checkSvg = '<svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 8.5L6.5 11.5L12.5 4.5"/></svg>';
    var listHtml = "";

    if (mode !== "filter" && qTrim && !exactExists) {
      listHtml += '<button type="button" class="bm-tag-opt create-opt" data-bm-create="' + esc(qTrim) + '">' +
        '<span>＋ 新建并添加「' + esc(qTrim) + '」</span></button>';
    }

    if (options.length) {
      listHtml += options.map(function (o) {
        if (mode === "filter") {
          var isAct = activePopState.activeTag && activePopState.activeTag.toLowerCase() === o.name.toLowerCase();
          return '<button type="button" class="bm-tag-opt' + (isAct ? " is-on" : "") + '" data-bm-pick="' + esc(o.name) + '">' +
            '<span class="bm-tag-name">' + esc(o.name) + '</span>' +
            '<span class="bm-tag-cnt">' + o.count + '</span>' +
          '</button>';
        }
        return '<button type="button" class="bm-tag-opt' + (o.selected ? " is-on" : "") + '" data-bm-toggle="' + esc(o.name) + '">' +
          '<span class="bm-tag-check">' + (o.selected ? checkSvg : "") + '</span>' +
          '<span class="bm-tag-name">' + esc(o.name) + '</span>' +
          (o.count ? '<span class="bm-tag-cnt">' + o.count + '</span>' : '') +
        '</button>';
      }).join("");
    } else if (!qTrim) {
      listHtml += '<div class="bm-pop-empty">' +
        (mode === "filter" ? "暂无学习标签" : "输入标签名并按回车，例如：agent学习、agent编排、提示词技巧") +
      '</div>';
    }

    var footHtml = "";
    if (mode === "bookmark") {
      footHtml = '<div class="bm-pop-foot">' +
        '<button type="button" class="bm-remove-btn" id="bmPopRemoveBtn">' +
          '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14"/></svg>' +
          '<span>取消收藏</span>' +
        '</button>' +
      '</div>';
    }

    var existingInput = pop.querySelector("#bmPopInput");
    var hadFocus = existingInput && document.activeElement === existingInput;
    var caretPos = hadFocus ? existingInput.selectionStart : null;

    pop.innerHTML =
      '<div class="bm-pop-head">' +
        '<span class="bm-pop-title">' + esc(titleText) + '</span>' +
        '<button type="button" class="bm-pop-close" id="bmPopCloseBtn" aria-label="关闭">×</button>' +
      '</div>' +
      '<div class="bm-pop-input-wrap">' +
        '<input type="text" class="bm-pop-input" id="bmPopInput" placeholder="' + esc(placeholder) + '" value="' + esc(qRaw) + '" autocomplete="off" />' +
      '</div>' +
      '<div class="bm-pop-list">' + listHtml + '</div>' +
      footHtml;

    var closeBtn = pop.querySelector("#bmPopCloseBtn");
    if (closeBtn) closeBtn.addEventListener("click", closeEditor);

    var inputEl = pop.querySelector("#bmPopInput");
    if (inputEl) {
      if (hadFocus) {
        inputEl.focus();
        if (caretPos != null) {
          try { inputEl.setSelectionRange(caretPos, caretPos); } catch (e) {}
        }
      }
      inputEl.addEventListener("input", function (e) {
        if (!activePopState) return;
        activePopState.query = e.target.value;
        renderTagEditorPop();
      });
      inputEl.addEventListener("keydown", function (e) {
        if (e.key === "Escape") { closeEditor(); return; }
        if (e.key === "Enter" && mode !== "filter") {
          e.preventDefault();
          var parts = String(inputEl.value || "").split(/[,，]/).map(cleanTag).filter(Boolean);
          if (!parts.length) return;
          activePopState.query = "";
          if (mode === "bookmark") {
            saveBookmark(activePopState.article, { addTags: parts }).then(function () {
              renderTagEditorPop();
            });
          } else if (mode === "draft") {
            parts.forEach(function (t) {
              if (!activePopState.selectedTags.some(function (x) { return x.toLowerCase() === t.toLowerCase(); })) {
                activePopState.selectedTags.push(t);
              }
            });
            if (activePopState.onChange) activePopState.onChange(activePopState.selectedTags.slice());
            renderTagEditorPop();
          }
        }
      });
    }

    pop.querySelectorAll("[data-bm-create]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var name = btn.getAttribute("data-bm-create");
        if (!name || !activePopState) return;
        activePopState.query = "";
        if (mode === "bookmark") {
          saveBookmark(activePopState.article, { addTags: [name] }).then(function () {
            renderTagEditorPop();
          });
        } else if (mode === "draft") {
          if (!activePopState.selectedTags.some(function (x) { return x.toLowerCase() === name.toLowerCase(); })) {
            activePopState.selectedTags.push(name);
          }
          if (activePopState.onChange) activePopState.onChange(activePopState.selectedTags.slice());
          renderTagEditorPop();
        }
      });
    });

    pop.querySelectorAll("[data-bm-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var name = btn.getAttribute("data-bm-toggle");
        if (!name || !activePopState) return;
        var isOn = !!selectedMap[name.toLowerCase()];
        if (mode === "bookmark") {
          var opts = isOn ? { removeTags: [name] } : { addTags: [name] };
          saveBookmark(activePopState.article, opts).then(function () {
            renderTagEditorPop();
          });
        } else if (mode === "draft") {
          if (isOn) {
            activePopState.selectedTags = activePopState.selectedTags.filter(function (x) {
              return x.toLowerCase() !== name.toLowerCase();
            });
          } else {
            activePopState.selectedTags.push(name);
          }
          if (activePopState.onChange) activePopState.onChange(activePopState.selectedTags.slice());
          renderTagEditorPop();
        }
      });
    });

    pop.querySelectorAll("[data-bm-pick]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var name = btn.getAttribute("data-bm-pick");
        var cb = activePopState && activePopState.onSelect;
        closeEditor();
        if (cb && name) cb(name);
      });
    });

    var removeBtn = pop.querySelector("#bmPopRemoveBtn");
    if (removeBtn) {
      removeBtn.addEventListener("click", function () {
        var artUrl = activePopState && activePopState.article && activePopState.article.url;
        closeEditor();
        if (artUrl) removeBookmark(artUrl, { showUndo: true });
      });
    }

    positionPop(pop, activePopState.anchorEl);
  }

  function openEditor(article, anchorEl) {
    if (!article || !article.url) return;
    hideToast();
    var els = ensurePopEls();
    activePopState = {
      mode: "bookmark",
      article: article,
      anchorEl: anchorEl || null,
      query: ""
    };
    els.mask.classList.add("open");
    els.pop.classList.add("open");
    renderTagEditorPop();
    // Desktop: focus input for fast keyboard tagging; Mobile: don't force virtual keyboard open
    if (window.innerWidth > 720) {
      var inp = els.pop.querySelector("#bmPopInput");
      if (inp) setTimeout(function () { inp.focus(); }, 30);
    }
  }

  function openDraftPicker(anchorEl, opts) {
    opts = opts || {};
    var els = ensurePopEls();
    activePopState = {
      mode: "draft",
      selectedTags: Array.isArray(opts.selectedTags) ? opts.selectedTags.slice() : [],
      onChange: opts.onChange || null,
      anchorEl: anchorEl || null,
      query: ""
    };
    els.mask.classList.add("open");
    els.pop.classList.add("open");
    renderTagEditorPop();
    if (window.innerWidth > 720) {
      var inp = els.pop.querySelector("#bmPopInput");
      if (inp) setTimeout(function () { inp.focus(); }, 30);
    }
  }

  function openMoreTagsPicker(anchorEl, opts) {
    opts = opts || {};
    var els = ensurePopEls();
    activePopState = {
      mode: "filter",
      activeTag: opts.activeTag || "",
      onSelect: opts.onSelect || null,
      anchorEl: anchorEl || null,
      query: ""
    };
    els.mask.classList.add("open");
    els.pop.classList.add("open");
    renderTagEditorPop();
    if (window.innerWidth > 720) {
      var inp = els.pop.querySelector("#bmPopInput");
      if (inp) setTimeout(function () { inp.focus(); }, 30);
    }
  }

  function handleBookmarkClick(article, anchorEl) {
    if (!article || !article.url) return;
    if (isSaved(article.url)) {
      openEditor(article, anchorEl);
      return;
    }
    saveBookmark(article).then(function () {
      showToast("已收藏", [
        {
          label: "添加标签",
          primary: true,
          onClick: function () { openEditor(article, anchorEl); }
        },
        {
          label: "撤销",
          onClick: function () { removeBookmark(article.url, { showUndo: false }); }
        }
      ], 4200);
    });
  }

  window.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && activePopState) {
      closeEditor();
    }
  });
  window.addEventListener("resize", function () {
    if (activePopState) {
      var pop = document.getElementById("bmPop");
      if (pop) positionPop(pop, activePopState.anchorEl);
    }
  });

  hydrateCache();

  global.TopicBookmarks = {
    setApiBase: function (b) { apiBase = b || ""; },
    normalizeUrl: normalizeUrl,
    cleanTag: cleanTag,
    getState: function () { return state; },
    isSaved: isSaved,
    get: get,
    getTags: getTags,
    load: load,
    syncRevision: syncRevision,
    migrateLegacyIfNeeded: migrateLegacyIfNeeded,
    saveBookmark: saveBookmark,
    removeBookmark: removeBookmark,
    handleBookmarkClick: handleBookmarkClick,
    openEditor: openEditor,
    openDraftPicker: openDraftPicker,
    openMoreTagsPicker: openMoreTagsPicker,
    closeEditor: closeEditor,
    showToast: showToast,
    onChange: function (fn) {
      if (typeof fn === "function" && listeners.indexOf(fn) === -1) listeners.push(fn);
    }
  };
})(window);
