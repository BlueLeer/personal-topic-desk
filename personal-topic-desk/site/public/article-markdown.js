/* ==========================================================================
   Personal Topic Desk — Editorial Markdown Engine (markdown-it + DOMPurify)
   Handles GFM tables, nested lists/quotes, 5 quote/callout archetypes,
   short/long collapsible image notes, poster+video merging, Vimeo params,
   prompt vs code blocks with copy/wrap, footnotes, lightbox & TOC.
   ========================================================================== */
(function (global) {
  "use strict";

  function esc(s) {
    return String(s || "").replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function normUrlSimple(u) {
    return String(u || "").trim().replace(/\/+$/, "");
  }

  function parseVideoEmbed(rawUrl) {
    var u = String(rawUrl || "").trim();
    if (!/^https?:\/\//i.test(u)) return null;
    var m;

    // YouTube watch / shorts / embed / youtu.be
    m = u.match(/(?:youtube\.com\/(?:watch\?(?:[^#]*&)?v=|shorts\/|embed\/)|youtu\.be\/)([A-Za-z0-9_-]{6,15})/i);
    if (m) {
      return {
        kind: "iframe",
        provider: "YouTube",
        embedUrl: "https://www.youtube.com/embed/" + encodeURIComponent(m[1]),
        originUrl: u
      };
    }

    // Bilibili BV
    m = u.match(/bilibili\.com\/video\/(BV[0-9A-Za-z]+)/i);
    if (m) {
      return {
        kind: "iframe",
        provider: "Bilibili",
        embedUrl: "https://player.bilibili.com/player.html?bvid=" + encodeURIComponent(m[1]) + "&high_quality=1&autoplay=0",
        originUrl: u
      };
    }

    // Vimeo — preserve required privacy/access query params like `h` and `app_id`
    m = u.match(/(?:vimeo\.com\/|player\.vimeo\.com\/video\/)(\d+)/i);
    if (m) {
      var qs = "";
      try {
        var parsed = new URL(u);
        var keep = new URLSearchParams();
        ["h", "app_id", "dnt", "autopause"].forEach(function (k) {
          if (parsed.searchParams.has(k)) keep.set(k, parsed.searchParams.get(k));
        });
        var s = keep.toString();
        if (s) qs = "?" + s;
      } catch (e) {}
      return {
        kind: "iframe",
        provider: "Vimeo",
        embedUrl: "https://player.vimeo.com/video/" + encodeURIComponent(m[1]) + qs,
        originUrl: u
      };
    }

    // Direct HTML5 video files or X video CDN
    if (/\.(?:mp4|webm|mov|m4v)(?:\?[^#]*)?(?:#.*)?$/i.test(u) || /^https?:\/\/video\.twimg\.com\//i.test(u)) {
      return {
        kind: "video",
        provider: "视频",
        embedUrl: u,
        originUrl: u
      };
    }
    return null;
  }

  function buildVideoEmbedEl(doc, info, label, posterUrl) {
    var caption = label && !/^(?:▶\s*)?(?:观看原视频|播放视频)$/.test(label.trim())
      ? label.trim()
      : (info.provider + " 视频");
    var wrap = doc.createElement("div");
    wrap.className = "video-embed";

    if (info.kind === "video") {
      var video = doc.createElement("video");
      video.controls = true;
      video.preload = "metadata";
      video.setAttribute("playsinline", "");
      video.src = info.embedUrl;
      if (posterUrl) video.poster = posterUrl;
      wrap.appendChild(video);
    } else {
      var frame = doc.createElement("div");
      frame.className = "video-embed-frame";
      var iframe = doc.createElement("iframe");
      iframe.src = info.embedUrl;
      iframe.title = caption;
      iframe.loading = "lazy";
      iframe.setAttribute("referrerpolicy", "strict-origin-when-cross-origin");
      iframe.setAttribute("allow", "accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; fullscreen");
      iframe.setAttribute("allowfullscreen", "");
      frame.appendChild(iframe);
      wrap.appendChild(frame);
    }

    var bar = doc.createElement("div");
    bar.className = "video-embed-bar";
    var capSpan = doc.createElement("span");
    capSpan.className = "video-embed-cap";
    capSpan.textContent = caption;
    var link = doc.createElement("a");
    link.href = info.originUrl;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = "原站观看 ↗";
    bar.appendChild(capSpan);
    bar.appendChild(link);
    wrap.appendChild(bar);
    return wrap;
  }

  // Extract standard Markdown footnotes [^id]: text outside fenced code blocks
  function extractStandardFootnotes(mdSrc) {
    var lines = mdSrc.split("\n");
    var outLines = [];
    var defs = {};
    var defOrder = [];
    var inFence = false;
    var fenceChar = "";

    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      var fm = ln.match(/^\s*(`{3,}|~{3,})/);
      if (fm) {
        if (!inFence) { inFence = true; fenceChar = fm[1][0]; }
        else if (fm[1][0] === fenceChar) { inFence = false; fenceChar = ""; }
        outLines.push(ln);
        continue;
      }
      if (inFence) {
        outLines.push(ln);
        continue;
      }
      var dm = ln.match(/^\[\^([^\]]+)\]:\s*(.*)$/);
      if (dm) {
        var key = dm[1].trim();
        var body = [dm[2]];
        while (i + 1 < lines.length && /^(?:\s{2,}|\t)\S/.test(lines[i + 1])) {
          i++;
          body.push(lines[i].trim());
        }
        if (!defs[key]) defOrder.push(key);
        defs[key] = body.join(" ").trim();
        continue;
      }
      outLines.push(ln);
    }

    if (!defOrder.length) {
      return { text: mdSrc, defs: defs, order: defOrder };
    }

    // Replace [^id] inline references outside code fences and inline code spans
    var finalLines = [];
    inFence = false;
    fenceChar = "";
    var refOrder = [];
    var refNum = {};

    for (var j = 0; j < outLines.length; j++) {
      var line = outLines[j];
      var fm2 = line.match(/^\s*(`{3,}|~{3,})/);
      if (fm2) {
        if (!inFence) { inFence = true; fenceChar = fm2[1][0]; }
        else if (fm2[1][0] === fenceChar) { inFence = false; fenceChar = ""; }
        finalLines.push(line);
        continue;
      }
      if (inFence) {
        finalLines.push(line);
        continue;
      }
      // Split by inline code spans so we don't touch `[^1]`
      var parts = line.split(/(`[^`]+`)/g);
      for (var k = 0; k < parts.length; k += 2) {
        parts[k] = parts[k].replace(/\[\^([^\]]+)\]/g, function (full, id) {
          var key = id.trim();
          if (!defs[key]) return full;
          if (!refNum[key]) {
            refOrder.push(key);
            refNum[key] = refOrder.length;
          }
          return "%%FNREF_" + refNum[key] + "_" + encodeURIComponent(key) + "%%";
        });
      }
      finalLines.push(parts.join(""));
    }

    return {
      text: finalLines.join("\n"),
      defs: defs,
      order: refOrder.length ? refOrder : defOrder,
      refNum: refNum
    };
  }

  // Strip internal engineering fallback explanations like `（按任务设定仅保留原图，未做图内替换）`
  function stripEngineeringNoteSuffix(rawText) {
    var s = String(rawText || "").trim();
    // Remove balanced parenthetical explanation if it mentions internal pipeline states
    var idx = s.indexOf("（");
    var openChar = "（", closeChar = "）";
    if (idx === -1) {
      idx = s.indexOf("(");
      openChar = "(";
      closeChar = ")";
    }
    if (idx === -1) return s;
    var depth = 0;
    var end = -1;
    for (var i = idx; i < s.length; i++) {
      if (s[i] === openChar) depth++;
      else if (s[i] === closeChar) {
        depth--;
        if (depth === 0) { end = i; break; }
      }
    }
    if (end === -1) return s;
    var inside = s.slice(idx + 1, end);
    if (/(未做图内替换|保留原图|按任务设定|以防.*偏移|以防文字失真|画质受损|避免篡改|V1)/.test(inside)) {
      return (s.slice(0, idx) + s.slice(end + 1)).replace(/[：:]\s*$/, "").trim();
    }
    return s;
  }

  function isStandaloneImgPara(el) {
    if (!el || el.tagName !== "P") return null;
    var kids = Array.prototype.filter.call(el.childNodes, function (n) {
      return !(n.nodeType === 3 && !n.textContent.trim()) && !(n.nodeType === 1 && n.tagName === "BR");
    });
    if (kids.length !== 1 && kids.length !== 2) return null;
    var first = kids[0];
    var inlineCaption = null;
    if (kids.length === 2) {
      if (kids[1].nodeType === 1 && kids[1].tagName === "EM") {
        inlineCaption = kids[1];
      } else {
        return null;
      }
    }
    if (first.nodeType === 1 && first.tagName === "IMG") {
      return { img: first, link: null, inlineCaption: inlineCaption };
    }
    if (first.nodeType === 1 && first.tagName === "A") {
      var aKids = Array.prototype.filter.call(first.childNodes, function (n) {
        return !(n.nodeType === 3 && !n.textContent.trim());
      });
      if (aKids.length === 1 && aKids[0].nodeType === 1 && aKids[0].tagName === "IMG") {
        return { img: aKids[0], link: first, inlineCaption: inlineCaption };
      }
    }
    return null;
  }

  function isStandaloneItalicPara(el) {
    if (!el || el.tagName !== "P") return false;
    var kids = Array.prototype.filter.call(el.childNodes, function (n) {
      return !(n.nodeType === 3 && !n.textContent.trim());
    });
    return kids.length === 1 && kids[0].nodeType === 1 && kids[0].tagName === "EM";
  }

  function isStandaloneVideoPara(el) {
    if (!el || el.tagName !== "P") return null;
    var kids = Array.prototype.filter.call(el.childNodes, function (n) {
      return !(n.nodeType === 3 && !n.textContent.trim()) && !(n.nodeType === 1 && n.tagName === "BR");
    });
    if (kids.length !== 1 && kids.length !== 2) return null;
    var first = kids[0];
    var inlineCapText = "";
    if (kids.length === 2) {
      if (kids[1].nodeType === 1 && kids[1].tagName === "EM") {
        inlineCapText = (kids[1].textContent || "").trim();
      } else {
        return null;
      }
    }
    if (first.nodeType === 1 && first.tagName === "A" && !first.querySelector("img")) {
      var info = parseVideoEmbed(first.getAttribute("href") || "");
      if (info) {
        var lbl = inlineCapText || (first.textContent || "").trim();
        return { info: info, label: lbl };
      }
    }
    return null;
  }

  function looksLikeNumericCell(text) {
    var t = String(text || "").trim();
    if (!t || t === "—" || t === "-" || t === "N/A" || t === "--") return true;
    // Match pure stats, percentages, counts, ranges, CI like "46.7%（35.8%–57.1%）", "-8.9 pts", "<2 分钟"
    if (/^[+-<>≥≤~≈$¥€]?\s*\d[\d,.]*(?:\s*[%万亿KkMmBb]|\s*pts|\s*小时|\s*分钟|\s*个月|\s*年)?(?:\s*[–—~-]\s*[+-<>≥≤~≈$¥€]?\d[\d,.]*%?)?(?:\s*[（(][\d.,%–—~\-\s]+[)）])?$/.test(t)) {
      return true;
    }
    return false;
  }

  function looksLikePromptBlock(lang, rawText, prevEl) {
    var l = (lang || "").toLowerCase();
    var prevTxt = prevEl ? (prevEl.textContent || "").trim() : "";
    var prevIsPromptLabel = /^(?:提示词|完整提示词|示例提示词|prompt|system prompt)[：:]?$/i.test(prevTxt);
    if (l === "prompt") return true;
    if (prevIsPromptLabel && (!l || l === "text" || l === "txt" || l === "markdown" || l === "md")) {
      return true;
    }
    if (!l || l === "text" || l === "txt") {
      var cjkCount = (rawText.match(/[\u4e00-\u9fff]/g) || []).length;
      var codeSignals = (rawText.match(/[{};=<>]|^\s*(?:import|from|def|class|const|let|var|function|git|cd|bash|curl|npm|python3?|codex|powershell)\b/gm) || []).length;
      if (cjkCount >= 18 && codeSignals <= 2) return true;
    }
    return false;
  }

  function createCopyBtn(doc, label, rawText) {
    var btn = doc.createElement("button");
    btn.type = "button";
    btn.className = "md-code-btn";
    btn.textContent = label;
    btn.setAttribute("data-copy-label", label);
    btn._copyText = rawText;
    return btn;
  }

  function makeMarkdownIt() {
    if (typeof global.markdownit === "function") {
      return global.markdownit({
        html: false,
        linkify: true,
        typographer: false,
        breaks: false
      });
    }
    return null;
  }

  function renderBasicMarkdown(mdText, opts) {
    opts = opts || {};
    var doc = opts.doc || global.document;
    var apiBase = opts.apiBase || "";
    var mdIt = makeMarkdownIt();
    if (!mdIt) return "<p>" + esc(mdText) + "</p>";
    var raw = mdIt.render(String(mdText || ""));
    var safe = global.DOMPurify
      ? global.DOMPurify.sanitize(raw, { FORBID_TAGS: ["style", "script", "iframe", "object", "embed", "form", "input"] })
      : raw;
    if (!doc) return safe;
    var box = doc.createElement("div");
    box.innerHTML = safe;
    box.querySelectorAll("a[href]").forEach(function (a) {
      var href = a.getAttribute("href") || "";
      if (/^https?:\/\//i.test(href)) {
        a.target = "_blank";
        a.rel = "noopener noreferrer";
      }
    });
    if (apiBase) {
      box.querySelectorAll("img[src]").forEach(function (img) {
        var s = img.getAttribute("src") || "";
        if (s.indexOf("/api/") === 0) img.setAttribute("src", apiBase + s);
      });
    }
    return box.innerHTML;
  }

  function renderArticle(mdSrc, opts) {
    opts = opts || {};
    var doc = opts.doc || global.document;
    var apiBase = opts.apiBase || "";
    var foldCharLimit = opts.foldCharLimit || 300;
    var foldItemLimit = opts.foldItemLimit || 5;
    var imageDims = opts.imageDims || {};

    var src = String(mdSrc || "").replace(/\r\n/g, "\n");
    src = src.replace(/^---\n[\s\S]*?\n---\n+/, "");

    var fnData = extractStandardFootnotes(src);
    var mdIt = makeMarkdownIt();
    var rawHtml = mdIt ? mdIt.render(fnData.text) : ("<pre>" + esc(src) + "</pre>");
    var cleanHtml = global.DOMPurify
      ? global.DOMPurify.sanitize(rawHtml, {
          FORBID_TAGS: ["style", "script", "iframe", "object", "embed", "form", "input"],
          ADD_ATTR: ["target", "rel"]
        })
      : rawHtml;

    var root = doc.createElement("div");
    root.innerHTML = cleanHtml;

    // 1. Extract & deduplicate generated top H1 + metadata line + divider
    var extractedTitle = "";
    var removedHeader = false;
    var first = root.firstElementChild;
    if (first && first.tagName === "H1") {
      extractedTitle = (first.textContent || "").trim();
      first.remove();
      removedHeader = true;
    }
    first = root.firstElementChild;
    if (first && first.tagName === "P") {
      var metaTxt = (first.textContent || "").trim();
      var looksLikeMeta =
        metaTxt.length < 220 &&
        (metaTxt.indexOf("查看原文") !== -1 ||
          /^(?:作者|Source)[：:]/.test(metaTxt) ||
          (metaTxt.indexOf("·") !== -1 && first.querySelector("a[href]") && /\d{4}-\d{2}-\d{2}/.test(metaTxt)));
      if (looksLikeMeta) {
        first.remove();
        removedHeader = true;
      }
    }
    first = root.firstElementChild;
    if (removedHeader && first && first.tagName === "HR") {
      first.remove();
    }

    // 2. Fix relative /api/ image paths & harden external links
    root.querySelectorAll("img[src]").forEach(function (img) {
      var s = img.getAttribute("src") || "";
      if (apiBase && s.indexOf("/api/") === 0) {
        img.setAttribute("src", apiBase + s);
      }
      img.setAttribute("loading", "lazy");
      img.setAttribute("decoding", "async");
    });
    root.querySelectorAll("a[href]").forEach(function (a) {
      var href = (a.getAttribute("href") || "").trim();
      if (/^https?:\/\//i.test(href)) {
        a.target = "_blank";
        a.rel = "noopener noreferrer";
      } else if (href && href[0] !== "#" && href.indexOf("/") !== 0) {
        // Strip unsafe non-http protocols if any slipped through
        if (/^(?:javascript|vbscript|data):/i.test(href)) {
          a.removeAttribute("href");
        }
      }
    });

    // 3. Process standalone videos & merge immediately preceding same-URL poster image
    Array.prototype.slice.call(root.children).forEach(function (child) {
      var vid = isStandaloneVideoPara(child);
      if (!vid) return;
      var posterUrl = "";
      var prev = child.previousElementSibling;
      var prevImgInfo = isStandaloneImgPara(prev);
      if (prevImgInfo && prevImgInfo.link) {
        var prevHref = normUrlSimple(prevImgInfo.link.getAttribute("href") || "");
        if (prevHref && prevHref === normUrlSimple(vid.info.originUrl)) {
          posterUrl = prevImgInfo.img.getAttribute("src") || "";
          prev.remove();
        }
      }
      var embedEl = buildVideoEmbedEl(doc, vid.info, vid.label, posterUrl);
      // Merge immediately following italic caption paragraph into video bar
      var next = child.nextElementSibling;
      if (isStandaloneItalicPara(next)) {
        var capEl = embedEl.querySelector(".video-embed-cap");
        var extraCap = (next.textContent || "").trim();
        if (capEl && extraCap) capEl.textContent = extraCap;
        next.remove();
      }
      child.replaceWith(embedEl);
    });

    // 4. Differentiate 5 blockquote archetypes + clean legacy VIDEO blockquotes
    Array.prototype.slice.call(root.querySelectorAll("blockquote")).forEach(function (bq) {
      // Remove empty paragraphs inside blockquote
      Array.prototype.slice.call(bq.querySelectorAll("p")).forEach(function (p) {
        if (!p.textContent.trim() && !p.querySelector("img")) p.remove();
      });
      if (!bq.children.length && !bq.textContent.trim()) {
        bq.remove();
        return;
      }

      var firstP = bq.firstElementChild;
      var firstText = firstP ? (firstP.textContent || "").trim() : "";
      var firstStrong = firstP && firstP.firstElementChild && firstP.firstElementChild.tagName === "STRONG"
        ? (firstP.firstElementChild.textContent || "").trim()
        : "";

      // 4a. Legacy VIDEO / media_embed blockquote
      if (/^(?:VIDEO|AUDIO|MEDIA|EMBED)$/i.test(firstStrong) || /^\s*VIDEO[：:]/i.test(firstText)) {
        var aTag = bq.querySelector("a[href]");
        var vUrl = aTag ? (aTag.getAttribute("href") || "") : "";
        var vInfo = parseVideoEmbed(vUrl);
        if (vInfo) {
          bq.replaceWith(buildVideoEmbedEl(doc, vInfo, "", ""));
          return;
        }
        var cleanDesc = (bq.textContent || "")
          .replace(/^\s*(?:VIDEO|AUDIO|MEDIA|EMBED)\s*[：:]\s*/i, "")
          .replace(/[（(]\s*查看原媒体\s*[)）]\s*$/, "")
          .trim();
        var mediaCard = doc.createElement("div");
        mediaCard.className = "md-media-link";
        var descSpan = doc.createElement("span");
        descSpan.textContent = cleanDesc || "原文包含内嵌视频媒体";
        mediaCard.appendChild(descSpan);
        if (vUrl) {
          var mLink = doc.createElement("a");
          mLink.href = vUrl;
          mLink.target = "_blank";
          mLink.rel = "noopener noreferrer";
          mLink.textContent = "在原帖观看视频 ↗";
          mediaCard.appendChild(mLink);
        }
        bq.replaceWith(mediaCard);
        return;
      }

      // 4b. Subtitle translation (`字幕中译`)
      if (firstStrong === "字幕中译" || /^字幕中译(?:[：:]|$)/.test(firstText)) {
        var subCard = doc.createElement("aside");
        subCard.className = "md-subtitle-card";
        var subHead = doc.createElement("div");
        subHead.className = "md-card-kicker";
        subHead.textContent = "字幕中译";
        subCard.appendChild(subHead);
        var subBody = doc.createElement("div");
        subBody.className = "md-card-body";
        var extraInFirst = firstText.replace(/^字幕中译[：:]?\s*/, "").trim();
        if (extraInFirst) {
          var p0 = doc.createElement("p");
          p0.textContent = extraInFirst;
          subBody.appendChild(p0);
        }
        if (firstP) firstP.remove();
        while (bq.firstChild) subBody.appendChild(bq.firstChild);
        subCard.appendChild(subBody);
        bq.replaceWith(subCard);
        return;
      }

      // 4c. Image text annotation (`图中文字译注`)
      if (firstStrong === "图中文字译注" || /^图中文字译注/.test(firstText)) {
        var cleanedHeader = stripEngineeringNoteSuffix(firstText);
        var headerRemainder = cleanedHeader.replace(/^图中文字译注[：:]?\s*/, "").trim();
        if (firstP) firstP.remove();

        var bodyFrag = doc.createElement("div");
        bodyFrag.className = "md-img-note-body";
        if (headerRemainder) {
          var hp = doc.createElement("p");
          hp.textContent = headerRemainder;
          bodyFrag.appendChild(hp);
        }
        while (bq.firstChild) bodyFrag.appendChild(bq.firstChild);

        var noteTextLen = (bodyFrag.textContent || "").replace(/\s+/g, "").length;
        var noteLiCount = bodyFrag.querySelectorAll("li").length;
        var isLongNote = noteTextLen > foldCharLimit || noteLiCount > foldItemLimit;
        var prevSib = bq.previousElementSibling;
        var attachedToImg = !!(isStandaloneImgPara(prevSib) || isStandaloneItalicPara(prevSib));

        var noteEl;
        if (isLongNote) {
          noteEl = doc.createElement("details");
          noteEl.className = "md-img-note is-collapsible" + (attachedToImg ? " is-attached" : "");
          var sum = doc.createElement("summary");
          var sumLeft = doc.createElement("span");
          sumLeft.className = "md-img-note-title";
          sumLeft.textContent = "图中文字译注";
          var sumMeta = doc.createElement("span");
          sumMeta.className = "md-img-note-meta";
          var partsMeta = [];
          if (noteLiCount > 0) partsMeta.push(noteLiCount + " 项");
          partsMeta.push("约 " + noteTextLen + " 字");
          sumMeta.textContent = partsMeta.join(" · ") + " · 展开查看";
          sum.appendChild(sumLeft);
          sum.appendChild(sumMeta);
          noteEl.appendChild(sum);
          noteEl.appendChild(bodyFrag);
        } else {
          noteEl = doc.createElement("aside");
          noteEl.className = "md-img-note is-expanded" + (attachedToImg ? " is-attached" : "");
          var head = doc.createElement("div");
          head.className = "md-img-note-head";
          head.textContent = "图中文字译注";
          noteEl.appendChild(head);
          noteEl.appendChild(bodyFrag);
        }
        bq.replaceWith(noteEl);
        return;
      }

      // 4d. Quoted X post (`引用 ...`)
      if (/^引用\s+/.test(firstStrong)) {
        var qCard = doc.createElement("aside");
        qCard.className = "md-quoted-post";
        var qHead = doc.createElement("div");
        qHead.className = "md-quoted-head";
        qHead.innerHTML = firstP.innerHTML;
        firstP.remove();
        var qBody = doc.createElement("div");
        qBody.className = "md-quoted-body";
        while (bq.firstChild) qBody.appendChild(bq.firstChild);
        qCard.appendChild(qHead);
        qCard.appendChild(qBody);
        bq.replaceWith(qCard);
        return;
      }

      // 4e. Completeness notice (`完整性提示`)
      if (firstStrong === "完整性提示" || /^完整性提示[：:]/.test(firstText)) {
        var warn = doc.createElement("aside");
        warn.className = "md-notice-warn";
        while (bq.firstChild) warn.appendChild(bq.firstChild);
        bq.replaceWith(warn);
        return;
      }

      // 4f. Default author quote / interview quote
      bq.className = "md-quote";
      var lastP = bq.lastElementChild;
      if (lastP && lastP.tagName === "P" && bq.children.length >= 2) {
        var lt = (lastP.textContent || "").trim();
        if (/^(?:——|—|--)\s*\S/.test(lt)) {
          lastP.className = "md-quote-attr";
        }
      }
    });

    // 5. Wrap standalone images into <figure> + <figcaption> & collect lightbox gallery
    var imagesList = [];
    Array.prototype.slice.call(root.children).forEach(function (child) {
      var imgInfo = isStandaloneImgPara(child);
      if (!imgInfo) return;

      var fig = doc.createElement("figure");
      fig.className = "art-figure";
      var imgEl = imgInfo.img;
      var linkHref = imgInfo.link ? (imgInfo.link.getAttribute("href") || "") : "";
      var altText = (imgEl.getAttribute("alt") || "").trim();

      var captionText = "";
      var captionNode = null;
      if (imgInfo.inlineCaption) {
        captionText = (imgInfo.inlineCaption.textContent || "").trim();
        captionNode = doc.createElement("figcaption");
        captionNode.className = "art-figcaption";
        captionNode.innerHTML = imgInfo.inlineCaption.innerHTML;
      } else {
        var next = child.nextElementSibling;
        if (isStandaloneItalicPara(next)) {
          captionText = (next.textContent || "").trim();
          captionNode = doc.createElement("figcaption");
          captionNode.className = "art-figcaption";
          captionNode.innerHTML = next.firstElementChild.innerHTML;
          next.remove();
        }
      }

      var lbIdx = imagesList.length;
      imagesList.push({
        src: imgEl.getAttribute("src") || "",
        alt: altText,
        caption: captionText,
        linkUrl: linkHref
      });

      var imgStage = doc.createElement("div");
      imgStage.className = "art-figure-stage";
      imgEl.className = "art-figure-img";
      imgEl.setAttribute("data-lb-idx", String(lbIdx));
      imgEl.setAttribute("title", "点击放大查看高清图片");
      var imgSrc = imgEl.getAttribute("src") || "";
      var imgFile = imgSrc.split("/").pop().split("?")[0];
      var dimMatch = imageDims[imgFile];
      if (!dimMatch) {
        var idM = imgFile.match(/^(img\d+)/i);
        if (idM) dimMatch = imageDims[idM[1]];
      }
      if (Array.isArray(dimMatch) && dimMatch[0] > 0 && dimMatch[1] > 0) {
        imgEl.setAttribute("width", String(dimMatch[0]));
        imgEl.setAttribute("height", String(dimMatch[1]));
      }
      imgStage.appendChild(imgEl);

      if (linkHref) {
        var badge = doc.createElement("a");
        badge.className = "art-figure-ext";
        badge.href = linkHref;
        badge.target = "_blank";
        badge.rel = "noopener noreferrer";
        badge.textContent = "查看原帖 ↗";
        imgStage.appendChild(badge);
      }

      fig.appendChild(imgStage);
      if (captionNode) fig.appendChild(captionNode);
      child.replaceWith(fig);
    });

    // Style thread-break caption paragraphs cleanly
    Array.prototype.slice.call(root.children).forEach(function (child) {
      if (isStandaloneItalicPara(child)) {
        var t = (child.textContent || "").trim();
        if (/^串推\s*#\d+/.test(t)) {
          child.className = "md-thread-marker";
        }
      }
    });

    // 6. Tables: wrap in scroll container, detect numeric cols & empty-header nav grids
    root.querySelectorAll("table").forEach(function (table) {
      var wrap = doc.createElement("div");
      wrap.className = "md-table-wrap";
      table.parentNode.insertBefore(wrap, table);
      wrap.appendChild(table);

      var thead = table.querySelector("thead");
      var ths = thead ? Array.prototype.slice.call(thead.querySelectorAll("th")) : [];
      var allEmptyHeader = ths.length > 0 && ths.every(function (th) { return !(th.textContent || "").trim(); });
      if (allEmptyHeader) {
        thead.style.display = "none";
        table.classList.add("is-nav-grid");
        return;
      }

      var rows = Array.prototype.slice.call(table.querySelectorAll("tbody tr"));
      if (!rows.length || !ths.length) return;
      for (var col = 0; col < ths.length; col++) {
        var numHits = 0;
        var nonEmpty = 0;
        rows.forEach(function (tr) {
          var td = tr.children[col];
          if (!td) return;
          var txt = (td.textContent || "").trim();
          if (!txt) return;
          nonEmpty++;
          if (looksLikeNumericCell(txt)) numHits++;
        });
        if (nonEmpty > 0 && numHits / nonEmpty >= 0.7) {
          ths[col].classList.add("num-col");
          rows.forEach(function (tr) {
            if (tr.children[col]) tr.children[col].classList.add("num-col");
          });
        }
      }
    });

    // 7. Code blocks vs Natural-Language Prompt cards (copy + wrap controls)
    Array.prototype.slice.call(root.querySelectorAll("pre")).forEach(function (pre) {
      var codeEl = pre.querySelector("code");
      var rawText = (codeEl ? codeEl.textContent : pre.textContent) || "";
      var langMatch = codeEl ? (codeEl.className || "").match(/language-([A-Za-z0-9_+-]+)/) : null;
      var lang = langMatch ? langMatch[1] : "";
      var prev = pre.previousElementSibling;
      var isPrompt = looksLikePromptBlock(lang, rawText, prev);

      var box = doc.createElement("div");
      box.className = "md-code-wrap " + (isPrompt ? "is-prompt" : "is-code");

      var head = doc.createElement("div");
      head.className = "md-code-head";
      var lbl = doc.createElement("span");
      lbl.className = "md-code-lang";
      lbl.textContent = isPrompt ? "提示词" : (lang ? lang.toUpperCase() : "CODE");
      head.appendChild(lbl);

      var actions = doc.createElement("div");
      actions.className = "md-code-actions";
      if (!isPrompt) {
        var wrapBtn = doc.createElement("button");
        wrapBtn.type = "button";
        wrapBtn.className = "md-code-btn";
        wrapBtn.setAttribute("data-toggle-wrap", "1");
        wrapBtn.textContent = "自动换行";
        actions.appendChild(wrapBtn);
      }
      actions.appendChild(createCopyBtn(doc, isPrompt ? "复制提示词" : "复制", rawText));
      head.appendChild(actions);

      pre.parentNode.insertBefore(box, pre);
      box.appendChild(head);
      box.appendChild(pre);

      // Remove redundant standalone "**提示词**" label right above a prompt card
      if (isPrompt && prev && prev.tagName === "P" && /^(?:提示词|完整提示词|prompt)[：:]?$/i.test((prev.textContent || "").trim())) {
        prev.remove();
      }
    });

    // 8. Headings -> stable IDs, TOC & Long Prompt Catalog Index linking
    var toc = [];
    var hSeq = 0;
    Array.prototype.slice.call(root.querySelectorAll("h2, h3, h4")).forEach(function (h) {
      if (h.closest(".md-img-note, .md-subtitle-card, .md-quoted-post")) return;
      hSeq++;
      var id = "sec-" + hSeq;
      h.id = id;
      var lvl = Number(h.tagName.slice(1));
      toc.push({ id: id, level: lvl, text: (h.textContent || "").trim() });
    });

    // Enhance large unlinked catalog bullet lists (e.g. awesome-astra-prompts 100-item "浏览案例")
    Array.prototype.slice.call(root.querySelectorAll("ul")).forEach(function (ul) {
      if (ul.closest(".md-img-note, .md-quoted-post")) return;
      var lis = Array.prototype.filter.call(ul.children, function (c) { return c.tagName === "LI"; });
      if (lis.length < 20) return;
      // Only trigger if list items are mostly plain text (missing links)
      var linkedCnt = lis.filter(function (li) { return !!li.querySelector("a[href]"); }).length;
      if (linkedCnt > lis.length * 0.3) return;

      // Collect H3 headings that appear after this UL
      var allH3 = Array.prototype.slice.call(root.querySelectorAll("h3"));
      var afterH3 = allH3.filter(function (h) {
        return !!(ul.compareDocumentPosition(h) & 4); // Node.DOCUMENT_POSITION_FOLLOWING = 4
      });
      if (afterH3.length < Math.floor(lis.length * 0.6)) return;

      var h3Cursor = 0;
      var matched = 0;
      lis.forEach(function (li) {
        var raw = (li.textContent || "").trim();
        var cleanLi = raw.replace(/\s*·\s*GitHub\s*$/i, "").trim().toLowerCase();
        var foundIdx = -1;
        for (var idx = h3Cursor; idx < afterH3.length; idx++) {
          var ht = (afterH3[idx].textContent || "").trim().toLowerCase();
          if (ht === cleanLi || ht.indexOf(cleanLi) === 0 || cleanLi.indexOf(ht) === 0) {
            foundIdx = idx;
            break;
          }
        }
        if (foundIdx !== -1) {
          var targetH = afterH3[foundIdx];
          h3Cursor = foundIdx + 1;
          matched++;
          var a = doc.createElement("a");
          a.href = "#" + targetH.id;
          a.textContent = raw;
          li.innerHTML = "";
          li.appendChild(a);
        }
      });

      if (matched >= 15) {
        var det = doc.createElement("details");
        det.className = "md-catalog-index";
        var sum = doc.createElement("summary");
        sum.textContent = "案例快速索引（共 " + lis.length + " 项 · 点击展开与筛选）";
        var searchBox = doc.createElement("input");
        searchBox.type = "search";
        searchBox.className = "md-catalog-search";
        searchBox.placeholder = "输入关键词筛选 " + lis.length + " 个案例…";
        ul.parentNode.insertBefore(det, ul);
        det.appendChild(sum);
        det.appendChild(searchBox);
        det.appendChild(ul);
      }
    });

    // 9a. Hydrate standard [^id] footnotes
    if (fnData.order && fnData.order.length) {
      // Replace %%FNREF_N_KEY%% markers inside text nodes
      var walker = doc.createTreeWalker(root, 4, null); // NodeFilter.SHOW_TEXT = 4
      var textNodes = [];
      var curNode;
      while ((curNode = walker.nextNode())) {
        if (curNode.nodeValue && curNode.nodeValue.indexOf("%%FNREF_") !== -1) {
          textNodes.push(curNode);
        }
      }
      textNodes.forEach(function (tn) {
        var frag = doc.createDocumentFragment();
        var val = tn.nodeValue;
        var re = /%%FNREF_(\d+)_([^%]+)%%/g;
        var lastIdx = 0;
        var m;
        while ((m = re.exec(val)) !== null) {
          if (m.index > lastIdx) frag.appendChild(doc.createTextNode(val.slice(lastIdx, m.index)));
          var num = m[1];
          var sup = doc.createElement("sup");
          sup.className = "md-fn-ref";
          var a = doc.createElement("a");
          a.href = "#fn-" + num;
          a.id = "fnref-" + num;
          a.textContent = num;
          sup.appendChild(a);
          frag.appendChild(sup);
          lastIdx = m.index + m[0].length;
        }
        if (lastIdx < val.length) frag.appendChild(doc.createTextNode(val.slice(lastIdx)));
        tn.parentNode.replaceChild(frag, tn);
      });

      var fnSec = doc.createElement("section");
      fnSec.className = "md-footnotes";
      var fnTitle = doc.createElement("h2");
      fnTitle.textContent = "脚注";
      fnSec.appendChild(fnTitle);
      var fnOl = doc.createElement("ol");
      fnData.order.forEach(function (key, idx) {
        var num = idx + 1;
        var li = doc.createElement("li");
        li.id = "fn-" + num;
        li.innerHTML = renderBasicMarkdown(fnData.defs[key] || "", { doc: doc, apiBase: apiBase }).replace(/^<p>|<\/p>\s*$/g, "");
        var back = doc.createElement("a");
        back.className = "md-fn-back";
        back.href = "#fnref-" + num;
        back.textContent = " ↩";
        back.setAttribute("aria-label", "返回正文脚注 " + num);
        li.appendChild(back);
        fnOl.appendChild(li);
      });
      fnSec.appendChild(fnOl);
      root.appendChild(fnSec);
    }

    // 9b. Upgrade historical "## 脚注" + "<ol>" + "[1]..[N]" references cleanly
    Array.prototype.slice.call(root.querySelectorAll("h2, h3")).forEach(function (h) {
      if (!/^(?:脚注|注释|footnotes?)$/i.test((h.textContent || "").trim())) return;
      var ol = h.nextElementSibling;
      if (!ol || ol.tagName !== "OL") return;
      var fnItems = Array.prototype.filter.call(ol.children, function (c) { return c.tagName === "LI"; });
      if (!fnItems.length || fnItems.length > 30) return;

      ol.classList.add("md-footnotes-ol");
      fnItems.forEach(function (li, idx) {
        var n = idx + 1;
        li.id = "fn-" + n;
        var back = doc.createElement("a");
        back.className = "md-fn-back";
        back.href = "#fnref-" + n;
        back.textContent = " ↩";
        back.setAttribute("aria-label", "返回正文脚注 " + n);
        li.appendChild(back);
      });

      var maxN = fnItems.length;
      var usedRef = {};
      var tw = doc.createTreeWalker(root, 4, null);
      var tNodes = [];
      var nd;
      while ((nd = tw.nextNode())) {
        if (!nd.nodeValue || nd.nodeValue.indexOf("[") === -1) continue;
        var p = nd.parentElement;
        if (!p || p.closest("pre, code, a, .md-footnotes-ol, .md-footnotes")) continue;
        tNodes.push(nd);
      }
      tNodes.forEach(function (tn) {
        var val = tn.nodeValue;
        var re = /\[(\d{1,2})\](?!\()/g;
        if (!re.test(val)) return;
        re.lastIndex = 0;
        var frag = doc.createDocumentFragment();
        var lastIdx = 0;
        var m;
        var changed = false;
        while ((m = re.exec(val)) !== null) {
          var n = parseInt(m[1], 10);
          if (n >= 1 && n <= maxN) {
            changed = true;
            if (m.index > lastIdx) frag.appendChild(doc.createTextNode(val.slice(lastIdx, m.index)));
            var sup = doc.createElement("sup");
            sup.className = "md-fn-ref";
            var a = doc.createElement("a");
            a.href = "#fn-" + n;
            if (!usedRef[n]) {
              a.id = "fnref-" + n;
              usedRef[n] = true;
            }
            a.textContent = String(n);
            sup.appendChild(a);
            frag.appendChild(sup);
            lastIdx = m.index + m[0].length;
          }
        }
        if (changed) {
          if (lastIdx < val.length) frag.appendChild(doc.createTextNode(val.slice(lastIdx)));
          tn.parentNode.replaceChild(frag, tn);
        }
      });
    });

    return {
      fragment: root,
      titleFromMd: extractedTitle,
      toc: toc,
      images: imagesList
    };
  }

  global.ArticleMarkdown = {
    renderArticle: renderArticle,
    renderBasicMarkdown: renderBasicMarkdown,
    parseVideoEmbed: parseVideoEmbed
  };
})(typeof window !== "undefined" ? window : globalThis);
