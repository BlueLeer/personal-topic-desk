#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Thread-safe JSON persistence for issues, jobs, and existing translated articles."""

import json
import pathlib
import re
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import config

_STORE_LOCK = threading.RLock()


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def normalize_url(url: str) -> str:
    """Normalize URL for reliable deduplication & matching."""
    if not url:
        return ""
    u = url.strip()
    try:
        p = urllib.parse.urlsplit(u)
        scheme = (p.scheme or "https").lower()
        netloc = p.netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        if netloc in ("twitter.com", "mobile.twitter.com", "mobile.x.com"):
            netloc = "x.com"
        path = re.sub(r"/+$", "", p.path or "")
        # Strip common tracking params
        qs = urllib.parse.parse_qsl(p.query, keep_blank_values=False)
        kept = [
            (k, v)
            for k, v in qs
            if not k.lower().startswith("utm_")
            and k.lower() not in ("ref", "s", "t", "fbclid", "gclid")
        ]
        query = urllib.parse.urlencode(kept)
        return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))
    except Exception:
        return u.rstrip("/")


def _atomic_write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{threading.get_ident()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _seed_issues_from_js() -> List[Dict[str, Any]]:
    """Import existing issues from site/public/data/issues.js on first run."""
    if not config.SEED_ISSUES_JS.exists():
        return []
    raw = config.SEED_ISSUES_JS.read_text(encoding="utf-8").strip()
    # Strip `window.AI_HOT_ISSUES = ` prefix and trailing semicolon
    m = re.search(r"window\.AI_HOT_ISSUES\s*=\s*(\[[\s\S]*\])\s*;?\s*$", raw)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
        if isinstance(data, list):
            return data
    except Exception:
        return []
    return []


def load_issues() -> List[Dict[str, Any]]:
    with _STORE_LOCK:
        config.ensure_runtime_dirs()
        if not config.ISSUES_JSON.exists():
            seeded = _seed_issues_from_js()
            _atomic_write_json(config.ISSUES_JSON, seeded)
            return seeded
        try:
            data = json.loads(config.ISSUES_JSON.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def save_issues(issues: List[Dict[str, Any]]) -> None:
    with _STORE_LOCK:
        config.ensure_runtime_dirs()
        _atomic_write_json(config.ISSUES_JSON, issues)


def upsert_issue(new_issue: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Insert or replace an issue (matched by date + topicId) and sort newest-first."""
    with _STORE_LOCK:
        issues = load_issues()
        key_date = new_issue.get("date")
        key_topic = new_issue.get("topicId")
        replaced = False
        for i, existing in enumerate(issues):
            if existing.get("date") == key_date and existing.get("topicId") == key_topic:
                issues[i] = new_issue
                replaced = True
                break
        if not replaced:
            issues.insert(0, new_issue)
        # Keep newest date first, preserving insertion order within same date
        issues.sort(key=lambda x: x.get("date", ""), reverse=True)
        save_issues(issues)
        return issues


def load_jobs() -> Dict[str, Dict[str, Any]]:
    with _STORE_LOCK:
        config.ensure_runtime_dirs()
        if not config.JOBS_JSON.exists():
            return {}
        try:
            data = json.loads(config.JOBS_JSON.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def save_jobs(jobs: Dict[str, Dict[str, Any]]) -> None:
    with _STORE_LOCK:
        config.ensure_runtime_dirs()
        _atomic_write_json(config.JOBS_JSON, jobs)


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _STORE_LOCK:
        return load_jobs().get(job_id)


def update_job(job_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
    with _STORE_LOCK:
        jobs = load_jobs()
        cur = jobs.get(job_id, {"id": job_id})
        cur.update(patch)
        cur["updatedAt"] = now_iso()
        jobs[job_id] = cur
        save_jobs(jobs)
        return cur


def list_jobs(kind: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    with _STORE_LOCK:
        jobs = list(load_jobs().values())
        if kind:
            jobs = [j for j in jobs if j.get("kind") == kind]
        jobs.sort(key=lambda x: x.get("createdAt", ""), reverse=True)
        return jobs[:limit]


_DAY_FOLDER_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-|$)")


def _is_article_job_dir(p: pathlib.Path) -> bool:
    return p.is_dir() and ((p / "work" / "source.json").exists() or (p / "article.zh.md").exists())


def iter_article_job_dirs() -> List[pathlib.Path]:
    """Return all article job directories under articles/YYYY-MM-DD/<job>/ and legacy flat articles/<job>/."""
    if not config.ARTICLES_DIR.exists():
        return []
    found: List[pathlib.Path] = []
    for entry in sorted(config.ARTICLES_DIR.iterdir(), reverse=True):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if _DAY_FOLDER_RE.match(entry.name) and not _is_article_job_dir(entry):
            for child in sorted(entry.iterdir(), reverse=True):
                if child.is_dir() and not child.name.startswith(".") and _is_article_job_dir(child):
                    found.append(child)
        elif _is_article_job_dir(entry):
            found.append(entry)
    return found


def resolve_article_job_dir(job_dir_name: str) -> Optional[pathlib.Path]:
    """Safely locate an article job directory by leaf name across daily folders and legacy flat layout."""
    if not job_dir_name or "/" in job_dir_name or "\\" in job_dir_name or ".." in job_dir_name:
        return None
    root = config.ARTICLES_DIR.resolve()
    if not root.exists():
        return None

    # 1) Fast path: YYYY-MM-DD prefix -> articles/YYYY-MM-DD/<job_dir_name>
    m = _DATE_PREFIX_RE.match(job_dir_name)
    if m:
        cand = (root / m.group(1) / job_dir_name).resolve()
        if str(cand).startswith(str(root)) and cand.is_dir():
            return cand

    # 2) Search all daily subfolders articles/YYYY-MM-DD/<job_dir_name>
    for entry in sorted(root.iterdir(), reverse=True):
        if entry.is_dir() and _DAY_FOLDER_RE.match(entry.name):
            cand = (entry / job_dir_name).resolve()
            if str(cand).startswith(str(root)) and cand.is_dir():
                return cand

    # 3) Legacy flat fallback: articles/<job_dir_name>
    legacy = (root / job_dir_name).resolve()
    if str(legacy).startswith(str(root)) and legacy.is_dir():
        return legacy
    return None


def scan_existing_translations() -> Dict[str, Dict[str, Any]]:
    """Scan <workspace>/articles/ (both daily YYYY-MM-DD/ subfolders and legacy flat dirs) by normalized URL."""
    index: Dict[str, Dict[str, Any]] = {}
    if not config.ARTICLES_DIR.exists():
        return index

    for job_dir in iter_article_job_dirs():
        source_json = job_dir / "work" / "source.json"
        zh_md = job_dir / "article.zh.md"
        qa_md = job_dir / "work" / "qa-report.md"
        assets_json = job_dir / "work" / "assets.json"
        if not source_json.exists():
            continue
        try:
            src = json.loads(source_json.read_text(encoding="utf-8"))
        except Exception:
            continue
        url = src.get("url") or src.get("source_url") or ""
        norm = normalize_url(url)
        if not norm:
            continue

        # Parse translated title from first H1 in article.zh.md
        zh_title = ""
        if zh_md.exists():
            for line in zh_md.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("# "):
                    zh_title = line[2:].strip()
                    break

        image_stats = {"total": 0, "translated": 0, "original": 0, "fallback": 0, "failed": 0}
        if assets_json.exists():
            try:
                assets = json.loads(assets_json.read_text(encoding="utf-8"))
                items = assets.get("assets", []) if isinstance(assets, dict) else (assets if isinstance(assets, list) else [])
                image_stats["total"] = len(items)
                for a in items:
                    st = a.get("status", "")
                    if st in image_stats:
                        image_stats[st] += 1
            except Exception:
                pass

        # Locate exported Obsidian note if any
        obsidian_note = _find_obsidian_note(zh_title) if zh_title else None

        author = (src.get("author") or src.get("author_handle") or "").strip()
        author_handle = (src.get("author_handle") or "").strip()
        author_url = (src.get("author_url") or "").strip()
        published_at = (src.get("published_at") or "").strip()
        source_type = (src.get("source_type") or "").strip()
        completeness = (src.get("completeness") or "complete").strip()

        parent_name = job_dir.parent.name
        date_folder = parent_name if _DAY_FOLDER_RE.match(parent_name) else (
            _DATE_PREFIX_RE.match(job_dir.name).group(1) if _DATE_PREFIX_RE.match(job_dir.name) else ""
        )

        record = {
            "status": "completed" if zh_md.exists() else "partial",
            "url": url,
            "normalizedUrl": norm,
            "dateFolder": date_folder,
            "jobDirName": job_dir.name,
            "jobDir": str(job_dir),
            "title": zh_title or src.get("title") or job_dir.name,
            "titleZh": zh_title or src.get("title") or "",
            "author": author,
            "authorHandle": author_handle,
            "authorUrl": author_url,
            "publishedAt": published_at,
            "date": published_at,
            "sourceType": source_type,
            "completeness": completeness,
            "articleZhPath": str(zh_md) if zh_md.exists() else None,
            "qaReportPath": str(qa_md) if qa_md.exists() else None,
            "obsidianPath": obsidian_note,
            "imageStats": image_stats,
            "previewApiUrl": f"/api/translations/dir/{urllib.parse.quote(job_dir.name)}",
            "updatedAt": datetime.fromtimestamp(job_dir.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
        }
        # Prefer completed over partial if multiple directories exist for same URL
        prev = index.get(norm)
        if not prev or (record["status"] == "completed" and prev["status"] != "completed"):
            index[norm] = record
    return index


def _find_obsidian_note(zh_title: str) -> Optional[str]:
    if not zh_title or not config.OBSIDIAN_ROOT.exists():
        return None
    # Match exact or sanitized filename across YYYYMMDD folders (newest first)
    safe = re.sub(r'[\\/:*?"<>|]+', "", zh_title).strip()
    candidates = {f"{zh_title}.md", f"{safe}.md"}
    try:
        for day_dir in sorted(config.OBSIDIAN_ROOT.iterdir(), reverse=True):
            if not day_dir.is_dir():
                continue
            for name in candidates:
                p = day_dir / name
                if p.exists():
                    return str(p)
    except Exception:
        return None
    return None


def enrich_issues_with_translations(issues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach live translation status (completed / running / queued / failed / idle) to every item."""
    disk_index = scan_existing_translations()
    jobs = list_jobs(kind="translate", limit=200)
    active_by_url: Dict[str, Dict[str, Any]] = {}
    for j in jobs:
        norm = normalize_url(j.get("params", {}).get("url", ""))
        if not norm or norm in active_by_url:
            continue
        active_by_url[norm] = j

    enriched = []
    for issue in issues:
        issue_copy = json.loads(json.dumps(issue))
        for sec in issue_copy.get("sections", []):
            for item in sec.get("items", []):
                norm = normalize_url(item.get("url", ""))
                job = active_by_url.get(norm)
                disk = disk_index.get(norm)
                if job and job.get("status") in ("queued", "running"):
                    item["translation"] = {
                        "status": job["status"],
                        "jobId": job["id"],
                        "engine": job.get("params", {}).get("engine", "agy"),
                        "progress": job.get("progress", ""),
                        "updatedAt": job.get("updatedAt"),
                    }
                elif disk and disk.get("status") == "completed":
                    item["translation"] = disk
                elif job and job.get("status") == "failed":
                    item["translation"] = {
                        "status": "failed",
                        "jobId": job["id"],
                        "engine": job.get("params", {}).get("engine", "agy"),
                        "error": job.get("error", ""),
                        "updatedAt": job.get("updatedAt"),
                    }
                else:
                    item["translation"] = {"status": "idle"}
        enriched.append(issue_copy)
    return enriched


def render_issues_js(issues: List[Dict[str, Any]]) -> str:
    """Render dynamic `window.AI_HOT_ISSUES = ...;` JS payload for legacy static frontend."""
    return "window.AI_HOT_ISSUES = " + json.dumps(issues, ensure_ascii=False, indent=2) + ";\n"


def compute_sync_signature() -> str:
    """Fast lightweight version token for issues + completed translations on disk."""
    parts: List[str] = []
    try:
        if config.ISSUES_JSON.exists():
            st = config.ISSUES_JSON.stat()
            parts.append(f"i:{st.st_mtime_ns}:{st.st_size}")
        else:
            parts.append("i:0:0")
    except Exception:
        parts.append("i:err")

    tr_count = 0
    tr_max_mtime = 0
    try:
        for d in iter_article_job_dirs():
            zh = d / "article.zh.md"
            if zh.exists():
                tr_count += 1
                mt = zh.stat().st_mtime_ns
                if mt > tr_max_mtime:
                    tr_max_mtime = mt
    except Exception:
        pass
    parts.append(f"t:{tr_count}:{tr_max_mtime}")
    return "|".join(parts)
