# SAC-99 · solution note — a bundle shipped a credential, and its own manifest vouched for it

**Ticket:** SAC-99 — "A portable bundle can ship `backend/.env.production`, and the manifest
that should catch it blesses it instead."
**Branch:** `packaging-bundle` · **PR:** #26 · **Base:** `main` at `2d96fc7`.
**Round:** three. Round two's verdict was REQUEST CHANGES on one blocker and one major.
**Date:** 2026-08-23.

## The failure

`ops/package.sh` and `ops/package.ps1` are twins: the same tree packaged on Linux, macOS or
Windows must produce a byte-identical `MANIFEST.txt`. Round two established that they did —
190 files, 189 manifest lines, identical manifest and `TOTAL` digests. The blocker is that
the guarantee had a silent exception, and the exception was a credential.

Two functions thirty lines apart in `ops/package.sh` both encoded "the paths that must never
be in a bundle", under a comment above the first saying they were **one list**:

```sh
is_local_edit()   .env | */.env | .env.* | */.env.*      # the --verify side
refuse_secrets()  .env | */.env | .env.*                 # the build side  ← no */.env.*
```

`.gitignore` line 28 was `.env` and nothing more, so the compounding half is that
`backend/.env.production` was not ignored **either**: `git check-ignore` exits 1 on it and a
plain `git add -A` sweeps it into the index with no `-f` and no warning. The mitigation the
script's header leaned on — "`git ls-files` cannot see it" — did not apply.

Reproduced on one tree before anything was changed:

| | `ops/package.sh` | `ops/package.ps1` |
|---|---|---|
| exit code | **0** | **1** |
| `backend/.env.production` | staged, in `MANIFEST.txt`, `--verify` exit 0 | refused |
| `--verify` on the result | **`12 files verified …`, exit 0** | — |

The manifest is what makes this worse than a leak. `--verify` checks the bundle against the
manifest, and the manifest records the credential — so the check **confirms** the file
rather than catching it, and every signal the operator has says the bundle is clean. And
because the twins select different files from one tree, the byte-identical guarantee was
conditional on the tree containing no env file. A guarantee with an undocumented exception
is not the guarantee the document claims.

`is_local_edit` covering `*/.env.*` while `refuse_secrets` did not means the verifier was
deliberately blind to exactly the file the packager had failed to refuse.

## What was built

### 1 · One list, and it is a function

`secret_kind` (sh) and `Get-SecretKind` (ps1) are now the whole of that list. Both the build
side and the `--verify` side read it and nothing else; neither decides for itself what a
match is, only what to say about one. It is a function rather than a comment asserting that
two `case` blocks agree because that assertion has now been false twice, and because the two
blocks read identically at a glance — which is how they drifted.

It matches the **last segment**, not a path glob. `.env.*` as a glob also swallows
`.env.d/anything`, because a `case` `*` crosses `/`, while the PowerShell twin compared the
last segment only. Fixing the sh side with the glob form would have closed this divergence
and opened another one.

`.gitignore` gains `.env.*`, which matches at every depth, with `!.env.example` still after
it. Both locks now hold, and both are asserted separately: the packager's refusal does not
stop a credential becoming a tracked file, and once it is tracked every tool downstream of
`git ls-files` has to remember to refuse it.

### 2 · `--verify` sees symlinks — on both twins

`find . -type f` does not match a symlink. `ln -s /etc/hostname leaked-pointer` inside a
built bundle:

| | `.sh` before | `.ps1` before | both after |
|---|---|---|---|
| file symlink | **exit 0, "verified"** | exit 1 `UNLISTED` | exit 1 `UNLISTED` |
| directory symlink | exit 0 | exit 0 | exit 1 `UNLISTED` |

`--verify` is the documented far-end step — what a stranger runs on the Linux target — so
the half that missed is the half that matters.

**Fixing only the file case reversed the disagreement.** `find \( -type f -o -type l \)`
reports a symlink to a directory and `Get-ChildItem -File` does not, so after the sh fix the
`.sh` caught `ln -s /etc etc-link` and the `.ps1` exited 0. Measured, then fixed: the `.ps1`
walks every entry and skips only a real directory. `-Recurse` does not follow a symlinked
directory (measured on this host), so nothing descends out of the bundle or around a cycle.
No `-L` on `find`, for the same reason.

The sweep does not simply refuse all symlinks: a manifested file replaced by a symlink whose
target holds the right bytes has arrived intact, and both twins accept it. What the manifest
promises is content.

### 3 · Path comparison is bytewise

Every *sort* in the `.ps1` was already Ordinal. The *comparisons* were not, and selection is
what decides what ships. Measured in `pwsh` on this host with U+00AD SOFT HYPHEN prefixed:

```
$p.StartsWith("training/")                              -> True    (CurrentCulture)
$p.StartsWith("training/", [StringComparison]::Ordinal) -> False
$p -ceq ".env"        (soft hyphen in front of $p)      -> True     (!)
[string]::Equals($p, ".env", ::Ordinal)                 -> False
bash: case "$p" in ".env")                              -> no match
```

`-ceq` is case-sensitive but **still linguistic**, so the fix is not "use `-ceq`" — round
two's minor named `String.StartsWith` and the same defect was present in every `-ceq` on a
path. `OrdEq` and `OrdStarts` now carry every path decision. `$leaf -eq ".env"` was also
case-INsensitive, so `.ENV` was refused by the `.ps1` and shipped by the `.sh` on a
case-sensitive filesystem; that is closed by the same change.

Demonstrated end to end on a throwaway tree containing a directory named U+00AD +
`training`: **before**, the `.sh` wrote 12 manifest lines and the `.ps1` wrote 11, `cmp` exit
1. **After**, 12 and 12, `cmp` exit 0.

### 4 · An unresolvable reference is visible, and it found a real one

The bare-path sweep filtered on `cand not in known_to_repo → continue`, so a document naming
a path that exists in neither the repository nor the bundle was skipped in silence — the
worst of the three cases, because nothing anywhere will resolve it. 1,004 tokens fall through
that filter and almost all are plainly not paths (`up`, `PASS`, `mypy`, `/api/health`), so
asserting on the raw set would be asserting on noise.

The new check narrows to tokens that **read as a bundle-relative path**: they contain a slash
and begin with a directory the bundle has. Three matched, and one was a live break —
`ops/phone-over-internet.md`'s troubleshooting table said *"Run `ops/make-ingest-config` and
start again"* and no such file exists; the twins are `.sh` and `.ps1`. Fixed. The other two
are `ops/mediamtx.yml` (rendered on the target, deliberately never shipped) and
`backend/.env.production` (an example inside the packagers' own comments), exempted by name
with a reason each. A stale exemption fails too, so an exemption cannot outlive its subject.

### 5 · One divergence found while testing the above, not reported by review

`-Verify dist/bundle/` — with the trailing slash tab-completion types — made the `.ps1` cut
every relative path with `Substring($rootFull.Length + 1)` against a root that had kept its
separator, shifting all of them left one character and reporting **every file UNLISTED**:
exit 1, "do not deploy this copy", over a perfectly intact bundle. Confirmed present in the
committed `.ps1` at `778e37e`, so pre-existing and not introduced here. The `.sh` takes the
same argument without complaint, so it was a third twin disagreement about one directory,
and it lands on the stranger at the far end who re-transfers 169 MB and gets the identical
answer.

### 6 · A test that read the parser now runs it

`test_every_flag_the_script_accepts_is_documented` regexed the option parser out of the
script's source — the anti-pattern this test file's own docstring opens by naming. It now
runs `--help`, proves every advertised flag is one the parser really takes by handing it over
and watching it not be rejected, and hands over a flag that does not exist as a negative
control. Nothing is built, so it costs nothing.

## How it was tested

Eight mutations, each applied to the working tree, the affected tests run, the tree restored
with `git checkout --` and re-diffed. Every kill was checked for a false cause:
`pytest-of-root`, `FileNotFoundError`, `OperationalError`, `Connection refused` across all
eight logs — **zero occurrences**, so no kill is a basetemp collision or a dead database
wearing an assertion's clothes.

| | mutation | verdict | the assertion that fired |
|---|---|---|---|
| M1 | `secret_kind` loses `*/.env.*` (the blocker itself) | KILLED | `sh packaged backend/.env.production` |
| M2 | `.sh --verify` back to `find -type f` | KILLED | `sh verified a bundle with a file symlink in it` |
| M3 | `.ps1` verify sweep regains `-File` | KILLED | `ps1 verified a bundle with a directory symlink in it` |
| M4 | `Test-Excluded` back to culture-sensitive `StartsWith` | KILLED | `the twins disagree about a tree containing an ignorable character` |
| M5 | `.gitignore` drops `.env.*` | KILLED | `.env.production is NOT gitignored … a plain git add -A would track a live credential` |
| M6 | `.ps1` loses the trailing-slash normalisation | KILLED | `ps1 failed on a trailing slash` |
| M7 | the broken doc reference returns | KILLED | `a shipped document points at a bundle-relative path that exists in neither` |
| M8 | `is_local_edit` stops agreeing with the build side | KILLED | `sh called .env damage; the build side refuses to ship it` |

**M6 survived on its first run, and the survivor was a bug in the test.** The test read
`twin_verify(twin, Path(str(copy) + "/"))`, and `str(Path("/a/b/"))` is `"/a/b"` — `Path`
normalises a trailing separator away on construction — so the trailing slash was destroyed
before the script saw it. The test exercised the ordinary case twice and asserted nothing
about the thing it was named for. `twin_verify` now takes `Path | str`. This is the same
failure shape as the rest of this branch's history, one level up: a check that passes for a
reason other than the one it claims.

## Deliberate choices a reviewer may want to argue with

- **Two drifted numbers were deleted rather than corrected.** §3.1's manifest example carried
  a literal byte total that was wrong when written and wrong again at the next measurement,
  sitting next to a digest already written as `<64 hex characters>`. It moves whenever any
  shipped file changes — including whenever the document itself is edited — so a third value
  would drift too. It is a placeholder now. The same reasoning removed the
  "63 … across 15 files" census from a test docstring: 63 written, 64 at review, 65 after two
  comments were added to `ops/package.sh`, and nothing asserted any of them. A remembered
  number that drifts reads as a measurement and is worse than none.
- **The `.env.example` exemption stays top-level-only**, on both twins, unchanged. A nested
  `frontend/.env.example` would be refused. That is the behaviour both twins already had, it
  is a loud failure rather than a silent leak, and widening it during a security fix is the
  wrong direction.
- **The bare-path floor is a tripwire, not a census** — `>= 50`, stated as such. The old
  `> 40` would have passed after the sweep lost a third of its reach.

## Gates

Every one classified by exit code, read directly and never through a pipe.

| gate | exit | result |
|---|---:|---|
| whole backend suite | **0** | **2076 passed, 8 skipped**, 365.38s |
| `tests/test_packaging.py` | **0** | **132 passed**, 268.71s (was 107 at `778e37e`) |
| `ruff check` | **0** | all checks passed |
| `ruff format --check` | **0** | 148 files already formatted |
| `mypy app` | **0** | no issues, 67 source files |
| `bash -n` × `package.sh`, `deploy.sh`, `backup.sh`, `find-camera.sh` | **0** | |
| `shellcheck ops/package.sh` (`LC_ALL=C.UTF-8`) | 1 | **3 × SC2016, all `info`** — backticks inside single-quoted `printf` used as markdown quoting, deliberately unexpanded |
| `shellcheck --severity=warning` × all four | **0** | |
| `pwsh` parse × all 7 `ops/*.ps1` | **0** | 0 parse errors, PowerShell 7.4.6 |
| `pwsh` **real run** of `ops/package.ps1` | **0** | full six-step build, manifest byte-identical to the `.sh` |

2076 = round two's 2051 plus the 25 test ids added here. The 8 skips are the same
environmental ones round two recorded — 1 × no `mediamtx` binary, 2 × site frames absent,
5 × `MINIO_TEST_ENDPOINT` unset — and none is in the packaging file.

**`shellcheck` needs a UTF-8 locale, and that is pre-existing.** With no locale set it exits
**2** with `<stdout>: commitBuffer: invalid argument (invalid character)`: shellcheck cannot
encode the non-ASCII characters in this file's own comments to a C-locale stdout. Checked
against `778e37e` — round two's head does exactly the same, so it is not a regression from
this change. Under `LC_ALL=C.UTF-8` both give exit 1 with the same three informational hits.
Worth a `# shellcheck disable=SC2016` and a locale in CI if CI ever runs it.

### Criterion 7 — byte-identical manifests, re-proved

Built one at a time, each measured and deleted before the next; the two bundles were never
both on disk. Measured at `9307504`:

| | `ops/package.sh` | `ops/package.ps1` |
|---|---|---|
| files in bundle | 190 | 190 |
| manifest data lines | 189 | 189 |
| `sha256 MANIFEST.txt` | `8a0feb0071368bf32485ba62a39acbdbeaae30e9167799e6f7295e49c366ece2` | **identical** |
| `TOTAL` sha256 inside it | `f6ae61292ad46074b2dbca24e1be569060d4cbdcdaa5914036f72d92f9da4bca` | **identical** |
| `sha256 VERSION` | `c1ae5796ab142bef498b42d98fb58334ef057908e182600369706910dd7e9607` | **identical** |
| bundle bytes | 213,050,053 | 213,050,053 |
| `ops/*.sh` modes | all `755` | all `755` |
| `cmp MANIFEST.txt` | **exit 0** | |

The tarball, listed without extracting: 215 members — **190 files, 25 directories, 0
symlinks** — one top-level directory `sackcount-9307504`, no absolute and no `..` members,
and no `.env` of any kind but `.env.example`. Deleted immediately after measuring.

This is the criterion most at risk from a diff that touches the selection lists in **both**
packagers, which is why it was measured after the change rather than assumed from round two.

## Not verified here

- `BLOCKED CAPABILITY: docker save --with-images` — 3–4 GB against ~4.5 GB of headroom
  shared with seven other agents. `BUNDLED_IMAGES` therefore stays source-checked, which is
  two of the six remaining source-only tests.
- `BLOCKED CAPABILITY: Windows filesystem` — `Set-Content`/`Out-File` add a BOM and CRLF
  only on Windows; on Linux they behave, so an executed check would pass on the bug.
- `BLOCKED CAPABILITY: non-C locale` — `locale -a` offers exactly `C`, `C.utf8`, `POSIX`, so
  the collation-order test cannot be executed. Note that the culture-sensitive comparison
  fixed above is a *different* mechanism and was demonstrated, twice, on this host.
- No real camera, no GPU, no `--profile ingest`.
- The tarball's interior digests were not recomputed member by member; round two did that in
  full and nothing in this change touches the `tar` step. The member list, types, modes and
  absence of `.env` were checked.
