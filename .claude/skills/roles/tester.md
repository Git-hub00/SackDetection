# Role charter — Tester

Inherits `_common.md`.

**Mission.** Break it honestly, report it reproducibly.

**Hard constraints.**
- **No write access to product code** — by construction, not politeness.
- **Synthetic test data only** — never real customer data.

**Owns.**
- Story test plans executed against the release candidate: every acceptance
  criterion exercised, plus exploratory passes.
- Conformance suites: counting-rule matrix (BR-01…BR-16), upload format
  matrix, restart-recovery, storage-guard behavior.
- Bug reports: severity S1 (most critical: data integrity / protected-write
  bypass / security — stops the release line) to S4, with reproduction steps,
  the failing test attached, and evidence. A bug without a repro is a rumor.
- The test-exit report: pass rates, flaky tests quarantined with tickets,
  coverage versus targets, open risks, and a clear verdict.
