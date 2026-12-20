# Design System: Personal Topic Desk — Swiss Risograph Precision

*Extracted and adapted from `https://oil-ui-gallery.vercel.app/works/riso/live/index.html` using Stitch `design-md` and `taste-design` methodologies.*

## 1. Visual Theme & Atmosphere
Crisp **Swiss Risograph Precision** — ultra-clean architectural white and warm newsprint paper surfaces anchored by hairline grids, punctuated exclusively by a calibrated **two-spot Risograph ink system** (Vermilion + Cobalt) with authentic multiply overprint depth. Calm, airy, high-agency, tactile like fresh 300 dpi studio print proofs.

## 2. Color Palette & Roles
- **Pure Press White** (`#FFFFFF`) — Primary canvas and elevated card surface
- **Newsprint Paper** (`#F5F5F2`) — Sidebar wash, tonal panels, secondary card fills
- **Deep Paper Stock** (`#EFEFEB`) — Hover bands, subtle badge fills, recessed wells
- **Press Ink Black** (`#111111`) — Primary headlines, dark pill buttons (`#1B1B19`), crisp emphasis
- **Graphite Body** (`#555551`) — Long-form reading copy and secondary text
- **Registration Gray** (`#5F5F5B`) — Metadata, dates, handles, muted captions
- **Hairline Rule** (`#E8E8E3`) — 1px structural dividers, table rules, sidebar borders
- **Spot Ink 1 · Vermilion** (`#FF3B30`) — Primary spot accent: active dates, top-3 ranks, live status dots, primary heat bars
- **Spot Ink 2 · Cobalt** (`#1A44E6`) — Secondary spot accent: interactive links, channel pills, focus outlines, secondary category markers
- **Overprint Violet** (`#3B2476`) — Multiply blend tone where Vermilion and Cobalt ink plates intersect

## 3. Typography Rules
- **Display & UI Sans**: `"Plus Jakarta Sans"`, `"PingFang SC"`, `"Hiragino Sans GB"`, `"Noto Sans SC"`, sans-serif — tight display tracking (`-0.03em`), bold weight contrast, zero screaming sizes.
- **Technical & Tabular Mono**: `"JetBrains Mono"`, monospace — `font-variant-numeric: tabular-nums` for dates (`2026.12.19`), plate/rank numbers (`01`–`20`), scores, likes/stars/HN points, and channel badges.
- **Reading Body**: `15px`, relaxed `1.8` line-height, maximum `65ch` reading measure.

## 4. Component Stylings
- **Pill Buttons**: Full-round (`999px`) tactile press buttons (`cubic-bezier(0.22, 1, 0.36, 1)`), active press `translateY(0.5px) scale(0.985)`. Primary dark fill (`#1B1B19` → `#2C2C29`), secondary crisp outline (`1px solid #1E1E1C`, hover `#1A44E6`).
- **Eyebrow & Spot Badges**: Pill container (`border: 1px solid rgba(17,17,17,0.18)`) with a `7px` Vermilion or Cobalt `.spot-dot`.
- **Risograph Plates & Halftones**: Tasteful subtle `radial-gradient` halftone dot accents and hairline registration crosshairs (`+`) strictly in corners/headers — never obscuring text.
- **Overprint Mark**: Two overlapping `10px` circles (`#FF3B30` + `#1A44E6` with `mix-blend-mode: multiply`) serving as the signature brand mark.
- **Cards & Tables**: `12px–16px` rounded corners on `#F5F5F2` or `#FFFFFF` surfaces with `1px solid #E8E8E3` hairlines; zero heavy blur shadows or neon glows.

## 5. Layout Principles
- Persistent **left navigation sidebar** (topic switcher, date archive selector, quick topic collector trigger, section jumps) collapsing smoothly to a slide-out drawer below `900px`.
- CSS Grid-first responsive layout; zero horizontal scrolling; generous negative space.

## 6. Design System Notes for Stitch Generation
```text
**DESIGN SYSTEM (REQUIRED):**
- Theme: Swiss Risograph Precision (inspired by oil-ui-gallery Riso)
- Surfaces: Pure Press White (#FFFFFF), Newsprint Paper (#F5F5F2), Deep Paper (#EFEFEB), Hairline (#E8E8E3)
- Ink Text: Press Ink Black (#111111), Graphite Body (#555551), Registration Gray (#5F5F5B)
- Two-Spot Inks: Vermilion (#FF3B30) + Cobalt (#1A44E6) + Overprint Multiply (#3B2476)
- Fonts: Plus Jakarta Sans + PingFang SC/Noto Sans SC for UI/Display, JetBrains Mono for dates/ranks/metrics
- Components: 999px tactile pill buttons (#1B1B19 dark / #1E1E1C outline), 12px-16px hairline cards, spot-dot eyebrow pills, subtle halftone dot accents, overlapping multiply ink brand mark, no emojis, no neon glows.
```
