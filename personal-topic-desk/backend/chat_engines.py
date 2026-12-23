#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strictly isolated dual-CLI adapter (Codex CLI & Antigravity agy CLI) for article companion chat.

Security & isolation invariants:
- Never reuses translator.py high-privilege flags (`--dangerously-skip-permissions` / `danger-full-access`).
- Runs every turn inside a fresh empty temporary directory (`cwd=tmpdir`), never the repo root.
- Never mounts Obsidian or personal data directories.
- Uses a minimal environment whitelist and `shell=False` argument lists.
- Never streams raw CLI tool logs or internal thinking tokens back to the user.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import config

_SAFE_ENV_KEYS = (
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TZ",
    "TERM",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "CODEX_HOME",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
)


@dataclass
class ChatEngineResult:
    ok: bool
    text: str = ""
    error_code: str = ""
    error_message: str = ""
    cancelled: bool = False


def get_available_engines() -> Dict[str, Any]:
    tools = config.detect_cli_tools()
    engines = {
        "agy": {
            "id": "agy",
            "label": "Antigravity",
            "shortLabel": "agy",
            "available": bool(tools.get("agy", {}).get("available")),
            "streaming": True,
        },
        "codex": {
            "id": "codex",
            "label": "Codex",
            "shortLabel": "codex",
            "available": bool(tools.get("codex", {}).get("available")),
            "streaming": False,
        },
    }
    default_engine = "codex" if engines["codex"]["available"] else ("agy" if engines["agy"]["available"] else "")
    return {"engines": engines, "defaultEngine": default_engine}


def _build_minimal_env() -> Dict[str, str]:
    env: Dict[str, str] = {}
    for k in _SAFE_ENV_KEYS:
        v = os.environ.get(k)
        if v is not None:
            env[k] = v
    extra_path = f"{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    orig_path = os.environ.get("PATH", "")
    env["PATH"] = f"{extra_path}:{orig_path}" if orig_path else extra_path
    env["PYTHONUNBUFFERED"] = "1"
    return env


def terminate_process_group(proc: Optional[subprocess.Popen]) -> None:
    if not proc or proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=2.5)
        return
    except Exception:
        pass
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def classify_error(engine: str, raw_err: str, returncode: int) -> tuple[str, str]:
    low = (raw_err or "").lower()
    eng_name = "Codex" if engine == "codex" else "Antigravity"
    if (
        "429" in low
        or "resource_exhausted" in low
        or "quota" in low
        or "rate limit" in low
        or "rate_limit" in low
        or "too many requests" in low
        or "usage limit" in low
    ):
        reset_m = re.search(r"resets?\s+in\s+([0-9a-zA-Z\s]+?)[\.\n\"]", raw_err or "", re.IGNORECASE)
        hint = f"（预计 {reset_m.group(1).strip()} 后恢复）" if reset_m else ""
        return "quota_exceeded", f"{eng_name} 当前额度已达上限{hint}，问题与引用已保留。"
    if (
        "unauthorized" in low
        or "401" in low
        or "not logged in" in low
        or "login" in low and "required" in low
        or "authentication" in low
        or "api key" in low
    ):
        return "auth_error", f"{eng_name} 登录状态失效或未认证，请先在终端重新登录。"
    if "context length" in low or "too long" in low or "maximum context" in low or "token limit" in low:
        return "context_limit", "本次上下文超出模型限制，建议改用「选段提问」或清空部分历史。"
    if "argument list too long" in low or "e2big" in low:
        return "context_limit", "文章上下文过长，请缩小提问范围或改用 Codex 引擎重试。"
    snippet = ""
    for line in reversed((raw_err or "").splitlines()):
        ln = line.strip()
        if ln and not ln.startswith("WARNING:") and not ln.startswith("- To "):
            snippet = ln[:160]
            break
    detail = f"：{snippet}" if snippet else f"（退出码 {returncode}）"
    return "cli_error", f"{eng_name} 调用失败{detail}"


def _clamp_utf8_bytes(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8", errors="ignore")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def run_chat_engine(
    engine: str,
    prompt: str,
    on_delta: Optional[Callable[[str], None]] = None,
    register_process: Optional[Callable[[subprocess.Popen], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout_sec: Optional[int] = None,
) -> ChatEngineResult:
    """Execute one isolated Q&A turn using `codex` or `agy` CLI."""
    engine = (engine or "").strip().lower()
    if engine not in ("agy", "codex"):
        return ChatEngineResult(ok=False, error_code="invalid_engine", error_message=f"不支持的引擎: {engine}")

    tools = config.detect_cli_tools()
    info = tools.get(engine) or {}
    bin_path = info.get("path")
    if not info.get("available") or not bin_path:
        eng_name = "Codex" if engine == "codex" else "Antigravity"
        return ChatEngineResult(ok=False, error_code="cli_unavailable", error_message=f"本机未检测到 {eng_name} CLI")

    timeout = int(timeout_sec or config.CHAT_TIMEOUT_SEC)
    env = _build_minimal_env()

    if engine == "codex":
        cmd = [
            bin_path,
            "-a",
            "never",
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "-s",
            "read-only",
            "-c",
            'model_reasoning_effort="low"',
            "--json",
            "-",
        ]
        use_stdin = True
    else:
        # Hard guard well below macOS ARG_MAX (1MB)
        safe_prompt = _clamp_utf8_bytes(prompt, 90000)
        cmd = [
            bin_path,
            "--sandbox",
            "--disable-slash-commands",
            "--effort",
            "low",
            "--output-format",
            "stream-json",
            f"--print={safe_prompt}",
        ]
        use_stdin = False

    with tempfile.TemporaryDirectory(prefix=f"ptd_chat_{engine}_") as sandbox_dir:
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=sandbox_dir,
                stdin=subprocess.PIPE if use_stdin else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
                start_new_session=True,
            )
        except OSError as e:
            code, msg = classify_error(engine, str(e), -1)
            return ChatEngineResult(ok=False, error_code=code, error_message=msg)

        if register_process:
            register_process(proc)

        if use_stdin and proc.stdin is not None:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except Exception:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

        stderr_lines: List[str] = []

        def _drain_stderr() -> None:
            if not proc.stderr:
                return
            try:
                for ln in proc.stderr:
                    if len(stderr_lines) < 80:
                        stderr_lines.append(ln.rstrip("\r\n"))
            except Exception:
                pass

        t_err = threading.Thread(target=_drain_stderr, daemon=True)
        t_err.start()

        timed_out = False

        def _on_timeout() -> None:
            nonlocal timed_out
            timed_out = True
            terminate_process_group(proc)

        timer = threading.Timer(timeout, _on_timeout)
        timer.daemon = True
        timer.start()

        accum_chunks: List[str] = []
        final_response = ""
        parsed_error = ""

        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if cancel_event and cancel_event.is_set():
                    terminate_process_group(proc)
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    if "error:" in line.lower() or "agy_error" in line.lower() or "429" in line:
                        stderr_lines.append(line)
                    continue

                if engine == "agy":
                    ev = obj.get("event")
                    if ev == "step_update":
                        su = obj.get("step_update") or {}
                        if su.get("step_type") == "agent_response":
                            delta = su.get("text_delta")
                            if isinstance(delta, str) and delta:
                                accum_chunks.append(delta)
                                if on_delta:
                                    on_delta(delta)
                    elif ev == "result":
                        res = obj.get("result") or {}
                        st = str(res.get("status") or "").upper()
                        if st == "SUCCESS":
                            resp = res.get("response")
                            if isinstance(resp, str) and resp.strip():
                                final_response = resp
                        else:
                            err_txt = str(res.get("error") or res.get("message") or "").strip()
                            if err_txt:
                                parsed_error = err_txt
                else:
                    ev_type = obj.get("type")
                    if ev_type == "item.completed":
                        item = obj.get("item") or {}
                        if item.get("type") == "agent_message":
                            txt = item.get("text")
                            if isinstance(txt, str) and txt.strip():
                                final_response = txt
                                accum_chunks.append(txt)
                                if on_delta:
                                    on_delta(txt)
                    elif ev_type in ("error", "turn.failed"):
                        err_obj = obj.get("error")
                        if isinstance(err_obj, dict):
                            parsed_error = str(err_obj.get("message") or json.dumps(err_obj, ensure_ascii=False))
                        elif isinstance(err_obj, str):
                            parsed_error = err_obj
                        elif obj.get("message"):
                            parsed_error = str(obj.get("message"))

            proc.wait()
        finally:
            timer.cancel()
            t_err.join(timeout=1.5)

        streamed_text = "".join(accum_chunks).strip()
        answer_text = (final_response or streamed_text).strip()

        if cancel_event and cancel_event.is_set():
            return ChatEngineResult(
                ok=False,
                text=answer_text,
                error_code="cancelled",
                error_message="已停止回答",
                cancelled=True,
            )

        if timed_out:
            return ChatEngineResult(
                ok=False,
                text=answer_text,
                error_code="timeout",
                error_message=f"回答超时（超过 {timeout} 秒），可重试或缩小引用段落。",
            )

        if proc.returncode == 0 and answer_text and not parsed_error:
            return ChatEngineResult(ok=True, text=answer_text)

        raw_err = "\n".join([x for x in [parsed_error, "\n".join(stderr_lines)] if x]).strip()
        if not raw_err and not answer_text:
            return ChatEngineResult(ok=False, error_code="empty_response", error_message="模型返回了空内容，请重试。")
        code, friendly = classify_error(engine, raw_err, proc.returncode)
        return ChatEngineResult(ok=False, text=answer_text, error_code=code, error_message=friendly)
