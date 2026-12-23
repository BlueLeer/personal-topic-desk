#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-ban-risk X & Web collector powered by Tavily Search API (free tier: 1,000 credits/month).

Uses `search_depth="basic"` (1 credit per query) by default so 1,000 free monthly credits
comfortably support ~300-500 topic collections per month without ever touching a personal X account.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import config

_LOCK = threading.RLock()

TAVILY_API_URL = "https://api.tavily.com/search"
SETTINGS_JSON = config.DATA_DIR / "settings.json"
USAGE_JSON = config.DATA_DIR / "tavily_usage.json"
DEFAULT_MONTHLY_LIMIT = int(os.environ.get("AI_HOT_TAVILY_MONTHLY_LIMIT", "1000"))
SAFE_CAP_RATIO = 0.98  # Stop at 980/1000 by default so free tier is never exceeded accidentally
TWITTER_SNOWFLAKE_EPOCH_MS = 1288834974657  # 2010-11-04T01:42:54.657Z

# Official / core AI builder handles on X -> elevated to T1 / T1.5
X_T1_HANDLES = {
    "openai",
    "openaidevs",
    "chatgptapp",
    "anthropicai",
    "claudedevs",
    "claudeai",
    "googledeepmind",
    "googleai",
    "googlelabs",
    "aiatmeta",
    "huggingface",
    "mistralai",
    "xai",
    "deepseek_ai",
    "alibaba_qwen",
    "cursor_ai",
    "vercel",
    "langchainai",
    "github",
}
X_T1_5_HANDLES = {
    "karpathy",
    "sama",
    "gdb",
    "simonw",
    "ylecun",
    "demishassabis",
    "darioamodei",
    "satyanadella",
    "arthurmensch",
    "polynoamial",
    "jeffdean",
    "ilyasut",
    "swyx",
    "emollick",
    "drjimfan",
    "hardmaru",
    "rasbt",
    "jxnlco",
    "hwchase17",
    "goodside",
    "bindureddy",
    "eladgil",
}


def _load_json(path: pathlib.Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_json_private(path: pathlib.Path, data: Dict[str, Any], private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{threading.get_ident()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    if private:
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
    tmp.replace(path)
    if private:
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass


def _current_month_key() -> str:
    return datetime.now().strftime("%Y-%m")


def get_api_key() -> Tuple[str, str]:
    """Return (api_key, source) where source is 'env' | 'settings' | 'none'."""
    env_key = (os.environ.get("TAVILY_API_KEY") or "").strip()
    if env_key:
        return env_key, "env"
    with _LOCK:
        settings = _load_json(SETTINGS_JSON)
    file_key = str(settings.get("tavilyApiKey") or "").strip()
    if file_key:
        return file_key, "settings"
    return "", "none"


def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return key[:4] + "****"
    return f"{key[:5]}****{key[-4:]}"


def _reserve_credits(credits: int, bucket: str) -> Tuple[bool, int, int]:
    """Atomically check safe cap and reserve credits BEFORE firing external HTTP requests."""
    ym = _current_month_key()
    cap = int(DEFAULT_MONTHLY_LIMIT * SAFE_CAP_RATIO)
    need = max(0, int(credits))
    with _LOCK:
        usage = _load_json(USAGE_JSON)
        row = usage.get(ym) or {"credits": 0, "calls": 0, "xCalls": 0, "webCalls": 0, "testCalls": 0}
        used = int(row.get("credits", 0))
        if used + need > cap:
            return False, used, DEFAULT_MONTHLY_LIMIT
        row["credits"] = used + need
        row["calls"] = int(row.get("calls", 0)) + (1 if need > 0 else 0)
        if bucket in ("xCalls", "webCalls", "testCalls"):
            row[bucket] = int(row.get(bucket, 0)) + (1 if need > 0 else 0)
        row["updatedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
        usage[ym] = row
        _save_json_private(USAGE_JSON, usage, private=False)
        return True, int(row["credits"]), DEFAULT_MONTHLY_LIMIT


def _refund_credits(credits: int, bucket: str) -> None:
    """Refund reserved credits only when request failed locally before hitting Tavily billing."""
    ym = _current_month_key()
    amt = max(0, int(credits))
    if amt <= 0:
        return
    with _LOCK:
        usage = _load_json(USAGE_JSON)
        row = usage.get(ym)
        if not isinstance(row, dict):
            return
        row["credits"] = max(0, int(row.get("credits", 0)) - amt)
        row["calls"] = max(0, int(row.get("calls", 0)) - 1)
        if bucket in ("xCalls", "webCalls", "testCalls"):
            row[bucket] = max(0, int(row.get(bucket, 0)) - 1)
        row["updatedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
        usage[ym] = row
        _save_json_private(USAGE_JSON, usage, private=False)


def get_tavily_status() -> Dict[str, Any]:
    key, source = get_api_key()
    ym = _current_month_key()
    with _LOCK:
        usage = _load_json(USAGE_JSON)
    row = usage.get(ym) or {}
    used = int(row.get("credits", 0))
    limit = DEFAULT_MONTHLY_LIMIT
    remaining = max(0, limit - used)
    return {
        "configured": bool(key),
        "source": source,
        "maskedKey": _mask_key(key),
        "month": ym,
        "usedCredits": used,
        "monthlyLimit": limit,
        "remainingCredits": remaining,
        "localXDisabled": True,
    }


def _call_tavily_search(
    api_key: str,
    query: str,
    *,
    include_domains: Optional[List[str]] = None,
    exclude_domains: Optional[List[str]] = None,
    time_range: Optional[str] = None,
    max_results: int = 10,
    search_depth: str = "basic",
    topic: str = "general",
    timeout: int = 18,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "query": query,
        "search_depth": search_depth,
        "topic": topic,
        "max_results": max(1, min(int(max_results), 20)),
        "include_answer": False,
        "include_raw_content": False,
    }
    if include_domains:
        payload["include_domains"] = include_domains
    if exclude_domains:
        payload["exclude_domains"] = exclude_domains
    if time_range in ("day", "week", "month", "year"):
        payload["time_range"] = time_range

    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        TAVILY_API_URL,
        data=raw,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "Personal-Topic-Desk/2.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        if e.code == 401:
            raise RuntimeError("Tavily API Key 无效（HTTP 401），请检查是否复制完整。") from e
        if e.code in (429, 432, 433):
            raise RuntimeError(f"Tavily 免费额度已达上限或触发限流（HTTP {e.code}）。") from e
        raise RuntimeError(f"Tavily API 返回 HTTP {e.code}: {err_body or e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"无法连接 Tavily API（请检查网络/代理）: {e.reason}") from e


def save_api_key(api_key: str, verify: bool = True) -> Dict[str, Any]:
    cleaned = (api_key or "").strip()
    if not cleaned:
        with _LOCK:
            settings = _load_json(SETTINGS_JSON)
            settings.pop("tavilyApiKey", None)
            _save_json_private(SETTINGS_JSON, settings, private=True)
        return {"ok": True, "message": "已清除本地保存的 Tavily API Key。", "status": get_tavily_status()}

    if not cleaned.startswith("tvly-") or len(cleaned) < 16:
        raise ValueError("Tavily API Key 格式不正确（应以 `tvly-` 开头）。")

    if verify:
        ok_budget, used, limit = _reserve_credits(1, "testCalls")
        if not ok_budget:
            raise RuntimeError(f"Tavily 本月本地额度已达安全上限（{used}/{limit}），已暂停验证调用。")
        try:
            _call_tavily_search(
                cleaned,
                "OpenAI",
                max_results=1,
                search_depth="basic",
                timeout=15,
            )
        except Exception as e:
            if "HTTP 401" in str(e) or "无法连接" in str(e):
                _refund_credits(1, "testCalls")
            raise

    with _LOCK:
        settings = _load_json(SETTINGS_JSON)
        settings["tavilyApiKey"] = cleaned
        _save_json_private(SETTINGS_JSON, settings, private=True)

    return {
        "ok": True,
        "verified": verify,
        "message": "Tavily API Key 验证通过并已安全保存到本机（权限 600）。",
        "status": get_tavily_status(),
    }


def _window_to_time_range(window_days: int) -> str:
    d = max(1, int(window_days or 10))
    if d <= 2:
        return "day"
    if d <= 7:
        return "week"
    if d <= 35:
        return "month"
    return "year"


def _parse_ymd(raw: Any) -> str:
    s = str(raw or "").strip()
    m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    return ""


def _parse_x_url(url: str) -> Optional[Dict[str, Any]]:
    """Accept genuine X status/article URLs and extract handle & type."""
    try:
        p = urllib.parse.urlsplit((url or "").strip())
    except Exception:
        return None
    host = (p.netloc or "").lower().removeprefix("www.")
    if host not in ("x.com", "twitter.com", "mobile.x.com", "mobile.twitter.com"):
        return None
    path = p.path or ""
    m_status = re.match(r"^/([A-Za-z0-9_]{1,30})/status/(\d+)", path)
    if m_status:
        handle = m_status.group(1)
        if handle.lower() in ("i", "home", "explore", "search", "hashtag"):
            return None
        return {
            "handle": handle,
            "tweetId": m_status.group(2),
            "isXArticle": False,
            "canonicalUrl": f"https://x.com/{handle}/status/{m_status.group(2)}",
        }
    m_art = re.match(r"^/([A-Za-z0-9_]{1,30})/articles?/([A-Za-z0-9_-]+)", path)
    if m_art:
        handle = m_art.group(1)
        return {
            "handle": handle,
            "tweetId": m_art.group(2),
            "isXArticle": True,
            "canonicalUrl": f"https://x.com{path}",
        }
    if re.match(r"^/i/articles?/", path):
        return {
            "handle": "XArticle",
            "tweetId": path.rsplit("/", 1)[-1],
            "isXArticle": True,
            "canonicalUrl": f"https://x.com{path}",
        }
    return None


def _clean_x_title(raw_title: str, content: str, handle: str) -> str:
    t = (raw_title or "").strip()
    # Strip boilerplate "Name on X: \"...\" / X" wrappers from search titles
    m = re.match(r'^.+?\s+on\s+X:\s*["“](.+?)["”]\s*(?:/\s*X)?$', t)
    if m:
        t = m.group(1).strip()
    else:
        t = re.sub(r"\s*(?:/\s*X|\|\s*X|-\s*X)\s*$", "", t).strip()
    if not t or len(t) < 8:
        first_line = re.sub(r"\s+", " ", (content or "").strip())
        t = first_line[:96] if first_line else f"@{handle} 的 X 帖子"
    return t[:110] + ("…" if len(t) > 110 else "")


def _clean_x_author(raw_title: str, handle: str) -> str:
    m = re.match(r"^([^:]{2,40}?)\s+on\s+X:", (raw_title or "").strip())
    if m:
        return m.group(1).strip()
    return handle


def extract_x_date_from_url(url: str) -> Tuple[str, str, str]:
    """Decode UTC/local publication date from numeric X Snowflake ID.

    Returns (ymd, date_confidence, date_source):
    - `/status/<digits>` -> ('YYYY-MM-DD', 'exact', 'snowflake_status_id')
    - `/article(s)/<digits>` -> ('YYYY-MM-DD', 'inferred', 'snowflake_article_id')
    - Otherwise or out-of-range -> ('', 'unknown', '')
    """
    parsed = _parse_x_url(url)
    if not parsed:
        return "", "unknown", ""
    raw_id = str(parsed.get("tweetId") or "").strip()
    if not raw_id.isdigit():
        return "", "unknown", ""
    try:
        snowflake = int(raw_id)
        if snowflake <= 0:
            return "", "unknown", ""
        ts_ms = (snowflake >> 22) + TWITTER_SNOWFLAKE_EPOCH_MS
        dt_utc = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
        now_utc = datetime.now(timezone.utc)
        # Guard against corrupted or future timestamps
        if dt_utc < datetime(2010, 11, 4, tzinfo=timezone.utc) or dt_utc > (now_utc + timedelta(days=1)):
            return "", "unknown", ""
        ymd = dt_utc.astimezone().strftime("%Y-%m-%d")
        if parsed.get("isXArticle"):
            return ymd, "inferred", "snowflake_article_id"
        return ymd, "exact", "snowflake_status_id"
    except Exception:
        return "", "unknown", ""


def fetch_tavily_x(
    queries: List[str],
    window_days: int,
    log: Callable[[str], None],
    errors_out: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Search X posts & X Articles via Tavily API (`include_domains: x.com`), zero account risk."""
    api_key, _ = get_api_key()
    if not api_key:
        msg = "Tavily API Key 未配置，已跳过 X 安全检索（请在新建采集弹窗点击「配置 Key」填入免费 Tavily Key）。"
        log(f"[Tavily X] {msg}")
        if errors_out is not None:
            errors_out.append(msg)
        return []

    clean_queries = [q.strip() for q in (queries or []) if (q or "").strip()][:2]
    if not clean_queries:
        return []

    time_range = _window_to_time_range(window_days)
    items: List[Dict[str, Any]] = []
    seen_urls = set()

    for q in clean_queries:
        ok_budget, used, limit = _reserve_credits(1, "xCalls")
        if not ok_budget:
            msg = f"Tavily 本月免费额度已接近上限（{used}/{limit}），已自动暂停调用以避免超额扣费。"
            log(f"[Tavily X] {msg}")
            if errors_out is not None and msg not in errors_out:
                errors_out.append(msg)
            break
        try:
            data = _call_tavily_search(
                api_key,
                q,
                include_domains=["x.com", "twitter.com"],
                time_range=time_range,
                max_results=10,
                search_depth="basic",
                topic="general",
            )
        except Exception as e:
            err_msg = str(e)
            if "HTTP 401" in err_msg or "无法连接" in err_msg:
                _refund_credits(1, "xCalls")
            log(f"[Tavily X] 检索失败 ({q}): {err_msg}")
            if errors_out is not None and err_msg not in errors_out:
                errors_out.append(err_msg)
            if "401" in err_msg or "上限" in err_msg:
                break
            continue

        for row in data.get("results") or []:
            url = (row.get("url") or "").strip()
            parsed_x = _parse_x_url(url)
            if not parsed_x:
                continue
            canon = parsed_x["canonicalUrl"]
            if canon in seen_urls:
                continue
            seen_urls.add(canon)

            handle = parsed_x["handle"]
            hlow = handle.lower()
            raw_title = (row.get("title") or "").strip()
            content = re.sub(r"\s+", " ", (row.get("content") or "").strip())
            score = float(row.get("score") or 0.0)
            ymd = _parse_ymd(row.get("published_date"))
            date_conf = "exact" if ymd else "unknown"
            date_src = "tavily_published_date" if ymd else ""
            if not ymd:
                ymd, date_conf, date_src = extract_x_date_from_url(canon)
            tier = "T1" if hlow in X_T1_HANDLES else ("T1_5" if hlow in X_T1_5_HANDLES else "T2")
            author = _clean_x_author(raw_title, handle)
            title = _clean_x_title(raw_title, content, handle)
            pct = int(round(max(0.0, min(1.0, score)) * 100))

            items.append(
                {
                    "channel": "X",
                    "title": title,
                    "author": author,
                    "handle": f"@{handle}",
                    "bio": f"X @{handle}"[:20],
                    "url": canon,
                    "date": ymd,
                    "dateConfidence": date_conf,
                    "dateSource": date_src,
                    "likes": 0,
                    "retweets": 0,
                    "replies": 0,
                    "isXArticle": bool(parsed_x["isXArticle"]),
                    "viaTavily": True,
                    "tavilyScore": score,
                    "metric": f"X · Tavily 相关度 {pct}%",
                    "snippet": content[:520],
                    "fullText": content[:1800] if len(content) >= 140 else "",
                    "signal": round(score * 100.0 + (25.0 if parsed_x["isXArticle"] else 0.0), 1),
                    "feed_tier": "official" if tier == "T1" else ("builder" if tier == "T1_5" else "community"),
                }
            )

    st = get_tavily_status()
    log(f"[Tavily X] 获取 {len(items)} 条 X 推文候选（本月额度 {st['usedCredits']}/{st['monthlyLimit']}）")
    return items


def fetch_tavily_web(
    queries: List[str],
    window_days: int,
    log: Callable[[str], None],
) -> List[Dict[str, Any]]:
    """Optional high-signal direct-URL web boost via Tavily (1 credit/topic when configured)."""
    api_key, _ = get_api_key()
    if not api_key:
        return []

    clean_queries = [q.strip() for q in (queries or []) if (q or "").strip()][:1]
    if not clean_queries:
        return []

    time_range = _window_to_time_range(window_days)
    exclude = ["x.com", "twitter.com", "youtube.com", "tiktok.com", "facebook.com", "instagram.com", "pinterest.com"]
    items: List[Dict[str, Any]] = []
    seen = set()

    for q in clean_queries:
        ok_budget, _, _ = _reserve_credits(1, "webCalls")
        if not ok_budget:
            break
        try:
            data = _call_tavily_search(
                api_key,
                q,
                exclude_domains=exclude,
                time_range=time_range,
                max_results=10,
                search_depth="basic",
                topic="general",
            )
        except Exception as e:
            if "HTTP 401" in str(e) or "无法连接" in str(e):
                _refund_credits(1, "webCalls")
            log(f"[Tavily Web] 补充检索跳过: {e}")
            return []

        for row in data.get("results") or []:
            url = (row.get("url") or "").strip()
            title = (row.get("title") or "").strip()
            if not url or not title or url in seen:
                continue
            seen.add(url)
            host = urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")
            if config.is_blocked_domain(host):
                continue
            content = re.sub(r"\s+", " ", (row.get("content") or "").strip())
            score = float(row.get("score") or 0.0)
            ymd = _parse_ymd(row.get("published_date"))
            pct = int(round(max(0.0, min(1.0, score)) * 100))
            items.append(
                {
                    "channel": "Web",
                    "title": title[:120],
                    "author": host or "Web",
                    "handle": host,
                    "publisherDomain": host,
                    "bio": f"Web · {host}"[:20],
                    "url": url,
                    "date": ymd,
                    "dateConfidence": "exact" if ymd else "unknown",
                    "viaTavily": True,
                    "tavilyScore": score,
                    "metric": f"{host} · Tavily {pct}%",
                    "snippet": content[:520],
                    "fullText": content[:2200] if len(content) >= 160 else "",
                    "signal": round(score * 90.0, 1),
                }
            )

    st = get_tavily_status()
    log(f"[Tavily Web] 补充直链深度网页 {len(items)} 条（本月额度 {st['usedCredits']}/{st['monthlyLimit']}）")
    return items
