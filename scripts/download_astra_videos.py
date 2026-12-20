#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Download top demo MP4 videos from flowith-ai/awesome-gpt-6.3-astra with resume & MP4 integrity verification."""

import argparse
import concurrent.futures
import json
import pathlib
import re
import subprocess
import urllib.request

PROJECTS_URL = "https://raw.githubusercontent.com/flowith-ai/awesome-gpt-6.3-astra/main/data/projects.json"
DEFAULT_OUT = pathlib.Path("/Users/wangdahong/Desktop/法律人skill/社媒AI热门文章采集/videos/awesome-gpt-6.3-astra")
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) AstraVideoDownloader/2.0"}


def sanitize_filename(name, max_len=60):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > max_len:
        name = name[:max_len].rstrip(" .")
    return name or "untitled"


def mp4_atom_check(path):
    """Return (is_complete, detail) by verifying top-level ISO BMFF/MP4 box sizes match exact file size."""
    if not path.exists():
        return (False, "missing")
    size = path.stat().st_size
    if size < 1024:
        return (False, f"too small ({size} B)")
    pos = 0
    seen_mdat = False
    try:
        with open(path, "rb") as f:
            while pos + 8 <= size:
                f.seek(pos)
                hdr = f.read(8)
                box_sz = int.from_bytes(hdr[:4], "big")
                box_type = hdr[4:8].decode("latin1", errors="replace")
                if box_sz == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        return (False, "truncated ext header")
                    box_sz = int.from_bytes(ext, "big")
                elif box_sz == 0:
                    box_sz = size - pos
                if box_sz < 8:
                    return (False, f"invalid box {box_type} sz={box_sz}")
                if box_type == "mdat":
                    seen_mdat = True
                pos += box_sz
    except OSError as e:
        return (False, str(e))
    if pos == size and seen_mdat:
        return (True, "exact")
    return (False, f"expected={pos} actual={size}")


def load_projects(cache_path):
    if cache_path.exists() and cache_path.stat().st_size > 10000:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    else:
        req = urllib.request.Request(PROJECTS_URL, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(raw, encoding="utf-8")
        data = json.loads(raw)
    if isinstance(data, dict):
        return data.get("projects", data.get("items", []))
    return data


def download_one(idx, item, out_dir):
    mp4_url = (item.get("media") or {}).get("mp4")
    if not mp4_url:
        return (idx, False, "no mp4 url", None, 0)

    title_obj = item.get("title") or {}
    zh_title = title_obj.get("zh") or title_obj.get("en") or item.get("id", f"video-{idx}")
    handle = (item.get("x") or {}).get("handle") or "unknown"
    safe_title = sanitize_filename(zh_title, max_len=48)
    safe_handle = sanitize_filename(handle, max_len=24)
    filename = f"{idx:02d}_{safe_title}_{safe_handle}.mp4"
    dest = out_dir / filename
    part = out_dir / (filename + ".part")

    # Skip only if existing file passes strict MP4 atom integrity check
    ok_existing, _ = mp4_atom_check(dest)
    if ok_existing:
        return (idx, True, "verified (exists)", dest, dest.stat().st_size)

    # If dest exists but is truncated, move it to .part so curl -C - can resume from where it stopped
    if dest.exists() and not part.exists():
        dest.rename(part)

    last_err = ""
    for attempt in range(1, 7):
        cmd = [
            "curl",
            "-sS",
            "-L",
            "-C", "-",
            "--fail",
            "--connect-timeout", "20",
            "--speed-limit", "8192",
            "--speed-time", "30",
            "--retry", "3",
            "--retry-delay", "3",
            "-A", HEADERS["User-Agent"],
            "-o", str(part),
            mp4_url,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        ok_part, detail = mp4_atom_check(part)
        if ok_part:
            part.rename(dest)
            return (idx, True, f"downloaded (verified, try {attempt})", dest, dest.stat().st_size)
        last_err = f"try {attempt}: {detail} / rc={res.returncode} {res.stderr.strip()[:120]}"

    return (idx, False, last_err, dest, part.stat().st_size if part.exists() else 0)


def main():
    parser = argparse.ArgumentParser(description="Download demo MP4s from awesome-gpt-6.3-astra with integrity verification")
    parser.add_argument("--top", type=int, default=20, help="Number of top videos to download")
    parser.add_argument("--category", type=str, default="", help="Optional category filter (e.g. 3d, games, official, av)")
    parser.add_argument("--out", type=str, default=str(DEFAULT_OUT), help="Output directory")
    parser.add_argument("--workers", type=int, default=3, help="Concurrent downloads")
    args = parser.parse_args()

    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_path = out_dir / "_projects_cache.json"

    items = load_projects(cache_path)
    items = [x for x in items if (x.get("media") or {}).get("mp4")]
    if args.category:
        items = [x for x in items if (x.get("category") or "").lower() == args.category.lower()]

    items.sort(key=lambda x: (x.get("rank") if isinstance(x.get("rank"), int) else 999999, -(x.get("stats") or {}).get("likes", 0)))
    selected = items[: args.top]
    print(f"Checking/downloading {len(selected)} videos -> {out_dir}")

    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(download_one, i, it, out_dir): (i, it) for i, it in enumerate(selected, 1)}
        for fut in concurrent.futures.as_completed(futs):
            idx, ok, msg, dest, sz = fut.result()
            results[idx] = (ok, msg, dest, sz)
            mb = sz / 1024 / 1024
            print(f"[{idx:02d}/{len(selected)}] {'OK' if ok else 'FAIL'} ({mb:6.2f} MB) {msg} -> {dest.name if dest else ''}", flush=True)

    lines = [
        f"# Awesome GPT-6.3 Astra 热门演示视频 Top {len(selected)}",
        "",
        "来源：[flowith-ai/awesome-gpt-6.3-astra](https://github.com/flowith-ai/awesome-gpt-6.3-astra)（全部通过 MP4 原子完整性校验）",
        "",
        "| # | 文件名 | 分类 | 作者 | 点赞 | 浏览 | 时长 | 大小 | 原帖 |",
        "| :-: | :--- | :--- | :--- | --: | --: | --: | --: | :--- |",
    ]
    total_bytes = 0
    ok_count = 0
    for idx, it in enumerate(selected, 1):
        ok, msg, dest, sz = results[idx]
        if ok:
            ok_count += 1
            total_bytes += sz
        stats = it.get("stats") or {}
        vid = it.get("video") or {}
        x_info = it.get("x") or {}
        fname = dest.name if dest and ok else f"失败 ({msg})"
        sec = f"{vid.get('seconds', 0):.0f}s" if vid.get("seconds") else "--"
        mb = f"{sz/1024/1024:.1f} MB" if ok else "--"
        lines.append(
            f"| {idx:02d} | {fname} | `{it.get('category','')}` | {x_info.get('handle','')} | "
            f"{stats.get('likes',0):,} | {stats.get('views',0):,} | {sec} | {mb} | [X 原帖]({x_info.get('url','')}) |"
        )
    lines.append("")
    lines.append(f"**汇总**：完整校验通过 {ok_count} / {len(selected)} 条，总计 {total_bytes/1024/1024:.1f} MB。")
    (out_dir / "INDEX.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\nDONE: {ok_count}/{len(selected)} verified complete, total {total_bytes/1024/1024:.1f} MB.")


if __name__ == "__main__":
    main()
