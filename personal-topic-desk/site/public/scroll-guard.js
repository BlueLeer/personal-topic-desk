/* ==========================================================================
   Personal Topic Desk — Unified Popup / Drawer / Modal Scroll & Viewport Guard
   1. Syncs live visualViewport geometry (--vvw, --vvh, --vv-top, --vv-left,
      --vv-bottom, html.kb-open) so mobile modals & bottom sheets always stay
      strictly above the iOS / Android soft keyboard and within screen bounds.
   2. Locks background page scroll while any modal/sheet backdrop is open.
   3. Prevents wheel (macOS trackpad / mouse) and touch (iOS / Android) scroll
      chaining from leaking out of overlays into the underlying page, without
      ever blocking native momentum scrolling inside scrollable popups.
   ========================================================================== */
(function (global) {
  "use strict";

  // Full/backdrop overlays that should lock background page scrolling while visible
  var LOCK_SELECTOR = [
    ".modal-mask.open",
    ".task-pop-mask.open",
    ".rail-mask.open",
    ".lb-mask.open",
    ".toc-sheet-mask.open",
    ".bm-pop-mask.open",
    ".note-backdrop.open",
    ".chat-sheet-backdrop.open"
  ].join(",");

  // All overlay containers (including non-modal floating popups) whose internal
  // wheel/touch scrolling must never chain through to the page behind them
  var CONTAIN_SELECTOR = [
    ".note-list-pop.open",
    ".note-panel.open",
    ".chat-panel.is-open",
    ".bm-pop.open",
    ".task-pop.open",
    ".modal-mask.open .modal",
    ".settings-pop.open",
    ".add-pop.open",
    ".toc-sheet-mask.open .toc-sheet",
    ".m-font-pop.open",
    ".rail.open"
  ].join(",");

  function isVisibleEl(el) {
    if (!el || el.hidden) return false;
    var cs = global.getComputedStyle(el);
    // Avoid checking opacity === "0" because frame-0 fade-in transitions still have opacity 0
    return cs.display !== "none" && cs.visibility !== "hidden" && cs.pointerEvents !== "none";
  }

  function isVerticallyScrollable(el) {
    if (!el || el.nodeType !== 1) return false;
    var cs = global.getComputedStyle(el);
    var oy = cs.overflowY;
    if (oy !== "auto" && oy !== "scroll" && oy !== "overlay") return false;
    return el.scrollHeight > el.clientHeight + 1;
  }

  function isHorizontallyScrollable(el) {
    if (!el || el.nodeType !== 1) return false;
    var cs = global.getComputedStyle(el);
    var ox = cs.overflowX;
    if (ox !== "auto" && ox !== "scroll" && ox !== "overlay") return false;
    return el.scrollWidth > el.clientWidth + 1;
  }

  // Returns true if any scrollable ancestor inside `boundary` (inclusive) can still
  // scroll further in `delta` direction (< 0 up/left, > 0 down/right).
  function canScrollInDirection(target, boundary, delta, horizontal) {
    if (!delta) return false;
    var node = target && target.nodeType === 1 ? target : (target && target.parentElement);
    while (node && node !== document.body && node !== document.documentElement) {
      if (horizontal) {
        if (isHorizontallyScrollable(node)) {
          if (delta < 0 && node.scrollLeft > 0) return true;
          if (delta > 0 && node.scrollLeft + node.clientWidth < node.scrollWidth - 1) return true;
        }
      } else {
        if (isVerticallyScrollable(node)) {
          if (delta < 0 && node.scrollTop > 0) return true;
          if (delta > 0 && node.scrollTop + node.clientHeight < node.scrollHeight - 1) return true;
        }
      }
      if (node === boundary) break;
      node = node.parentElement;
    }
    return false;
  }

  function hasScrollable(target, boundary, horizontal) {
    var node = target && target.nodeType === 1 ? target : (target && target.parentElement);
    while (node && node !== document.body && node !== document.documentElement) {
      if (horizontal ? isHorizontallyScrollable(node) : isVerticallyScrollable(node)) return true;
      if (node === boundary) break;
      node = node.parentElement;
    }
    return false;
  }

  function getInnermostContainer(target) {
    var el = target && target.nodeType === 1 ? target : (target && target.parentElement);
    if (!el || !el.closest) return null;
    var hit = el.closest(CONTAIN_SELECTOR);
    if (hit && isVisibleEl(hit)) return hit;
    return null;
  }

  function isOnVisibleBackdrop(target) {
    var el = target && target.nodeType === 1 ? target : (target && target.parentElement);
    if (!el || !el.closest) return false;
    var mask = el.closest(LOCK_SELECTOR);
    return !!(mask && isVisibleEl(mask));
  }

  function isEditableEl(el) {
    if (!el) return false;
    var tag = el.tagName;
    if (tag === "TEXTAREA" || tag === "SELECT") return true;
    if (tag === "INPUT") {
      var t = (el.type || "text").toLowerCase();
      return t !== "checkbox" && t !== "radio" && t !== "button" && t !== "submit" && t !== "reset" && t !== "range";
    }
    return !!el.isContentEditable;
  }

  // 1. Live visualViewport sync (keeps mobile modals & sheets strictly above keyboard)
  var vpTimers = [];

  function syncViewport() {
    var root = document.documentElement;
    var layoutH = global.innerHeight || root.clientHeight || 0;
    var layoutW = global.innerWidth || root.clientWidth || 0;
    var vv = global.visualViewport;
    var isZoomed = !!(vv && vv.scale && vv.scale > 1.05);

    var vvH = vv && !isZoomed ? Math.round(vv.height) : layoutH;
    var vvW = vv && !isZoomed ? Math.round(vv.width) : layoutW;
    var vvTop = vv && !isZoomed ? Math.max(0, Math.round(vv.offsetTop)) : 0;
    var vvLeft = vv && !isZoomed ? Math.max(0, Math.round(vv.offsetLeft)) : 0;
    var vvBottom = Math.max(0, Math.round(layoutH - vvH - vvTop));

    if (vvH > 0) root.style.setProperty("--vvh", vvH + "px");
    if (vvW > 0) root.style.setProperty("--vvw", vvW + "px");
    root.style.setProperty("--vv-top", vvTop + "px");
    root.style.setProperty("--vv-left", vvLeft + "px");
    root.style.setProperty("--vv-bottom", vvBottom + "px");

    var isNarrow = layoutW <= 980;
    var isCoarse = !!(global.matchMedia && global.matchMedia("(pointer: coarse)").matches);
    var kbDelta = layoutH - vvH;
    var editing = isEditableEl(document.activeElement);
    var screenH = (global.screen && global.screen.height) ? global.screen.height : layoutH;
    var kbOpen = !isZoomed && (isNarrow || isCoarse) && (
      kbDelta > 110 ||
      (editing && isNarrow && vvH > 0 && vvH < Math.min(layoutH, screenH) * 0.72)
    );
    root.classList.toggle("kb-open", kbOpen);
  }

  function scheduleViewportSync() {
    syncViewport();
    while (vpTimers.length) clearTimeout(vpTimers.pop());
    vpTimers.push(setTimeout(syncViewport, 80));
    vpTimers.push(setTimeout(syncViewport, 240));
    vpTimers.push(setTimeout(syncViewport, 450));
  }

  // 2. Body scroll lock synced automatically with open backdrop modals / mobile sheets
  var isLocked = false;

  function syncScrollLock() {
    var masks = document.querySelectorAll(LOCK_SELECTOR);
    var shouldLock = false;
    for (var i = 0; i < masks.length; i++) {
      if (isVisibleEl(masks[i])) {
        shouldLock = true;
        break;
      }
    }
    if (shouldLock === isLocked) return;
    isLocked = shouldLock;

    if (shouldLock) {
      var sbw = Math.max(0, global.innerWidth - document.documentElement.clientWidth);
      if (sbw > 0 && document.body) document.body.style.paddingRight = sbw + "px";
      document.documentElement.classList.add("scroll-locked");
      if (document.body) document.body.classList.add("scroll-locked");
    } else {
      document.documentElement.classList.remove("scroll-locked");
      if (document.body) {
        document.body.classList.remove("scroll-locked");
        document.body.style.paddingRight = "";
      }
    }
  }

  // 3. Desktop trackpad / mouse wheel containment
  document.addEventListener("wheel", function (e) {
    if (e.ctrlKey) return; // Allow browser pinch-zoom

    var box = getInnermostContainer(e.target);
    if (!box) {
      if (isOnVisibleBackdrop(e.target)) {
        e.preventDefault();
      }
      return;
    }

    var dx = e.deltaX || 0;
    var dy = e.deltaY || 0;
    var absX = Math.abs(dx);
    var absY = Math.abs(dy);

    if (absX > absY && absX > 1) {
      if (!canScrollInDirection(e.target, box, dx, true)) {
        e.preventDefault();
      }
      return;
    }

    if (absY > 0) {
      if (!canScrollInDirection(e.target, box, dy, false)) {
        e.preventDefault();
      }
      return;
    }

    if (!hasScrollable(e.target, box, false) && !hasScrollable(e.target, box, true)) {
      e.preventDefault();
    }
  }, { passive: false, capture: true });

  // 4. Mobile (iOS Safari / Android Chrome) touch scroll containment
  var touchOriginY = 0;
  var touchOriginX = 0;
  var touchLastY = 0;
  var touchLastX = 0;

  document.addEventListener("touchstart", function (e) {
    if (e.touches && e.touches.length === 1) {
      touchOriginY = touchLastY = e.touches[0].clientY;
      touchOriginX = touchLastX = e.touches[0].clientX;
    }
  }, { passive: true, capture: true });

  document.addEventListener("touchmove", function (e) {
    if (!e.touches || e.touches.length !== 1) return;
    // Never trap the user if the viewport is pinch-zoomed
    if (global.visualViewport && global.visualViewport.scale > 1.05) return;
    if (e.target && e.target.tagName === "INPUT" && e.target.type === "range") return;

    var curY = e.touches[0].clientY;
    var curX = e.touches[0].clientX;
    var dy = touchLastY - curY; // > 0 means scrolling down (finger moving up)
    var dx = touchLastX - curX;
    var totalDy = Math.abs(curY - touchOriginY);
    var totalDx = Math.abs(curX - touchOriginX);
    touchLastY = curY;
    touchLastX = curX;

    var box = getInnermostContainer(e.target);
    if (!box) {
      if (isOnVisibleBackdrop(e.target)) {
        e.preventDefault();
      }
      return;
    }

    var hasVert = hasScrollable(e.target, box, false);
    var hasHoriz = hasScrollable(e.target, box, true);

    // Non-scrollable area (header, footer, padding, or short card):
    // block on the first touchmove so iOS never latches onto the background page.
    if (!hasVert && !hasHoriz) {
      e.preventDefault();
      return;
    }

    // Clearly horizontal swipe inside a horizontally scrollable child (e.g. code block)
    if (hasHoriz && totalDx > totalDy * 1.3 && totalDx > 4) {
      if (dx !== 0 && !canScrollInDirection(e.target, box, dx, true)) {
        e.preventDefault();
      }
      return;
    }

    // Vertically scrollable container: NEVER cancel for slight horizontal thumb jitter;
    // only block vertical overscroll once real vertical intent (>= 3px) hits a boundary.
    if (hasVert) {
      if (totalDy < 3 && Math.abs(dy) < 2) return;
      var effectiveDy = Math.abs(dy) >= 1 ? dy : (touchOriginY - curY);
      if (effectiveDy !== 0 && !canScrollInDirection(e.target, box, effectiveDy, false)) {
        e.preventDefault();
      }
    }
  }, { passive: false, capture: true });

  function startObserver() {
    syncViewport();
    syncScrollLock();
    try {
      var mo = new MutationObserver(syncScrollLock);
      mo.observe(document.body, {
        attributes: true,
        subtree: true,
        attributeFilter: ["class", "hidden", "style"]
      });
    } catch (e) {}

    global.addEventListener("resize", function () {
      syncViewport();
      syncScrollLock();
    });
    global.addEventListener("orientationchange", scheduleViewportSync);

    if (global.visualViewport) {
      global.visualViewport.addEventListener("resize", syncViewport);
      global.visualViewport.addEventListener("scroll", syncViewport);
    }

    document.addEventListener("focusin", function (e) {
      if (isEditableEl(e.target)) scheduleViewportSync();
    }, true);
    document.addEventListener("focusout", function () {
      scheduleViewportSync();
    }, true);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", startObserver);
  } else {
    startObserver();
  }

  global.TopicScrollGuard = {
    sync: syncScrollLock,
    syncViewport: syncViewport
  };
})(window);
