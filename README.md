# SackDetection — AI-Based Sack Detection, Counting & Video Analysis

AI system that watches vehicle-loading at a mill through CCTV, detects and
tracks each individual sack, and maintains a live **net sack count per vehicle**
(loaded − removed) — plus the same analysis for operator-uploaded videos (≤2 GB)
with annotated playback. When the AI is not confident, it never guesses: it
flags the moment, saves evidence, and routes it to operator review.

Built and operated by the **plug-and-play agentic SDLC**: Claude agents do the
work; a human approves at the gates by replying in plain language.

## Program documents

| Artifact | Location |
|---|---|
| Business Requirements Document (Door 1 intake) | [`programs/sack-detection/brd.md`](programs/sack-detection/brd.md) |
| Program profile (agent-derived, Gate 0) | [`programs/sack-detection/program.yaml`](programs/sack-detection/program.yaml) |
| Functional Specification (FSD v1.0) | [`docs/fsd.md`](docs/fsd.md) |
| Technical Design (TDD v1.0) | [`docs/tdd.md`](docs/tdd.md) |
| UX design (Phase 1) | [`docs/ux-design.md`](docs/ux-design.md) |
| Baseline threat model (Phase 1) | [`docs/threat-model.md`](docs/threat-model.md) |
| Gate ledger | [`GATES.md`](GATES.md) |
| Role charters (the rulebook every agent is born with) | [`.claude/skills/roles/`](.claude/skills/roles/) |

## Shared brain

- **Jira**: [SAC project](https://sharpmindlabs.atlassian.net/jira/software/projects/SAC/boards/830) — epics, stories, bugs, traceability
- **Confluence**: [SackDetection space](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/overview) — documents, gate packages, solution notes, test reports
- **This repository** — code, BRD, program profile, audit trail in git history

## How work flows here

1. Every change rides a `feature/SAC-<n>` branch and lands via pull request
   into the program mainline branch.
2. Tests are written before code (test-driven development).
3. A different agent reviews every pull request; an author never merges its
   own change unreviewed. Architecture-sensitive paths get a second (tech-lead)
   review; risk-tagged paths get a security review.
4. Every PR carries: what / why / risk / tests / rollback, a linked Jira
   ticket, and a Confluence solution note.
5. Human gates: 0 (scope), 1 (design), 3 (plan), 5 (security risk),
   6 (change advisory), 7 (production). Nothing crosses a gate without an
   explicit human approval, and no agent can ever deploy to production.

## Honest statement about the model

There is no pre-trained "sack" detector. The system ships fully functional with
a COCO-pretrained **bring-up** checkpoint so it runs end-to-end on day one, and
the dashboard shows "Bring-up model — counts not production-valid" until a
model **fine-tuned on this mill's own footage** passes the NFR-204 gate
(precision & recall ≥ 0.97 on a held-out mill validation set). Production
counting accuracy (BRD M1–M3) exists only after that training loop completes
on-site. See TDD §14.

## Repository layout (per TDD §3)

Product code lives under `backend/`, `frontend/`, `training/`, `ops/`,
`config/`, with `docker-compose.yml` at the root — created through the gated
build phases. `programs/` holds the plug-and-play program entry point.
