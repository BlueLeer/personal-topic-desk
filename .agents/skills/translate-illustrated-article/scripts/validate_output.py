#!/usr/bin/env python3
"""Deterministic validator for translate-illustrated-article outputs."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

IMG_LINK_RE = re.compile(r"!\[[^\]]*\]\((\./images/[^)]+)\)")


def load_json(path: Path, errors: list[str]) -> Any:
    if not path.is_file():
        errors.append(f"Missing required file: {path}")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        errors.append(f"Invalid JSON in {path}: {e}")
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate translated article output.")
    parser.add_argument("job_dir", help="Job directory created by init_job.py")
    args = parser.parse_args()

    job_dir = Path(args.job_dir).expanduser().resolve()
    errors: list[str] = []
    warnings: list[str] = []

    source = load_json(job_dir / "work" / "source.json", errors)
    translated = load_json(job_dir / "work" / "translated.json", errors)
    assets_data = load_json(job_dir / "work" / "assets.json", errors)

    if source is None or translated is None or assets_data is None:
        print(json.dumps({"ok": False, "errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
        return 1

    # 1. Check block ID alignment
    src_blocks = source.get("blocks", [])
    tr_blocks = translated.get("blocks", [])
    src_ids = [b.get("id") for b in src_blocks]
    tr_ids = [b.get("id") for b in tr_blocks]

    if len(set(src_ids)) != len(src_ids):
        errors.append("Duplicate block IDs found in source.json")
    if len(set(tr_ids)) != len(tr_ids):
        errors.append("Duplicate block IDs found in translated.json")

    missing_in_tr = [i for i in src_ids if i not in set(tr_ids)]
    extra_in_tr = [i for i in tr_ids if i not in set(src_ids)]
    if missing_in_tr:
        errors.append(f"Blocks missing in translated.json: {missing_in_tr}")
    if extra_in_tr:
        errors.append(f"Extra unknown blocks in translated.json: {extra_in_tr}")

    # 2. Check assets status & coverage
    assets = {a["asset_id"]: a for a in assets_data.get("assets", [])}
    valid_statuses = {"original", "translated", "fallback", "failed"}
    counts = {"original": 0, "translated": 0, "fallback": 0, "failed": 0, "other": 0}

    for aid, asset in assets.items():
        st = asset.get("status", "")
        if st not in valid_statuses:
            errors.append(f"Asset {aid} has unresolved/invalid status: {st!r}")
            counts["other"] += 1
        else:
            counts[st] += 1

        if st == "translated":
            tf = asset.get("translated_file", "")
            if not tf:
                errors.append(f"Asset {aid} is marked translated but translated_file is empty")
            else:
                p = Path(tf) if Path(tf).is_absolute() else job_dir / tf
                if not p.is_file() or p.stat().st_size == 0:
                    errors.append(f"Asset {aid} translated_file missing or empty: {p}")
            if asset.get("qa_status") != "pass":
                warnings.append(f"Asset {aid} is marked translated without qa_status='pass'")

        if st == "fallback":
            if not (asset.get("fallback_note_md") or "").strip():
                warnings.append(f"Asset {aid} is fallback without fallback_note_md")

    for sb in src_blocks:
        if sb.get("type") == "image":
            aid = sb.get("asset_id")
            if aid not in assets:
                errors.append(f"Image block {sb.get('id')} references unknown asset_id: {aid}")

    # 3. Check rendered Markdown & image links
    for rel_md, base_dir in (("article.zh.md", job_dir), ("original/article.en.md", job_dir / "original")):
        md_path = job_dir / rel_md
        if not md_path.is_file():
            errors.append(f"Missing rendered Markdown: {rel_md}")
            continue
        text = md_path.read_text(encoding="utf-8")
        if not text.strip():
            errors.append(f"Empty rendered Markdown: {rel_md}")
        for match in IMG_LINK_RE.findall(text):
            target = (base_dir / match).resolve()
            if not target.is_file() or target.stat().st_size == 0:
                errors.append(f"Broken image link in {rel_md}: {match}")

    # 4. Check QA report presence
    if not (job_dir / "work" / "qa-report.md").is_file():
        warnings.append("Missing work/qa-report.md")

    # 5. Completeness flag
    article_status = source.get("completeness", "complete")
    if article_status == "complete" and (counts["fallback"] > 0 or counts["failed"] > 0):
        article_status = "partial"

    ok = len(errors) == 0
    print(
        json.dumps(
            {
                "ok": ok,
                "article_status": article_status,
                "blocks": len(src_blocks),
                "image_counts": counts,
                "errors": errors,
                "warnings": warnings,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
