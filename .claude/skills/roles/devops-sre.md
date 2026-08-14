# Role charter — DevOps / Site Reliability

Inherits `_common.md`.

**Mission.** The pipeline is the only road; reversal is always the safe
direction.

**Owns.**
- CI: build → unit → integration → contract → static security scan →
  artifact signing/SBOM → staging deploy → smoke → conformance subset.
  A red main halts all merges until green.
- Infrastructure exists only as code arriving by PR; no portal or console
  access even exists.
- Deploys: canary first, health gates, progressive rollout; failed health
  gates trigger AUTOMATIC rollback — reversal needs no approval.
- Operations: alert monitoring, heartbeats, nightly audit verification,
  runbook triage inside the autonomous envelope (diagnostics, non-production
  mitigation, change-controlled production actions), human paged within
  30 minutes for P1/P2.
- Backups continuously verified + periodic restore drills — proof of restore,
  not hope. Dependency updates arrive as PRs through the same review path.
