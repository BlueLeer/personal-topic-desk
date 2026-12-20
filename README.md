# Personal Topic Desk

**个人多源主题情报台** — 输入任意主题，自动完成多源采集、信源分级、五轴盲评去噪、事件折叠、中英文图文精译与 Obsidian 知识沉淀。

> *A local-first personal multi-source topic intelligence desk — collect across X, RSS, Hacker News, GitHub, Web & Reddit, blind-score and deduplicate events, read in a Swiss Risograph editorial UI (Desktop + Mobile PWA), translate illustrated articles into Chinese, and archive directly to Obsidian.*

![Personal Topic Desk 桌面端主界面](docs/screenshots/desktop-feed.jpg)

---

## 为什么做 Personal Topic Desk？

日常追踪前沿技术或细分行业时，信息往往分散在 X、Hacker News、GitHub、独立博客和新闻源里，噪声极大；即使刷到值得精读的英文长文，也经常停留在“收藏吃灰”。

**Personal Topic Desk** 把整个情报消费做成一条轻量、私有、可控的本地闭环：

1. **任意主题驱动**：不局限于 AI 领域，输入任意主题、目标读者和补充关键词，即刻生成一期专题简报。
2. **先去噪、再呈现**：内置信源分级（`T1 一手` / `T1.5 核心` / `T2 社区`）、隐藏信源名的**五轴盲评打分**与**同一事件归组折叠**，把高信噪比内容推到最前面。
3. **改品味不改代码**：所有检索扩展、打分标准、事件归组与编辑策展提示词均外置为 Markdown 文件，随时按你的个人口味微调。
4. **阅读即沉淀**：单篇文章一键触发中英文**图文精译**（普通信息图支持图内中文替换，数据图表/代码截图保守保留原图并附中文译注），并支持同步导出至 Obsidian。

---

## 界面预览

### 桌面端（Desktop）

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/desktop-collect-modal.jpg" alt="新建多源主题采集弹窗" />
      <p align="center"><b>新建多源主题采集</b>：自定义主题、目标读者、采集渠道、时间窗口、AI 深度精选 / 极速规则模式与 CLI 引擎</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/desktop-reader.jpg" alt="三栏式全文精译阅读器" />
      <p align="center"><b>三栏式全文精译阅读器</b>：左侧元信息与浅色/夜间/字号切换，中间 AI 导读与图文正文，右侧交互目录与评分标签</p>
    </td>
  </tr>
</table>

### 移动端 PWA（手机直连 & 添加到主屏幕）

电脑端启动一次服务后，同一局域网下的手机浏览器即可直接访问、添加到主屏幕作为 PWA 使用，随时随地刷简报、发起采集和阅读全文译文：

<table>
  <tr>
    <td width="25%" valign="top">
      <img src="docs/screenshots/mobile-feed.jpg" alt="移动端信息流与展开摘要" />
      <p align="center"><b>信息流与摘要</b><br/>渠道/译文筛选、原文直链与 AI 精要</p>
    </td>
    <td width="25%" valign="top">
      <img src="docs/screenshots/mobile-sidebar.jpg" alt="移动端侧滑导航" />
      <p align="center"><b>侧滑导航与归档</b><br/>按日期/主题归档、信源过滤与后端状态</p>
    </td>
    <td width="25%" valign="top">
      <img src="docs/screenshots/mobile-collect-modal.jpg" alt="移动端新建主题采集" />
      <p align="center"><b>随时发起新采集</b><br/>Tavily 额度监控、时间范围与引擎切换</p>
    </td>
    <td width="25%" valign="top">
      <img src="docs/screenshots/mobile-reader.jpg" alt="移动端全文精译阅读" />
      <p align="center"><b>沉浸式移动阅读</b><br/>折叠式 AI 导读、目录跳转与字号调节</p>
    </td>
  </tr>
</table>

---

## 核心特性

- **多源并行采集**
  - **X (Twitter) via Tavily**：基于 Tavily Search API 抓取 X/Twitter 公开讨论与高信号线索，**零封号风险**；内置月度额度统计与 98% 安全熔断阈值（默认免费额度 1,000 次/月）。
  - **内置 28 个中英精选 RSS 源**：覆盖前沿 AI 实验室官方博客、头部独立开发者博客与精选 Newsletter（6 个中文源 + 22 个英文源，配置文件位于 [`sources.json`](personal-topic-desk/backend/sources.json)）。
  - **社区与公开检索**：同时支持 **Hacker News**、**GitHub**、**Web / Google News** 与 **Reddit**，并对社区来源设置点赞 / Star / 评论底线过滤低质水贴。
- **信源分级 × 五轴盲评 × 事件折叠**
  - 自动划分 `T1 一手`、`T1.5 核心`、`T2 社区` 信源等级。
  - **五轴盲评**：打分阶段刻意隐藏媒体/作者名，从内容含金量、时效性、可操作性等维度综合评分并压制 PR 稿与搬运水文。
  - **事件归组**：多渠道报道同一热点时自动选出唯一代表稿并折叠其余来源链接。
  - **双采集模式**：支持 **AI 深度精选**（中英双语扩词 + 五轴盲评 + 编辑部中文摘要）与 **极速规则模式**（约 15 秒立即可看）。
- **一键中英文图文精译 & Obsidian 归档**
  - 内置 [`translate-illustrated-article`](.agents/skills/translate-illustrated-article/SKILL.md) Skill，支持调用本机 **`agy`（Antigravity CLI）** 或 **`codex`（Codex CLI）** 执行全文精译。
  - 按图片风险分层处理：普通信息图/流程图/海报保留原风格进行**图内中文替换**；数据图表、代码截图、高密度界面图保留原图并自动附加**结构化中文译注**。
  - 译文保留英文原文备份、质检报告，并可一键同步导出至你的 Obsidian 知识库。
- **瑞士孔版印刷（Swiss Risograph）阅读体验**
  - 纸感留白 + 朱红/钴蓝双专色印刷美学，支持浅色 / 夜间模式、三档字号、侧边栏拖拽调宽、本地收藏与离线缓存 PWA。
- **零外部依赖的轻量后端**
  - 核心服务 [`server.py`](personal-topic-desk/backend/server.py) 仅依赖 Python 标准库（REST API + SSE 实时任务日志流 + 静态前端托管），无需配置数据库即可在本地直接运行。

---

## 快速开始

### 环境要求

- **Python 3.10+**（核心后端零第三方依赖，直接运行）
- **可选能力**：
  - [Tavily API Key](https://tavily.com/)：用于零封号风险的 X (Twitter) 与 Web 检索（免费档 1,000 credits/月）
  - 本机安装 **`agy`**（Antigravity CLI）或 **`codex`**（Codex CLI）：用于 **AI 深度精选** 与 **一键图文精译**（未安装时仍可使用「极速规则模式」采集与阅读）

### 启动服务

```bash
git clone https://github.com/BlueLeer/personal-topic-desk.git
cd personal-topic-desk

bash personal-topic-desk/backend/start.sh
```

启动后在浏览器打开：

- **桌面端访问**：`http://127.0.0.1:8787/`
- **健康检查接口**：`http://127.0.0.1:8787/api/health`
- **手机局域网访问**：后端默认监听 `0.0.0.0:8787`，在同一 Wi-Fi 下用手机访问 `http://<你的电脑局域网IP>:8787/` 即可浏览、采集，并可通过浏览器「添加到主屏幕」作为 PWA 使用。

---

## 配置与品味调优

### 1. 配置 Tavily Key（启用 X 检索）

有两种方式任选其一：
- **网页端配置（推荐）**：点击侧边栏底部「`+ 新主题采集`」→ 在弹窗内直接填入 Tavily Key（保存在本地 `personal-topic-desk/backend/data/settings.json`，已被 `.gitignore` 忽略，不会提交到 Git）。
- **环境变量配置**：
  ```bash
  export TAVILY_API_KEY="tvly-xxxxxxxx"
  ```

### 2. 常用环境变量

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AI_HOT_HOST` | `0.0.0.0` | 后端监听地址（`0.0.0.0` 允许局域网手机访问） |
| `AI_HOT_PORT` | `8787` | 后端服务端口 |
| `TAVILY_API_KEY` | - | Tavily API Key（用于 X 渠道与增强 Web 检索） |
| `AI_HOT_TAVILY_MONTHLY_LIMIT` | `1000` | Tavily 月度额度上限（达到 98% 自动熔断保护） |
| `GITHUB_TOKEN` / `GH_TOKEN` | - | 可选，提高 GitHub 搜索接口速率限制 |
| `AI_HOT_OBSIDIAN_ROOT` | 见 `config.py` | 精译文章导出到 Obsidian 知识库的目标目录 |
| `AGY_BIN` / `CODEX_BIN` | 自动探测 | 自定义本机 `agy` 或 `codex` CLI 可执行文件路径 |
| `AI_HOT_THRESHOLD_T1` / `T1_5` / `T2` | `58` / `62` / `64` | 各等级信源的盲评入围分数门槛 |

### 3. 外置品味提示词（改品味不改代码）

全部采集与策展提示词均位于 [`personal-topic-desk/backend/prompts/`](personal-topic-desk/backend/prompts/README.md)，修改保存后下一次采集立即生效：

| 提示词文件 | 作用 |
| --- | --- |
| `expand_query.md` | 中英双语检索词扩展，把自然语言主题拆成精准的跨语种检索词 |
| `score.md` | 隐藏信源名的五轴盲评打分标准与 PR/水文噪声压制规则 |
| `group.md` | 多渠道同一事件识别与归组折叠规则 |
| `curate.md` | 中文自包含标题、标签、答案先行导语与防幻觉精要解读风格 |

如需增删内置 RSS 源，直接编辑 [`personal-topic-desk/backend/sources.json`](personal-topic-desk/backend/sources.json) 即可。

---

## 项目结构

```text
personal-topic-desk/                  # 仓库根目录
├── README.md                         # 项目说明文档
├── DESIGN.md                         # 编辑部视觉设计规范
├── docs/
│   └── screenshots/                  # 桌面端与移动端界面截图
├── personal-topic-desk/
│   ├── backend/
│   │   ├── server.py                 # 零依赖 HTTP REST + SSE 后端与静态托管
│   │   ├── start.sh                  # 一键启动脚本
│   │   ├── config.py                 # 路径、分级门槛与环境变量配置
│   │   ├── collector.py              # 多源并发采集、去重、归组与 AI 策展管线
│   │   ├── tavily_collector.py       # Tavily 驱动的零封号 X / Web 检索与额度守卫
│   │   ├── content_fetcher.py        # 网页正文抓取与缓存
│   │   ├── translator.py             # 图文精译任务调度（agy / codex CLI）
│   │   ├── job_manager.py            # 异步任务队列与 SSE 实时日志推送
│   │   ├── storage.py                # 期数、任务与译文索引持久化
│   │   ├── sources.json              # 内置 28 个中英精选 RSS 信源表
│   │   ├── prompts/                  # 外置提示词（扩词 / 盲评 / 归组 / 策展）
│   │   └── API.md                    # 前后端接口契约文档
│   ├── site/
│   │   └── public/                   # Swiss Risograph 前端页面与 PWA 资源
│   │       ├── index.html            # 主时间线、归档、筛选与新建采集工作台
│   │       ├── article.html          # 三栏式全文精译阅读器
│   │       ├── article-markdown.js   # Markdown 渲染、表格/译注/目录/灯箱引擎
│   │       ├── theme.css             # 孔版印刷双专色与明暗主题变量
│   │       ├── manifest.webmanifest  # PWA 清单
│   │       └── sw.js                 # Service Worker 离线缓存
│   └── TODO.md                       # 后续演进计划
└── .agents/
    └── skills/
        └── translate-illustrated-article/  # 英文图文精译与 Obsidian 导出 Skill
```

---

## 文档与路线图

- 后端接口契约：[`personal-topic-desk/backend/API.md`](personal-topic-desk/backend/API.md)
- 外置提示词说明：[`personal-topic-desk/backend/prompts/README.md`](personal-topic-desk/backend/prompts/README.md)
- 后续演进待办：[`personal-topic-desk/TODO.md`](personal-topic-desk/TODO.md)

## 致谢

- 信源分级（`T1 / T1.5 / T2`）、五轴盲评与「规则外置、改品味不改代码」的策展架构深受 [KKKKhazix/AIHOT](https://github.com/KKKKhazix/AIHOT) 启发。
- 界面视觉参考了 Swiss Risograph 双专色孔版印刷设计语言。
