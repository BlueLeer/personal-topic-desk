#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Optional AIHOT Public REST API v1 collector for Personal Topic Desk.

Uses https://aihot.news/api/v1/* (anonymous, read-only, no API key required):
- Enforces Accept-Encoding: gzip + decompression (required by AIHOT; avoids HTTP 406)
- Uses ETag / If-None-Match (HTTP 304) + Cache-Control honoring + short-lived private cache
- Enforces a conservative local hourly soft cap (60 req/hr << AIHOT's 150 req/hr IP cap)
- Preserves original upstream URLs (links.original) and AIHOT attribution cleanly
- Never fakes AIHOT summaries as full original text (fullText remains empty for content_fetcher)

Usage compliance (https://aihot.news/terms):
- Personal non-commercial, public-interest non-commercial, and internal use are free.
- Commercial products, public mirrors, proxies, or bulk public redistribution require
  prior written authorization from AIHOT. Therefore this channel is opt-in and local-only.
"""

import gzip
import json
import os
import pathlib
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import config

AIHOT_BASE = "https://aihot.news"
AIHOT_UA = "aihot-api/2.0.0"
CACHE_JSON = config.DATA_DIR / "aihot_cache.json"

# Conservative local hourly budget (AIHOT IP limit is 150 req/hr across API/RSS/text)
HOURLY_SOFT_LIMIT = int(os.environ.get("AI_HOT_AIHOT_HOURLY_LIMIT", "60"))
MAX_CACHE_AGE_SEC = 6 * 3600  # Purge private cache entries older than 6 hours (no permanent archive)
MIN_CACHE_TTL_SEC = 60

_LOCK = threading.Lock()


def _load_cache_state() -> Dict[str, Any]:
    if not CACHE_JSON.exists():
        return {"entries": {}, "reqTimestamps": [], "cooldownUntil": 0}
    try:
        data = json.loads(CACHE_JSON.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("entries", {})
            data.setdefault("reqTimestamps", [])
            data.setdefault("cooldownUntil", 0)
            return data
    except Exception:
        pass
    return {"entries": {}, "reqTimestamps": [], "cooldownUntil": 0}


def _save_cache_state(state: Dict[str, Any]) -> None:
    CACHE_JSON.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    # Prune stale cache entries & old request timestamps
    entries = state.get("entries") or {}
    pruned = {
        k: v
        for k, v in entries.items()
        if isinstance(v, dict) and (now - float(v.get("savedAt", 0))) < MAX_CACHE_AGE_SEC
    }
    state["entries"] = pruned
    state["reqTimestamps"] = [
        float(ts) for ts in (state.get("reqTimestamps") or []) if (now - float(ts)) < 3600
    ]
    tmp = CACHE_JSON.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    tmp.replace(CACHE_JSON)


def _parse_max_age(cache_control: str) -> int:
    cc = cache_control or ""
    for pat in (r"s-maxage=(\d+)", r"max-age=(\d+)"):
        m = re.search(pat, cc)
        if m:
            return max(MIN_CACHE_TTL_SEC, min(int(m.group(1)), 1800))
    return MIN_CACHE_TTL_SEC


def _decompress_body(raw: bytes, encoding: str) -> bytes:
    enc = (encoding or "").lower().strip()
    if "gzip" in enc or (len(raw) >= 2 and raw[0] == 0x1F and raw[1] == 0x8B):
        return gzip.decompress(raw)
    if "deflate" in enc:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


def _parse_iso_to_local_ymd(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d")
    except Exception:
        m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
        return m.group(1) if m else ""


def _get_json_cached(
    path_and_query: str,
    timeout: int = 12,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Fetch AIHOT REST v1 JSON with gzip, ETag/304, Cache-Control TTL, and hourly soft cap.

    Returns (data_or_None, status_note) where status_note is one of:
    'fresh_cache' | '304_cache' | 'network' | 'cooldown' | 'budget' | 'error:<msg>'
    """
    url = AIHOT_BASE + path_and_query
    now = time.time()

    with _LOCK:
        state = _load_cache_state()
        entry = (state.get("entries") or {}).get(url)
        if isinstance(entry, dict) and now < float(entry.get("expiresAt", 0)) and isinstance(entry.get("body"), dict):
            return entry["body"], "fresh_cache"

        cooldown_until = float(state.get("cooldownUntil") or 0)
        if now < cooldown_until:
            wait_min = max(1, int((cooldown_until - now) / 60))
            return (entry.get("body") if isinstance(entry, dict) else None), f"cooldown({wait_min}m)"

        recent_reqs = [ts for ts in (state.get("reqTimestamps") or []) if (now - float(ts)) < 3600]
        if len(recent_reqs) >= HOURLY_SOFT_LIMIT:
            return (entry.get("body") if isinstance(entry, dict) else None), "budget"

        etag = entry.get("etag", "") if isinstance(entry, dict) else ""

    headers = {
        "User-Agent": AIHOT_UA,
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
    }
    if etag:
        headers["If-None-Match"] = etag

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            body_bytes = _decompress_body(raw, resp.headers.get("Content-Encoding", ""))
            payload = json.loads(body_bytes.decode("utf-8", errors="replace"))
            ttl = _parse_max_age(resp.headers.get("Cache-Control", ""))
            new_etag = resp.headers.get("ETag") or etag

            with _LOCK:
                state = _load_cache_state()
                state["reqTimestamps"].append(time.time())
                state["entries"][url] = {
                    "etag": new_etag,
                    "expiresAt": time.time() + ttl,
                    "savedAt": time.time(),
                    "body": payload,
                }
                _save_cache_state(state)
            return payload, "network"

    except urllib.error.HTTPError as e:
        code = int(getattr(e, "code", 0) or 0)
        if code == 304:
            ttl = _parse_max_age(e.headers.get("Cache-Control", "") if e.headers else "")
            with _LOCK:
                state = _load_cache_state()
                state["reqTimestamps"].append(time.time())
                cur = (state.get("entries") or {}).get(url)
                if isinstance(cur, dict):
                    cur["expiresAt"] = time.time() + ttl
                    cur["savedAt"] = time.time()
                    _save_cache_state(state)
                    return cur.get("body"), "304_cache"
            return None, "error:304_empty"

        retry_after = 0
        if e.headers:
            try:
                retry_after = int(e.headers.get("Retry-After") or 0)
            except Exception:
                retry_after = 0

        if code in (566, 567):
            with _LOCK:
                state = _load_cache_state()
                state["cooldownUntil"] = time.time() + max(3900, retry_after)
                _save_cache_state(state)
            return None, f"error:HTTP {code}（已触发 AIHOT 限流保护，自动冷却 65 分钟）"

        if code in (429, 503):
            with _LOCK:
                state = _load_cache_state()
                state["cooldownUntil"] = time.time() + max(60, min(retry_after or 120, 1800))
                _save_cache_state(state)
            return None, f"error:HTTP {code}（触发限流/繁忙，稍后自动恢复）"

        return None, f"error:HTTP {code}"
    except Exception as e:
        return None, f"error:{str(e)[:80]}"


def _clean_source_display(source_name: str, url: str) -> Tuple[str, str, str]:
    """Extract clean (author, handle, bio) from AIHOT source.name & original URL."""
    src = re.sub(r"\s+", " ", (source_name or "").strip())
    host = ""
    try:
        host = urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")
    except Exception:
        pass

    author = src or host or "AIHOT 线索"
    # Strip verbose channel suffixes like "（RSS）" / "（网页）" for clean card display
    author_clean = re.sub(r"[（(](?:RSS|网页)[）)]\s*$", "", author).strip() or author

    handle = host
    if host in ("x.com", "twitter.com"):
        m = re.search(r"@([A-Za-z0-9_]{1,30})", src)
        if m:
            handle = f"@{m.group(1)}"
        else:
            pm = re.match(r"^/([A-Za-z0-9_]{1,30})/", urllib.parse.urlsplit(url).path or "")
            if pm:
                handle = f"@{pm.group(1)}"
    elif host == "github.com":
        parts = [p for p in (urllib.parse.urlsplit(url).path or "").split("/") if p]
        if parts:
            handle = f"github.com/{parts[0]}"

    bio = f"AIHOT · {host}" if host else "AIHOT 热点库"
    return author_clean[:40], handle[:40], bio[:20]


def _pick_search_terms(
    topic: str,
    zh_queries: List[str],
    en_queries: List[str],
    match_tokens: List[str],
) -> List[str]:
    """Select 2-3 concise high-recall terms for AIHOT /api/v1/items?q=... search."""
    terms: List[str] = []
    seen = set()

    def _add(raw: str) -> None:
        t = re.sub(r"\s+", " ", (raw or "").strip())
        if len(t) < 2 or len(t) > 28:
            return
        low = t.lower()
        if low in seen or low in ("ai", "llm", "model", "models", "news", "today", "热点", "今日", "文章"):
            return
        seen.add(low)
        terms.append(t)

    # Prefer specific short match_tokens first (e.g., "deepseek", "claude code", "目标漂移", "法律")
    for tok in match_tokens or []:
        if len(str(tok).strip()) <= 20:
            _add(str(tok))
        if len(terms) >= 2:
            break

    # Supplement with first word/phrase from English & Chinese queries
    for q in (en_queries or [])[:2]:
        parts = [p for p in str(q).split() if len(p) >= 3]
        if parts:
            _add(" ".join(parts[:2]))
    for q in (zh_queries or [])[:2]:
        parts = [p for p in str(q).split() if len(p) >= 2]
        if parts:
            _add(parts[0])

    if not terms and topic:
        _add(topic[:16])
    return terms[:3]


def _map_item_to_candidate(row: Dict[str, Any], from_hot_rank: int = 0) -> Optional[Dict[str, Any]]:
    links = row.get("links") or {}
    orig_url = str(links.get("original") or "").strip()
    aihot_url = str(links.get("aihot") or "").strip()
    if not orig_url.startswith("http"):
        return None

    host = urllib.parse.urlsplit(orig_url).netloc.lower().removeprefix("www.")
    title = re.sub(r"\s+", " ", str(row.get("title") or row.get("originalTitle") or "").strip())
    if not title:
        return None

    source_obj = row.get("source") or {}
    source_name = str(source_obj.get("name") or "").strip()
    author, handle, bio = _clean_source_display(source_name, orig_url)

    pub_ymd = _parse_iso_to_local_ymd(row.get("publishedAt"))
    disc_ymd = _parse_iso_to_local_ymd(row.get("discoveredAt") or row.get("latestAt"))
    ymd = pub_ymd or disc_ymd
    date_conf = "exact" if pub_ymd else ("inferred" if disc_ymd else "unknown")

    summary = re.sub(r"\s+", " ", str(row.get("summary") or "").strip())
    score_val = int(row.get("score") or 0)
    selected = bool(row.get("selected"))
    src_cnt = int(row.get("sourceCount") or 0)
    sig_cnt = int(row.get("signalCount") or 0)
    src_names = row.get("sourceNames") if isinstance(row.get("sourceNames"), list) else []

    if from_hot_rank > 0:
        if not summary:
            names_str = "、".join(str(x) for x in src_names[:5])
            summary = f"过去 48 小时多源共振热点（#{from_hot_rank}，{src_cnt} 个独立信源 / {sig_cnt} 条关联报道" + (
                f"：{names_str}）。" if names_str else "）。"
            )
        signal = round(170.0 + min(src_cnt, 10) * 18.0 + min(sig_cnt, 30) * 3.0 + max(0, 11 - from_hot_rank) * 4.0, 1)
        metric = f"AIHOT 热点 #{from_hot_rank} · {src_cnt} 源 {sig_cnt} 报道"
    else:
        signal = round(max(40.0, score_val * 1.45) + (32.0 if selected else 0.0), 1)
        if selected and score_val > 0:
            metric = f"AIHOT 精选 · {score_val} 分"
        elif score_val > 0:
            metric = f"AIHOT 动态 · {score_val} 分"
        else:
            metric = "AIHOT 热点库"

    # Intentionally keep fullText empty so AIHOT's external summary is NEVER misclassified as full original text.
    # content_fetcher will fetch the real original article from `url` (links.original) when reachable.
    return {
        "channel": "AIHOT",
        "provider": "aihot",
        "title": title[:140],
        "originalTitle": str(row.get("originalTitle") or "").strip()[:180],
        "author": author,
        "handle": handle,
        "publisherDomain": host,
        "bio": bio,
        "url": orig_url,
        "date": ymd,
        "dateConfidence": date_conf,
        "dateSource": "aihot_published_at" if pub_ymd else ("aihot_discovered_at" if disc_ymd else ""),
        "metric": metric,
        "snippet": summary[:520],
        "fullText": "",
        "signal": signal,
        "aihotId": str(row.get("id") or "").strip(),
        "aihotUrl": aihot_url,
        "aihotScore": score_val,
        "aihotSelected": selected,
        "aihotCategory": str(row.get("category") or "").strip(),
        "storyPublicId": str(row.get("storyPublicId") or "").strip(),
        "sourceCount": src_cnt,
        "signalCount": sig_cnt,
        "attribution": row.get("attribution") if isinstance(row.get("attribution"), dict) else (
            {"name": "AIHOT", "url": aihot_url} if aihot_url else None
        ),
    }


def _hot_topic_matches_focus(row: Dict[str, Any], focus_tokens: List[str]) -> bool:
    if not focus_tokens:
        return True
    blob = " ".join(
        [
            str(row.get("title") or ""),
            str((row.get("source") or {}).get("name") or ""),
            " ".join(str(x) for x in (row.get("sourceNames") or [])),
        ]
    ).lower()
    for tok in focus_tokens:
        t = str(tok).strip().lower()
        if len(t) >= 2 and t in blob:
            return True
    return False


def fetch_aihot(
    topic: str,
    zh_queries: List[str],
    en_queries: List[str],
    match_tokens: List[str],
    window_days: int,
    is_broad_hotspot: bool,
    log: Callable[[str], None],
    errors_out: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Fetch recent AI candidates via AIHOT Public REST API v1 (optional personal-use channel)."""
    win = "24h" if int(window_days or 10) <= 2 else "7d"
    candidates: List[Dict[str, Any]] = []
    seen_urls: Dict[str, int] = {}
    cache_notes: List[str] = []

    def _add_candidate(cand: Optional[Dict[str, Any]]) -> None:
        if not cand:
            return
        key = cand["url"].split("#", 1)[0].rstrip("/").lower()
        if key in seen_urls:
            idx = seen_urls[key]
            existing = candidates[idx]
            # Merge hot-topic rank metadata into richer item summary (or vice versa)
            if len(cand.get("snippet") or "") > len(existing.get("snippet") or ""):
                existing["snippet"] = cand["snippet"]
            if cand.get("dateConfidence") == "exact" and existing.get("dateConfidence") != "exact":
                existing["date"] = cand["date"]
                existing["dateConfidence"] = "exact"
            if cand.get("signal", 0) > existing.get("signal", 0):
                existing["signal"] = cand["signal"]
                existing["metric"] = cand["metric"]
            if cand.get("storyPublicId") and not existing.get("storyPublicId"):
                existing["storyPublicId"] = cand["storyPublicId"]
            return
        seen_urls[key] = len(candidates)
        candidates.append(cand)

    def _call(path: str) -> Optional[Dict[str, Any]]:
        data, note = _get_json_cached(path)
        cache_notes.append(note)
        if note.startswith("error:"):
            err = f"AIHOT 接口异常（{note[6:]}）"
            if errors_out is not None and err not in errors_out:
                errors_out.append(err)
        elif note == "budget":
            err = f"AIHOT 本地每小时软上限已达（{HOURLY_SOFT_LIMIT} 次/小时），已跳过以遵守接口限流"
            if errors_out is not None and err not in errors_out:
                errors_out.append(err)
        return data

    # 1. Always inspect 48h multi-source hot-topics (1 lightweight cached call)
    hot_data = _call("/api/v1/hot-topics?lang=zh")
    hot_items = (hot_data or {}).get("items") or []
    focus_tokens = [t for t in (match_tokens or []) if len(str(t).strip()) >= 2]
    for rank_i, row in enumerate(hot_items, start=1):
        if is_broad_hotspot or _hot_topic_matches_focus(row, focus_tokens):
            _add_candidate(_map_item_to_candidate(row, from_hot_rank=int(row.get("rank") or rank_i)))

    if is_broad_hotspot:
        # Broad AI hotspot: selected curated feed first (high signal-to-noise), fallback to `all` if sparse
        sel_data = _call(f"/api/v1/items?mode=selected&window={win}&by=timeline&limit=45&lang=zh")
        for row in (sel_data or {}).get("items") or []:
            _add_candidate(_map_item_to_candidate(row))

        if len(candidates) < 20:
            all_data = _call(f"/api/v1/items?mode=all&window={win}&by=timeline&limit=40&lang=zh")
            for row in (all_data or {}).get("items") or []:
                _add_candidate(_map_item_to_candidate(row))
    else:
        # Custom niche topic: search `mode=all` with concise keywords to avoid double-filtering
        terms = _pick_search_terms(topic, zh_queries, en_queries, match_tokens)
        for term in terms:
            qs = urllib.parse.urlencode(
                {"mode": "all", "window": win, "by": "timeline", "q": term, "limit": 30, "lang": "zh"}
            )
            res = _call(f"/api/v1/items?{qs}")
            for row in (res or {}).get("items") or []:
                _add_candidate(_map_item_to_candidate(row))

    cached_hits = sum(1 for n in cache_notes if n in ("fresh_cache", "304_cache"))
    win_note = f"近 {win}" + ("，超出 7 天由自有渠道补齐" if int(window_days or 10) > 7 else "")
    cache_str = f" · 缓存/304 命中 {cached_hits}/{len(cache_notes)}" if cached_hits else ""
    mode_lbl = "热点榜+精选" if is_broad_hotspot else "按词全量检索"
    log(f"[AIHOT] 获取 {len(candidates)} 条候选（{mode_lbl} · {win_note}{cache_str}）")
    return candidates
