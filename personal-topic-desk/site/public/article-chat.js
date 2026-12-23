/* ==========================================================================
   Personal Topic Desk — Article Companion AI Chat Frontend (Vanilla JS)
   Supports Codex CLI & Antigravity (agy CLI), full-article & paragraph/selection
   Q&A, adaptive right-rail dock / drawer / mobile bottom sheet, SSE streaming,
   paragraph jump-back, concise replies with local folding + one-click deep-dive.
   ========================================================================== */
(function (global) {
  "use strict";

  var MAX_QUOTE_CHARS = 3000;
  var WIDE_DOCK_MIN_W = 1280;
  var MOBILE_MAX_W = 980;
  var CHAT_DOCK_DEFAULT_W = 348;

  function esc(s) {
    return String(s || "").replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function genReqId() {
    if (global.crypto && typeof global.crypto.randomUUID === "function") {
      return "req-" + global.crypto.randomUUID().replace(/-/g, "").slice(0, 16);
    }
    return "req-" + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
  }

  function renderSafeMiniMarkdown(raw) {
    var text = String(raw || "").trim();
    if (!text) return "";
    var html = "";
    if (global.markdownit) {
      try {
        var md = global.markdownit({ html: false, linkify: false, breaks: true });
        html = md.render(text);
      } catch (e) {
        html = "<p>" + esc(text).replace(/\n/g, "<br>") + "</p>";
      }
    } else {
      html = "<p>" + esc(text).replace(/\n{2,}/g, "</p><p>").replace(/\n/g, "<br>") + "</p>";
    }
    if (global.DOMPurify && typeof global.DOMPurify.sanitize === "function") {
      return global.DOMPurify.sanitize(html, {
        ALLOWED_TAGS: ["p", "br", "strong", "b", "em", "i", "code", "ul", "ol", "li"],
        ALLOWED_ATTR: []
      });
    }
    return "<p>" + esc(text).replace(/\n/g, "<br>") + "</p>";
  }

  function compactText(s, maxLen) {
    var clean = String(s || "").replace(/\s+/g, " ").trim();
    if (clean.length <= maxLen) return clean;
    return clean.slice(0, maxLen).trim() + "…";
  }

  function initArticleChat(opts) {
    opts = opts || {};
    var apiBase = opts.apiBase || "";
    var proseEl = document.getElementById("artProse");
    var rightRail = document.getElementById("rightRail");
    var panelEl = document.getElementById("chatPanel");
    var entryBtn = document.getElementById("chatEntryBtn");
    var mChatBtn = document.getElementById("mChatBtn");
    var backdropEl = document.getElementById("chatSheetBackdrop");
    if (!proseEl || !panelEl || !rightRail) return null;

    // Runtime state
    var state = {
      open: false,
      mode: "dock", // "dock" | "drawer" | "sheet"
      expanded: false,
      pickingPara: false,
      resolved: false,
      loading: false,
      article: null,
      conversation: null,
      messages: [],
      hasMore: false,
      totalCount: 0,
      engines: {
        codex: { id: "codex", label: "Codex", shortLabel: "codex", available: false },
        agy: { id: "agy", label: "Antigravity", shortLabel: "agy", available: false }
      },
      engine: "codex",
      activeRun: null,
      liveText: "",
      lastError: null, // { message, code, engine, question, scope, anchor, answerStyle }
      anchor: null, // { kind, quote, heading, prefix, suffix, contextBefore, contextAfter, blockIndex }
      pendingSelection: null,
      clearConfirmUntil: 0,
      es: null,
      savedRightRailW: null,
      anchorCycleByBlk: {}
    };

    try {
      var prefEng = localStorage.getItem("ai_hot_chat_engine");
      if (prefEng === "agy" || prefEng === "codex") state.engine = prefEng;
    } catch (e) {}

    // Tag readable blocks inside #artProse for paragraph hover + jump-back
    var readableBlocks = [];
    function indexProseBlocks() {
      readableBlocks = [];
      var selector = "p, blockquote, li, pre, .md-callout, .md-quoted-post";
      var nodes = Array.prototype.slice.call(proseEl.querySelectorAll(selector));
      nodes.forEach(function (el) {
        if (el.closest(".md-img-note, .md-code-head, .md-catalog-index")) return;
        // Skip nested <p> inside blockquote/li/callout if parent is already indexed
        if (el.tagName === "P" && el.parentElement && el.parentElement.closest("blockquote, li, .md-callout, .md-quoted-post")) return;
        var txt = (el.textContent || "").replace(/\s+/g, " ").trim();
        if (txt.length < 12) return;
        var idx = readableBlocks.length;
        el.setAttribute("data-chat-blk", String(idx));
        readableBlocks.push(el);
      });
    }
    indexProseBlocks();

    function findNearestHeading(node) {
      if (!node) return "";
      var el = node.nodeType === 1 ? node : node.parentElement;
      if (!el) return "";
      var headings = Array.prototype.slice.call(proseEl.querySelectorAll("h2, h3, h4"));
      var best = "";
      for (var i = 0; i < headings.length; i++) {
        var h = headings[i];
        if (h.closest(".md-img-note, .md-subtitle-card, .md-quoted-post")) continue;
        var pos = h.compareDocumentPosition(el);
        if (pos & 4) {
          best = (h.textContent || "").trim();
        } else {
          break;
        }
      }
      return best;
    }

    function getNeighborText(blkIdx, delta) {
      var target = readableBlocks[blkIdx + delta];
      if (!target) return "";
      return (target.textContent || "").replace(/\s+/g, " ").trim().slice(0, 700);
    }

    function buildBlockAnchor(el) {
      var idx = parseInt(el.getAttribute("data-chat-blk") || "-1", 10);
      var text = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (!text) return null;
      if (text.length > MAX_QUOTE_CHARS) {
        showToast("该段落超过 " + MAX_QUOTE_CHARS + " 字，请划选其中局部句子提问");
        text = text.slice(0, MAX_QUOTE_CHARS);
      }
      return {
        kind: "paragraph",
        quote: text,
        heading: findNearestHeading(el),
        prefix: idx >= 0 ? getNeighborText(idx, -1).slice(-80) : "",
        suffix: idx >= 0 ? getNeighborText(idx, 1).slice(0, 80) : "",
        contextBefore: idx >= 0 ? getNeighborText(idx, -1) : "",
        contextAfter: idx >= 0 ? getNeighborText(idx, 1) : "",
        blockIndex: idx >= 0 ? idx : null
      };
    }

    function captureCurrentSelection() {
      var sel = global.getSelection ? global.getSelection() : null;
      if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
      var range = sel.getRangeAt(0);
      if (!proseEl.contains(range.commonAncestorContainer)) return null;
      var elCheck = range.commonAncestorContainer.nodeType === 1
        ? range.commonAncestorContainer
        : range.commonAncestorContainer.parentElement;
      if (elCheck && elCheck.closest(".md-code-head, .md-catalog-search, button")) return null;
      var text = sel.toString().replace(/\s+/g, " ").trim();
      if (text.length < 2) return null;
      var startEl = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
      var blkEl = startEl ? startEl.closest("[data-chat-blk]") : null;
      var blkIdx = blkEl ? parseInt(blkEl.getAttribute("data-chat-blk") || "-1", 10) : -1;
      var blkText = blkEl ? (blkEl.textContent || "").replace(/\s+/g, " ").trim() : "";
      var prefix = "";
      var suffix = "";
      if (blkText) {
        var pos = blkText.indexOf(text.slice(0, 32));
        if (pos > 0) prefix = blkText.slice(Math.max(0, pos - 60), pos);
        if (pos >= 0) suffix = blkText.slice(pos + text.length, pos + text.length + 60);
      }
      var rect = range.getBoundingClientRect();
      return {
        anchor: {
          kind: "selection",
          quote: text,
          heading: findNearestHeading(startEl),
          prefix: prefix,
          suffix: suffix,
          contextBefore: blkIdx >= 0 ? getNeighborText(blkIdx, -1) : "",
          contextAfter: blkIdx >= 0 ? getNeighborText(blkIdx, 1) : "",
          blockIndex: blkIdx >= 0 ? blkIdx : null
        },
        rect: rect
      };
    }

    // Create floating UI helpers (selection pill, desktop paragraph pin, mobile pick banner, toast)
    var selPop = document.createElement("div");
    selPop.className = "chat-sel-pop";
    selPop.innerHTML =
      '<button type="button" class="chat-sel-btn" data-sel-act="ask">问 AI</button>' +
      '<span class="chat-sel-div" aria-hidden="true"></span>' +
      '<button type="button" class="chat-sel-btn" data-sel-act="explain">解释这段</button>';
    document.body.appendChild(selPop);

    var paraPin = document.createElement("button");
    paraPin.type = "button";
    paraPin.className = "chat-para-pin";
    paraPin.title = "针对这段向 AI 提问";
    paraPin.textContent = "问这段";
    document.body.appendChild(paraPin);

    var pickBanner = document.createElement("div");
    pickBanner.className = "chat-pick-banner";
    pickBanner.innerHTML =
      '<span>轻点文章中任意一段即可引用</span>' +
      '<button type="button" class="chat-pick-cancel" id="chatPickCancel">取消</button>';
    document.body.appendChild(pickBanner);

    var toastEl = document.createElement("div");
    toastEl.className = "chat-toast";
    document.body.appendChild(toastEl);
    var toastTimer = null;
    function showToast(msg) {
      toastEl.textContent = msg;
      toastEl.classList.add("open");
      clearTimeout(toastTimer);
      toastTimer = setTimeout(function () { toastEl.classList.remove("open"); }, 2600);
    }

    var articleMainEl = proseEl.closest(".article-main") || proseEl.parentElement;
    var anchorsLayer = document.createElement("div");
    anchorsLayer.className = "chat-anchors-layer";
    anchorsLayer.setAttribute("aria-label", "段落提问标记");
    if (articleMainEl) articleMainEl.appendChild(anchorsLayer);

    // Build inner DOM of #chatPanel once
    panelEl.innerHTML =
      '<div class="chat-sheet-handle" id="chatSheetHandle" title="展开或收起高度"></div>' +
      '<div class="chat-head">' +
        '<div class="chat-head-left">' +
          '<span class="chat-head-title">AI 伴读</span>' +
          '<div class="chat-eng-seg" role="group" aria-label="切换 AI 引擎">' +
            '<button type="button" class="chat-eng-btn" data-chat-eng="codex">Codex</button>' +
            '<button type="button" class="chat-eng-btn" data-chat-eng="agy">agy</button>' +
          '</div>' +
        '</div>' +
        '<div class="chat-head-actions">' +
          '<button type="button" class="chat-icon-btn chat-expand-btn" id="chatExpandBtn" title="加宽/还原面板" aria-label="加宽或还原面板">⤢</button>' +
          '<button type="button" class="chat-icon-btn" id="chatClearBtn" title="清空本篇对话" aria-label="清空本篇对话">清空</button>' +
          '<button type="button" class="chat-icon-btn chat-collapse-btn" id="chatCloseBtn" title="收起伴读面板" aria-label="收起伴读面板"><span>收起</span><span class="chat-collapse-ico" aria-hidden="true">›</span></button>' +
        '</div>' +
      '</div>' +
      '<div class="chat-body" id="chatBody"></div>' +
      '<div class="chat-foot">' +
        '<div class="chat-quote-bar" id="chatQuoteBar">' +
          '<span class="chat-quote-bar-txt" id="chatQuoteBarTxt" title="点击定位原文"></span>' +
          '<button type="button" class="chat-quote-clear" id="chatQuoteClear" aria-label="取消引用">×</button>' +
        '</div>' +
        '<div class="chat-input-box">' +
          '<textarea class="chat-textarea" id="chatInput" rows="1" placeholder="问本文不懂的地方…"></textarea>' +
          '<button type="button" class="chat-send-btn" id="chatSendBtn">发送</button>' +
        '</div>' +
        '<div class="chat-foot-meta">' +
          '<span id="chatScopeHint">当前范围：全文</span>' +
          '<button type="button" class="chat-pick-para-btn" id="chatPickParaBtn">选一段</button>' +
        '</div>' +
      '</div>';

    var chatBody = document.getElementById("chatBody");
    var chatInput = document.getElementById("chatInput");
    var chatSendBtn = document.getElementById("chatSendBtn");
    var chatClearBtn = document.getElementById("chatClearBtn");
    var chatCloseBtn = document.getElementById("chatCloseBtn");
    var chatExpandBtn = document.getElementById("chatExpandBtn");
    var chatSheetHandle = document.getElementById("chatSheetHandle");
    var chatQuoteBar = document.getElementById("chatQuoteBar");
    var chatQuoteBarTxt = document.getElementById("chatQuoteBarTxt");
    var chatQuoteClear = document.getElementById("chatQuoteClear");
    var chatScopeHint = document.getElementById("chatScopeHint");
    var chatPickParaBtn = document.getElementById("chatPickParaBtn");

    function computeMode() {
      var w = global.innerWidth || 1280;
      if (w <= MOBILE_MAX_W) return "sheet";
      if (w >= WIDE_DOCK_MIN_W) return "dock";
      return "drawer";
    }

    function applyDockWidth() {
      var shell = document.getElementById("readerShell");
      var shellW = shell ? shell.getBoundingClientRect().width : global.innerWidth;
      var maxSafe = Math.max(280, Math.min(460, Math.floor(shellW - 840)));
      var targetW = state.expanded ? Math.min(440, maxSafe) : CHAT_DOCK_DEFAULT_W;
      if (!state.expanded) {
        try {
          var sw = parseInt(localStorage.getItem("ai_hot_chat_rail_w") || "", 10);
          if (sw >= 280 && sw <= 440) targetW = sw;
        } catch (e) {}
      }
      document.documentElement.style.setProperty("--right-rail-w", Math.min(targetW, maxSafe) + "px");
    }

    function updateExpandBtnUI() {
      if (!chatExpandBtn) return;
      chatExpandBtn.textContent = state.expanded ? "⤡" : "⤢";
      chatExpandBtn.title = state.mode === "sheet"
        ? (state.expanded ? "还原半屏高度" : "展开至更高")
        : (state.expanded ? "还原标准宽度" : "加宽聊天面板");
      var ico = chatCloseBtn ? chatCloseBtn.querySelector(".chat-collapse-ico") : null;
      if (ico) ico.textContent = state.mode === "sheet" ? "⌄" : "›";
    }

    function applyLayoutMode() {
      var nextMode = computeMode();
      state.mode = nextMode;
      panelEl.classList.remove("mode-dock", "mode-drawer", "mode-sheet");
      panelEl.classList.add("mode-" + nextMode);
      panelEl.classList.toggle("is-expanded", !!state.expanded);
      updateExpandBtnUI();

      if (!state.open) {
        panelEl.classList.remove("is-open");
        rightRail.classList.remove("is-chat-docked");
        if (entryBtn) entryBtn.setAttribute("aria-expanded", "false");
        if (backdropEl) backdropEl.classList.remove("open");
        if (state.savedRightRailW) {
          document.documentElement.style.setProperty("--right-rail-w", state.savedRightRailW);
          state.savedRightRailW = null;
        }
        scheduleSyncAnchors();
        return;
      }

      panelEl.classList.add("is-open");
      if (entryBtn) entryBtn.setAttribute("aria-expanded", "true");
      if (nextMode === "dock") {
        if (backdropEl) backdropEl.classList.remove("open");
        if (!rightRail.classList.contains("is-chat-docked")) {
          var curW = getComputedStyle(document.documentElement).getPropertyValue("--right-rail-w").trim() || "244px";
          state.savedRightRailW = curW;
        }
        applyDockWidth();
        rightRail.classList.add("is-chat-docked");
      } else if (nextMode === "drawer") {
        rightRail.classList.remove("is-chat-docked");
        if (state.savedRightRailW) {
          document.documentElement.style.setProperty("--right-rail-w", state.savedRightRailW);
          state.savedRightRailW = null;
        }
        if (backdropEl) backdropEl.classList.remove("open");
      } else {
        rightRail.classList.remove("is-chat-docked");
        if (backdropEl) backdropEl.classList.add("open");
      }
      scheduleSyncAnchors();
    }

    function updateEntryBadges() {
      var hasHist = state.totalCount > 0 || state.messages.length > 0;
      var busy = !!(state.activeRun && (state.activeRun.status === "queued" || state.activeRun.status === "running"));
      if (entryBtn) {
        entryBtn.classList.toggle("has-history", hasHist);
        entryBtn.classList.toggle("is-busy", busy);
        var eLbl = entryBtn.querySelector(".chat-entry-label");
        if (eLbl) eLbl.textContent = busy ? "回答中…" : "AI 伴读";
        var bdg = entryBtn.querySelector(".chat-entry-count");
        if (bdg) {
          var turns = Math.ceil((state.totalCount || state.messages.length) / 2);
          bdg.textContent = turns > 0 ? (turns + " 轮") : "";
        }
      }
      if (mChatBtn) {
        mChatBtn.classList.toggle("has-history", hasHist);
        mChatBtn.classList.toggle("is-busy", busy);
        mChatBtn.classList.toggle("has-selection", !!state.pendingSelection);
        var lbl = mChatBtn.querySelector(".m-chat-lbl");
        if (lbl) lbl.textContent = state.pendingSelection ? "问选中" : (busy ? "回答中" : "问 AI");
      }
    }

    function updateEngineUI() {
      var busy = !!(state.activeRun && (state.activeRun.status === "queued" || state.activeRun.status === "running"));
      panelEl.querySelectorAll("[data-chat-eng]").forEach(function (btn) {
        var eng = btn.getAttribute("data-chat-eng");
        var info = state.engines[eng];
        var avail = !!(info && info.available);
        btn.disabled = !avail || busy;
        btn.classList.toggle("on", state.engine === eng && avail);
        btn.title = avail ? ("使用 " + info.label) : ("本机未检测到 " + eng + " CLI");
      });
    }

    function updateQuoteUI() {
      if (state.anchor && state.anchor.quote) {
        var prefix = state.anchor.kind === "selection" ? "选中" : "本段";
        chatQuoteBarTxt.textContent = prefix + " · 「" + compactText(state.anchor.quote, 36) + "」";
        chatQuoteBar.classList.add("visible");
        chatScopeHint.textContent = "范围：" + prefix + "（" + state.anchor.quote.length + " 字）";
      } else {
        chatQuoteBar.classList.remove("visible");
        chatScopeHint.textContent = (state.article && !state.article.hasFullText)
          ? "范围：文章导读（尚无全文译文）"
          : "范围：全文";
      }
    }

    function updateComposerUI() {
      var busy = !!(state.activeRun && (state.activeRun.status === "queued" || state.activeRun.status === "running"));
      if (busy) {
        chatSendBtn.textContent = "停止";
        chatSendBtn.classList.add("is-stop");
        chatSendBtn.disabled = false;
      } else {
        chatSendBtn.textContent = "发送";
        chatSendBtn.classList.remove("is-stop");
        var hasAvail = !!(state.engines[state.engine] && state.engines[state.engine].available);
        chatSendBtn.disabled = !hasAvail;
      }
      updateEngineUI();
    }

    function autoResizeInput() {
      chatInput.style.height = "auto";
      chatInput.style.height = Math.min(96, Math.max(22, chatInput.scrollHeight)) + "px";
    }

    function scrollBodyToBottom() {
      chatBody.scrollTop = chatBody.scrollHeight;
    }

    function findBlockForAnchor(anchor) {
      if (!anchor || !anchor.quote) return null;
      var sameVer = !!(state.article && anchor.articleHash && anchor.articleHash === state.article.articleHash);
      var quoteNorm = String(anchor.quote).replace(/\s+/g, " ").trim();
      var probe = quoteNorm.slice(0, 36);

      if (sameVer && typeof anchor.blockIndex === "number" && readableBlocks[anchor.blockIndex]) {
        var cand = readableBlocks[anchor.blockIndex];
        var ct = (cand.textContent || "").replace(/\s+/g, " ").trim();
        if (!probe || ct.indexOf(probe.slice(0, 18)) !== -1) {
          return cand;
        }
      }
      if (probe) {
        var hits = readableBlocks.filter(function (el) {
          var ct = (el.textContent || "").replace(/\s+/g, " ").trim();
          return ct.indexOf(probe) !== -1 || (probe.length > 16 && ct.indexOf(probe.slice(0, 16)) !== -1);
        });
        if (hits.length === 1) return hits[0];
        if (hits.length > 1) {
          var pref = String(anchor.prefix || "").trim();
          var heading = String(anchor.heading || "").trim();
          var refined = hits.filter(function (el) {
            var ct = (el.textContent || "").replace(/\s+/g, " ").trim();
            return (pref && ct.indexOf(pref.slice(-16)) !== -1) || (heading && findNearestHeading(el) === heading);
          });
          if (refined.length === 1) return refined[0];
          return hits[0];
        }
      }
      return null;
    }

    function scrollToChatTurn(turnId) {
      if (!turnId) return;
      var uEl = chatBody.querySelector('.chat-msg.is-user[data-turn-id="' + turnId + '"]');
      var aEl = chatBody.querySelector('.chat-msg.is-assistant[data-turn-id="' + turnId + '"]');
      var target = uEl || aEl;
      if (!target) return;
      target.scrollIntoView({ behavior: "smooth", block: "start" });
      [uEl, aEl].forEach(function (el) {
        if (!el) return;
        el.classList.remove("chat-msg-flash");
        void el.offsetWidth;
        el.classList.add("chat-msg-flash");
        setTimeout(function () { el.classList.remove("chat-msg-flash"); }, 2100);
      });
    }

    var anchorSyncRaf = 0;
    function scheduleSyncAnchors() {
      if (anchorSyncRaf) cancelAnimationFrame(anchorSyncRaf);
      anchorSyncRaf = requestAnimationFrame(function () {
        anchorSyncRaf = 0;
        syncParagraphAnchors();
      });
    }

    function syncParagraphAnchors() {
      if (!articleMainEl) return;
      // Clear previous desktop overlay pins & mobile inline pills
      anchorsLayer.innerHTML = "";
      Array.prototype.slice.call(proseEl.querySelectorAll(".chat-mobile-anchor")).forEach(function (el) {
        el.remove();
      });
      readableBlocks.forEach(function (blk) {
        var host = blk.tagName === "PRE" ? (blk.closest(".md-code-wrap") || blk) : blk;
        host.classList.remove("has-chat-anchor-blk");
      });

      // Group anchored user questions by matched prose block
      var groups = [];
      var byBlkIdx = {};
      var activeTurnId = state.activeRun ? state.activeRun.turnId : "";
      state.messages.forEach(function (m) {
        if (m.role !== "user" || !m.anchor || !m.anchor.quote) return;
        if (m.status && m.status !== "completed" && m.turnId !== activeTurnId) return;
        var blk = findBlockForAnchor(m.anchor);
        if (!blk) return;
        var bIdx = blk.getAttribute("data-chat-blk") || "";
        if (!byBlkIdx[bIdx]) {
          byBlkIdx[bIdx] = { blkIdx: bIdx, blk: blk, turns: [] };
          groups.push(byBlkIdx[bIdx]);
        }
        if (!byBlkIdx[bIdx].turns.some(function (t) { return t.turnId === m.turnId; })) {
          byBlkIdx[bIdx].turns.push({ turnId: m.turnId, question: m.content, quote: m.anchor.quote });
        }
      });

      if (!groups.length) return;
      var mainRect = articleMainEl.getBoundingClientRect();

      groups.forEach(function (g) {
        var host = g.blk.tagName === "PRE" ? (g.blk.closest(".md-code-wrap") || g.blk) : g.blk;
        host.classList.add("has-chat-anchor-blk");

        var cnt = g.turns.length;
        var latestQ = g.turns[cnt - 1].question;
        var tipText = "此段有 " + cnt + " 条伴读提问：「" + compactText(latestQ, 28) + "」· 点击定位问答";

        function handleAnchorClick(e) {
          e.stopPropagation();
          var curIdx = state.anchorCycleByBlk[g.blkIdx];
          if (typeof curIdx !== "number") curIdx = cnt - 1;
          else curIdx = (curIdx - 1 + cnt) % cnt;
          state.anchorCycleByBlk[g.blkIdx] = curIdx;
          var chosenTurn = g.turns[curIdx].turnId;
          if (!state.open) {
            openChat({ skipFocus: true, skipScrollBottom: true });
          }
          setTimeout(function () { scrollToChatTurn(chosenTurn); }, 60);
        }

        // 1. Desktop left-gutter marginalia bar + clickable pin (only when block is visible)
        if (host.offsetParent !== null) {
          var rect = host.getBoundingClientRect();
          if (rect.height > 0) {
            var topOff = Math.round(rect.top - mainRect.top);
            var bar = document.createElement("span");
            bar.className = "chat-anchor-bar";
            bar.style.top = Math.max(0, topOff + 4) + "px";
            bar.style.height = Math.max(14, Math.round(rect.height - 8)) + "px";
            anchorsLayer.appendChild(bar);

            var pin = document.createElement("button");
            pin.type = "button";
            pin.className = "chat-anchor-pin";
            pin.style.top = Math.max(0, topOff + 2) + "px";
            pin.title = tipText;
            pin.setAttribute("aria-label", tipText);
            pin.innerHTML = '<span class="chat-anchor-star" aria-hidden="true">✦</span><span>' + cnt + '</span>';
            pin.addEventListener("mouseenter", function () { bar.classList.add("is-hot"); });
            pin.addEventListener("mouseleave", function () { bar.classList.remove("is-hot"); });
            pin.addEventListener("click", handleAnchorClick);
            anchorsLayer.appendChild(pin);
          }
        }

        // 2. Mobile inline pill right after block (hidden on desktop via CSS, never inside textContent)
        if (host.parentNode) {
          var mPill = document.createElement("button");
          mPill.type = "button";
          mPill.className = "chat-mobile-anchor";
          mPill.title = tipText;
          mPill.innerHTML = '<span aria-hidden="true">✦</span><span>' + (cnt > 1 ? (cnt + " 条伴读提问") : "已提问此段") + ' · 查看 ↗</span>';
          mPill.addEventListener("click", handleAnchorClick);
          host.parentNode.insertBefore(mPill, host.nextSibling);
        }
      });
    }

    function jumpToAnchor(anchor) {
      if (!anchor || !anchor.quote) return;
      var targetEl = findBlockForAnchor(anchor);

      if (!targetEl) {
        showToast("译文已更新，未找到原位置");
        return;
      }

      // Open any enclosing collapsed <details>
      var det = targetEl.closest("details");
      while (det) {
        det.open = true;
        det = det.parentElement ? det.parentElement.closest("details") : null;
      }
      if (state.mode === "sheet" && state.open) {
        closeChat();
      }
      targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
      targetEl.classList.remove("chat-jump-flash");
      void targetEl.offsetWidth;
      targetEl.classList.add("chat-jump-flash");
      setTimeout(function () { targetEl.classList.remove("chat-jump-flash"); }, 2300);
    }

    function renderMessages(preserveScroll) {
      var prevBottomGap = chatBody.scrollHeight - chatBody.scrollTop - chatBody.clientHeight;
      var html = "";

      if (state.loading && !state.messages.length) {
        html = '<div class="chat-empty"><div class="chat-empty-hint">正在加载本篇伴读记录…</div></div>';
      } else if (!state.messages.length && !state.activeRun && !state.lastError) {
        html =
          '<div class="chat-empty">' +
            '<div class="chat-empty-hint">遇到不懂的概念、段落或结论，直接提问或划选原文即可；回答默认精简，支持随时切换 Codex / Antigravity。</div>' +
            '<div class="chat-starters">' +
              '<button type="button" class="chat-starter-chip" data-starter="用3条要点概括这篇文章最核心的观点">概括全文</button>' +
              '<button type="button" class="chat-starter-chip" data-starter="这篇文章最关键的新发现或结论是什么？">核心观点</button>' +
              '<button type="button" class="chat-starter-chip" data-starter="这篇文章里最容易误解或最难懂的技术点是什么？用大白话解释一下">难点解释</button>' +
            '</div>' +
          '</div>';
      } else {
        if (state.hasMore) {
          html += '<button type="button" class="chat-load-more" id="chatLoadMoreBtn">加载更早记录</button>';
        }
        var curHash = state.article ? state.article.articleHash : "";
        // Track user message per turn so assistant follow-up buttons know original question/anchor
        var userByTurn = {};
        state.messages.forEach(function (m) {
          if (m.role === "user") userByTurn[m.turnId] = m;
        });

        state.messages.forEach(function (m) {
          if (m.role === "user") {
            var dimCls = (m.status && m.status !== "completed") ? " is-dimmed" : "";
            var qHtml = "";
            if (m.anchor && m.anchor.quote) {
              var isOld = !!(curHash && m.anchor.articleHash && m.anchor.articleHash !== curHash);
              qHtml =
                '<button type="button" class="chat-msg-quote" data-jump-msg="' + esc(m.id) + '" title="点击回到原文位置">' +
                  '<span class="chat-msg-quote-txt">↳ ' + esc(compactText(m.anchor.quote, 42)) + '</span>' +
                  (isOld ? '<span class="chat-msg-quote-old">旧版译文</span>' : '') +
                '</button>';
            }
            html +=
              '<div class="chat-msg is-user' + dimCls + '" data-msg-id="' + esc(m.id) + '" data-turn-id="' + esc(m.turnId) + '">' +
                qHtml +
                '<div class="chat-user-text">' + esc(m.content) + '</div>' +
              '</div>';
          } else if (m.role === "assistant") {
            var engLabel = m.engine === "codex" ? "Codex" : "agy";
            var covShort = m.coverageLabel || "";
            var uMsg = userByTurn[m.turnId] || null;
            var hasAnchor = !!(m.anchor && m.anchor.quote) || !!(uMsg && uMsg.anchor && uMsg.anchor.quote);
            html +=
              '<div class="chat-msg is-assistant" data-msg-id="' + esc(m.id) + '" data-turn-id="' + esc(m.turnId) + '">' +
                '<div class="chat-ans-wrap" data-ans-wrap="' + esc(m.id) + '">' +
                  '<div class="chat-ans-body">' + renderSafeMiniMarkdown(m.content) + '</div>' +
                '</div>' +
                '<div class="chat-ans-foot">' +
                  '<span class="chat-ans-meta">' +
                    '<span class="chat-ans-eng">' + esc(engLabel) + '</span>' +
                    (covShort ? '<span>' + esc(covShort) + '</span>' : '') +
                  '</span>' +
                  '<span class="chat-ans-actions">' +
                    (m.answerStyle !== "detail" ? '<button type="button" class="chat-mini-act" data-followup="detail" data-turn-id="' + esc(m.turnId) + '">展开讲讲</button>' : '') +
                    (m.answerStyle !== "example" ? '<button type="button" class="chat-mini-act" data-followup="example" data-turn-id="' + esc(m.turnId) + '">举个例子</button>' : '') +
                    (hasAnchor ? '<button type="button" class="chat-mini-act" data-jump-turn="' + esc(m.turnId) + '">回原文</button>' : '') +
                  '</span>' +
                '</div>' +
              '</div>';
          }
        });
      }

      if (state.activeRun && (state.activeRun.status === "queued" || state.activeRun.status === "running")) {
        var engLbl = state.activeRun.engine === "codex" ? "Codex" : "Antigravity";
        var stText = state.activeRun.status === "queued"
          ? ("排队中 · " + engLbl)
          : (state.liveText ? ("正在输出 · " + engLbl) : ("正在阅读文章 · " + engLbl + "…"));
        html +=
          '<div class="chat-live-box" id="chatLiveBox">' +
            '<div class="chat-live-status"><span class="chat-pulse-dot"></span><span>' + esc(stText) + '</span></div>' +
            (state.liveText ? '<div class="chat-ans-body" id="chatLiveBody">' + renderSafeMiniMarkdown(state.liveText) + '</div>' : '') +
          '</div>';
      }

      if (state.lastError) {
        var err = state.lastError;
        var otherEng = err.engine === "codex" ? "agy" : "codex";
        var otherAvail = !!(state.engines[otherEng] && state.engines[otherEng].available);
        var otherName = otherEng === "codex" ? "Codex" : "Antigravity";
        html +=
          '<div class="chat-err-card">' +
            '<div>' + esc(err.message) + '</div>' +
            '<div class="chat-err-actions">' +
              (otherAvail ? '<button type="button" class="chat-err-btn primary" data-err-retry="' + esc(otherEng) + '">改用 ' + esc(otherName) + ' 重试</button>' : '') +
              '<button type="button" class="chat-err-btn" data-err-retry="' + esc(err.engine) + '">重试</button>' +
              '<button type="button" class="chat-err-btn" data-err-dismiss="1">关闭</button>' +
            '</div>' +
          '</div>';
      }

      chatBody.innerHTML = html;

      // Apply local >8-line folding on assistant replies (never re-queries LLM)
      chatBody.querySelectorAll("[data-ans-wrap]").forEach(function (wrap) {
        var body = wrap.querySelector(".chat-ans-body");
        if (!body) return;
        if (body.scrollHeight > 198) {
          wrap.classList.add("is-clamped");
          var foldBtn = document.createElement("button");
          foldBtn.type = "button";
          foldBtn.className = "chat-fold-btn";
          foldBtn.textContent = "显示全部";
          foldBtn.addEventListener("click", function () {
            var clamped = wrap.classList.toggle("is-clamped");
            foldBtn.textContent = clamped ? "显示全部" : "收起";
          });
          wrap.parentNode.insertBefore(foldBtn, wrap.nextSibling);
        }
      });

      // Bind dynamic buttons
      var loadMoreBtn = document.getElementById("chatLoadMoreBtn");
      if (loadMoreBtn) {
        loadMoreBtn.addEventListener("click", loadOlderMessages);
      }
      chatBody.querySelectorAll("[data-starter]").forEach(function (b) {
        b.addEventListener("click", function () {
          sendQuestion(b.getAttribute("data-starter"), { answerStyle: "brief" });
        });
      });
      chatBody.querySelectorAll("[data-jump-msg]").forEach(function (b) {
        b.addEventListener("click", function () {
          var mid = b.getAttribute("data-jump-msg");
          var found = state.messages.find(function (x) { return x.id === mid; });
          if (found && found.anchor) jumpToAnchor(found.anchor);
        });
      });
      chatBody.querySelectorAll("[data-jump-turn]").forEach(function (b) {
        b.addEventListener("click", function () {
          var tid = b.getAttribute("data-jump-turn");
          var found = state.messages.find(function (x) { return x.turnId === tid && x.anchor && x.anchor.quote; });
          if (found && found.anchor) jumpToAnchor(found.anchor);
        });
      });
      chatBody.querySelectorAll("[data-followup]").forEach(function (b) {
        b.addEventListener("click", function () {
          var style = b.getAttribute("data-followup");
          var tid = b.getAttribute("data-turn-id");
          var origUser = state.messages.find(function (x) { return x.turnId === tid && x.role === "user"; });
          var qText = style === "example"
            ? "请结合原文，用 1 个具体例子说明刚才这一点。"
            : "请把刚才的回答再展开细讲一下背后的逻辑或细节。";
          var followAnchor = origUser && origUser.anchor && origUser.anchor.quote ? origUser.anchor : null;
          sendQuestion(qText, {
            answerStyle: style,
            anchor: followAnchor,
            scope: followAnchor ? (followAnchor.kind || "selection") : "full"
          });
        });
      });
      chatBody.querySelectorAll("[data-err-retry]").forEach(function (b) {
        b.addEventListener("click", function () {
          var eng = b.getAttribute("data-err-retry");
          var err = state.lastError;
          if (!err) return;
          state.lastError = null;
          if (eng === "agy" || eng === "codex") setEngine(eng);
          sendQuestion(err.question, {
            engine: eng,
            scope: err.scope,
            anchor: err.anchor,
            answerStyle: err.answerStyle
          });
        });
      });
      chatBody.querySelectorAll("[data-err-dismiss]").forEach(function (b) {
        b.addEventListener("click", function () {
          state.lastError = null;
          renderMessages(true);
        });
      });

      if (!preserveScroll || prevBottomGap < 64) {
        scrollBodyToBottom();
      }
      updateEntryBadges();
      updateComposerUI();
      scheduleSyncAnchors();
    }

    function setEngine(eng) {
      if (eng !== "agy" && eng !== "codex") return;
      if (!state.engines[eng] || !state.engines[eng].available) return;
      state.engine = eng;
      try { localStorage.setItem("ai_hot_chat_engine", eng); } catch (e) {}
      updateEngineUI();
    }

    function closeRunStream() {
      if (state.es) {
        try { state.es.close(); } catch (e) {}
        state.es = null;
      }
    }

    function attachRunStream(run, reqCtx) {
      closeRunStream();
      if (!run || !run.id) return;
      state.activeRun = run;
      state.liveText = run.partialText || "";
      renderMessages(false);

      var es = new EventSource(apiBase + "/api/chat/runs/" + encodeURIComponent(run.id) + "/events");
      state.es = es;

      function finishTerminal(status, data) {
        closeRunStream();
        state.activeRun = null;
        state.liveText = "";
        if (status === "completed") {
          var msg = data && data.message;
          if (msg && !state.messages.some(function (m) { return m.id === msg.id; })) {
            state.messages.push(msg);
            state.totalCount += 1;
          }
          state.lastError = null;
          renderMessages(false);
        } else if (status === "cancelled") {
          // Mark last user message dimmed locally
          var rObj = data && data.run;
          if (rObj && rObj.turnId) {
            state.messages.forEach(function (m) {
              if (m.turnId === rObj.turnId && m.role === "user") m.status = "cancelled";
            });
          }
          renderMessages(false);
        } else {
          var failRun = (data && data.run) || {};
          if (failRun.turnId) {
            state.messages.forEach(function (m) {
              if (m.turnId === failRun.turnId && m.role === "user") m.status = "failed";
            });
          }
          state.lastError = {
            code: failRun.errorCode || "cli_error",
            message: failRun.errorMessage || "回答失败，请重试",
            engine: failRun.engine || (reqCtx && reqCtx.engine) || state.engine,
            question: (reqCtx && reqCtx.question) || "",
            scope: (reqCtx && reqCtx.scope) || "full",
            anchor: (reqCtx && reqCtx.anchor) || null,
            answerStyle: (reqCtx && reqCtx.answerStyle) || "brief"
          };
          renderMessages(false);
        }
      }

      es.addEventListener("snapshot", function (ev) {
        try {
          var d = JSON.parse(ev.data);
          var r = d && d.run;
          if (!r) return;
          state.activeRun = r;
          if (r.partialText) state.liveText = r.partialText;
          if (r.status === "completed") {
            finishTerminal("completed", { run: r, message: r.assistantMessage });
          } else if (r.status === "failed" || r.status === "cancelled") {
            finishTerminal(r.status, { run: r });
          } else {
            renderMessages(true);
          }
        } catch (e) {}
      });

      es.addEventListener("started", function (ev) {
        try {
          var d = JSON.parse(ev.data);
          if (d && d.run) state.activeRun = d.run;
          renderMessages(true);
        } catch (e) {}
      });

      es.addEventListener("delta", function (ev) {
        try {
          var d = JSON.parse(ev.data);
          if (!d) return;
          state.liveText = typeof d.text === "string" ? d.text : (state.liveText + (d.delta || ""));
          var liveBody = document.getElementById("chatLiveBody");
          if (liveBody) {
            liveBody.innerHTML = renderSafeMiniMarkdown(state.liveText);
            scrollBodyToBottom();
          } else {
            renderMessages(false);
          }
        } catch (e) {}
      });

      es.addEventListener("completed", function (ev) {
        try { finishTerminal("completed", JSON.parse(ev.data)); } catch (e) { finishTerminal("completed", {}); }
      });

      es.addEventListener("failed", function (ev) {
        try { finishTerminal("failed", JSON.parse(ev.data)); } catch (e) { finishTerminal("failed", {}); }
      });

      es.addEventListener("cancelled", function (ev) {
        try { finishTerminal("cancelled", JSON.parse(ev.data)); } catch (e) { finishTerminal("cancelled", {}); }
      });

      es.onerror = function () {
        // Fallback single poll to check whether run actually finished during transient drop
        setTimeout(async function () {
          if (!state.activeRun || state.activeRun.id !== run.id) return;
          try {
            var resp = await fetch(apiBase + "/api/chat/runs/" + encodeURIComponent(run.id), { cache: "no-store" });
            if (!resp.ok) return;
            var j = await resp.json();
            var cur = j && j.run;
            if (!cur) return;
            if (cur.status === "completed") finishTerminal("completed", { run: cur, message: cur.assistantMessage });
            else if (cur.status === "failed" || cur.status === "cancelled") finishTerminal(cur.status, { run: cur });
          } catch (e) {}
        }, 1200);
      };
    }

    async function resolveConversation(silent) {
      if (state.loading) return;
      state.loading = true;
      if (!silent) renderMessages(true);
      try {
        var res = await fetch(apiBase + "/api/chat/resolve", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            articleId: opts.articleId || "",
            jobDirName: opts.jobDirName || "",
            url: opts.url || "",
            bookmark: opts.bookmarkUrl || "",
            limit: 30
          })
        });
        var data = await res.json();
        if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
        state.resolved = true;
        state.article = data.article || null;
        state.conversation = data.conversation || null;
        state.messages = Array.isArray(data.messages) ? data.messages : [];
        state.hasMore = !!data.hasMore;
        state.totalCount = Number(data.totalCount || state.messages.length);
        if (data.engines) state.engines = data.engines;

        var preferred = (state.conversation && state.conversation.lastEngine) || state.engine || data.defaultEngine;
        if (preferred && state.engines[preferred] && state.engines[preferred].available) {
          state.engine = preferred;
        } else if (data.defaultEngine && state.engines[data.defaultEngine] && state.engines[data.defaultEngine].available) {
          state.engine = data.defaultEngine;
        }

        updateQuoteUI();
        updateEngineUI();
        updateEntryBadges();
        if (data.activeRun && (data.activeRun.status === "queued" || data.activeRun.status === "running")) {
          attachRunStream(data.activeRun, null);
        } else {
          renderMessages(false);
        }
      } catch (e) {
        if (!silent) {
          state.lastError = { code: "resolve_error", message: "伴读初始化失败：" + e.message, engine: state.engine, question: "" };
          renderMessages(false);
        }
      } finally {
        state.loading = false;
        if (!silent) updateComposerUI();
      }
    }

    async function loadOlderMessages() {
      if (!state.conversation || !state.messages.length || !state.hasMore) return;
      var oldestId = state.messages[0].id;
      var prevHeight = chatBody.scrollHeight;
      try {
        var res = await fetch(
          apiBase + "/api/chat/conversations/" + encodeURIComponent(state.conversation.id) + "/messages?limit=30&before=" + encodeURIComponent(oldestId),
          { cache: "no-store" }
        );
        if (!res.ok) return;
        var data = await res.json();
        var older = Array.isArray(data.messages) ? data.messages : [];
        state.messages = older.concat(state.messages);
        state.hasMore = !!data.hasMore;
        renderMessages(true);
        chatBody.scrollTop = chatBody.scrollHeight - prevHeight;
      } catch (e) {}
    }

    async function sendQuestion(questionText, extra) {
      extra = extra || {};
      var q = String(questionText || "").trim();
      if (!q) return;
      if (state.activeRun && (state.activeRun.status === "queued" || state.activeRun.status === "running")) {
        showToast("上一条正在回答，请稍候或先点停止");
        return;
      }
      if (!state.resolved) {
        await resolveConversation(false);
      }
      var useEngine = extra.engine || state.engine;
      var useAnchor = extra.anchor !== undefined ? extra.anchor : state.anchor;
      var useScope = extra.scope || (useAnchor && useAnchor.quote ? (useAnchor.kind || "selection") : "full");
      var useStyle = extra.answerStyle || "brief";

      state.lastError = null;
      var reqCtx = {
        engine: useEngine,
        question: q,
        scope: useScope,
        anchor: useAnchor,
        answerStyle: useStyle
      };

      try {
        var res = await fetch(apiBase + "/api/chat/turns", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            conversationId: state.conversation ? state.conversation.id : "",
            articleId: opts.articleId || "",
            jobDirName: opts.jobDirName || "",
            url: opts.url || "",
            bookmark: opts.bookmarkUrl || "",
            requestId: genReqId(),
            engine: useEngine,
            scope: useScope,
            answerStyle: useStyle,
            question: q,
            anchor: useAnchor || null
          })
        });
        var data = await res.json();
        if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
        if (data.conversation) state.conversation = data.conversation;
        if (data.userMessage && data.userMessage.id && !state.messages.some(function (m) { return m.id === data.userMessage.id; })) {
          state.messages.push(data.userMessage);
          state.totalCount += 1;
        }
        // Clear draft after accepted
        if (!extra.keepInput) {
          chatInput.value = "";
          autoResizeInput();
        }
        attachRunStream(data.run, reqCtx);
      } catch (e) {
        state.lastError = {
          code: "submit_error",
          message: e.message || "发送失败，请重试",
          engine: useEngine,
          question: q,
          scope: useScope,
          anchor: useAnchor,
          answerStyle: useStyle
        };
        renderMessages(false);
      }
    }

    async function cancelActiveRun() {
      if (!state.activeRun || !state.activeRun.id) return;
      var rid = state.activeRun.id;
      try {
        await fetch(apiBase + "/api/chat/runs/" + encodeURIComponent(rid) + "/cancel", { method: "POST" });
      } catch (e) {}
    }

    function openChat(openOpts) {
      openOpts = openOpts || {};
      if (typeof opts.onBeforeOpen === "function") opts.onBeforeOpen();
      exitPickMode();
      hideSelPop();
      hideParaPin();

      if (openOpts.anchor) {
        state.anchor = openOpts.anchor;
        updateQuoteUI();
      } else if (state.pendingSelection) {
        state.anchor = state.pendingSelection;
        state.pendingSelection = null;
        updateQuoteUI();
        updateEntryBadges();
      }

      state.open = true;
      applyLayoutMode();
      if (!state.resolved) {
        resolveConversation(false);
      } else {
        renderMessages(!!openOpts.skipScrollBottom);
      }
      if (openOpts.autoSendQuestion) {
        sendQuestion(openOpts.autoSendQuestion, { answerStyle: openOpts.answerStyle || "brief", anchor: state.anchor });
      } else if (!openOpts.skipFocus) {
        setTimeout(function () {
          try { chatInput.focus(); } catch (e) {}
        }, 60);
      }
    }

    function closeChat() {
      if (!state.open) return;
      state.open = false;
      state.expanded = false;
      panelEl.classList.remove("is-expanded");
      applyLayoutMode();
    }

    function toggleChat() {
      if (state.open) closeChat();
      else openChat();
    }

    // Mobile Pick-a-Paragraph mode
    function enterPickMode() {
      state.pickingPara = true;
      closeChat();
      document.body.classList.add("is-chat-picking");
      pickBanner.classList.add("open");
    }
    function exitPickMode() {
      if (!state.pickingPara) return;
      state.pickingPara = false;
      document.body.classList.remove("is-chat-picking");
      pickBanner.classList.remove("open");
    }

    // Floating Selection Pill (Desktop only)
    var currentSelCapture = null;
    function hideSelPop() {
      selPop.classList.remove("open");
      currentSelCapture = null;
    }
    function showSelPop(captured) {
      if ((global.innerWidth || 1280) <= MOBILE_MAX_W) return;
      var rect = captured.rect;
      if (!rect || (!rect.width && !rect.height)) return;
      currentSelCapture = captured;
      selPop.classList.add("open");
      var popW = selPop.offsetWidth || 136;
      var popH = selPop.offsetHeight || 34;
      var left = Math.max(12, Math.min((global.innerWidth || 1280) - popW - 12, rect.left + rect.width / 2 - popW / 2));
      var top = rect.top - popH - 8;
      if (top < 12) top = rect.bottom + 8;
      selPop.style.left = Math.round(left) + "px";
      selPop.style.top = Math.round(top) + "px";
    }

    // Desktop Paragraph Hover Pin (single shared button, zero DOM bloat)
    var hoveredBlk = null;
    var pinHideTimer = null;
    function hideParaPin() {
      paraPin.classList.remove("open");
      hoveredBlk = null;
    }
    function positionParaPin(blk) {
      if ((global.innerWidth || 1280) <= MOBILE_MAX_W) return;
      var r = blk.getBoundingClientRect();
      if (r.bottom < 40 || r.top > (global.innerHeight || 800) - 40) {
        hideParaPin();
        return;
      }
      hoveredBlk = blk;
      paraPin.classList.add("open");
      var pinW = paraPin.offsetWidth || 54;
      var left = Math.min((global.innerWidth || 1280) - pinW - 10, r.right + 10);
      if (state.open && state.mode === "dock") {
        var rr = rightRail.getBoundingClientRect();
        if (left + pinW > rr.left - 6) left = Math.max(12, r.right - pinW - 4);
      }
      var top = Math.max(14, Math.min((global.innerHeight || 800) - 36, r.top + 2));
      paraPin.style.left = Math.round(left) + "px";
      paraPin.style.top = Math.round(top) + "px";
    }

    // Wire events
    if (entryBtn) {
      entryBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        toggleChat();
      });
    }
    if (mChatBtn) {
      mChatBtn.addEventListener("mousedown", function () {
        // Capture mobile selection right before focus shift
        var cap = captureCurrentSelection();
        if (cap) state.pendingSelection = cap.anchor;
      });
      mChatBtn.addEventListener("touchstart", function () {
        var cap = captureCurrentSelection();
        if (cap) state.pendingSelection = cap.anchor;
      }, { passive: true });
      mChatBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        toggleChat();
      });
    }
    if (backdropEl) {
      backdropEl.addEventListener("click", closeChat);
    }
    chatCloseBtn.addEventListener("click", closeChat);
    function togglePanelExpand() {
      state.expanded = !state.expanded;
      panelEl.classList.toggle("is-expanded", state.expanded);
      if (state.open && state.mode === "dock") {
        applyDockWidth();
      }
      updateExpandBtnUI();
      scheduleSyncAnchors();
    }
    chatExpandBtn.addEventListener("click", togglePanelExpand);
    chatSheetHandle.addEventListener("click", togglePanelExpand);

    panelEl.querySelectorAll("[data-chat-eng]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setEngine(btn.getAttribute("data-chat-eng"));
      });
    });

    chatClearBtn.addEventListener("click", async function () {
      if (!state.conversation || !state.messages.length) {
        showToast("当前没有可清空的对话");
        return;
      }
      var now = Date.now();
      if (now > state.clearConfirmUntil) {
        state.clearConfirmUntil = now + 3500;
        chatClearBtn.textContent = "确认清空";
        chatClearBtn.classList.add("is-danger-confirm");
        setTimeout(function () {
          if (Date.now() >= state.clearConfirmUntil) {
            chatClearBtn.textContent = "清空";
            chatClearBtn.classList.remove("is-danger-confirm");
          }
        }, 3600);
        return;
      }
      state.clearConfirmUntil = 0;
      chatClearBtn.textContent = "清空";
      chatClearBtn.classList.remove("is-danger-confirm");
      try {
        var res = await fetch(apiBase + "/api/chat/conversations/" + encodeURIComponent(state.conversation.id), {
          method: "DELETE"
        });
        if (!res.ok) throw new Error("HTTP " + res.status);
        closeRunStream();
        state.activeRun = null;
        state.liveText = "";
        state.messages = [];
        state.totalCount = 0;
        state.hasMore = false;
        state.lastError = null;
        renderMessages(false);
        showToast("已清空本篇伴读记录");
      } catch (e) {
        showToast("清空失败：" + e.message);
      }
    });

    chatQuoteClear.addEventListener("click", function () {
      state.anchor = null;
      updateQuoteUI();
    });
    chatQuoteBarTxt.addEventListener("click", function () {
      if (state.anchor) jumpToAnchor(state.anchor);
    });
    chatPickParaBtn.addEventListener("click", enterPickMode);
    document.getElementById("chatPickCancel").addEventListener("click", function () {
      exitPickMode();
      openChat();
    });

    chatInput.addEventListener("input", autoResizeInput);
    chatInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        if (state.activeRun && (state.activeRun.status === "queued" || state.activeRun.status === "running")) return;
        sendQuestion(chatInput.value);
      }
    });
    chatSendBtn.addEventListener("click", function () {
      if (state.activeRun && (state.activeRun.status === "queued" || state.activeRun.status === "running")) {
        cancelActiveRun();
      } else {
        sendQuestion(chatInput.value);
      }
    });

    // Selection pill interactions (prevent mousedown from clearing selection prematurely)
    selPop.addEventListener("mousedown", function (e) { e.preventDefault(); });
    selPop.querySelectorAll("[data-sel-act]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        var act = btn.getAttribute("data-sel-act");
        var cap = currentSelCapture || captureCurrentSelection();
        hideSelPop();
        if (!cap || !cap.anchor) return;
        if (cap.anchor.quote.length > MAX_QUOTE_CHARS) {
          showToast("选中文字超过 " + MAX_QUOTE_CHARS + " 字，请缩小范围");
          return;
        }
        try { global.getSelection().removeAllRanges(); } catch (err) {}
        if (act === "explain") {
          openChat({ anchor: cap.anchor, autoSendQuestion: "用大白话简要解释一下这段话的意思。", answerStyle: "brief" });
        } else {
          openChat({ anchor: cap.anchor });
        }
      });
    });

    // Desktop paragraph hover pin
    proseEl.addEventListener("mouseover", function (e) {
      if ((global.innerWidth || 1280) <= MOBILE_MAX_W || state.pickingPara) return;
      var blk = e.target && e.target.closest ? e.target.closest("[data-chat-blk]") : null;
      if (!blk || !proseEl.contains(blk)) return;
      clearTimeout(pinHideTimer);
      positionParaPin(blk);
    });
    proseEl.addEventListener("mouseleave", function () {
      clearTimeout(pinHideTimer);
      pinHideTimer = setTimeout(hideParaPin, 220);
    });
    paraPin.addEventListener("mouseenter", function () { clearTimeout(pinHideTimer); });
    paraPin.addEventListener("mouseleave", function () {
      clearTimeout(pinHideTimer);
      pinHideTimer = setTimeout(hideParaPin, 160);
    });
    paraPin.addEventListener("click", function (e) {
      e.stopPropagation();
      if (!hoveredBlk) return;
      var anc = buildBlockAnchor(hoveredBlk);
      hideParaPin();
      if (anc) openChat({ anchor: anc });
    });

    // Mobile paragraph pick tap
    proseEl.addEventListener("click", function (e) {
      if (!state.pickingPara) return;
      var blk = e.target && e.target.closest ? e.target.closest("[data-chat-blk]") : null;
      if (!blk || !proseEl.contains(blk)) return;
      e.preventDefault();
      e.stopPropagation();
      var anc = buildBlockAnchor(blk);
      exitPickMode();
      if (anc) openChat({ anchor: anc });
    }, true);

    // Selection listeners (desktop floating pill + mobile header highlight)
    document.addEventListener("mouseup", function (e) {
      if (selPop.contains(e.target) || panelEl.contains(e.target)) return;
      setTimeout(function () {
        var cap = captureCurrentSelection();
        if (cap) showSelPop(cap);
        else hideSelPop();
      }, 15);
    });
    document.addEventListener("selectionchange", function () {
      var cap = captureCurrentSelection();
      if ((global.innerWidth || 1280) <= MOBILE_MAX_W) {
        state.pendingSelection = cap ? cap.anchor : null;
        updateEntryBadges();
      } else if (!cap) {
        hideSelPop();
      }
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        if (state.pickingPara) { exitPickMode(); return; }
        hideSelPop();
        if (state.open && state.mode !== "dock") closeChat();
      } else if (e.altKey && e.key === "Enter") {
        var cap = captureCurrentSelection();
        if (cap && cap.anchor) {
          e.preventDefault();
          hideSelPop();
          openChat({ anchor: cap.anchor });
        }
      }
    });

    // Keep docked chat width persisted separately when user drags rightRailResizer in chat mode
    window.addEventListener("mouseup", function () {
      if (state.open && state.mode === "dock") {
        var curW = parseInt(getComputedStyle(document.documentElement).getPropertyValue("--right-rail-w") || "", 10);
        if (curW >= 280 && curW <= 440) {
          try { localStorage.setItem("ai_hot_chat_rail_w", String(curW)); } catch (e) {}
        }
      }
    });

    window.addEventListener("scroll", function () {
      hideSelPop();
      hideParaPin();
    }, { passive: true });
    window.addEventListener("resize", function () {
      hideSelPop();
      hideParaPin();
      if (state.open) applyLayoutMode();
      scheduleSyncAnchors();
    });
    if (articleMainEl) {
      articleMainEl.addEventListener("toggle", scheduleSyncAnchors, true);
    }
    if (typeof ResizeObserver === "function") {
      try {
        var ro = new ResizeObserver(scheduleSyncAnchors);
        ro.observe(articleMainEl || proseEl);
      } catch (e) {}
    }
    if (global.visualViewport) {
      global.visualViewport.addEventListener("resize", function () {
        if (!state.open || state.mode !== "sheet") return;
        var vvH = global.visualViewport.height;
        panelEl.style.maxHeight = Math.max(260, Math.floor(vvH - 20)) + "px";
      });
    }
    window.addEventListener("pagehide", closeRunStream);

    // Silent background resolve to show history badge on entry button without blocking article load
    resolveConversation(true);

    return {
      open: openChat,
      close: closeChat,
      toggle: toggleChat,
      isOpen: function () { return state.open; }
    };
  }

  global.ArticleChat = { init: initArticleChat };
})(window);
