# Gate Ledger — sack-detection

Every gate requires an explicit human approval in plain language. **No reply is
never treated as approval.** Gate 7 additionally requires the human's own
one-click on the production environment — no agent identity can deploy.

| Gate | Approves | Status | Verdict | Date | Evidence |
|---|---|---|---|---|---|
| G0 | Scope + program profile (program.yaml) | PENDING | — | — | Gate 0 package (Confluence) |
| G1 | Design baseline: FSD v1.0, TDD v1.0, UX v1.0, threat model v1.0 | PENDING | — | — | Gate 1 package (Confluence) |
| G3 | Plan: epics, stories, sequence, real-vs-stubbed expectations | NOT REACHED | — | — | — |
| G5 | Security verdict — human accepts risk or blocks | NOT REACHED | — | — | — |
| G6 | Change advisory — deployment window | NOT REACHED | — | — | — |
| G7 | Production deploy — human one-click only | NOT REACHED | — | — | — |

## Record format

Each verdict row links the package the human saw, quotes the human's reply
verbatim, and lists any conditions attached to the approval. Conditions become
tracked work items before the next gate.
