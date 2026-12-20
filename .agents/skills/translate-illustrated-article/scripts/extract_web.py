#!/usr/bin/env python3
"""Lightweight local web article extractor using stdlib + BeautifulSoup (no third-party APIs)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString, Tag

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

SKIP_IMG_PATTERNS = (
    "profile_images",
    "emoji",
    "twemoji",
    "gravatar.com/avatar",
    "/avatar",
    "pixel.gif",
    "1x1",
    "doubleclick.net",
    "googlesyndication",
    "scorecardresearch",
    "facebook.com/tr",
)


def fetch_html(url: str, timeout: int = 25) -> tuple[str, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        charset = resp.headers.get_content_charset() or "utf-8"
        raw = resp.read()
    try:
        return raw.decode(charset, errors="replace"), final_url
    except LookupError:
        return raw.decode("utf-8", errors="replace"), final_url


def clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def inline_md(node: Tag | NavigableString, base_url: str) -> str:
    if isinstance(node, NavigableString):
        return str(node)
    name = (node.name or "").lower()
    if name in {"script", "style", "noscript", "svg"}:
        return ""
    if name == "br":
        return "  \n"
    if name == "code":
        txt = node.get_text()
        return f"`{txt}`" if txt else ""
    inner = "".join(inline_md(c, base_url) for c in node.children)
    if name in {"strong", "b"}:
        s = inner.strip()
        return f"**{s}**" if s else ""
    if name in {"em", "i"}:
        s = inner.strip()
        return f"*{s}*" if s else ""
    if name == "a":
        href = (node.get("href") or "").strip()
        label = clean_ws(inner)
        if not label:
            return ""
        if href:
            if href.startswith("#") and len(href) > 1:
                return f"[{label}]({href})"
            if not href.startswith("javascript:"):
                return f"[{label}]({urljoin(base_url, href)})"
        return label
    return inner


def pick_best_img_url(img: Tag, base_url: str) -> str:
    for attr in ("data-srcset", "srcset"):
        srcset = (img.get(attr) or "").strip()
        if srcset:
            candidates: list[tuple[int, str]] = []
            for part in srcset.split(","):
                tokens = part.strip().split()
                if not tokens:
                    continue
                u = tokens[0]
                score = 0
                if len(tokens) > 1:
                    m = re.match(r"^(\d+)w$", tokens[1])
                    if m:
                        score = int(m.group(1))
                    else:
                        mx = re.match(r"^(\d+(?:\.\d+)?)x$", tokens[1])
                        if mx:
                            score = int(float(mx.group(1)) * 1000)
                candidates.append((score, u))
            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                return urljoin(base_url, candidates[0][1])

    for attr in ("data-src", "data-original", "data-lazy-src", "src"):
        val = (img.get(attr) or "").strip()
        if val and not val.startswith("data:"):
            return urljoin(base_url, val)
    return ""


def is_decorative_img(img: Tag, url: str) -> bool:
    if not url or url.startswith("data:"):
        return True
    low = url.lower()
    if any(p in low for p in SKIP_IMG_PATTERNS):
        return True
    for dim_attr in ("width", "height"):
        raw = str(img.get(dim_attr) or "").strip().rstrip("px")
        if raw.isdigit() and int(raw) <= 24:
            return True
    role = (img.get("role") or "").lower()
    if role == "presentation":
        return True
    return False


def extract_metadata(soup: BeautifulSoup) -> dict[str, str]:
    meta: dict[str, str] = {"title": "", "author": "", "author_url": "", "published_at": ""}

    def get_meta(*keys: str) -> str:
        for k in keys:
            tag = soup.find("meta", attrs={"property": k}) or soup.find("meta", attrs={"name": k})
            if tag and tag.get("content"):
                return clean_ws(str(tag["content"]))
        return ""

    # JSON-LD fallback
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or "")
        except Exception:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            t = str(item.get("@type") or "")
            if any(k in t for k in ("Article", "BlogPosting", "NewsArticle")):
                meta["title"] = meta["title"] or clean_ws(str(item.get("headline") or item.get("name") or ""))
                meta["published_at"] = meta["published_at"] or clean_ws(str(item.get("datePublished") or ""))
                author = item.get("author")
                if isinstance(author, list) and author:
                    author = author[0]
                if isinstance(author, dict):
                    meta["author"] = meta["author"] or clean_ws(str(author.get("name") or ""))
                    meta["author_url"] = meta["author_url"] or clean_ws(str(author.get("url") or ""))
                elif isinstance(author, str):
                    meta["author"] = meta["author"] or clean_ws(author)

    meta["title"] = meta["title"] or get_meta("og:title", "twitter:title")
    if not meta["title"] and soup.title:
        meta["title"] = clean_ws(soup.title.get_text())
    meta["author"] = meta["author"] or get_meta("author", "article:author", "parsely-author")
    meta["published_at"] = meta["published_at"] or get_meta(
        "article:published_time", "og:published_time", "pubdate", "date"
    )
    if not meta["published_at"]:
        t_tag = soup.find("time")
        if t_tag:
            meta["published_at"] = clean_ws(str(t_tag.get("datetime") or t_tag.get_text()))
    if len(meta["published_at"]) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", meta["published_at"]):
        meta["published_at"] = meta["published_at"][:10]
    return meta


def pick_container(soup: BeautifulSoup) -> Tag:
    for selector in ("article", "[role='main']", "main"):
        found = soup.select(selector)
        if found:
            # Pick the one with the most text
            best = max(found, key=lambda el: len(clean_ws(el.get_text())))
            if len(clean_ws(best.get_text())) >= 150:
                return best
    return soup.body or soup


def extract_blocks(container: Tag, base_url: str, page_title: str) -> list[dict[str, Any]]:
    # Remove noisy boilerplate elements
    for noisy in container.select(
        "script, style, noscript, nav, footer, aside, form, button, .comments, #comments, .share, .newsletter"
    ):
        noisy.decompose()

    blocks: list[dict[str, Any]] = []
    img_url_to_id: dict[str, str] = {}
    img_counter = 0
    block_counter = 0
    seen_title = False

    def next_block_id() -> str:
        nonlocal block_counter
        block_counter += 1
        return f"b{block_counter:03d}"

    def add_image(img: Tag, caption: str = "") -> None:
        nonlocal img_counter
        url = pick_best_img_url(img, base_url)
        if is_decorative_img(img, url):
            return
        if url not in img_url_to_id:
            img_counter += 1
            img_url_to_id[url] = f"img{img_counter:03d}"
        link_url = ""
        parent_a = img.find_parent("a", href=True)
        if parent_a:
            raw_href = str(parent_a.get("href") or "").strip()
            if raw_href and not raw_href.startswith(("javascript:", "#")):
                link_url = urljoin(base_url, raw_href)
        entry: dict[str, Any] = {
            "id": next_block_id(),
            "type": "image",
            "asset_id": img_url_to_id[url],
            "url": url,
            "alt": clean_ws(str(img.get("alt") or "")),
            "caption": clean_ws(caption),
        }
        if link_url and link_url != url:
            entry["link_url"] = link_url
        blocks.append(entry)

    block_tags = {
        "h1", "h2", "h3", "h4", "h5", "h6",
        "p", "ul", "ol", "blockquote", "pre", "table", "figure", "img",
    }

    def walk(el: Tag) -> None:
        nonlocal seen_title
        for child in el.children:
            if not isinstance(child, Tag):
                continue
            name = (child.name or "").lower()
            if name not in block_tags:
                walk(child)
                continue

            if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                txt = clean_ws(child.get_text())
                if not txt:
                    continue
                if name == "h1" and not seen_title and page_title and txt.lower() == page_title.lower():
                    seen_title = True
                    continue
                blocks.append({"id": next_block_id(), "type": "heading", "level": int(name[1]), "text": txt})
            elif name == "p":
                # Emit any standalone images inside <p> alongside text
                imgs = child.find_all("img")
                txt = clean_ws(inline_md(child, base_url))
                if txt:
                    blocks.append({"id": next_block_id(), "type": "paragraph", "text": txt})
                for img in imgs:
                    add_image(img)
            elif name in {"ul", "ol"}:
                items = []
                for li in child.find_all("li", recursive=False):
                    t = clean_ws(inline_md(li, base_url))
                    if t:
                        items.append(t)
                if items:
                    blocks.append({"id": next_block_id(), "type": "list", "ordered": name == "ol", "items": items})
            elif name == "blockquote":
                txt = clean_ws(inline_md(child, base_url))
                if txt:
                    blocks.append({"id": next_block_id(), "type": "quote", "text": txt})
            elif name == "pre":
                code_tag = child.find("code")
                lang = ""
                if code_tag:
                    for cls in code_tag.get("class") or []:
                        if str(cls).startswith("language-"):
                            lang = str(cls)[len("language-"):]
                            break
                txt = (code_tag.get_text() if code_tag else child.get_text()).strip("\n")
                if txt.strip():
                    blocks.append({"id": next_block_id(), "type": "code", "language": lang, "text": txt})
            elif name == "table":
                headers = [clean_ws(th.get_text()) for th in child.select("thead th")]
                rows: list[list[str]] = []
                for tr in child.select("tbody tr") or child.find_all("tr"):
                    cells = [clean_ws(c.get_text()) for c in tr.find_all(["td", "th"])]
                    if not cells:
                        continue
                    if not headers and tr.find("th"):
                        headers = cells
                    else:
                        rows.append(cells)
                if headers or rows:
                    blocks.append({"id": next_block_id(), "type": "table", "headers": headers, "rows": rows})
            elif name == "figure":
                cap_tag = child.find("figcaption")
                caption = clean_ws(cap_tag.get_text()) if cap_tag else ""
                imgs = child.find_all("img")
                if imgs:
                    for i, img in enumerate(imgs):
                        add_image(img, caption if i == len(imgs) - 1 else "")
                else:
                    # Figure without img (e.g. code/quote)
                    walk(child)
            elif name == "img":
                add_image(child)

    walk(container)
    return blocks


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract a web article to source.json.")
    parser.add_argument("url", help="Public article URL")
    parser.add_argument("--out", required=True, help="Output path for source.json")
    parser.add_argument("--html-file", default="", help="Optional local HTML file instead of fetching URL")
    args = parser.parse_args()

    try:
        if args.html_file:
            html = Path(args.html_file).read_text(encoding="utf-8", errors="replace")
            final_url = args.url
        else:
            html, final_url = fetch_html(args.url)
    except urllib.error.HTTPError as e:
        print(json.dumps({"ok": False, "error": f"HTTP {e.code}", "needs_browser": True}, ensure_ascii=False))
        return 2
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e), "needs_browser": True}, ensure_ascii=False))
        return 2

    soup = BeautifulSoup(html, "html.parser")
    meta = extract_metadata(soup)
    container = pick_container(soup)
    blocks = extract_blocks(container, final_url, meta["title"])

    text_len = sum(
        len(b.get("text", ""))
        + sum(len(x) for x in b.get("items", []))
        for b in blocks
    )
    img_count = sum(1 for b in blocks if b["type"] == "image")
    needs_browser = text_len < 200 and img_count == 0

    source = {
        "schema_version": 1,
        "source_type": "web",
        "source_url": args.url,
        "final_url": final_url,
        "title": meta["title"] or "Untitled Article",
        "author": meta["author"],
        "author_handle": "",
        "author_url": meta["author_url"],
        "published_at": meta["published_at"],
        "fetched_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "fetch_method": "python_bs4",
        "completeness": "partial" if needs_browser else "complete",
        "completeness_note": "静态抓取正文过短，建议使用内置 browser 复核。" if needs_browser else "",
        "blocks": blocks,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(source, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = {
        "ok": True,
        "out": str(out_path),
        "title": source["title"],
        "blocks": len(blocks),
        "images": img_count,
        "text_chars": text_len,
        "needs_browser": needs_browser,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
