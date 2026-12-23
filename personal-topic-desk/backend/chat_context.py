#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Article identity resolution and smart context assembly for AI companion chat."""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from typing import Any, Dict, List, Optional, Tuple

import bookmarks
import config
import storage

FULL_ARTICLE_SOFT_LIMIT = 20000
MAX_PROMPT_CONTEXT_CHARS = 16500
MAX_QUESTION_CHARS = 2000
MAX_QUOTE_CHARS = 3000

_STYLE_INSTRUCTIONS = {
    "brief": (
        "【默认精简模式】\n"
        "- 概念、术语或单段解释：控制在 **60–150 字**，直接讲人话，先一句话点破核心意思，必要时补 1 句语境联系。\n"
        "- 复杂问题或全文概括：**1 句核心结论 + 最多 3 条短要点**，总长度尽量控制在 **180 字以内**。\n"
        "- 不写开场客套，不重复粘贴原文段落。"
    ),
    "detail": (
        "【展开细说模式】\n"
        "- 用户希望进一步理解细节：给出清晰有条理的拆解（约 **250–450 字**），讲清背后的机制、因果或局限，必要时附 1 个简短例子，但依然保持凝练不水字数。"
    ),
    "example": (
        "【举例说明模式】\n"
        "- 用 **1 个贴近日常工作或 AI 实践的具体例子**（约 **80–160 字**）帮助直觉理解原文这段观点，最后用 1 句话点回原文结论。"
    ),
}

_OVERVIEW_RE = re.compile(
    r"(概括|总结|主旨|核心观点|大意|讲了什么|说了什么|主要内容|脉络|提炼|亮点|要点|整体|全文|tl;?dr|summary)",
    re.IGNORECASE,
)


def _clean_markdown_for_context(md: str) -> str:
    """Strip inline data URIs and excessive blank lines while keeping readable prose & alt captions."""
    if not md:
        return ""
    s = re.sub(r"!\[([^\]]*)\]\(data:[^)]+\)", r"[配图: \1]", md)
    s = re.sub(r"!\[([^\]]*)\]\(\./images/[^)]+\)", lambda m: f"[配图: {m.group(1)}]" if m.group(1).strip() else "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _sha256_short(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="ignore")).hexdigest()[:16]


def _find_issue_item(
    article_id: str = "",
    job_dir_name: str = "",
    norm_url: str = "",
) -> Optional[Dict[str, Any]]:
    issues = storage.load_issues()
    for iss in issues:
        for sec in iss.get("sections", []):
            for it in sec.get("items", []):
                if article_id and str(it.get("id") or "") == article_id:
                    return it
    if norm_url:
        for iss in issues:
            for sec in iss.get("sections", []):
                for it in sec.get("items", []):
                    if storage.normalize_url(it.get("url") or "") == norm_url:
                        return it
    if job_dir_name:
        disk = storage.scan_existing_translations()
        for rec in disk.values():
            if rec.get("jobDirName") == job_dir_name:
                target_norm = rec.get("normalizedUrl") or ""
                if target_norm:
                    for iss in issues:
                        for sec in iss.get("sections", []):
                            for it in sec.get("items", []):
                                if storage.normalize_url(it.get("url") or "") == target_norm:
                                    return it
                break
    return None


def _find_bookmark_record(
    bookmark_url: str = "",
    norm_url: str = "",
    article_id: str = "",
    job_dir_name: str = "",
) -> Optional[Dict[str, Any]]:
    try:
        store = bookmarks.load_store()
    except Exception:
        return None
    bm_map = store.get("bookmarks") or {}
    for candidate in (bookmark_url, norm_url):
        n = storage.normalize_url(candidate)
        if n and n in bm_map:
            return bm_map[n]
    if article_id:
        for rec in bm_map.values():
            if str(rec.get("sourceItemId") or "") == article_id:
                return rec
            snap = rec.get("snapshot") or {}
            if str(snap.get("id") or "") == article_id:
                return rec
    if job_dir_name:
        disk = storage.scan_existing_translations()
        for rec in disk.values():
            if rec.get("jobDirName") == job_dir_name:
                n = rec.get("normalizedUrl") or ""
                if n and n in bm_map:
                    return bm_map[n]
                break
    return None


def resolve_article(
    article_id: str = "",
    job_dir_name: str = "",
    url: str = "",
    bookmark_url: str = "",
) -> Dict[str, Any]:
    """Resolve canonical article identity (`normalizedUrl`), metadata, and disk text."""
    article_id = str(article_id or "").strip()
    job_dir_name = str(job_dir_name or "").strip()
    url = str(url or "").strip()
    bookmark_url = str(bookmark_url or "").strip()

    if job_dir_name and ("/" in job_dir_name or "\\" in job_dir_name or ".." in job_dir_name):
        raise ValueError("非法的译文目录名")

    job_dir: Optional[pathlib.Path] = None
    src_meta: Dict[str, Any] = {}
    zh_md = ""
    title_from_md = ""
    completeness = "complete"

    if job_dir_name:
        job_dir = storage.resolve_article_job_dir(job_dir_name)

    # First-pass lookup via url / id / bookmark if job_dir wasn't supplied
    hint_norm = storage.normalize_url(bookmark_url or url)
    issue_item = _find_issue_item(article_id=article_id, job_dir_name=job_dir_name, norm_url=hint_norm)
    bm_rec = _find_bookmark_record(
        bookmark_url=bookmark_url,
        norm_url=hint_norm or (storage.normalize_url(issue_item.get("url") or "") if issue_item else ""),
        article_id=article_id,
        job_dir_name=job_dir_name,
    )

    # If no explicit job_dir_name, try to find latest completed translation on disk by URL
    if not job_dir:
        disk_norm = storage.normalize_url(
            (issue_item.get("url") if issue_item else "")
            or (bm_rec.get("url") if bm_rec else "")
            or bookmark_url
            or url
        )
        if disk_norm:
            disk = storage.scan_existing_translations()
            rec = disk.get(disk_norm)
            if rec and rec.get("jobDirName"):
                job_dir_name = rec["jobDirName"]
                job_dir = storage.resolve_article_job_dir(job_dir_name)

    src_url = ""
    if job_dir and job_dir.is_dir():
        src_path = job_dir / "work" / "source.json"
        if src_path.is_file():
            try:
                src_meta = json.loads(src_path.read_text(encoding="utf-8"))
                if not isinstance(src_meta, dict):
                    src_meta = {}
            except Exception:
                src_meta = {}
        src_url = str(src_meta.get("source_url") or src_meta.get("url") or "").strip()
        completeness = str(src_meta.get("completeness") or "complete").strip() or "complete"

        zh_path = job_dir / "article.zh.md"
        if zh_path.is_file():
            zh_md = zh_path.read_text(encoding="utf-8", errors="ignore")
            for line in zh_md.splitlines():
                if line.startswith("# "):
                    title_from_md = line[2:].strip()
                    break

    # Cross-check URLs across sources to prevent binding wrong conversation
    norm_src = storage.normalize_url(src_url)
    norm_issue = storage.normalize_url((issue_item or {}).get("url") or "")
    norm_bm = storage.normalize_url(bookmark_url or (bm_rec or {}).get("url") or "")
    norm_req = storage.normalize_url(url)

    distinct = [x for x in {norm_src, norm_issue, norm_bm} if x]
    # Only fail when an explicit job_dir source_url conflicts with an explicit bookmark/issue url
    if norm_src and len(distinct) > 1:
        # Prefer source_url if issue/bookmark mismatch came from stale query id; only reject explicit contradiction
        if bookmark_url and norm_bm and norm_src != norm_bm:
            raise ValueError("文章译文与收藏链接不一致，请刷新页面后重试")

    canonical_url = src_url or (issue_item or {}).get("url") or (bm_rec or {}).get("url") or bookmark_url or url
    article_key = storage.normalize_url(canonical_url)
    if not article_key:
        if job_dir_name:
            article_key = f"dir:{job_dir_name}"
        else:
            raise ValueError("无法确认当前文章身份，请从文章列表或收藏页重新打开")

    snap = (bm_rec or {}).get("snapshot") or {}
    title = (
        title_from_md
        or str(src_meta.get("title") or "").strip()
        or str((issue_item or {}).get("title") or "").strip()
        or str(snap.get("title") or "").strip()
        or job_dir_name
        or canonical_url
    )
    summary_text = str(
        (issue_item or {}).get("summary")
        or snap.get("summary")
        or (issue_item or {}).get("brief")
        or snap.get("brief")
        or ""
    ).strip()

    cleaned_full = _clean_markdown_for_context(zh_md)
    basis_for_hash = zh_md if zh_md else summary_text
    article_hash = _sha256_short(basis_for_hash) if basis_for_hash else ""

    return {
        "articleKey": article_key,
        "sourceUrl": canonical_url,
        "title": title,
        "jobDirName": job_dir_name,
        "hasFullText": bool(cleaned_full),
        "completeness": completeness,
        "articleHash": article_hash,
        "summaryText": summary_text,
        "fullText": cleaned_full,
        "totalChars": len(cleaned_full),
    }


def _extract_outline(md_text: str, max_chars: int = 1800) -> str:
    headings: List[str] = []
    for line in md_text.splitlines():
        m = re.match(r"^(#{1,4})\s+(.+?)\s*$", line)
        if m:
            headings.append(f"{m.group(1)} {m.group(2)}")
    out = "\n".join(headings)
    if len(out) > max_chars:
        out = out[:max_chars] + "\n…"
    return out


def _split_chunks(md_text: str, target_chars: int = 1400) -> List[Dict[str, Any]]:
    """Split markdown into heading-aware chunks for ultra-long articles."""
    chunks: List[Dict[str, Any]] = []
    cur_heading = ""
    buf: List[str] = []
    buf_len = 0

    def _flush() -> None:
        nonlocal buf, buf_len
        if not buf:
            return
        text = "\n\n".join(buf).strip()
        if text:
            chunks.append({"idx": len(chunks), "heading": cur_heading, "text": text})
        buf = []
        buf_len = 0

    for para in re.split(r"\n{2,}", md_text):
        p = para.strip()
        if not p:
            continue
        hm = re.match(r"^#{1,4}\s+(.+?)\s*$", p)
        if hm:
            if buf_len >= 400:
                _flush()
            cur_heading = hm.group(1).strip()
        if buf_len + len(p) > target_chars and buf:
            _flush()
        buf.append(p)
        buf_len += len(p) + 2
    _flush()
    return chunks


def _tokenize_bilingual(text: str) -> List[str]:
    low = (text or "").lower()
    en = re.findall(r"[a-z0-9][a-z0-9_\-\.]{1,24}", low)
    zh_runs = re.findall(r"[\u4e00-\u9fff]{2,}", low)
    zh_grams: List[str] = []
    for run in zh_runs:
        if len(run) <= 3:
            zh_grams.append(run)
        else:
            for i in range(len(run) - 1):
                zh_grams.append(run[i : i + 2])
            for i in range(len(run) - 2):
                zh_grams.append(run[i : i + 3])
    return list(dict.fromkeys(en + zh_grams))[:80]


def _select_long_article_chunks(full_text: str, question: str) -> Tuple[str, int]:
    chunks = _split_chunks(full_text, target_chars=1350)
    if not chunks:
        return full_text[:MAX_PROMPT_CONTEXT_CHARS], 1

    outline = _extract_outline(full_text, max_chars=1600)
    is_overview = bool(_OVERVIEW_RE.search(question or ""))

    picked_indices: List[int] = [0]
    if is_overview:
        # Evenly sample across the whole document so overview covers head, middle, tail
        step = max(1, len(chunks) // 9)
        for idx in range(0, len(chunks), step):
            if idx not in picked_indices:
                picked_indices.append(idx)
        if len(chunks) - 1 not in picked_indices:
            picked_indices.append(len(chunks) - 1)
    else:
        tokens = _tokenize_bilingual(question)
        scored: List[Tuple[float, int]] = []
        for c in chunks:
            low_t = c["text"].lower()
            low_h = c["heading"].lower()
            score = 0.0
            for tok in tokens:
                if tok in low_h:
                    score += 3.0
                if tok in low_t:
                    score += 1.0 + min(2.0, low_t.count(tok) * 0.25)
            scored.append((score, c["idx"]))
        scored.sort(key=lambda x: (x[0], -x[1]), reverse=True)
        for sc, idx in scored[:7]:
            if sc <= 0 and len(picked_indices) >= 4:
                break
            for nb in (idx, idx - 1, idx + 1):
                if 0 <= nb < len(chunks) and nb not in picked_indices:
                    picked_indices.append(nb)
            if len(picked_indices) >= 10:
                break

    picked_indices.sort()
    parts: List[str] = []
    used = 0
    if outline:
        parts.append(f"【文章目录大纲】\n{outline}")
        used += len(parts[-1]) + 4

    final_count = 0
    for idx in picked_indices:
        c = chunks[idx]
        block = f"【段落 #{idx + 1}{' · ' + c['heading'] if c['heading'] else ''}】\n{c['text']}"
        if used + len(block) > MAX_PROMPT_CONTEXT_CHARS and final_count >= 2:
            break
        parts.append(block)
        used += len(block) + 4
        final_count += 1

    return "\n\n".join(parts), max(1, final_count)


def _extract_selection_window(full_text: str, anchor: Dict[str, Any]) -> str:
    quote = str(anchor.get("quote") or "").strip()
    heading = str(anchor.get("heading") or "").strip()
    ctx_before = str(anchor.get("contextBefore") or "").strip()
    ctx_after = str(anchor.get("contextAfter") or "").strip()

    parts: List[str] = []
    outline = _extract_outline(full_text, max_chars=900) if full_text else ""
    if outline:
        parts.append(f"【文章目录概览】\n{outline}")

    # Try locating quote in full_text to give rich clean surrounding paragraphs
    matched_window = ""
    if full_text and quote:
        probe = quote[:80].strip()
        pos = full_text.find(probe)
        if pos == -1 and len(probe) > 24:
            # Fallback: strip markdown formatting punctuation for fuzzy substring hit
            compact = re.sub(r"\s+", " ", quote[:40]).strip()
            pos = full_text.find(compact)
        if pos != -1:
            start = max(0, pos - 1400)
            end = min(len(full_text), pos + len(quote) + 1400)
            # Snap to paragraph breaks where possible
            nl_before = full_text.rfind("\n\n", 0, start)
            if nl_before != -1 and start - nl_before < 400:
                start = nl_before + 2
            nl_after = full_text.find("\n\n", end)
            if nl_after != -1 and nl_after - end < 400:
                end = nl_after
            matched_window = full_text[start:end].strip()

    if matched_window:
        parts.append(f"【选段所在原文上下文】\n{matched_window}")
    else:
        local_pieces = []
        if heading:
            local_pieces.append(f"章节：{heading}")
        if ctx_before:
            local_pieces.append(f"前文：{ctx_before[:800]}")
        if quote:
            local_pieces.append(f"选中原文：{quote[:MAX_QUOTE_CHARS]}")
        if ctx_after:
            local_pieces.append(f"后文：{ctx_after[:800]}")
        if local_pieces:
            parts.append("【选段上下文】\n" + "\n".join(local_pieces))
        elif full_text:
            parts.append(full_text[:6000])

    # If the full article itself is short (<= 8000 chars), include full text so cross-references still work
    if full_text and len(full_text) <= 8000 and not matched_window:
        parts.append(f"【完整译文】\n{full_text}")

    joined = "\n\n".join(parts)
    return joined[:MAX_PROMPT_CONTEXT_CHARS]


def _format_history(history: List[Dict[str, Any]]) -> str:
    if not history:
        return ""
    lines = ["<conversation_history>"]
    for m in history:
        role_lbl = "读者" if m.get("role") == "user" else "伴读助手"
        extra = ""
        anc = m.get("anchor")
        if m.get("role") == "user" and isinstance(anc, dict) and anc.get("quote"):
            q_snip = str(anc["quote"]).strip().replace("\n", " ")[:100]
            extra = f" [引用：{q_snip}]"
        lines.append(f"{role_lbl}{extra}：{m.get('content', '').strip()}")
    lines.append("</conversation_history>")
    return "\n".join(lines)


def build_prompt_bundle(
    article_ctx: Dict[str, Any],
    question: str,
    history: List[Dict[str, Any]],
    scope: str = "full",
    anchor: Optional[Dict[str, Any]] = None,
    answer_style: str = "brief",
) -> Dict[str, Any]:
    """Assemble final prompt + honest coverage label for the selected article & scope."""
    tmpl_path = config.PROMPTS_DIR / "article_chat.md"
    tmpl = tmpl_path.read_text(encoding="utf-8")

    style_key = answer_style if answer_style in _STYLE_INSTRUCTIONS else "brief"
    style_instruction = _STYLE_INSTRUCTIONS[style_key]

    full_text = article_ctx.get("fullText") or ""
    summary_text = article_ctx.get("summaryText") or ""
    completeness = article_ctx.get("completeness") or "complete"
    anchor = anchor if isinstance(anchor, dict) else {}
    quote_text = str(anchor.get("quote") or "").strip()[:MAX_QUOTE_CHARS]

    if scope in ("paragraph", "selection") and quote_text:
        context_body = _extract_selection_window(full_text, anchor)
        if not full_text and summary_text:
            context_body = f"【文章导读】\n{summary_text}\n\n{context_body}"
        coverage = "selection_ctx"
        coverage_label = "基于选段及上下文（原文不完整）" if completeness == "partial" else "基于选段及上下文"
    elif full_text:
        if len(full_text) <= FULL_ARTICLE_SOFT_LIMIT:
            context_body = full_text
            if completeness == "partial":
                coverage = "partial"
                coverage_label = "仅有部分译文"
            else:
                coverage = "full"
                coverage_label = "基于全文"
        else:
            context_body, n_chunks = _select_long_article_chunks(full_text, question)
            coverage = "excerpt_chunks"
            coverage_label = f"基于相关 {n_chunks} 个段落（长文节选）"
    elif summary_text:
        context_body = summary_text
        coverage = "summary_only"
        coverage_label = "仅基于文章导读"
    else:
        context_body = f"文章标题：{article_ctx.get('title', '')}（暂未加载到正文）"
        coverage = "summary_only"
        coverage_label = "仅基于文章标题"

    quote_section = ""
    if quote_text:
        heading = str(anchor.get("heading") or "").strip()
        h_line = f"所属章节：{heading}\n" if heading else ""
        quote_section = f"\n<selected_quote>\n{h_line}{quote_text}\n</selected_quote>\n"

    history_section = ""
    formatted_hist = _format_history(history)
    if formatted_hist:
        history_section = f"\n{formatted_hist}\n"

    prompt = (
        tmpl.replace("{{style_instruction}}", style_instruction)
        .replace("{{title}}", str(article_ctx.get("title") or ""))
        .replace("{{coverage_label}}", coverage_label)
        .replace("{{article_context}}", context_body)
        .replace("{{quote_section}}", quote_section)
        .replace("{{history_section}}", history_section)
        .replace("{{question}}", question.strip()[:MAX_QUESTION_CHARS])
    )

    return {
        "prompt": prompt,
        "coverage": coverage,
        "coverageLabel": coverage_label,
        "contextChars": len(context_body),
        "promptChars": len(prompt),
    }
