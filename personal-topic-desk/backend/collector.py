#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Multi-source topic collector (HN, GitHub, RSS, Google News, Reddit) with optional AI curation."""

import concurrent.futures
import hashlib
import html
import json
import math
import os
import pathlib
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import aihot_collector
import config
import content_fetcher
import storage
import tavily_collector

_REDDIT_COOLDOWN_UNTIL = 0.0
_CLI_SEMAPHORE = threading.Semaphore(max(1, int(os.environ.get("AI_HOT_MAX_CLI_CONCURRENCY", "2"))))

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Personal-Topic-Desk/1.0"
WEEKDAY_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

PLAYBOOK_HINTS = (
    "github.com",
    "workflow",
    "tutorial",
    "guide",
    "demo",
    "prompt",
    "playbook",
    "awesome-",
    "open source",
    "tool",
    "cli",
    "mcp",
    "agent",
    "sdk",
    "玩法",
    "教程",
    "实操",
    "工具",
    "工作流",
    "开源",
    "提示词",
    "指南",
    "复现",
)

SPAM_HINTS = (
    "making millionaires",
    "get rich quick",
    "buy followers",
    "免费领课",
    "加vx",
    "暴富",
)


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def _slugify(text: str) -> str:
    """Deterministic cross-process slug (SHA-1 based so CJK topics never collide or drift)."""
    norm = re.sub(r"\s+", " ", (text or "").strip()).lower()
    h = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]
    ascii_part = re.sub(r"[^a-z0-9]+", "-", norm).strip("-")
    if ascii_part and not _has_cjk(norm):
        return f"{ascii_part[:30]}-{h[:6]}"
    if ascii_part:
        return f"{ascii_part[:18]}-{h}"
    return f"topic-{h}"


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    txt = html.unescape(raw)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _http_get(url: str, timeout: int = 10, extra_headers: Optional[Dict[str, str]] = None) -> bytes:
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _http_get_json(url: str, timeout: int = 10, extra_headers: Optional[Dict[str, str]] = None) -> Any:
    raw = _http_get(url, timeout=timeout, extra_headers=extra_headers)
    return json.loads(raw.decode("utf-8", errors="ignore"))


def _http_get_text(url: str, timeout: int = 10, extra_headers: Optional[Dict[str, str]] = None) -> str:
    raw = _http_get(url, timeout=timeout, extra_headers=extra_headers)
    return raw.decode("utf-8", errors="ignore")


ZH_TO_EN_GLOSSARY: List[Tuple[str, str, List[str]]] = [
    ("中美", "US China", ["china", "chinese", "us", "中美"]),
    ("国产大模型", "Chinese LLM", ["china", "chinese", "llm", "deepseek", "qwen", "国产大模型"]),
    ("中国", "China", ["china", "chinese", "中国"]),
    ("美国", "US", ["us", "usa", "openai", "anthropic", "美国"]),
    ("大模型", "LLM AI models", ["llm", "ai", "model", "models", "大模型"]),
    ("人工智能", "AI", ["ai", "人工智能"]),
    ("对比", "comparison", ["comparison", "vs", "benchmark", "对比"]),
    ("比较", "comparison", ["comparison", "vs", "benchmark", "比较"]),
    ("评测", "benchmark", ["benchmark", "eval", "评测"]),
    ("智能体", "AI Agent", ["agent", "agents", "智能体"]),
    ("编程", "AI coding", ["coding", "code", "编程"]),
    ("多模态", "multimodal", ["multimodal", "vision", "多模态"]),
    ("推理", "reasoning", ["reasoning", "inference", "推理"]),
    ("开源", "open source", ["open source", "open-source", "开源"]),
    ("视频生成", "AI video generation", ["video", "sora", "kling", "veo", "视频"]),
    ("图像生成", "AI image generation", ["image", "diffusion", "图像"]),
    ("语音", "voice TTS", ["voice", "tts", "audio", "语音"]),
    ("算力", "AI compute GPU", ["gpu", "compute", "chips", "算力"]),
    ("芯片", "AI chips GPU", ["chips", "gpu", "nvidia", "芯片"]),
    ("具身智能", "embodied AI robotics", ["robotics", "robot", "embodied", "具身智能"]),
    ("机器人", "robotics AI", ["robotics", "robot", "机器人"]),
    ("法律", "legal AI", ["legal", "law", "法律"]),
    ("医疗", "medical AI", ["medical", "health", "医疗"]),
    ("金融", "finance AI", ["finance", "fintech", "金融"]),
    ("提示词", "prompt engineering", ["prompt", "prompts", "提示词"]),
    ("工作流", "AI workflow", ["workflow", "automation", "工作流"]),
    ("本地部署", "local LLM", ["local", "ollama", "llama.cpp", "本地部署"]),
    ("微调", "fine-tuning", ["fine-tuning", "finetune", "lora", "微调"]),
    ("检索增强", "RAG", ["rag", "retrieval", "检索"]),
]

ZH_FILLER_RE = re.compile(r"(目前|当前|现在|最新|近期|以及|还有|关于|如何|怎么|怎样|现状|趋势|发展|情况|分析|解读|探讨|研究|的|了|吗|呢|和|与|及)")


GENERIC_NOISE_TOKENS = {"ai", "us", "usa", "model", "models", "china", "chinese", "open", "source", "vs", "and", "the", "for", "with"}


def _rule_expand_bilingual(topic_clean: str, extra_keywords: Optional[List[str]] = None) -> Dict[str, List[str]]:
    """Fast deterministic bilingual query expansion for Chinese/English topics."""
    zh_queries: List[str] = []
    en_queries: List[str] = []
    tokens: List[str] = []

    def _add_unique(lst: List[str], val: str) -> None:
        v = re.sub(r"\s+", " ", (val or "").strip())
        if len(v) >= 2 and v.lower() not in {x.lower() for x in lst}:
            lst.append(v)

    # 1. Extract English/numeric phrases from topic
    en_phrases = re.findall(r"[A-Za-z][A-Za-z0-9._+-]*(?:\s+[A-Za-z0-9._+-]+){0,3}", topic_clean)
    for phrase in en_phrases:
        _add_unique(en_queries, phrase)
        _add_unique(tokens, phrase.lower())

    # 2. User-supplied keywords
    for kw in extra_keywords or []:
        k = str(kw).strip()
        if not k:
            continue
        if _has_cjk(k):
            _add_unique(zh_queries, k)
        else:
            _add_unique(en_queries, k)
        _add_unique(tokens, k.lower())

    # 3. Chinese topic handling: strip fillers into short zh queries + map glossary into en queries
    if _has_cjk(topic_clean):
        compact_zh = ZH_FILLER_RE.sub(" ", topic_clean)
        compact_zh = re.sub(r"[，。、；：！？/|,;:!?]+", " ", compact_zh)
        zh_parts = [p.strip() for p in compact_zh.split() if len(p.strip()) >= 2]
        if zh_parts:
            _add_unique(zh_queries, " ".join(zh_parts[:3]))
            if len(zh_parts) >= 2:
                _add_unique(zh_queries, "".join(zh_parts[:2]))
            for p in zh_parts:
                _add_unique(tokens, p.lower())
        elif len(topic_clean) <= 12:
            _add_unique(zh_queries, topic_clean)

        # Glossary-based English query synthesis (always keep domain anchor, avoid bare "US China")
        en_terms: List[str] = []
        for zh_term, en_term, extra_toks in ZH_TO_EN_GLOSSARY:
            if zh_term in topic_clean:
                for w in en_term.split():
                    if w.lower() not in {x.lower() for x in en_terms}:
                        en_terms.append(w)
                for t in extra_toks:
                    _add_unique(tokens, t.lower())

        if en_terms:
            _add_unique(en_queries, " ".join(en_terms[:4]))
        # Special popular pair: China + LLM/AI -> add specific model/benchmark queries
        if ("中国" in topic_clean or "国产" in topic_clean or "中美" in topic_clean) and (
            "大模型" in topic_clean or "ai" in topic_clean.lower() or "llm" in topic_clean.lower()
        ):
            _add_unique(en_queries, "China AI models DeepSeek Qwen")
            _add_unique(en_queries, "Chinese LLM US comparison")
            for t in ("deepseek", "qwen", "chinese llm", "china ai", "大模型", "国产大模型", "中美"):
                _add_unique(tokens, t)
    else:
        _add_unique(en_queries, topic_clean)

    # Split remaining specific tokens (skip overly broad single words when specific ones exist)
    specific_tokens = [t for t in tokens if t not in GENERIC_NOISE_TOKENS]
    if specific_tokens:
        tokens = specific_tokens
    else:
        for q in zh_queries + en_queries:
            for part in re.split(r"[\s/,，、·|]+", q.lower()):
                if len(part) >= 2 and part not in {"vs", "and", "the", "for", "with"}:
                    _add_unique(tokens, part)

    if not zh_queries and not en_queries and topic_clean:
        en_queries.append(topic_clean)

    return {
        "intent": topic_clean,
        "facets": [],
        "mustHave": [],
        "avoid": [],
        "zh_queries": zh_queries[:3],
        "en_queries": en_queries[:3],
        "github_queries": en_queries[:2] or zh_queries[:1],
        "match_tokens": tokens[:16],
        "source_tags": [],
    }


def expand_bilingual_queries(
    topic: str,
    audience: str = "",
    extra_keywords: Optional[List[str]] = None,
    use_ai: bool = False,
    ai_engine: str = "agy",
    log: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Expand topic into a structured bilingual research plan (rule + optional AI)."""
    logger = log or (lambda msg: None)
    topic_clean = re.sub(r"\s+", " ", (topic or "").strip())
    plan = _rule_expand_bilingual(topic_clean, extra_keywords)

    # Enhance with LLM Topic Research Plan whenever AI mode is enabled
    if use_ai:
        chosen, bin_path = _pick_cli_engine(ai_engine)
        if chosen:
            try:
                prompt = _load_prompt(
                    "expand_query",
                    topic=topic_clean,
                    audience=audience or "AI 爱好者",
                    keywords_json=json.dumps(extra_keywords or [], ensure_ascii=False),
                )
                if chosen == "agy":
                    cmd = [bin_path, "--output-format", "text", f"--print={prompt}"]
                else:
                    cmd = [bin_path, "exec", "-C", str(config.WORKSPACE_ROOT), "--skip-git-repo-check", "-s", "read-only", prompt]
                logger(f"[检索规划] 正在调用 {chosen} CLI 拆解专题研究计划与双语检索词...")
                proc = subprocess.run(
                    cmd,
                    cwd=str(config.WORKSPACE_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=50,
                )
                out = (proc.stdout or "").strip()
                m = re.search(r"\{[\s\S]*\}", out)
                if m:
                    parsed = json.loads(m.group(0))
                    if isinstance(parsed, dict):
                        if parsed.get("intent"):
                            plan["intent"] = str(parsed["intent"]).strip()
                        for list_k in ("facets", "mustHave", "avoid", "source_tags"):
                            vals = [str(x).strip() for x in (parsed.get(list_k) or []) if str(x).strip()]
                            if vals:
                                plan[list_k] = vals[:6]
                        ai_zh = [str(x).strip() for x in (parsed.get("zh_queries") or []) if str(x).strip()]
                        ai_en = [str(x).strip() for x in (parsed.get("en_queries") or []) if str(x).strip()]
                        ai_gh = [str(x).strip() for x in (parsed.get("github_queries") or []) if str(x).strip()]
                        ai_toks = [
                            str(x).strip().lower()
                            for x in (parsed.get("match_tokens") or [])
                            if len(str(x).strip()) >= 2 and str(x).strip().lower() not in GENERIC_NOISE_TOKENS
                        ]
                        if ai_zh:
                            plan["zh_queries"] = (ai_zh + [q for q in plan["zh_queries"] if q not in ai_zh])[:3]
                        if ai_en:
                            plan["en_queries"] = (ai_en + [q for q in plan["en_queries"] if q not in ai_en])[:3]
                        if ai_gh:
                            plan["github_queries"] = ai_gh[:2]
                        if ai_toks:
                            merged_t = list(ai_toks)
                            for t in plan["match_tokens"]:
                                if t not in merged_t and t not in GENERIC_NOISE_TOKENS:
                                    merged_t.append(t)
                            plan["match_tokens"] = merged_t[:16]
                        avoid_note = f" | 排除={plan['avoid'][:3]}" if plan.get("avoid") else ""
                        logger(
                            f"[检索规划] AI 规划完成 | 维度={plan['facets'][:4]} | "
                            f"中文={plan['zh_queries']} | 英文={plan['en_queries']}{avoid_note}"
                        )
            except Exception as e:
                logger(f"[检索规划] AI 扩展跳过（使用内置双语规则）: {e}")

    return plan


def extract_queries(topic: str, extra_keywords: Optional[List[str]] = None) -> Tuple[List[str], List[str]]:
    """Backward-compatible wrapper returning (combined_queries, match_tokens)."""
    plan = _rule_expand_bilingual(re.sub(r"\s+", " ", (topic or "").strip()), extra_keywords)
    combined = (plan["en_queries"] + plan["zh_queries"])[:4]
    return combined, plan["match_tokens"][:14]


def _parse_date_ymd(raw: str) -> str:
    """Parse date string to YYYY-MM-DD, returning '' when unknown (never silently faking today)."""
    if not raw:
        return ""
    s = raw.strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    for fmt in (
        "%a, %d %b %Y %H:%M:%S %Z",
        "%a, %d %b %Y %H:%M:%S %z",
        "%d %b %Y %H:%M:%S %z",
        "%Y/%m/%d",
    ):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(s)
        if dt:
            return dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    return ""


def _is_within_window(date_ymd: str, window_days: int, allow_unknown: bool = False) -> bool:
    if not date_ymd:
        return allow_unknown
    try:
        dt = datetime.strptime(date_ymd, "%Y-%m-%d")
        now = datetime.now()
        cutoff = now - timedelta(days=max(1, int(window_days)) + 1)
        upper = now + timedelta(days=1)
        return cutoff <= dt <= upper
    except Exception:
        return allow_unknown


def _token_hit(tok: str, text_low: str) -> bool:
    """Boundary-aware match for ASCII tokens; substring match for CJK/phrases."""
    if not tok or not text_low:
        return False
    if _has_cjk(tok) or " " in tok:
        return tok in text_low
    if len(tok) <= 4 and re.fullmatch(r"[a-z0-9]+", tok):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", text_low))
    return tok in text_low


def _make_concise_queries(queries: List[str], max_words: int = 2, limit: int = 4) -> List[str]:
    """Convert 3-5 word phrases into crisp 2-word AND queries for GitHub Search & HN Algolia."""
    stop = {"the", "for", "and", "with", "from", "how", "using", "real", "best", "practical", "everyday", "personal", "non-technical", "use", "cases", "tips"}
    out: List[str] = []
    seen = set()

    def _push(q: str) -> None:
        qn = re.sub(r"\s+", " ", (q or "").strip())
        if qn and qn.lower() not in seen:
            seen.add(qn.lower())
            out.append(qn)

    for raw in queries:
        words = [w for w in re.split(r"\s+", (raw or "").strip()) if w]
        if len(words) <= max_words:
            _push(" ".join(words))
        else:
            core = [w for w in words if w.lower() not in stop]
            if len(core) >= max_words:
                _push(" ".join(core[:max_words]))
                if len(core) >= max_words + 1:
                    _push(f"{core[0]} {core[2]}")
            else:
                _push(" ".join(words[:max_words]))
    return out[:limit]


def fetch_hacker_news(queries: List[str], window_days: int, log: Callable[[str], None]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    seen = set()
    cutoff_ts = int((datetime.now(timezone.utc) - timedelta(days=max(1, int(window_days)))).timestamp())
    hn_queries = _make_concise_queries(queries, max_words=2, limit=4)

    for q in hn_queries:
        # Enforce time window + minimum community points on BOTH HN endpoints
        nf = urllib.parse.quote(f"created_at_i>{cutoff_ts},points>=10")
        for endpoint in (
            f"https://hn.algolia.com/api/v1/search?query={urllib.parse.quote(q)}&tags=story&numericFilters={nf}&hitsPerPage=15",
            f"https://hn.algolia.com/api/v1/search_by_date?query={urllib.parse.quote(q)}&tags=story&numericFilters={nf}&hitsPerPage=12",
        ):
            try:
                data = _http_get_json(endpoint, timeout=8)
                for h in data.get("hits", []):
                    oid = h.get("objectID")
                    if not oid or oid in seen:
                        continue
                    seen.add(oid)
                    points = int(h.get("points") or 0)
                    comments = int(h.get("num_comments") or 0)
                    title = (h.get("title") or "").strip()
                    if not title:
                        continue
                    url = (h.get("url") or f"https://news.ycombinator.com/item?id={oid}").strip()
                    ymd = _parse_date_ymd(h.get("created_at") or "")
                    results.append({
                        "channel": "Hacker News",
                        "title": title,
                        "author": h.get("author") or "HN User",
                        "handle": urllib.parse.urlsplit(url).netloc.replace("www.", "") or "news.ycombinator.com",
                        "publisherDomain": urllib.parse.urlsplit(url).netloc.lower().replace("www.", ""),
                        "bio": "Hacker News 社区热议",
                        "url": url,
                        "hn_url": f"https://news.ycombinator.com/item?id={oid}",
                        "date": ymd,
                        "dateConfidence": "exact" if ymd else "unknown",
                        "points": points,
                        "comments": comments,
                        "metric": f"HN {points} 票 · {comments} 评",
                        "snippet": _strip_html(h.get("story_text") or "")[:480],
                        "signal": points + comments * 0.8,
                    })
            except Exception as e:
                log(f"[Hacker News] 查询 '{q}' 跳过: {e}")
    log(f"[Hacker News] 获取 {len(results)} 条候选")
    return results


def fetch_github(
    queries: List[str],
    window_days: int,
    log: Callable[[str], None],
    match_tokens: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    seen = set()
    headers: Dict[str, str] = {"Accept": "application/vnd.github+json"}
    gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"

    gh_window = max(int(window_days or 10), 7)
    cutoff_ymd = (datetime.now() - timedelta(days=gh_window)).strftime("%Y-%m-%d")
    new_cutoff_ymd = (datetime.now() - timedelta(days=max(14, gh_window))).strftime("%Y-%m-%d")
    min_stars = max(10, config.MIN_GITHUB_STARS_NEW_T2)
    gh_queries = _make_concise_queries(queries, max_words=2, limit=3)
    rel_tokens = [t.lower() for t in (match_tokens or []) if len(t) >= 2 and t.lower() not in GENERIC_NOISE_TOKENS]
    sub_words = {
        part for t in rel_tokens if " " in t for part in t.split()
        if len(part) >= 4 and part not in GENERIC_NOISE_TOKENS and part not in TITLE_STOPWORDS
    }
    for qi, q in enumerate(gh_queries):
        # On short windows (<= 3d), prioritize genuinely newly-created breakout repos on the first query
        if int(window_days or 10) <= 3 and qi == 0:
            full_q = f"{q} stars:>={min_stars} created:>={new_cutoff_ymd}"
        else:
            full_q = f"{q} stars:>={min_stars} pushed:>={cutoff_ymd}"
        url = (
            "https://api.github.com/search/repositories"
            f"?q={urllib.parse.quote(full_q)}&sort=stars&order=desc&per_page=15"
        )
        try:
            data = _http_get_json(url, timeout=9, extra_headers=headers)
            for r in data.get("items", []):
                full = r.get("full_name") or ""
                if not full or full in seen:
                    continue
                seen.add(full)
                stars = int(r.get("stargazers_count") or 0)
                forks = int(r.get("forks_count") or 0)
                owner = (r.get("owner") or {}).get("login") or "GitHub"
                desc = (r.get("description") or "").strip()
                topics_str = " ".join(r.get("topics") or [])
                if rel_tokens:
                    blob = f"{full} {desc} {topics_str}".lower()
                    if not any(_token_hit(tok, blob) for tok in rel_tokens) and not any(_token_hit(sw, blob) for sw in sub_words):
                        continue
                lang = r.get("language") or "开源项目"
                pushed_ymd = _parse_date_ymd(r.get("pushed_at") or r.get("updated_at") or "")
                created_ymd = _parse_date_ymd(r.get("created_at") or "")
                results.append({
                    "channel": "GitHub",
                    "title": f"{full}: {desc[:64]}" if desc else full,
                    "author": owner,
                    "handle": f"github.com/{owner}",
                    "publisherDomain": "github.com",
                    "bio": f"GitHub · {lang}"[:20],
                    "url": r.get("html_url") or "",
                    "date": pushed_ymd or created_ymd,
                    "createdAt": created_ymd,
                    "dateConfidence": "exact" if (pushed_ymd or created_ymd) else "unknown",
                    "stars": stars,
                    "forks": forks,
                    "metric": f"{stars:,} Stars · {forks:,} Forks" if forks else f"{stars:,} Stars",
                    "snippet": desc[:480],
                    "signal": stars * 0.6 + forks * 1.2,
                })
        except Exception as e:
            log(f"[GitHub] 查询 '{q}' 跳过: {e}")
    log(f"[GitHub] 获取 {len(results)} 条候选")
    return results


def fetch_rss(
    match_tokens: List[str],
    custom_feeds: Optional[List[Dict[str, str]]],
    log: Callable[[str], None],
    window_days: int = 10,
    source_tags: Optional[List[str]] = None,
    prefer_zh: bool = False,
    is_broad_hotspot: bool = False,
) -> List[Dict[str, Any]]:
    feeds = config.load_rss_sources(source_tags=source_tags, prefer_zh=prefer_zh, max_feeds=16)
    for cf in custom_feeds or []:
        if isinstance(cf, dict) and cf.get("url"):
            feeds.append({"name": cf.get("name") or "Custom RSS", "url": cf["url"], "tier": "T2"})
        elif isinstance(cf, str) and cf.startswith("http"):
            feeds.append({"name": urllib.parse.urlsplit(cf).netloc, "url": cf, "tier": "T2"})

    strict_tokens = [t.lower() for t in match_tokens if len(t) >= 2 and t.lower() not in GENERIC_NOISE_TOKENS]
    if not strict_tokens:
        strict_tokens = [t.lower() for t in match_tokens if len(t) >= 2]
    # Also extract meaningful sub-words from multi-word English phrases (e.g. "everyday workflow" -> "workflow")
    sub_words = set()
    for t in strict_tokens:
        if " " in t:
            for part in t.split():
                if len(part) >= 4 and part not in GENERIC_NOISE_TOKENS and part not in TITLE_STOPWORDS:
                    sub_words.add(part)

    def _fetch_one_feed(feed: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]], Optional[str]]:
        name = feed["name"]
        furl = feed["url"]
        tier_raw = str(feed.get("tier") or "T2")
        feed_tier = (
            "official"
            if tier_raw in ("T1", "official")
            else ("builder" if tier_raw in ("T1_5", "builder", "newsletter") else "community")
        )
        rows: List[Dict[str, Any]] = []
        try:
            xml_txt = _http_get_text(furl, timeout=5)
            root = ET.fromstring(xml_txt)
            items = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
            for el in items[:30]:
                title = (
                    el.findtext("title")
                    or el.findtext("{http://www.w3.org/2005/Atom}title")
                    or ""
                ).strip()
                link = (el.findtext("link") or "").strip()
                if not link:
                    l_el = el.find("{http://www.w3.org/2005/Atom}link")
                    if l_el is not None:
                        link = l_el.attrib.get("href", "")
                pub = (
                    el.findtext("pubDate")
                    or el.findtext("{http://www.w3.org/2005/Atom}published")
                    or el.findtext("{http://www.w3.org/2005/Atom}updated")
                    or ""
                ).strip()
                ymd = _parse_date_ymd(pub)
                if not _is_within_window(ymd, window_days, allow_unknown=False):
                    continue
                content_el = el.find("{http://purl.org/rss/1.0/modules/content/}encoded")
                full_raw = content_el.text if content_el is not None and content_el.text else ""
                desc_raw = (
                    el.findtext("description")
                    or el.findtext("{http://www.w3.org/2005/Atom}summary")
                    or el.findtext("{http://www.w3.org/2005/Atom}content")
                    or ""
                )
                desc = _strip_html(desc_raw)
                full_text = _strip_html(full_raw) if len(full_raw) > len(desc_raw) else desc
                blob = f"{title} {desc[:500]}".lower()
                # On broad AI hotspot runs, dedicated AI/tech feeds should not be hard-dropped by narrow tokens
                feed_tags = set(feed.get("tags") or [])
                skip_kw_gate = is_broad_hotspot and (
                    feed_tier in ("official", "builder") or bool(feed_tags & {"models", "agents", "research", "open-source"})
                )
                if not skip_kw_gate:
                    phrase_hit = any(_token_hit(tok, blob) for tok in strict_tokens)
                    sub_hits = sum(1 for sw in sub_words if _token_hit(sw, blob)) if (not phrase_hit and sub_words) else 0
                    if strict_tokens and not phrase_hit and sub_hits < 2:
                        continue
                dom = urllib.parse.urlsplit(link or furl).netloc.lower().replace("www.", "")
                rows.append({
                    "channel": "RSS",
                    "title": title,
                    "author": name,
                    "handle": dom,
                    "publisherDomain": dom,
                    "bio": f"RSS · {name}"[:20],
                    "url": link,
                    "date": ymd,
                    "dateConfidence": "exact" if ymd else "unknown",
                    "metric": f"{name} RSS",
                    "snippet": desc[:480],
                    "fullText": full_text[:2200] if len(full_text) >= 240 else "",
                    "signal": 180 if feed_tier == "official" else (140 if feed_tier == "builder" else 90),
                    "feed_tier": feed_tier,
                })
            return name, rows, None
        except Exception as e:
            return name, [], str(e)[:70]

    results: List[Dict[str, Any]] = []
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=6)
    futs = [pool.submit(_fetch_one_feed, f) for f in feeds]
    done, not_done = concurrent.futures.wait(futs, timeout=15.0)
    for fut in not_done:
        fut.cancel()
    for fut in done:
        try:
            name, rows, err = fut.result()
            if rows:
                results.extend(rows)
                log(f"[RSS] {name}: 命中 {len(rows)} 条")
            elif err:
                log(f"[RSS] {name} 跳过: {err}")
        except Exception:
            pass
    pool.shutdown(wait=False, cancel_futures=True)
    if not_done:
        log(f"[RSS] {len(not_done)} 个慢响应源超过 15s 已自动跳过")
    log(f"[RSS] 从 {len(feeds)} 个精选信源合计命中 {len(results)} 条（近 {window_days} 天）")
    return results


def fetch_google_news_rss(queries: List[str], window_days: int, log: Callable[[str], None]) -> List[Dict[str, Any]]:
    """Google News RSS works reliably for both Chinese and English topics without API keys."""
    results: List[Dict[str, Any]] = []
    seen = set()
    when = f"when:{max(1, min(window_days, 30))}d"

    for q in queries[:4]:
        is_zh = _has_cjk(q)
        lang_params = (
            "hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
            if is_zh
            else "hl=en-US&gl=US&ceid=US:en"
        )
        full_q = f"{q} {when}"
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote(full_q)}&{lang_params}"
        try:
            xml_txt = _http_get_text(url, timeout=9)
            root = ET.fromstring(xml_txt)
            items = root.findall(".//item")
            for el in items[:12]:
                raw_title = (el.findtext("title") or "").strip()
                link = (el.findtext("link") or "").strip()
                pub = (el.findtext("pubDate") or "").strip()
                source_el = el.find("source")
                source_name = (source_el.text or "").strip() if source_el is not None and source_el.text else "Web News"
                source_url = source_el.attrib.get("url", "") if source_el is not None else ""
                handle_dom = urllib.parse.urlsplit(source_url or link).netloc.lower().replace("www.", "") or "news.google.com"
                if _domain_matches(handle_dom, config.BLOCKED_DOMAINS):
                    continue
                # Strip trailing " - Source Name" from Google News titles
                title = re.sub(r"\s+-\s+[^-]+$", "", raw_title).strip() or raw_title
                desc = _strip_html(el.findtext("description") or "")
                key = title.lower()
                if not link or key in seen:
                    continue
                seen.add(key)
                ymd = _parse_date_ymd(pub)
                results.append({
                    "channel": "Web",
                    "title": title,
                    "author": source_name,
                    "handle": handle_dom,
                    "publisherDomain": handle_dom,
                    "bio": f"媒体 · {source_name}"[:20],
                    "url": link,
                    "date": ymd,
                    "dateConfidence": "exact" if ymd else "unknown",
                    "metric": f"{source_name} 报道",
                    "snippet": desc[:480],
                    "signal": 30,
                })
        except Exception as e:
            log(f"[Google News] 查询 '{q}' 跳过: {e}")
    log(f"[Web / News] 获取 {len(results)} 条候选")
    return results


def fetch_reddit(queries: List[str], window_days: int, log: Callable[[str], None]) -> List[Dict[str, Any]]:
    global _REDDIT_COOLDOWN_UNTIL
    now_ts = time.time()
    if now_ts < _REDDIT_COOLDOWN_UNTIL:
        log("[Reddit] 近期返回 403 限流，冷却期跳过")
        return []

    results: List[Dict[str, Any]] = []
    seen = set()
    t_param = "day" if window_days <= 2 else ("week" if window_days <= 10 else "month")

    for q in queries[:2]:
        url = (
            f"https://www.reddit.com/search.json?q={urllib.parse.quote(q)}"
            f"&sort=top&t={t_param}&limit=10"
        )
        try:
            data = _http_get_json(url, timeout=8, extra_headers={"User-Agent": "AIHotCollectBot/1.0"})
            children = (data.get("data") or {}).get("children") or []
            for ch in children:
                d = ch.get("data") or {}
                pid = d.get("id")
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                ups = int(d.get("ups") or 0)
                num_c = int(d.get("num_comments") or 0)
                sub = d.get("subreddit_name_prefixed") or "r/reddit"
                permalink = d.get("permalink") or ""
                link = d.get("url") or (f"https://www.reddit.com{permalink}" if permalink else "")
                if not link:
                    continue
                created_utc = d.get("created_utc")
                ymd = (
                    datetime.fromtimestamp(created_utc, tz=timezone.utc).strftime("%Y-%m-%d")
                    if created_utc
                    else ""
                )
                results.append({
                    "channel": "Reddit",
                    "title": (d.get("title") or "").strip(),
                    "author": d.get("author") or sub,
                    "handle": sub,
                    "publisherDomain": urllib.parse.urlsplit(link).netloc.lower().replace("www.", ""),
                    "bio": f"Reddit {sub}"[:20],
                    "url": link,
                    "date": ymd,
                    "dateConfidence": "exact" if ymd else "unknown",
                    "metric": f"{sub} · {ups} 赞 · {num_c} 评",
                    "snippet": _strip_html(d.get("selftext") or "")[:480],
                    "signal": ups * 0.5 + num_c * 0.9,
                })
        except Exception as e:
            err_s = str(e)
            log(f"[Reddit] 查询 '{q}' 跳过: {err_s}")
            if "403" in err_s or "429" in err_s:
                _REDDIT_COOLDOWN_UNTIL = time.time() + 1800
                break
    log(f"[Reddit] 获取 {len(results)} 条候选")
    return results


TIER_RANK = {"T1": 3, "T1_5": 2, "T2": 1}

CONTENT_TYPE_TO_SECTION_TAG = {
    "model_release": ("sec2", "模型发布"),
    "product_launch": ("sec2", "产品发布"),
    "tool_or_prompt": ("sec1", "实战玩法"),
    "research_paper": ("sec2", "论文研究"),
    "industry_event": ("sec2", "行业动态"),
    "opinion_analysis": ("sec2", "深度观点"),
    "tutorial_explainer": ("sec1", "实战教程"),
}

TITLE_STOPWORDS = {
    "the", "a", "an", "and", "or", "for", "of", "to", "in", "on", "with", "by", "from",
    "at", "as", "is", "are", "was", "be", "this", "that", "it", "its", "new", "how", "why",
    "show", "hn", "ask", "ai", "2025", "2026", "release", "released", "introducing", "update",
}


def _load_prompt(name: str, **variables: str) -> str:
    """Load an externalized Markdown prompt from backend/prompts/<name>.md and substitute {{vars}}."""
    path = config.PROMPTS_DIR / f"{name}.md"
    template = path.read_text(encoding="utf-8")
    for k, v in variables.items():
        template = template.replace("{{" + k + "}}", str(v))
    return template


def _domain_matches(host: str, candidates: Tuple[str, ...]) -> bool:
    h = (host or "").lower().lstrip("www.")
    if not h:
        return False
    return any(h == d or h.endswith("." + d) for d in candidates)


def _infer_source_tier(item: Dict[str, Any]) -> str:
    """Infer T1 (official first-party), T1_5 (key builder/newsletter), or T2 (media/community)."""
    feed_tier = (item.get("feed_tier") or "").lower()
    if feed_tier == "official":
        return "T1"

    url = (item.get("resolvedUrl") or item.get("url") or "").strip()
    parsed = urllib.parse.urlsplit(url)
    url_host = (parsed.netloc or "").lower().removeprefix("www.")
    pub_host = (item.get("publisherDomain") or "").lower().removeprefix("www.")
    handle_host = (item.get("handle") or "").lower().removeprefix("www.")
    hosts = [h for h in (pub_host, url_host, handle_host) if h and "." in h and "news.google.com" not in h]

    for h in hosts:
        if _domain_matches(h, config.T1_OFFICIAL_DOMAINS):
            return "T1"

    if url_host == "github.com":
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        if parts and parts[0].lower() in config.T1_OFFICIAL_GITHUB_ORGS:
            return "T1"

    if url_host in ("x.com", "twitter.com", "mobile.x.com", "mobile.twitter.com"):
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        if parts:
            hlow = parts[0].lower().lstrip("@")
            if hlow in tavily_collector.X_T1_HANDLES:
                return "T1"
            if hlow in tavily_collector.X_T1_5_HANDLES:
                return "T1_5"

    if feed_tier in ("builder", "newsletter") or any(_domain_matches(h, config.T1_5_BUILDER_DOMAINS) for h in hosts):
        return "T1_5"

    return "T2"


_LOCALE_SEGMENT_RE = re.compile(r"^/([a-z]{2}(?:-[A-Za-z]{2,4})?)(/.*)$")
_KNOWN_LOCALE_CODES = {
    "zh", "zh-cn", "zh-hans", "zh-sg", "zh-hant", "zh-tw", "zh-hk",
    "en", "en-us", "en-gb", "en-au", "en-ca",
    "ja", "ja-jp", "ko", "ko-kr", "fr", "fr-fr", "fr-ca", "de", "de-de",
    "es", "es-es", "es-mx", "es-419", "pt", "pt-br", "pt-pt",
    "pl", "pl-pl", "jv", "jv-id", "id", "id-id", "ar", "ar-sa", "tr", "tr-tr",
    "hi", "hi-in", "vi", "vi-vn", "th", "th-th", "it", "it-it", "nl", "nl-nl",
    "ru", "ru-ru", "sv", "sv-se", "da", "da-dk", "fi", "fi-fi", "nb", "nb-no",
    "cs", "cs-cz", "uk", "uk-ua", "he", "he-il", "ms", "ms-my", "ro", "ro-ro",
    "hu", "hu-hu", "el", "el-gr", "bg", "bg-bg", "sk", "sk-sk", "sl", "sl-si",
    "hr", "hr-hr", "sr", "sr-rs", "bn", "bn-bd", "ta", "ta-in", "te", "te-in",
}
_DATE_CONF_RANK = {"exact": 3, "inferred": 2, "unknown": 1, "": 0}


def _official_locale_dedupe_key(url: str) -> Tuple[str, int]:
    """For official T1 domains with locale path prefixes (e.g. /pl-PL/, /jv-ID/, /zh-Hant/),
    return (canonical_dedupe_key, lang_preference_rank) WITHOUT mutating storage.normalize_url().

    lang_preference_rank: 3=zh-Hans/zh-CN, 2=en/unprefixed, 1=zh-Hant, 0=other non-zh/en locales.
    """
    norm = storage.normalize_url(url)
    if not norm:
        return "", 2
    try:
        p = urllib.parse.urlsplit(norm)
    except Exception:
        return norm, 2
    host = (p.netloc or "").lower().removeprefix("www.")
    if not _domain_matches(host, config.T1_OFFICIAL_DOMAINS):
        return norm, 2
    m = _LOCALE_SEGMENT_RE.match(p.path or "")
    if not m:
        return norm, 2
    loc = m.group(1).lower()
    if loc not in _KNOWN_LOCALE_CODES:
        return norm, 2
    rest_path = m.group(2)
    canon = urllib.parse.urlunsplit((p.scheme, p.netloc, rest_path, p.query, ""))
    if loc in ("zh", "zh-cn", "zh-hans", "zh-sg"):
        return canon, 3
    if loc in ("en", "en-us", "en-gb", "en-au", "en-ca"):
        return canon, 2
    if loc in ("zh-hant", "zh-tw", "zh-hk"):
        return canon, 1
    return canon, 0


def _merge_best_date(target: Dict[str, Any], incoming: Dict[str, Any]) -> None:
    """Backfill unknown/missing date with higher-confidence date from same-URL/canonical sibling."""
    inc_date = (incoming.get("date") or "").strip()
    if not inc_date:
        return
    cur_date = (target.get("date") or "").strip()
    cur_rank = _DATE_CONF_RANK.get(target.get("dateConfidence") or "", 0) if cur_date else 0
    inc_rank = _DATE_CONF_RANK.get(incoming.get("dateConfidence") or ("exact" if inc_date else ""), 1)
    if (not cur_date) or (inc_rank > cur_rank):
        target["date"] = inc_date
        target["dateConfidence"] = incoming.get("dateConfidence") or "exact"
        if incoming.get("dateSource"):
            target["dateSource"] = incoming["dateSource"]


def _extract_github_repo_key(url: str) -> str:
    parsed = urllib.parse.urlsplit((url or "").strip())
    host = (parsed.netloc or "").lower()
    if host in ("github.com", "www.github.com"):
        parts = [p.lower() for p in parsed.path.strip("/").split("/") if p]
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"
    return ""


def _title_tokens(title: str) -> set:
    low = (title or "").lower()
    toks = set()
    for t in re.findall(r"[a-z0-9][a-z0-9._+-]{1,}", low):
        if t not in TITLE_STOPWORDS and len(t) >= 2:
            toks.add(t)
    # Add CJK character bigrams so paraphrased Chinese titles cluster accurately
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", low):
        if len(run) <= 4:
            toks.add(run)
        for i in range(len(run) - 1):
            toks.add(run[i : i + 2])
    return toks


def _item_host(item: Dict[str, Any]) -> str:
    pub = (item.get("publisherDomain") or "").lower().removeprefix("www.")
    if pub and "news.google.com" not in pub:
        return pub
    url = item.get("resolvedUrl") or item.get("url") or ""
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


def _merge_event_group(group: List[Dict[str, Any]], event_title: str = "") -> Dict[str, Any]:
    """Select one authoritative representative (Primary/Firsthand > T1 > T1_5 > T2 > score > evidence) and fold others."""
    if len(group) == 1:
        rep = dict(group[0])
        rep.setdefault("relatedSources", [])
        if event_title:
            rep["eventTitle"] = event_title
        return rep

    orig_rank = {"firsthand": 3, "analysis": 2, "repost": 1, "": 1}
    ev_rank = {"full": 3, "abstract": 2, "title_only": 1, "": 1}

    ordered = sorted(
        group,
        key=lambda x: (
            1 if x.get("_isPrimary") else 0,
            orig_rank.get(x.get("originality") or "", 1),
            TIER_RANK.get(x.get("sourceTier", "T2"), 1),
            ev_rank.get(x.get("evidenceLevel") or "", 1),
            int(x.get("score", 0)),
            float(x.get("signal", 0)),
            x.get("date", ""),
        ),
        reverse=True,
    )
    rep = dict(ordered[0])
    rep_channels = list(rep.get("channels", []))
    related: List[Dict[str, Any]] = list(rep.get("relatedSources") or [])
    seen_rel_urls = {storage.normalize_url(rep.get("url", ""))}
    for r in related:
        seen_rel_urls.add(storage.normalize_url(r.get("url", "")))

    independent_domains = {_item_host(rep)}
    extra_signal = 0.0

    for other in ordered[1:]:
        for ch in other.get("channels", []):
            if ch not in rep_channels:
                rep_channels.append(ch)
        other_url = (other.get("resolvedUrl") or other.get("url") or "").strip()
        norm_other = storage.normalize_url(other_url)
        dom = _item_host(other)
        if dom and dom not in independent_domains:
            independent_domains.add(dom)
            extra_signal += float(other.get("signal", 0)) * 0.4 + 60.0

        if norm_other and norm_other not in seen_rel_urls:
            seen_rel_urls.add(norm_other)
            related.append({
                "title": other.get("title") or "",
                "url": other_url,
                "channel": (other.get("channels") or [other.get("channel") or "Web"])[0],
                "author": other.get("author") or "未知来源",
                "sourceTier": other.get("sourceTier") or "T2",
                "metric": other.get("metric") or "",
                "date": other.get("date") or "",
            })
        # Backfill missing date only if same canonical URL/official article (don't overwrite tutorials with launch dates)
        rep_key, _ = _official_locale_dedupe_key(rep.get("resolvedUrl") or rep.get("url") or "")
        oth_key, _ = _official_locale_dedupe_key(other_url)
        if rep_key and rep_key == oth_key:
            _merge_best_date(rep, other)
        for sub_rel in other.get("relatedSources") or []:
            sub_norm = storage.normalize_url(sub_rel.get("url", ""))
            if sub_norm and sub_norm not in seen_rel_urls:
                seen_rel_urls.add(sub_norm)
                related.append(sub_rel)

    rep["channels"] = rep_channels
    rep["relatedSources"] = related[:8]
    rep["signal"] = float(rep.get("signal", 0)) + extra_signal
    indep_bonus = min(6, max(0, len(independent_domains) - 1) * 2)
    rep["score"] = int(max(40, min(99, int(rep.get("score", 70)) + indep_bonus)))
    if event_title:
        rep["eventTitle"] = event_title
    return rep


def _rule_event_cluster(items: List[Dict[str, Any]], log: Callable[[str], None]) -> List[Dict[str, Any]]:
    """Fast rule-based event dedup (same GitHub repo or high title-token Jaccard overlap)."""
    groups: List[List[Dict[str, Any]]] = []
    group_tokens: List[set] = []
    group_repos: List[str] = []

    for it in items:
        repo = _extract_github_repo_key(it.get("url", ""))
        toks = _title_tokens(it.get("title", ""))
        matched_idx = -1

        for gi, g in enumerate(groups):
            if repo and group_repos[gi] and repo == group_repos[gi]:
                matched_idx = gi
                break
            gt = group_tokens[gi]
            if len(toks) >= 3 and len(gt) >= 3:
                inter = len(toks & gt)
                union = len(toks | gt)
                if union > 0 and (inter / union) >= 0.62:
                    matched_idx = gi
                    break

        if matched_idx >= 0:
            groups[matched_idx].append(it)
            group_tokens[matched_idx] |= toks
            if repo and not group_repos[matched_idx]:
                group_repos[matched_idx] = repo
        else:
            groups.append([it])
            group_tokens.append(set(toks))
            group_repos.append(repo)

    merged = [_merge_event_group(g) for g in groups]
    folded = len(items) - len(merged)
    if folded > 0:
        log(f"[事件归组] 规则预合并 {folded} 条同事件重复候选（剩余 {len(merged)} 个独立事件）")
    merged.sort(key=lambda x: (x["score"], TIER_RANK.get(x.get("sourceTier", "T2"), 1), x["signal"], x["date"]), reverse=True)
    return merged


def _dedupe_and_score(
    raw_items: List[Dict[str, Any]],
    match_tokens: List[str],
    topic: str,
    window_days: int = 10,
    log: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, Any]]:
    logger = log or (lambda m: None)
    by_url: Dict[str, Dict[str, Any]] = {}
    today = datetime.now()
    expired_dropped = 0
    spam_dropped = 0
    low_traction_dropped = 0
    low_tavily_dropped = 0

    def _passes_t2_traction(it: Dict[str, Any], tier: str) -> str:
        """Enforce minimum community validation on T2 GitHub/HN/X items (T1/T1.5 exempt).
        Returns '' if passed, or a reason tag ('traction' | 'tavily') if dropped.
        """
        if tier in ("T1", "T1_5"):
            return ""
        ch = it.get("channel") or ""
        if ch == "GitHub":
            stars = int(it.get("stars") or 0)
            created_ymd = (it.get("createdAt") or "").strip()
            is_brand_new = bool(created_ymd and _is_within_window(created_ymd, 14, allow_unknown=False))
            min_s = config.MIN_GITHUB_STARS_NEW_T2 if is_brand_new else config.MIN_GITHUB_STARS_T2
            return "" if stars >= min_s else "traction"
        if ch == "Hacker News":
            pts = int(it.get("points") or 0)
            cmts = int(it.get("comments") or 0)
            return "" if (pts >= config.MIN_HN_POINTS_T2 or cmts >= config.MIN_HN_COMMENTS_T2) else "traction"
        if ch == "X":
            if it.get("viaTavily"):
                if it.get("isXArticle"):
                    return ""
                return "" if float(it.get("tavilyScore") or 0.0) >= 0.30 else "tavily"
            likes = int(it.get("likes") or 0)
            rts = int(it.get("retweets") or 0)
            if it.get("isXArticle"):
                return ""
            if likes == 0 and rts == 0 and it.get("signal", 0) >= config.MIN_X_LIKES_T2:
                return ""
            return "" if (likes >= config.MIN_X_LIKES_T2 or rts >= config.MIN_X_RETWEETS_T2) else "traction"
        return ""

    specific_tokens = [t.lower() for t in match_tokens if len(t) >= 2 and t.lower() not in GENERIC_NOISE_TOKENS]
    if not specific_tokens:
        specific_tokens = [t.lower() for t in match_tokens if len(t) >= 2]

    for it in raw_items:
        title = (it.get("title") or "").strip()
        url = (it.get("url") or "").strip()
        if not title or not url:
            continue
        blob_low = f"{title} {it.get('snippet', '')}".lower()
        if any(spam in blob_low for spam in SPAM_HINTS):
            spam_dropped += 1
            continue
        url_host = urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")
        pub_host = (it.get("publisherDomain") or "").lower().removeprefix("www.")
        handle_host = (it.get("handle") or "").lower().removeprefix("www.")
        if any(config.is_blocked_domain(h) for h in (url_host, pub_host, handle_host)):
            spam_dropped += 1
            continue

        # Backfill X Snowflake date for any X/Twitter link (including HN-submitted tweets) before window check
        ymd = (it.get("date") or "").strip()
        if not ymd and ("x.com/" in url.lower() or "twitter.com/" in url.lower()):
            sf_ymd, sf_conf, sf_src = tavily_collector.extract_x_date_from_url(url)
            if sf_ymd:
                it = dict(it)
                it["date"] = sf_ymd
                it["dateConfidence"] = sf_conf
                it["dateSource"] = sf_src
                ymd = sf_ymd

        # Strict unified time window enforcement across all channels
        ch_win = max(int(window_days or 10), 7) if it.get("channel") == "GitHub" else window_days
        if ymd and not _is_within_window(ymd, ch_win, allow_unknown=False):
            expired_dropped += 1
            continue

        norm = storage.normalize_url(url)
        dedupe_key, lang_rank = _official_locale_dedupe_key(url)
        dedupe_key = dedupe_key or norm
        tier = _infer_source_tier(it)

        drop_reason = _passes_t2_traction(it, tier)
        if drop_reason == "tavily":
            low_tavily_dropped += 1
            continue
        if drop_reason:
            low_traction_dropped += 1
            continue

        if dedupe_key in by_url:
            existing = by_url[dedupe_key]
            _merge_best_date(existing, it)
            if TIER_RANK.get(tier, 1) > TIER_RANK.get(existing.get("sourceTier", "T2"), 1):
                existing["sourceTier"] = tier
            # Preserve AIHOT attribution metadata whenever either copy came via AIHOT
            for meta_k in ("aihotId", "aihotUrl", "aihotScore", "aihotSelected", "storyPublicId", "attribution"):
                if it.get(meta_k) and not existing.get(meta_k):
                    existing[meta_k] = it[meta_k]
            # Prefer zh/en official canonical version over non-zh/en mirror (e.g. /jv-ID/, /pl-PL/)
            if lang_rank > int(existing.get("_langRank", 2)):
                existing["url"] = url
                existing["title"] = title
                existing["author"] = it.get("author") or existing.get("author")
                existing["snippet"] = it.get("snippet") or existing.get("snippet") or ""
                existing["fullText"] = it.get("fullText") or existing.get("fullText") or ""
                existing["_langRank"] = lang_rank
            else:
                if len(it.get("snippet") or "") > len(existing.get("snippet") or "") and lang_rank >= int(existing.get("_langRank", 2)):
                    existing["snippet"] = it["snippet"]
                if len(it.get("fullText") or "") > len(existing.get("fullText") or "") and lang_rank >= int(existing.get("_langRank", 2)):
                    existing["fullText"] = it["fullText"]
            # Avoid double-counting same URL across AIHOT discovery + native publisher as two independent publishers
            is_aihot_dup = (it.get("provider") == "aihot") or (existing.get("provider") == "aihot")
            if it["channel"] not in existing["channels"]:
                existing["channels"].append(it["channel"])
                if is_aihot_dup:
                    existing["signal"] = max(existing["signal"], float(it.get("signal", 0))) + 25.0
                else:
                    existing["signal"] += float(it.get("signal", 0)) * 0.5 + 80
                if it.get("metric") and it["metric"] not in existing["metric"]:
                    existing["metric"] = f"{existing['metric']} · {it['metric']}"
            continue

        item = dict(it)
        item["channels"] = [it["channel"]]
        item["signal"] = float(it.get("signal", 0))
        item["sourceTier"] = tier
        item["relatedSources"] = []
        item["_langRank"] = lang_rank
        item["evidenceLevel"] = content_fetcher.classify_evidence_level(item)
        by_url[dedupe_key] = item

    # Drop orphan non-zh/non-en official locale mirrors (e.g. standalone /jv-ID/ or /pl-PL/ with no zh/en sibling)
    for k in list(by_url.keys()):
        if int(by_url[k].get("_langRank", 2)) == 0:
            spam_dropped += 1
            del by_url[k]

    # Compute per-channel log-signal max so GitHub cumulative stars cannot overwhelm RSS/Web/X
    ch_max_log: Dict[str, float] = {}
    for item in by_url.values():
        ch = item["channels"][0]
        lv = math.log1p(max(0.0, item["signal"]))
        if lv > ch_max_log.get(ch, 0.0):
            ch_max_log[ch] = lv

    scored: List[Dict[str, Any]] = []
    for item in by_url.values():
        title_low = item["title"].lower()
        snippet_low = (item.get("snippet") or "").lower()
        ch = item["channels"][0]

        # 1. Relevance (40 pts max): boundary-aware specific token hits
        rel_hits = sum(2.5 for t in specific_tokens if _token_hit(t, title_low)) + sum(
            1.0 for t in specific_tokens if _token_hit(t, snippet_low)
        )
        rel_score = min(40.0, rel_hits * 8.0)

        # 2. Evidence availability (20 pts max)
        ev = item.get("evidenceLevel") or "title_only"
        ev_score = 20.0 if ev == "full" else (13.0 if ev == "abstract" else 5.0)

        # 3. Freshness (15 pts max, unknown dates get modest 6 pts)
        fresh_score = 6.0
        if item.get("date"):
            try:
                dt = datetime.strptime(item["date"], "%Y-%m-%d")
                days_ago = max(0, (today - dt).days)
                fresh_score = max(2.0, 15.0 * (1.0 - days_ago / max(1.0, float(window_days) + 2.0)))
            except Exception:
                pass

        # 4. Source tier & multi-channel confirmation (15 pts max)
        tier_pts = 11.0 if item["sourceTier"] == "T1" else (8.0 if item["sourceTier"] == "T1_5" else 4.0)
        multi_pts = min(4.0, (len(item["channels"]) - 1) * 3.0)
        src_score = min(15.0, tier_pts + multi_pts)

        # 5. Per-channel normalized heat (10 pts max)
        denom = ch_max_log.get(ch, 1.0) or 1.0
        heat_score = 10.0 * (math.log1p(max(0.0, item["signal"])) / denom)

        total = rel_score + ev_score + fresh_score + src_score + heat_score
        item["ruleRelHits"] = round(rel_hits, 1)
        item["score"] = int(max(35, min(96, round(total))))
        item["scoringMode"] = "rule"
        scored.append(item)

    if expired_dropped or spam_dropped or low_traction_dropped or low_tavily_dropped:
        logger(
            f"[清洗] 质量闸门过滤：剔除超期（>{window_days}天）{expired_dropped} 条、"
            f"低热度社区项（GitHub<{config.MIN_GITHUB_STARS_T2}★/HN<{config.MIN_HN_POINTS_T2}票）{low_traction_dropped} 条、"
            f"低相关度搜索项（Tavily X<0.30）{low_tavily_dropped} 条、"
            f"垃圾/屏蔽源 {spam_dropped} 条，剩余 {len(scored)} 条"
        )

    scored.sort(key=lambda x: (x["score"], x.get("ruleRelHits", 0), TIER_RANK.get(x.get("sourceTier", "T2"), 1), x.get("date") or ""), reverse=True)
    return scored


def _is_unfetchable_stub(item: Dict[str, Any]) -> bool:
    """Identify unfetchable title-only stubs (e.g. Google News JS redirect wrappers, empty tweets)
    so they are held in a separate lead pool instead of displacing rich candidates in Round-1 scoring."""
    ev = item.get("evidenceLevel") or content_fetcher.classify_evidence_level(item)
    if ev != "title_only":
        return False
    url_low = (item.get("resolvedUrl") or item.get("url") or "").lower()
    if "news.google.com/rss/articles" in url_low or "news.google.com/articles" in url_low:
        return True
    if ("x.com/" in url_low or "twitter.com/" in url_low) and len((item.get("snippet") or "").strip()) < 60:
        return True
    return False


def _stratification_bucket_key(item: Dict[str, Any]) -> str:
    """Cap aggregator hosts (GitHub, X) per author/owner rather than crushing all repos/tweets under one host."""
    url = (item.get("resolvedUrl") or item.get("url") or "").strip()
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.netloc or "").lower().removeprefix("www.")
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if host == "github.com" and parts:
        return f"github.com/{parts[0].lower()}"
    if host in ("x.com", "twitter.com", "mobile.x.com", "mobile.twitter.com") and parts:
        return f"x.com/@{parts[0].lower().lstrip('@')}"
    return _item_host(item) or item.get("author") or "unknown"


def _select_stratified_candidates(
    ranked: List[Dict[str, Any]],
    limit: int = 42,
    max_per_host: int = 3,
    max_per_channel_ratio: float = 0.34,
    min_per_channel: int = 5,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Select a genuinely diverse candidate pool across channels & authors/domains:
    Pass 0: guarantee top `min_per_channel` items per active channel so smaller high-signal channels
            (HN, RSS, Web) are never drowned out by high-volume channels (GitHub, X).
    Pass 1: fill remaining slots by global rank under per-author/domain & channel caps.
    Pass 2: backfill from overflow if still under `limit`.
    """
    if len(ranked) <= limit:
        return list(ranked), []

    picked: List[Dict[str, Any]] = []
    picked_ids = set()
    host_counts: Dict[str, int] = {}
    ch_counts: Dict[str, int] = {}
    ch_cap = max(min_per_channel, int(round(limit * max_per_channel_ratio)))

    # Pass 0: per-channel floor (round-robin by channel in ranked order so every active channel gets represented)
    by_ch: Dict[str, List[Dict[str, Any]]] = {}
    for it in ranked:
        ch = (it.get("channels") or ["Web"])[0]
        by_ch.setdefault(ch, []).append(it)
    active_chs = list(by_ch.keys())
    per_ch_floor = max(2, min(min_per_channel, limit // max(1, len(active_chs))))
    for ch in active_chs:
        taken = 0
        for it in by_ch[ch]:
            if taken >= per_ch_floor or len(picked) >= limit:
                break
            bucket = _stratification_bucket_key(it)
            if host_counts.get(bucket, 0) >= max_per_host:
                continue
            picked.append(it)
            picked_ids.add(id(it))
            host_counts[bucket] = host_counts.get(bucket, 0) + 1
            ch_counts[ch] = ch_counts.get(ch, 0) + 1
            taken += 1

    # Pass 1: global rank fill with per-author/domain & channel caps
    overflow: List[Dict[str, Any]] = []
    for it in ranked:
        if id(it) in picked_ids:
            continue
        bucket = _stratification_bucket_key(it)
        ch = (it.get("channels") or ["Web"])[0]
        if len(picked) >= limit or host_counts.get(bucket, 0) >= max_per_host or ch_counts.get(ch, 0) >= ch_cap:
            overflow.append(it)
            continue
        picked.append(it)
        picked_ids.add(id(it))
        host_counts[bucket] = host_counts.get(bucket, 0) + 1
        ch_counts[ch] = ch_counts.get(ch, 0) + 1

    # Pass 2: backfill from overflow if still under limit
    remaining: List[Dict[str, Any]] = []
    if len(picked) < limit:
        for it in overflow:
            if len(picked) < limit:
                picked.append(it)
                picked_ids.add(id(it))
            else:
                remaining.append(it)
    else:
        remaining = [x for x in ranked if id(x) not in picked_ids]

    return picked, remaining


def _classify_item(item: Dict[str, Any]) -> Tuple[str, str]:
    """Return (section_key, tag) for an item."""
    ctype = (item.get("contentType") or "").strip()
    if ctype in CONTENT_TYPE_TO_SECTION_TAG:
        return CONTENT_TYPE_TO_SECTION_TAG[ctype]
    blob = f"{item.get('title', '')} {item.get('snippet', '')} {item.get('url', '')}".lower()
    if "GitHub" in item.get("channels", []):
        if "awesome" in blob or "prompt" in blob:
            return "sec1", "精选资源"
        return "sec1", "开源项目"
    if any(h in blob for h in PLAYBOOK_HINTS):
        return "sec1", "实战玩法"
    if "X" in item.get("channels", []):
        return "sec2", "X 热议"
    if "RSS" in item.get("channels", []):
        return "sec2", "深度文章"
    if "Hacker News" in item.get("channels", []):
        return "sec2", "社区热议"
    if "Reddit" in item.get("channels", []):
        return "sec2", "一线实测"
    return "sec2", "前沿动态"


def _build_default_copy(item: Dict[str, Any], topic: str) -> Tuple[str, str]:
    """Generate clean, honest brief & summary when AI curation is skipped or unavailable."""
    body = (item.get("fullText") or item.get("snippet") or "").strip()
    channels_str = " / ".join(item.get("channels", []))
    metric = item.get("metric") or channels_str
    rel_count = len(item.get("relatedSources") or [])
    rel_note = f" · 合并 {rel_count} 条关联讨论" if rel_count else ""
    date_note = f" · {item['date']}" if item.get("date") else ""

    if body and len(body) > 24:
        first_chunk = re.sub(r"\s+", " ", body)[:120]
        brief = first_chunk + ("…" if len(body) > 120 else "")
        excerpt = body[:420] + ("…" if len(body) > 420 else "")
        summary = (
            f"来源：**{item.get('author', '未知')}**（{channels_str} · {metric}{date_note}{rel_note}）。\n\n"
            f"{excerpt}"
        )
    else:
        brief = f"{item.get('author', '未知')}（{channels_str} · {metric}{rel_note}），当前仅获取到标题线索。"
        summary = (
            f"当前仅获取到标题线索（来源：**{item.get('author', '未知')}** · {channels_str} · {metric}{date_note}{rel_note}）。\n\n"
            f"原标题：《{item.get('title', '')}》，请点击上方原文链接查看完整细节。"
        )
    return brief, summary


def _pick_cli_engine(engine: str) -> Tuple[str, str]:
    tools = config.detect_cli_tools()
    chosen = engine if tools.get(engine, {}).get("available") else (
        "agy" if tools["agy"]["available"] else ("codex" if tools["codex"]["available"] else "")
    )
    if not chosen:
        return "", ""
    return chosen, tools[chosen]["path"]


def _run_llm_json_array(
    prompt: str,
    engine: str,
    log_prefix: str,
    task_desc: str,
    log: Callable[[str], None],
    silent: bool = False,
) -> Optional[List[Dict[str, Any]]]:
    """Run local agy/codex CLI (bounded by global semaphore) with prompt and parse returned JSON array."""
    chosen, bin_path = _pick_cli_engine(engine)
    if not chosen:
        if not silent:
            log(f"[{log_prefix}] 未检测到本地 agy/codex CLI，跳过")
        return None

    if chosen == "agy":
        cmd = [bin_path, "--output-format", "text", f"--print={prompt}"]
    else:
        cmd = [bin_path, "exec", "-C", str(config.WORKSPACE_ROOT), "--skip-git-repo-check", "-s", "read-only", prompt]

    if not silent:
        log(f"[{log_prefix}] 正在调用 {chosen} CLI {task_desc}...")
    try:
        with _CLI_SEMAPHORE:
            proc = subprocess.run(
                cmd,
                cwd=str(config.WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                timeout=config.AI_CURATION_TIMEOUT_SEC,
            )
        out = (proc.stdout or "").strip()
        m = re.search(r"\[[\s\S]*\]", out)
        if not m:
            if not silent:
                rc_note = f"（exit={proc.returncode}）" if proc.returncode != 0 else ""
                log(f"[{log_prefix}] 输出未解析到 JSON 数组{rc_note}，回退规则模式")
            return None
        parsed = json.loads(m.group(0))
        if not isinstance(parsed, list):
            if not silent:
                log(f"[{log_prefix}] 解析结果非数组，回退规则模式")
            return None
        return [row for row in parsed if isinstance(row, dict)]
    except Exception as e:
        if not silent:
            log(f"[{log_prefix}] 执行跳过（回退规则模式）: {e}")
        return None


CONTENT_TYPE_WEIGHTS = {
    "model_release": (3, 2, 2, 2, 1),
    "product_launch": (2, 2, 1, 2, 3),
    "tool_or_prompt": (1, 2, 1, 2, 4),
    "research_paper": (5, 3, 1, 0, 1),
    "industry_event": (3, 1, 2, 4, 0),
    "opinion_analysis": (1, 3, 1, 4, 1),
    "tutorial_explainer": (1, 1, 1, 3, 4),
}


def _compute_axes_score(content_type: str, axes: Any) -> Optional[int]:
    if not isinstance(axes, list) or len(axes) != 5:
        return None
    try:
        vals = [max(0, min(10, int(round(float(v))))) for v in axes]
    except Exception:
        return None
    w = CONTENT_TYPE_WEIGHTS.get(content_type, (2, 2, 2, 2, 2))
    return int(max(0, min(100, sum(a * b for a, b in zip(vals, w)))))


def _ai_blind_score(
    items: List[Dict[str, Any]],
    topic: str,
    audience: str,
    research_plan: Dict[str, Any],
    engine: str,
    log: Callable[[str], None],
    round_label: str = "首轮",
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
    """Blind 5-axis scoring with independent relevance & audienceFit hard gates (Python computes exact total)."""
    # Intentionally strip author, handle, channels, sourceTier, and metrics for true blind evaluation
    blind_payload = [
        {
            "idx": i,
            "title": it["title"],
            "date": it.get("date") or "unknown",
            "evidenceLevel": it.get("evidenceLevel") or content_fetcher.classify_evidence_level(it),
            "evidence": (it.get("fullText") or it.get("snippet") or "")[:900],
        }
        for i, it in enumerate(items)
    ]
    plan_compact = {
        "intent": research_plan.get("intent") or topic,
        "facets": research_plan.get("facets") or [],
        "mustHave": research_plan.get("mustHave") or [],
        "avoid": research_plan.get("avoid") or [],
    }
    try:
        prompt = _load_prompt(
            "score",
            topic=topic,
            audience=audience,
            research_plan_json=json.dumps(plan_compact, ensure_ascii=False),
            items_json=json.dumps(blind_payload, ensure_ascii=False),
        )
    except Exception as e:
        log(f"[AI 盲评] 读取 prompts/score.md 失败（回退规则评分）: {e}")
        return items, [], False

    rows = _run_llm_json_array(
        prompt, engine, "AI 盲评", f"执行{round_label}相关性与五轴盲评（共 {len(items)} 条）", log
    )
    if not rows:
        return items, [], False

    score_map: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        try:
            idx = int(r["idx"])
            ctype = str(r.get("contentType") or "").strip()
            axes_score = _compute_axes_score(ctype, r.get("axes"))
            if axes_score is None and "attentionScore" in r:
                axes_score = max(0, min(100, int(round(float(r["attentionScore"])))))
            if axes_score is None:
                continue
            rel = max(0, min(100, int(round(float(r.get("relevance", axes_score))))))
            afit = max(0, min(100, int(round(float(r.get("audienceFit", rel))))))
            orig = str(r.get("originality") or "").strip().lower()
            if orig not in ("firsthand", "analysis", "repost"):
                orig = "analysis"
            score_map[idx] = {
                "score": axes_score,
                "contentType": ctype,
                "relevance": rel,
                "audienceFit": afit,
                "originality": orig,
                "axes": r.get("axes") if isinstance(r.get("axes"), list) else [],
                "reason": str(r.get("reason") or "").strip()[:60],
            }
        except Exception:
            continue

    if not score_map:
        log("[AI 盲评] 未解析到有效评分，回退规则评分")
        return items, [], False

    passed: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    rel_cut = config.MIN_RELEVANCE_SCORE
    fit_cut = config.MIN_AUDIENCE_FIT
    off_topic_cnt = 0
    low_score_cnt = 0

    for i, it in enumerate(items):
        updated = dict(it)
        tier = updated.get("sourceTier", "T2")
        threshold = config.SOURCE_TIER_THRESHOLDS.get(tier, 72)
        if i in score_map:
            sm = score_map[i]
            updated["ruleScore"] = updated["score"]
            updated["score"] = sm["score"]
            updated["relevance"] = sm["relevance"]
            updated["audienceFit"] = sm["audienceFit"]
            updated["originality"] = sm["originality"]
            updated["axes"] = sm["axes"]
            updated["scoreReason"] = sm["reason"]
            if sm["contentType"]:
                updated["contentType"] = sm["contentType"]
            updated["scoringMode"] = "blind-5axis"
            updated["tierThreshold"] = threshold

            # Hard topic relevance & audienceFit gates (applies even to T1 sources!)
            if sm["relevance"] < rel_cut or sm["audienceFit"] < fit_cut:
                updated["passedThreshold"] = False
                updated["rejectReason"] = f"off_topic(rel={sm['relevance']},fit={sm['audienceFit']})"
                off_topic_cnt += 1
                rejected.append(updated)
            elif sm["score"] >= threshold:
                updated["passedThreshold"] = True
                passed.append(updated)
            else:
                updated["passedThreshold"] = False
                updated["rejectReason"] = f"below_tier({sm['score']}<{threshold})"
                low_score_cnt += 1
                rejected.append(updated)
        else:
            updated["scoringMode"] = "unscored"
            updated["passedThreshold"] = False
            updated["rejectReason"] = "missing_llm_row"
            rejected.append(updated)

    passed.sort(
        key=lambda x: (x["score"], x.get("relevance", 0), TIER_RANK.get(x.get("sourceTier", "T2"), 1), x["signal"]),
        reverse=True,
    )
    rejected.sort(key=lambda x: (x.get("relevance", 0), x["score"]), reverse=True)

    log(
        f"[AI 盲评] {round_label}完成：盲评 {len(score_map)} 条，通过 {len(passed)} 条"
        f"（相关性硬淘汰 {off_topic_cnt} 条 / 低于分级分 {low_score_cnt} 条）"
    )
    if rejected:
        sample_limit = 6 if len(passed) == 0 else 3
        samples = []
        for r in rejected[:sample_limit]:
            d_str = r.get("date") or "无日期"
            t_str = re.sub(r"\s+", " ", (r.get("title") or "")).strip()[:36]
            rsn = (r.get("scoreReason") or r.get("rejectReason") or "").strip()
            rel_v = r.get("relevance", "-")
            fit_v = r.get("audienceFit", "-")
            sc_v = r.get("score", "-")
            samples.append(f"「{t_str}」({d_str}, rel={rel_v}/fit={fit_v}/分={sc_v}: {rsn})")
        log(f"[AI 盲评] 淘汰样本（前 {len(samples)} 条）：" + "；".join(samples))
    return passed, rejected, True


def _ai_event_group(
    items: List[Dict[str, Any]],
    topic: str,
    engine: str,
    log: Callable[[str], None],
) -> List[Dict[str, Any]]:
    """Use LLM event grouping (prompts/group.md) to fold same-event reports & promote primary sources."""
    if len(items) < 2:
        return items

    payload = [
        {
            "idx": i,
            "title": it["title"],
            "date": it.get("date") or "",
            "domain": _item_host(it),
            "author": it.get("author") or "",
            "originality": it.get("originality") or "",
            "snippet": (it.get("snippet") or "")[:220],
        }
        for i, it in enumerate(items)
    ]
    try:
        prompt = _load_prompt(
            "group",
            topic=topic,
            items_json=json.dumps(payload, ensure_ascii=False),
        )
    except Exception as e:
        log(f"[事件归组] 读取 prompts/group.md 失败（保留规则合并结果）: {e}")
        return items

    rows = _run_llm_json_array(prompt, engine, "事件归组", f"执行语义事件去重与一手溯源（共 {len(items)} 条）", log)
    if not rows:
        return items

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    event_titles: Dict[str, str] = {}
    assigned = set()

    for r in rows:
        try:
            idx = int(r["idx"])
            ekey = str(r.get("eventKey") or "").strip()
            if 0 <= idx < len(items) and ekey and idx not in assigned:
                assigned.add(idx)
                it_copy = dict(items[idx])
                if isinstance(r.get("isPrimary"), bool):
                    it_copy["_isPrimary"] = r["isPrimary"]
                buckets.setdefault(ekey, []).append(it_copy)
                if r.get("eventTitle") and ekey not in event_titles:
                    event_titles[ekey] = str(r["eventTitle"]).strip()
        except Exception:
            continue

    for i, it in enumerate(items):
        if i not in assigned:
            buckets[f"solo-{i}"] = [it]

    merged = [_merge_event_group(group, event_titles.get(ekey, "")) for ekey, group in buckets.items()]
    folded = len(items) - len(merged)
    log(f"[事件归组] 完成，语义合并 {folded} 条同事件报道，保留 {len(merged)} 个独立事件代表稿")
    merged.sort(key=lambda x: (x["score"], TIER_RANK.get(x.get("sourceTier", "T2"), 1), x["signal"], x.get("date") or ""), reverse=True)
    return merged


def _optional_ai_enrich(
    items: List[Dict[str, Any]],
    topic: str,
    audience: str,
    engine: str,
    log: Callable[[str], None],
) -> Dict[str, Dict[str, str]]:
    """Use externalized prompts/curate.md with extracted full evidence to write zero-hallucination Chinese cards.

    Splits >=10 items into 2 concurrent batches with globally stable `idx` keys, strict per-batch key validation,
    single-batch retry on failure, and one unified completion log so frontend progress tracking stays accurate.
    """
    if not items:
        return {}

    chosen, _ = _pick_cli_engine(engine)
    if not chosen:
        log("[AI 策展] 未检测到本地 agy/codex CLI，回退规则摘要")
        return {}

    indexed_items: List[Tuple[int, Dict[str, Any]]] = list(enumerate(items))

    def _run_curate_batch(batch: List[Tuple[int, Dict[str, Any]]]) -> Dict[str, Dict[str, str]]:
        expected_keys = {str(g_idx) for g_idx, _ in batch}
        compact = [
            {
                "idx": g_idx,
                "title": it["title"],
                "author": it["author"],
                "sourceTier": it.get("sourceTier", "T2"),
                "contentType": it.get("contentType") or "",
                "originality": it.get("originality") or "",
                "evidenceLevel": it.get("evidenceLevel") or content_fetcher.classify_evidence_level(it),
                "channels": it["channels"],
                "metric": it["metric"],
                "relatedTitles": [r.get("title", "")[:70] for r in (it.get("relatedSources") or [])[:3]],
                "evidence": (it.get("fullText") or it.get("snippet") or "")[:1200],
            }
            for g_idx, it in batch
        ]
        try:
            prompt = _load_prompt(
                "curate",
                topic=topic,
                audience=audience,
                items_json=json.dumps(compact, ensure_ascii=False),
            )
        except Exception:
            return {}

        rows = _run_llm_json_array(prompt, chosen, "AI 策展", f"批量生成中文编辑卡片（{len(batch)} 条）", log, silent=True)
        if not rows:
            return {}
        out_map: Dict[str, Dict[str, str]] = {}
        for row in rows:
            if "idx" not in row:
                continue
            key = str(row["idx"]).strip()
            if key not in expected_keys or key in out_map:
                continue
            cleaned: Dict[str, str] = {}
            for fld in ("title", "tag", "brief", "summary"):
                val = row.get(fld)
                if isinstance(val, str) and val.strip():
                    cleaned[fld] = val.strip()
            if cleaned.get("title") or cleaned.get("summary"):
                out_map[key] = cleaned
        return out_map

    if len(indexed_items) >= 10:
        mid = (len(indexed_items) + 1) // 2
        batches = [indexed_items[:mid], indexed_items[mid:]]
        log(f"[AI 策展] 正在调用 {chosen} CLI 分 2 批并发生成中文编辑卡片（共 {len(items)} 条）...")
        mapping: Dict[str, Dict[str, str]] = {}
        failed_batches: List[List[Tuple[int, Dict[str, Any]]]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futs = [(b, pool.submit(_run_curate_batch, b)) for b in batches]
            for b, fut in futs:
                try:
                    part = fut.result()
                except Exception:
                    part = {}
                if len(part) < max(1, len(b) // 2):
                    failed_batches.append(b)
                mapping.update(part)
        for fb in failed_batches:
            missing = [(g_idx, it) for g_idx, it in fb if str(g_idx) not in mapping]
            if missing:
                retry_part = _run_curate_batch(missing)
                mapping.update(retry_part)
        log(f"[AI 策展] 完成，成功润色 {len(mapping)}/{len(items)} 条")
        return mapping

    log(f"[AI 策展] 正在调用 {chosen} CLI 基于原文证据生成中文编辑卡片（共 {len(items)} 条）...")
    mapping = _run_curate_batch(indexed_items)
    log(f"[AI 策展] 完成，成功润色 {len(mapping)}/{len(items)} 条")
    return mapping


def _is_broad_ai_hotspot(topic_clean: str, keywords: Optional[List[str]] = None) -> bool:
    """Detect general daily/recent AI hotspot topics vs niche deep-dive research topics."""
    t = re.sub(r"[\s，,。！？!?:：·\-_/]+", "", (topic_clean or "").lower())
    if not t:
        return False
    # Ignore pure time hints in keywords when deciding if user narrowed the domain
    niche_kws = [
        str(k).strip()
        for k in (keywords or [])
        if str(k).strip()
        and not re.fullmatch(r"(今日|今天|最近|最新|当日|文章今日发布的|今日发布|today|daily|latest|news)", str(k).strip().lower())
    ]
    if niche_kws:
        return False
    return bool(
        re.fullmatch(
            r"(?:今日|今天|近期|最近|最新|每日|本周|全网)?(?:ai|人工智能|大模型)?(?:相关的?)?(?:热点|热门|动态|新闻|资讯|日报|速览|大事|大事件|进展|前沿)(?:汇总|精选|推荐|新闻|资讯|动态)?",
            t,
        )
        or re.fullmatch(r"(?:today|daily|latest|trending)?(?:ai|llm)(?:news|hot|hotspot|updates|daily|trending)(?:today)?", t)
    )


def _build_broad_hotspot_plan(topic_clean: str, audience_clean: str) -> Dict[str, Any]:
    """Zero-latency built-in research plan for broad AI hotspot runs (avoids 50s LLM plan overhead)."""
    return {
        "intent": f"帮助「{audience_clean}」快速掌握近期 AI 行业最值得关注的一手模型发布、产品更新、开源工具、深度评测与重大安全/政策/商业动态。",
        "facets": ["一手模型与能力发布", "热门产品与新工具", "高热开源与实战工作流", "重大行业/安全/政策事件", "一线深度评测与观点"],
        "mustHave": [
            "一手发布、权威实测、关键数据或具备真实新闻价值的行业动态",
            "包含清晰事实、数据或可操作细节，而非空泛标题党",
        ],
        "avoid": [
            "无实质信息的营销软文、卖课广告、会议活动预告与纯旧闻翻炒",
            "仅剩标题且无任何正文细节的空壳线索",
        ],
        "zh_queries": ["AI 大模型 发布 实测", "AI 新产品 开源 工具", "AI 行业 重大 动态"],
        "en_queries": ["AI model release launch", "AI agent tool benchmark", "OpenAI Anthropic AI news"],
        "github_queries": ["ai agent", "open source llm", "coding agent"],
        "match_tokens": ["openai", "anthropic", "claude", "gemini", "deepseek", "qwen", "agent", "benchmark", "open source", "llm", "mcp", "大模型", "智能体", "开源"],
        "source_tags": ["models", "agents", "open-source", "product", "industry", "research"],
    }


def run_collection(
    topic: str,
    audience: str = "AI 爱好者 · 独立开发者",
    keywords: Optional[List[str]] = None,
    channels: Optional[List[str]] = None,
    custom_rss: Optional[List[Any]] = None,
    window_days: int = 10,
    max_items: int = 20,
    use_ai_curation: bool = False,
    ai_engine: str = "agy",
    log: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Execute full multi-source topic deep-research collection and return a frontend-compatible issue dict."""
    logger = log or (lambda msg: None)
    topic_clean = (topic or "").strip()
    if not topic_clean:
        raise ValueError("topic 不能为空")

    audience_clean = (audience or "").strip() or "AI 爱好者 · 独立开发者"
    window_days = max(1, min(int(window_days or 10), 90))
    enabled = set(c.lower() for c in (channels or ["rss", "hacker news", "github", "web"]))
    is_zh_topic = _has_cjk(topic_clean)
    is_broad_hotspot = _is_broad_ai_hotspot(topic_clean, keywords)

    if is_broad_hotspot:
        qplan = _build_broad_hotspot_plan(topic_clean, audience_clean)
        logger(
            f"[检索规划] 广义热点快速规划完成 | 维度={qplan['facets'][:4]} | "
            f"中文={qplan['zh_queries']} | 英文={qplan['en_queries']}"
        )
    else:
        qplan = expand_bilingual_queries(
            topic_clean,
            audience=audience_clean,
            extra_keywords=keywords,
            use_ai=use_ai_curation,
            ai_engine=ai_engine,
            log=logger,
        )
    en_queries = qplan.get("en_queries") or qplan.get("zh_queries") or [topic_clean]
    zh_queries = qplan.get("zh_queries") or []
    github_queries = qplan.get("github_queries") or en_queries[:2]
    source_tags = qplan.get("source_tags") or []

    # Keep BOTH Chinese and English queries for Chinese topics on Web & X (Tavily X runs 2 queries)
    if is_zh_topic and zh_queries:
        web_queries = (zh_queries[:2] + en_queries[:2])[:4]
        x_queries = (en_queries[:1] + zh_queries[:1])[:2]
    else:
        web_queries = en_queries[:3]
        x_queries = en_queries[:2]

    queries = (zh_queries + en_queries)[:4]
    match_tokens = qplan.get("match_tokens") or []
    mode_tag = "广义AI热点" if is_broad_hotspot else "细分主题深挖"
    logger(
        f"[初始化] 主题=「{topic_clean}」({mode_tag}) | 窗口=近{window_days}天 | 中文词={zh_queries} | "
        f"英文词={en_queries} | 渠道={sorted(enabled)}"
    )

    channel_errors: List[str] = []
    tasks: Dict[str, Callable[[], List[Dict[str, Any]]]] = {}
    if "aihot" in enabled:
        tasks["aihot"] = lambda: aihot_collector.fetch_aihot(
            topic_clean,
            zh_queries,
            en_queries,
            match_tokens,
            window_days,
            is_broad_hotspot,
            logger,
            errors_out=channel_errors,
        )
    if "x" in enabled or "twitter" in enabled or "tavily" in enabled:
        tasks["x"] = lambda: tavily_collector.fetch_tavily_x(x_queries, window_days, logger, errors_out=channel_errors)
    if "hacker news" in enabled or "hn" in enabled:
        tasks["hn"] = lambda: fetch_hacker_news(en_queries, window_days, logger)
    if "github" in enabled:
        tasks["github"] = lambda: fetch_github(github_queries, window_days, logger, match_tokens=match_tokens)
    if "rss" in enabled:
        tasks["rss"] = lambda: fetch_rss(
            match_tokens,
            custom_rss,
            logger,
            window_days=window_days,
            source_tags=source_tags,
            prefer_zh=is_zh_topic,
            is_broad_hotspot=is_broad_hotspot,
        )
    if "web" in enabled or "news" in enabled:
        tasks["web"] = lambda: fetch_google_news_rss(web_queries, window_days, logger)
        if tavily_collector.get_tavily_status().get("configured"):
            tasks["tavily_web"] = lambda: tavily_collector.fetch_tavily_web(web_queries, window_days, logger)
    if "reddit" in enabled:
        tasks["reddit"] = lambda: fetch_reddit(en_queries, window_days, logger)

    raw_by_channel: Dict[str, List[Dict[str, Any]]] = {}
    all_raw: List[Dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(tasks))) as pool:
        futs = {pool.submit(fn): name for name, fn in tasks.items()}
        for fut in concurrent.futures.as_completed(futs):
            name = futs[fut]
            try:
                rows = fut.result()
                raw_by_channel[name] = rows
                all_raw.extend(rows)
            except Exception as e:
                logger(f"[{name}] 采集异常: {e}")
                channel_errors.append(f"[{name}] {e}")
                raw_by_channel[name] = []

    logger(f"[清洗] 原始采集 {len(all_raw)} 条，开始时间窗校验、URL 去重、渠道归一化排序与预聚类...")
    ranked = _dedupe_and_score(all_raw, match_tokens, topic_clean, window_days=window_days, log=logger)
    ranked = _rule_event_cluster(ranked, logger)

    target_limit = max(4, min(int(max_items or 20), 30))
    rich_ranked = [it for it in ranked if not _is_unfetchable_stub(it)]
    stub_leads = [it for it in ranked if _is_unfetchable_stub(it)]

    first_pool_size = min(len(rich_ranked), max(target_limit + 22, 42))
    candidate_pool, reserve_pool = _select_stratified_candidates(rich_ranked, limit=first_pool_size)
    if len(candidate_pool) < target_limit and stub_leads:
        need_stubs = min(len(stub_leads), target_limit - len(candidate_pool))
        candidate_pool.extend(stub_leads[:need_stubs])
    if stub_leads:
        logger(
            f"[候选分层] 有效/可补取候选 {len(rich_ranked)} 条（隔离无正文空壳线索 {len(stub_leads)} 条），"
            f"首轮送评 {len(candidate_pool)} 条，候补池 {len(reserve_pool)} 条"
        )

    # Selective full-text / GitHub README enrichment BEFORE scoring so AI reads real content!
    if candidate_pool:
        content_fetcher.enrich_candidates(
            candidate_pool,
            max_fetch=min(24, len(candidate_pool)),
            total_budget_sec=38.0 if use_ai_curation else 18.0,
            log=logger,
        )
        # Re-infer sourceTier after resolvedUrl/publisherDomain updates
        for it in candidate_pool:
            it["sourceTier"] = _infer_source_tier(it)

    used_blind_score = False
    all_rejected: List[Dict[str, Any]] = []

    if use_ai_curation and candidate_pool:
        passed, rejected, used_blind_score = _ai_blind_score(
            candidate_pool, topic_clean, audience_clean, qplan, ai_engine, logger, round_label="首轮"
        )
        all_rejected.extend(rejected)

        # 1-round budgeted supplement only when first round fell meaningfully short (< 90% of target)
        sup_floor = max(4, int(round(target_limit * 0.9)))
        if used_blind_score and len(passed) < sup_floor and reserve_pool:
            sup_batch = reserve_pool[:16]
            logger(f"[候补筛选] 首轮通过 {len(passed)} 条（目标 {target_limit} 条，补评触发线 {sup_floor} 条），从候补池补充抓取并盲评 {len(sup_batch)} 条...")
            content_fetcher.enrich_candidates(sup_batch, max_fetch=len(sup_batch), total_budget_sec=22.0, log=logger)
            for it in sup_batch:
                it["sourceTier"] = _infer_source_tier(it)
            sup_passed, sup_rej, sup_ok = _ai_blind_score(
                sup_batch, topic_clean, audience_clean, qplan, ai_engine, logger, round_label="补评"
            )
            all_rejected.extend(sup_rej)
            if sup_ok and sup_passed:
                passed.extend(sup_passed)
                passed.sort(
                    key=lambda x: (x["score"], x.get("relevance", 0), TIER_RANK.get(x.get("sourceTier", "T2"), 1)),
                    reverse=True,
                )

        # Prevent empty results when strictly on-topic candidates exist (relevance >= 72 & audienceFit >= 65 & score >= 50)
        if used_blind_score and len(passed) < 8 and all_rejected:
            on_topic_runners = [
                r for r in all_rejected
                if int(r.get("relevance") or 0) >= 72
                and int(r.get("audienceFit") or 0) >= 65
                and int(r.get("score") or 0) >= 50
            ]
            on_topic_runners.sort(key=lambda x: (int(x.get("score") or 0), int(x.get("relevance") or 0)), reverse=True)
            need = min(len(on_topic_runners), max(0, 8 - len(passed)))
            if need > 0:
                logger(f"[候补筛选] 补充 {need} 条高度切题（相关性≥72 / 适配度≥65）的优质线索避免空榜")
                passed.extend(on_topic_runners[:need])

        candidate_pool = passed if used_blind_score else candidate_pool
        if candidate_pool:
            candidate_pool = _ai_event_group(candidate_pool, topic_clean, ai_engine, logger)

    # Cap generic Web-only T2 items (default 30%) and GitHub-only items (default 35% on multi-channel runs)
    # so no single aggregator/repo list drowns out breaking news & official releases.
    web_cap = max(3, int(round(target_limit * config.WEB_CHANNEL_MAX_RATIO)))
    cap_github = len(enabled) >= 3 and (is_broad_hotspot or window_days <= 3)
    gh_cap = max(4, int(round(target_limit * config.GITHUB_CHANNEL_MAX_RATIO))) if cap_github else target_limit
    selected: List[Dict[str, Any]] = []
    overflow_web: List[Dict[str, Any]] = []
    overflow_gh: List[Dict[str, Any]] = []
    web_used = 0
    gh_used = 0
    for it in candidate_pool:
        is_web_only = it.get("channels") == ["Web"] and it.get("sourceTier", "T2") == "T2"
        is_gh_only = it.get("channels") == ["GitHub"] and it.get("sourceTier", "T2") != "T1"
        if is_web_only:
            if web_used < web_cap:
                selected.append(it)
                web_used += 1
            else:
                overflow_web.append(it)
        elif is_gh_only:
            if gh_used < gh_cap:
                selected.append(it)
                gh_used += 1
            else:
                overflow_gh.append(it)
        else:
            selected.append(it)
        if len(selected) >= target_limit:
            break
    if len(selected) < target_limit and overflow_gh:
        selected.extend(overflow_gh[: target_limit - len(selected)])
    if len(selected) < target_limit and overflow_web:
        selected.extend(overflow_web[: target_limit - len(selected)])

    # Global score order preserved
    selected.sort(
        key=lambda x: (x["score"], x.get("relevance", 0), TIER_RANK.get(x.get("sourceTier", "T2"), 1)),
        reverse=True,
    )

    ai_map: Dict[str, Dict[str, str]] = {}
    if use_ai_curation and selected:
        ai_map = _optional_ai_enrich(selected, topic_clean, audience_clean, ai_engine, logger)

    now = datetime.now()
    today_ymd = now.strftime("%Y-%m-%d")
    weekday = WEEKDAY_ZH[now.weekday()]
    topic_slug = _slugify(topic_clean)
    run_id = now.strftime("%Y%m%d-%H%M%S")
    id_prefix = f"{topic_slug[:12]}-{now.strftime('%m%d%H%M')}"

    sec1_items: List[Dict[str, Any]] = []
    sec2_items: List[Dict[str, Any]] = []
    active_channels: List[str] = []

    for idx, item in enumerate(selected):
        sec_key, default_tag = _classify_item(item)
        default_brief, default_summary = _build_default_copy(item, topic_clean)
        ai_row = ai_map.get(str(idx), {})

        final_title = (ai_row.get("title") or item["title"]).strip()
        final_tag = (ai_row.get("tag") or default_tag).strip()
        final_brief = (ai_row.get("brief") or default_brief).strip()
        final_summary = (ai_row.get("summary") or default_summary).strip()
        tier = item.get("sourceTier") or "T2"

        for ch in item["channels"]:
            if ch not in active_channels:
                active_channels.append(ch)

        target_list = sec1_items if sec_key == "sec1" else sec2_items
        card = {
            "id": f"{id_prefix}-{idx + 1}",
            "rank": idx + 1,
            "globalRank": idx + 1,
            "title": final_title,
            "author": item.get("author") or "未知来源",
            "handle": item.get("handle") or "",
            "bio": (item.get("bio") or "多源采集信源")[:20],
            "sourceTier": tier,
            "sourceTierLabel": config.SOURCE_TIER_LABELS.get(tier, ""),
            "contentType": item.get("contentType") or "",
            "scoringMode": item.get("scoringMode") or ("blind-5axis" if used_blind_score else "rule"),
            "evidenceLevel": item.get("evidenceLevel") or "title_only",
            "relevance": item.get("relevance"),
            "scoreReason": item.get("scoreReason") or "",
            "channels": item["channels"],
            "metric": item.get("metric") or " · ".join(item["channels"]),
            "score": item["score"],
            "date": item.get("date") or today_ymd,
            "dateConfidence": item.get("dateConfidence") or ("exact" if item.get("date") else "unknown"),
            "tag": final_tag,
            "url": item.get("resolvedUrl") or item["url"],
            "brief": final_brief,
            "summary": final_summary,
            "relatedSources": item.get("relatedSources") or [],
            "words": len(re.sub(r"\s+", "", final_summary)),
        }
        if item.get("aihotUrl"):
            card["aihotUrl"] = item["aihotUrl"]
        if item.get("attribution"):
            card["attribution"] = item["attribution"]
        target_list.append(card)

    scoring_desc = "正文补取、相关性硬门槛与五轴盲评" if used_blind_score else "时间窗清洗与渠道归一化规则筛选"
    issue = {
        "date": today_ymd,
        "weekday": weekday,
        "topicId": topic_slug,
        "topicName": topic_clean,
        "audience": audience_clean,
        "issueCode": f"RUN {now.strftime('%Y.%m.%d')}",
        "subtitle": (
            f"围绕「{topic_clean}」（近 {window_days} 天）从 {', '.join(active_channels) or '多源渠道'} 抓取 "
            f"{len(all_raw)} 条线索，经{scoring_desc}，精选 {len(selected)} 条高匹配内容。"
        ),
        "rawCount": len(all_raw),
        "channelCount": len(active_channels),
        "channels": active_channels or ["Web"],
        "channelErrors": channel_errors,
        "sections": [
            {
                "key": "sec1",
                "title": "一、实战工具、教程与可复现玩法",
                "shortTitle": "工具与玩法",
                "desc": "可直接上手复现的开源工具、工作流与实战指南",
                "ink": "vermilion",
                "items": sec1_items,
            },
            {
                "key": "sec2",
                "title": "二、一手发布、深度评测与行业洞察",
                "shortTitle": "深度与动态",
                "desc": "官方发布、深度分析、基准对比与社区热议",
                "ink": "cobalt",
                "items": sec2_items,
            },
        ],
    }

    # Archive complete run diagnostics under <workspace>/topics/YYYY-MM-DD/<topic_slug>/runs/<run_id>/
    try:
        topic_dir = config.TOPICS_DIR / today_ymd / topic_slug
        run_dir = topic_dir / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        run_meta = {
            "run_id": run_id,
            "collected_at": storage.now_iso(),
            "topic": topic_clean,
            "audience": audience_clean,
            "window_days": window_days,
            "research_plan": qplan,
            "used_blind_score": used_blind_score,
            "raw_counts": {k: len(v) for k, v in raw_by_channel.items()},
            "channel_errors": channel_errors,
            "selected_count": len(selected),
            "rejected_sample": [
                {
                    "title": r.get("title"),
                    "url": r.get("url"),
                    "score": r.get("score"),
                    "relevance": r.get("relevance"),
                    "audienceFit": r.get("audienceFit"),
                    "rejectReason": r.get("rejectReason"),
                    "scoreReason": r.get("scoreReason"),
                }
                for r in all_rejected[:40]
            ],
        }
        (run_dir / "diagnostics.json").write_text(
            json.dumps(run_meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        # Respect AIHOT Terms: never bulk-archive raw AIHOT summaries in topics/ diagnostic snapshots
        raw_by_channel_sanitized: Dict[str, Any] = {}
        for ch_k, rows in raw_by_channel.items():
            if ch_k == "aihot":
                raw_by_channel_sanitized[ch_k] = [
                    {
                        "channel": r.get("channel"),
                        "title": r.get("title"),
                        "author": r.get("author"),
                        "url": r.get("url"),
                        "date": r.get("date"),
                        "aihotId": r.get("aihotId"),
                        "aihotUrl": r.get("aihotUrl"),
                        "metric": r.get("metric"),
                    }
                    for r in (rows or [])
                ]
            else:
                raw_by_channel_sanitized[ch_k] = rows
        (topic_dir / "collected_raw.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "collected_at": storage.now_iso(),
                    "topic": topic_clean,
                    "audience": audience_clean,
                    "queries": queries,
                    "research_plan": qplan,
                    "used_blind_score": used_blind_score,
                    "counts": {k: len(v) for k, v in raw_by_channel.items()},
                    "raw_by_channel": raw_by_channel_sanitized,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as e:
        logger(f"[归档] 写入 topics 目录警告: {e}")

    logger(f"[完成] 成功生成期数 {today_ymd} / {topic_clean}（精选 {len(selected)} 条）")
    return issue
