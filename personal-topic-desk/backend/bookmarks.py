#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Persistent bookmark & learning-tag store (`backend/data/bookmarks.json`).

Design principles:
- Primary key is `storage.normalize_url(url)` so cross-topic duplicates share one bookmark state.
- Stores a clean card snapshot so deleting old date/topic archives never destroys saved learning items.
- Supports atomic multi-tag delta updates (`addTags` / `removeTags`) and global `revision` for `/api/sync`.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

import config
import storage

SCHEMA_VERSION = 1
MAX_TAG_LEN = 32

_SNAPSHOT_FIELDS = (
    "id",
    "title",
    "author",
    "handle",
    "bio",
    "date",
    "tag",
    "brief",
    "summary",
    "channels",
    "metric",
    "sourceTier",
    "sourceTierLabel",
    "score",
    "scoringMode",
    "contentType",
    "relatedSources",
    "sectionTitle",
    "ink",
)


def _default_store() -> Dict[str, Any]:
    return {"schemaVersion": SCHEMA_VERSION, "revision": 0, "bookmarks": {}}


def load_store() -> Dict[str, Any]:
    with storage._STORE_LOCK:
        config.ensure_runtime_dirs()
        if not config.BOOKMARKS_JSON.exists():
            return _default_store()
        try:
            data = json.loads(config.BOOKMARKS_JSON.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("bookmarks"), dict):
                data.setdefault("schemaVersion", SCHEMA_VERSION)
                data.setdefault("revision", 0)
                return data
        except Exception:
            pass
        return _default_store()


def save_store(store: Dict[str, Any]) -> None:
    with storage._STORE_LOCK:
        config.ensure_runtime_dirs()
        storage._atomic_write_json(config.BOOKMARKS_JSON, store)


def get_revision() -> int:
    return int(load_store().get("revision") or 0)


def _clean_tag(raw: Any) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    s = s.lstrip("#").strip()
    if not s:
        return ""
    return s[:MAX_TAG_LEN]


def _build_canonical_tag_map(store: Dict[str, Any]) -> Dict[str, str]:
    """Map lowercased tag name -> first-seen canonical display name across store."""
    canon: Dict[str, str] = {}
    for rec in store.get("bookmarks", {}).values():
        for t in rec.get("learningTags") or []:
            ct = _clean_tag(t)
            if ct and ct.lower() not in canon:
                canon[ct.lower()] = ct
    return canon


def _normalize_tag_list(tags: Any, canon: Dict[str, str]) -> List[str]:
    if not isinstance(tags, list):
        return []
    out: List[str] = []
    seen = set()
    for raw in tags:
        ct = _clean_tag(raw)
        if not ct:
            continue
        low = ct.lower()
        if low in seen:
            continue
        seen.add(low)
        display = canon.get(low, ct)
        canon.setdefault(low, display)
        out.append(display)
    return out


def _sanitize_snapshot(raw: Optional[Dict[str, Any]], url: str) -> Dict[str, Any]:
    snap: Dict[str, Any] = {}
    if isinstance(raw, dict):
        for k in _SNAPSHOT_FIELDS:
            if k in raw and raw[k] is not None:
                snap[k] = raw[k]
    snap["url"] = url
    if not isinstance(snap.get("channels"), list):
        snap["channels"] = ["Web"]
    if not isinstance(snap.get("relatedSources"), list):
        snap["relatedSources"] = []
    snap.setdefault("title", url)
    snap.setdefault("author", "未知来源")
    snap.setdefault("bio", "已收藏")
    snap.setdefault("tag", "")
    snap.setdefault("brief", "")
    snap.setdefault("summary", snap.get("brief") or "")
    snap.setdefault("metric", "")
    snap.setdefault("sectionTitle", "收藏")
    snap.setdefault("ink", "vermilion")
    return snap


def _build_live_issue_index() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Return (by_norm_url, by_item_id) maps from current issues.json."""
    by_url: Dict[str, Dict[str, Any]] = {}
    by_id: Dict[str, Dict[str, Any]] = {}
    for iss in storage.load_issues():
        for sec in iss.get("sections", []):
            sec_title = sec.get("shortTitle") or ""
            ink = sec.get("ink") or "vermilion"
            for it in sec.get("items", []):
                enriched_it = {
                    **it,
                    "sectionTitle": sec_title,
                    "ink": ink,
                    "_issueDate": iss.get("date") or "",
                    "_topicId": iss.get("topicId") or "",
                    "_topicName": iss.get("topicName") or "",
                }
                iid = str(it.get("id") or "").strip()
                if iid and iid not in by_id:
                    by_id[iid] = enriched_it
                norm = storage.normalize_url(it.get("url") or "")
                if norm and norm not in by_url:
                    by_url[norm] = enriched_it
    return by_url, by_id


def _build_translation_lookup() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    disk_index = storage.scan_existing_translations()
    jobs = storage.list_jobs(kind="translate", limit=200)
    active_by_url: Dict[str, Dict[str, Any]] = {}
    for j in jobs:
        norm = storage.normalize_url(j.get("params", {}).get("url", ""))
        if norm and norm not in active_by_url:
            active_by_url[norm] = j
    return disk_index, active_by_url


def _resolve_translation(norm: str, disk_index: Dict[str, Dict[str, Any]], active_by_url: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    job = active_by_url.get(norm)
    disk = disk_index.get(norm)
    if job and job.get("status") in ("queued", "running"):
        return {
            "status": job["status"],
            "jobId": job["id"],
            "engine": job.get("params", {}).get("engine", "agy"),
            "progress": job.get("progress", ""),
            "updatedAt": job.get("updatedAt"),
        }
    if disk and disk.get("status") == "completed":
        return disk
    if job and job.get("status") == "failed":
        return {
            "status": "failed",
            "jobId": job["id"],
            "engine": job.get("params", {}).get("engine", "agy"),
            "error": job.get("error", ""),
            "updatedAt": job.get("updatedAt"),
        }
    return {"status": "idle"}


def _summarize_tags(bookmarks_dict: Dict[str, Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    tag_stats: Dict[str, Dict[str, Any]] = {}
    uncategorized = 0
    for rec in bookmarks_dict.values():
        tags = rec.get("learningTags") or []
        if not tags:
            uncategorized += 1
            continue
        upd = rec.get("updatedAt") or rec.get("savedAt") or ""
        for t in tags:
            ct = _clean_tag(t)
            if not ct:
                continue
            low = ct.lower()
            entry = tag_stats.get(low)
            if not entry:
                tag_stats[low] = {"name": ct, "count": 1, "lastUsedAt": upd}
            else:
                entry["count"] += 1
                if upd > entry["lastUsedAt"]:
                    entry["lastUsedAt"] = upd
    tag_list = list(tag_stats.values())
    tag_list.sort(key=lambda x: x["name"].lower())
    tag_list.sort(key=lambda x: x["lastUsedAt"] or "", reverse=True)
    tag_list.sort(key=lambda x: x["count"], reverse=True)
    return tag_list, uncategorized


def _enrich_record(
    rec: Dict[str, Any],
    live_by_url: Dict[str, Dict[str, Any]],
    disk_index: Dict[str, Dict[str, Any]],
    active_by_url: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    norm = rec.get("normalizedUrl") or storage.normalize_url(rec.get("url") or "")
    live = live_by_url.get(norm)
    snap = rec.get("snapshot") or {}
    # Prefer live card data when archive still exists, seamlessly falling back to snapshot
    merged_card = _sanitize_snapshot(live if live else snap, rec.get("url") or snap.get("url") or "")
    merged_card["id"] = (live or {}).get("id") or snap.get("id") or rec.get("sourceItemId") or f"bm-{norm[-12:]}"
    merged_card["translation"] = _resolve_translation(norm, disk_index, active_by_url)
    return {
        "normalizedUrl": norm,
        "url": rec.get("url") or merged_card.get("url") or "",
        "sourceItemId": rec.get("sourceItemId") or merged_card["id"],
        "savedAt": rec.get("savedAt") or "",
        "updatedAt": rec.get("updatedAt") or "",
        "version": int(rec.get("version") or 1),
        "learningTags": list(rec.get("learningTags") or []),
        "archiveDeleted": live is None,
        "snapshot": snap,
        "card": merged_card,
    }


def list_bookmarks_enriched() -> Dict[str, Any]:
    store = load_store()
    bdict = store.get("bookmarks", {})
    live_by_url, _ = _build_live_issue_index()
    disk_index, active_by_url = _build_translation_lookup()

    items = [
        _enrich_record(rec, live_by_url, disk_index, active_by_url)
        for rec in bdict.values()
    ]
    items.sort(key=lambda x: x.get("savedAt") or "", reverse=True)
    tags, uncategorized = _summarize_tags(bdict)
    return {
        "ok": True,
        "revision": int(store.get("revision") or 0),
        "totalCount": len(items),
        "uncategorizedCount": uncategorized,
        "tags": tags,
        "bookmarks": items,
    }


def upsert_bookmark(payload: Dict[str, Any]) -> Dict[str, Any]:
    url = str(payload.get("url") or "").strip()
    if not url:
        raise ValueError("请提供文章链接 `url`")
    norm = storage.normalize_url(url)
    if not norm:
        raise ValueError("无效的文章链接 `url`")

    now = storage.now_iso()
    live_by_url, _ = _build_live_issue_index()

    with storage._STORE_LOCK:
        store = load_store()
        bdict = store.setdefault("bookmarks", {})
        canon = _build_canonical_tag_map(store)
        existing = bdict.get(norm)

        # Resolve snapshot from payload or live issues
        snap_in = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else None
        live = live_by_url.get(norm)
        merged_snap = _sanitize_snapshot(
            snap_in or live or (existing.get("snapshot") if existing else None),
            url,
        )
        if existing and isinstance(existing.get("snapshot"), dict) and not snap_in:
            # Keep existing rich fields if new payload only passed url/tags
            base_snap = dict(existing["snapshot"])
            if live:
                base_snap.update(_sanitize_snapshot(live, url))
            merged_snap = _sanitize_snapshot(base_snap, url)

        if existing:
            cur_tags = list(existing.get("learningTags") or [])
            if "learningTags" in payload or "tags" in payload:
                raw_t = payload.get("learningTags") if "learningTags" in payload else payload.get("tags")
                next_tags = _normalize_tag_list(raw_t, canon)
            else:
                next_tags = list(cur_tags)

            # Apply incremental addTags / removeTags (conflict-safe across devices)
            add_tags = _normalize_tag_list(payload.get("addTags"), canon)
            rem_low = {_clean_tag(t).lower() for t in (payload.get("removeTags") or []) if _clean_tag(t)}
            seen_low = {t.lower() for t in next_tags}
            for t in add_tags:
                if t.lower() not in seen_low:
                    next_tags.append(t)
                    seen_low.add(t.lower())
            if rem_low:
                next_tags = [t for t in next_tags if t.lower() not in rem_low]

            existing["url"] = existing.get("url") or url
            existing["sourceItemId"] = str(payload.get("sourceItemId") or existing.get("sourceItemId") or merged_snap.get("id") or "")
            existing["learningTags"] = next_tags
            existing["snapshot"] = merged_snap
            existing["updatedAt"] = now
            existing["version"] = int(existing.get("version") or 1) + 1
            rec = existing
            created = False
        else:
            init_tags: List[str] = []
            if "learningTags" in payload or "tags" in payload:
                raw_t = payload.get("learningTags") if "learningTags" in payload else payload.get("tags")
                init_tags = _normalize_tag_list(raw_t, canon)
            for t in _normalize_tag_list(payload.get("addTags"), canon):
                if t.lower() not in {x.lower() for x in init_tags}:
                    init_tags.append(t)
            saved_at = str(payload.get("savedAt") or "").strip() if payload.get("restore") else ""
            rec = {
                "normalizedUrl": norm,
                "url": url,
                "sourceItemId": str(payload.get("sourceItemId") or merged_snap.get("id") or ""),
                "savedAt": saved_at or now,
                "updatedAt": now,
                "version": 1,
                "learningTags": init_tags,
                "snapshot": merged_snap,
            }
            bdict[norm] = rec
            created = True

        store["revision"] = int(store.get("revision") or 0) + 1
        save_store(store)
        tags, uncategorized = _summarize_tags(bdict)
        total_count = len(bdict)
        rev = store["revision"]

    disk_index, active_by_url = _build_translation_lookup()
    enriched = _enrich_record(rec, live_by_url, disk_index, active_by_url)
    return {
        "ok": True,
        "created": created,
        "revision": rev,
        "totalCount": total_count,
        "uncategorizedCount": uncategorized,
        "tags": tags,
        "bookmark": enriched,
    }


def delete_bookmark(url: str) -> Dict[str, Any]:
    raw_url = (url or "").strip()
    if not raw_url:
        raise ValueError("请提供要取消收藏的文章 `url`")
    norm = storage.normalize_url(raw_url)
    with storage._STORE_LOCK:
        store = load_store()
        bdict = store.setdefault("bookmarks", {})
        removed = bdict.pop(norm, None)
        if removed is not None:
            store["revision"] = int(store.get("revision") or 0) + 1
            save_store(store)
        tags, uncategorized = _summarize_tags(bdict)
        total_count = len(bdict)
        rev = int(store.get("revision") or 0)

    return {
        "ok": True,
        "deleted": removed is not None,
        "revision": rev,
        "totalCount": total_count,
        "uncategorizedCount": uncategorized,
        "tags": tags,
        "removed": removed,
    }


def migrate_legacy_keys(keys: List[str]) -> Dict[str, Any]:
    """Idempotently migrate legacy `localStorage.ai_hot_saved` keys (item.id or jobDirName) into bookmarks.json."""
    if not isinstance(keys, list):
        return {"ok": True, "migratedCount": 0, "resolvedKeys": [], "unresolvedKeys": [], "revision": get_revision()}

    live_by_url, live_by_id = _build_live_issue_index()
    disk_index = storage.scan_existing_translations()
    disk_by_dir = {rec.get("jobDirName"): rec for rec in disk_index.values() if rec.get("jobDirName")}

    now = storage.now_iso()
    migrated = 0
    resolved_keys: List[str] = []
    unresolved_keys: List[str] = []

    with storage._STORE_LOCK:
        store = load_store()
        bdict = store.setdefault("bookmarks", {})
        changed = False

        for raw_k in keys:
            k = str(raw_k or "").strip()
            if not k:
                continue
            url = ""
            snap: Optional[Dict[str, Any]] = None
            src_id = k

            if k in live_by_id:
                it = live_by_id[k]
                url = str(it.get("url") or "").strip()
                snap = it
            elif k in disk_by_dir:
                tr = disk_by_dir[k]
                url = str(tr.get("url") or "").strip()
                snap = {
                    "id": k,
                    "title": tr.get("titleZh") or tr.get("title") or k,
                    "author": tr.get("author") or "未知来源",
                    "date": tr.get("publishedAt") or "",
                    "bio": "历史收藏译文",
                    "brief": "",
                    "summary": "",
                    "channels": ["历史导入"],
                }
            elif k.startswith(("http://", "https://")):
                url = k
                snap = live_by_url.get(storage.normalize_url(k))

            norm = storage.normalize_url(url) if url else ""
            if not norm:
                unresolved_keys.append(k)
                continue

            resolved_keys.append(k)
            if norm not in bdict:
                bdict[norm] = {
                    "normalizedUrl": norm,
                    "url": url,
                    "sourceItemId": src_id,
                    "savedAt": now,
                    "updatedAt": now,
                    "version": 1,
                    "learningTags": [],
                    "legacyImported": True,
                    "snapshot": _sanitize_snapshot(snap, url),
                }
                migrated += 1
                changed = True

        if changed:
            store["revision"] = int(store.get("revision") or 0) + 1
            save_store(store)
        rev = int(store.get("revision") or 0)

    return {
        "ok": True,
        "migratedCount": migrated,
        "resolvedKeys": resolved_keys,
        "unresolvedKeys": unresolved_keys,
        "revision": rev,
    }
