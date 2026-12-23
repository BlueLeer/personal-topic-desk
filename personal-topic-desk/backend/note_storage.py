#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Thread-safe JSON persistence for multiple lightweight Markdown scratchpad notes.

Schema v2 stores a list of notes in `backend/data/note.json` (auto-migrating any v1
single-note file losslessly). Each note carries its own optimistic concurrency
`revision`, while the top-level store `revision` feeds `/api/sync` (`noteRev`).
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import threading
import uuid
from typing import Any, Dict, List, Optional, Tuple

import config
import storage

SCHEMA_VERSION = 2
MAX_NOTE_BYTES = 128 * 1024  # 128 KiB UTF-8 per note
MAX_NOTES_COUNT = 200
_NOTE_LOCK = threading.RLock()
_VALID_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,48}$")


def _new_note_id() -> str:
    return f"note-{uuid.uuid4().hex[:10]}"


def _sanitize_note_id(raw: Any) -> str:
    s = str(raw or "").strip()
    if s and _VALID_ID_RE.match(s):
        return s
    return _new_note_id()


def _default_store() -> Dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "revision": 0,
        "notes": [],
        "updatedAt": "",
    }


def _atomic_write(path: pathlib.Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{threading.get_ident()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    tmp.replace(path)


def _normalize_note(raw: Dict[str, Any]) -> Dict[str, Any]:
    now = storage.now_iso()
    upd = str(raw.get("updatedAt") or "") or now
    crt = str(raw.get("createdAt") or "") or upd
    return {
        "id": _sanitize_note_id(raw.get("id")),
        "content": str(raw.get("content") if raw.get("content") is not None else ""),
        "revision": max(0, int(raw.get("revision") or 0)),
        "createdAt": crt,
        "updatedAt": upd,
    }


def _load_unlocked() -> Dict[str, Any]:
    config.ensure_runtime_dirs()
    path = config.NOTE_JSON
    if not path.exists():
        return _default_store()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("便签存储格式非法")

        # Seamless migration from Schema v1 single-note format
        if "notes" not in raw:
            old_content = str(raw.get("content") if raw.get("content") is not None else "")
            old_rev = max(0, int(raw.get("revision") or 0))
            old_upd = str(raw.get("updatedAt") or "") or storage.now_iso()
            notes_list: List[Dict[str, Any]] = []
            if old_content or old_rev > 0:
                notes_list.append(
                    {
                        "id": "note-default",
                        "content": old_content,
                        "revision": max(1, old_rev),
                        "createdAt": old_upd,
                        "updatedAt": old_upd,
                    }
                )
            return {
                "schemaVersion": SCHEMA_VERSION,
                "revision": old_rev,
                "notes": notes_list,
                "updatedAt": old_upd if notes_list else "",
            }

        raw_notes = raw.get("notes")
        if not isinstance(raw_notes, list):
            raise ValueError("便签列表格式非法")
        seen = set()
        notes: List[Dict[str, Any]] = []
        for item in raw_notes:
            if not isinstance(item, dict):
                continue
            n = _normalize_note(item)
            if n["id"] in seen:
                continue
            seen.add(n["id"])
            notes.append(n)
        notes.sort(key=lambda x: x.get("updatedAt") or "", reverse=True)
        return {
            "schemaVersion": SCHEMA_VERSION,
            "revision": max(0, int(raw.get("revision") or 0)),
            "notes": notes,
            "updatedAt": str(raw.get("updatedAt") or ""),
        }
    except Exception as e:
        raise RuntimeError(f"便签数据文件读取失败（为防数据覆盖已中止）：{e}")


def list_notes() -> Dict[str, Any]:
    with _NOTE_LOCK:
        store = _load_unlocked()
        return {
            "revision": store["revision"],
            "notes": store["notes"],
            "updatedAt": store["updatedAt"],
        }


def get_revision() -> int:
    with _NOTE_LOCK:
        try:
            return int(_load_unlocked().get("revision") or 0)
        except Exception:
            return 0


def create_note(content: Any = "", note_id: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
    if not isinstance(content, str):
        raise ValueError("`content` 必须为字符串")
    encoded_len = len(content.encode("utf-8"))
    if encoded_len > MAX_NOTE_BYTES:
        raise ValueError(f"便签内容超出 128 KiB 上限（当前 {encoded_len // 1024} KiB）")

    with _NOTE_LOCK:
        store = _load_unlocked()
        if len(store["notes"]) >= MAX_NOTES_COUNT:
            raise ValueError(f"便签数量已达上限（{MAX_NOTES_COUNT} 条），请先清理旧便签")

        nid = _sanitize_note_id(note_id)
        for existing in store["notes"]:
            if existing["id"] == nid:
                return (
                    200,
                    {
                        "ok": True,
                        "created": False,
                        "note": existing,
                        "revision": store["revision"],
                    },
                )

        now = storage.now_iso()
        new_note = {
            "id": nid,
            "content": content,
            "revision": 1,
            "createdAt": now,
            "updatedAt": now,
        }
        store["notes"].insert(0, new_note)
        store["revision"] = int(store["revision"]) + 1
        store["updatedAt"] = now
        _atomic_write(config.NOTE_JSON, store)
        return (
            201,
            {
                "ok": True,
                "created": True,
                "note": new_note,
                "revision": store["revision"],
            },
        )


def upsert_note(
    note_id: str,
    content: Any,
    base_revision: Optional[int] = None,
    force: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    """Update an existing note (with per-note optimistic concurrency) or create if absent."""
    nid = str(note_id or "").strip()
    if not nid or not _VALID_ID_RE.match(nid):
        raise ValueError("非法的便签 ID")
    if not isinstance(content, str):
        raise ValueError("`content` 必须为字符串")
    encoded_len = len(content.encode("utf-8"))
    if encoded_len > MAX_NOTE_BYTES:
        raise ValueError(f"便签内容超出 128 KiB 上限（当前 {encoded_len // 1024} KiB），请适当精简")

    with _NOTE_LOCK:
        store = _load_unlocked()
        target_idx = -1
        for i, n in enumerate(store["notes"]):
            if n["id"] == nid:
                target_idx = i
                break

        if target_idx == -1:
            if len(store["notes"]) >= MAX_NOTES_COUNT:
                raise ValueError(f"便签数量已达上限（{MAX_NOTES_COUNT} 条），请先清理旧便签")
            now = storage.now_iso()
            created = {
                "id": nid,
                "content": content,
                "revision": 1,
                "createdAt": now,
                "updatedAt": now,
            }
            store["notes"].insert(0, created)
            store["revision"] = int(store["revision"]) + 1
            store["updatedAt"] = now
            _atomic_write(config.NOTE_JSON, store)
            return (
                201,
                {
                    "ok": True,
                    "created": True,
                    "note": created,
                    "revision": store["revision"],
                    "unchanged": False,
                },
            )

        cur = store["notes"][target_idx]
        cur_rev = int(cur["revision"])
        if content == cur["content"]:
            return (
                200,
                {
                    "ok": True,
                    "note": cur,
                    "revision": store["revision"],
                    "unchanged": True,
                },
            )

        if not force and base_revision is not None:
            try:
                expected = int(base_revision)
            except Exception:
                raise ValueError("`baseRevision` 必须为整数")
            if expected != cur_rev:
                return (
                    409,
                    {
                        "ok": False,
                        "error": "revision_conflict",
                        "message": "其他设备也修改了这条便签，请选择保留方式",
                        "current": cur,
                        "revision": store["revision"],
                    },
                )

        now = storage.now_iso()
        updated = {
            "id": nid,
            "content": content,
            "revision": cur_rev + 1,
            "createdAt": cur["createdAt"],
            "updatedAt": now,
        }
        store["notes"].pop(target_idx)
        store["notes"].insert(0, updated)
        store["revision"] = int(store["revision"]) + 1
        store["updatedAt"] = now
        _atomic_write(config.NOTE_JSON, store)
        return (
            200,
            {
                "ok": True,
                "note": updated,
                "revision": store["revision"],
                "unchanged": False,
            },
        )


def delete_note(note_id: str) -> Dict[str, Any]:
    nid = str(note_id or "").strip()
    if not nid or not _VALID_ID_RE.match(nid):
        raise ValueError("非法的便签 ID")
    with _NOTE_LOCK:
        store = _load_unlocked()
        before = len(store["notes"])
        store["notes"] = [n for n in store["notes"] if n["id"] != nid]
        deleted = len(store["notes"]) < before
        if deleted:
            now = storage.now_iso()
            store["revision"] = int(store["revision"]) + 1
            store["updatedAt"] = now
            _atomic_write(config.NOTE_JSON, store)
        return {
            "ok": True,
            "deleted": deleted,
            "id": nid,
            "revision": store["revision"],
        }


# Backwards-compatible v1 single-note helpers
def get_note() -> Dict[str, Any]:
    data = list_notes()
    if data["notes"]:
        top = data["notes"][0]
        return {
            "id": top["id"],
            "content": top["content"],
            "revision": top["revision"],
            "updatedAt": top["updatedAt"],
        }
    return {"id": "note-default", "content": "", "revision": 0, "updatedAt": ""}


def save_note(
    content: Any,
    base_revision: Optional[int] = None,
    force: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    data = list_notes()
    nid = data["notes"][0]["id"] if data["notes"] else "note-default"
    code, res = upsert_note(nid, content=content, base_revision=base_revision, force=force)
    if code in (200, 201) and "note" in res:
        n = res["note"]
        return (
            200,
            {
                "ok": True,
                "id": n["id"],
                "content": n["content"],
                "revision": n["revision"],
                "updatedAt": n["updatedAt"],
                "unchanged": bool(res.get("unchanged")),
            },
        )
    return code, res
