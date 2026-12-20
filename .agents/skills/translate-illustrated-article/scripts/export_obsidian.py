#!/usr/bin/env python3
"""Export a rendered translated article into the Obsidian daily folder layout."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
from pathlib import Path
from urllib.parse import quote

DEFAULT_OBSIDIAN_ROOT = "/Users/wangdahong/Desktop/obsidian_repo/学习AI/AI每日热门文章（AI整理）"
IMG_LINK_RE = re.compile(r"(!\[[^\]]*\]\()\./images/([^)]+)(\))")


def sanitize_filename(name: str, max_len: int = 80) -> str:
    cleaned = re.sub(r'[/\\:*?"<>|\r\n\t]+', "_", name.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
    if not cleaned:
        return "未命名文章"
    return cleaned[:max_len].rstrip(" ._") or "未命名文章"


def encode_md_path_segment(segment: str) -> str:
    """Keep CJK/alphanumerics readable while escaping spaces and Markdown-sensitive URI chars."""
    out = []
    for ch in segment:
        if ch in " #%?()[]<>\"'\\":
            out.append(quote(ch, safe=""))
        else:
            out.append(ch)
    return "".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Export translated article to Obsidian daily folder.")
    parser.add_argument("job_dir", help="Job directory containing article.zh.md and images/")
    parser.add_argument("--obsidian-root", default=DEFAULT_OBSIDIAN_ROOT, help="Obsidian base folder")
    parser.add_argument("--date", default="", help="Optional date folder override (YYYYMMDD)")
    parser.add_argument("--name", default="", help="Optional article filename override (without .md)")
    parser.add_argument(
        "--include-original",
        action="store_true",
        help="Also copy original/ (article.en.md + original images) into source_<name>/original/",
    )
    args = parser.parse_args()

    job_dir = Path(args.job_dir).expanduser().resolve()
    zh_md = job_dir / "article.zh.md"
    src_images = job_dir / "images"

    if not zh_md.is_file():
        print(json.dumps({"ok": False, "error": f"Missing {zh_md}"}, ensure_ascii=False))
        return 1

    title = args.name.strip()
    if not title:
        tr_path = job_dir / "work" / "translated.json"
        sr_path = job_dir / "work" / "source.json"
        if tr_path.is_file():
            title = str(json.loads(tr_path.read_text(encoding="utf-8")).get("title_zh") or "").strip()
        if not title and sr_path.is_file():
            title = str(json.loads(sr_path.read_text(encoding="utf-8")).get("title") or "").strip()
        if not title:
            title = job_dir.name

    safe_name = sanitize_filename(title)
    date_folder = args.date.strip() or dt.date.today().strftime("%Y%m%d")

    obs_root = Path(args.obsidian_root).expanduser().resolve()
    day_dir = obs_root / date_folder
    source_dir_name = f"source_{safe_name}"
    source_dir = day_dir / source_dir_name

    day_dir.mkdir(parents=True, exist_ok=True)
    if source_dir.exists():
        shutil.rmtree(source_dir)
    source_dir.mkdir(parents=True, exist_ok=True)

    copied = 0
    if src_images.is_dir():
        for item in sorted(src_images.iterdir()):
            if item.is_file():
                shutil.copy2(item, source_dir / item.name)
                copied += 1

    if args.include_original and (job_dir / "original").is_dir():
        shutil.copytree(job_dir / "original", source_dir / "original", dirs_exist_ok=True)

    encoded_dir = encode_md_path_segment(source_dir_name)
    content = zh_md.read_text(encoding="utf-8")
    rewritten = IMG_LINK_RE.sub(
        lambda m: f"{m.group(1)}./{encoded_dir}/{encode_md_path_segment(m.group(2))}{m.group(3)}",
        content,
    )

    dest_md = day_dir / f"{safe_name}.md"
    dest_md.write_text(rewritten, encoding="utf-8")

    # Verify every rewritten local image link exists
    missing: list[str] = []
    for m in IMG_LINK_RE.finditer(content):
        if not (source_dir / m.group(2)).is_file():
            missing.append(m.group(2))

    result = {
        "ok": len(missing) == 0,
        "md_path": str(dest_md),
        "source_dir": str(source_dir),
        "copied_images": copied,
        "missing_images": missing,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
