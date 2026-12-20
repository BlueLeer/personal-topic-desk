#!/usr/bin/env python3
"""Render article.zh.md and original/article.en.md, and sync final ./images/."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
from pathlib import Path
from typing import Any


def yaml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()
    return f'"{escaped}"'


def render_table(headers: list[str], rows: list[list[str]]) -> str:
    if not headers and rows:
        headers = [""] * len(rows[0])
    cols = max(len(headers), max((len(r) for r in rows), default=0))
    if cols == 0:
        return ""
    h = (headers + [""] * cols)[:cols]
    lines = [
        "| " + " | ".join(str(c).replace("|", "\\|") for c in h) + " |",
        "| " + " | ".join("---" for _ in h) + " |",
    ]
    for r in rows:
        rr = (r + [""] * cols)[:cols]
        lines.append("| " + " | ".join(str(c).replace("|", "\\|") for c in rr) + " |")
    return "\n".join(lines)


def quote_markdown(text: str) -> str:
    return "\n".join(f"> {line}" if line.strip() else ">" for line in text.strip().splitlines())


def fence_code(text: str, lang: str = "") -> str:
    """Choose a backtick fence strictly longer than any backtick run inside `text`."""
    body = str(text or "")
    max_run = 0
    cur = 0
    for ch in body:
        if ch == "`":
            cur += 1
            if cur > max_run:
                max_run = cur
        else:
            cur = 0
    fence = "`" * max(3, max_run + 1)
    return f"{fence}{lang}\n{body}\n{fence}"


def render_list_items(items: list[Any], ordered: bool = False, indent: int = 0) -> list[str]:
    out: list[str] = []
    pad = "  " * indent
    for idx, item in enumerate(items, 1):
        prefix = f"{idx}. " if ordered else "- "
        if isinstance(item, dict):
            txt = str(item.get("text") or "").strip()
            if txt:
                out.append(f"{pad}{prefix}{txt}")
            children = item.get("children") or []
            if children:
                out.extend(render_list_items(children, ordered=bool(item.get("ordered", False)), indent=indent + 1))
        else:
            out.append(f"{pad}{prefix}{item}")
    return out


def render_annotations(annotations: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for ann in annotations or []:
        if not isinstance(ann, dict):
            continue
        kind = str(ann.get("kind") or "").strip()
        title = str(ann.get("title") or ("字幕中译" if kind == "subtitle_translation" else "译注")).strip()
        paras = [str(p).strip() for p in (ann.get("paragraphs") or []) if str(p).strip()]
        if not paras and ann.get("text"):
            paras = [str(ann["text"]).strip()]
        if not paras:
            continue
        out.append("")
        out.append(quote_markdown(f"**{title}**\n\n" + "\n\n".join(paras)))
    return out


def resolve_final_image(job_dir: Path, asset: dict[str, Any]) -> tuple[Path | None, str]:
    """Return (source_path_to_copy, target_filename_in_images_dir)."""
    aid = asset["asset_id"]
    status = asset.get("status", "")
    orig_name = asset.get("original_file", "")
    orig_path = job_dir / "original" / "images" / orig_name if orig_name else None

    if status == "translated" and asset.get("translated_file"):
        tf = Path(asset["translated_file"])
        if not tf.is_absolute():
            tf = job_dir / tf
        if tf.is_file():
            ext = tf.suffix.lstrip(".") or asset.get("ext") or "png"
            return tf, f"{aid}-zh.{ext}"

    if orig_path and orig_path.is_file():
        ext = orig_path.suffix.lstrip(".") or asset.get("ext") or "jpg"
        return orig_path, f"{aid}-original.{ext}"

    return None, ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Render final Markdown files and sync images/.")
    parser.add_argument("job_dir", help="Job directory created by init_job.py")
    args = parser.parse_args()

    job_dir = Path(args.job_dir).expanduser().resolve()
    source = json.loads((job_dir / "work" / "source.json").read_text(encoding="utf-8"))
    translated = json.loads((job_dir / "work" / "translated.json").read_text(encoding="utf-8"))
    assets_data = json.loads((job_dir / "work" / "assets.json").read_text(encoding="utf-8"))
    assets = {a["asset_id"]: a for a in assets_data.get("assets", [])}

    # Rebuild ./images/ cleanly so it contains only final referenced images
    final_img_dir = job_dir / "images"
    if final_img_dir.exists():
        shutil.rmtree(final_img_dir)
    final_img_dir.mkdir(parents=True, exist_ok=True)

    aid_to_final_name: dict[str, str] = {}
    for aid, asset in assets.items():
        src_file, target_name = resolve_final_image(job_dir, asset)
        if src_file and target_name:
            shutil.copy2(src_file, final_img_dir / target_name)
            aid_to_final_name[aid] = target_name

    src_blocks = {b["id"]: b for b in source.get("blocks", [])}
    tr_blocks = {b["id"]: b for b in translated.get("blocks", [])}

    title_en = source.get("title") or "Untitled Article"
    title_zh = translated.get("title_zh") or title_en
    author = source.get("author") or source.get("author_handle") or ""
    author_handle = source.get("author_handle") or ""
    author_url = source.get("author_url") or ""
    source_url = source.get("source_url") or ""
    published_at = source.get("published_at") or ""
    translated_at = dt.date.today().isoformat()
    completeness = source.get("completeness") or "complete"
    completeness_note = source.get("completeness_note") or ""

    # --- Render article.zh.md ---
    zh_lines = [
        f"# {title_zh}",
        "",
    ]

    meta_parts: list[str] = []
    if author:
        disp = f"{author} ({author_handle})" if author_handle and author_handle not in author else author
        meta_parts.append(f"[{disp}]({author_url})" if author_url else disp)
    if published_at:
        meta_parts.append(published_at)
    if source_url:
        meta_parts.append(f"[查看原文]({source_url})")
    if meta_parts:
        zh_lines.append(" · ".join(meta_parts))
        zh_lines.append("")

    if completeness != "complete":
        note = completeness_note or "未能确认已获取全部内容，仅翻译已抓取部分。"
        zh_lines.append(f"> **完整性提示**：{note}")
        zh_lines.append("")

    zh_lines.append("---")
    zh_lines.append("")

    for sb in source.get("blocks", []):
        bid = sb["id"]
        tb = tr_blocks.get(bid, sb)
        btype = sb.get("type")

        if btype == "heading":
            lvl = max(1, min(6, int(sb.get("level", 2))))
            zh_lines.append(f"{'#' * lvl} {tb.get('text', '')}")
        elif btype == "paragraph":
            zh_lines.append(tb.get("text", ""))
        elif btype == "list":
            ordered = bool(sb.get("ordered", False))
            items = tb.get("items", [])
            zh_lines.extend(render_list_items(items, ordered=ordered))
        elif btype == "quote":
            zh_lines.append(quote_markdown(tb.get("text", "")))
        elif btype == "quoted_post":
            q_author = sb.get("author") or sb.get("handle") or "引用推文"
            q_handle = sb.get("handle") or ""
            q_url = sb.get("url") or ""
            header = f"**引用 {q_author}**" + (f" ({q_handle})" if q_handle and q_handle not in q_author else "")
            if q_url:
                header += f" · [原帖]({q_url})"
            zh_lines.append(quote_markdown(f"{header}\n\n{tb.get('text', '')}"))
        elif btype == "code":
            lang = sb.get("language", "")
            zh_lines.append(fence_code(tb.get("text", sb.get("text", "")), lang))
            zh_lines.extend(render_annotations(tb.get("annotations") or []))
        elif btype == "table":
            zh_lines.append(render_table(tb.get("headers", []), tb.get("rows", [])))
        elif btype == "image":
            aid = sb.get("asset_id", "")
            asset = assets.get(aid, {})
            alt = tb.get("alt") or sb.get("alt") or f"图片 {aid}"
            caption = (tb.get("caption") or "").strip()
            link_url = (sb.get("link_url") or tb.get("link_url") or "").strip()
            fname = aid_to_final_name.get(aid)
            if fname:
                img_md = f"![{alt}](./images/{fname})"
                zh_lines.append(f"[{img_md}]({link_url})" if link_url else img_md)
            else:
                zh_lines.append(f"> *[图片 {aid} 获取失败，原文链接：{sb.get('url', '')}]*")
            if caption:
                zh_lines.append("")
                zh_lines.append(f"*{caption}*")
            if asset.get("status") == "fallback":
                note_md = (asset.get("fallback_note_md") or "").strip()
                if note_md:
                    zh_lines.append("")
                    zh_lines.append(quote_markdown(f"**图中文字译注**\n\n{note_md}"))
            elif asset.get("is_animated"):
                zh_lines.append("")
                zh_lines.append("*注：此图为动图，保留原图展示。*")
        elif btype == "video":
            vurl = (sb.get("url") or "").strip()
            cap = (tb.get("caption") or sb.get("caption") or "").strip()
            if vurl:
                zh_lines.append(f"[▶ 观看原视频]({vurl})")
                if cap:
                    zh_lines.append("")
                    zh_lines.append(f"*{cap}*")
            elif cap:
                zh_lines.append(f"*{cap}*")
        elif btype == "media_embed":
            mtype = sb.get("media_type", "embed")
            murl = (sb.get("url") or "").strip()
            cap = (tb.get("caption") or sb.get("caption") or "").strip()
            if mtype == "video" and murl:
                if any(k in murl.lower() for k in ("youtube.com", "youtu.be", "bilibili.com", "vimeo.com", ".mp4", ".webm", "video.twimg.com")):
                    zh_lines.append(f"[▶ 观看原视频]({murl})")
                    if cap:
                        zh_lines.append("")
                        zh_lines.append(f"*{cap}*")
                else:
                    zh_lines.append(f"{cap}（[在原帖观看视频]({murl})）" if cap else f"[在原帖观看视频]({murl})")
            else:
                cap_text = cap or "原帖包含外嵌媒体内容。"
                link = f"（[查看原媒体]({murl})）" if murl else ""
                zh_lines.append(f"> {cap_text}{link}")
        elif btype == "thread_break":
            idx = sb.get("index", "")
            turl = sb.get("url", "")
            label = f"串推 #{idx}" if idx else "下一条"
            zh_lines.append("---")
            if turl:
                zh_lines.append("")
                zh_lines.append(f"*{label} · [原帖]({turl})*")
        zh_lines.append("")

    zh_path = job_dir / "article.zh.md"
    zh_path.write_text("\n".join(zh_lines).rstrip() + "\n", encoding="utf-8")

    # --- Render original/article.en.md ---
    en_lines = [
        f"# {title_en}",
        "",
        f"Source: {source_url}",
        "",
        "---",
        "",
    ]
    for sb in source.get("blocks", []):
        btype = sb.get("type")
        if btype == "heading":
            lvl = max(1, min(6, int(sb.get("level", 2))))
            en_lines.append(f"{'#' * lvl} {sb.get('text', '')}")
        elif btype == "paragraph":
            en_lines.append(sb.get("text", ""))
        elif btype == "list":
            ordered = bool(sb.get("ordered", False))
            for idx, item in enumerate(sb.get("items", []), 1):
                en_lines.append(f"{idx}. {item}" if ordered else f"- {item}")
        elif btype == "quote":
            en_lines.append(quote_markdown(sb.get("text", "")))
        elif btype == "quoted_post":
            en_lines.append(quote_markdown(f"**Quoted {sb.get('author', '')}**\n\n{sb.get('text', '')}"))
        elif btype == "code":
            en_lines.append(f"```{sb.get('language', '')}\n{sb.get('text', '')}\n```")
        elif btype == "table":
            en_lines.append(render_table(sb.get("headers", []), sb.get("rows", [])))
        elif btype == "image":
            aid = sb.get("asset_id", "")
            asset = assets.get(aid, {})
            orig_name = asset.get("original_file", "")
            if orig_name:
                en_lines.append(f"![{sb.get('alt') or aid}](./images/{orig_name})")
            else:
                en_lines.append(f"> *[Missing image {aid}: {sb.get('url', '')}]*")
            if sb.get("caption"):
                en_lines.append(f"*{sb['caption']}*")
        elif btype == "video":
            vurl = (sb.get("url") or "").strip()
            if vurl:
                en_lines.append(f"[▶ Watch original video]({vurl})")
            if sb.get("caption"):
                en_lines.append(f"*{sb['caption']}*")
        elif btype == "media_embed":
            en_lines.append(f"> **{sb.get('media_type', 'embed').upper()}**: {sb.get('url', '')}")
        elif btype == "thread_break":
            en_lines.append("---")
        en_lines.append("")

    en_path = job_dir / "original" / "article.en.md"
    en_path.parent.mkdir(parents=True, exist_ok=True)
    en_path.write_text("\n".join(en_lines).rstrip() + "\n", encoding="utf-8")

    print(
        json.dumps(
            {
                "ok": True,
                "zh_md": str(zh_path),
                "en_md": str(en_path),
                "final_images": len(aid_to_final_name),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
