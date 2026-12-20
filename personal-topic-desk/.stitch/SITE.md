# SITE.md — Personal Topic Desk (personal-topic-desk)

## 1. Core Identity
- **Project Name**: Personal Topic Desk (`personal-topic-desk`)
- **Stitch Project ID**: `[Pending Stitch MCP API Key — Local Stitch Loop Active]`
- **Mission**: A multi-source AI topic intelligence workbench where a user enters any topic, collects high-signal articles/demos across RSS, Hacker News, GitHub, X, and the web, deduplicates & fact-checks them, and publishes a clean daily archive navigable by date and topic.
- **Target Audience**: AI enthusiasts, independent creators, developers, and domain researchers who want high-signal daily briefings without social-media noise.
- **Voice**: Crisp, editorial, Swiss-precise, skeptical of hype, practical.

## 2. Visual Language
- **Vibe (Adjectives)**: Swiss-Precise · Risograph-Tactile · Editorial-Airy
- **Primary Reference**: `https://oil-ui-gallery.vercel.app/works/riso/live/index.html` (Two-spot Risograph precision: Vermilion `#FF3B30`, Cobalt `#1A44E6`, Overprint `#3B2476` on `#FFFFFF` / `#F5F5F2` paper).

## 3. Architecture & File Structure
```
personal-topic-desk/
├── .stitch/
│   ├── SITE.md              # Project constitution & roadmap
│   ├── DESIGN.md            # Extracted Swiss Risograph Precision design system
│   ├── next-prompt.md       # Active Stitch Build Loop baton
│   └── designs/             # Design staging
└── site/public/
    ├── index.html           # Design Variants Showcase (compare V1 / V2 / V3)
    ├── v1-press-workbench.html  # Variant 1: Swiss Press Workbench (Sidebar + Index Tables + Deep Spreads)
    ├── v2-riso-editorial.html   # Variant 2: Riso Editorial Zine (Sidebar + Asymmetric Cards + Reading Drawer)
    ├── v3-ink-cockpit.html      # Variant 3: 3-Pane Split Reader (Sidebar + Feed + Instant Reader)
    └── data/
        └── issues.js        # Real multi-day dataset (2026-12-19 & 2026-12-18)
```

## 4. Live Sitemap
- [x] `index.html` — Production homepage (V2 Riso + AIHOT Timeline, collapsible sidebar, date archive, source filter, font size, local bookmarks, `全文译文 →` entry)
- [x] `article.html` — Three-column full-translation reader (`article.html?id=<id>`, dark/light theme, AI 导读, translated body)
- [ ] `collector.html` — Topic creation & live multi-source collection runner UI (ready for backend API integration)

## 5. Roadmap (Backlog)
- **High Priority**:
  - [x] Extract Riso design tokens & build 3 interactive UI variants with left sidebar + date switcher
  - [x] User selects preferred layout variant -> **V2 (`v2-riso-editorial.html`)** chosen, upgraded to full-width edge-to-edge card grid + mobile slide-out nav, thumb strip & full-screen bottom reading sheet
  - [ ] Wire real Python/FastAPI or Node backend connecting `fetch_sources.py` (RSS + HN + GitHub + Web + X) so typing a topic triggers live collection and writes a new daily issue JSON
- **Medium Priority**:
  - [ ] Add Markdown & Obsidian export button directly in the web UI
  - [ ] Add per-topic `sources.yaml` editor in the left sidebar
- **Low Priority**:
  - [ ] Scheduled daily cron collector + automatic archive calendar view

## 6. Creative Freedom Guidelines
- Keep the two-spot Risograph ink discipline (Vermilion + Cobalt + Multiply Overprint) strictly calibrated — never introduce neon purples or cluttered gradients.
- Every variant must work seamlessly with real multi-day switching (`2026-12-19` GPT-6.3 Astra Special & `2026-12-18` AI Daily Brief) and zero horizontal overflow on mobile.
