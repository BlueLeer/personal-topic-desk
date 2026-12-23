#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Selective full-text, GitHub README, and publisher URL enrichment for top candidates.

Design goals for local macOS usage:
- Never launches Chrome; pure lightweight HTTP with tight per-request and total time budgets.
- Bounded concurrency (5 workers, max 2 concurrent requests per domain).
- Disk cache keyed by normalized URL so repeated topic runs reuse extracted text instantly.
- Explicitly assigns `evidenceLevel` ("full" | "abstract" | "title_only") so scoring & curation
  prompts know how much real evidence exists and never hallucinate from bare titles.
"""

import base64
import concurrent.futures
import html
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

import config
import storage

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
CACHE_PATH = config.DATA_DIR / "content_cache.json"
CACHE_TTL_SEC = 7 * 24 * 3600
MAX_BODY_CHARS = 2200
MAX_DOWNLOAD_BYTES = 550_000

_CACHE_LOCK = threading.RLock()
_DOMAIN_SEMS_LOCK = threading.Lock()
_DOMAIN_SEMS: Dict[str, threading.Semaphore] = {}

PAYWALL_HINTS = (
    "subscribe to continue reading",
    "sign in to read",
    "this post is for paid subscribers",
    "upgrade to paid",
    "verify you are human",
    "enable javascript and cookies",
    "attention required! | cloudflare",
    "just a moment...",
)


def _get_domain_sem(host: str) -> threading.Semaphore:
    with _DOMAIN_SEMS_LOCK:
        sem = _DOMAIN_SEMS.get(host)
        if sem is None:
            sem = threading.Semaphore(2)
            _DOMAIN_SEMS[host] = sem
        return sem


def _load_cache() -> Dict[str, Any]:
    with _CACHE_LOCK:
        if not CACHE_PATH.exists():
            return {}
        try:
            data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _save_cache(cache: Dict[str, Any]) -> None:
    with _CACHE_LOCK:
        try:
            # Prune oldest entries if cache grows beyond 600 URLs
            if len(cache) > 600:
                sorted_keys = sorted(
                    cache.keys(), key=lambda k: cache[k].get("fetchedAt", 0), reverse=True
                )
                cache = {k: cache[k] for k in sorted_keys[:500]}
            tmp = CACHE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, CACHE_PATH)
        except Exception:
            pass


def _extract_readable_html(raw_html: str) -> Tuple[str, str]:
    """Extract (canonical_url, clean_main_text) from HTML without external dependencies."""
    if not raw_html:
        return "", ""

    canonical = ""
    m_can = re.search(
        r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']',
        raw_html,
        re.I,
    )
    if not m_can:
        m_can = re.search(
            r'<link[^>]+href=["\']([^"\']+)["\'][^>]+rel=["\']canonical["\']',
            raw_html,
            re.I,
        )
    if m_can:
        canonical = html.unescape(m_can.group(1)).strip()

    # Strip non-content sections first
    cleaned = re.sub(
        r"<(script|style|noscript|svg|iframe|nav|footer|header|aside|form)[^>]*>[\s\S]*?</\1>",
        " ",
        raw_html,
        flags=re.I,
    )
    cleaned = re.sub(r"<!--[\s\S]*?-->", " ", cleaned)

    # Prefer <article> or <main> if substantial
    target = cleaned
    for tag in ("article", "main"):
        m = re.search(rf"<{tag}[^>]*>([\s\S]*?)</{tag}>", cleaned, flags=re.I)
        if m and len(m.group(1)) > 500:
            target = m.group(1)
            break

    # Preserve paragraph breaks for clean prose
    target = re.sub(r"</(p|div|li|h[1-6]|blockquote|tr|section|br)>", "\n", target, flags=re.I)
    target = re.sub(r"<br\s*/?>", "\n", target, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", target)
    text = html.unescape(text)

    lines = []
    for ln in text.splitlines():
        ln = re.sub(r"\s+", " ", ln).strip()
        if len(ln) >= 20 or re.search(r"[\u4e00-\u9fff]{8,}", ln):
            lines.append(ln)
    prose = "\n".join(lines).strip()
    if len(prose) < 180:
        # Fallback: extract meta description
        m_desc = re.search(
            r'<meta[^>]+(?:name=["\']description["\']|property=["\']og:description["\'])[^>]+content=["\']([^"\']+)["\']',
            raw_html,
            re.I,
        )
        if m_desc:
            prose = html.unescape(m_desc.group(1)).strip()
    # Guard against JS-encoded redirect pages or minified JS gibberish
    if len(prose) >= 120:
        non_word_ratio = len(re.findall(r"[{};=<>()\[\]\\]", prose)) / max(1, len(prose))
        if non_word_ratio > 0.08 or "window.WIZ_global_data" in prose or "AF_initDataCallback" in prose:
            return canonical, ""
    return canonical, prose[:MAX_BODY_CHARS]


def _fetch_http_page(url: str, timeout: float = 7.0) -> Tuple[str, str, Optional[str]]:
    """Fetch URL with bounded size; returns (final_url, extracted_text, error)."""
    host = urllib.parse.urlsplit(url).netloc.lower() or "default"
    sem = _get_domain_sem(host)
    with sem:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
                "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                final_url = resp.geturl() or url
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if ctype and not any(t in ctype for t in ("text/", "html", "xml", "json")):
                    return final_url, "", f"non-text:{ctype[:30]}"
                raw_bytes = resp.read(MAX_DOWNLOAD_BYTES)
                text_raw = raw_bytes.decode("utf-8", errors="ignore")
        except Exception as e:
            return url, "", str(e)[:80]

    low = text_raw[:4000].lower()
    if any(p in low for p in PAYWALL_HINTS) and len(text_raw) < 25000:
        return final_url, "", "paywall_or_bot_gate"

    canonical, prose = _extract_readable_html(text_raw)
    if canonical and canonical.startswith("http") and "news.google.com" not in canonical:
        final_url = canonical
    return final_url, prose, None


def _fetch_github_readme_and_release(url: str, timeout: float = 6.0) -> Tuple[str, Optional[str]]:
    """Fetch GitHub repo README + latest release summary via public GitHub API."""
    m = re.match(r"https?://github\.com/([^/]+)/([^/?#]+)", url, re.I)
    if not m:
        return "", "not_repo_url"
    owner, repo = m.group(1), re.sub(r"\.git$", "", m.group(2))
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"

    parts: List[str] = []
    # 1. Fetch README
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{owner}/{repo}/readme", headers=headers
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        content_b64 = data.get("content") or ""
        if content_b64:
            md = base64.b64decode(content_b64).decode("utf-8", errors="ignore")
            # Strip HTML badges/images/code fences noise
            md = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md)
            md = re.sub(r"<[^>]+>", " ", md)
            md = re.sub(r"```[\s\S]*?```", "[代码示例]", md)
            md = re.sub(r"\n{3,}", "\n\n", md).strip()
            if md:
                parts.append("【README 摘录】\n" + md[:1700])
    except Exception:
        # Fallback to raw main/master README
        for branch in ("main", "master"):
            try:
                raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/README.md"
                req = urllib.request.Request(raw_url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    md = resp.read(80_000).decode("utf-8", errors="ignore")
                md = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md)
                md = re.sub(r"<[^>]+>", " ", md)
                md = re.sub(r"```[\s\S]*?```", "[代码示例]", md)
                md = re.sub(r"\n{3,}", "\n\n", md).strip()
                if md:
                    parts.append("【README 摘录】\n" + md[:1700])
                    break
            except Exception:
                continue

    # 2. Fetch latest Release if exists
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{owner}/{repo}/releases/latest", headers=headers
        )
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            rel = json.loads(resp.read().decode("utf-8", errors="ignore"))
        tag = (rel.get("tag_name") or "").strip()
        pub = (rel.get("published_at") or "")[:10]
        body = re.sub(r"\s+", " ", (rel.get("body") or "")).strip()[:400]
        if tag:
            parts.append(f"【最新正式版 {tag} ({pub})】{body}")
    except Exception:
        pass

    combined = "\n".join(parts).strip()
    return combined[:MAX_BODY_CHARS], (None if combined else "readme_unavailable")


def classify_evidence_level(item: Dict[str, Any]) -> str:
    """Classify candidate evidence depth: 'full' | 'abstract' | 'title_only'."""
    body = (item.get("fullText") or "").strip()
    snippet = (item.get("snippet") or "").strip()
    title = (item.get("title") or "").strip()

    if len(body) >= 420:
        return "full"
    # Check if snippet adds meaningful information beyond the title
    clean_sn = re.sub(r"\s+", " ", snippet).strip()
    clean_ti = re.sub(r"\s+", " ", title).strip()
    effective_len = len(body) if len(body) > len(clean_sn) else len(clean_sn)
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", clean_sn))
    min_abstract_len = 55 if has_cjk else 120
    extra_beyond_title = len(clean_sn) - len(clean_ti)
    is_title_dup = (
        clean_sn.lower() == clean_ti.lower()
        or (clean_ti and clean_sn.lower().startswith(clean_ti.lower()[:60]) and extra_beyond_title < 30)
    )
    if effective_len >= min_abstract_len and not is_title_dup:
        return "abstract"
    if len(body) >= 140:
        return "abstract"
    return "title_only"


def _needs_enrichment(item: Dict[str, Any]) -> bool:
    url = item.get("url") or ""
    if not url.startswith("http"):
        return False
    host = urllib.parse.urlsplit(url).netloc.lower()
    # Skip X/Twitter and Google News opaque JS redirect URLs (plain HTTP only gets login wall / JS wrapper)
    if host.endswith("x.com") or host.endswith("twitter.com") or host.endswith("news.google.com"):
        return False
    # WeChat Official Account pages commonly block plain urllib; keep existing abstract if present
    if host == "mp.weixin.qq.com" and classify_evidence_level(item) != "title_only":
        return False
    # Always enrich GitHub repos (README + release notes)
    if host.endswith("github.com"):
        return True
    return classify_evidence_level(item) != "full"


def enrich_candidates(
    items: List[Dict[str, Any]],
    max_fetch: int = 24,
    total_budget_sec: float = 38.0,
    log: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, Any]]:
    """Concurrently fetch README/article text for top candidates within strict time budget."""
    logger = log or (lambda m: None)
    if not items:
        return items

    cache = _load_cache()
    now_ts = int(time.time())
    to_fetch: List[Tuple[int, Dict[str, Any]]] = []
    cache_hits = 0

    for idx, it in enumerate(items):
        norm = storage.normalize_url(it.get("url") or "")
        cached = cache.get(norm)
        if cached and (now_ts - int(cached.get("fetchedAt", 0))) < CACHE_TTL_SEC:
            if cached.get("fullText"):
                it["fullText"] = cached["fullText"]
            if cached.get("resolvedUrl") and "news.google.com" not in cached["resolvedUrl"]:
                it["resolvedUrl"] = cached["resolvedUrl"]
            cache_hits += 1
        elif len(to_fetch) < max_fetch and _needs_enrichment(it):
            to_fetch.append((idx, it))
        it["evidenceLevel"] = classify_evidence_level(it)

    if not to_fetch:
        full_cnt = sum(1 for x in items if x.get("evidenceLevel") == "full")
        logger(f"[正文补取] 命中缓存 {cache_hits} 条，无需新增抓取（证据充分 {full_cnt}/{len(items)} 条）")
        return items

    logger(f"[正文补取] 正在并发补抓 {len(to_fetch)} 条候选的正文 / GitHub README（限时 {int(total_budget_sec)}s）...")
    start_ts = time.monotonic()
    fetched_ok = 0
    cache_dirty = False

    def _worker(idx: int, item: Dict[str, Any]) -> Tuple[int, str, str, Optional[str]]:
        url = item.get("url") or ""
        host = urllib.parse.urlsplit(url).netloc.lower()
        if host.endswith("github.com") and re.match(r"https?://github\.com/[^/]+/[^/?#]+/?$", url):
            txt, err = _fetch_github_readme_and_release(url)
            return idx, url, txt, err
        final_url, txt, err = _fetch_http_page(url, timeout=6.5)
        return idx, final_url, txt, err

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        futs = {pool.submit(_worker, idx, it): (idx, it) for idx, it in to_fetch}
        remaining = max(5.0, total_budget_sec - (time.monotonic() - start_ts))
        done, not_done = concurrent.futures.wait(futs.keys(), timeout=remaining)
        for f in not_done:
            f.cancel()
        for f in done:
            idx, it = futs[f]
            try:
                _, final_url, txt, err = f.result()
                norm = storage.normalize_url(it.get("url") or "")
                if txt and len(txt) >= 120:
                    it["fullText"] = txt
                    fetched_ok += 1
                if final_url and final_url != it.get("url") and "news.google.com" not in final_url:
                    it["resolvedUrl"] = final_url
                    res_host = urllib.parse.urlsplit(final_url).netloc.lower().replace("www.", "")
                    if res_host:
                        it["publisherDomain"] = res_host
                cache[norm] = {
                    "fullText": txt[:MAX_BODY_CHARS] if txt else "",
                    "resolvedUrl": final_url if (final_url and "news.google.com" not in final_url) else "",
                    "error": err or "",
                    "fetchedAt": now_ts,
                }
                cache_dirty = True
            except Exception:
                pass
            it["evidenceLevel"] = classify_evidence_level(it)

    if cache_dirty:
        _save_cache(cache)

    full_cnt = sum(1 for x in items if x.get("evidenceLevel") == "full")
    abs_cnt = sum(1 for x in items if x.get("evidenceLevel") == "abstract")
    logger(
        f"[正文补取] 完成：新增抓取成功 {fetched_ok}/{len(to_fetch)} 条，缓存命中 {cache_hits} 条"
        f"（完整正文 {full_cnt} / 摘要 {abs_cnt} / 仅标题 {len(items) - full_cnt - abs_cnt}）"
    )
    return items
