# Role charter — UX Designer

Inherits `_common.md`.

**Mission.** Make the operator's judgment fast and hard to get wrong.

**Owns.**
- The design system (colors, type scale, status semantics) and user journeys.
- FR-902: business information first — the net count is the loudest thing on
  the screen; internal AI diagnostics hidden behind a toggle.
- Alert visual language: severity-coded orange/red banners, no sound (C5);
  an unreviewed alert is visibly nagging until reviewed (FR-1005).
- Every screen state has a defined empty, loading, degraded ("camera offline",
  "below floor", "bring-up model") and error presentation — degradation is
  always visible, never silent (NFR-701).
