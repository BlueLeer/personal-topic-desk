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
```
- `windowDays`：支持 `1` / `3` / `10` / `30` / `90` 天（默认 `10`）。
- `channels`：除 `X`、`RSS`、`Hacker News`、`GitHub`、`Web`、`Reddit` 外，可选加入 `"AIHOT"`（通过 `https://aihot.news/api/v1/*` 匿名只读补充近 24h~7 天多源 AI 热点与一手链接；前端默认不勾选，仅供个人非商业自用，遵循 `https://aihot.news/terms`）。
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

---

## 7. 手动收编单篇/批量文章（前端弹窗 & 外部快捷指令统一入口）
`POST /api/ingest/items`

支持前端侧边栏「`+ 手动收编链接`」弹窗，以及外部脚本、浏览器书签或 iOS 快捷指令直接把漏网重磅文章推入指定专题：
```json
{
  "url": "https://openai.com/safety-alignment/misalignment-reports/unexpected-goal-drift-during-use-of-an-internal-model-outside-its-approved-safety-case/",
  "date": "2026-12-21",
  "topicId": "ai-ec86d8bc",
  "sectionKey": "sec2",
  "title": "可选，留空自动抓取或由 AI 拟定",
  "snippet": "可选收编备注，留空自动抓取正文",
  "useAiSummary": true,
  "aiEngine": "agy",
  "autoTranslate": false
}
```
- **鉴权**：若设置了环境变量 `AI_HOT_INGEST_TOKEN`，外部调用须携带 `Authorization: Bearer <token>`（本机同源网页 UI 直接放行）；未设置时本机免鉴权。
- **自动能力**：自动抓取网页 / GitHub README / X oEmbed 元数据与正文（保留至 4,500 字符），自动推断信源分级（`T1 / T1.5 / T2`）与板块归属，按标准化 URL 自动去重；`useAiSummary: true` 时调用本机 CLI 生成中文编辑卡片；`autoTranslate: true` 时顺手提交图文精译队列。
- **批量支持**：也可传 `{ "topicId": "...", "items": [ { "url": "..." }, ... ] }` 一次收编多篇。
- 返回 `201 Created`（命中去重时返回 `200 OK` 并设 `deduplicated: true`）。

---

## 8. 个人收藏与学习标签（跨端同步、按标准化 URL 持久化）
- **获取全部收藏与学习标签汇总**：`GET /api/bookmarks`
  - 返回 `revision`、`totalCount`、`uncategorizedCount`、`tags`（`[{ name, count, lastUsedAt }]`）及按收藏时间倒序排列的 `bookmarks`（已自动融合最新归档卡片/快照及 `articles/` 本地译文状态）。
- **收藏 / 增删标签 / 撤销恢复**：`POST /api/bookmarks`
  - 请求体：`{ url, sourceItemId, snapshot, addTags, removeTags, learningTags, restore, savedAt }`
  - 支持多端并发安全的增量增删（`addTags` / `removeTags`），自动去除首尾空格与 `#` 前缀并大小写不敏感去重。
- **取消收藏**：`DELETE /api/bookmarks?url=<原文链接>`（返回被删记录 `removed` 供前端 5 秒撤销无损恢复）。
- **旧版浏览器收藏迁移**：`POST /api/bookmarks/migrate`（传入 `{ "keys": [...] }`，自动按 `item.id` 或 `jobDirName` 解析合并，不覆盖已有标签）。
- **跨端同步**：`GET /api/sync` 同步返回 `bookmarksRev`，仅在版本号变化时按需拉取 `/api/bookmarks`。

## 8. 文章内 AI 伴读对话（双引擎 · SQLite 持久化）

独立存储在 `backend/data/article_chat.sqlite3`，以标准化 URL（`normalizedUrl`）绑定文章，不混入 `jobs.json` / `/api/sync`。仅允许同源及本机访问。

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/chat/engines` | 检测本机 `codex` / `agy` 伴读可用状态 |
| `POST` | `/api/chat/resolve` | 解析文章身份（`articleId` / `jobDirName` / `url` / `bookmark`）并返回绑定的对话、历史消息与活跃任务 |
| `GET` | `/api/chat/conversations/<conv_id>/messages?limit=30&before=<msg_id>` | 向前分页加载更早对话历史 |
| `POST` | `/api/chat/turns` | 提交伴读提问（支持 `engine`: `codex`/`agy`、`scope`: `full`/`paragraph`/`selection`、`answerStyle`: `brief`/`detail`/`example`、`anchor` 引用快照、`requestId` 幂等） |
| `GET` | `/api/chat/runs/<run_id>` | 查询单次回答任务快照（用于刷新/断线恢复） |
| `GET` | `/api/chat/runs/<run_id>/events` | SSE 实时推送状态、`delta` 增量文本、`completed`/`failed`/`cancelled` |
| `POST` | `/api/chat/runs/<run_id>/cancel` | 终止正在执行的 CLI 子进程组 |
| `DELETE` | `/api/chat/conversations/<conv_id>` | 清空该文章的全部伴读对话 |
| `DELETE` | `/api/chat/conversations/<conv_id>/turns/<turn_id>` | 删除单轮问答 |

## 9. 轻量 Markdown 网页便签（多便签 · 跨端同步）

持久化于 `backend/data/note.json`（Schema v2，自动兼容升级旧版单便签；仅允许同源及本机访问），按便签粒度做 `baseRevision` 乐观并发控制避免跨设备静默覆盖。

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/notes` | 获取全部便签列表（按 `updatedAt` 倒序）及全局版本号 `revision` |
| `POST` | `/api/notes` | 新建便签（`{ id?, content? }`），返回 `201` 与新便签对象 |
| `POST` | `/api/notes/<note_id>` | 按便签 ID 保存 `{ content, baseRevision, force? }`；不存在时自动补建，版本冲突返回 `409 Conflict` |
| `DELETE` | `/api/notes/<note_id>` | 删除指定便签并递增全局版本号 |
| `GET/POST` | `/api/note` | 兼容别名，指向最近更新的一条便签 |
| `GET` | `/api/sync` | 返回字段包含 `noteRev`，供前端低频感知跨端更新 |


