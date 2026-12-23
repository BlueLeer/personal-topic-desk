#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Asynchronous job manager with live log buffering, SSE fan-out, and process cancellation."""

import concurrent.futures
import os
import queue
import signal
import subprocess
import threading
import uuid
from typing import Any, Dict, List, Optional

import collector
import config
import storage
import translator


class JobManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._collect_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=config.MAX_COLLECT_WORKERS, thread_name_prefix="collect"
        )
        self._translate_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=config.MAX_TRANSLATE_WORKERS, thread_name_prefix="translate"
        )
        self._logs: Dict[str, List[str]] = {}
        self._subscribers: Dict[str, List[queue.Queue]] = {}
        self._processes: Dict[str, subprocess.Popen] = {}
        self._cancel_events: Dict[str, threading.Event] = {}

        # Recover stale running/queued jobs after a server restart
        self._mark_stale_jobs()

    def _mark_stale_jobs(self) -> None:
        jobs = storage.load_jobs()
        changed = False
        for jid, j in jobs.items():
            if j.get("status") in ("queued", "running"):
                j["status"] = "failed"
                j["error"] = "后端服务重启，任务已中断（可重新发起以续跑）"
                j["updatedAt"] = storage.now_iso()
                changed = True
        if changed:
            storage.save_jobs(jobs)

    def _emit_log(self, job_id: str, line: str) -> None:
        ts = storage.now_iso()[11:19]
        formatted = f"[{ts}] {line}"
        with self._lock:
            buf = self._logs.setdefault(job_id, [])
            buf.append(formatted)
            if len(buf) > 500:
                del buf[: len(buf) - 500]
            subs = list(self._subscribers.get(job_id, []))

        # Append to disk log
        try:
            log_path = config.LOGS_DIR / f"{job_id}.log"
            with log_path.open("a", encoding="utf-8") as f:
                f.write(formatted + "\n")
        except Exception:
            pass

        # Update concise progress string on job record
        storage.update_job(job_id, {"progress": line[:160]})

        for q in subs:
            try:
                q.put_nowait({"event": "log", "data": {"line": formatted}})
            except Exception:
                pass

    def _emit_status(self, job_id: str, job_snapshot: Dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers.get(job_id, []))
        for q in subs:
            try:
                q.put_nowait({"event": "status", "data": job_snapshot})
            except Exception:
                pass

    def subscribe(self, job_id: str) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.setdefault(job_id, []).append(q)
        return q

    def unsubscribe(self, job_id: str, q: queue.Queue) -> None:
        with self._lock:
            subs = self._subscribers.get(job_id)
            if subs and q in subs:
                subs.remove(q)

    def get_logs(self, job_id: str, tail: int = 200) -> List[str]:
        with self._lock:
            if job_id in self._logs:
                return list(self._logs[job_id][-tail:])
        log_path = config.LOGS_DIR / f"{job_id}.log"
        if log_path.exists():
            lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            return lines[-tail:]
        return []

    def submit_collect(self, params: Dict[str, Any]) -> Dict[str, Any]:
        topic = (params.get("topic") or "").strip()
        if not topic:
            raise ValueError("请提供采集主题 `topic`")

        job_id = f"col-{uuid.uuid4().hex[:10]}"
        record = {
            "id": job_id,
            "kind": "collect",
            "status": "queued",
            "params": {
                "topic": topic,
                "audience": (params.get("audience") or "AI 爱好者 · 独立开发者").strip(),
                "keywords": params.get("keywords") or [],
                "channels": params.get("channels") or ["RSS", "Hacker News", "GitHub", "Web"],
                "customRss": params.get("customRss") or [],
                "windowDays": int(params.get("windowDays") or 10),
                "maxItems": int(params.get("maxItems") or 20),
                "useAiCuration": bool(params.get("useAiCuration", False)),
                "aiEngine": (params.get("aiEngine") or "agy").strip().lower(),
            },
            "progress": "已入队，等待开始采集...",
            "createdAt": storage.now_iso(),
            "updatedAt": storage.now_iso(),
            "result": None,
            "error": None,
        }
        storage.update_job(job_id, record)
        self._collect_pool.submit(self._run_collect_job, job_id, record["params"])
        return record

    def _run_collect_job(self, job_id: str, params: Dict[str, Any]) -> None:
        snap = storage.update_job(job_id, {"status": "running", "progress": "开始多源采集..."})
        self._emit_status(job_id, snap)
        try:
            issue = collector.run_collection(
                topic=params["topic"],
                audience=params["audience"],
                keywords=params.get("keywords"),
                channels=params.get("channels"),
                custom_rss=params.get("customRss"),
                window_days=params.get("windowDays", 10),
                max_items=params.get("maxItems", 20),
                use_ai_curation=params.get("useAiCuration", False),
                ai_engine=params.get("aiEngine", "agy"),
                log=lambda m: self._emit_log(job_id, m),
            )
            item_count = sum(len(s["items"]) for s in issue["sections"])
            if item_count == 0:
                ch_errs = [str(e).strip() for e in (issue.get("channelErrors") or []) if str(e).strip()]
                if ch_errs:
                    err_msg = "；".join(ch_errs)
                else:
                    err_msg = (
                        f"本次采集未命中可用内容（原始线索 {issue.get('rawCount', 0)} 条，精选 0 条），"
                        "未写入空白主题。请检查勾选的采集渠道、适当放宽时间窗或调整关键词后重试。"
                    )
                self._emit_log(job_id, f"[错误] {err_msg}")
                snap = storage.update_job(
                    job_id,
                    {
                        "status": "failed",
                        "progress": "未采到可用内容（0 条）",
                        "error": err_msg,
                        "result": {
                            "date": issue["date"],
                            "topicId": issue["topicId"],
                            "topicName": issue["topicName"],
                            "rawCount": issue["rawCount"],
                            "itemCount": 0,
                        },
                    },
                )
                self._emit_status(job_id, snap)
                return

            storage.upsert_issue(issue)
            snap = storage.update_job(
                job_id,
                {
                    "status": "completed",
                    "progress": f"采集完成，共精选 {item_count} 条",
                    "result": {
                        "date": issue["date"],
                        "topicId": issue["topicId"],
                        "topicName": issue["topicName"],
                        "rawCount": issue["rawCount"],
                        "itemCount": item_count,
                        "issue": issue,
                    },
                },
            )
            self._emit_status(job_id, snap)
        except Exception as e:
            self._emit_log(job_id, f"[错误] {e}")
            snap = storage.update_job(
                job_id,
                {"status": "failed", "progress": "采集失败", "error": str(e)},
            )
            self._emit_status(job_id, snap)

    def submit_ingest(self, params: Dict[str, Any]) -> Dict[str, Any]:
        url = str(params.get("url") or "").strip()
        if not url:
            raise ValueError("请提供文章原文链接 `url`")
        if not (url.startswith("http://") or url.startswith("https://")):
            raise ValueError("仅支持有效的 `http://` 或 `https://` 链接")

        job_id = f"ing-{uuid.uuid4().hex[:10]}"
        clean_params = {
            "url": url,
            "date": str(params.get("date") or "").strip(),
            "topicId": str(params.get("topicId") or "").strip(),
            "topicName": str(params.get("topicName") or "").strip(),
            "audience": str(params.get("audience") or "").strip(),
            "sectionKey": str(params.get("sectionKey") or "").strip(),
            "title": str(params.get("title") or "").strip(),
            "snippet": str(params.get("snippet") or params.get("note") or "").strip(),
            "useAiSummary": bool(params.get("useAiSummary", True)),
            "aiEngine": str(params.get("aiEngine") or "agy").strip().lower(),
            "overwrite": bool(params.get("overwrite", False)),
            "autoTranslate": bool(params.get("autoTranslate", False)),
            "translateImages": bool(params.get("translateImages", False)),
            "exportObsidian": bool(params.get("exportObsidian", False)),
            "alsoBookmark": bool(params.get("alsoBookmark", False)),
            "learningTags": params.get("learningTags") if isinstance(params.get("learningTags"), list) else [],
        }
        record = {
            "id": job_id,
            "kind": "ingest",
            "status": "queued",
            "params": clean_params,
            "progress": "已入队，等待抓取目标页面…",
            "createdAt": storage.now_iso(),
            "updatedAt": storage.now_iso(),
            "result": None,
            "error": None,
        }
        storage.update_job(job_id, record)
        self._collect_pool.submit(self._run_ingest_job, job_id, clean_params)
        return record

    def _run_ingest_job(self, job_id: str, params: Dict[str, Any]) -> None:
        import ingest

        snap = storage.update_job(job_id, {"status": "running", "progress": "开始手动收编…"})
        self._emit_status(job_id, snap)
        try:
            res = ingest.ingest_single_item(params, log=lambda m: self._emit_log(job_id, m))
            item_title = (res.get("item") or {}).get("title") or params.get("url") or ""
            prog = (
                f"链接已在专题中（已定位）：{item_title[:48]}"
                if res.get("deduplicated")
                else f"收编完成：{item_title[:48]}"
            )
            snap = storage.update_job(
                job_id,
                {
                    "status": "completed",
                    "progress": prog,
                    "result": res,
                },
            )
            self._emit_status(job_id, snap)
        except Exception as e:
            self._emit_log(job_id, f"[错误] {e}")
            snap = storage.update_job(
                job_id,
                {"status": "failed", "progress": "手动收编失败", "error": str(e)},
            )
            self._emit_status(job_id, snap)

    def submit_translate(self, params: Dict[str, Any]) -> Dict[str, Any]:
        url = (params.get("url") or "").strip()
        if not url:
            raise ValueError("请提供文章原文链接 `url`")
        engine = (params.get("engine") or "agy").strip().lower()
        if engine not in ("agy", "codex"):
            raise ValueError("`engine` 仅支持 'agy' 或 'codex'")

        force = bool(params.get("force", False))
        norm = storage.normalize_url(url)

        # Deduplicate active job for same URL
        for existing in storage.list_jobs(kind="translate", limit=100):
            if existing.get("status") in ("queued", "running"):
                if storage.normalize_url(existing.get("params", {}).get("url", "")) == norm:
                    return existing

        # Reuse already completed translation on disk unless force=True
        if not force:
            disk_map = storage.scan_existing_translations()
            if norm in disk_map and disk_map[norm].get("status") == "completed":
                job_id = f"trn-{uuid.uuid4().hex[:10]}"
                reused = storage.update_job(
                    job_id,
                    {
                        "id": job_id,
                        "kind": "translate",
                        "status": "completed",
                        "reused": True,
                        "params": {
                            "url": url,
                            "articleId": params.get("articleId") or "",
                            "title": params.get("title") or disk_map[norm].get("title", ""),
                            "engine": engine,
                            "exportObsidian": bool(params.get("exportObsidian", True)),
                        },
                        "progress": "已命中本地已完成译文，直接复用",
                        "createdAt": storage.now_iso(),
                        "result": {
                            "engine": engine,
                            "url": url,
                            "reused": True,
                            "artifact": disk_map[norm],
                        },
                        "error": None,
                    },
                )
                return reused

        # Validate CLI availability upfront so UI gets immediate clear feedback
        tools = config.detect_cli_tools()
        if not tools.get(engine, {}).get("available"):
            raise RuntimeError(f"本机未检测到 `{engine}` CLI，请先安装或切换另一个引擎。")

        job_id = f"trn-{uuid.uuid4().hex[:10]}"
        cancel_ev = threading.Event()
        with self._lock:
            self._cancel_events[job_id] = cancel_ev

        record = {
            "id": job_id,
            "kind": "translate",
            "status": "queued",
            "reused": False,
            "params": {
                "url": url,
                "articleId": params.get("articleId") or "",
                "title": (params.get("title") or "").strip(),
                "engine": engine,
                "exportObsidian": bool(params.get("exportObsidian", True)),
                "translateImages": bool(params.get("translateImages", True)),
                "extraInstructions": (params.get("extraInstructions") or "").strip(),
            },
            "progress": f"已入队，等待 {engine} CLI 执行图文翻译...",
            "createdAt": storage.now_iso(),
            "updatedAt": storage.now_iso(),
            "result": None,
            "error": None,
        }
        storage.update_job(job_id, record)
        self._translate_pool.submit(self._run_translate_job, job_id, record["params"], cancel_ev)
        return record

    def _run_translate_job(self, job_id: str, params: Dict[str, Any], cancel_ev: threading.Event) -> None:
        if cancel_ev.is_set():
            snap = storage.update_job(job_id, {"status": "cancelled", "progress": "已取消"})
            self._emit_status(job_id, snap)
            return

        snap = storage.update_job(
            job_id,
            {"status": "running", "progress": f"正在运行 {params['engine']} CLI（translate-illustrated-article）..."},
        )
        self._emit_status(job_id, snap)

        def _reg_proc(proc: subprocess.Popen) -> None:
            with self._lock:
                self._processes[job_id] = proc

        try:
            result = translator.run_translation_cli(
                url=params["url"],
                title=params.get("title", ""),
                engine=params["engine"],
                export_obsidian=params.get("exportObsidian", True),
                translate_images=params.get("translateImages", True),
                extra_instructions=params.get("extraInstructions", ""),
                log=lambda m: self._emit_log(job_id, m),
                register_process=_reg_proc,
                cancel_event=cancel_ev,
            )
            snap = storage.update_job(
                job_id,
                {
                    "status": "completed",
                    "progress": "图文翻译完成",
                    "result": result,
                },
            )
            self._emit_status(job_id, snap)
        except Exception as e:
            status = "cancelled" if cancel_ev.is_set() else "failed"
            self._emit_log(job_id, f"[结束:{status}] {e}")
            snap = storage.update_job(
                job_id,
                {"status": status, "progress": "已取消" if status == "cancelled" else "翻译失败", "error": str(e)},
            )
            self._emit_status(job_id, snap)
        finally:
            with self._lock:
                self._processes.pop(job_id, None)
                self._cancel_events.pop(job_id, None)

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        job = storage.get_job(job_id)
        if not job:
            raise KeyError(f"任务不存在: {job_id}")
        if job.get("status") not in ("queued", "running"):
            return job

        with self._lock:
            ev = self._cancel_events.get(job_id)
            if ev:
                ev.set()
            proc = self._processes.get(job_id)

        if proc and proc.poll() is None:
            self._emit_log(job_id, "[取消] 正在终止 CLI 子进程...")
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass

        snap = storage.update_job(job_id, {"status": "cancelled", "progress": "已取消"})
        self._emit_status(job_id, snap)
        return snap


MANAGER = JobManager()
