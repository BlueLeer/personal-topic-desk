#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Configuration and path definitions for Personal Topic Desk backend."""

import os
import pathlib
import shutil

# Core workspace paths
BACKEND_DIR = pathlib.Path(__file__).resolve().parent
PROMPTS_DIR = BACKEND_DIR / "prompts"
SOURCES_JSON = BACKEND_DIR / "sources.json"
APP_ROOT = BACKEND_DIR.parent  # .../personal-topic-desk
WORKSPACE_ROOT = APP_ROOT.parent  # .../社媒AI热门文章采集
SITE_PUBLIC_DIR = APP_ROOT / "site" / "public"
SEED_ISSUES_JS = SITE_PUBLIC_DIR / "data" / "issues.js"

# Backend runtime data
DATA_DIR = BACKEND_DIR / "data"
LOGS_DIR = DATA_DIR / "logs"
ISSUES_JSON = DATA_DIR / "issues.json"
JOBS_JSON = DATA_DIR / "jobs.json"
BOOKMARKS_JSON = DATA_DIR / "bookmarks.json"
NOTE_JSON = DATA_DIR / "note.json"
CHAT_DB_PATH = DATA_DIR / "article_chat.sqlite3"
TOPICS_DIR = WORKSPACE_ROOT / "topics"
ARTICLES_DIR = WORKSPACE_ROOT / "articles"

# Skill & Obsidian paths
SKILL_DIR = WORKSPACE_ROOT / ".agents" / "skills" / "translate-illustrated-article"
SKILL_MD = SKILL_DIR / "SKILL.md"
OBSIDIAN_ROOT = pathlib.Path(
    os.environ.get(
        "AI_HOT_OBSIDIAN_ROOT",
        "/Users/wangdahong/Desktop/obsidian_repo/学习AI/AI每日热门文章（AI整理）",
    )
)

# Server settings (default 0.0.0.0 so desktop 127.0.0.1 and mobile LAN share one unified process)
HOST = os.environ.get("AI_HOT_HOST", "0.0.0.0")
PORT = int(os.environ.get("AI_HOT_PORT", "8787"))
INGEST_TOKEN = os.environ.get("AI_HOT_INGEST_TOKEN", "").strip()

# Concurrency & timeouts
MAX_TRANSLATE_WORKERS = int(os.environ.get("AI_HOT_MAX_TRANSLATE_WORKERS", "2"))
MAX_COLLECT_WORKERS = int(os.environ.get("AI_HOT_MAX_COLLECT_WORKERS", "2"))
MAX_CHAT_WORKERS = int(os.environ.get("AI_HOT_MAX_CHAT_WORKERS", "2"))
TRANSLATE_TIMEOUT_SEC = int(os.environ.get("AI_HOT_TRANSLATE_TIMEOUT", "1800"))  # 30 min
AI_CURATION_TIMEOUT_SEC = int(os.environ.get("AI_HOT_CURATION_TIMEOUT", "240"))  # 4 min
CHAT_TIMEOUT_SEC = int(os.environ.get("AI_HOT_CHAT_TIMEOUT", "90"))  # 90 sec

# Default RSS feeds pool for general AI/tech topics
DEFAULT_RSS_FEEDS = [
    {"name": "OpenAI News", "url": "https://openai.com/news/rss.xml", "tier": "official"},
    {"name": "Simon Willison", "url": "https://simonwillison.net/atom/everything/", "tier": "builder"},
    {"name": "Latent Space", "url": "https://www.latent.space/feed", "tier": "newsletter"},
    {"name": "One Useful Thing", "url": "https://www.oneusefulthing.org/feed", "tier": "newsletter"},
    {"name": "The Rundown AI", "url": "https://rss.beehiiv.com/feeds/2R3C6Bt5wj.xml", "tier": "newsletter"},
    {"name": "Hugging Face Blog", "url": "https://huggingface.co/blog/feed.xml", "tier": "official"},
]

# Source tiering & blind-score thresholds (inspired by AIHOT)
# T1: Official first-party blogs / labs / official GitHub orgs
# T1_5: Well-known builders / newsletters / core creators
# T2: General media, Hacker News, Reddit, individual repos
SOURCE_TIER_THRESHOLDS = {
    "T1": int(os.environ.get("AI_HOT_THRESHOLD_T1", "58")),
    "T1_5": int(os.environ.get("AI_HOT_THRESHOLD_T1_5", "62")),
    "T2": int(os.environ.get("AI_HOT_THRESHOLD_T2", "64")),
}
MIN_RELEVANCE_SCORE = int(os.environ.get("AI_HOT_MIN_RELEVANCE", "68"))
MIN_AUDIENCE_FIT = int(os.environ.get("AI_HOT_MIN_AUDIENCE_FIT", "50"))

# Minimum community traction floors for T2 sources (prevent 0-star repos / 1-point HN spam)
MIN_GITHUB_STARS_T2 = int(os.environ.get("AI_HOT_MIN_GH_STARS", "50"))
MIN_GITHUB_STARS_NEW_T2 = int(os.environ.get("AI_HOT_MIN_GH_STARS_NEW", "25"))
MIN_HN_POINTS_T2 = int(os.environ.get("AI_HOT_MIN_HN_POINTS", "15"))
MIN_HN_COMMENTS_T2 = int(os.environ.get("AI_HOT_MIN_HN_COMMENTS", "8"))
MIN_X_LIKES_T2 = int(os.environ.get("AI_HOT_MIN_X_LIKES", "20"))
MIN_X_RETWEETS_T2 = int(os.environ.get("AI_HOT_MIN_X_RETWEETS", "5"))
SOURCE_TIER_LABELS = {
    "T1": "T1 一手",
    "T1_5": "T1.5 核心",
    "T2": "T2 社区",
}
T1_OFFICIAL_DOMAINS = (
    "openai.com",
    "anthropic.com",
    "deepmind.google",
    "blog.google",
    "ai.google.dev",
    "ai.meta.com",
    "huggingface.co",
    "mistral.ai",
    "x.ai",
    "deepseek.com",
    "qwenlm.github.io",
    "qwen.ai",
    "moonshot.cn",
    "kimi.moonshot.cn",
    "zhipuai.cn",
    "bigmodel.cn",
    "minimaxi.com",
    "cursor.com",
    "vercel.com",
    "modelcontextprotocol.io",
    "langchain.dev",
    "langchain.com",
    "blog.github.com",
    "github.blog",
    "vllm.ai",
    "nvidia.com",
    "microsoft.com",
    "aws.amazon.com",
    "pytorch.org",
)
T1_OFFICIAL_GITHUB_ORGS = (
    "openai",
    "anthropics",
    "google",
    "google-deepmind",
    "google-gemini",
    "meta-llama",
    "huggingface",
    "mistralai",
    "deepseek-ai",
    "qwenlm",
    "moonshotai",
    "thudm",
    "minimax-ai",
    "modelcontextprotocol",
    "langchain-ai",
    "vercel",
    "microsoft",
    "pytorch",
    "vllm-project",
    "ggerganov",
    "ollama",
    "open-webui",
)
T1_5_BUILDER_DOMAINS = (
    "simonwillison.net",
    "latent.space",
    "oneusefulthing.org",
    "lilianweng.github.io",
    "karpathy.ai",
    "karpathy.github.io",
    "eugeneyan.com",
    "hamel.dev",
    "swyx.io",
    "stratechery.com",
    "semianalysis.com",
    "interconnects.ai",
    "sebastianraschka.com",
    "every.to",
    "baoyu.io",
    "ruanyifeng.com",
    "sspai.com",
)

# Exact subdomain allowlist checked BEFORE BLOCKED_DOMAINS (e.g. WeChat Official Accounts under qq.com)
ALLOWED_SUBDOMAINS = (
    "mp.weixin.qq.com",
)

# Low-value reprint portals / aggregator domains to drop during collection
BLOCKED_DOMAINS = (
    "sohu.com",
    "sina.cn",
    "sina.com.cn",
    "qq.com",
    "ifeng.com",
    "163.com",
    "mydrivers.com",
    "guancha.cn",
    "chinanews.com.cn",
    "baijiahao.baidu.com",
    "cloud.baidu.com",
    "infoobs.com",
    "doit.com.cn",
    "c114.net.cn",
    "toutiao.com",
    "csdn.net",
    "jianshu.com",
    "eastmoney.com",
    "hexun.com",
    "zol.com.cn",
    "pconline.com.cn",
    "cnmo.com",
    "chinaz.com",
    "21jingji.com",
)


def is_blocked_domain(host: str) -> bool:
    h = (host or "").strip().lower().removeprefix("www.")
    if not h:
        return False
    if any(h == a or h.endswith("." + a) for a in ALLOWED_SUBDOMAINS):
        return False
    return any(h == b or h.endswith("." + b) for b in BLOCKED_DOMAINS)


# Maximum share of final items allowed from generic Web news / GitHub when other channels have candidates
WEB_CHANNEL_MAX_RATIO = float(os.environ.get("AI_HOT_WEB_MAX_RATIO", "0.30"))
GITHUB_CHANNEL_MAX_RATIO = float(os.environ.get("AI_HOT_GITHUB_MAX_RATIO", "0.35"))


def detect_cli_tools() -> dict:
    """Detect available local AI CLI binaries (agy / codex)."""
    # Ensure common user/homebrew paths are checked even if launched from a minimal PATH
    extra_paths = [
        str(pathlib.Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    current_path = os.environ.get("PATH", "")
    search_path = os.pathsep.join(extra_paths + ([current_path] if current_path else []))

    agy_bin = os.environ.get("AGY_BIN") or shutil.which("agy", path=search_path)
    codex_bin = os.environ.get("CODEX_BIN") or shutil.which("codex", path=search_path)

    return {
        "agy": {"available": bool(agy_bin), "path": agy_bin},
        "codex": {"available": bool(codex_bin), "path": codex_bin},
    }


def load_rss_sources(source_tags=None, prefer_zh: bool = False, max_feeds: int = 16) -> list:
    """Load curated bilingual RSS registry from sources.json and select topic-relevant feeds."""
    import json as _json

    feeds = []
    if SOURCES_JSON.is_file():
        try:
            raw = _json.loads(SOURCES_JSON.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                feeds = [f for f in raw if isinstance(f, dict) and f.get("enabled", True) and f.get("url")]
        except Exception:
            feeds = []
    if not feeds:
        feeds = list(DEFAULT_RSS_FEEDS)

    want_tags = {str(t).strip().lower() for t in (source_tags or []) if str(t).strip()}
    if not want_tags:
        # Balanced default: mix zh + en high-tier feeds
        if prefer_zh:
            zh_f = [f for f in feeds if f.get("lang") == "zh"]
            en_f = [f for f in feeds if f.get("lang") != "zh"]
            return (zh_f[:6] + en_f[:10])[:max_feeds]
        return feeds[:max_feeds]

    scored = []
    for idx, f in enumerate(feeds):
        ftags = {str(t).lower() for t in (f.get("tags") or [])}
        overlap = len(want_tags & ftags)
        lang_bonus = 1.5 if (prefer_zh and f.get("lang") == "zh") else 0.0
        tier_bonus = 0.6 if f.get("tier") == "T1" else (0.4 if f.get("tier") == "T1_5" else 0.0)
        scored.append((overlap + lang_bonus + tier_bonus, overlap, -idx, f))
    scored.sort(reverse=True)

    # Pick matched feeds first; ensure Chinese topics include top Chinese feeds
    picked = [row[3] for row in scored if row[1] > 0][:max_feeds]
    if len(picked) < 8:
        for row in scored:
            if row[3] not in picked:
                picked.append(row[3])
            if len(picked) >= min(12, max_feeds):
                break
    return picked[:max_feeds]


def ensure_runtime_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    TOPICS_DIR.mkdir(parents=True, exist_ok=True)
