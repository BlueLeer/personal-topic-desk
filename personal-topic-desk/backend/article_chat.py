#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Independent companion-chat manager for per-article AI Q&A (isolated from job_manager)."""

from __future__ import annotations

import queue
import subprocess
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

import chat_context
import chat_engines
import chat_storage
import config


class ArticleChatManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sem = threading.Semaphore(max(1, int(config.MAX_CHAT_WORKERS)))
        self._subs: Dict[str, List[queue.Queue]] = {}
        self._procs: Dict[str, subprocess.Popen] = {}
        self._cancel_events: Dict[str, threading.Event] = {}
        self._live_partial: Dict[str, str] = {}
        self._initialized = False

    def ensure_ready(self) -> None:
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            chat_storage.init_db()
            chat_storage.mark_interrupted_runs()
            self._initialized = True

    def get_engines(self) -> Dict[str, Any]:
        self.ensure_ready()
        return chat_engines.get_available_engines()

    def resolve_and_load(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self.ensure_ready()
        article_ctx = chat_context.resolve_article(
            article_id=str(payload.get("articleId") or ""),
            job_dir_name=str(payload.get("jobDirName") or payload.get("dir") or ""),
            url=str(payload.get("url") or ""),
            bookmark_url=str(payload.get("bookmark") or payload.get("bookmarkUrl") or ""),
        )
        conv = chat_storage.get_or_create_conversation(
            article_key=article_ctx["articleKey"],
            source_url=article_ctx["sourceUrl"],
            title=article_ctx["title"],
            job_dir=article_ctx["jobDirName"],
        )
        limit = int(payload.get("limit") or 30)
        msg_page = chat_storage.list_messages(conv["id"], limit=limit)
        active_run = chat_storage.get_active_run_for_conversation(conv["id"])
        if active_run:
            with self._lock:
                live = self._live_partial.get(active_run["id"])
                if live:
                    active_run["partialText"] = live

        eng = chat_engines.get_available_engines()
        return {
            "article": {
                "articleKey": article_ctx["articleKey"],
                "sourceUrl": article_ctx["sourceUrl"],
                "title": article_ctx["title"],
                "jobDirName": article_ctx["jobDirName"],
                "hasFullText": article_ctx["hasFullText"],
                "completeness": article_ctx["completeness"],
                "articleHash": article_ctx["articleHash"],
                "totalChars": article_ctx["totalChars"],
            },
            "conversation": conv,
            "messages": msg_page["messages"],
            "hasMore": msg_page["hasMore"],
            "totalCount": msg_page["totalCount"],
            "activeRun": active_run,
            "engines": eng["engines"],
            "defaultEngine": eng["defaultEngine"],
        }

    def list_messages(self, conv_id: str, limit: int = 30, before_id: Optional[str] = None) -> Dict[str, Any]:
        self.ensure_ready()
        conv = chat_storage.get_conversation(conv_id)
        if not conv:
            raise KeyError(f"对话不存在: {conv_id}")
        page = chat_storage.list_messages(conv_id, limit=limit, before_id=before_id)
        return {"conversation": conv, **page}

    def clear_conversation(self, conv_id: str) -> Dict[str, Any]:
        self.ensure_ready()
        active = chat_storage.get_active_run_for_conversation(conv_id)
        if active:
            self.cancel_run(active["id"])
        return chat_storage.clear_conversation(conv_id)

    def delete_turn(self, conv_id: str, turn_id: str) -> Dict[str, Any]:
        self.ensure_ready()
        return chat_storage.delete_turn(conv_id, turn_id)

    def subscribe(self, run_id: str) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=256)
        with self._lock:
            self._subs.setdefault(run_id, []).append(q)
        return q

    def unsubscribe(self, run_id: str, q: queue.Queue) -> None:
        with self._lock:
            arr = self._subs.get(run_id)
            if arr and q in arr:
                arr.remove(q)
            if arr is not None and not arr:
                self._subs.pop(run_id, None)

    def _emit(self, run_id: str, event: str, data: Any) -> None:
        with self._lock:
            subs = list(self._subs.get(run_id, []))
        for q in subs:
            try:
                q.put_nowait({"event": event, "data": data})
            except queue.Full:
                pass

    def get_run_snapshot(self, run_id: str) -> Optional[Dict[str, Any]]:
        self.ensure_ready()
        run = chat_storage.get_run(run_id)
        if not run:
            return None
        with self._lock:
            live = self._live_partial.get(run_id)
            if live and run["status"] in ("queued", "running"):
                run["partialText"] = live
        if run.get("assistantMessageId"):
            run["assistantMessage"] = chat_storage.get_message(run["assistantMessageId"])
        return run

    def submit_turn(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self.ensure_ready()
        question = str(payload.get("question") or "").strip()
        if not question:
            raise ValueError("请输入你的问题")
        if len(question) > chat_context.MAX_QUESTION_CHARS:
            raise ValueError(f"问题长度不能超过 {chat_context.MAX_QUESTION_CHARS} 字")

        engine = str(payload.get("engine") or "").strip().lower()
        eng_info = chat_engines.get_available_engines()
        if not engine:
            engine = eng_info["defaultEngine"]
        if engine not in ("agy", "codex"):
            raise ValueError("引擎仅支持 codex 或 agy")
        if not eng_info["engines"][engine]["available"]:
            raise ValueError(f"本机未检测到 {eng_info['engines'][engine]['label']} CLI")

        scope = str(payload.get("scope") or "full").strip().lower()
        if scope not in ("full", "paragraph", "selection"):
            scope = "full"

        answer_style = str(payload.get("answerStyle") or "brief").strip().lower()
        if answer_style not in ("brief", "detail", "example"):
            answer_style = "brief"

        anchor_raw = payload.get("anchor")
        anchor: Dict[str, Any] = {}
        if isinstance(anchor_raw, dict):
            q_txt = str(anchor_raw.get("quote") or "").strip()
            if len(q_txt) > chat_context.MAX_QUOTE_CHARS:
                raise ValueError(f"单次引用文字不能超过 {chat_context.MAX_QUOTE_CHARS} 字，请缩小选中范围")
            if q_txt:
                anchor = {
                    "kind": str(anchor_raw.get("kind") or scope),
                    "quote": q_txt,
                    "heading": str(anchor_raw.get("heading") or "").strip()[:160],
                    "prefix": str(anchor_raw.get("prefix") or "").strip()[:120],
                    "suffix": str(anchor_raw.get("suffix") or "").strip()[:120],
                    "contextBefore": str(anchor_raw.get("contextBefore") or "").strip()[:900],
                    "contextAfter": str(anchor_raw.get("contextAfter") or "").strip()[:900],
                    "blockIndex": anchor_raw.get("blockIndex"),
                }
        if scope in ("paragraph", "selection") and not anchor.get("quote"):
            scope = "full"

        # Resolve conversation and authoritative disk article context
        conv_id = str(payload.get("conversationId") or "").strip()
        existing_conv = chat_storage.get_conversation(conv_id) if conv_id else None

        article_ctx = chat_context.resolve_article(
            article_id=str(payload.get("articleId") or ""),
            job_dir_name=str(payload.get("jobDirName") or payload.get("dir") or (existing_conv or {}).get("lastJobDir") or ""),
            url=str(payload.get("url") or (existing_conv or {}).get("sourceUrl") or ""),
            bookmark_url=str(payload.get("bookmark") or payload.get("bookmarkUrl") or ""),
        )
        if existing_conv and existing_conv["articleKey"] != article_ctx["articleKey"]:
            raise ValueError("对话与当前文章不匹配，请刷新页面后重试")

        conv = existing_conv or chat_storage.get_or_create_conversation(
            article_key=article_ctx["articleKey"],
            source_url=article_ctx["sourceUrl"],
            title=article_ctx["title"],
            job_dir=article_ctx["jobDirName"],
        )

        # Store only compact anchor fields in DB (strip long contextBefore/After)
        stored_anchor = None
        if anchor:
            stored_anchor = {
                "kind": anchor["kind"],
                "quote": anchor["quote"],
                "heading": anchor["heading"],
                "prefix": anchor["prefix"],
                "suffix": anchor["suffix"],
                "blockIndex": anchor["blockIndex"],
                "articleHash": article_ctx["articleHash"],
            }

        history = chat_storage.get_recent_completed_history(conv["id"], max_turns=6, max_chars=3400)
        bundle = chat_context.build_prompt_bundle(
            article_ctx=article_ctx,
            question=question,
            history=history,
            scope=scope,
            anchor=anchor,
            answer_style=answer_style,
        )

        request_id = str(payload.get("requestId") or "").strip() or f"req-{uuid.uuid4().hex[:16]}"
        user_msg, run, reused = chat_storage.create_turn_and_run(
            conversation_id=conv["id"],
            request_id=request_id,
            engine=engine,
            question=question,
            scope=scope,
            answer_style=answer_style,
            anchor=stored_anchor,
            article_hash=article_ctx["articleHash"],
            coverage=bundle["coverage"],
            coverage_label=bundle["coverageLabel"],
        )
        if reused:
            return {
                "conversation": conv,
                "userMessage": user_msg,
                "run": run,
                "reused": True,
            }

        run_id = run["id"]
        cancel_ev = threading.Event()
        with self._lock:
            self._cancel_events[run_id] = cancel_ev
            self._live_partial[run_id] = ""

        worker = threading.Thread(
            target=self._run_worker,
            args=(
                run_id,
                engine,
                bundle["prompt"],
                scope,
                answer_style,
                stored_anchor,
                article_ctx["articleHash"],
                bundle["coverage"],
                bundle["coverageLabel"],
                cancel_ev,
            ),
            daemon=True,
        )
        worker.start()

        return {
            "conversation": conv,
            "userMessage": user_msg,
            "run": run,
            "reused": False,
        }

    def _run_worker(
        self,
        run_id: str,
        engine: str,
        prompt: str,
        scope: str,
        answer_style: str,
        stored_anchor: Optional[Dict[str, Any]],
        article_hash: str,
        coverage: str,
        coverage_label: str,
        cancel_ev: threading.Event,
    ) -> None:
        self._emit(run_id, "queued", {"runId": run_id, "status": "queued", "engine": engine})
        acquired = False
        last_db_flush = 0.0
        try:
            self._sem.acquire()
            acquired = True
            if cancel_ev.is_set():
                run = chat_storage.finalize_run_terminal_error(run_id, "cancelled", "cancelled", "已停止回答")
                self._emit(run_id, "cancelled", {"run": run})
                return

            run = chat_storage.update_run_status(run_id, status="running")
            self._emit(run_id, "started", {"run": run})

            chunks: List[str] = []

            def _on_delta(delta: str) -> None:
                nonlocal last_db_flush
                chunks.append(delta)
                joined = "".join(chunks)
                with self._lock:
                    self._live_partial[run_id] = joined
                self._emit(run_id, "delta", {"runId": run_id, "delta": delta, "text": joined})
                now = time.monotonic()
                if now - last_db_flush >= 1.2:
                    last_db_flush = now
                    chat_storage.update_run_status(run_id, partial_text=joined)

            def _register_proc(p: subprocess.Popen) -> None:
                with self._lock:
                    self._procs[run_id] = p

            res = chat_engines.run_chat_engine(
                engine=engine,
                prompt=prompt,
                on_delta=_on_delta,
                register_process=_register_proc,
                cancel_event=cancel_ev,
            )

            if res.cancelled or cancel_ev.is_set():
                run = chat_storage.finalize_run_terminal_error(
                    run_id,
                    status="cancelled",
                    error_code="cancelled",
                    error_message="已停止回答",
                    partial_text=res.text,
                )
                self._emit(run_id, "cancelled", {"run": run})
            elif res.ok and res.text:
                run, msg = chat_storage.finalize_run_completed(
                    run_id=run_id,
                    content=res.text,
                    scope=scope,
                    answer_style=answer_style,
                    anchor=stored_anchor,
                    article_hash=article_hash,
                    coverage=coverage,
                    coverage_label=coverage_label,
                )
                self._emit(run_id, "completed", {"run": run, "message": msg})
            else:
                run = chat_storage.finalize_run_terminal_error(
                    run_id,
                    status="failed",
                    error_code=res.error_code or "cli_error",
                    error_message=res.error_message or "回答失败，请重试",
                    partial_text=res.text,
                )
                self._emit(run_id, "failed", {"run": run})
        except Exception as e:
            run = chat_storage.finalize_run_terminal_error(
                run_id,
                status="failed",
                error_code="internal_error",
                error_message=f"内部错误：{e}",
            )
            self._emit(run_id, "failed", {"run": run})
        finally:
            if acquired:
                self._sem.release()
            with self._lock:
                self._procs.pop(run_id, None)
                self._cancel_events.pop(run_id, None)
                self._live_partial.pop(run_id, None)

    def cancel_run(self, run_id: str) -> Dict[str, Any]:
        self.ensure_ready()
        run = chat_storage.get_run(run_id)
        if not run:
            raise KeyError(f"伴读任务不存在: {run_id}")
        if run["status"] in ("completed", "failed", "cancelled"):
            return run
        with self._lock:
            ev = self._cancel_events.get(run_id)
            if ev:
                ev.set()
            proc = self._procs.get(run_id)
            partial = self._live_partial.get(run_id, "")
        if proc:
            chat_engines.terminate_process_group(proc)
        updated = chat_storage.finalize_run_terminal_error(
            run_id,
            status="cancelled",
            error_code="cancelled",
            error_message="已停止回答",
            partial_text=partial,
        )
        self._emit(run_id, "cancelled", {"run": updated})
        return updated or run


CHAT_MANAGER = ArticleChatManager()
