# Gate Ledger — sack-detection

Every gate requires an explicit human approval in plain language. **No reply is
never treated as approval.** Gate 7 additionally requires the human's own
one-click on the production environment — no agent identity can deploy.

| Gate | Approves | Status | Verdict | Date | Evidence |
|---|---|---|---|---|---|
| G0 | Scope + program profile (program.yaml) | **APPROVED** | "Approved" (human reply, verbatim) | 2026-08-14 | [Gate 0 package](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163053569) |
| G1 | Design baseline: FSD v1.0, TDD v1.0, UX v1.0, threat model v1.0 | **APPROVED** | "Approved" (human reply, verbatim) | 2026-08-14 | [Gate 1 package](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163053569) |
| G3 | Plan: epics, stories, sequence, real-vs-stubbed expectations | **APPROVED** | "Approved — unlock the build queue" (human reply, verbatim) | 2026-08-14 | [Gate 3 package](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163151873) |
| G5 | Security verdict — human accepts risk or blocks | **AWAITING HUMAN** | Package prepared, verdict *conditional pass*. Three items cannot be closed from the repository — see below. | 2026-08-14 | [`docs/security-verdict.md`](docs/security-verdict.md) |
| G6 | Change advisory — deployment window | **AWAITING HUMAN** | Package prepared. | 2026-08-14 | [`docs/release-notes.md`](docs/release-notes.md), [`docs/test-exit-report.md`](docs/test-exit-report.md), [`ops/install.md`](ops/install.md) |
| G7 | Production deploy — human one-click only | NOT REACHED | Blocked on G5 and G6. | — | — |

## Open conditions attached to G5

These are stated as conditions rather than resolved, because none of them can
honestly be signed off by the agent that wrote the code:

1. **R-06 — no authentication (BRD C6).** Needs an explicit written acceptance from a
   named person. The network segment is the entire security boundary.
2. **LAN-only reachability (NFR-501).** Needs a port scan of the deployment host from
   outside the operator subnet, confirming 8080 and 5432 are unreachable. The
   configured bind is `0.0.0.0`, so the firewall is the control.
3. **NFR-601 — worker privacy under the DPDP Act 2023.** Needs legal review of
   indefinite retention of identifiable vehicle/worker images (FR-1308, OQ-09).

## Note on G4 (per-PR review gates)

The flow's per-change gate is the independent review on every pull request. Those are
recorded per ticket in `programs/sack-detection/reviews/`, not in this ledger. The
rule enforced throughout: **an author never approves or merges its own change**, and a
review that reaches three rounds without convergence is parked with a decision memo
rather than merged.

## Record format

Each verdict row links the package the human saw, quotes the human's reply
verbatim, and lists any conditions attached to the approval. Conditions become
tracked work items before the next gate.
