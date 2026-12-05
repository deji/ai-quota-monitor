# Claude provider prototype: design reference (Issue #26, carried by #35)

This branch (`proto/claude-design-reference`) is **never merged**. It keeps the
2026-12-04 throwaway prototype that showed how the existing dashboard rules take
a fourth provider. The owner's deeper design review happens in Issue #35. All
values are synthetic demo seed data.

## Files

| File | What it is |
|---|---|
| `comparison.html` | Side-by-side "today vs with Claude" page with the rationale and the open decisions (open locally in a browser). |
| `img/a_*`, `img/t_*` | The app **before** any Claude work (`main` @ `ac86`). |
| `img/b_*` | The prototype: synthetic Claude provider in pink `#F472B6`. |
| `img/main-eb9e-*.png` | The **current** app after #31 shipped Claude in coral `#F08A5D` (`main` @ `eb9e`). |
| `prototype-2026-12-04.patch` | The original prototype diff against `ac86`. It no longer applies to `main` (#31 implemented most of it) and is kept only for reference. |

## Prototype vs current state (2026-12-05)

| Prototype element | Current state on `main` |
|---|---|
| Two Claude wedges, `Claude` chip, ring at 9 slots | **Shipped** in #31. |
| Claude LED dots / Quilt colour / `CL` callout | **Shipped** in #31 (`CLD` lane). |
| 2×2 widget: one cell per provider | **Shipped** in #31; it follows from the existing selection rule. |
| Wide deck fourth column | **Shipped** in #31. |
| Claude hue pink `#F472B6` | **Not adopted.** #31 shipped coral `#F08A5D`, close to amber warning and coral wall-hit. Open in #35. |
| Opus/Sonnet breakdown strip (reused Grok's stacked bar) | **Dropped.** The owner uses Opus only, and the T3 cache has no per-model data. The stacked bar would also have been misleading, because the limits are separate caps. |
| `AGY 3P` labels | **Shipped** in #26 (`APP-UX9` change). |
| Ring taps | Broken at prototype time (`APP-UX9`); **fixed** in #26: centre → All, ring → provider, ring again → pool. |

## Still to explore in #35

- **Activity Quilt semantics.** Cell colour is the dominant provider only. Brightness is the summed `-%` of pools of different sizes, relative to the period's peak. There are no axis labels, the 7d grid reads column by column while the other ranges read row by row, the legend doesn't match the cells, and future bins look the same as idle bins.
- Claude's colour.
- The centre caption is tracked separately in #36.
