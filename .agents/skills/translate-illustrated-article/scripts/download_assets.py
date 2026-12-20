#!/usr/bin/env python3
"""Download and validate original images referenced in work/source.json."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import subprocess
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def detect_image_type(data: bytes) -> tuple[str | None, bool]:
    """Return (ext, is_animated) by inspecting magic bytes."""
    if len(data) < 12:
        return None, False
    if data[:3] == b"\xff\xd8\xff":
        return "jpg", False
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", b"acTL" in data[:4096]
    if data[:6] in (b"GIF87a", b"GIF89a"):
        # Count Graphic Control Extension blocks as a quick animation indicator
        frames = data.count(b"\x21\xf9\x04")
        return "gif", frames > 1
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", b"ANIM" in data[:4096]
    if data[:2] == b"BM":
        return "bmp", False
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff", False
    if data[4:8] == b"ftyp" and any(b in data[8:16] for b in (b"avif", b"avis", b"heic", b"heix")):
        return "avif" if b"avi" in data[8:16] else "heic", b"avis" in data[8:16]
    head = data[:512].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
        return "svg", False
    return None, False


def get_dimensions_bytes(data: bytes) -> tuple[int | None, int | None]:
    """Parse image width/height directly from file headers (PNG/JPEG/GIF/WebP/BMP)."""
    n = len(data)
    if n < 10:
        return None, None
    # PNG
    if data[:8] == b"\x89PNG\r\n\x1a\n" and n >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return int(w), int(h)
    # GIF
    if data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        return int(w), int(h)
    # BMP
    if data[:2] == b"BM" and n >= 26:
        w, h = struct.unpack("<ii", data[18:26])
        return abs(int(w)), abs(int(h))
    # WebP
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and n >= 30:
        chunk = data[12:16]
        if chunk == b"VP8X":
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return w, h
        if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
        if chunk == b"VP8L" and data[20] == 0x2F:
            bits = struct.unpack("<I", data[21:25])[0]
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    # JPEG
    if data[:2] == b"\xff\xd8":
        i = 2
        sof_markers = {
            0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
        }
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i:i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in sof_markers and seg_len >= 7:
                h, w = struct.unpack(">HH", data[i + 3:i + 7])
                return int(w), int(h)
            i += seg_len
    return None, None


def get_dimensions(path: Path, data: bytes | None = None) -> tuple[int | None, int | None]:
    if path.suffix.lower() == ".svg":
        return None, None
    if data is None:
        try:
            with path.open("rb") as f:
                data = f.read(65536)
        except Exception:
            data = b""
    w, h = get_dimensions_bytes(data)
    if w and h:
        return w, h
    # Fallback to macOS sips for uncommon formats (e.g. TIFF/HEIC/AVIF)
    try:
        out = subprocess.check_output(
            ["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
        mw = re.search(r"pixelWidth:\s*(\d+)", out)
        mh = re.search(r"pixelHeight:\s*(\d+)", out)
        if mw and mh:
            return int(mw.group(1)), int(mh.group(2))
    except Exception:
        pass
    return None, None


def candidate_urls(url: str) -> list[str]:
    """For X media URLs, try name=orig first, then name=large, then raw URL."""
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    if "pbs.twimg.com" in host and "/media/" in parsed.path:
        qs = dict(parse_qsl(parsed.query, keep_blank_values=True))
        urls: list[str] = []
        for size in ("orig", "large"):
            q = dict(qs)
            q["name"] = size
            urls.append(urlunparse(parsed._replace(query=urlencode(q))))
        if url not in urls:
            urls.append(url)
        return urls
    return [url]


def fetch_bytes(url: str, referer: str = "", timeout: int = 30) -> tuple[bytes | None, str, str]:
    headers = {"User-Agent": USER_AGENT, "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
    if referer:
        headers["Referer"] = referer
    last_err = ""
    for cand in candidate_urls(url):
        try:
            req = urllib.request.Request(cand, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            ext, _ = detect_image_type(data)
            if ext:
                return data, cand, ""
            last_err = f"Non-image response from {cand}"
        except Exception as e:
            last_err = f"{cand}: {e}"
    return None, url, last_err


def main() -> int:
    parser = argparse.ArgumentParser(description="Download original images from source.json.")
    parser.add_argument("job_dir", help="Job directory created by init_job.py")
    args = parser.parse_args()

    job_dir = Path(args.job_dir).expanduser().resolve()
    source_path = job_dir / "work" / "source.json"
    assets_path = job_dir / "work" / "assets.json"
    orig_dir = job_dir / "original" / "images"
    orig_dir.mkdir(parents=True, exist_ok=True)

    source = json.loads(source_path.read_text(encoding="utf-8"))
    referer = source.get("source_url", "")

    existing_map: dict[str, dict[str, Any]] = {}
    if assets_path.exists():
        old = json.loads(assets_path.read_text(encoding="utf-8"))
        for a in old.get("assets", []):
            existing_map[a["asset_id"]] = a

    # Collect unique asset_ids in order of appearance
    ordered_assets: dict[str, dict[str, Any]] = {}
    for block in source.get("blocks", []):
        if block.get("type") != "image":
            continue
        aid = block.get("asset_id")
        if not aid:
            continue
        if aid not in ordered_assets:
            ordered_assets[aid] = {
                "asset_id": aid,
                "url": block.get("url", ""),
                "block_ids": [block["id"]],
                "source_alt": block.get("alt", ""),
                "source_caption": block.get("caption", ""),
            }
        else:
            ordered_assets[aid]["block_ids"].append(block["id"])

    sha_to_file: dict[str, str] = {}
    final_assets: list[dict[str, Any]] = []
    stats = {"total": 0, "downloaded": 0, "reused": 0, "deduped": 0, "failed": 0}

    for aid, info in ordered_assets.items():
        stats["total"] += 1
        prev = existing_map.get(aid, {})
        record: dict[str, Any] = {
            "asset_id": aid,
            "source_url": info["url"],
            "downloaded_url": prev.get("downloaded_url", ""),
            "block_ids": info["block_ids"],
            "original_file": prev.get("original_file", ""),
            "sha256": prev.get("sha256", ""),
            "ext": prev.get("ext", ""),
            "bytes": prev.get("bytes", 0),
            "width": prev.get("width"),
            "height": prev.get("height"),
            "aspect_ratio": prev.get("aspect_ratio"),
            "is_animated": prev.get("is_animated", False),
            "category": prev.get("category", ""),
            "route": prev.get("route", ""),
            "status": prev.get("status", "pending"),
            "extracted_texts": prev.get("extracted_texts", []),
            "keep_english": prev.get("keep_english", []),
            "translated_file": prev.get("translated_file", ""),
            "attempts": prev.get("attempts", 0),
            "qa_status": prev.get("qa_status", ""),
            "qa_issues": prev.get("qa_issues", []),
            "fallback_reason": prev.get("fallback_reason", ""),
            "fallback_note_md": prev.get("fallback_note_md", ""),
            "error": "",
        }

        existing_file = orig_dir / record["original_file"] if record["original_file"] else None
        if existing_file and existing_file.is_file() and existing_file.stat().st_size > 0:
            if record["sha256"]:
                sha_to_file[record["sha256"]] = record["original_file"]
            if not record["width"] or not record["height"]:
                w, h = get_dimensions(existing_file)
                record["width"] = w
                record["height"] = h
                if w and h:
                    record["aspect_ratio"] = round(h / w, 2)
            stats["reused"] += 1
            final_assets.append(record)
            continue

        if not info["url"]:
            record["status"] = "failed"
            record["error"] = "Missing image URL"
            stats["failed"] += 1
            final_assets.append(record)
            continue

        data, used_url, err = fetch_bytes(info["url"], referer=referer)
        if data is None:
            record["status"] = "failed"
            record["error"] = err
            stats["failed"] += 1
            final_assets.append(record)
            continue

        ext, is_animated = detect_image_type(data)
        sha = hashlib.sha256(data).hexdigest()
        record["downloaded_url"] = used_url
        record["sha256"] = sha
        record["ext"] = ext or "bin"
        record["bytes"] = len(data)
        record["is_animated"] = is_animated

        if sha in sha_to_file:
            record["original_file"] = sha_to_file[sha]
            stats["deduped"] += 1
        else:
            fname = f"{aid}.{record['ext']}"
            out_file = orig_dir / fname
            out_file.write_bytes(data)
            sha_to_file[sha] = fname
            record["original_file"] = fname
            stats["downloaded"] += 1

        w, h = get_dimensions(orig_dir / record["original_file"], data=data)
        record["width"] = w
        record["height"] = h
        if w and h:
            record["aspect_ratio"] = round(h / w, 2)

        if is_animated or ext == "gif":
            record["category"] = record["category"] or "gif_or_video"
            record["route"] = record["route"] or "skip"
            record["status"] = "original"

        final_assets.append(record)

    payload = {"schema_version": 1, "assets": final_assets}
    assets_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "assets_path": str(assets_path), "stats": stats}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
