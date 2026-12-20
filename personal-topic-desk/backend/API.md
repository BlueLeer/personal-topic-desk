# Personal Topic Desk 后端接口文档（前后端对接契约）

后端默认监听 `http://127.0.0.1:8787`（可用环境变量 `AI_HOT_PORT` 覆盖），同时静态托管 `personal-topic-desk/site/public/` 并开启全量 CORS。

启动命令：
```bash
bash personal-topic-desk/backend/start.sh
# 或
python3 personal-topic-desk/backend/server.py
```

通过后端访问前端：`http://127.0.0.1:8787/v2-riso-editorial.html`  
（后端会动态响应 `/data/issues.js`，无需修改磁盘静态文件即可同步最新采集数据。）

---

## 1. 服务健康与 CLI 检测
`GET /api/health`

返回本机 `agy`（Antigravity CLI）和 `codex` CLI 可用状态，前端可用于渲染翻译引擎下拉框默认值：
```json
{
  "ok": true,
  "service": "personal-topic-desk-backend",
  "defaultEngine": "agy",
  "engines": {
    "agy": { "available": true, "path": "/Users/wangdahong/.local/bin/agy" },
    "codex": { "available": true, "path": "/opt/homebrew/bin/codex" }
  },
  "skillReady": true,
  "obsidianExists": true,
  "issueCount": 2
}
```

---

## 2. 获取期数与文章列表（含翻译状态）
`GET /api/issues`

返回结构与现有 `window.AI_HOT_ISSUES` 完全兼容，并额外为每篇文章附带实时 `translation` 字段：
```json
{
  "issues": [
    {
      "date": "2026-12-19",
      "topicId": "gpt63-astra",
      "topicName": "GPT-6.3 Astra 有趣玩法与实战精选",
      "sections": [
        {
          "key": "sec1",
          "items": [
            {
              "id": "p19-1",
              "title": "...",
              "url": "https://simonwillison.net/2026/Dec/13/astra-is-a-beast/",
              "translation": {
                "status": "completed",
                "jobDirName": "2026-12-19-astra-is-a-beast-e778e8",
                "previewApiUrl": "/api/translations/dir/2026-12-19-astra-is-a-beast-e778e8",
                "obsidianPath": "/Users/.../xxx.md",
                "imageStats": { "total": 5, "translated": 3, "original": 2, "fallback": 0, "failed": 0 }
              }
            }
          ]
        }
      ]
    }
  ]
}
```
`translation.status` 可能取值：`idle`（未翻译） | `queued`（排队中） | `running`（翻译中） | `completed`（已完成） | `failed`（失败）。

---

## 3. 新建采集主体（实时多源采集）
`POST /api/collect`

前端在「+ 新主题采集」弹窗点提交时调用：
```json
{
  "topic": "法律 AI 实操工作流",
  "audience": "法律人、AI 爱好者",
  "keywords": ["Legal AI", "合同审查"],
  "channels": ["RSS", "Hacker News", "GitHub", "Web", "Reddit"],
  "windowDays": 10,
  "maxItems": 20,
  "useAiCuration": false,
  "aiEngine": "agy"
}
```
- 仅 `topic` 必填，其余均为可选。
- `useAiCuration: false`（默认）：约 5~10 秒内完成多源抓取、去重打分并立即可看；设为 `true` 时会调用本地 `agy`/`codex` CLI 生成中文编辑标题与摘要。
- 返回 `202 Accepted`：`{ "job": { "id": "col-xxxxxxxx", "status": "queued", ... } }`。
- 采集完成后自动写入 `backend/data/issues.json`，前端重新 `GET /api/issues` 即可刷新渲染。

---

## 4. 触发单篇文章图文翻译（调用 `agy` / `codex` CLI）
`POST /api/translate`

前端点击每篇文章卡片后的「图文翻译」按钮时调用：
```json
{
  "url": "https://example.com/article",
  "articleId": "p19-1",
  "title": "文章标题（可选）",
  "engine": "agy",
  "exportObsidian": true,
  "force": false
}
```
- `url` 必填；`engine` 支持 `"agy"`（默认，原生支持内置浏览器与 Nano Banana 图内汉化）或 `"codex"`。
- 若同一 `url` 正在运行，自动去重返回原任务；若本地 `articles/` 已有已完成译文且 `force` 为 `false`，直接返回 `200 OK` 并设 `reused: true`。
- 新任务返回 `202 Accepted`：`{ "job": { "id": "trn-xxxxxxxx", "status": "queued", ... } }`。

---

## 5. 任务进度查询、实时日志流（SSE）与取消
- **查询任务列表**：`GET /api/jobs?kind=collect|translate&limit=50`
- **轮询单任务状态与日志**：`GET /api/jobs/{jobId}` → 返回 `{ "job": { ..., "logs": ["[23:30:01] ..."] } }`
- **SSE 实时流**：`GET /api/jobs/{jobId}/events`
  - 推送 `event: log`（`{ "line": "..." }`）和 `event: status`（完整 `job` 对象），任务进入终态自动关闭流。
- **取消运行中任务**：`POST /api/jobs/{jobId}/cancel`（会向 CLI 子进程组发送 `SIGTERM`）。

---

## 6. 读取已翻译图文成果（供前端内嵌阅读器预览）
- **译文列表**：`GET /api/translations`
- **译文全文与质检报告**：`GET /api/translations/dir/{jobDirName}`
  - 返回 `articleZhMd`、`articleZhMdResolved`（已将 `./images/...` 自动替换为 `/api/articles-static/{jobDirName}/images/...`，前端渲染 Markdown 即可直接显示汉化后图片）、`qaReportMd`、`obsidianPath`、`imageStats`。
- **删除指定期数**：`DELETE /api/issues/{date}/{topicId}`
