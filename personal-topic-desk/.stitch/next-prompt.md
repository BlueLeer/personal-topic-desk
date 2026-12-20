---
page: collector
---
An interactive Topic Collector & Multi-Source Pipeline Runner page for Personal Topic Desk, allowing the user to enter a new topic, target audience, configure RSS/HN/GitHub/X sources, trigger a live scrape, and preview the generated daily briefing.

**DESIGN SYSTEM (REQUIRED):**
- Theme: Swiss Risograph Precision (inspired by oil-ui-gallery Riso)
- Surfaces: Pure Press White (#FFFFFF), Newsprint Paper (#F5F5F2), Deep Paper (#EFEFEB), Hairline (#E8E8E3)
- Ink Text: Press Ink Black (#111111), Graphite Body (#555551), Registration Gray (#5F5F5B)
- Two-Spot Inks: Vermilion (#FF3B30) + Cobalt (#1A44E6) + Overprint Multiply (#3B2476)
- Fonts: Plus Jakarta Sans + PingFang SC/Noto Sans SC for UI/Display, JetBrains Mono for dates/ranks/metrics
- Components: 999px tactile pill buttons (#1B1B19 dark / #1E1E1C outline), 12px-16px hairline cards, spot-dot eyebrow pills, subtle halftone dot accents, overlapping multiply ink brand mark, no emojis, no neon glows.

**Page Structure:**
1. Left sidebar matching the chosen winning variant (V1 / V2 / V3) with topic list and date archive.
2. Topic input form with explicit labels above inputs: Topic Name, Target Audience, Time Window, Channel Toggles (RSS / HN / GitHub / X / Web).
3. Live collection pipeline progress stepper (Ingest -> Deduplicate & Cluster -> Fact-Check & Score -> Publish Issue) with real-time counts.
4. Direct link to open the newly published daily issue in the main reader.
