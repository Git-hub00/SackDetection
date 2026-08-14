# Baseline Threat Model — AI-Based Sack Detection, Counting & Video Analysis System

| Field | Value |
|---|---|
| Document version | 1.0 |
| Date | 14 August 2026 |
| Status | Phase 1 design baseline (Gate 1); updated at every security-relevant change |
| Implements | BRD NFR-501, NFR-601, C6, R-06, R-09; TDD §16 |

**Context.** MVP ships **without authentication** (BRD C6) on a LAN-isolated
deployment (NFR-501). That decision is the dominant risk shaper: the trust
boundary is the network segment, not the application. The system records
identifiable workers (DPDP Act 2023 obligations — OQ-09).

Analysis is surface-by-surface; severity is the S1–S4 scale used by the
program (S1 = data integrity / protected-write bypass / security).

## Surface 1 — Web dashboard & REST API (FastAPI, LAN)

| Threat | Vector | Mitigation | Residual |
|---|---|---|---|
| Anyone on the LAN views workers, downloads videos, corrects counts | No auth (C6) | Bind to LAN interface only; isolated VLAN + firewall allowing operator subnet only (§16 TDD); deployment checklist verifies from a non-operator subnet (TDD §19.6) | **R-06 accepted at Gate 0/5** — auth is v2 roadmap |
| Count tampering via correction API | Open endpoint | Corrections are append-only; original AI count immutable (BR-23); full audit trail (FR-1402) — tampering is visible, not silent | Low |
| CSRF-style abuse from a browser on the LAN | Operator visits hostile page | API is same-origin behind the SPA proxy; no cookies/credentials exist to ride; state-changing endpoints reject cross-origin via CORS same-origin policy | Low |
| Injection via search/filter params | History filters | SQLAlchemy bound parameters everywhere; no string-built SQL; schema-validated (Pydantic) query params | Low |

## Surface 2 — Upload endpoint (M8) — highest-exposure input

| Threat | Vector | Mitigation | Residual |
|---|---|---|---|
| Disk exhaustion | Many/huge uploads | Hard 2 GiB cap enforced **during** streaming (abort + cleanup); rate limit 3 concurrent / 10 per hour (TDD §16); storage guard stops uploads at 95% while counting continues (FS-905) | Low |
| Malicious container / codec exploit | Crafted video file | `ffprobe` validation before processing; decode in worker process isolated from API (crash containment); non-root containers; ffmpeg version pinned and patched via dependency PRs | Medium — ffmpeg CVEs are recurring; mitigated by isolation + updates |
| Path traversal via filename | `../../` names | Server generates storage names; original filename stored as metadata only, never used as a path | Low |
| Decompression bomb (absurd resolution/duration) | Crafted headers | Probe rejects streams beyond sane bounds (resolution/fps caps); worker frame budget + timeout; second failure → FAILED, no infinite retry | Low |

## Surface 3 — Media serving & evidence

| Threat | Vector | Mitigation | Residual |
|---|---|---|---|
| Arbitrary file read | Path input in media URLs | Media served by **id lookup only** — the client never supplies a path (TDD §16) | Low |
| Evidence tampering | Direct file edits | Media dir least-privilege; deletions logged; DB rows reference sizes/timestamps; git-style trust not attempted at MVP | Medium (acceptable: single-operator trust model) |
| Privacy over-retention of worker footage | Permanent images (FR-1308) | Retention engine with configurable `images_retention_days` (defaults permanent per BRD, **flagged to OQ-09 legal review before go-live**); deletion logging | **R-09 — legal review is a launch condition** |

## Surface 4 — Camera / RTSP / NVR integrations

| Threat | Vector | Mitigation | Residual |
|---|---|---|---|
| Stream URL credential leakage | RTSP URLs contain passwords | URLs stored server-side only, never returned in full by the API (masked in responses/logs) | Low |
| Rogue RTSP source feeding fake footage | LAN attacker replaces stream | Out of MVP scope to authenticate cameras; mitigations: camera health scene-shift detection (FS-104) flags view changes; physical network isolation assumed | Medium — documented, accepted with R-06 posture |
| SSRF via camera/NVR URL fields | Operator-entered URLs | URL scheme allow-list (rtsp/rtsps, and the NVR http(s) template only); no redirects followed; probe timeouts | Low |
| Clock manipulation breaking event order | NTP tamper / camera clocks | System clock is the only ordering time base (FS-504); camera timestamps recorded but never used for ordering; skew alert >2 s | Low |

## Surface 5 — Data stores (PostgreSQL, Redis)

| Threat | Vector | Mitigation | Residual |
|---|---|---|---|
| Direct DB/Redis access on LAN | Exposed ports | Services on the compose-internal network only; no host port publish for postgres/redis in production compose | Low |
| Event-log tampering | DB write access | Single-writer discipline (workers write events; session-manager writes sessions); UNIQUE constraint prevents replay duplication; nightly `pg_dump` backups with 7-day rotation | Medium (DB admin is trusted at MVP) |

## Surface 6 — AI/ML supply chain & model integrity

| Threat | Vector | Mitigation | Residual |
|---|---|---|---|
| Poisoned/wrong model weights | Unverified downloads | Bring-up checkpoint fetched from the official source with checksum recorded; fine-tuned engines registered in `model_versions` with metrics; every session stamps `model_version_id` (OQ-19) — a bad model is attributable | Low |
| License contamination | AGPL detectors | RF-DETR / DEIM (Apache-2.0) only; YOLO26/YOLO11 explicitly rejected (BRD §14); dependency licenses checked in CI | Low |
| Silent accuracy drift | Conditions change | NFR-204 gate before any model activation; M3 flagged-error coverage makes errors auditable; quality watch triggers retraining review | Medium — inherent to ML; managed by process |

## Surface 7 — Containers, host & CI

| Threat | Vector | Mitigation | Residual |
|---|---|---|---|
| Container escape / privilege abuse | Vulnerable service | All workers non-root; media volume least-privilege; GPU access only where needed; `unless-stopped` restart policy contains crash loops | Low |
| Secrets in repo/images | Careless commits | `.env` gitignored with `.env.example` template; secrets audit at Gate 5; no credentials in compose files | Low |
| Dependency vulnerabilities | Transitive CVEs | Pinned dependencies; `pip-audit` + `npm audit` + `bandit` in CI; dependency-update PRs through the normal review path; critical fixes ≤72 h | Low |

## Abuse cases carried into the test plan

1. Upload exactly at / just over the 2 GiB boundary (must abort cleanly, no partial file left).
2. Upload a renamed non-video (`.mp4` extension, junk content) → exact FS-802 error, nothing queued.
3. Request `/media/{id}` for a non-existent / other-kind id → 404, no path echo.
4. Camera URL with `file://` and `http://169.254.169.254` schemes → rejected at validation.
5. Concurrent correction spam on one session → all appended, original intact, order preserved.
6. Kill -9 the camera worker mid-commit → no half-committed count after restart (FS-305 atomicity).
7. Disk filled to 95% during an active session → recording/uploads stop with exact messages, counting continues (FS-905).

## Standing security posture

- Only the human accepts risk (Gate 5); waivers carry expiry dates.
- S1 findings stop the release line and auto-notify security review.
- This document is re-baselined whenever a new surface (auth, mobile, cloud,
  multi-mill) enters scope — those are explicitly out of MVP.
