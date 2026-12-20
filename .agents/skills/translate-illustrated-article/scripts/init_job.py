#!/usr/bin/env python3
"""Initialize a job directory for translate-illustrated-article."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlparse


def classify_url(url: str) -> tuple[str, str]:
    """Return (source_type, hint_slug) for the given URL."""
    if not url or not url.strip():
        return "manual", "manual-input"

    parsed = urlparse(url.strip())
    host = (parsed.netloc or "").lower().lstrip("www.")
    path = parsed.path.rstrip("/")

    if host in {"x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com"}:
        # e.g. /user/status/1234567890 or /i/article/12345 or /user/article/12345
        if "/article/" in path or "/articles/" in path:
            parts = [p for p in path.split("/") if p]
            return "x_article", f"x-article-{parts[-1][:16]}" if parts else "x-article"
        m = re.match(r"^/([^/]+)/status/(\d+)", path)
        if m:
            user, tid = m.group(1), m.group(2)
            return "x_post", f"x-{user}-{tid[-8:]}"
        return "x_post", "x-post"

    # Generic web URL
    segs = [s for s in path.split("/") if s]
    tail = segs[-1] if segs else host.replace(".", "-")
    tail = re.sub(r"\.(html?|php|aspx?)$", "", tail, flags=re.IGNORECASE)
    return "web", tail or "article"


def slugify(text: str, max_len: int = 40) -> str:
    text = text.strip().lower()
    # Keep ASCII alphanumerics, CJK unified ideographs, and hyphens
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    if not text:
        return "article"
    return text[:max_len].rstrip("-") or "article"


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize article translation job directory.")
    parser.add_argument("url", nargs="?", default="", help="Source URL (optional for manual input)")
    parser.add_argument("--out-root", required=True, help="Root folder for translated articles")
    parser.add_argument("--title", default="", help="Optional title override for folder slug")
    parser.add_argument("--date", default="", help="Optional date override (YYYY-MM-DD)")
    args = parser.parse_args()

    url = args.url.strip()
    source_type, hint = classify_url(url)
    date_str = args.date.strip() or dt.date.today().isoformat()
    slug = slugify(args.title if args.title.strip() else hint)
    seed = url if url else f"{date_str}-{slug}-{dt.datetime.now(dt.timezone.utc).isoformat()}"
    short_id = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:6]

    out_root = Path(args.out_root).expanduser().resolve()
    leaf_name = f"{date_str}-{slug}-{short_id}"
    day_root = out_root / date_str
    legacy_dir = out_root / leaf_name
    # Store under <out_root>/YYYY-MM-DD/<YYYY-MM-DD>-<slug>-<short_id>/ (reuse legacy if still flat)
    job_dir = legacy_dir if (legacy_dir.exists() and not (day_root / leaf_name).exists()) else (day_root / leaf_name)
    reused = job_dir.exists()

    for sub in ("images", "original/images", "work", "work/candidates"):
        (job_dir / sub).mkdir(parents=True, exist_ok=True)

    job_meta_path = job_dir / "work" / "job.json"
    if not job_meta_path.exists():
        job_meta = {
            "source_url": url,
            "source_type": source_type,
            "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "job_dir": str(job_dir),
        }
        job_meta_path.write_text(json.dumps(job_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    result = {
        "job_dir": str(job_dir),
        "source_type": source_type,
        "source_url": url,
        "reused": reused,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
