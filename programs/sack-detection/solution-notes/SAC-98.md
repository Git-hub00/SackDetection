# SAC-98 · solution note — a mistyped address told an operator it was correct

**Ticket:** SAC-98 — the round-four fix for PR #22.
**Branch:** `verify-packaging` · **Base:** `main` at `2d96fc7`, merged in as the first
commit of this round.
**Date:** 2026-08-23. **Round:** four.

PR #22 ran three review rounds before SAC-98 existed. The ticket was created after round
three and carries that history; this note covers round four only, and it is written against
the round-three review at `a53dc84`
(<https://github.com/sharpmindlabs/SackDetection/pull/22#pullrequestreview-5002631389>).

---

## 0 · The branch was two commits behind `main`, and the diff lied about it

`git diff origin/main..HEAD` attributed `main`'s own rewrite of `ops/first-camera.md` and
its deletion of `ops/camera-brands.md` to this PR — a 16-file diff with 1218 lines of
`ops/` churn in it that this branch never touched. `git diff origin/main...HEAD` (three
dots) showed the truth: 13 files.

`origin/main` is merged in as this round's first commit (`412f6d4`), so the next reviewer
reads a real diff whichever form they use. The merge was clean; only `README.md` needed
content-level merging, and `§0b` of `ops/first-camera.md` — which this PR's push-route
advice cites by name — still exists after `main`'s rewrite, so the citation survives.

---

## 1 · What round three found — BLOCKER A

Round three fixed the row it was reported on and, in the same commit, broke four rows that
neither `main` nor round two got wrong.

### The mechanism, exactly

`well_formed` was introduced to replace `accepts` as the rule behind the wrong-kind
sentence. Two things changed together:

```python
if accepts(kind, address):      # 2aa2855 — the guard in wrong_kind_advice
if well_formed(kind, address):  # a53dc84
```

Tightening that guard makes it fire **less** often, so strictly more addresses fall through
to `kind_that_fits`. Tightening `kind_that_fits` the same way was supposed to compensate,
and on the `IPWEBCAM` side it did.

On the `RTSP` side nothing tightened, because **`well_formed` was a tautology there**.
`candidate_urls(KIND_RTSP, x)` returns `[x]`, so both of `well_formed`'s comparisons
compared a string to itself:

* `_same_authority(a, a)` is `True` by that function's first line;
* `typed_path in {typed_path}` is `True`.

The whole rule collapsed to its own first line, `accepts(...)` — the rule round two
shipped. Measured over 22 strings, `well_formed(KIND_RTSP, ·)` and `accepts(KIND_RTSP, ·)`
did not differ on one of them.

The docstring described this as `RTSP` passing "trivially and *provably*" rather than by
exemption. That phrasing was the hole, not the proof. A tautology proves nothing except its
own emptiness, and calling it a proof is what stopped anybody looking at it.

### The failure an operator meets

An operator drops a letter — `rtp://` instead of `rtsp://`, the likeliest typo of that
scheme there is — selects *Phone running the IP Webcam app*, and is told:

> `rtp://10.0.0.5:554/ch1` is not an address for "Phone running the IP Webcam app", but it
> is a complete address for "CCTV camera over RTSP". If that is what this camera is, change
> "What kind of camera" to "CCTV camera over RTSP" and add it again — **the address itself
> does not need changing.**

They now have a camera that will never connect and a message saying nothing is wrong with
the address, which sends them to change the one field that was right. It is round two's
defect verbatim, mirrored — and it was introduced by the commit whose purpose was deleting
that sentence.

### Why the suite could not see it

`TestAMistypedAddressIsReportedAsMistyped` asserted `"does not need changing" not in detail`
over 13 parametrised typos — and every one of the 13 ran `kind=KIND_RTSP`. The code under
test *branches on kind*: `candidate_urls` returns the string as typed for `RTSP` and
rebuilds three URLs for `IPWEBCAM`. A fixture that pins one kind cannot see a rule that is
right on one branch and vacuous on the other.

That is the same defect class as a fixture more discriminating than production: **it could
not fail on the bug it existed to catch.**

---

## 2 · The three-column table, re-measured

Measured at this round's head, and at `main` and `a53dc84` in separate checkouts. Each tree
was loaded with `sys.path` pointed at its own `backend/`, and each measurement **refused to
run** unless two things held: `app.__file__` was inside that tree, and the tree's symbol
signature matched what the commit is supposed to have (`main`: neither `accepts` nor
`well_formed`; `a53dc84`: both, no `KIND_SCHEMES`; round four: all three). This is the
provenance defence the editable install requires — the `app` finder resolves to
`/home/user/SackDetection/backend`, not to a worktree.

| chosen as *phone*, typed | `main` 2d96fc7 | round three `a53dc84` | **round four (head)** |
|---|---|---|---|
| `rtp://10.0.0.5:554/ch1` | honest | **"does not need changing"** | **honest** |
| `http://10.0.0.5:8080?x=1` | honest | **"does not need changing"** | **honest** |
| `rstp://10.0.0.5:554/ch1` | honest | **"does not need changing"** | **honest** |
| `rtsp://10.0.0.5:0/ch1` | honest | **"does not need changing"** | **honest** |
| `rtsp:/10.0.0.5:554/ch1` (RTSP) | honest | honest — round three's real fix | **honest** |
| `10.0.0.5` (RTSP) | *false* "no host in it to dial" | advice | advice |

"honest" for the first four is *"Nothing answered with video at 10.0.0.5:554. Check the
phone is awake, on the same network as this server, and that its address has not
changed…"* — the reachability sentence, which is true. For `rtsp:/10.0.0.5:554/ch1` it is
*"…that address has no host in it to dial… Check the address as typed…"*, which is also
true: there is no host called `10.0.0.5` in that string as far as anything that parses it is
concerned.

The last row is **dispute 1, and it is advice on purpose** — see §5. It is the one row where
this branch deliberately differs from `main`, and the reviewer adjudicated in favour of
keeping it.

Round three's row-3 fix is intact. No row regressed.

---

## 3 · The fix

`well_formed` now asks a third question that `RTSP` can actually fail: **is the scheme the
operator wrote a scheme this kind is dialled over, and is the port a candidate names the
port it is dialled at?**

```python
KIND_SCHEMES: dict[str, frozenset[str]] = {
    KIND_RTSP: frozenset({"rtsp", "rtsps"}),
    KIND_IPWEBCAM: frozenset({"", "http", "https", "rtsp"}),
}
```

Three decisions in that are load-bearing, and each of them is a place this could have been
got wrong in the same way as last time.

**The scheme is read off what was typed, not off the candidates.** The other two halves of
`well_formed` are read off `candidate_urls`, and that is exactly why they were vacuous for
`RTSP`. Reading the scheme the same way would be vacuous for `IPWEBCAM` in the mirror-image
way: that kind rebuilds its candidates through `parse_endpoint` and throws the typed scheme
away, so `gopher://192.168.1.42:8080/video` would rebuild into three `http`/`rtsp` URLs and
pass. One rule, asked once, of the string in front of the operator.

**The scheme is not read with `urlsplit`.** `urlsplit("rtsp:/10.0.0.5:554/ch1").scheme` is
`"rtsp"` — a *correct* scheme, for the string whose fault is that its scheme is broken.
Using a URL parser here would have made a mistyped scheme indistinguishable from a right
one on precisely the input round two was about. `_typed_scheme` reads the text before a
literal `://` and nothing else, for the same stated reason `_typed_parts` refuses `urlsplit`.

**Why the scheme is the right thing to check for `RTSP` specifically.** `inspect_endpoint`
files **everything that is not http/https** under RTSP. So `rtp://` was not rejected as an
unknown protocol — it was dialled as RTSP, came back as an ordinary unreachable host, and
looked exactly like a working address that happened to be switched off. The scheme is the
one property of an RTSP address that no parser normalises into agreement with itself.

A port of `0` is the second half. `_dial_target` computes `port or _default_port(scheme)`
and `0` is falsy, so a typed `:0` is silently read as "no port given": measured,
`rtsp://10.0.0.5:0/ch1` dials `10.0.0.5:**554**`. Reporting the typed address as needing no
change is reporting a substitution the operator did not ask for.

### What changed, measured rather than reasoned

A 64-address corpus × 2 kinds, snapshotted before and after. **26 cells change and no
correct address regresses.**

* **4** are the reported rows.
* **4** more are scheme typos of the same class that nobody had reported —
  `file://x/y`, `gopher://h:70/1`, `ftp://10.0.0.5/x`, `//10.0.0.5:554`. All four were
  "complete addresses for CCTV over RTSP" before.
* **3** are a **gain**: `http://192.168.1.42:8080/video`, `…/videofeed` and
  `https://…/video` — the phone's own URL, which is the commonest paste there is — chosen
  as *CCTV camera over RTSP* used to get **no wrong-kind advice at all**, because the
  vacuous check made the guard fire. The operator was sent to check an address that was
  perfect. They now get the dropdown named.
* The rest are the same rows seen from the other kind's side.

Unchanged and verified: every canonical address of each kind (`rtsp://`, `rtsps://`,
credentialed RTSP, bracketed IPv6, the app's own `h264_ulaw.sdp` endpoint, every entry of
`WELL_FORMED_ELSEWHERE`), the `rtsp:/` row, and dispute 1's `10.0.0.5`.

---

## 4 · The test that catches it

`kind` is now a parameter of both `MISTYPED` assertions, and four rows are added. On
`a53dc84`'s code that is **12 failures**, and the split matters:

```
test_no_kind_is_offered_one_of_these_as_its_own_address   8   (4 rows x 2 kinds)
test_the_refusal_blames_the_address_and_not_the_dropdown  4   (the 4 rows, as a phone)
```

The 8 are the failures the review named. The other 4 are the same defect seen at the
route-level sentence rather than in the pure function.

**One correction to the brief this round was given.** It said the existing 13 `MISTYPED`
rows would produce 8 failures when run against `kind=IPWEBCAM`. They do not — measured, all
13 pass under both kinds on `a53dc84`, and `test_no_kind_is_offered…` already looped
`for kind in KINDS` over `well_formed`. The 8 failures require *adding* the four rows the
review names. The distinction matters because it locates the fixture's defect precisely: the
fixture was not only short an axis, it was also **short the four addresses that axis would
have made visible.** Both had to be fixed.

Two further tests state the property rather than the instances, so that a revert to the
tautology fails whatever the rows happen to be:

* `test_well_formed_can_actually_fail_an_rtsp_address` — over eight addresses that
  `accepts` accepts, `well_formed` must reject. This is the assertion the round-three rule
  could not have satisfied by construction.
* `test_the_scheme_is_read_off_what_was_typed_and_not_off_urlsplit` — pins the
  `urlsplit` trap, which is otherwise invisible.

Also: `_refusal` now routes through `unusable_address_detail` instead of reimplementing its
choice. Once `kind` is a parameter, half the table raises out of `parse_endpoint` before
anything is dialled (`rtsp:10.0.0.5:554/ch1` as a phone is an `AddressError`), and a helper
that only knew the probe path would have silently skipped exactly those rows.

---

## 5 · The two adjudicated disputes

Neither is relitigated here.

**Dispute 1 — `10.0.0.5` under RTSP keeps the wrong-kind advice.** Kept. `main`'s resolver
says *"that address has no host in it to dial"* about a string whose only content is a host,
while `parse_endpoint("10.0.0.5")` on the same tree returns `10.0.0.5:8080`. A true
conditional beats a false absolute. Pinned by `WELL_FORMED_ELSEWHERE`'s `192.168.1.42`, and
this round's `KIND_SCHEMES` deliberately admits the empty scheme for `IPWEBCAM` so the row
does not change.

**Dispute 2 — the `rtsp`-alone residual.** Leaving it is right; the claim that it was
*stated* was false. Grepping the branch found three hits and all three were the mechanism of
the defect being **fixed**, not the one being kept — `MISTYPED` held `rtsp:/` and `rtsp//`
and not `rtsp`.

Now stated in both places a maintainer meets it: a paragraph in `wrong_kind_advice`, and a
`KNOWN_RESIDUAL` tuple asserting the *current* behaviour. Documented as the **class** it is —
`rtsp`, `rtsps`, `http`, `https` all behave identically — with `myphone` in the tuple to show
why it cannot be fixed: an honest single-label host is indistinguishable from a truncated
scheme by anything this function can see, and separating them needs a scheme-word blacklist,
which is a guess about intent and would break the operator whose camera really is called
`http`. Refusing to guess about intent is what the last two rounds bought.

`test_the_residual_is_documented_where_a_maintainer_will_meet_it` checks the statement
rather than asserting it in prose, because "it is documented" was exactly the claim that
turned out to be false. The reviewer's own grep terms (`scheme-word`, `single-label`) now
land on it.

---

## 6 · P3 — `EXAMPLE_ADDRESS` and `KIND_HELP` were pinned on keys only

Their values are how an operator decides which option they are looking at. Two keys with
their values swapped satisfied the key check, `tsc`, and every existing test — while putting
the RTSP URL in front of somebody who chose the phone, which is the one thing that kind
refuses.

The example is now asserted **through `well_formed`** rather than against a copy of the
literal: each kind's example must be a well-formed address for that kind *and not for any
other*. So the test is a claim about the address being right for its kind, not a second
place the string is written down, and a swap fails in both directions at once.

And each `KIND_HELP` entry must interpolate its own kind's example — which
`SetupDialogs.tsx`'s comment already claimed a test saw ("swapping these two sentences swaps
the examples with them and a test sees it"), and none did.

---

## 7 · SAC-96 — the redaction helper raised on the address it existed to protect

Pre-existing, in scope because this PR's new chokepoint propagates it.

`parse_endpoint`'s port error echoed the address raw, and `unusable_address_detail` falls
back to `str(exc)`. `wrong_kind_advice` returns `None` for an unusable port — an unusable
port is unusable for *every* kind — so the fallback is exactly what an operator sees.
Measured: `POST /api/cameras` with `rtsp://admin:s3cretpw@10.0.0.5:abc/ch1` answered 422
with the password in the body, on a stack with no authentication of its own (R-06).

A port typo is the only address fault that can coexist with a **correct** password: the
credential parses, the port does not.

**The obvious fix did not work, and that is the part worth recording.** `redacted()` reads
`parsed.port` **outside** its own `except ValueError`, and `SplitResult.port` raises for a
port that is not a number. So `redacted()` and `_without_credentials()` both threw
`ValueError` on precisely this input class, and the raw string went out through the handler
above them. The one helper written to make this safe threw on the one input that needed it,
while its docstring claimed it was "safe to apply everywhere". Not in the brief; found by
measurement.

`_authority` replaces both `.port` reads and takes the port as the **text** it was written
as. That cannot be a credential: userinfo ends at the `@` and this reads only what follows
it, bracket case first so a `:` inside `[2001:db8::1]` is not mistaken for a port separator.

Redacted at the raise **and** at the chokepoint. `AddressError` is raised in more than one
place and nothing stops the next raise site being written without a `redacted()` — which is
the whole reason for having a chokepoint.

The tests assert the **absence of `s3cretpw`**, never the presence of a marker. A test that
asserts an ellipsis is in the output passes just as happily when the password is sitting next
to it.

**One honest note on that second layer.** Mutating the chokepoint's fallback back to a bare
`str(exc)` initially **survived the entire suite** — with `parse_endpoint` redacted there was
no input left that reached the fallback dirty, so the outer layer was decoration and a
reviewer would have been right to say so. It is now pinned by
`test_the_chokepoint_redacts_a_credential_it_is_handed_by_any_future_raise`, which hands the
function an exception carrying a raw credential directly. Removing either layer now fails a
test.

Still open on SAC-96 and **not** this PR's doing: `CameraDetail.tsx` renders
`camera.stream_url` raw in its Address row. `git show origin/main:…` has the identical line.

> **RETIRED 2026-09-06, on `main` at `53d2fef`** — the half of that sentence reading *"Still
> open on SAC-96"*. The render itself is unchanged: `frontend/src/pages/CameraDetail.tsx:601`
> still emits `{camera.stream_url}`. What changed is what reaches it. `ea9b7ac` *("SAC-96: the
> camera password out of every API response, a log line and the screen (#55)")* added
> `camera.stream_url = redacted(row.stream_url)` at `backend/app/api/routers/system.py:296`,
> and `test_only_the_one_funnel_builds_a_camera_response` in `test_site_api.py` asserts there
> is exactly **one** site in that module where a `CameraOut` is built — `_camera_row_out`,
> the function holding that line. That line is absent from
> `git show origin/verify-packaging:backend/app/api/routers/system.py`, which is why round
> four could not have seen it. So the Address row renders an already-redacted string, and no
> password reaches it. The raw render is a style point now, not an open credential leak.

---

## 8 · Mutation testing

Twelve mutations, each applied to a clean tree, `pg_isready` checked before each run, each
run given its own `--basetemp`, each reverted with `git checkout --` afterwards. Every kill
was checked against the two false-kill signatures the environment produces
(`FileNotFoundError: /tmp/pytest-of-root/pytest-N` from a shared basetemp, and
`psycopg.OperationalError: Connection refused` from a dead database). **Neither signature
appeared in any run**; every kill is a real assertion.

| # | Mutation | Verdict | Killing test | Actual failure |
|---|---|---|---|---|
| MA1 | delete the scheme check (revert to the tautology) | **DIES** (17) | `test_the_refusal_blames_the_address_and_not_the_dropdown[rtp://…-IPWEBCAM]` | `AssertionError: 'rtp://10.0.0.5:554/ch1' is a typo, and this told the operator it was correct (kind=IPWEBCAM)` |
| MA2 | drop the port-0 check | **DIES** (5) | same, `[rtsp://10.0.0.5:0/ch1-IPWEBCAM]` | `AssertionError: 'rtsp://10.0.0.5:0/ch1' is a typo, and this told the operator it was correct (kind=IPWEBCAM)` |
| MA3 | read the scheme with `urlsplit` | **DIES** (1) | `test_the_scheme_is_read_off_what_was_typed_and_not_off_urlsplit` | ``AssertionError: no `://`, so no scheme typed`` |
| MA4 | let `KIND_RTSP` claim `http`/`https` | **DIES** (5) | `test_the_refusal_blames…[http://10.0.0.5:8080?x=1-IPWEBCAM]` | `AssertionError: 'http://10.0.0.5:8080?x=1' is a typo, and this told the operator it was correct` |
| MA5 | put the raw address back in the port error | **DIES** (1) | `test_a_port_typo_beside_a_password_does_not_publish_the_password` | `AssertionError: the password survived: "'rtsp://admin:s3cretpw@10.0.0.5:abc/ch1' does not have a usable port…"` |
| MA6 | un-redact the chokepoint fallback | **DIES** (1) | `test_the_chokepoint_redacts_a_credential_it_is_handed_by_any_future_raise` | `AssertionError: the chokepoint passed a credential through: 'rtsp://admin:s3cretpw@10.0.0.5:abc/ch1' does not have a usable port: nope` |
| MA5+6 | both redaction layers at once | **DIES** (2) | the two above | as MA5, plus the route test |
| MA7 | restore the raising `.port` read in `redacted` | **DIES** (7) | `test_redacted_never_raises_on_an_address_whose_port_is_unreadable` | `ValueError: Port could not be cast to integer value as 'abc'` out of `redacted` |
| MA8 | swap the two `EXAMPLE_ADDRESS` values | **DIES** (1) | `test_each_kinds_example_address_is_a_real_address_for_that_kind` | `AssertionError: the dialog offers '192.168.1.42:8080' as the example for RTSP, and this module does not consider it an address for RTSP at all` |
| MA9 | CCTV help sentence quotes the phone's example | **DIES** (1) | `test_each_help_sentence_quotes_its_own_kinds_example` | `AssertionError: RTSP's help sentence does not quote RTSP's own example` |
| MA10 | delete the residual paragraph | **DIES** (1) | `test_the_residual_is_documented_where_a_maintainer_will_meet_it` | `AssertionError: assert 'class rather than a case' in '…'` |
| MA11 | drop `KIND_IPWEBCAM` from `KIND_SCHEMES` | **DIES** (17) | `test_a_phone_address_typed_as_rtsp_names_the_kind_to_pick` | `assert 'is not an address for "CCTV camera over RTSP"' in '127.0.0.1:8081 could not be opened: that address has no host in it to dial…'` |

MA6 is the one worth reading twice: it **survived** on first attempt, and the test that kills
it was written because it survived. MA11 is the reason `KIND_SCHEMES` is pinned to `KINDS` —
a kind missing from it is read as `.get(kind, frozenset())`, which quietly means "no address
is ever well formed for you": no advice, no exception, and the honest-but-wrong sentence for
every address. Silent, and in the direction that looks like the code working.

After the last mutation, `git status` and `git diff` were both empty and each mutation anchor
was confirmed present in its **fixed** form.

---

## 9 · Gates

All read by `echo $?` directly, never through a pipe. Backend against a postgres and redis
of this worktree's own (`127.0.0.1:55422` / `63792`), so no other agent's suite shares the
database; `--basetemp=/tmp/pytest-pr22r4` so no two runs destroy each other's results.

| Gate | Result | Exit |
|---|---|---|
| `python3 -m pytest --basetemp=/tmp/pytest-pr22r4 -q` | **2084 passed, 8 skipped** | **0** |
| `npm run test` (vitest) | **305 passed**, 9 files | **0** |
| `npx tsc --noEmit` | clean | **0** |
| `npm run build` | built, 60 modules | **0** |
| `python3 -m ruff check .` (from `backend/`) | All checks passed! | **0** |
| `python3 -m ruff format --check .` | 147 files already formatted | **0** |
| `python3 -m mypy app` | no issues, 67 source files | **0** |
| `bandit -q -r backend/app -ll` (the CI form) | no medium+ | **0** |

Round three measured 1997 passed / 8 skipped. The 87 new tests are this round's:
`MISTYPED` grew from 13 rows to 17 and gained a `kind` axis (two assertions, 13 → 34 each),
plus the honest-sentence test (17), `RTSP_MALFORMED_BUT_DIALABLE` (8), `KNOWN_RESIDUAL` (5),
the parametrised `redacted` test (3), the parametrised route redaction test (2), and seven
singles.

`bandit` without `-ll` still exits 1 on one pre-existing Low `B110 try_except_pass` at
`app/services/upload_preview.py:108`. Untouched, and outside what CI asks for — CI runs the
`-ll` form. Not "fixed".

---

## 10 · What was not done

* **No browser measurement this round.** Round three measured all ten screen cases in
  Chromium at `a53dc84` and I did not repeat them. The reason is stated rather than
  glossed: I ran eleven mutation passes, and round three invalidated one of its own browser
  measurements by having a uvicorn alive across a mutation window — it had imported a
  mutated `system.py` and answered with the sentence the fix had removed. Rather than take a
  measurement I could not vouch for the provenance of, I measured the same sentences through
  `resolve_source` and `unusable_address_detail` — the functions the routes call — and left
  the browser column to the reviewer. The three-column table in §2, the corpus diff in §3
  and the mutation table in §8 are all process-isolated measurements with a provenance
  assertion in front of them.
* **`CameraDetail.tsx` still renders `stream_url` raw** (§7). Identical on `main`; belongs
  to SAC-96, not to this PR.
* **The `rtsp`-alone residual is still there** (§5). Kept deliberately, now documented and
  pinned.
* **`frontend/node_modules` was installed to run the frontend gates** and is not committed.

### One environment note for the next round

The shared scratchpad directory is **not** isolated per agent. A script of mine at
`…/scratchpad/mutate.py` was overwritten mid-run by another agent working on PR #26, whose
own `mutate.py` had the same name and a different schema. It failed loudly (a `KeyError` on
my mutation id) rather than silently mutating the wrong tree — its target was a different
worktree — but a same-named script with a *compatible* schema would not have. Mutation
harnesses should live under a per-branch path; mine moved to `/tmp/pr22r4-private/`.

---

## 11 · Re-verified on `main` at `53d2fef` — 2026-09-06

SAC-98 was raised as a To Do ticket after this note was written, so the first question was
whether its seven acceptance criteria still describe an open defect. They do not: PR #22
merged at `a7126fb` — *"Merge PR #22: camera-kind selector + credential redaction
(independently reviewed: SOUND)"* — and `git merge-base --is-ancestor origin/verify-packaging
53d2fef` exits 0, so the whole branch, round four included, is in `main`. Nothing was
re-implemented here.

Everything below was measured in a worktree of `53d2fef` with `app.__file__` asserted to be
inside it (`/home/user/wt/sac-98/backend/app/__init__.py`) before any figure was read, because
the editable install otherwise resolves `app` to the main checkout — the same provenance
defence §2 describes.

### The seven criteria, each against the thing that pins it

| # | Criterion | Measured on `53d2fef` | Pinned by |
|---|---|---|---|
| 1 | `well_formed` can fail an RTSP address | `well_formed(RTSP, ·)` is `False` for **8 of 8** probes that `accepts(RTSP, ·)` accepts | `test_well_formed_can_actually_fail_an_rtsp_address` |
| 2 | the four regressed rows honest, `rtsp:/` still fixed | the table below | `test_the_refusal_blames_the_address_and_not_the_dropdown` |
| 3 | `MISTYPED` parametrised across every kind | both assertions carry `@pytest.mark.parametrize("kind", KINDS)`, and the eight failures are reproduced below | `test_no_kind_is_offered_one_of_these_as_its_own_address` |
| 4 | the residual documented as a class | `wrong_kind_advice.__doc__` carries *"a class rather than a case"* and names all five `KNOWN_RESIDUAL` words | `test_the_residual_is_documented_where_a_maintainer_will_meet_it` |
| 5 | `EXAMPLE_ADDRESS` / `KIND_HELP` pinned by value | swapping the two values fails; each help sentence must interpolate its own kind's example | `test_each_kinds_example_address_is_a_real_address_for_that_kind`, `test_each_help_sentence_quotes_its_own_kinds_example` |
| 6 | a password produces a message with no password in it | asserted on the absence of `s3cretpw`, never on the presence of a marker | `test_a_port_typo_beside_a_password_does_not_publish_the_password` |
| 7 | `origin/main` merged in | `412f6d4`, and the branch itself is in `main` at `a7126fb` | — |

### The three-column table, measured again

Both columns below are this tree. The left one is `53d2fef` with the scheme gate and the
port-0 gate cut out of `well_formed`, which leaves that function's executable text
**byte-identical** to the body `git show a53dc84:backend/app/vision/sources.py` holds —
compared as raw text rather than by eye. So it is round three's rule running against round
four's fixture, which is what makes that column measurable at all without a second checkout.

| chosen as *phone*, typed | round three's rule, restored | **`53d2fef` as it ships** |
|---|---|---|
| `rtp://10.0.0.5:554/ch1` | **"does not need changing"** | honest |
| `http://10.0.0.5:8080?x=1` | **"does not need changing"** | honest |
| `rstp://10.0.0.5:554/ch1` | **"does not need changing"** | honest |
| `rtsp://10.0.0.5:0/ch1` | **"does not need changing"** | honest |
| `rtsp:/10.0.0.5:554/ch1` (as RTSP) | honest | honest |
| `10.0.0.5` (as RTSP) | advice — dispute 1, kept | advice |

Round three's own fix (row 5) survives in both columns, and no row regressed.

### Mutations run in this pass

Each was applied to a clean tree, reverted with `git checkout --`, and confirmed
byte-identical by `cmp` against a copy taken before the edit, with `git status --porcelain`
empty afterwards.

| Mutation | Result | Killing test |
|---|---|---|
| cut the scheme gate **and** the port-0 gate from `well_formed` (= `a53dc84`'s body) | **24 failed, 224 passed** | `test_no_kind_is_offered_one_of_these_as_its_own_address` ×**8**, `test_the_refusal_blames_the_address_and_not_the_dropdown` ×**4**, `test_well_formed_can_actually_fail_an_rtsp_address` ×8, four singles ×1 |
| put the raw address back in `parse_endpoint`'s port error | **1 failed** | `test_a_port_typo_beside_a_password_does_not_publish_the_password`, on `the password survived: "'rtsp://admin:s3cretpw@10.0.0.5:abc/ch1' does not have a usable port: Port could not be cast to integer value as 'abc'"` |
| swap the two `EXAMPLE_ADDRESS` values in `SetupDialogs.tsx` | **1 failed** | `test_each_kinds_example_address_is_a_real_address_for_that_kind` |
| delete *"class rather than a case"* from the residual paragraph | **1 failed** | `test_the_residual_is_documented_where_a_maintainer_will_meet_it` |

The **8** and the **4** in the first row are exactly the split §4 records, and the 8 is the
figure the ticket's criterion 3 asks to see fail. The other twelve failures come from five
tests round four added — `test_well_formed_can_actually_fail_an_rtsp_address`,
`test_the_phones_own_url_typed_as_rtsp_now_names_the_dropdown`,
`test_a_scheme_neither_list_holds_is_refused_by_both`,
`test_a_port_of_zero_is_not_the_port_it_gets_dialled_at` and
`test_a_phone_address_written_with_a_scheme_no_phone_serves_is_refused`, none of which
`git show a53dc84:backend/tests/test_camera_sources.py` defines. So the **24** is not
comparable to a checkout of `a53dc84`; only the two named counts are.

### Gates at `53d2fef`, run from `backend/`

    python3 -m pytest -q tests/test_camera_sources.py tests/test_site_api.py
        301 passed, 103 warnings in 78.23s
    python3 -m ruff check .          All checks passed!                       exit 0
    python3 -m ruff format --check . 172 files already formatted              exit 0
    python3 -m mypy app              Success: no issues found in 69 source files   exit 0

**Two figures in §9 no longer describe `main`, and neither is §9's error.** §9 records
`ruff format` over **147** files and `mypy` over **67** source files, true of
`verify-packaging` on 2026-08-23. On `53d2fef` they are **172** and **69**. Counted rather
than assumed: `git ls-tree -r --name-only` finds 147 tracked `.py` files under `backend/` at
`origin/verify-packaging` and 172 at `53d2fef` (32 added and 7 removed by work that merged
after PR #22), and 67 versus 69 under `backend/app/`, which is `mypy`'s argument. §9 is a
dated record of round four's own tree and stands as one; this paragraph exists so nobody
reads those two numbers as current. The full suite was **not** run in this pass, so §9's
`2084 passed / 8 skipped` is neither confirmed nor contradicted here.
