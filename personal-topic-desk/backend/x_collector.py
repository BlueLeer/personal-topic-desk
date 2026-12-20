#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local-browser X (Twitter) topic collector using system Chrome persistent profile or CDP.

Safety & compliance:
- Uses only sanctioned local browser session (user logs in manually via visible Chrome window).
- Immediately stops and reports if login wall or CAPTCHA/bot challenge is detected; never bypasses.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import config

X_PROFILE_DIR = config.DATA_DIR / "x-chrome-profile"
VENV_PYTHON = config.BACKEND_DIR / ".venv" / "bin" / "python"

# Official / core AI builder handles on X -> elevated to T1_5 (or T1 for official lab accounts)
X_T1_HANDLES = {
    "openai",
    "anthropicai",
    "googledeepmind",
    "googleai",
    "aiatmeta",
    "huggingface",
    "mistralai",
    "xai",
    "deepseek_ai",
    "alibaba_qwen",
    "claudeai",
    "cursor_ai",
    "vercel",
    "langchainai",
}
X_T1_5_HANDLES = {
    "karpathy",
    "sama",
    "simonw",
    "ylecun",
    "demishassabis",
    "darioamodei",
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

TWEET_EXTRACT_JS = r"""
() => {
  const articles = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
  const results = [];
  for (const art of articles) {
    // Skip promoted / ad tweets
    const fullText = art.innerText || "";
    if (/\bPromoted\b|\bAd\b|推广|广告/.test(fullText) && art.querySelector('[data-testid="placementTracking"]')) {
      continue;
    }
    const timeEl = art.querySelector('time[datetime]');
    if (!timeEl) continue;
    const statusLink = timeEl.closest('a[href*="/status/"]');
    if (!statusLink) continue;
    const href = statusLink.getAttribute('href') || "";
    const m = href.match(/^\/([^/]+)\/status\/(\d+)/);
    if (!m) continue;
    const handle = m[1];
    const tweetId = m[2];
    const datetime = timeEl.getAttribute('datetime') || "";

    const userEl = art.querySelector('[data-testid="User-Name"]');
    let authorName = handle;
    if (userEl) {
      const spans = Array.from(userEl.querySelectorAll('span')).map(s => (s.textContent || '').trim()).filter(Boolean);
      if (spans.length && !spans[0].startsWith('@')) authorName = spans[0];
    }

    const textEl = art.querySelector('[data-testid="tweetText"]');
    const text = textEl ? (textEl.innerText || '').trim() : '';
    const cardEl = art.querySelector('[data-testid="card.wrapper"], [data-testid="article-cover-image"]');
    const cardText = cardEl ? (cardEl.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 320) : '';

    // Parse engagement counts from button aria-labels
    const parseMetric = (testId) => {
      const btn = art.querySelector(`[data-testid="${testId}"]`);
      if (!btn) return 0;
      const lbl = btn.getAttribute('aria-label') || btn.innerText || '';
      const numM = lbl.match(/([\d,.]+)\s*([KMB万亿])?/i);
      if (!numM) return 0;
      let val = parseFloat(numM[1].replace(/,/g, ''));
      if (isNaN(val)) return 0;
      const unit = (numM[2] || '').toUpperCase();
      if (unit === 'K') val *= 1000;
      else if (unit === 'M') val *= 1000000;
      else if (unit === 'B') val *= 1000000000;
      else if (unit === '万') val *= 10000;
      return Math.round(val);
    };

    const replies = parseMetric('reply');
    const retweets = parseMetric('retweet');
    const likes = parseMetric('like');

    // Check links inside tweet (e.g. X Article or external article)
    const links = Array.from(art.querySelectorAll('a[href]')).map(a => a.getAttribute('href') || '');
    const hasVideo = Boolean(art.querySelector('video, [data-testid="videoPlayer"]'));
    const hasPhoto = Boolean(art.querySelector('[data-testid="tweetPhoto"]'));
    const isXArticle = links.some(l => /\/i\/article\/|\/articles\//i.test(l));
    const isTruncated = Boolean(art.querySelector('[data-testid="tweet-text-show-more-link"]'));

    results.push({
      tweetId,
      handle,
      authorName,
      url: `https://x.com/${handle}/status/${tweetId}`,
      datetime,
      text,
      cardText,
      replies,
      retweets,
      likes,
      hasVideo,
      hasPhoto,
      isXArticle,
      isTruncated,
    });
  }
  return results;
}
"""


def _detect_cdp_url() -> str:
    env_cdp = (os.environ.get("AI_HOT_X_CDP_URL") or "").strip()
    candidates = [env_cdp] if env_cdp else ["http://127.0.0.1:9229", "http://127.0.0.1:9222"]
    for cdp in candidates:
        if not cdp:
            continue
        try:
            req = urllib.request.Request(cdp.rstrip("/") + "/json/version")
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                if resp.status == 200:
                    return cdp.rstrip("/")
        except Exception:
            continue
    return ""


LOCAL_X_DISABLED = True


def get_x_status() -> Dict[str, Any]:
    return {
        "ready": False,
        "disabled": True,
        "mode": "disabled",
        "message": "本机 Chrome X 爬虫已停用（避免账号风控），请改用 Tavily 免费检索。",
    }


def _fmt_count(n: int) -> str:
    if n >= 10000:
        return f"{n / 1000:.1f}K"
    if n >= 1000:
        return f"{n / 1000:.1f}K"
    return str(n)


def _to_candidate(tw: Dict[str, Any]) -> Dict[str, Any]:
    handle = (tw.get("handle") or "").strip()
    hlow = handle.lower()
    author = (tw.get("authorName") or handle or "X User").strip()
    raw_text = (tw.get("text") or "").strip()
    card_text = (tw.get("cardText") or "").strip()
    text = re.sub(r"\s+", " ", raw_text)
    if card_text and card_text.lower() not in text.lower():
        text = (text + " | " + card_text).strip(" |")
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    title_src = ""
    if lines:
        title_src = lines[0]
        if len(title_src) < 14 and len(lines) >= 2:
            title_src = f"{lines[0]} {lines[1]}"
    if not title_src:
        title_src = card_text or f"@{handle} 的 X 帖子"
    title = title_src[:96] + ("…" if len(title_src) > 96 else "")
    likes = int(tw.get("likes") or 0)
    retweets = int(tw.get("retweets") or 0)
    replies = int(tw.get("replies") or 0)
    dt_raw = tw.get("datetime") or ""
    ymd = dt_raw[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", dt_raw) else ""
    date_conf = "exact" if ymd else "unknown"

    tier = "T1" if hlow in X_T1_HANDLES else ("T1_5" if hlow in X_T1_5_HANDLES else "T2")
    badges = []
    if tw.get("isXArticle"):
        badges.append("X Article")
    if tw.get("hasVideo"):
        badges.append("含视频")
    bio_suffix = (" · " + "/".join(badges)) if badges else ""

    return {
        "channel": "X",
        "title": title,
        "author": author,
        "handle": f"@{handle}",
        "bio": f"X @{handle}{bio_suffix}"[:20],
        "url": tw.get("url") or f"https://x.com/{handle}/status/{tw.get('tweetId', '')}",
        "date": ymd,
        "dateConfidence": date_conf,
        "likes": likes,
        "retweets": retweets,
        "replies": replies,
        "isXArticle": bool(tw.get("isXArticle")),
        "isTruncated": bool(tw.get("isTruncated")),
        "metric": f"X · {_fmt_count(likes)} 赞 · {_fmt_count(retweets)} 转",
        "snippet": text[:520],
        "fullText": text[:1600] if len(text) >= 160 else "",
        "signal": likes * 1.0 + retweets * 2.5 + replies * 1.2 + (120 if tw.get("isXArticle") else 0),
        "feed_tier": "official" if tier == "T1" else ("builder" if tier == "T1_5" else "community"),
    }


def _run_playwright_search(
    queries: List[str],
    max_per_query: int = 12,
    search_tab: str = "top",
    window_days: int = 10,
) -> Dict[str, Any]:
    """Run inside the Playwright-enabled Python interpreter."""
    from playwright.sync_api import sync_playwright

    cdp_url = _detect_cdp_url()
    if not cdp_url and not X_PROFILE_DIR.exists():
        return {
            "ok": False,
            "error": "X 浏览器尚未登录（请先点击界面「登录 X」或运行 python3 x_collector.py --login 完成一次登录）",
            "items": [],
        }

    collected: List[Dict[str, Any]] = []
    seen_ids = set()
    warnings: List[str] = []

    with sync_playwright() as p:
        browser = None
        context = None
        close_context = False
        try:
            if cdp_url:
                browser = p.chromium.connect_over_cdp(cdp_url)
                context = browser.contexts[0] if browser.contexts else browser.new_context()
            else:
                X_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
                try:
                    context = p.chromium.launch_persistent_context(
                        user_data_dir=str(X_PROFILE_DIR),
                        channel="chrome",
                        headless=True,
                        viewport={"width": 1280, "height": 900},
                        args=["--disable-blink-features=AutomationControlled"],
                    )
                    close_context = True
                except Exception as launch_err:
                    err_s = str(launch_err)
                    if "ProcessSingleton" in err_s or "SingletonLock" in err_s:
                        return {
                            "ok": False,
                            "error": "X 登录窗口 Chrome 仍在运行并占用配置目录，请先完全退出（⌘Q）刚才弹出的 X 登录 Chrome 后重试",
                            "items": [],
                        }
                    return {"ok": False, "error": f"启动 Chrome 失败: {err_s[:180]}", "items": []}

            page = context.new_page()
            page.set_default_timeout(15000)

            from datetime import timedelta as _td
            since_ymd = (datetime.now() - _td(days=max(1, int(window_days or 10)))).strftime("%Y-%m-%d")

            for raw_q in queries[:3]:
                words = [w for w in re.split(r"\s+", (raw_q or "").strip()) if w]
                # Keep up to 5 terms so key qualifiers like "China AI models US" stay intact
                q = " ".join(words[:5]) if len(words) > 5 else " ".join(words)
                if not q:
                    continue
                q_clean = f"{q} since:{since_ymd} -filter:replies -filter:retweets"
                f_param = "live" if search_tab == "live" else "top"
                url = f"https://x.com/search?q={urllib.parse.quote(q_clean, safe=':')}&src=typed_query&f={f_param}"
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(3000)
                except Exception as e:
                    warnings.append(f"打开 X 搜索失败 ({q}): {e}")
                    continue

                cur_url = (page.url or "").lower()
                if "/i/flow/login" in cur_url or "/login" in cur_url:
                    return {
                        "ok": False,
                        "error": "X 登录态已失效或尚未登录，请先点击「登录 X」完成登录后再试",
                        "items": [],
                    }

                body_text = ""
                try:
                    body_text = (page.inner_text("body") or "")[:1200].lower()
                except Exception:
                    pass
                if any(k in body_text for k in ("your account is suspended", "account is suspended", "account has been locked", "account is locked", "账号已被冻结", "账户已被冻结")):
                    return {
                        "ok": False,
                        "error": "当前 Chrome 登录的 X 账号已被平台冻结（suspended），无法执行 X 搜索。请先申诉或切换账号；采集时可先取消勾选 X 渠道。",
                        "items": [],
                    }
                if any(k in body_text for k in ("verify you are human", "arkose", "suspicious activity", "confirm your identity")):
                    return {
                        "ok": False,
                        "error": "X 触发了人机校验/安全验证，已按安全规则立即停止，请手动在浏览器验证后再试",
                        "items": [],
                    }

                # Wait briefly for tweets to render, then scroll twice to gather top posts
                try:
                    page.wait_for_selector('article[data-testid="tweet"]', timeout=12000)
                except Exception:
                    warnings.append(f"查询 '{q}' 未渲染出推文（可能无结果或需重新登录 X）")
                    continue

                q_count = 0
                for _ in range(3):
                    # Expand inline non-navigating "Show more" buttons inside tweets before extracting
                    try:
                        page.evaluate("""() => {
                          document.querySelectorAll('button[data-testid="tweet-text-show-more-link"]').forEach(b => {
                            try { b.click(); } catch (e) {}
                          });
                        }""")
                        page.wait_for_timeout(350)
                    except Exception:
                        pass
                    rows = page.evaluate(TWEET_EXTRACT_JS) or []
                    for tw in rows:
                        tid = tw.get("tweetId")
                        if not tid or tid in seen_ids:
                            continue
                        if not (tw.get("text") or "").strip() and not tw.get("hasPhoto") and not tw.get("hasVideo"):
                            continue
                        seen_ids.add(tid)
                        collected.append(_to_candidate(tw))
                        q_count += 1
                        if q_count >= max_per_query:
                            break
                    if q_count >= max_per_query:
                        break
                    page.mouse.wheel(0, 1400)
                    page.wait_for_timeout(1200)

            # Expand top truncated high-engagement tweets / X Articles in a quick detail pass (budget 18s)
            expand_targets = sorted(
                [
                    it for it in collected
                    if (it.get("isTruncated") or it.get("isXArticle") or len(it.get("snippet") or "") < 180)
                    and (int(it.get("likes") or 0) >= 20 or int(it.get("retweets") or 0) >= 5 or it.get("isXArticle"))
                ],
                key=lambda x: float(x.get("signal") or 0),
                reverse=True,
            )[:5]
            exp_start = time.monotonic()
            for it in expand_targets:
                if time.monotonic() - exp_start > 18.0:
                    break
                try:
                    page.goto(it["url"], wait_until="domcontentloaded", timeout=8000)
                    page.wait_for_timeout(1500)
                    full_txt = page.evaluate("""() => {
                      const art = document.querySelector('[data-testid="twitterArticleRichTextView"]');
                      if (art && art.innerText && art.innerText.trim().length > 120) {
                        return art.innerText.trim().slice(0, 2200);
                      }
                      const texts = Array.from(document.querySelectorAll('article[data-testid="tweet"] [data-testid="tweetText"]'))
                        .slice(0, 3)
                        .map(el => (el.innerText || '').trim())
                        .filter(Boolean);
                      return texts.join('\\n\\n').slice(0, 2000);
                    }""") or ""
                    full_txt = full_txt.strip()
                    if len(full_txt) > len(it.get("snippet") or ""):
                        it["fullText"] = full_txt
                        it["snippet"] = re.sub(r"\s+", " ", full_txt)[:520]
                        it["isTruncated"] = False
                except Exception:
                    continue

            try:
                page.close()
            except Exception:
                pass
        finally:
            if close_context and context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            elif browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass

    return {"ok": True, "items": collected, "warnings": warnings}


def open_x_login_window() -> Dict[str, Any]:
    """Local browser X scraper is disabled for account safety."""
    return {
        "ok": False,
        "disabled": True,
        "message": "本机 Chrome X 爬虫已关闭（防止 X 账号再次触发风控冻结），请使用 Tavily 免费额度安全检索。",
    }


def _run_login_interactive() -> int:
    from playwright.sync_api import sync_playwright

    X_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(X_PROFILE_DIR),
            channel="chrome",
            headless=False,
            viewport={"width": 1280, "height": 860},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--remote-debugging-port=9229",
            ],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://x.com/home", wait_until="domcontentloaded")
        print("Chrome opened for X login. Sign in and close the browser window when done.", flush=True)
        try:
            while len(context.pages) > 0:
                time.sleep(0.5)
        except Exception:
            pass
        try:
            context.close()
        except Exception:
            pass
    return 0


def fetch_x_tweets(
    queries: List[str],
    window_days: int,
    log: Callable[[str], None],
    search_tab: str = "top",
    errors_out: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Local Playwright X scraper is disabled; X searches now go through tavily_collector."""
    msg = "本机 Chrome X 爬虫已关闭，请改用 Tavily 安全检索。"
    log(f"[X] {msg}")
    if errors_out is not None:
        errors_out.append(msg)
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description="Local-browser X collector")
    parser.add_argument("--login", action="store_true", help="Open visible Chrome to sign in to X")
    parser.add_argument("--status", action="store_true", help="Print X session status JSON")
    parser.add_argument("--search", type=str, help="JSON list of search queries")
    parser.add_argument("--tab", type=str, default="top", choices=["top", "live"])
    parser.add_argument("--window-days", type=int, default=10)
    args = parser.parse_args()

    if args.status:
        print(json.dumps(get_x_status(), ensure_ascii=False))
        return 0
    if LOCAL_X_DISABLED:
        print(json.dumps({"ok": False, "disabled": True, "error": "本机 Chrome X 爬虫已停用（防止账号风控），请改用 Tavily 检索。"}, ensure_ascii=False))
        return 1
    if args.login:
        return _run_login_interactive()
    if args.search:
        qs = json.loads(args.search)
        res = _run_playwright_search(qs, search_tab=args.tab, window_days=args.window_days)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
