# Design System: AI 每日热门情报简报 (AI Daily Brief)

*Synthesized using the Google Stitch `taste-design` Semantic Design System Skill.*

## 1. Visual Theme & Atmosphere
A restrained, museum-grade **editorial architecture studio** interface — marrying the tactile calm of a printed independent quarterly with the crisp scannability of a high-signal intelligence briefing.
- **Density:** 5 / 10 (Daily App Balanced — generous editorial whitespace in reading columns, disciplined hairline-separated tables for the 20+20 index)
- **Variance:** 7 / 10 (Offset Asymmetric — 8/4 split hero masthead, 4/8 asymmetric reading spreads for expanded summaries, zero monotonous centered stacks)
- **Motion:** 6 / 10 (Fluid CSS — spring-inspired cubic-bezier transitions, staggered subtle entrance reveals, hardware-accelerated `transform: scaleX()` reading-progress bar, zero jarring bounce)

## 2. Color Palette & Roles
Strictly one warm-neutral stone palette with a single muted archival accent (saturation ~62%, well below 80%). No pure black (`#000000`), no cool/warm gray mixing, no purple/blue AI neon.

- **Alabaster Paper** (`#F6F5F1`) — Primary page canvas background
- **Chalk Surface** (`#FFFFFF`) — Elevated reading surfaces, active filter pills, and colophon card fill
- **Linen Wash** (`#ECEAE3`) — Subtle tonal hover bands, inline code pills, and quiet category tags
- **Obsidian Charcoal** (`#171614`) — Primary ink for display titles, headings, and emphasized metrics (replaces `#000000`)
- **Graphite Ink** (`#3F3D38`) — Primary reading body copy and secondary labels
- **Warm Pewter** (`#6E6B63`) — Muted metadata, timestamps, handles, and structural captions
- **Hairline Stone** (`#DDD9CE`) — Crisp 1px structural dividers and subtle borders
- **Vermilion Terracotta** (`#C2412D`) — Singular signature accent: active states, top-3 rank highlights, focus rings, reading progress hairline, and hover underlines
- **Vermilion Tint** (`#F9ECE9`) — Soft tinted surface for active filter tags and `:target` anchor-jump highlight

## 3. Typography Rules
- **Display / Editorial Headlines:** `Instrument Serif` (Latin display accents) paired with `"Noto Serif SC"`, `"Songti SC"`, `"Source Han Serif SC"` — tight tracking (`-0.025em`), controlled `clamp()` scale, hierarchy driven by contrast and weight rather than oversized screaming text.
- **UI & Body Copy:** `Geist` (or `Plus Jakarta Sans`) paired with `"PingFang SC"`, `"Hiragino Sans GB"`, `"Noto Sans SC"` — relaxed line-height (`1.82` for Chinese prose), strictly capped at `65ch` maximum line measure in Section 3 reading columns, minimum `14px` on mobile.
- **Monospace / High-Density Numbers:** `JetBrains Mono` with `font-variant-numeric: tabular-nums` for all ranks (`01`–`20`), engagement counts (views, likes, reposts, bookmarks), timestamps, and word counts.
- **Banned:** `Inter`, `Times New Roman`, `Georgia`, `Garamond`, `Palatino`.

## 4. Component Stylings
- **Buttons:** Flat architectural feel with no outer glow. Tactile `translateY(1px)` active feedback. Primary CTA uses Obsidian Charcoal (`#171614`) fill with Chalk Surface (`#FFFFFF`) text; secondary/filter buttons use subtle hairline borders and Linen Wash hover states.
- **Index Rows (Tables):** High-density sections replace heavy boxed cards with crisp 1px Hairline Stone top/bottom dividers, generous vertical padding, and a whisper-subtle proportional engagement bar behind/below likes.
- **Editorial Reading Spreads (Section 3):** Asymmetric 12-column grid (4-col metadata rail + 8-col reading column) resting on clean Chalk Surface sheets separated by Hairline Stone borders and subtle `14px` corners — no heavy drop shadows.
- **Inputs:** Explicit label positioned above the input field (no floating labels), crisp 1px Hairline Stone border, Vermilion Terracotta focus ring.
- **Source Link Strip:** Positioned immediately beneath each Section 3 title as a clean Linen Wash bar with a minimal inline SVG arrow icon and full clickable external URL.

## 5. Layout Principles
- CSS Grid-first responsive architecture; no flexbox `calc()` percentage hacks.
- Maximum container width `1240px`, centered with generous horizontal gutters (`clamp(16px, 4vw, 48px)`).
- Asymmetric 8/4 Hero split; no centered hero, no overlapping text/elements.
- **Mobile Collapse (`< 768px`):** Every multi-column grid and index table collapses cleanly into a single-column vertical flow with zero horizontal scrolling and `>= 44px` tap targets.

## 6. Motion & Interaction
- Hardware-accelerated properties only (`transform`, `opacity`, and subtle color transitions).
- Spring-like easing `cubic-bezier(0.22, 1, 0.36, 1)` for reveals and hover shifts.
- Top-edge 2px Vermilion reading-progress bar driven by `transform: scaleX()`.
- Smooth anchor scrolling with `:target` highlight flash and Vermilion left indicator bar.

## 7. Anti-Patterns (Banned)
- No emojis anywhere in UI chrome, badges, or display text.
- No `Inter` or generic system serif fonts.
- No pure black (`#000000`).
- No purple/blue neon gradients or outer-glow shadows.
- No 3-column equal card grids.
- No `LABEL // YEAR` formatting clichés.
- No fabricated metrics, fake round percentages, or invented statistics (unavailable view counts remain `--`).
- No filler text ("Scroll to explore", bouncing arrows, "Swipe down").
