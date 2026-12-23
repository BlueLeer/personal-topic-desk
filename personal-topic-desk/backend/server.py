#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP REST + SSE backend server for Personal Topic Desk (zero external dependencies)."""

import json
import mimetypes
import pathlib
import queue
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional

# Ensure sibling imports work regardless of current working directory
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import article_chat
import bookmarks
import config
import ingest
import job_manager
import note_storage
import storage
import tavily_collector
import x_collector


class ApiHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        sys.stdout.write(f"[HTTP] {self.address_string()} - {format % args}\n")
        sys.stdout.flush()

    def _is_chat_path(self) -> bool:
        p = urllib.parse.urlsplit(self.path).path
        return (
            p == "/api/chat"
            or p.startswith("/api/chat/")
            or p in ("/api/note", "/api/notes")
            or p.startswith("/api/note/")
            or p.startswith("/api/notes/")
        )

    def _check_chat_origin(self) -> bool:
        """Allow direct local/LAN same-origin requests; block third-party cross-origin sites."""
        origin = (self.headers.get("Origin") or "").strip().lower()
        if not origin:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        if host and origin in (f"http://{host}", f"https://{host}"):
            return True
        try:
            op = urllib.parse.urlsplit(origin)
            if op.hostname in ("127.0.0.1", "localhost"):
                return True
        except Exception:
            pass
        return False

    def _cors_headers(self) -> None:
        if self._is_chat_path():
            origin = (self.headers.get("Origin") or "").strip()
            if origin and self._check_chat_origin():
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept")
            return
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, status: int, data: bytes, content_type: str, cache: str = "no-store") -> None:
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(data)

    def _is_authorized_ingest(self) -> bool:
        """Validate Bearer token when AI_HOT_INGEST_TOKEN is configured (local same-origin UI allowed)."""
        auth = (self.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer ") and auth[7:].strip() == config.INGEST_TOKEN:
            return True
        sec_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        host = (self.headers.get("Host") or "").strip().lower()
        origin = (self.headers.get("Origin") or "").strip().lower()
        if sec_site == "same-origin" and host and origin in (f"http://{host}", f"https://{host}"):
            return True
        return False

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON 请求体必须为对象")
        return data

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/api/health":
                return self._handle_health()
            if path == "/api/sync":
                return self._handle_sync()
            if path == "/api/x/status":
                return self._send_json(200, x_collector.get_x_status())
            if path == "/api/tavily/status":
                return self._send_json(200, tavily_collector.get_tavily_status())
            if path == "/api/issues":
                return self._handle_get_issues()

            if path == "/api/bookmarks":
                return self._send_json(200, bookmarks.list_bookmarks_enriched())

            if path == "/api/note":
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问便签接口"})
                return self._send_json(200, note_storage.get_note())

            if path == "/api/notes":
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问便签接口"})
                return self._send_json(200, note_storage.list_notes())

            if path == "/api/chat/engines":
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问伴读接口"})
                return self._send_json(200, article_chat.CHAT_MANAGER.get_engines())

            m_chat_msgs = re.fullmatch(r"/api/chat/conversations/([^/]+)/messages", path)
            if m_chat_msgs:
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问伴读接口"})
                conv_id = urllib.parse.unquote(m_chat_msgs.group(1))
                limit = int(qs.get("limit", ["30"])[0])
                before_id = (qs.get("before", [""])[0] or "").strip() or None
                try:
                    return self._send_json(200, article_chat.CHAT_MANAGER.list_messages(conv_id, limit=limit, before_id=before_id))
                except KeyError as e:
                    return self._send_json(404, {"error": str(e)})

            m_chat_sse = re.fullmatch(r"/api/chat/runs/([^/]+)/events", path)
            if m_chat_sse:
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问伴读接口"})
                return self._handle_chat_sse(urllib.parse.unquote(m_chat_sse.group(1)))

            m_chat_run = re.fullmatch(r"/api/chat/runs/([^/]+)", path)
            if m_chat_run:
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问伴读接口"})
                run = article_chat.CHAT_MANAGER.get_run_snapshot(urllib.parse.unquote(m_chat_run.group(1)))
                if not run:
                    return self._send_json(404, {"error": "伴读任务不存在"})
                return self._send_json(200, {"run": run})

            if path == "/api/jobs":
                kind = qs.get("kind", [None])[0]
                limit = int(qs.get("limit", ["50"])[0])
                return self._send_json(200, {"jobs": storage.list_jobs(kind=kind, limit=limit)})

            m_sse = re.fullmatch(r"/api/jobs/([^/]+)/events", path)
            if m_sse:
                return self._handle_job_sse(urllib.parse.unquote(m_sse.group(1)))

            m_job = re.fullmatch(r"/api/jobs/([^/]+)", path)
            if m_job:
                return self._handle_get_job(urllib.parse.unquote(m_job.group(1)))

            if path == "/api/translations":
                disk = storage.scan_existing_translations()
                return self._send_json(200, {"translations": list(disk.values())})

            m_tr_dir = re.fullmatch(r"/api/translations/dir/([^/]+)", path)
            if m_tr_dir:
                return self._handle_get_translation_detail(urllib.parse.unquote(m_tr_dir.group(1)))

            m_art_img = re.fullmatch(r"/api/articles-static/([^/]+)/images/([^/]+)", path)
            if m_art_img:
                return self._handle_article_image(
                    urllib.parse.unquote(m_art_img.group(1)),
                    urllib.parse.unquote(m_art_img.group(2)),
                )

            # Dynamic issues.js so static frontend immediately reflects newly collected topics
            if path == "/data/issues.js":
                issues = storage.enrich_issues_with_translations(storage.load_issues())
                js_bytes = storage.render_issues_js(issues).encode("utf-8")
                return self._send_bytes(200, js_bytes, "application/javascript; charset=utf-8")

            # Serve static frontend from site/public/
            return self._serve_static(path)
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        try:
            if path == "/api/collect":
                body = self._read_json_body()
                job = job_manager.MANAGER.submit_collect(body)
                return self._send_json(202, {"job": job})

            if path == "/api/x/login":
                res = x_collector.open_x_login_window()
                return self._send_json(200, res)

            if path == "/api/tavily/config":
                body = self._read_json_body()
                api_key = str(body.get("apiKey") or "")
                verify = bool(body.get("verify", True))
                res = tavily_collector.save_api_key(api_key, verify=verify)
                return self._send_json(200, res)

            if path == "/api/translate":
                body = self._read_json_body()
                job = job_manager.MANAGER.submit_translate(body)
                status = 200 if job.get("reused") else 202
                return self._send_json(status, {"job": job})

            if path == "/api/ingest/items":
                if config.INGEST_TOKEN and not self._is_authorized_ingest():
                    return self._send_json(401, {"error": "未授权：请在请求头提供有效的 Authorization: Bearer <AI_HOT_INGEST_TOKEN>"})
                body = self._read_json_body()
                if body.get("async") and not isinstance(body.get("items"), list):
                    job = job_manager.MANAGER.submit_ingest(body)
                    return self._send_json(202, {"job": job})
                res = ingest.ingest_items_batch(body)
                code = 200 if res.get("deduplicated") else 201
                return self._send_json(code, res)

            if path == "/api/bookmarks":
                body = self._read_json_body()
                res = bookmarks.upsert_bookmark(body)
                return self._send_json(201 if res.get("created") else 200, res)

            if path == "/api/bookmarks/migrate":
                body = self._read_json_body()
                res = bookmarks.migrate_legacy_keys(body.get("keys") or [])
                return self._send_json(200, res)

            if path == "/api/note":
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问便签接口"})
                body = self._read_json_body()
                code, res = note_storage.save_note(
                    content=body.get("content", ""),
                    base_revision=body.get("baseRevision"),
                    force=bool(body.get("force", False)),
                )
                return self._send_json(code, res)

            if path == "/api/notes":
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问便签接口"})
                body = self._read_json_body()
                code, res = note_storage.create_note(
                    content=body.get("content", ""),
                    note_id=body.get("id"),
                )
                return self._send_json(code, res)

            m_note_id = re.fullmatch(r"/api/notes/([^/]+)", path)
            if m_note_id:
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问便签接口"})
                nid = urllib.parse.unquote(m_note_id.group(1))
                body = self._read_json_body()
                code, res = note_storage.upsert_note(
                    note_id=nid,
                    content=body.get("content", ""),
                    base_revision=body.get("baseRevision"),
                    force=bool(body.get("force", False)),
                )
                return self._send_json(code, res)

            if path == "/api/chat/resolve":
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问伴读接口"})
                body = self._read_json_body()
                return self._send_json(200, article_chat.CHAT_MANAGER.resolve_and_load(body))

            if path == "/api/chat/turns":
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问伴读接口"})
                body = self._read_json_body()
                res = article_chat.CHAT_MANAGER.submit_turn(body)
                return self._send_json(200 if res.get("reused") else 202, res)

            m_chat_cancel = re.fullmatch(r"/api/chat/runs/([^/]+)/cancel", path)
            if m_chat_cancel:
                if not self._check_chat_origin():
                    return self._send_json(403, {"error": "禁止跨站访问伴读接口"})
                run_id = urllib.parse.unquote(m_chat_cancel.group(1))
                run = article_chat.CHAT_MANAGER.cancel_run(run_id)
                return self._send_json(200, {"run": run})

            m_cancel = re.fullmatch(r"/api/jobs/([^/]+)/cancel", path)
            if m_cancel:
                job_id = urllib.parse.unquote(m_cancel.group(1))
                job = job_manager.MANAGER.cancel_job(job_id)
                return self._send_json(200, {"job": job})

            return self._send_json(404, {"error": f"未知接口: {path}"})
        except KeyError as e:
            self._send_json(404, {"error": str(e)})
        except ValueError as e:
            self._send_json(400, {"error": str(e)})
        except RuntimeError as e:
            self._send_json(409, {"error": str(e)})
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        if path == "/api/bookmarks":
            qs = urllib.parse.parse_qs(parsed.query)
            url = (qs.get("url") or [""])[0].strip()
            if not url:
                try:
                    body = self._read_json_body()
                    url = str(body.get("url") or "").strip()
                except Exception:
                    url = ""
            if not url:
                return self._send_json(400, {"error": "缺少参数 `url`"})
            return self._send_json(200, bookmarks.delete_bookmark(url))

        m_note_del = re.fullmatch(r"/api/notes/([^/]+)", path)
        if m_note_del:
            if not self._check_chat_origin():
                return self._send_json(403, {"error": "禁止跨站访问便签接口"})
            nid = urllib.parse.unquote(m_note_del.group(1))
            try:
                return self._send_json(200, note_storage.delete_note(nid))
            except ValueError as e:
                return self._send_json(400, {"error": str(e)})

        m_chat_turn = re.fullmatch(r"/api/chat/conversations/([^/]+)/turns/([^/]+)", path)
        if m_chat_turn:
            if not self._check_chat_origin():
                return self._send_json(403, {"error": "禁止跨站访问伴读接口"})
            conv_id = urllib.parse.unquote(m_chat_turn.group(1))
            turn_id = urllib.parse.unquote(m_chat_turn.group(2))
            return self._send_json(200, article_chat.CHAT_MANAGER.delete_turn(conv_id, turn_id))

        m_chat_conv = re.fullmatch(r"/api/chat/conversations/([^/]+)", path)
        if m_chat_conv:
            if not self._check_chat_origin():
                return self._send_json(403, {"error": "禁止跨站访问伴读接口"})
            conv_id = urllib.parse.unquote(m_chat_conv.group(1))
            try:
                return self._send_json(200, article_chat.CHAT_MANAGER.clear_conversation(conv_id))
            except KeyError as e:
                return self._send_json(404, {"error": str(e)})

        m_date = re.fullmatch(r"/api/issues/date/([^/]+)", path)
        if m_date:
            date_key = urllib.parse.unquote(m_date.group(1))
            issues = storage.load_issues()
            kept = [x for x in issues if x.get("date") != date_key]
            deleted_count = len(issues) - len(kept)
            if deleted_count == 0:
                return self._send_json(404, {"error": f"未找到日期 {date_key} 的内容"})
            storage.save_issues(kept)
            return self._send_json(200, {"deleted": True, "mode": "date", "date": date_key, "deletedCount": deleted_count})

        m_topic = re.fullmatch(r"/api/issues/topic/([^/]+)", path)
        if m_topic:
            topic_id = urllib.parse.unquote(m_topic.group(1))
            issues = storage.load_issues()
            kept = [x for x in issues if x.get("topicId") != topic_id]
            deleted_count = len(issues) - len(kept)
            if deleted_count == 0:
                return self._send_json(404, {"error": f"未找到主题 {topic_id} 的内容"})
            storage.save_issues(kept)
            return self._send_json(200, {"deleted": True, "mode": "topic", "topicId": topic_id, "deletedCount": deleted_count})

        m_del = re.fullmatch(r"/api/issues/([^/]+)/([^/]+)", path)
        if not m_del:
            return self._send_json(404, {"error": f"未知接口: {path}"})
        date_key = urllib.parse.unquote(m_del.group(1))
        topic_id = urllib.parse.unquote(m_del.group(2))
        issues = storage.load_issues()
        kept = [x for x in issues if not (x.get("date") == date_key and x.get("topicId") == topic_id)]
        if len(kept) == len(issues):
            return self._send_json(404, {"error": "未找到对应期数"})
        storage.save_issues(kept)
        return self._send_json(200, {"deleted": True, "date": date_key, "topicId": topic_id, "deletedCount": len(issues) - len(kept)})

    # --- Handlers ---

    def _handle_health(self) -> None:
        tools = config.detect_cli_tools()
        default_engine = "agy" if tools["agy"]["available"] else ("codex" if tools["codex"]["available"] else None)
        self._send_json(
            200,
            {
                "ok": True,
                "service": "personal-topic-desk-backend",
                "defaultEngine": default_engine,
                "engines": tools,
                "skillReady": config.SKILL_MD.exists(),
                "obsidianRoot": str(config.OBSIDIAN_ROOT),
                "obsidianExists": config.OBSIDIAN_ROOT.exists(),
                "issueCount": len(storage.load_issues()),
                "xStatus": x_collector.get_x_status(),
                "tavilyStatus": tavily_collector.get_tavily_status(),
            },
        )

    def _handle_get_issues(self) -> None:
        issues = storage.enrich_issues_with_translations(storage.load_issues())
        self._send_json(200, {"issues": issues})

    def _handle_sync(self) -> None:
        now_ts = datetime.now(timezone.utc).timestamp()
        jobs = storage.list_jobs(limit=30)
        synced_jobs: List[Dict[str, Any]] = []
        for j in jobs:
            st = j.get("status")
            include = st in ("queued", "running")
            if not include:
                upd = j.get("updatedAt") or j.get("createdAt") or ""
                try:
                    dt = datetime.fromisoformat(upd)
                    if (now_ts - dt.timestamp()) <= 90:
                        include = True
                except Exception:
                    pass
            if not include:
                continue
            slim = {k: v for k, v in j.items() if k != "result"}
            res = j.get("result")
            if isinstance(res, dict):
                slim["result"] = {k: v for k, v in res.items() if k not in ("issue", "summaryTail")}
            synced_jobs.append(slim)
        self._send_json(
            200,
            {
                "issuesSig": storage.compute_sync_signature(),
                "bookmarksRev": bookmarks.get_revision(),
                "noteRev": note_storage.get_revision(),
                "jobs": synced_jobs,
            },
        )

    def _handle_get_job(self, job_id: str) -> None:
        job = storage.get_job(job_id)
        if not job:
            return self._send_json(404, {"error": f"任务不存在: {job_id}"})
        payload = dict(job)
        payload["logs"] = job_manager.MANAGER.get_logs(job_id, tail=200)
        return self._send_json(200, {"job": payload})

    def _handle_job_sse(self, job_id: str) -> None:
        job = storage.get_job(job_id)
        if not job:
            return self._send_json(404, {"error": f"任务不存在: {job_id}"})

        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        def _write_event(ev_name: str, data_obj: Any) -> None:
            msg = f"event: {ev_name}\ndata: {json.dumps(data_obj, ensure_ascii=False)}\n\n"
            self.wfile.write(msg.encode("utf-8"))
            self.wfile.flush()

        q = job_manager.MANAGER.subscribe(job_id)
        try:
            # Replay buffered logs and current snapshot
            for line in job_manager.MANAGER.get_logs(job_id, tail=200):
                _write_event("log", {"line": line})
            latest = storage.get_job(job_id) or job
            _write_event("status", latest)
            if latest.get("status") in ("completed", "failed", "cancelled"):
                return

            while True:
                try:
                    ev = q.get(timeout=15)
                    _write_event(ev["event"], ev["data"])
                    if ev["event"] == "status" and ev["data"].get("status") in ("completed", "failed", "cancelled"):
                        break
                except queue.Empty:
                    # Keep-alive comment
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    cur = storage.get_job(job_id)
                    if cur and cur.get("status") in ("completed", "failed", "cancelled"):
                        _write_event("status", cur)
                        break
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            job_manager.MANAGER.unsubscribe(job_id, q)

    def _handle_chat_sse(self, run_id: str) -> None:
        run = article_chat.CHAT_MANAGER.get_run_snapshot(run_id)
        if not run:
            return self._send_json(404, {"error": f"伴读任务不存在: {run_id}"})

        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        def _write_event(ev_name: str, data_obj: Any) -> None:
            msg = f"event: {ev_name}\ndata: {json.dumps(data_obj, ensure_ascii=False)}\n\n"
            self.wfile.write(msg.encode("utf-8"))
            self.wfile.flush()

        q = article_chat.CHAT_MANAGER.subscribe(run_id)
        try:
            latest = article_chat.CHAT_MANAGER.get_run_snapshot(run_id) or run
            _write_event("snapshot", {"run": latest})
            if latest.get("status") in ("completed", "failed", "cancelled"):
                return

            while True:
                try:
                    ev = q.get(timeout=15)
                    _write_event(ev["event"], ev["data"])
                    if ev["event"] in ("completed", "failed", "cancelled"):
                        break
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    cur = article_chat.CHAT_MANAGER.get_run_snapshot(run_id)
                    if cur and cur.get("status") in ("completed", "failed", "cancelled"):
                        _write_event(cur["status"], {"run": cur, "message": cur.get("assistantMessage")})
                        break
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            article_chat.CHAT_MANAGER.unsubscribe(run_id, q)

    def _handle_get_translation_detail(self, job_dir_name: str) -> None:
        if "/" in job_dir_name or "\\" in job_dir_name or ".." in job_dir_name:
            return self._send_json(400, {"error": "非法目录名"})
        job_dir = storage.resolve_article_job_dir(job_dir_name)
        if not job_dir:
            return self._send_json(404, {"error": "译文目录不存在"})

        zh_md_path = job_dir / "article.zh.md"
        qa_md_path = job_dir / "work" / "qa-report.md"
        zh_md = zh_md_path.read_text(encoding="utf-8", errors="ignore") if zh_md_path.exists() else ""
        qa_md = qa_md_path.read_text(encoding="utf-8", errors="ignore") if qa_md_path.exists() else ""

        img_prefix = f"/api/articles-static/{urllib.parse.quote(job_dir_name)}/images/"
        zh_md_resolved = re.sub(r"\(\./images/", f"({img_prefix}", zh_md)

        image_dims: Dict[str, List[int]] = {}
        assets_path = job_dir / "work" / "assets.json"
        if assets_path.is_file():
            try:
                assets_raw = json.loads(assets_path.read_text(encoding="utf-8"))
                assets_list = assets_raw.get("assets", []) if isinstance(assets_raw, dict) else (assets_raw if isinstance(assets_raw, list) else [])
                for a in assets_list:
                    if not isinstance(a, dict):
                        continue
                    w = int(a.get("width") or 0)
                    h = int(a.get("height") or 0)
                    if w <= 0 or h <= 0:
                        continue
                    aid = str(a.get("asset_id") or "").strip()
                    if aid:
                        image_dims[aid] = [w, h]
                    for fk in ("original_file", "translated_file", "final_file"):
                        fv = str(a.get(fk) or "").strip()
                        if fv:
                            image_dims[pathlib.Path(fv).name] = [w, h]
            except Exception:
                pass

        disk = storage.scan_existing_translations()
        meta: Optional[Dict[str, Any]] = None
        for rec in disk.values():
            if rec.get("jobDirName") == job_dir_name:
                meta = rec
                break

        self._send_json(
            200,
            {
                "translation": {
                    **(meta or {"jobDirName": job_dir_name, "jobDir": str(job_dir)}),
                    "articleZhMd": zh_md,
                    "articleZhMdResolved": zh_md_resolved,
                    "qaReportMd": qa_md,
                    "imageDims": image_dims,
                }
            },
        )

    def _handle_article_image(self, job_dir_name: str, filename: str) -> None:
        for seg in (job_dir_name, filename):
            if "/" in seg or "\\" in seg or ".." in seg:
                return self._send_json(400, {"error": "非法路径"})
        job_dir = storage.resolve_article_job_dir(job_dir_name)
        if not job_dir:
            return self._send_json(404, {"error": "图片不存在"})
        img_path = (job_dir / "images" / filename).resolve()
        root = config.ARTICLES_DIR.resolve()
        if not str(img_path).startswith(str(root)) or not img_path.is_file():
            return self._send_json(404, {"error": "图片不存在"})
        ctype = mimetypes.guess_type(str(img_path))[0] or "application/octet-stream"
        self._send_bytes(200, img_path.read_bytes(), ctype, cache="public, max-age=3600")

    def _serve_static(self, req_path: str) -> None:
        rel = req_path.lstrip("/") or "index.html"
        target = (config.SITE_PUBLIC_DIR / rel).resolve()
        root = config.SITE_PUBLIC_DIR.resolve()
        if not str(target).startswith(str(root)) or not target.is_file():
            return self._send_json(404, {"error": f"文件不存在: {req_path}"})
        if target.suffix == ".webmanifest":
            ctype = "application/manifest+json; charset=utf-8"
        else:
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype == "application/javascript":
                ctype += "; charset=utf-8"
        self._send_bytes(200, target.read_bytes(), ctype, cache="no-cache")


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def main() -> None:
    config.ensure_runtime_dirs()
    article_chat.CHAT_MANAGER.ensure_ready()
    # Warm up initial seed data
    issues = storage.load_issues()
    tools = config.detect_cli_tools()
    server = ReusableThreadingHTTPServer((config.HOST, config.PORT), ApiHandler)
    print(f"Personal Topic Desk Backend listening on http://{config.HOST}:{config.PORT}")
    print(f"  Static UI : http://{config.HOST}:{config.PORT}/v2-riso-editorial.html")
    print(f"  Health API: http://{config.HOST}:{config.PORT}/api/health")
    print(f"  Issues    : {len(issues)} loaded")
    print(f"  CLI tools : agy={tools['agy']['available']} ({tools['agy']['path']}), codex={tools['codex']['available']} ({tools['codex']['path']})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        server.server_close()


if __name__ == "__main__":
    main()
