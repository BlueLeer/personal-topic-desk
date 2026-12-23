# Personal Topic Desk 后续待办（TODO）

记录从 [KKKKhazix/AIHOT](https://github.com/KKKKhazix/AIHOT) 调研中筛选出的后续演进项（已完成：信源分级 `T1/T1.5/T2`、五轴盲评 Prompt、轻量事件归组折叠、外置提示词 `backend/prompts/`）。

---

## 1. 接入 X（Twitter）信源采集（已落地本机浏览器版）

- **已完成**：通过本机 Chrome 持久化登录态 / CDP（`backend/x_collector.py`）接入 X 采集，支持关键词 Top 搜索、赞/转/评热度计分、官方/核心账号 `T1/T1_5` 提权、广告过滤与前端一键「打开 Chrome 登录 X」。
- **后续可选增强**：若未来需要 24×7 无人值守或关注几十个固定 KOL 账号，可再扩展 SocialData API 分片合并查询（`from:A OR from:B`）与 `since_id` 水位线。

## 2. 新增外部统一推送与前端手动收编 `POST /api/ingest/items`（已落地）

- **已完成**：实现 `backend/ingest.py` 与 `POST /api/ingest/items` 接口（单篇与批量均支持），前端侧边栏新增「`+ 手动收编链接`」弹窗：
  - 支持环境变量 `AI_HOT_INGEST_TOKEN` Bearer Token 鉴权（本机同源前端直连放行）；
  - 自动抓取网页 / GitHub README / X oEmbed 元数据与长正文（至 4,500 字）、自动信源分级（`T1/T1.5/T2`）与标准化 URL 去重；
  - 支持选择「AI 中文卡片」或「极速抓取（2 秒）」、选择归属专题或新建「手动收编精选」专题，并支持勾选「收编后立即发起全文翻译」。
