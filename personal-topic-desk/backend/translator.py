#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Invoke local Antigravity (`agy`) or Codex (`codex`) CLI to run `translate-illustrated-article`."""

import datetime as dt
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

import config
import storage

VIDEO_HOST_PATTERNS = (
    re.compile(r"^https?://(?:www\.|m\.)?youtube\.com/(?:watch\?.*v=|shorts/|embed/)", re.I),
    re.compile(r"^https?://youtu\.be/[^/?#]+", re.I),
    re.compile(r"^https?://(?:www\.|player\.)?vimeo\.com/(?:video/)?\d+", re.I),
    re.compile(r"^https?://(?:www\.|m\.)?bilibili\.com/video/BV[0-9A-Za-z]+", re.I),
    re.compile(r"^https?://[^\s?#]+\.(?:mp4|webm|mov|m4v)(?:\?[^\s#]*)?$", re.I),
)


def is_standalone_video_url(url: str) -> bool:
    u = (url or "").strip()
    return any(p.search(u) for p in VIDEO_HOST_PATTERNS)


def _fetch_video_oembed(url: str) -> Dict[str, str]:
    """Fetch lightweight title/author metadata via public oEmbed (never downloads or watches video)."""
    u = (url or "").strip()
    oembed_url = ""
    if re.search(r"youtube\.com|youtu\.be", u, re.I):
        oembed_url = f"https://www.youtube.com/oembed?url={urllib.parse.quote(u, safe='')}&format=json"
    elif re.search(r"vimeo\.com", u, re.I):
        oembed_url = f"https://vimeo.com/api/oembed.json?url={urllib.parse.quote(u, safe='')}"
    if not oembed_url:
        return {}
    try:
        req = urllib.request.Request(oembed_url, headers={"User-Agent": "Personal-Topic-Desk/1.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(data, dict):
                return {
                    "title": str(data.get("title") or "").strip(),
                    "author": str(data.get("author_name") or "").strip(),
                    "author_url": str(data.get("author_url") or "").strip(),
                }
    except Exception:
        pass
    return {}


def _create_video_embed_artifact(
    url: str,
    title: str,
    export_obsidian: bool,
    log: Callable[[str], None],
) -> Dict[str, Any]:
    """Fast-path for standalone video URLs: skip watching/summarizing, generate an inline-player article."""
    log(f"[视频直出] 检测到独立视频链接，跳过观看与总结，直接生成内嵌播放器页面：{url}")
    meta = _fetch_video_oembed(url)
    display_title = (title or meta.get("title") or "视频内容").strip()
    orig_title = (meta.get("title") or display_title).strip()
    author = meta.get("author") or urllib.parse.urlsplit(url).netloc.replace("www.", "")
    author_url = meta.get("author_url") or ""
    today = dt.date.today().isoformat()

    slug_ascii = re.sub(r"[^a-zA-Z0-9]+", "-", orig_title.lower()).strip("-")[:36] or "video"
    short_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    job_dir = config.ARTICLES_DIR / today / f"{today}-{slug_ascii}-{short_id}"
    (job_dir / "work").mkdir(parents=True, exist_ok=True)
    (job_dir / "original").mkdir(parents=True, exist_ok=True)

    source_doc = {
        "source_url": url,
        "source_type": "video",
        "fetch_method": "video_embed",
        "completeness": "complete",
        "title": orig_title,
        "author": author,
        "author_url": author_url,
        "published_at": today,
        "blocks": [
            {"id": "b001", "type": "video", "url": url, "caption": orig_title},
            {
                "id": "b002",
                "type": "paragraph",
                "text": "This item is a video link. Embedded directly with an inline player without AI video summarization.",
            },
        ],
    }
    translated_doc = {
        "title_zh": display_title,
        "blocks": [
            {"id": "b001", "type": "video", "caption": display_title},
            {
                "id": "b002",
                "type": "paragraph",
                "text": "该条目为视频内容，已按配置跳过视频观看与内容总结，直接在上方内嵌原视频播放器供观看。",
            },
        ],
    }
    assets_doc = {"assets": []}

    (job_dir / "work" / "source.json").write_text(json.dumps(source_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (job_dir / "work" / "translated.json").write_text(json.dumps(translated_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (job_dir / "work" / "assets.json").write_text(json.dumps(assets_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (job_dir / "work" / "qa-report.md").write_text(
        f"# 质检报告\n\n- 模式：独立视频直出（内嵌播放器，不观看/不总结视频）\n- 原链接：{url}\n- 图片处理：0 张\n",
        encoding="utf-8",
    )

    render_script = config.SKILL_DIR / "scripts" / "render_md.py"
    validate_script = config.SKILL_DIR / "scripts" / "validate_output.py"
    export_script = config.SKILL_DIR / "scripts" / "export_obsidian.py"

    subprocess.run([sys.executable, str(render_script), str(job_dir)], check=True, capture_output=True, text=True)
    val = subprocess.run([sys.executable, str(validate_script), str(job_dir)], capture_output=True, text=True)
    if val.returncode != 0:
        log(f"[视频直出] 校验提示: {val.stdout or val.stderr}")

    if export_obsidian and export_script.is_file() and config.OBSIDIAN_ROOT.exists():
        exp = subprocess.run(
            [sys.executable, str(export_script), str(job_dir), "--obsidian-root", str(config.OBSIDIAN_ROOT)],
            capture_output=True,
            text=True,
        )
        if exp.returncode == 0:
            log("[视频直出] 已同步导出至 Obsidian")
        else:
            log(f"[视频直出] Obsidian 导出跳过: {(exp.stderr or exp.stdout).strip()[:160]}")

    norm = storage.normalize_url(url)
    artifact = storage.scan_existing_translations().get(norm)
    log(f"[翻译完成] 视频内嵌成品目录={job_dir.name}")
    return {
        "engine": "video-embed",
        "exitCode": 0,
        "url": url,
        "artifact": artifact,
        "summaryTail": f"视频直出完成：{job_dir}",
    }


def build_translation_prompt(
    url: str,
    title: str = "",
    export_obsidian: bool = True,
    translate_images: bool = True,
    extra_instructions: str = "",
) -> str:
    """Construct a strict non-interactive prompt following translate-illustrated-article SKILL.md."""
    img_mode_line = (
        "- 图片处理模式：完整图文汉化（普通信息图/流程图做图内中文替换，高风险数据图表/代码截图保留原图并附精炼中文译注；译注只写面向读者的内容，不要在正文写入降级理由或工程提示）。"
        if translate_images
        else "- 图片处理模式：**仅保留原图（关闭图内中文替换，大幅提速）**。请正常下载原文高清配图到 `images/` 并在 `article.zh.md` 中正确引用，**严禁调用 `image-generator` / Nano Banana 或任何生图/图内重绘工具**；若图片包含关键英文数据/图表/核心界面信息，可在图片下方附精炼的 `图中文字译注`（按功能区或图表要素概括，切忌把“按任务设定保留原图”等工程说明写进正文，也不要机械罗列几十个无关紧要的小按钮）。"
    )
    lines = [
        f"请严格阅读并完整执行技能文档：{config.SKILL_MD}（并务必遵循 references/translation.md 中的分文体翻译与排版规范）",
        "",
        "任务目标：将下面这篇英文文章/X 帖子按照 `translate-illustrated-article` 技能流程翻译为简体中文图文文章（包含正文翻译、术语表、配图处理、盲读质检、渲染与确定性校验）。",
        f"- 目标链接：{url}",
    ]
    if title:
        lines.append(f"- 参考标题：{title}")
    lines.extend([
        f"- 工作区根目录：{config.WORKSPACE_ROOT}",
        f"- 技能目录：{config.SKILL_DIR}",
        f"- 输出目录根路径：{config.ARTICLES_DIR}（`init_job.py` 会自动按当天日期归档至 `{config.ARTICLES_DIR}/YYYY-MM-DD/<job_dir>/`）",
        img_mode_line,
        f"- Obsidian 导出：{'完成后请运行 export_obsidian.py 同步到 ' + str(config.OBSIDIAN_ROOT) if export_obsidian else '本次跳过第 8 步 Obsidian 导出，仅在工作区 articles/ 生成成品。'}",
        "",
        "执行要求：",
        "1. 这是自动化后台任务，请直接执行全流程，不要停下来向用户确认。",
        "2. 严格遵守 Skill 中的安全规则：遇到登录墙、付费墙或人机校验/CAPTCHA 时立刻停止并明确说明原因，绝不尝试绕过。",
        "3. 视频处理规则：如遇视频链接或文章/推文中内嵌的视频（YouTube / Bilibili / Vimeo / mp4 / X 原生视频），严禁观看、转写或总结视频内容；只翻译页面文字，并在原位置以 `video` 块或独立一行 `[▶ 观看原视频](视频链接)` 保留视频地址，交由前端直接嵌入播放器。",
        "4. 阅读质量要求：先识别文章文体（技术博客 / 研究报告 / X 串推 / GitHub README / 提示词库），忠实保留作者语气与判断强度，核对数字/倍数/URL（避免中文与 URL 粘连）、保留目录锚点与标准脚注 `[^1]`，正文零工程杂音，完成后独立复读中文全文再交付。",
        "5. 最后请输出简明交付摘要，包含：生成的工作区目录路径（job_dir）、article.zh.md 路径、qa-report.md 路径、Obsidian 导出路径（如有）以及图片处理统计。",
    ])
    if extra_instructions.strip():
        lines.extend(["", f"补充要求：{extra_instructions.strip()}"])
    return "\n".join(lines)


def build_cli_command(engine: str, prompt: str) -> List[str]:
    """Build exact non-interactive CLI invocation for `agy` or `codex`."""
    tools = config.detect_cli_tools()
    engine = (engine or "agy").strip().lower()
    if engine not in ("agy", "codex"):
        raise ValueError(f"不支持的翻译引擎: {engine}（仅支持 'agy' 或 'codex'）")

    info = tools.get(engine, {})
    if not info.get("available") or not info.get("path"):
        other = "codex" if engine == "agy" else "agy"
        hint = f"（本机检测到 `{other}` 可用，可切换 engine='{other}'）" if tools.get(other, {}).get("available") else ""
        raise RuntimeError(f"本机未找到 `{engine}` CLI 可执行文件{hint}")

    bin_path = info["path"]
    add_dir_args: List[str] = []
    if config.OBSIDIAN_ROOT.exists():
        add_dir_args = ["--add-dir", str(config.OBSIDIAN_ROOT)]

    if engine == "agy":
        return [
            bin_path,
            "--mode",
            "auto",
            "--dangerously-skip-permissions",
            "--output-format",
            "text",
            *add_dir_args,
            f"--print={prompt}",
        ]
    else:
        return [
            bin_path,
            "exec",
            "-C",
            str(config.WORKSPACE_ROOT),
            "--skip-git-repo-check",
            "-s",
            "danger-full-access",
            *add_dir_args,
            prompt,
        ]


def run_translation_cli(
    url: str,
    title: str = "",
    engine: str = "agy",
    export_obsidian: bool = True,
    translate_images: bool = True,
    extra_instructions: str = "",
    log: Optional[Callable[[str], None]] = None,
    register_process: Optional[Callable[[subprocess.Popen], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Run local CLI subprocess and stream stdout/stderr to `log`."""
    logger = log or (lambda msg: None)
    if is_standalone_video_url(url):
        return _create_video_embed_artifact(
            url=url,
            title=title,
            export_obsidian=export_obsidian,
            log=logger,
        )
    if not config.SKILL_MD.exists():
        raise FileNotFoundError(f"未找到翻译技能文档: {config.SKILL_MD}")

    prompt = build_translation_prompt(
        url=url,
        title=title,
        export_obsidian=export_obsidian,
        translate_images=translate_images,
        extra_instructions=extra_instructions,
    )
    cmd = build_cli_command(engine=engine, prompt=prompt)
    logger(f"[翻译启动] 引擎={engine} | 图片汉化={'开启' if translate_images else '关闭(保留原图)'} | URL={url}")
    logger(f"[命令] {cmd[0]} {' '.join(cmd[1:-1])} <prompt({len(prompt)} chars)>")

    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    # Ensure user local bin & homebrew are in child PATH
    extra_path = f"{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/local/bin"
    env["PATH"] = f"{extra_path}:{env.get('PATH', '')}"

    proc = subprocess.Popen(
        cmd,
        cwd=str(config.WORKSPACE_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
        start_new_session=True,
    )
    if register_process:
        register_process(proc)

    output_tail: List[str] = []
    timed_out = False

    def _timeout_killer():
        nonlocal timed_out
        if proc.poll() is None:
            timed_out = True
            logger(f"[超时] 翻译任务超过 {config.TRANSLATE_TIMEOUT_SEC} 秒，正在终止子进程...")
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                proc.terminate()

    timer = threading.Timer(config.TRANSLATE_TIMEOUT_SEC, _timeout_killer)
    timer.daemon = True
    timer.start()

    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\r\n")
            if line:
                logger(line)
                output_tail.append(line)
                if len(output_tail) > 80:
                    output_tail.pop(0)
            if cancel_event and cancel_event.is_set():
                break
        rc = proc.wait()
    finally:
        timer.cancel()

    if cancel_event and cancel_event.is_set():
        raise RuntimeError("任务已被用户取消")
    if timed_out:
        raise TimeoutError(f"翻译执行超时（>{config.TRANSLATE_TIMEOUT_SEC}s）")

    # Rescan workspace/articles to locate the produced translation artifact
    norm = storage.normalize_url(url)
    disk_map = storage.scan_existing_translations()
    artifact = disk_map.get(norm)

    if rc != 0 and not (artifact and artifact.get("status") == "completed"):
        tail_msg = "\n".join(output_tail[-8:])
        raise RuntimeError(f"{engine} CLI 退出码 {rc}。末尾日志：\n{tail_msg}")

    if artifact:
        logger(f"[翻译完成] 成品目录={artifact['jobDirName']} | Obsidian={artifact.get('obsidianPath') or '未导出'}")
    else:
        logger("[翻译结束] CLI 已退出，但未在 articles/ 中匹配到对应 source.json，请查看完整日志。")

    return {
        "engine": engine,
        "exitCode": rc,
        "url": url,
        "artifact": artifact,
        "summaryTail": "\n".join(output_tail[-15:]),
    }
