#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Manual article ingestion (`POST /api/ingest/items`) with metadata extraction,
source tiering, URL deduplication, optional AI editorial card curation, and optional translation."""

from __future__ import annotations

import hashlib
import html
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import bookmarks
import collector
import config
import content_fetcher
import job_manager
import storage

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Personal-Topic-Desk/1.0"
MAX_INGEST_BODY_CHARS = 4500
MAX_AI_EVIDENCE_CHARS = 3600

_MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(s or "")).strip()


def _extract_meta(raw_html: str, keys: Tuple[str, ...]) -> str:
    for key in keys:
        pat1 = rf'<meta[^>]+(?:name|property)=["\']{re.escape(key)}["\'][^>]+content=["\']([^"\']+)["\']'
        pat2 = rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:name|property)=["\']{re.escape(key)}["\']'
        m = re.search(pat1, raw_html, re.I) or re.search(pat2, raw_html, re.I)
        if m and m.group(1).strip():
            return _clean_text(m.group(1))
    return ""


def _parse_any_date(raw: str) -> str:
    if not raw:
        return ""
    s = raw.strip()
    m_iso = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})\b", s)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    m_en = re.search(
        r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
        r"Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2}),?\s+(20\d{2})\b",
        s,
        re.I,
    )
    if m_en:
        mon = _MONTH_MAP.get(m_en.group(1).lower(), 0)
        if mon:
            return f"{int(m_en.group(3)):04d}-{mon:02d}-{int(m_en.group(2)):02d}"
    return collector._parse_date_ymd(s)


def _extract_body_extended(raw_html: str) -> Tuple[str, str]:
    """Extract canonical URL and up to MAX_INGEST_BODY_CHARS of readable main prose."""
    if not raw_html:
        return "", ""

    canonical = ""
    m_can = re.search(
        r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']',
        raw_html,
        re.I,
    ) or re.search(
        r'<link[^>]+href=["\']([^"\']+)["\'][^>]+rel=["\']canonical["\']',
        raw_html,
        re.I,
    )
    if m_can:
        canonical = html.unescape(m_can.group(1)).strip()

    cleaned = re.sub(
        r"<(script|style|noscript|svg|iframe|nav|footer|header|aside|form)[^>]*>[\s\S]*?</\1>",
        " ",
        raw_html,
        flags=re.I,
    )
    cleaned = re.sub(r"<!--[\s\S]*?-->", " ", cleaned)

    target = cleaned
    for tag in ("article", "main"):
        m = re.search(rf"<{tag}[^>]*>([\s\S]*?)</{tag}>", cleaned, flags=re.I)
        if m and len(m.group(1)) > 400:
            target = m.group(1)
            break

    target = re.sub(r"</(p|div|li|h[1-6]|blockquote|tr|section|br)>", "\n", target, flags=re.I)
    target = re.sub(r"<br\s*/?>", "\n", target, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", target))

    lines: List[str] = []
    seen_ln = set()
    for ln in text.splitlines():
        ln = re.sub(r"\s+", " ", ln).strip()
        if len(ln) >= 20 or re.search(r"[\u4e00-\u9fff]{8,}", ln):
            if ln not in seen_ln:
                seen_ln.add(ln)
                lines.append(ln)
    prose = "\n".join(lines).strip()
    if len(prose) >= 120:
        non_word_ratio = len(re.findall(r"[{};=<>()\[\]\\]", prose)) / max(1, len(prose))
        if non_word_ratio > 0.08 or "window.WIZ_global_data" in prose or "AF_initDataCallback" in prose:
            prose = ""
    return canonical, prose[:MAX_INGEST_BODY_CHARS]


def _extract_x_oembed(url: str, timeout: float = 10.0) -> Dict[str, str]:
    """Fetch public X/Twitter oEmbed metadata without needing login."""
    try:
        oembed_url = "https://publish.twitter.com/oembed?url=" + urllib.parse.quote(url, safe="")
        req = urllib.request.Request(oembed_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        author_name = str(data.get("author_name") or "").strip()
        author_url = str(data.get("author_url") or "").strip()
        handle = ""
        m_h = re.search(r"/(?:x\.com|twitter\.com)/([^/?#]+)", author_url, re.I)
        if m_h:
            handle = f"@{m_h.group(1)}"
        raw_html = str(data.get("html") or "")
        m_p = re.search(r"<p[^>]*>([\s\S]*?)</p>", raw_html, re.I)
        tweet_text = _clean_text(re.sub(r"<[^>]+>", " ", m_p.group(1))) if m_p else ""
        date_str = _parse_any_date(raw_html)
        title = tweet_text[:96] + ("…" if len(tweet_text) > 96 else "") if tweet_text else f"{author_name or handle} on X"
        return {
            "title": title,
            "author": author_name or handle or "X",
            "handle": handle,
            "publishedAt": date_str,
            "snippet": tweet_text[:480],
            "fullText": tweet_text[:MAX_INGEST_BODY_CHARS],
        }
    except Exception:
        return {}


def fetch_url_metadata(url: str, timeout: float = 12.0) -> Dict[str, Any]:
    """Best-effort metadata & body extraction for Web, GitHub, and X URLs."""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.netloc.lower().replace("www.", "")
    path_parts = [p for p in parsed.path.split("/") if p]

    meta: Dict[str, Any] = {
        "url": url,
        "resolvedUrl": url,
        "host": host,
        "title": "",
        "author": "",
        "handle": host,
        "publishedAt": "",
        "snippet": "",
        "fullText": "",
        "fetchWarning": "",
    }

    # 1. X / Twitter public oEmbed fast-path
    if host in ("x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com"):
        xo = _extract_x_oembed(url, timeout=min(timeout, 10.0))
        if xo:
            meta.update({k: v for k, v in xo.items() if v})
        if not meta["handle"] or meta["handle"] == host:
            if path_parts:
                meta["handle"] = f"@{path_parts[0]}"
        if not meta["author"]:
            meta["author"] = meta["handle"] or "X"
        return meta

    # 2. GitHub repo fast-path
    if host == "github.com" and len(path_parts) >= 2 and path_parts[0].lower() not in (
        "topics", "explore", "search", "settings", "orgs", "marketplace", "sponsors"
    ):
        owner, repo = path_parts[0], path_parts[1]
        meta["author"] = owner
        meta["handle"] = f"github.com/{owner}/{repo}"
        try:
            api_req = urllib.request.Request(
                f"https://api.github.com/repos/{owner}/{repo}",
                headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(api_req, timeout=min(timeout, 10.0)) as resp:
                info = json.loads(resp.read().decode("utf-8", errors="ignore"))
            desc = str(info.get("description") or "").strip()
            stars = int(info.get("stargazers_count") or 0)
            pushed = str(info.get("pushed_at") or info.get("updated_at") or "")[:10]
            meta["title"] = f"{owner}/{repo}" + (f": {desc}" if desc else "")
            meta["snippet"] = desc
            meta["publishedAt"] = pushed
            if stars > 0:
                meta["metric"] = f"★ {stars:,}"
        except Exception as e:
            meta["title"] = f"{owner}/{repo}"
            meta["fetchWarning"] = f"GitHub API: {str(e)[:60]}"

        try:
            body, err = content_fetcher._fetch_github_readme(url, timeout=min(timeout, 10.0))
            if body:
                meta["fullText"] = body[:MAX_INGEST_BODY_CHARS]
            elif err and not meta["fetchWarning"]:
                meta["fetchWarning"] = err
        except Exception:
            pass
        return meta

    # 3. General Web page
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
                "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            meta["resolvedUrl"] = resp.geturl() or url
            raw_html = resp.read(550_000).decode("utf-8", errors="ignore")

        og_title = _extract_meta(raw_html, ("og:title", "twitter:title"))
        m_title = re.search(r"<title[^>]*>([\s\S]*?)</title>", raw_html, re.I)
        tag_title = _clean_text(m_title.group(1)) if m_title else ""
        meta["title"] = og_title or tag_title or host

        author = _extract_meta(raw_html, ("author", "article:author", "og:site_name", "twitter:site"))
        if not author:
            # Try JSON-LD author or site suffix in <title>
            m_ld_auth = re.search(r'"author"\s*:\s*\{[^}]*"name"\s*:\s*"([^"]+)"', raw_html)
            if m_ld_auth:
                author = _clean_text(m_ld_auth.group(1))
            elif " | " in tag_title:
                author = tag_title.split(" | ")[-1].strip()[:40]
        meta["author"] = author or host

        desc = _extract_meta(raw_html, ("og:description", "description", "twitter:description"))
        meta["snippet"] = desc[:480]

        pub_meta = _extract_meta(
            raw_html,
            ("article:published_time", "og:published_time", "publish-date", "date", "DC.date.issued"),
        )
        pub_ymd = _parse_any_date(pub_meta)
        if not pub_ymd:
            m_ld_date = re.search(r'"datePublished"\s*:\s*"([^"]+)"', raw_html)
            if m_ld_date:
                pub_ymd = _parse_any_date(m_ld_date.group(1))
        _, prose = _extract_body_extended(raw_html)
        if not pub_ymd and prose:
            # Look for "First posted: Dec 20, 2026" or top date lines in article header
            m_posted = re.search(r"(?:First posted|Published|Updated)\s*:?\s*([^\n]{6,40})", prose[:800], re.I)
            if m_posted:
                pub_ymd = _parse_any_date(m_posted.group(1))
            if not pub_ymd:
                pub_ymd = _parse_any_date(prose[:500])
        meta["publishedAt"] = pub_ymd
        meta["fullText"] = prose or desc
    except Exception as e:
        meta["fetchWarning"] = str(e)[:120]
        if not meta["author"]:
            meta["author"] = host
        if not meta["title"]:
            slug = path_parts[-1] if path_parts else host
            meta["title"] = re.sub(r"[-_]+", " ", slug).strip()[:100] or host
    return meta


def _curate_single_with_ai(
    item: Dict[str, Any],
    topic_name: str,
    audience: str,
    engine: str,
) -> Dict[str, str]:
    """Generate zero-hallucination Chinese editorial card using prompts/curate.md with extended evidence."""
    chosen, _ = collector._pick_cli_engine(engine)
    if not chosen:
        return {}

    evidence = (item.get("fullText") or item.get("snippet") or "").strip()
    if len(evidence) > MAX_AI_EVIDENCE_CHARS:
        # Preserve intro + middle/key evidence rather than dropping everything after intro
        head = evidence[:1400]
        tail = evidence[1400:MAX_AI_EVIDENCE_CHARS]
        evidence = head + "\n" + tail

    compact = [
        {
            "idx": 0,
            "title": item["title"],
            "author": item["author"],
            "sourceTier": item.get("sourceTier", "T2"),
            "contentType": item.get("contentType") or "industry_event",
            "originality": "firsthand",
            "evidenceLevel": content_fetcher.classify_evidence_level(item),
            "channels": item["channels"],
            "metric": item.get("metric") or "手动收编",
            "relatedTitles": [],
            "evidence": evidence,
        }
    ]
    try:
        prompt = collector._load_prompt(
            "curate",
            topic=topic_name,
            audience=audience or "AI 爱好者",
            items_json=json.dumps(compact, ensure_ascii=False),
        )
    except Exception:
        return {}

    rows = collector._run_llm_json_array(
        prompt,
        chosen,
        "手动收编策展",
        f"生成中文编辑卡片：{item['title'][:40]}",
        lambda _m: None,
        silent=True,
    )
    if not rows:
        return {}
    row = rows[0] if isinstance(rows[0], dict) else {}
    out: Dict[str, str] = {}
    for fld in ("title", "tag", "brief", "summary"):
        val = row.get(fld)
        if isinstance(val, str) and val.strip():
            out[fld] = val.strip()
    return out


def _find_or_create_target_issue(
    issues: List[Dict[str, Any]],
    topic_id: str,
    date_key: str,
    topic_name: str,
    audience: str,
) -> Tuple[Dict[str, Any], bool]:
    """Locate target issue in `issues` list or create a new issue and insert it at index 0."""
    if topic_id and topic_id != "__new__":
        for iss in issues:
            if iss.get("topicId") == topic_id and (not date_key or iss.get("date") == date_key):
                return iss, False
        for iss in issues:
            if iss.get("topicId") == topic_id:
                return iss, False

    if topic_name and topic_id != "__new__":
        for iss in issues:
            if (iss.get("topicName") or "").strip() == topic_name.strip() and (
                not date_key or iss.get("date") == date_key
            ):
                return iss, False

    if not topic_id and not topic_name and issues:
        # Default to newest issue if caller omitted topicId/topicName
        if date_key:
            for iss in issues:
                if iss.get("date") == date_key:
                    return iss, False
        return issues[0], False

    # Create a new issue for today
    now = datetime.now()
    today_ymd = date_key or now.strftime("%Y-%m-%d")
    weekday = collector.WEEKDAY_ZH[now.weekday()]
    final_name = (topic_name or "手动收编精选").strip()
    if topic_id and topic_id != "__new__":
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", topic_id).strip("-") or "manual-picks"
    else:
        base_slug = re.sub(r"[^a-z0-9]+", "-", final_name.lower()).strip("-")[:24] or "manual-picks"
        slug = f"{base_slug}-{hashlib.sha1(f'{today_ymd}:{final_name}'.encode('utf-8')).hexdigest()[:6]}"

    new_issue: Dict[str, Any] = {
        "date": today_ymd,
        "weekday": weekday,
        "topicId": slug,
        "topicName": final_name,
        "audience": audience or "AI 爱好者",
        "issueCode": f"CURATED {today_ymd.replace('-', '.')}",
        "subtitle": f"手动收编的高价值主题文章与一手报告（{final_name}）。",
        "rawCount": 0,
        "channelCount": 1,
        "channels": ["手动收编"],
        "channelErrors": [],
        "sections": [
            {
                "key": "sec1",
                "title": "一、实战工具、教程与可复现玩法",
                "shortTitle": "工具与玩法",
                "desc": "可直接上手复现的开源工具、工作流与实战指南",
                "ink": "vermilion",
                "items": [],
            },
            {
                "key": "sec2",
                "title": "二、一手发布、深度评测与行业洞察",
                "shortTitle": "深度与动态",
                "desc": "官方发布、深度分析、基准对比与社区热议",
                "ink": "cobalt",
                "items": [],
            },
        ],
    }
    issues.insert(0, new_issue)
    issues.sort(key=lambda x: x.get("date", ""), reverse=True)
    return new_issue, True


def _renumber_issue_ranks(issue: Dict[str, Any]) -> None:
    rank = 1
    for sec in issue.get("sections", []):
        for it in sec.get("items", []):
            it["rank"] = rank
            it["globalRank"] = rank
            rank += 1


def ingest_single_item(
    payload: Dict[str, Any],
    log: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Ingest a single URL into an issue with dedup, tiering, optional AI summary & auto-translate."""
    emit = log or (lambda _msg: None)
    url = str(payload.get("url") or "").strip()
    if not url:
        raise ValueError("请提供文章原文链接 `url`")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("仅支持有效的 `http://` 或 `https://` 链接")

    topic_id = str(payload.get("topicId") or "").strip()
    date_key = str(payload.get("date") or "").strip()
    topic_name = str(payload.get("topicName") or "").strip()
    audience = str(payload.get("audience") or "").strip()
    section_req = str(payload.get("sectionKey") or "").strip().lower()
    user_title = str(payload.get("title") or "").strip()
    user_author = str(payload.get("author") or "").strip()
    user_channel = str(payload.get("channel") or "").strip() or "手动收编"
    user_tier = str(payload.get("sourceTier") or "").strip().upper()
    user_pub = str(payload.get("publishedAt") or payload.get("datePublished") or "").strip()
    user_snippet = str(payload.get("snippet") or payload.get("note") or "").strip()
    use_ai_summary = bool(payload.get("useAiSummary", True))
    ai_engine = str(payload.get("aiEngine") or "agy").strip().lower()
    overwrite = bool(payload.get("overwrite", False))
    auto_translate = bool(payload.get("autoTranslate", False))
    translate_images = bool(payload.get("translateImages", False))
    export_obsidian = bool(payload.get("exportObsidian", False))
    also_bookmark = bool(payload.get("alsoBookmark", False))
    learning_tags = payload.get("learningTags") if isinstance(payload.get("learningTags"), list) else []
    if learning_tags:
        also_bookmark = True

    norm_url = storage.normalize_url(url)
    emit(f"[收编启动] 目标链接：{url}")

    # Check existing duplicate before heavy network / AI calls
    issues_snapshot = storage.load_issues()
    preview_issue, _ = _find_or_create_target_issue(
        json.loads(json.dumps(issues_snapshot)), topic_id, date_key, topic_name, audience
    )
    if not overwrite:
        for sec in preview_issue.get("sections", []):
            for existing_card in sec.get("items", []):
                if storage.normalize_url(existing_card.get("url", "")) == norm_url:
                    emit(f"[去重命中] 该链接已在《{preview_issue['topicName']}》中，直接复用已有卡片")
                    bm_saved = False
                    if also_bookmark:
                        try:
                            bookmarks.upsert_bookmark({
                                "url": existing_card.get("url") or url,
                                "sourceItemId": existing_card.get("id") or "",
                                "addTags": learning_tags,
                                "snapshot": existing_card,
                            })
                            bm_saved = True
                            emit(f"[收藏标签] 已同步收藏" + (f"（标签：{'、'.join(learning_tags)}）" if learning_tags else ""))
                        except Exception as e:
                            emit(f"[收藏提示] 收藏保存异常：{e}")
                    tr_job = None
                    if auto_translate:
                        tr_job = job_manager.MANAGER.submit_translate(
                            {
                                "url": existing_card.get("url") or url,
                                "articleId": existing_card.get("id") or "",
                                "title": existing_card.get("title") or "",
                                "engine": ai_engine if ai_engine in ("agy", "codex") else "agy",
                                "exportObsidian": export_obsidian,
                                "translateImages": translate_images,
                            }
                        )
                        emit(f"[翻译队列] 已加入全文精译队列（{tr_job['id']}）")
                    emit(f"[完成] 已定位至《{preview_issue['topicName']}》")
                    return {
                        "ok": True,
                        "deduplicated": True,
                        "createdIssue": False,
                        "bookmarked": bm_saved,
                        "date": preview_issue["date"],
                        "topicId": preview_issue["topicId"],
                        "topicName": preview_issue["topicName"],
                        "item": existing_card,
                        "translationJob": tr_job,
                    }

    # Fetch page metadata & readable text
    emit("[抓取原文] 正在抓取目标页面标题、作者与正文内容…")
    meta = fetch_url_metadata(url, timeout=12.0)
    raw_title = user_title or meta.get("title") or meta.get("host") or url
    raw_author = user_author or meta.get("author") or meta.get("host") or "未知来源"
    raw_handle = meta.get("handle") or meta.get("host") or ""
    raw_pub = _parse_any_date(user_pub) or meta.get("publishedAt") or datetime.now().strftime("%Y-%m-%d")
    raw_snippet = user_snippet or meta.get("snippet") or ""
    raw_full_text = meta.get("fullText") or raw_snippet
    if user_snippet and meta.get("fullText") and user_snippet not in meta["fullText"]:
        raw_full_text = f"【收编备注】{user_snippet}\n\n{meta['fullText']}"

    if meta.get("fetchWarning"):
        emit(f"[抓取提示] {meta['fetchWarning']}（已按可用元信息继续）")
    else:
        emit(f"[抓取完成] 已提取正文 {len(raw_full_text)} 字 · 标题：{raw_title[:48]}")

    channels = [user_channel]
    if meta.get("host") == "github.com" and "GitHub" not in channels:
        channels.append("GitHub")
    elif meta.get("host") in ("x.com", "twitter.com") and "X" not in channels:
        channels.append("X")

    candidate = {
        "title": raw_title,
        "author": raw_author,
        "handle": raw_handle,
        "url": url,
        "publisherDomain": meta.get("host") or "",
        "channels": channels,
        "snippet": raw_snippet,
        "fullText": raw_full_text,
        "date": raw_pub,
        "metric": meta.get("metric") or "手动收编",
    }

    if user_tier in ("T1", "T1_5", "T2"):
        tier = user_tier
    else:
        tier = collector._infer_source_tier(candidate)
    candidate["sourceTier"] = tier

    inferred_sec, inferred_tag = collector._classify_item(candidate)
    if section_req in ("sec1", "sec2"):
        sec_key = section_req
    else:
        sec_key = inferred_sec
    sec_label = "工具与玩法" if sec_key == "sec1" else "深度与动态"
    emit(f"[分层归类] 信源分层 {config.SOURCE_TIER_LABELS.get(tier, tier)} · 归入「{sec_label}」")

    # Optional AI editorial summary
    ai_row: Dict[str, str] = {}
    ai_curated = False
    if use_ai_summary and ai_engine in ("agy", "codex"):
        emit(f"[AI 精编] 正在调用 {ai_engine} CLI 生成中文标题与编辑导读卡片…")
        ai_row = _curate_single_with_ai(
            candidate,
            topic_name=preview_issue.get("topicName") or topic_name or "手动收编精选",
            audience=preview_issue.get("audience") or audience or "AI 爱好者",
            engine=ai_engine,
        )
        ai_curated = bool(ai_row)
        if ai_curated:
            emit(f"[AI 精编完成] 已生成中文标题：{(ai_row.get('title') or raw_title)[:48]}")
        else:
            emit("[AI 精编] AI 返回为空或超时，已自动回退为原文元信息卡片")
    else:
        emit("[AI 精编] 已跳过（极速规则入库模式）")

    default_tag = inferred_tag or ("工具与玩法" if sec_key == "sec1" else ("官方一手" if tier == "T1" else "深度与动态"))
    default_brief, default_summary = collector._build_default_copy(
        candidate, preview_issue.get("topicName") or topic_name or "手动收编"
    )
    if user_snippet and not ai_row:
        default_brief = user_snippet[:100]
        if user_snippet not in default_summary:
            default_summary = f"{user_snippet}\n\n{default_summary}"

    final_title = (user_title if user_title else (ai_row.get("title") or raw_title)).strip()
    final_tag = (ai_row.get("tag") or default_tag).strip()
    final_brief = (ai_row.get("brief") or default_brief).strip()
    final_summary = (ai_row.get("summary") or default_summary).strip()

    short_hash = hashlib.sha1(norm_url.encode("utf-8")).hexdigest()[:8]
    card_id = f"ing-{datetime.now().strftime('%m%d%H%M')}-{short_hash}"

    card: Dict[str, Any] = {
        "id": card_id,
        "rank": 1,
        "globalRank": 1,
        "title": final_title,
        "author": raw_author,
        "handle": raw_handle,
        "bio": f"手动收编 · {meta.get('host') or 'Web'}"[:20],
        "sourceTier": tier,
        "sourceTierLabel": config.SOURCE_TIER_LABELS.get(tier, ""),
        "contentType": "tool_or_prompt" if sec_key == "sec1" else "industry_event",
        "scoringMode": "manual",
        "evidenceLevel": content_fetcher.classify_evidence_level(candidate),
        "relevance": None,
        "scoreReason": "人工手动收编入专题",
        "channels": channels,
        "metric": meta.get("metric") or "手动收编",
        "score": None,
        "date": raw_pub,
        "dateConfidence": "exact" if meta.get("publishedAt") or user_pub else "inferred",
        "tag": final_tag,
        "url": url,
        "brief": final_brief,
        "summary": final_summary,
        "relatedSources": [],
        "words": len(re.sub(r"\s+", "", final_summary)),
    }

    # Atomically load -> mutate -> save under storage lock
    emit("[写入专题] 正在写入目标专题归档…")
    with storage._STORE_LOCK:
        issues = storage.load_issues()
        target_issue, created_issue = _find_or_create_target_issue(
            issues, topic_id, date_key, topic_name, audience
        )
        # Ensure sections exist
        secs = target_issue.setdefault("sections", [])
        if len(secs) < 2:
            secs[:] = [
                {
                    "key": "sec1",
                    "title": "一、实战工具、教程与可复现玩法",
                    "shortTitle": "工具与玩法",
                    "desc": "可直接上手复现的开源工具、工作流与实战指南",
                    "ink": "vermilion",
                    "items": secs[0]["items"] if secs else [],
                },
                {
                    "key": "sec2",
                    "title": "二、一手发布、深度评测与行业洞察",
                    "shortTitle": "深度与动态",
                    "desc": "官方发布、深度分析、基准对比与社区热议",
                    "ink": "cobalt",
                    "items": [],
                },
            ]

        replaced = False
        for sec in secs:
            for i, existing_card in enumerate(sec.get("items", [])):
                if storage.normalize_url(existing_card.get("url", "")) == norm_url:
                    if not overwrite:
                        emit(f"[去重命中] 链接已在《{target_issue['topicName']}》中")
                        return {
                            "ok": True,
                            "deduplicated": True,
                            "createdIssue": False,
                            "date": target_issue["date"],
                            "topicId": target_issue["topicId"],
                            "topicName": target_issue["topicName"],
                            "item": existing_card,
                            "translationJob": None,
                        }
                    card["id"] = existing_card.get("id") or card_id
                    sec["items"][i] = card
                    replaced = True
                    break
            if replaced:
                break

        if not replaced:
            dest_sec = secs[0] if sec_key == "sec1" else secs[1]
            dest_sec.setdefault("items", []).insert(0, card)

        _renumber_issue_ranks(target_issue)
        iss_channels = target_issue.setdefault("channels", [])
        for ch in channels:
            if ch not in iss_channels:
                iss_channels.append(ch)
        target_issue["channelCount"] = len(iss_channels)
        storage.save_issues(issues)

    bm_saved = False
    if also_bookmark:
        try:
            bookmarks.upsert_bookmark({
                "url": card["url"],
                "sourceItemId": card["id"],
                "addTags": learning_tags,
                "snapshot": {**card, "sectionTitle": sec_label, "ink": "vermilion" if sec_key == "sec1" else "cobalt"},
            })
            bm_saved = True
            emit(f"[收藏标签] 已收入学习库" + (f"（标签：{'、'.join(learning_tags)}）" if learning_tags else ""))
        except Exception as e:
            emit(f"[收藏提示] 收藏写入异常：{e}")

    tr_job = None
    if auto_translate:
        tr_job = job_manager.MANAGER.submit_translate(
            {
                "url": url,
                "articleId": card["id"],
                "title": card["title"],
                "engine": ai_engine if ai_engine in ("agy", "codex") else "agy",
                "exportObsidian": export_obsidian,
                "translateImages": translate_images,
                "extraInstructions": (
                    "请保持 work/source.json 中的 source_url 字段与传入的目标链接完全一致"
                    "（若页面发生重定向，可将最终落地 URL 写入 canonical_url），以确保前端卡片准确关联译文。"
                ),
            }
        )
        emit(f"[翻译队列] 已自动加入全文精译队列（{tr_job['id']}）")

    emit(f"[完成] 已收编至《{target_issue['topicName']}》：{card['title'][:48]}")

    return {
        "ok": True,
        "deduplicated": False,
        "replaced": replaced,
        "createdIssue": created_issue,
        "bookmarked": bm_saved,
        "aiCurated": ai_curated,
        "fetchWarning": meta.get("fetchWarning") or "",
        "date": target_issue["date"],
        "topicId": target_issue["topicId"],
        "topicName": target_issue["topicName"],
        "sectionKey": sec_key,
        "item": card,
        "translationJob": tr_job,
    }


def ingest_items_batch(body: Dict[str, Any]) -> Dict[str, Any]:
    """Handle either single-item payload or `{ items: [...] }` batch payload."""
    if isinstance(body.get("items"), list):
        raw_items = body["items"]
        if not raw_items:
            raise ValueError("`items` 列表不能为空")
        shared = {k: v for k, v in body.items() if k != "items"}
        results = []
        errors = []
        for idx, row in enumerate(raw_items):
            if not isinstance(row, dict):
                errors.append({"index": idx, "error": "条目必须是 JSON 对象"})
                continue
            merged = {**shared, **row}
            try:
                results.append(ingest_single_item(merged))
            except Exception as e:
                errors.append({"index": idx, "url": row.get("url"), "error": str(e)})
        return {
            "ok": len(results) > 0,
            "count": len(results),
            "results": results,
            "errors": errors,
        }
    return ingest_single_item(body)
