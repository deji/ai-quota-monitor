# UI/UX Design & Locked-In Hybrid Prototype Specification

This directory documents the **Google Stitch** prototype sets and the locked-in **Hybrid Master Design** for **AI Quota Monitor** on the **Pixel 8 Pro**.

---

## 1. Locked-In Design Direction: The Hybrid Master Fusion

Following owner review of the three Stitch prototype sets (`projects/8157070654946262217`), v1 locks in a **Hybrid Fusion** combining the best of **Set 2 (Modern M3 Expressive Bento)** and **Set 3 (Avant-Garde Chronos Kinetic HUD)**:

| UI Component / Surface | Source Set | Native Jetpack Compose Implementation |
| :--- | :--- | :--- |
| **Theme & Surface Palette** | **Modern** (M3 Expressive + Material You) | `dynamicDarkColorScheme` / `dynamicLightColorScheme` on Android 14–17 (`minSdk 34`, `targetSdk 36`) paired with harmonized semantic tokens (Emerald `#5CE196`, Amber `#FFB951`, Coral `#FFB4AB`). |
| **Polarity Pill (`% Left` ↔ `% Used`)** | **Conservative / Modern** | Capsule toggle in Top Bar (`QuotaPolarityToggle`) that flips all gauges, cards, and tables between **Remaining %** and **Used %** with spring animation. |
| **360° Segmented Quota Chronograph** | **Bank 3** (`APP-UX8`) | Native Compose `Canvas` dial (`QuotaChronographCard`) with four provider halo arcs from `ui/theme/Color.kt` (`#F472B6` AGY, `#A78BFA` OpenCode, `#5CE196` Grok, `#5DC3F0` Claude), 36 decorative bezel ticks, and one permanent health-coloured wedge per pool in `resolveWideProviderGroups` order. Polar tap hit-testing isolates a wedge; tapping the centre returns to `All Providers`; the provider legend is always tappable. |
| **Selected Pool Strip** | **Bank 3** (`APP-UX8`) | Fixed-height contextual command card (`SelectedPoolStrip`) showing only the tapped wedge's details: tightest pools + Smart Prime in `All`, Grok's stacked `productBreakdown` + Prime, or a single Gemini/OpenCode context with `★ Pin`; tapping it opens `BucketDetailSheet`. |
| **Activity Board** | **Round 4** (`APP-UX8`, `APP-UX10`) | `ActivityBoardCard` with `5h | 24h | 7d | 30d` range pills and an LED/Quilt toggle. `5h`/`24h` default to LED columns (height = use, tallest = busiest bin, provider colours) and `7d`/`30d` default to the Quilt (`5h` 5×4, `24h` 4×6, `7d` 7×4, `30d` 5×7, always row-major; neutral `onSurface` total in All mode, provider colour when scoped). Both views share the same callout, markers (coral `10% or less left`, amber `Limit reset`) below the columns/squares, and one legend (`Less … More` drawn with the cell colour function, markers, and the "Points = % of each limit used, added up. Not tokens." note). Filters to the tapped wedge/legend provider and shows an honest empty state. |
| **Orca Role Readiness Strip** | **Avant-Garde** (`01-dashboard`) | Retired from the Dashboard in `APP-UX8`; `OrcaRoleReadinessStrip` remains available but the Quotas tab now leads with the Bank 3 Chronograph + Activity Board. `BUILDER` copy reads `Gemini Pool / OpenCode` (Gemini Pool = Neon, Hydrogen & 3.8). |
| **Hero Bottleneck Bento Card & Radial Arc Gauge** | **Modern** (`01-dashboard`) | Retired from the Dashboard in `APP-UX8`; `HeroBottleneckCard`, `QuotaRadialArcGauge`, and `MiniSparkline` remain available for the factual `BucketDetailSheet` (current quota + recorded history) and other surfaces. |
| **2-Column Provider Bento Row (`OpenCode Go` & `Grok Build`)** | **Modern** + **Avant-Garde** | Retired from the Dashboard in `APP-UX8`; the live pool state is now reached through the Chronograph wedge + Selected Pool Strip, with Grok Smart Prime preserved on both. |
| **Interactive Time-Travel Horizon Scrubber** | **Avant-Garde** (`01-dashboard`) | Removed from the Dashboard in `APP-UX8`; `HorizonScrubberCard`/`HorizonSimulator` remain in source but are no longer mounted, because burn-rate and projection copy was deliberately removed. |
| **Burn Velocity & Multi-Stream Horizon Screen** | **Modern** + **Avant-Garde** (`02-detail-history`) | No longer a bottom-navigation tab (`APP-UX8`); `BurnVelocityChart.kt` stays on disk so `AQM-LINT-006` continues to guard against `?: 100.0` history defaults. |
| **Glance Widgets (`2x2` & `4x2`) & Dual-Transport Hub** | **Modern** + **Avant-Garde** (`03-widgets-settings`) | Native Jetpack Glance `2x2` Compact (`QuotaCompactWidget`) and `4x2` Wide Orca Stage Deck (`QuotaWideWidget`) + reusable `ConnectionSettingsForm` (promoted to top of Widgets & Sync screen and embedded in `SyncHubSheet`), first-run `ConnectCollectorCard` on Dashboard, Tailscale Live (port `8741`) / GitHub Gist AES-256-GCM Relay settings + **Active-Hours Wake Slider (`08:00–22:00`)**. |

---

## 2. Stitch Prototype Assets Inventory (`.stitch/designs/`)

- **Hybrid Master**: [`.stitch/designs/hybrid/01-hybrid-master-dashboard.png`](../../.stitch/designs/hybrid/01-hybrid-master-dashboard.png)
- **Adaptive Launcher Icon Exploration (`projects/8157070654946262217`, screen `3fa498b599d94569b9be4f056c1603bb`)**:
  - [`.stitch/designs/icons/adaptive-icon-proposals.png`](../../.stitch/designs/icons/adaptive-icon-proposals.png) · [`adaptive-icon-proposals.html`](../../.stitch/designs/icons/adaptive-icon-proposals.html)
- **Set 1 — Conservative (`assets/6341266814161057284`)**:
  - [`01-dashboard.png`](../../.stitch/designs/conservative/01-dashboard.png) · [`02-detail-history.png`](../../.stitch/designs/conservative/02-detail-history.png) · [`03-widgets-settings.png`](../../.stitch/designs/conservative/03-widgets-settings.png)
- **Set 2 — Modern (`assets/8610081051554797998`)**:
  - [`01-dashboard.png`](../../.stitch/designs/modern/01-dashboard.png) · [`02-detail-history.png`](../../.stitch/designs/modern/02-detail-history.png) · [`03-widgets-settings.png`](../../.stitch/designs/modern/03-widgets-settings.png)
- **Set 3 — Avant-Garde (`assets/5766478320191827137`)**:
  - [`01-dashboard.png`](../../.stitch/designs/avant_garde/01-dashboard.png) · [`02-detail-history.png`](../../.stitch/designs/avant_garde/02-detail-history.png) · [`03-widgets-settings.png`](../../.stitch/designs/avant_garde/03-widgets-settings.png)

---

## Claude Provider, AGY 3P Naming & Chronograph Tap Model (Issues #26 / #31)

- **Claude provider**: a fourth provider hue (`#5DC3F0`, sky blue) on the Chronograph halo, a `Claude` chip between `Grok` and `All`, a Claude lane in the Activity Board, one 2×2 Critical Pools cell (the existing one-pool-per-provider rule), and a fourth column in the 4×3 wide deck. AGY moved to pink (`#F472B6`) so Claude's sky blue stays distinct from every other provider and status colour (#35 / #55).
- **AGY 3P**: Antigravity's Claude & GPT pools are always labelled `AGY 3P …` so they can't be confused with the Claude provider; still hidden by default (`Hide AGY 3P` preset).
- **Chronograph taps** (`resolveChronographTap`): centre → All; ring (pool wedge or the provider halo at the edge) → that provider, same as its chip; ring again inside the focused provider → that pool; the selected pool again → All. Each tap fires exactly one selection callback (`ChronoSelection.dispatch`), because the dashboard's callbacks clear each other.
- **Resolved design work**: Issue #35's Claude colour and Activity Board/Quilt semantics shipped in #35 / #55 (`APP-UX10`); the prototype reference branch `proto/claude-design-reference` remains read-only history. Open design work: a more useful centre caption than `Next reset` is Issue #36.
