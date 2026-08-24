# Gate 5 — Security verdict package

| Field | Value |
|---|---|
| Date | 14 August 2026 |
| Branch | `feature/SAC-13` |
| Baseline | `docs/threat-model.md` v1.0 (Gate 1) |
| Verdict | **Conditional pass — two items require a human risk acceptance, one requires a firewall check before go-live** |
| Prepared by | the build agent; **not** self-approving. Gate 5 needs a named person. |

This document does one thing the threat model cannot: it checks each claimed
mitigation against the code that is actually on the branch. Three claims did not
match, and saying so is the point of the exercise — a threat model that describes
controls nobody implemented is worse than no threat model, because it stops anyone
looking.

---

## 1. Discrepancies found between the threat model and the code

| # | Threat model claimed | Reality on the branch | Action taken |
|---|---|---|---|
| 1 | "rate limit 3 concurrent / 10 per hour (TDD §16)" | **Not implemented.** Nothing bounded upload frequency. | **Implemented.** `_enforce_rate` refuses with 429 *before the body is streamed*, so a rejected upload costs no disk. Config keys `uploads.max_concurrent` / `max_per_hour`. Two tests, one asserting no file is written. |
| 2 | "Probe rejects streams beyond sane bounds (resolution/fps caps)" | **Not implemented.** Any resolution or duration inside 2 GiB was accepted. | **Implemented.** `_exceeds_bounds` refuses beyond 7680×4320, 120 fps, or 6 h, naming the bound and the measurement. Zero/missing probe values are *not* breaches — OpenCV reports 0 fps for files it decodes fine, and refusing those would reject readable footage. Five tests. |
| 3 | "`ffprobe` validation before processing" | **Deviation.** Validation uses OpenCV `VideoCapture`, not `ffprobe`. | **Recorded, not changed.** OpenCV opens and decodes a frame, which is a stronger check than metadata parsing: a file whose headers lie still fails. Recorded in `docs/tdd.md` §2.2. The residual is that ffmpeg's demuxers are still reached, via OpenCV — so item 3 in §3 below stands either way. |

Everything else in the threat model was verified present. Details below.

---

## 2. Verified controls

### Surface 1 — dashboard and REST API

| Control | Verified how |
|---|---|
| CORS is an explicit origin list, not `*`, with `allow_credentials=False` | `backend/app/api/main.py:47-58`. A wildcard on an unauthenticated LAN API would let any page an operator opens drive it. |
| No string-built SQL anywhere | Every query is SQLAlchemy Core/ORM with bound parameters. The one place raw SQL appears (`system_state` label allocation) uses bound `text()` params. |
| Query parameters are schema-validated | Pydantic models on every request body; `Query(...)` bounds on `page`, `per_page`, `limit`. `per_page` is capped at 200 so a client cannot ask for the whole table. |
| Corrections are append-only; the AI's count is immutable | `add_correction` inserts into `corrections` and writes only `corrected_count`. Asserted at the **database-column level** in `test_api.py`, because an earlier version wrote to a Python attribute that did not exist and returned 201. |

### Surface 2 — upload endpoint

| Control | Verified how |
|---|---|
| 2 GiB cap enforced on **bytes received**, not Content-Length | `create_upload` counts written bytes and aborts mid-stream with cleanup. Test asserts the partial file is removed. |
| Server generates storage names | `f"{uuid4().hex}.{suffix}"`; the original filename is stored as metadata only and never used as a path. |
| Container and codec allow-lists | Suffix checked against config before anything is written; codec after probing. |
| Decode happens in a worker process, not the API | `upload_worker_main.py` is a separate container; a decoder crash cannot take the API down. |
| Non-root container | `backend/Dockerfile:9,16` — `useradd --uid 10001 sackcount`, `USER sackcount`. |
| Storage guard stops uploads at 95% while counting continues | `storage_verdict` returns `stop_uploads=True` only at STOP, and has no field that could stop counting. Tested. |

### Surface 3 — media serving

| Control | Verified how |
|---|---|
| Media served by **id only** | `GET /api/media/{asset_id}`. No endpoint accepts a path. |
| A stored path outside the media root is refused | `_resolved_path` resolves and checks `is_relative_to(root)`, returning 409. Only this system writes those rows; the check is for a database someone has edited. |
| Evidence for an alert cannot be deleted | `DELETABLE_KINDS` excludes `CLIP`; deleting one returns 409 with the reason. Deleting the proof behind an uncertainty flag would leave the flag unanswerable. |
| A clip expiring cannot delete its alert | Migration `b1c4e77a2f18` sets the evidence FK to `ON DELETE SET NULL`. |

### Surface 4 — camera registration

| Control | Verified how |
|---|---|
| Stream URL scheme allow-list | `ALLOWED_STREAM_SCHEMES = {"rtsp", "rtsps"}` in `stream.py`, enforced in the source itself and not only at registration — so a `file://` or metadata-IP target can never reach a decoder even if a bad row exists. |
| Credentials are stripped from logs | `_mask()` rewrites `user:pass@host` to `***@host` before any log line. |

### Surface 5 — the model

| Control | Verified how |
|---|---|
| A model's claimed accuracy cannot suppress the bring-up banner | `is_bring_up` treats a recorded verdict as final; only `PASS` clears it. **This had a real defect** — good numbers could override an explicit `BRING_UP`/`FAIL` verdict — found while building the Settings screen and fixed. 11 tests now pin the ordering. |
| Licence provenance is recorded | `finetune.py` writes `start_weights` and a licence note into the model card, so AGPL bring-up weights cannot be mistaken for the Apache-2.0 path a customer build requires. |

---

## 3. Residual risks requiring a human decision

### R-06 — no authentication (BRD C6) · **must be accepted by a person**

The trust boundary is the network segment, not the application. Anyone who can
reach the host can view footage of identifiable workers, download videos, and post
count corrections.

What reduces it: corrections are append-only and fully attributed, so tampering is
*visible* rather than silent; CORS is same-origin with no credentials; there are no
credentials to steal because none exist.

What does not reduce it: nothing in this codebase can. **The configured bind address
is `0.0.0.0`** — deliberately, because the service runs in a container and must be
reachable from the host — which means the firewall and VLAN are the entire control.

**Required before go-live:** a port scan of the deployment host from outside the
operator subnet, confirming ports 8080 and 5432 are unreachable. Result recorded
here. This is the one item in this package that cannot be closed from the
repository.

### R-09 / NFR-601 — worker privacy under the DPDP Act 2023 · **legal review**

The system records identifiable workers, and FR-1308 currently says first/final
vehicle images are kept until manually deleted. `PROTECTED_KINDS` implements exactly
that: those images are never auto-expired.

Whether "kept indefinitely" is lawful under purpose-limitation and storage-limitation
obligations is a legal determination, and the BRD flags it as such. The engineering
position: **a decision to expire them is a data change, not a code change** — the
retention engine already honours whatever `retention_until` those rows carry, so
setting a policy is a configuration exercise once the legal answer exists.

### R-24 — a camera password was committed to this repository · **rotate it; only the owner can**

**Added 23 Aug, and it invalidates a claim made lower down in this same document.** §4
below said *"No credentials in the repository."* That was false. SAC-84 found one site's
camera password and one camera's hardware address hard-coded as the defaults in the
operator scripts, so every copy of this tool carried them.

The working tree is scrubbed and both defaults are now empty, with tests that fail if any
default of that shape returns. **That does not undo the exposure.** The password is in the
git history of this repository, and anybody who has ever cloned it, forked it, or read a
diff of it has the password. Rewriting history would not help either: the clones are
already out.

**The only fix is to change the password on the camera.** Nothing in this repository can do
that — it needs somebody with the camera's web page open:

1. Open the camera's web page and change the password. Setting > System > Account on the
   CP Plus / Dahua-family firmware this project met; the path differs by make.
2. Change it in whatever the counting stack uses to reach that camera — the camera's
   stored URL in the dashboard, and any `.env` holding it. Nothing else in the tree needs
   editing, because nothing else holds it any more.
3. If the camera is reachable from anywhere but the mill's own network, do this before
   anything else. The stack has no authentication of its own (R-06), so the camera's
   password is the only thing standing in front of its video.

Until that is done this risk is **open**, regardless of what the repository looks like.
Scrubbing the tree closed the *recurrence*, not the *exposure*, and reporting the scrub as
the fix would be the more dangerous half of this finding.

### ffmpeg CVE exposure · **accepted with a maintenance obligation**

Video decoding of operator-supplied files reaches ffmpeg's demuxers (via OpenCV).
ffmpeg CVEs are recurring. Mitigations in place: decode in a separate non-root
worker process, resolution/duration bounds (new, item 2 above), and a pinned version.
The obligation is ongoing dependency updates, which belongs in the operations
handover rather than being closable here.

---

## 4. Static analysis

| Tool | Result |
|---|---|
| `bandit -r backend/app training` | One finding: **B404 low/informational**, `import subprocess` in `vision/ring.py`. This is the intentional ffmpeg invocation for clip cutting. The command is built as a list (never a shell string) from server-side values only, and `escape_concat_path` quotes paths in the concat manifest — so no operator input reaches a command line. Accepted. |
| `ruff check` | Clean. |
| `mypy` | Clean over 46 modules. |
| `tsc --noEmit` | Clean. |
| Secrets | **This row said "No credentials in the repository" and was wrong.** SAC-84 found a camera password and a camera's hardware address committed as defaults in `ops/find-camera.*` and `ops/push-camera.*` — see R-24 above, which is open until the password is rotated on the camera. What remains true: `.env` is gitignored with `.env.example` committed; the database URL and Redis URL come from the environment and are deliberately excluded from the settings model so they cannot be logged with it; and no credential is in the tree *now*. The lesson is about the check rather than the finding — a claim of "no credentials" was made by reading the settings model, and the credential was in a shell script nobody thought to grep. |

---

## 5. Verdict

**Conditional pass.**

Nothing in this package blocks a pilot installation on an isolated network. **Four
items now need a person, not three** (this paragraph said three until 23 Aug):

| | needs | who |
|---|---|---|
| R-06 | no authentication — accepted in writing | the owner |
| R-09 / NFR-601 | legal review of indefinite image retention | a lawyer |
| the port scan | a physical check from outside the operator subnet | somebody at the site |
| **R-24** | **rotate the camera password that was committed** | **the owner, at the camera** |

None of the four can honestly be signed off by the agent that wrote the code, which is why
this document ends here rather than with an approval. R-24 is the one that is not a
decision but an action, and it stays open until it is done.

Three controls the threat model claimed were missing; two are now built and tested,
one is recorded as a documented deviation. That the discrepancy existed at all is the
argument for running this check against code rather than against the document.
