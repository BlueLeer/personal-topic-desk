# Personal Topic Desk 后续待办（TODO）

记录从 [KKKKhazix/AIHOT](https://github.com/KKKKhazix/AIHOT) 调研中筛选出的后续演进项（已完成：信源分级 `T1/T1.5/T2`、五轴盲评 Prompt、轻量事件归组折叠、外置提示词 `backend/prompts/`）。

---

## 1. 接入 X（Twitter）信源采集（已落地本机浏览器版）

- **已完成**：通过本机 Chrome 持久化登录态 / CDP（`backend/x_collector.py`）接入 X 采集，支持关键词 Top 搜索、赞/转/评热度计分、官方/核心账号 `T1/T1_5` 提权、广告过滤与前端一键「打开 Chrome 登录 X」。
- **后续可选增强**：若未来需要 24×7 无人值守或关注几十个固定 KOL 账号，可再扩展 SocialData API 分片合并查询（`from:A OR from:B`）与 `since_id` 水位线。

## 2. 新增外部统一推送接口 `POST /api/ingest/items`

- **目标**：允许外部脚本、浏览器书签/插件、公众号采集工具或手机快捷指令，直接把发现的好文章/推文推进本系统。
- **核心要点**：
  - 接口鉴权：环境变量 `AI_HOT_INGEST_TOKEN`（Bearer Token）；
  - 请求体：`{ topicId, title, url, author, channel, sourceTier, publishedAt, snippet }`；
  - 复用现有的标准化 URL 去重、信源分级与事件折叠逻辑，推送后立即出现在对应专题卡片流中，支持一键启动 `translate-illustrated-article` 图文精译与 Obsidian 归档。
