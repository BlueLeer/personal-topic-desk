/* ==========================================================================
   Personal Topic Desk — Lightweight Floating Multi-Note Markdown Scratchpad
   - Single-pane Typora-style Live Preview + Source toggle switch
   - Create new notes, switch via compact in-panel list, delete with confirm
   - Remembers last opened note across pages/reloads + cross-device /api/notes sync
   ========================================================================== */
(function (global) {
  "use strict";

  var ENABLED_KEY = "ai_hot_note_enabled";
  var LIVE_PREVIEW_KEY = "ai_hot_note_live_preview";
  var ACTIVE_ID_KEY = "ai_hot_note_active_id";
  var DATA_V2_KEY = "ai_hot_notes_v2";
  var DATA_V1_KEY = "ai_hot_note_v1";
  var LOCAL_DEBOUNCE_MS = 300;
  var SYNC_DEBOUNCE_MS = 1000;
  var MAX_BYTES = 128 * 1024;

  var PEN_SVG =
    '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M12 20h9"></path>' +
      '<path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"></path>' +
    '</svg>';

  function esc(s) {
    return String(s || "").replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function genNoteId() {
    if (global.crypto && typeof global.crypto.randomUUID === "function") {
      return "note-" + global.crypto.randomUUID().replace(/-/g, "").slice(0, 10);
    }
    return "note-" + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  }

  function utf8Bytes(str) {
    try { return new TextEncoder().encode(str).length; }
    catch (e) { return str.length * 2; }
  }

  function deriveNoteTitle(content) {
    var lines = String(content || "").split("\n");
    for (var i = 0; i < lines.length; i++) {
      var clean = lines[i]
        .replace(/^\s*(?:#{1,6}\s+|[-*+]\s+\[[ xX]\]\s+|[-*+]\s+|\d+\.\s+|>\s+)/, "")
        .replace(/[*_`~]/g, "")
        .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
        .trim();
      if (clean) return clean.length > 24 ? (clean.slice(0, 24) + "…") : clean;
    }
    return "空白便签";
  }

  function formatRelTime(iso) {
    if (!iso) return "";
    var ts = Date.parse(iso);
    if (!isFinite(ts)) return "";
    var diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
    if (diffSec < 60) return "刚刚";
    if (diffSec < 3600) return Math.floor(diffSec / 60) + "分前";
    if (diffSec < 86400) return Math.floor(diffSec / 3600) + "小时前";
    var d = new Date(ts);
    var m = String(d.getMonth() + 1).padStart(2, "0");
    var day = String(d.getDate()).padStart(2, "0");
    return m + "-" + day;
  }

  function loadScriptOnce(src) {
    return new Promise(function (resolve, reject) {
      var existing = document.querySelector('script[data-note-vendor="' + src + '"]');
      if (existing) {
        if (existing.getAttribute("data-loaded") === "1") return resolve();
        existing.addEventListener("load", function () { resolve(); }, { once: true });
        existing.addEventListener("error", function () { reject(new Error("load failed")); }, { once: true });
        return;
      }
      var s = document.createElement("script");
      s.src = src;
      s.async = true;
      s.setAttribute("data-note-vendor", src);
      s.onload = function () { s.setAttribute("data-loaded", "1"); resolve(); };
      s.onerror = function () { reject(new Error("load failed: " + src)); };
      document.head.appendChild(s);
    });
  }

  var vendorPromise = null;
  function ensureMarkdownVendors() {
    if (global.markdownit && global.DOMPurify) return Promise.resolve(true);
    if (!vendorPromise) {
      var tasks = [];
      if (!global.markdownit) tasks.push(loadScriptOnce("vendor/markdown-it.min.js"));
      if (!global.DOMPurify) tasks.push(loadScriptOnce("vendor/purify.min.js"));
      vendorPromise = Promise.all(tasks)
        .then(function () { return !!(global.markdownit && global.DOMPurify); })
        .catch(function () { vendorPromise = null; return false; });
    }
    return vendorPromise;
  }

  function readEnabledPref() {
    try { return localStorage.getItem(ENABLED_KEY) === "1"; } catch (e) { return false; }
  }
  function writeEnabledPref(val) {
    try { localStorage.setItem(ENABLED_KEY, val ? "1" : "0"); } catch (e) {}
  }
  function readLivePreviewPref() {
    try {
      var v = localStorage.getItem(LIVE_PREVIEW_KEY);
      return v === null ? true : v === "1";
    } catch (e) { return true; }
  }
  function writeLivePreviewPref(val) {
    try { localStorage.setItem(LIVE_PREVIEW_KEY, val ? "1" : "0"); } catch (e) {}
  }
  function readActiveIdPref() {
    try { return localStorage.getItem(ACTIVE_ID_KEY) || ""; } catch (e) { return ""; }
  }
  function writeActiveIdPref(id) {
    try { localStorage.setItem(ACTIVE_ID_KEY, id || ""); } catch (e) {}
  }

  function normalizeLocalNote(raw) {
    var now = new Date().toISOString();
    return {
      id: String((raw && raw.id) || genNoteId()),
      content: typeof (raw && raw.content) === "string" ? raw.content : "",
      baseRevision: Math.max(0, Number((raw && (raw.baseRevision !== undefined ? raw.baseRevision : raw.revision)) || 0)),
      dirty: !!(raw && raw.dirty),
      createdAt: String((raw && raw.createdAt) || (raw && raw.updatedAt) || now),
      updatedAt: String((raw && raw.updatedAt) || now)
    };
  }

  function readLocalStore() {
    try {
      var raw2 = localStorage.getItem(DATA_V2_KEY);
      if (raw2) {
        var d2 = JSON.parse(raw2);
        if (d2 && Array.isArray(d2.notes)) {
          return {
            schemaVersion: 2,
            storeRevision: Math.max(0, Number(d2.storeRevision || 0)),
            notes: d2.notes.map(normalizeLocalNote)
          };
        }
      }
      // Migrate legacy v1 single-note storage seamlessly
      var raw1 = localStorage.getItem(DATA_V1_KEY);
      if (raw1) {
        var d1 = JSON.parse(raw1);
        if (d1 && typeof d1 === "object" && (d1.content || Number(d1.baseRevision || 0) > 0)) {
          var migrated = {
            schemaVersion: 2,
            storeRevision: Math.max(0, Number(d1.baseRevision || 0)),
            notes: [normalizeLocalNote({
              id: "note-default",
              content: d1.content || "",
              baseRevision: d1.baseRevision || 0,
              dirty: !!d1.dirty,
              updatedAt: d1.updatedAt || new Date().toISOString()
            })]
          };
          localStorage.setItem(DATA_V2_KEY, JSON.stringify(migrated));
          return migrated;
        }
      }
    } catch (e) {}
    return { schemaVersion: 2, storeRevision: 0, notes: [] };
  }

  function writeLocalStore(storeRev, notes) {
    try {
      localStorage.setItem(DATA_V2_KEY, JSON.stringify({
        schemaVersion: 2,
        storeRevision: Math.max(0, Number(storeRev || 0)),
        notes: (notes || []).map(normalizeLocalNote)
      }));
      return true;
    } catch (e) { return false; }
  }

  function copyToClipboard(str) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(str);
    }
    return new Promise(function (resolve, reject) {
      try {
        var ta = document.createElement("textarea");
        ta.value = str;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
        resolve();
      } catch (e) { reject(e); }
    });
  }

  // ===== Typora Block Parser & Renderer =====
  function parseBlocks(mdText) {
    var src = String(mdText || "");
    if (!src) return [];
    var lines = src.split("\n");
    var blocks = [];
    var i = 0;
    while (i < lines.length) {
      var ln = lines[i];
      var fm = ln.match(/^\s*(`{3,}|~{3,})/);
      if (fm) {
        var fenceCh = fm[1][0];
        var fenceLen = fm[1].length;
        var buf = [ln];
        i++;
        while (i < lines.length) {
          buf.push(lines[i]);
          var closeRe = new RegExp("^\\s*" + (fenceCh === "`" ? "`" : "~") + "{" + fenceLen + ",}\\s*$");
          if (closeRe.test(lines[i])) { i++; break; }
          i++;
        }
        blocks.push({ type: "code", text: buf.join("\n") });
        continue;
      }
      if (
        ln.indexOf("|") !== -1 &&
        i + 1 < lines.length &&
        /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
      ) {
        var tBuf = [ln, lines[i + 1]];
        i += 2;
        while (i < lines.length && lines[i].trim() && lines[i].indexOf("|") !== -1) {
          tBuf.push(lines[i]);
          i++;
        }
        blocks.push({ type: "table", text: tBuf.join("\n") });
        continue;
      }
      blocks.push({ type: "line", text: ln });
      i++;
    }
    return blocks;
  }

  function blockInputStyleClass(text, type) {
    if (type === "code" || /^\s*(`{3,}|~{3,})/.test(text)) return "is-code";
    if (/^#\s+/.test(text)) return "is-h1";
    if (/^##\s+/.test(text)) return "is-h2";
    if (/^###\s+/.test(text)) return "is-h3";
    return "";
  }

  function isUnclosedFence(text) {
    var lines = String(text || "").split("\n");
    var m = lines[0] && lines[0].match(/^\s*(`{3,}|~{3,})/);
    if (!m) return false;
    var ch = m[1][0];
    var len = m[1].length;
    var closeRe = new RegExp("^\\s*" + (ch === "`" ? "`" : "~") + "{" + len + ",}\\s*$");
    for (var i = 1; i < lines.length; i++) {
      if (closeRe.test(lines[i])) return false;
    }
    return true;
  }

  function applySafeLinkPolicy(container) {
    container.querySelectorAll("a[href]").forEach(function (a) {
      var href = (a.getAttribute("href") || "").trim();
      if (!/^(https?:\/\/|mailto:|\/|article\.html|index\.html)/i.test(href)) {
        a.removeAttribute("href");
      } else if (/^https?:\/\//i.test(href)) {
        a.setAttribute("target", "_blank");
        a.setAttribute("rel", "noopener noreferrer");
      }
      a.addEventListener("click", function (e) { e.stopPropagation(); });
    });
  }

  var mdRenderer = null;
  function renderBlockHtml(rawText) {
    var text = String(rawText || "");
    if (!text.trim()) return "";
    if (global.markdownit && global.DOMPurify) {
      if (!mdRenderer) mdRenderer = global.markdownit({ html: false, linkify: true, breaks: true });
      var rawHtml = mdRenderer.render(text);
      return global.DOMPurify.sanitize(rawHtml, {
        ALLOWED_TAGS: [
          "h1", "h2", "h3", "h4", "h5", "h6",
          "p", "br", "hr", "strong", "b", "em", "i", "del", "s",
          "ul", "ol", "li", "blockquote", "code", "pre",
          "a", "table", "thead", "tbody", "tr", "th", "td"
        ],
        ALLOWED_ATTR: ["href", "title", "target", "rel"]
      });
    }
    return "<p>" + esc(text)
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>") + "</p>";
  }

  function autoSizeTextarea(ta) {
    if (!ta) return;
    ta.style.height = "0px";
    ta.style.height = Math.max(22, ta.scrollHeight) + "px";
  }

  // ===== Shared State =====
  var state = {
    inited: false,
    apiBase: "",
    page: "index",
    articleMeta: null,
    enabled: false,
    open: false,
    listOpen: false,
    livePreview: true,
    storeRevision: 0,
    notes: [],
    activeNoteId: "",
    blocks: [],
    activeBlockIdx: -1,
    syncing: false,
    conflict: null, // { noteId, current }
    pendingDelId: "",
    pendingDelUntil: 0,
    localTimer: null,
    syncTimer: null,
    pollTimer: null,
    listeners: []
  };

  var els = {
    fab: null,
    backdrop: null,
    panel: null,
    pickerBtn: null,
    pickerTitle: null,
    pickerCnt: null,
    newBtn: null,
    listPop: null,
    editor: null,
    typora: null,
    liveSwitch: null,
    status: null,
    conflict: null,
    insertBtn: null,
    copyBtn: null
  };

  function getNoteById(id) {
    for (var i = 0; i < state.notes.length; i++) {
      if (state.notes[i].id === id) return state.notes[i];
    }
    return null;
  }

  function ensureAtLeastOneNote() {
    if (!state.notes.length) {
      var now = new Date().toISOString();
      var fresh = {
        id: genNoteId(),
        content: "",
        baseRevision: 0,
        dirty: false,
        createdAt: now,
        updatedAt: now
      };
      state.notes.push(fresh);
      state.activeNoteId = fresh.id;
      writeActiveIdPref(fresh.id);
    }
    var cur = getNoteById(state.activeNoteId);
    if (!cur) {
      // Try last saved active ID, else pick most recent note
      var savedId = readActiveIdPref();
      cur = getNoteById(savedId) || state.notes[0];
      state.activeNoteId = cur.id;
      writeActiveIdPref(cur.id);
    }
    return cur;
  }

  function getActiveNote() {
    return ensureAtLeastOneNote();
  }

  function sortNotesDesc() {
    state.notes.sort(function (a, b) {
      return String(b.updatedAt || "").localeCompare(String(a.updatedAt || ""));
    });
  }

  function notifyEnabledChange() {
    state.listeners.forEach(function (fn) {
      try { fn(state.enabled); } catch (e) {}
    });
  }

  function setStatus(text, isErr) {
    if (!els.status) return;
    els.status.textContent = text;
    els.status.classList.toggle("is-err", !!isErr);
  }

  function updateHeaderUI() {
    var cur = getActiveNote();
    if (els.pickerTitle) els.pickerTitle.textContent = deriveNoteTitle(cur.content);
    if (els.pickerCnt) {
      els.pickerCnt.textContent = state.notes.length > 1 ? ("(" + state.notes.length + ")") : "";
    }
    if (els.pickerBtn) {
      els.pickerBtn.classList.toggle("is-open", state.listOpen);
      els.pickerBtn.setAttribute("aria-expanded", state.listOpen ? "true" : "false");
    }
  }

  function isMobileViewport() {
    return (global.innerWidth || 1280) <= 980;
  }

  function hasConflictingOverlay() {
    if (document.querySelector(".lb-mask.open, .modal-mask.open, .toc-sheet-mask.open, .bm-sheet-mask.open, .bm-pop.open, .task-pop.open")) {
      return true;
    }
    if (document.querySelector("#chatPanel.is-open.mode-sheet, #chatPanel.is-open.mode-drawer")) {
      return true;
    }
    return false;
  }

  function updateVisibility() {
    if (!els.fab || !els.panel) return;
    if (!state.enabled) {
      els.fab.classList.add("is-hidden");
      els.panel.classList.remove("open");
      if (els.backdrop) els.backdrop.classList.remove("open");
      return;
    }
    if (state.open && hasConflictingOverlay()) {
      closePanel();
    }
    var hideFab = state.open || hasConflictingOverlay();
    els.fab.classList.toggle("is-hidden", hideFab);
    var toastUp = !!document.querySelector(".bm-toast.open, .chat-toast.open");
    els.fab.classList.toggle("is-nudged", !hideFab && toastUp);
  }

  function syncActiveContentFromBlocks() {
    var cur = getActiveNote();
    cur.content = state.blocks.map(function (b) { return b.text; }).join("\n");
    if (els.editor && document.activeElement !== els.editor) {
      els.editor.value = cur.content;
    }
    updateHeaderUI();
  }

  function persistLocalNow() {
    clearTimeout(state.localTimer);
    state.localTimer = null;
    var cur = getActiveNote();
    if (utf8Bytes(cur.content) > MAX_BYTES) {
      setStatus("超出 128 KiB 上限，请精简", true);
      return false;
    }
    var ok = writeLocalStore(state.storeRevision, state.notes);
    if (!ok) {
      setStatus("本机存储失败", true);
      return false;
    }
    if (!state.syncing && !state.conflict) {
      setStatus(navigator.onLine === false ? "离线，已存本机" : "已存本机", false);
    }
    return true;
  }

  function scheduleServerSync(noteId) {
    var targetId = noteId || state.activeNoteId;
    clearTimeout(state.syncTimer);
    state.syncTimer = setTimeout(function () {
      state.syncTimer = null;
      syncNoteToServer(targetId, false);
    }, SYNC_DEBOUNCE_MS);
  }

  function markActiveDirty() {
    var cur = getActiveNote();
    cur.dirty = true;
    cur.updatedAt = new Date().toISOString();
    updateHeaderUI();
    clearTimeout(state.localTimer);
    state.localTimer = setTimeout(persistLocalNow, LOCAL_DEBOUNCE_MS);
    scheduleServerSync(cur.id);
  }

  // ===== Note List Dropdown =====
  function closeNoteList() {
    state.listOpen = false;
    state.pendingDelId = "";
    if (els.listPop) els.listPop.classList.remove("open");
    updateHeaderUI();
  }

  function renderNoteList() {
    if (!els.listPop) return;
    sortNotesDesc();
    var html =
      '<div class="note-list-head">' +
        '<span>全部便签（' + state.notes.length + '）</span>' +
        '<button type="button" class="note-list-create" id="noteListNewBtn">＋ 新建便签</button>' +
      '</div>' +
      '<div class="note-list-items">' +
        state.notes.map(function (n) {
          var active = n.id === state.activeNoteId;
          var isConfirm = state.pendingDelId === n.id && Date.now() < state.pendingDelUntil;
          return '<div class="note-list-item' + (active ? " is-active" : "") + '" data-note-pick="' + esc(n.id) + '">' +
            '<div class="note-list-main">' +
              '<span class="note-list-dot" aria-hidden="true"></span>' +
              '<span class="note-list-name">' + esc(deriveNoteTitle(n.content)) + '</span>' +
            '</div>' +
            '<div class="note-list-right">' +
              '<span class="note-list-time">' + esc(formatRelTime(n.updatedAt)) + '</span>' +
              '<button type="button" class="note-list-del' + (isConfirm ? " is-confirm" : "") + '" data-note-del="' + esc(n.id) + '" title="删除此便签">' + (isConfirm ? "确认" : "×") + '</button>' +
            '</div>' +
          '</div>';
        }).join("") +
      '</div>';
    els.listPop.innerHTML = html;

    var newBtn = els.listPop.querySelector("#noteListNewBtn");
    if (newBtn) {
      newBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        createAndSwitchNewNote();
      });
    }
    els.listPop.querySelectorAll("[data-note-pick]").forEach(function (row) {
      row.addEventListener("click", function (e) {
        if (e.target && e.target.closest("[data-note-del]")) return;
        e.stopPropagation();
        switchToNote(row.getAttribute("data-note-pick"));
      });
    });
    els.listPop.querySelectorAll("[data-note-del]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        var nid = btn.getAttribute("data-note-del");
        if (state.pendingDelId === nid && Date.now() < state.pendingDelUntil) {
          state.pendingDelId = "";
          deleteNoteById(nid);
        } else {
          state.pendingDelId = nid;
          state.pendingDelUntil = Date.now() + 3500;
          renderNoteList();
        }
      });
    });
  }

  function toggleNoteList() {
    if (state.listOpen) {
      closeNoteList();
    } else {
      state.listOpen = true;
      renderNoteList();
      if (els.listPop) els.listPop.classList.add("open");
      updateHeaderUI();
    }
  }

  function loadActiveNoteIntoUI(focusEmpty) {
    var cur = getActiveNote();
    updateHeaderUI();
    renderConflictUI();
    if (state.livePreview) {
      state.blocks = parseBlocks(cur.content);
      state.activeBlockIdx = (!cur.content.trim() || focusEmpty) ? 0 : -1;
      renderTypora(0);
    } else if (els.editor) {
      els.editor.value = cur.content;
      if (focusEmpty) {
        setTimeout(function () { try { els.editor.focus(); } catch (e) {} }, 20);
      }
    }
    setStatus(cur.dirty ? "已存本机" : "已保存", false);
  }

  function switchToNote(noteId) {
    closeNoteList();
    if (!noteId || noteId === state.activeNoteId) return;
    flushActiveNote();
    var target = getNoteById(noteId);
    if (!target) return;
    state.activeNoteId = target.id;
    writeActiveIdPref(target.id);
    if (state.conflict && state.conflict.noteId !== target.id) {
      state.conflict = null;
    }
    loadActiveNoteIntoUI(!target.content.trim());
  }

  async function createAndSwitchNewNote() {
    closeNoteList();
    flushActiveNote();

    // If current note is already completely empty and untouched, just reuse & focus it cleanly
    var cur = getActiveNote();
    if (!cur.content.trim() && cur.baseRevision === 0 && !cur.dirty) {
      loadActiveNoteIntoUI(true);
      setStatus("新建便签就绪", false);
      return;
    }

    var now = new Date().toISOString();
    var fresh = {
      id: genNoteId(),
      content: "",
      baseRevision: 0,
      dirty: false,
      createdAt: now,
      updatedAt: now
    };
    state.notes.unshift(fresh);
    state.activeNoteId = fresh.id;
    state.conflict = null;
    writeActiveIdPref(fresh.id);
    writeLocalStore(state.storeRevision, state.notes);
    loadActiveNoteIntoUI(true);
    setStatus("已新建便签", false);

    // Register on backend so other devices see it cleanly if user starts writing or switches
    try {
      var res = await fetch(state.apiBase + "/api/notes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: fresh.id, content: "" })
      });
      if (res.ok) {
        var data = await res.json();
        if (data && data.note) {
          fresh.baseRevision = Number(data.note.revision || 1);
          fresh.createdAt = data.note.createdAt || fresh.createdAt;
          fresh.updatedAt = data.note.updatedAt || fresh.updatedAt;
          state.storeRevision = Math.max(state.storeRevision, Number(data.revision || 0));
          writeLocalStore(state.storeRevision, state.notes);
        }
      }
    } catch (e) {}
  }

  async function deleteNoteById(noteId) {
    var target = getNoteById(noteId);
    if (!target) return;
    state.notes = state.notes.filter(function (n) { return n.id !== noteId; });
    if (state.conflict && state.conflict.noteId === noteId) state.conflict = null;
    if (state.activeNoteId === noteId) {
      state.activeNoteId = state.notes.length ? state.notes[0].id : "";
    }
    ensureAtLeastOneNote();
    writeLocalStore(state.storeRevision, state.notes);
    loadActiveNoteIntoUI(!getActiveNote().content.trim());
    if (state.listOpen) renderNoteList();

    try {
      var res = await fetch(state.apiBase + "/api/notes/" + encodeURIComponent(noteId), { method: "DELETE" });
      if (res.ok) {
        var data = await res.json();
        if (data && typeof data.revision === "number") {
          state.storeRevision = Math.max(state.storeRevision, data.revision);
          writeLocalStore(state.storeRevision, state.notes);
        }
      }
    } catch (e) {}
  }

  // ===== Conflict Handling =====
  function renderConflictUI() {
    if (!els.conflict) return;
    if (!state.conflict || state.conflict.noteId !== state.activeNoteId) {
      els.conflict.classList.remove("open");
      els.conflict.innerHTML = "";
      return;
    }
    els.conflict.classList.add("open");
    els.conflict.innerHTML =
      '<div>其他设备也修改了这条便签，避免互相覆盖请选择：</div>' +
      '<div class="note-conflict-acts">' +
        '<button type="button" class="note-cf-btn primary" data-cf-act="merge">合并保留</button>' +
        '<button type="button" class="note-cf-btn" data-cf-act="local">保留本机</button>' +
        '<button type="button" class="note-cf-btn" data-cf-act="remote">使用另一版本</button>' +
      '</div>';
    els.conflict.querySelectorAll("[data-cf-act]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        resolveConflict(btn.getAttribute("data-cf-act"));
      });
    });
  }

  function resolveConflict(choice) {
    if (!state.conflict) return;
    var cf = state.conflict;
    var remote = cf.current;
    var note = getNoteById(cf.noteId);
    state.conflict = null;
    renderConflictUI();
    if (!note) return;

    if (choice === "remote") {
      note.content = remote.content || "";
      note.baseRevision = Number(remote.revision || 0);
      note.updatedAt = remote.updatedAt || note.updatedAt;
      note.dirty = false;
      writeLocalStore(state.storeRevision, state.notes);
      if (note.id === state.activeNoteId) loadActiveNoteIntoUI(false);
      setStatus("已切换为最新版本", false);
      return;
    }

    if (choice === "merge") {
      var loc = note.content.trim();
      var rem = String(remote.content || "").trim();
      note.content = (loc && rem && loc !== rem) ? (loc + "\n\n---\n\n" + rem) : (loc || rem);
      note.baseRevision = Number(remote.revision || 0);
      note.dirty = true;
      note.updatedAt = new Date().toISOString();
      writeLocalStore(state.storeRevision, state.notes);
      if (note.id === state.activeNoteId) loadActiveNoteIntoUI(false);
      syncNoteToServer(note.id, true);
      return;
    }

    note.baseRevision = Number(remote.revision || 0);
    note.dirty = true;
    writeLocalStore(state.storeRevision, state.notes);
    syncNoteToServer(note.id, true);
  }

  // ===== Single-Pane Typora Live Preview Renderer & Block Editor =====
  function focusBlock(idx, cursorPos) {
    if (idx < 0 || idx >= state.blocks.length) {
      state.activeBlockIdx = -1;
      renderTypora();
      return;
    }
    state.activeBlockIdx = idx;
    renderTypora(cursorPos);
  }

  function commitActiveBlockAndReparse(targetIdx, cursorPos) {
    syncActiveContentFromBlocks();
    var cur = getActiveNote();
    state.blocks = parseBlocks(cur.content);
    if (typeof targetIdx === "number") {
      if (targetIdx >= state.blocks.length) targetIdx = state.blocks.length - 1;
      state.activeBlockIdx = targetIdx;
    } else {
      state.activeBlockIdx = -1;
    }
    renderTypora(cursorPos);
  }

  function handleBlockKeydown(e, idx, ta) {
    if (e.isComposing || e.keyCode === 229) return;
    var mod = e.metaKey || e.ctrlKey;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      if (state.listOpen) closeNoteList();
      else closePanel();
      return;
    }
    if (mod && e.key.toLowerCase() === "s") {
      e.preventDefault();
      e.stopPropagation();
      getActiveNote().dirty = true;
      persistLocalNow();
      syncNoteToServer(state.activeNoteId, false);
      return;
    }
    if (mod && e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation();
      if (state.blocks[idx] && (state.blocks[idx].type === "code" || state.blocks[idx].type === "table")) {
        state.blocks.splice(idx + 1, 0, { type: "line", text: "" });
        syncActiveContentFromBlocks();
        markActiveDirty();
        focusBlock(idx + 1, 0);
      } else {
        setLivePreview(false);
      }
      return;
    }
    if (mod && (e.key.toLowerCase() === "b" || e.key.toLowerCase() === "i")) {
      e.preventDefault();
      e.stopPropagation();
      var wrap = e.key.toLowerCase() === "b" ? "**" : "*";
      var s = ta.selectionStart;
      var en = ta.selectionEnd;
      var v = ta.value;
      var sel = v.slice(s, en);
      ta.value = v.slice(0, s) + wrap + sel + wrap + v.slice(en);
      if (sel) ta.setSelectionRange(s + wrap.length, en + wrap.length);
      else ta.setSelectionRange(s + wrap.length, s + wrap.length);
      state.blocks[idx].text = ta.value;
      autoSizeTextarea(ta);
      syncActiveContentFromBlocks();
      markActiveDirty();
      return;
    }
    if (e.key === "Tab") {
      e.preventDefault();
      var sp = ta.selectionStart;
      var ep = ta.selectionEnd;
      var tv = ta.value;
      var ls = tv.lastIndexOf("\n", sp - 1) + 1;
      if (e.shiftKey) {
        if (tv.slice(ls, ls + 2) === "  ") {
          ta.value = tv.slice(0, ls) + tv.slice(ls + 2);
          ta.setSelectionRange(Math.max(ls, sp - 2), Math.max(ls, ep - 2));
        }
      } else {
        ta.value = tv.slice(0, ls) + "  " + tv.slice(ls);
        ta.setSelectionRange(sp + 2, ep + 2);
      }
      state.blocks[idx].text = ta.value;
      autoSizeTextarea(ta);
      syncActiveContentFromBlocks();
      markActiveDirty();
      return;
    }
    if (e.key === "Backspace" && ta.selectionStart === 0 && ta.selectionEnd === 0 && idx > 0) {
      e.preventDefault();
      var prevBlk = state.blocks[idx - 1];
      var curText = ta.value;
      var joinPos = prevBlk.text.length;
      if (prevBlk.type === "code" || prevBlk.type === "table") {
        if (!curText) {
          state.blocks.splice(idx, 1);
          syncActiveContentFromBlocks();
          markActiveDirty();
        }
        focusBlock(idx - 1, joinPos);
        return;
      }
      prevBlk.text = prevBlk.text + curText;
      state.blocks.splice(idx, 1);
      syncActiveContentFromBlocks();
      markActiveDirty();
      focusBlock(idx - 1, joinPos);
      return;
    }
    if (e.key === "ArrowUp" && !e.shiftKey && ta.selectionStart === 0 && ta.selectionEnd === 0 && idx > 0) {
      e.preventDefault();
      commitActiveBlockAndReparse(idx - 1, state.blocks[idx - 1].text.length);
      return;
    }
    if (e.key === "ArrowDown" && !e.shiftKey && ta.selectionStart === ta.value.length && ta.selectionEnd === ta.value.length) {
      if (idx + 1 < state.blocks.length) {
        e.preventDefault();
        commitActiveBlockAndReparse(idx + 1, 0);
      }
      return;
    }
    if (e.key === "Enter" && !e.shiftKey && !mod && !e.altKey) {
      var val = ta.value;
      var pos = ta.selectionStart;
      var endPos = ta.selectionEnd;

      if (isUnclosedFence(val) || state.blocks[idx].type === "code" || state.blocks[idx].type === "table") {
        if (!isUnclosedFence(val) && pos === val.length && endPos === val.length) {
          e.preventDefault();
          state.blocks[idx].text = val;
          state.blocks.splice(idx + 1, 0, { type: "line", text: "" });
          syncActiveContentFromBlocks();
          markActiveDirty();
          focusBlock(idx + 1, 0);
        }
        return;
      }

      e.preventDefault();
      var before = val.slice(0, pos);
      var after = val.slice(endPos);

      var mTask = before.match(/^(\s*[-*+]\s+)\[[ xX]\]\s+(.*)$/);
      var mBullet = !mTask ? before.match(/^(\s*[-*+]\s+)(.*)$/) : null;
      var mNum = (!mTask && !mBullet) ? before.match(/^(\s*)(\d+)(\.\s+)(.*)$/) : null;
      var mQuote = (!mTask && !mBullet && !mNum) ? before.match(/^(\s*>\s+)(.*)$/) : null;

      if (
        !after.trim() &&
        ((mTask && !mTask[2].trim()) ||
          (mBullet && !mBullet[2].trim()) ||
          (mNum && !mNum[4].trim()) ||
          (mQuote && !mQuote[2].trim()))
      ) {
        state.blocks[idx].text = "";
        ta.value = "";
        autoSizeTextarea(ta);
        syncActiveContentFromBlocks();
        markActiveDirty();
        return;
      }

      var nextPrefix = "";
      if (mTask) nextPrefix = mTask[1] + "[ ] ";
      else if (mBullet) nextPrefix = mBullet[1];
      else if (mNum) nextPrefix = mNum[1] + (parseInt(mNum[2], 10) + 1) + mNum[3];
      else if (mQuote) nextPrefix = mQuote[1];

      state.blocks[idx].text = before;
      state.blocks.splice(idx + 1, 0, { type: "line", text: nextPrefix + after });
      syncActiveContentFromBlocks();
      markActiveDirty();
      commitActiveBlockAndReparse(idx + 1, nextPrefix.length);
    }
  }

  function renderTypora(cursorPos) {
    if (!els.typora || !state.livePreview) return;
    var prevScroll = els.typora.scrollTop;
    els.typora.innerHTML = "";

    if (!state.blocks.length) {
      state.blocks = [{ type: "line", text: "" }];
      state.activeBlockIdx = 0;
    }

    var activeTextarea = null;

    state.blocks.forEach(function (blk, idx) {
      var row = document.createElement("div");
      row.className = "note-blk";
      row.setAttribute("data-blk-idx", String(idx));

      if (idx === state.activeBlockIdx) {
        row.classList.add("is-editing");
        var ta = document.createElement("textarea");
        ta.className = "note-blk-input " + blockInputStyleClass(blk.text, blk.type);
        ta.rows = 1;
        ta.value = blk.text;
        if (state.blocks.length === 1 && !blk.text) {
          ta.placeholder = "随手记下想法、选题或待办…\n输入 # 标题、**加粗**、- [ ] 待办，回车即刻渲染";
        }
        ta.addEventListener("input", function () {
          blk.text = ta.value;
          ta.className = "note-blk-input " + blockInputStyleClass(blk.text, blk.type);
          autoSizeTextarea(ta);
          syncActiveContentFromBlocks();
          markActiveDirty();
        });
        ta.addEventListener("keydown", function (e) { handleBlockKeydown(e, idx, ta); });
        ta.addEventListener("paste", function () {
          setTimeout(function () {
            if (ta.value.indexOf("\n") !== -1 && !isUnclosedFence(ta.value)) {
              blk.text = ta.value;
              syncActiveContentFromBlocks();
              markActiveDirty();
              state.blocks = parseBlocks(getActiveNote().content);
              state.activeBlockIdx = Math.min(state.blocks.length - 1, idx);
              renderTypora(state.blocks[state.activeBlockIdx].text.length);
            }
          }, 0);
        });
        ta.addEventListener("blur", function () {
          setTimeout(function () {
            if (!state.open || !state.livePreview) return;
            if (document.activeElement && els.typora && els.typora.contains(document.activeElement)) return;
            if (state.activeBlockIdx === idx) {
              if (state.blocks.length === 1 && !state.blocks[0].text) return;
              commitActiveBlockAndReparse(-1);
            }
          }, 60);
        });
        row.appendChild(ta);
        activeTextarea = ta;
      } else {
        if (!blk.text.trim()) {
          row.classList.add("is-blank");
        } else {
          var view = document.createElement("div");
          view.className = "note-blk-view";
          view.innerHTML = renderBlockHtml(blk.text);
          applySafeLinkPolicy(view);

          var taskMatch = blk.text.match(/^(\s*[-*+]\s+)\[([ xX])\](\s+.*)$/);
          if (taskMatch) {
            var li = view.querySelector("li");
            if (li) {
              var firstChild = li.firstChild;
              var targetNode = (firstChild && firstChild.nodeType === 1 && firstChild.tagName === "P")
                ? firstChild.firstChild
                : firstChild;
              if (targetNode && targetNode.nodeType === 3) {
                var m = targetNode.nodeValue.match(/^\[([ xX])\]\s+/);
                if (m) {
                  var isDone = m[1].toLowerCase() === "x";
                  targetNode.nodeValue = targetNode.nodeValue.slice(m[0].length);
                  li.classList.add("note-task-item");
                  if (isDone) li.classList.add("is-done");
                  var txtWrap = document.createElement("span");
                  txtWrap.className = "note-task-txt";
                  while (li.firstChild) txtWrap.appendChild(li.firstChild);

                  var cb = document.createElement("input");
                  cb.type = "checkbox";
                  cb.className = "note-task-cb";
                  cb.checked = isDone;
                  cb.setAttribute("aria-label", "切换待办完成状态");
                  cb.addEventListener("click", function (e) { e.stopPropagation(); });
                  cb.addEventListener("change", function (e) {
                    e.stopPropagation();
                    blk.text = blk.text.replace(/^(\s*[-*+]\s+)\[([ xX])\](\s+.*)$/, function (_, pre, mark, rest) {
                      return pre + (mark.toLowerCase() === "x" ? "[ ]" : "[x]") + rest;
                    });
                    syncActiveContentFromBlocks();
                    markActiveDirty();
                    renderTypora();
                  });
                  li.appendChild(cb);
                  li.appendChild(txtWrap);
                }
              }
            }
          }
          row.appendChild(view);
        }

        row.addEventListener("click", function (e) {
          if (e.target && (e.target.tagName === "A" || e.target.tagName === "INPUT")) return;
          e.stopPropagation();
          closeNoteList();
          focusBlock(idx, blk.text.length);
        });
      }

      els.typora.appendChild(row);
    });

    var lastBlk = state.blocks[state.blocks.length - 1];
    if (lastBlk && lastBlk.text.trim() && state.activeBlockIdx !== state.blocks.length - 1) {
      var ghostRow = document.createElement("div");
      ghostRow.className = "note-ghost-row";
      var ghostTa = document.createElement("textarea");
      ghostTa.className = "note-blk-input";
      ghostTa.rows = 1;
      ghostTa.placeholder = "继续记录…";
      ghostTa.addEventListener("input", function () {
        if (!ghostTa.value) return;
        var v = ghostTa.value;
        var parsed = parseBlocks(v);
        if (parsed.length > 1) {
          state.blocks = state.blocks.concat(parsed);
          syncActiveContentFromBlocks();
          markActiveDirty();
          focusBlock(state.blocks.length - 1, state.blocks[state.blocks.length - 1].text.length);
        } else {
          state.blocks.push({ type: "line", text: v });
          syncActiveContentFromBlocks();
          markActiveDirty();
          focusBlock(state.blocks.length - 1, v.length);
        }
      });
      ghostTa.addEventListener("keydown", function (e) {
        if (e.key === "Escape") { e.preventDefault(); closePanel(); }
        else if (e.key === "ArrowUp" && !ghostTa.value && state.blocks.length) {
          e.preventDefault();
          var prevI = state.blocks.length - 1;
          focusBlock(prevI, state.blocks[prevI].text.length);
        }
      });
      ghostRow.appendChild(ghostTa);
      els.typora.appendChild(ghostRow);
    }

    if (activeTextarea) {
      autoSizeTextarea(activeTextarea);
      try {
        activeTextarea.focus({ preventScroll: true });
        var cPos = typeof cursorPos === "number"
          ? Math.max(0, Math.min(activeTextarea.value.length, cursorPos))
          : activeTextarea.value.length;
        activeTextarea.setSelectionRange(cPos, cPos);
      } catch (e) {}
    }

    els.typora.scrollTop = prevScroll;
    if (activeTextarea) {
      try { activeTextarea.scrollIntoView({ block: "nearest" }); } catch (e) {}
    }
  }

  function setLivePreview(on, persist) {
    var next = !!on;
    if (persist !== false) writeLivePreviewPref(next);
    var cur = getActiveNote();
    if (state.livePreview && !next) {
      syncActiveContentFromBlocks();
      state.activeBlockIdx = -1;
    } else if (!state.livePreview && next) {
      if (els.editor) cur.content = els.editor.value;
      state.blocks = parseBlocks(cur.content);
      state.activeBlockIdx = cur.content.trim() ? -1 : 0;
    }
    state.livePreview = next;
    if (els.panel) els.panel.classList.toggle("is-live", state.livePreview);
    if (els.liveSwitch) els.liveSwitch.setAttribute("aria-checked", state.livePreview ? "true" : "false");

    if (state.open) {
      if (state.livePreview) {
        renderTypora();
        ensureMarkdownVendors().then(function (ok) {
          if (ok && state.open && state.livePreview) renderTypora();
        });
      } else if (els.editor) {
        els.editor.value = cur.content;
        els.editor.focus();
      }
    }
  }

  // ===== Multi-Note Server Sync =====
  async function fetchNotesFromServer() {
    if (!state.enabled) return;
    if (location.protocol === "file:" && !state.apiBase) return;
    try {
      var res = await fetch(state.apiBase + "/api/notes", { cache: "no-store" });
      if (!res.ok) return;
      var data = await res.json();
      var srvRev = Math.max(0, Number(data.revision || 0));
      var srvNotes = Array.isArray(data.notes) ? data.notes : [];

      var localById = {};
      state.notes.forEach(function (n) { localById[n.id] = n; });
      var srvById = {};
      srvNotes.forEach(function (sn) { srvById[sn.id] = sn; });

      var merged = [];
      var activeChanged = false;
      var dirtyToUpload = [];

      // 1. Process all server notes
      srvNotes.forEach(function (sn) {
        var ln = localById[sn.id];
        if (!ln) {
          merged.push(normalizeLocalNote({
            id: sn.id,
            content: sn.content || "",
            baseRevision: sn.revision || 1,
            dirty: false,
            createdAt: sn.createdAt,
            updatedAt: sn.updatedAt
          }));
        } else if (ln.content === (sn.content || "")) {
          ln.baseRevision = Number(sn.revision || ln.baseRevision);
          ln.updatedAt = sn.updatedAt || ln.updatedAt;
          ln.dirty = false;
          merged.push(ln);
        } else if (!ln.dirty) {
          ln.content = sn.content || "";
          ln.baseRevision = Number(sn.revision || 0);
          ln.updatedAt = sn.updatedAt || ln.updatedAt;
          if (ln.id === state.activeNoteId) activeChanged = true;
          merged.push(ln);
        } else if (Number(sn.revision || 0) > ln.baseRevision) {
          // Real cross-device conflict on this specific note
          merged.push(ln);
          if (ln.id === state.activeNoteId) {
            state.conflict = { noteId: ln.id, current: sn };
          }
        } else {
          merged.push(ln);
          dirtyToUpload.push(ln.id);
        }
      });

      // 2. Preserve local-only notes that haven't synced yet (or brand-new unsaved empty note if active)
      state.notes.forEach(function (ln) {
        if (srvById[ln.id]) return;
        if (ln.dirty || (ln.baseRevision === 0 && ln.content.trim())) {
          ln.dirty = true;
          merged.push(ln);
          dirtyToUpload.push(ln.id);
        } else if (ln.id === state.activeNoteId && ln.baseRevision === 0 && !ln.content.trim()) {
          // Keep current brand-new blank note user just created
          merged.push(ln);
        }
      });

      state.notes = merged;
      sortNotesDesc();
      state.storeRevision = Math.max(state.storeRevision, srvRev);
      var prevActive = state.activeNoteId;
      ensureAtLeastOneNote();
      if (state.activeNoteId !== prevActive) activeChanged = true;

      writeLocalStore(state.storeRevision, state.notes);
      updateHeaderUI();
      renderConflictUI();

      if (activeChanged && state.open) {
        loadActiveNoteIntoUI(false);
      }
      if (state.listOpen) renderNoteList();

      if (state.conflict && state.conflict.noteId === state.activeNoteId) {
        setStatus("发现跨端冲突", true);
      } else if (dirtyToUpload.length) {
        dirtyToUpload.forEach(function (nid) { syncNoteToServer(nid, false); });
      } else {
        setStatus("已保存", false);
      }
    } catch (e) {
      if (getActiveNote().dirty) setStatus("离线，已存本机", false);
    }
  }

  async function syncNoteToServer(noteId, force) {
    if (!state.enabled) return;
    var note = getNoteById(noteId || state.activeNoteId);
    if (!note) return;
    if (!note.dirty && !force) return;
    if (state.conflict && state.conflict.noteId === note.id && !force) return;
    if (state.syncing) return;
    if (utf8Bytes(note.content) > MAX_BYTES) {
      setStatus("超出 128 KiB 上限，无法同步", true);
      return;
    }

    var snapContent = note.content;
    var snapBaseRev = note.baseRevision;
    state.syncing = true;
    if (note.id === state.activeNoteId) setStatus("同步中…", false);

    try {
      var res = await fetch(state.apiBase + "/api/notes/" + encodeURIComponent(note.id), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          content: snapContent,
          baseRevision: snapBaseRev,
          force: !!force
        })
      });
      var data = await res.json();
      if (res.status === 409 && data && data.current) {
        state.conflict = { noteId: note.id, current: data.current };
        if (note.id === state.activeNoteId) {
          renderConflictUI();
          setStatus("发现跨端冲突", true);
        }
        return;
      }
      if (!res.ok) throw new Error((data && data.error) || ("HTTP " + res.status));
      if (data && data.note) {
        note.baseRevision = Number(data.note.revision || note.baseRevision);
        note.updatedAt = String(data.note.updatedAt || note.updatedAt);
      }
      if (data && typeof data.revision === "number") {
        state.storeRevision = Math.max(state.storeRevision, data.revision);
      }
      if (state.conflict && state.conflict.noteId === note.id) {
        state.conflict = null;
        renderConflictUI();
      }
      if (note.content === snapContent) {
        note.dirty = false;
        writeLocalStore(state.storeRevision, state.notes);
        if (note.id === state.activeNoteId) setStatus("已保存", false);
      } else {
        writeLocalStore(state.storeRevision, state.notes);
        scheduleServerSync(note.id);
      }
      if (state.listOpen) renderNoteList();
    } catch (e) {
      if (note.id === state.activeNoteId) {
        setStatus(navigator.onLine === false ? "离线，已存本机" : "已存本机（同步稍后重试）", false);
      }
    } finally {
      state.syncing = false;
    }
  }

  function flushActiveNote() {
    if (!state.enabled) return;
    var cur = getActiveNote();
    if (state.livePreview && state.open) syncActiveContentFromBlocks();
    else if (!state.livePreview && els.editor && state.open) cur.content = els.editor.value;
    if (cur.dirty) {
      persistLocalNow();
      syncNoteToServer(cur.id, false);
    }
  }

  // ===== Source Mode Handlers =====
  function onSourceInput() {
    if (!els.editor) return;
    getActiveNote().content = els.editor.value;
    markActiveDirty();
  }

  function handleSourceKeydown(e) {
    if (e.isComposing || e.keyCode === 229) return;
    var ta = els.editor;
    if (!ta) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      if (state.listOpen) closeNoteList();
      else closePanel();
      return;
    }
    var mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === "s") {
      e.preventDefault();
      e.stopPropagation();
      getActiveNote().dirty = true;
      persistLocalNow();
      syncNoteToServer(state.activeNoteId, false);
      return;
    }
    if (mod && e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation();
      setLivePreview(true);
      return;
    }
    if (mod && (e.key.toLowerCase() === "b" || e.key.toLowerCase() === "i")) {
      e.preventDefault();
      e.stopPropagation();
      var wrap = e.key.toLowerCase() === "b" ? "**" : "*";
      var start = ta.selectionStart;
      var end = ta.selectionEnd;
      var val = ta.value;
      var sel = val.slice(start, end);
      ta.value = val.slice(0, start) + wrap + sel + wrap + val.slice(end);
      if (sel) ta.setSelectionRange(start + wrap.length, end + wrap.length);
      else ta.setSelectionRange(start + wrap.length, start + wrap.length);
      onSourceInput();
      return;
    }
    if (e.key === "Tab") {
      e.preventDefault();
      var sp = ta.selectionStart;
      var ep = ta.selectionEnd;
      var v = ta.value;
      var ls = v.lastIndexOf("\n", sp - 1) + 1;
      if (e.shiftKey) {
        if (v.slice(ls, ls + 2) === "  ") {
          ta.value = v.slice(0, ls) + v.slice(ls + 2);
          ta.setSelectionRange(Math.max(ls, sp - 2), Math.max(ls, ep - 2));
          onSourceInput();
        }
      } else {
        ta.value = v.slice(0, ls) + "  " + v.slice(ls);
        ta.setSelectionRange(sp + 2, ep + 2);
        onSourceInput();
      }
      return;
    }
    if (e.key === "Enter" && !e.shiftKey && !mod && !e.altKey) {
      var pos = ta.selectionStart;
      if (pos !== ta.selectionEnd) return;
      var text = ta.value;
      var lStart = text.lastIndexOf("\n", pos - 1) + 1;
      var curLine = text.slice(lStart, pos);
      var mTask = curLine.match(/^(\s*[-*+]\s+)\[[ xX]\]\s+(.*)$/);
      var mBullet = !mTask ? curLine.match(/^(\s*[-*+]\s+)(.*)$/) : null;
      var mNum = (!mTask && !mBullet) ? curLine.match(/^(\s*)(\d+)(\.\s+)(.*)$/) : null;
      var mQuote = (!mTask && !mBullet && !mNum) ? curLine.match(/^(\s*>\s+)(.*)$/) : null;
      var nextPrefix = "";
      var isEmpty = false;
      if (mTask) { isEmpty = !mTask[2].trim(); nextPrefix = mTask[1] + "[ ] "; }
      else if (mBullet) { isEmpty = !mBullet[2].trim(); nextPrefix = mBullet[1]; }
      else if (mNum) { isEmpty = !mNum[4].trim(); nextPrefix = mNum[1] + (parseInt(mNum[2], 10) + 1) + mNum[3]; }
      else if (mQuote) { isEmpty = !mQuote[2].trim(); nextPrefix = mQuote[1]; }
      else return;
      e.preventDefault();
      if (isEmpty) {
        ta.value = text.slice(0, lStart) + text.slice(pos);
        ta.setSelectionRange(lStart, lStart);
      } else {
        var ins = "\n" + nextPrefix;
        ta.value = text.slice(0, pos) + ins + text.slice(pos);
        ta.setSelectionRange(pos + ins.length, pos + ins.length);
      }
      onSourceInput();
    }
  }

  function insertArticleLink() {
    if (!state.articleMeta || !state.articleMeta.url) return;
    closeNoteList();
    var title = String(state.articleMeta.title || state.articleMeta.url).replace(/[\[\]]/g, "");
    var linkMd = "[" + title + "](" + state.articleMeta.url + ")";

    if (state.livePreview) {
      if (state.blocks.length === 1 && !state.blocks[0].text.trim()) {
        state.blocks[0].text = linkMd;
        state.blocks.push({ type: "line", text: "" });
        state.activeBlockIdx = 1;
      } else if (state.activeBlockIdx >= 0 && state.blocks[state.activeBlockIdx]) {
        var cur = state.blocks[state.activeBlockIdx].text;
        state.blocks[state.activeBlockIdx].text = cur ? (cur + " " + linkMd) : linkMd;
        state.blocks.splice(state.activeBlockIdx + 1, 0, { type: "line", text: "" });
        state.activeBlockIdx = state.activeBlockIdx + 1;
      } else {
        state.blocks.push({ type: "line", text: linkMd });
        state.blocks.push({ type: "line", text: "" });
        state.activeBlockIdx = state.blocks.length - 1;
      }
      syncActiveContentFromBlocks();
      markActiveDirty();
      renderTypora(0);
      return;
    }

    var ta = els.editor;
    if (!ta) return;
    var start = typeof ta.selectionStart === "number" ? ta.selectionStart : ta.value.length;
    var end = typeof ta.selectionEnd === "number" ? ta.selectionEnd : ta.value.length;
    var before = ta.value.slice(0, start);
    var after = ta.value.slice(end);
    var lead = before && !before.endsWith("\n") && !before.endsWith(" ") ? "\n" : "";
    var ins = lead + linkMd + "\n";
    ta.value = before + ins + after;
    ta.focus();
    ta.setSelectionRange(start + ins.length, start + ins.length);
    onSourceInput();
  }

  // ===== Open / Close Panel =====
  function openPanel() {
    if (!state.enabled || !els.panel) return;
    // Always restore last opened note ID (cross-tab/cross-page aware!)
    var lastId = readActiveIdPref();
    if (lastId && getNoteById(lastId)) {
      state.activeNoteId = lastId;
    }
    ensureAtLeastOneNote();

    state.open = true;
    closeNoteList();
    els.panel.classList.add("open");
    els.panel.classList.toggle("is-live", state.livePreview);
    if (els.backdrop && isMobileViewport()) els.backdrop.classList.add("open");
    if (els.fab) els.fab.setAttribute("aria-expanded", "true");
    updateVisibility();

    var cur = getActiveNote();
    loadActiveNoteIntoUI(!cur.content.trim());
    if (state.livePreview) {
      ensureMarkdownVendors().then(function (ok) {
        if (ok && state.open && state.livePreview) renderTypora();
      });
    }

    fetchNotesFromServer();

    if (state.page === "article") {
      clearInterval(state.pollTimer);
      state.pollTimer = setInterval(function () {
        if (state.open && document.visibilityState === "visible" && !getActiveNote().dirty) {
          fetchNotesFromServer();
        }
      }, 12000);
    }
  }

  function closePanel() {
    if (!state.open) return;
    closeNoteList();
    flushActiveNote();
    state.open = false;
    state.activeBlockIdx = -1;
    clearInterval(state.pollTimer);
    state.pollTimer = null;
    if (els.panel) els.panel.classList.remove("open");
    if (els.backdrop) els.backdrop.classList.remove("open");
    if (els.fab) els.fab.setAttribute("aria-expanded", "false");
    updateVisibility();
  }

  // ===== Mount DOM =====
  function mountDom() {
    if (els.fab) return;
    var posCls = state.page === "article" ? "pos-left" : "pos-right";

    var fab = document.createElement("button");
    fab.type = "button";
    fab.className = "note-fab " + posCls + " is-hidden";
    fab.setAttribute("aria-label", "打开网页便签");
    fab.setAttribute("aria-expanded", "false");
    fab.title = "网页便签（Markdown）";
    fab.innerHTML = PEN_SVG;
    fab.addEventListener("click", function (e) {
      e.stopPropagation();
      if (state.open) closePanel();
      else openPanel();
    });
    document.body.appendChild(fab);

    var backdrop = document.createElement("div");
    backdrop.className = "note-backdrop";
    backdrop.addEventListener("click", closePanel);
    document.body.appendChild(backdrop);

    var panel = document.createElement("section");
    panel.className = "note-panel " + posCls;
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Markdown 网页便签");
    panel.innerHTML =
      '<div class="note-head">' +
        '<div class="note-head-left">' +
          '<button type="button" class="note-picker-btn" id="notePickerBtn" title="切换便签" aria-expanded="false">' +
            '<span class="note-picker-title" id="notePickerTitle">便签</span>' +
            '<span class="note-picker-cnt" id="notePickerCnt"></span>' +
            '<span class="note-picker-caret" aria-hidden="true">▾</span>' +
          '</button>' +
          '<button type="button" class="note-new-btn" id="noteNewBtn" title="新建便签" aria-label="新建便签">＋</button>' +
        '</div>' +
        '<div class="note-head-actions">' +
          '<label class="note-live-toggle" title="实时预览 Markdown 排版，关闭切为源码 (⌘/Ctrl+Enter)">' +
            '<span class="note-live-lbl">实时预览</span>' +
            '<button type="button" class="note-switch is-sm" id="noteLiveSwitch" role="switch" aria-checked="true" aria-label="开启或关闭实时预览"></button>' +
          '</label>' +
          '<button type="button" class="note-act-btn" id="noteCopyBtn" title="复制 Markdown 原文">复制</button>' +
          '<button type="button" class="note-act-btn" id="noteCloseBtn" title="收起便签 (Esc)">收起</button>' +
        '</div>' +
      '</div>' +
      '<div class="note-list-pop" id="noteListPop" role="listbox" aria-label="便签列表"></div>' +
      '<div class="note-conflict" id="noteConflict"></div>' +
      '<div class="note-body">' +
        '<textarea class="note-editor" id="noteEditor" placeholder="Markdown 源码模式…&#10;支持 # 标题、**加粗**、- [ ] 待办清单"></textarea>' +
        '<div class="note-typora" id="noteTypora"></div>' +
      '</div>' +
      '<div class="note-foot">' +
        '<span class="note-status" id="noteStatus">已保存</span>' +
        '<button type="button" class="note-insert-btn" id="noteInsertLinkBtn" style="display:none;">＋ 插入本文链接</button>' +
      '</div>';
    document.body.appendChild(panel);

    els.fab = fab;
    els.backdrop = backdrop;
    els.panel = panel;
    els.pickerBtn = panel.querySelector("#notePickerBtn");
    els.pickerTitle = panel.querySelector("#notePickerTitle");
    els.pickerCnt = panel.querySelector("#notePickerCnt");
    els.newBtn = panel.querySelector("#noteNewBtn");
    els.listPop = panel.querySelector("#noteListPop");
    els.editor = panel.querySelector("#noteEditor");
    els.typora = panel.querySelector("#noteTypora");
    els.liveSwitch = panel.querySelector("#noteLiveSwitch");
    els.status = panel.querySelector("#noteStatus");
    els.conflict = panel.querySelector("#noteConflict");
    els.insertBtn = panel.querySelector("#noteInsertLinkBtn");
    els.copyBtn = panel.querySelector("#noteCopyBtn");

    els.pickerBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      toggleNoteList();
    });
    els.newBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      createAndSwitchNewNote();
    });
    els.liveSwitch.addEventListener("click", function (e) {
      e.preventDefault();
      closeNoteList();
      setLivePreview(!state.livePreview);
    });
    panel.querySelector("#noteCloseBtn").addEventListener("click", closePanel);
    els.copyBtn.addEventListener("click", function () {
      if (state.livePreview) syncActiveContentFromBlocks();
      var txt = getActiveNote().content;
      if (!txt) return;
      copyToClipboard(txt).then(function () {
        els.copyBtn.textContent = "已复制";
        els.copyBtn.classList.add("is-ok");
        setTimeout(function () {
          els.copyBtn.textContent = "复制";
          els.copyBtn.classList.remove("is-ok");
        }, 1400);
      }).catch(function () {});
    });
    els.insertBtn.addEventListener("click", insertArticleLink);
    els.editor.addEventListener("input", onSourceInput);
    els.editor.addEventListener("keydown", handleSourceKeydown);

    panel.addEventListener("click", function (e) {
      if (state.listOpen && !els.listPop.contains(e.target) && !els.pickerBtn.contains(e.target)) {
        closeNoteList();
      }
    });

    els.typora.addEventListener("click", function (e) {
      if (e.target !== els.typora) return;
      closeNoteList();
      if (!state.blocks.length) {
        state.blocks.push({ type: "line", text: "" });
        focusBlock(0, 0);
        return;
      }
      var last = state.blocks[state.blocks.length - 1];
      if (!last.text.trim()) {
        focusBlock(state.blocks.length - 1, 0);
      } else {
        state.blocks.push({ type: "line", text: "" });
        syncActiveContentFromBlocks();
        focusBlock(state.blocks.length - 1, 0);
      }
    });

    if (state.articleMeta && state.articleMeta.url) {
      els.insertBtn.style.display = "inline-flex";
    }
  }

  function bindGlobalListeners() {
    try {
      var mo = new MutationObserver(function () {
        if (state.enabled) updateVisibility();
      });
      mo.observe(document.body, { attributes: true, subtree: true, attributeFilter: ["class"] });
    } catch (e) {}

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && state.open) {
        if (state.listOpen) {
          e.preventDefault();
          e.stopPropagation();
          closeNoteList();
        } else if (els.panel && els.panel.contains(document.activeElement)) {
          e.preventDefault();
          e.stopPropagation();
          closePanel();
        }
      }
    }, true);

    window.addEventListener("storage", function (e) {
      if (e.key === ENABLED_KEY) {
        var nextOn = readEnabledPref();
        if (nextOn !== state.enabled) {
          state.enabled = nextOn;
          if (!nextOn) closePanel();
          updateVisibility();
          notifyEnabledChange();
          if (nextOn) fetchNotesFromServer();
        }
      } else if (e.key === LIVE_PREVIEW_KEY) {
        setLivePreview(readLivePreviewPref(), false);
      } else if (e.key === ACTIVE_ID_KEY && state.enabled) {
        var nextId = readActiveIdPref();
        if (nextId && nextId !== state.activeNoteId && getNoteById(nextId) && !state.open) {
          state.activeNoteId = nextId;
          updateHeaderUI();
        }
      } else if (e.key === DATA_V2_KEY && state.enabled) {
        var st = readLocalStore();
        state.storeRevision = Math.max(state.storeRevision, st.storeRevision);
        if (!getActiveNote().dirty) {
          state.notes = st.notes;
          ensureAtLeastOneNote();
          updateHeaderUI();
          if (state.open && state.activeBlockIdx === -1) loadActiveNoteIntoUI(false);
          if (state.listOpen) renderNoteList();
        }
      }
    });

    document.addEventListener("visibilitychange", function () {
      if (!state.enabled) return;
      if (document.visibilityState === "hidden") {
        flushActiveNote();
      } else if (document.visibilityState === "visible") {
        var nextOn = readEnabledPref();
        if (nextOn !== state.enabled) {
          state.enabled = nextOn;
          updateVisibility();
          notifyEnabledChange();
        }
        if (state.enabled && !getActiveNote().dirty) fetchNotesFromServer();
      }
    });
    window.addEventListener("pagehide", flushActiveNote);
    window.addEventListener("pageshow", function () {
      var nextOn = readEnabledPref();
      if (nextOn !== state.enabled) {
        state.enabled = nextOn;
        if (!nextOn) closePanel();
        updateVisibility();
        notifyEnabledChange();
      }
      if (state.enabled) {
        var st = readLocalStore();
        if (!getActiveNote().dirty) {
          state.notes = st.notes;
          state.storeRevision = Math.max(state.storeRevision, st.storeRevision);
          var lastId = readActiveIdPref();
          if (lastId && getNoteById(lastId)) state.activeNoteId = lastId;
          ensureAtLeastOneNote();
          updateHeaderUI();
          if (state.open) loadActiveNoteIntoUI(false);
        }
        fetchNotesFromServer();
      }
    });
    window.addEventListener("online", function () {
      if (!state.enabled) return;
      if (getActiveNote().dirty) syncNoteToServer(state.activeNoteId, false);
      else fetchNotesFromServer();
    });

    if (global.visualViewport) {
      global.visualViewport.addEventListener("resize", function () {
        if (!state.open || !els.panel || !isMobileViewport()) return;
        var h = Math.max(220, Math.floor(global.visualViewport.height - 24));
        els.panel.style.maxHeight = h + "px";
      });
    }
  }

  function init(opts) {
    opts = opts || {};
    state.apiBase = opts.apiBase || "";
    state.page = opts.page === "article" ? "article" : "index";
    if (opts.articleMeta) state.articleMeta = opts.articleMeta;

    var local = readLocalStore();
    state.storeRevision = local.storeRevision;
    state.notes = local.notes;
    state.activeNoteId = readActiveIdPref();
    ensureAtLeastOneNote();

    state.enabled = readEnabledPref();
    state.livePreview = readLivePreviewPref();

    if (!state.inited) {
      state.inited = true;
      mountDom();
      bindGlobalListeners();
    } else if (els.insertBtn && state.articleMeta && state.articleMeta.url) {
      els.insertBtn.style.display = "inline-flex";
    }
    setLivePreview(state.livePreview, false);
    updateHeaderUI();
    updateVisibility();
    notifyEnabledChange();
    if (state.enabled) {
      fetchNotesFromServer();
    }
  }

  function setArticleMeta(meta) {
    state.articleMeta = meta && meta.url ? { title: meta.title || meta.url, url: meta.url } : null;
    if (els.insertBtn) {
      els.insertBtn.style.display = state.articleMeta ? "inline-flex" : "none";
    }
  }

  function setEnabled(val) {
    var next = !!val;
    writeEnabledPref(next);
    if (next === state.enabled) {
      notifyEnabledChange();
      return;
    }
    state.enabled = next;
    if (!next) closePanel();
    else fetchNotesFromServer();
    updateVisibility();
    notifyEnabledChange();
  }

  function syncRevision(noteRev) {
    if (!state.enabled) return;
    var r = Number(noteRev || 0);
    if (r > state.storeRevision) {
      fetchNotesFromServer();
    }
  }

  global.TopicNote = {
    init: init,
    setArticleMeta: setArticleMeta,
    isEnabled: function () { return state.enabled; },
    setEnabled: setEnabled,
    onChange: function (fn) { if (typeof fn === "function") state.listeners.push(fn); },
    open: openPanel,
    close: closePanel,
    flush: flushActiveNote,
    syncRevision: syncRevision
  };
})(window);
