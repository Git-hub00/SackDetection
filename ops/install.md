# Host preparation & bring-up (TDD §18)

Target: Ubuntu 24.04 LTS, single on-site GPU server (8-core CPU, 32 GB RAM,
NVIDIA GPU ≥ 16 GB, 2 TB NVMe at `/data`).

## 1. Host prep

```bash
# NVIDIA driver + container toolkit
sudo apt install -y nvidia-driver-550 nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker

# Time sync (FR-704): chrony against the LAN/NTP source
sudo apt install -y chrony && sudo systemctl enable --now chrony

# Media volume
sudo mkdir -p /data && sudo chown 10001:10001 /data
```

## 2. Network isolation (NFR-501 — mandatory, no auth exists in MVP)

Dashboard, API, streams, and uploads must be reachable ONLY from the
operator subnet. Example (ufw):

```bash
# Allow SSH FIRST. Enabling ufw without this locks you out of the machine.
sudo ufw allow from <your-admin-ip> to any port 22 proto tcp
sudo ufw default deny incoming
sudo ufw allow from <operator-subnet>/24 to any port 80 proto tcp
sudo ufw enable
```

Port 8080 needs no rule: the api binds it to `127.0.0.1` by default and the dashboard
reaches the API through nginx on port 80. `API_BIND_ADDR` in `.env` overrides that, and
then it needs a rule of its own. The same is true of MinIO's 9000/9001.

**On a cloud VM the host firewall is only half of it** — the provider's security group
is a separate layer and is the one people forget. `ops/DEPLOY.md` §7 has both, with the
concrete rules for the deployed Azure VM, whose NSG currently allows port 80 from the
whole internet.

Verification from a non-operator subnet is a release checklist item (TDD §19.6).

## 3. Bring-up

```bash
cp .env.example .env         # set POSTGRES_PASSWORD etc. — read the note below first
# Pre-create the media root OWNED BY uid 10001 (containers are non-root); a
# root-owned bind mount auto-created by Docker breaks all media writes:
media_root="$(grep ^MEDIA_ROOT .env | cut -d= -f2)"
mkdir -p "${media_root:-data}"
sudo chown 10001:10001 "${media_root:-data}"

# Then deploy. This builds every image, runs the migrations, health-checks the
# result and rolls back if that fails:
sudo ./ops/deploy.sh
```

**`ops/DEPLOY.md` is the deployment runbook** — first run, verification, rollback and
the network restrictions. Use it rather than a bare `docker compose up`, which skips
the migrations (see below).

> **Only add `-f docker-compose.gpu.yml` on a host that really has an NVIDIA GPU and
> the container toolkit.** The overlay reserves an nvidia device, so on a host without
> one every worker fails to start. The currently deployed VM has **no GPU** — no GPU
> size can be allocated on that Azure subscription — so it runs CPU-only, and
> `ops/deploy.sh` refuses `--gpu` unless the nvidia runtime is actually present.

> **The database password is written twice, and not the same way both times.**
> `POSTGRES_PASSWORD` takes it literally. `DATABASE_URL` is a URL, so `: / ? # @ %`
> in the password must be percent-encoded there — `@` becomes `%40`. Leaving a raw
> `@` makes the host read as `<rest-of-password>@postgres`, and every service then
> reports `failed to resolve host`, which looks like a broken network and is not
> one. The stack refuses that URL with an explanation now, but the easiest route is
> **a password of letters and digits only**. `.env.example` has the full table.
>
> Changing `POSTGRES_PASSWORD` after the first `up` does **nothing** to the running
> database — PostgreSQL only reads it when the data volume is created. To change it
> later: `docker compose exec postgres psql -U sackcount -d sackcount -c "ALTER
> USER sackcount WITH PASSWORD 'new';"`, then update both `.env` lines and
> `docker compose up -d --force-recreate`.
>
> `.env` changes need `up -d --force-recreate`, not `restart`; `restart` reuses the
> container's existing environment.

Then open the dashboard → add cameras → calibrate zones (loading-zone polygon
+ vehicle-bed band per camera) → verify the live overlay. The bring-up model
is auto-active with its banner; schedule TDD §14 training to replace it.

## 3a. First-run configuration, in order

The order matters: a camera with no calibration counts nothing, and a bay with no
Primary commits nothing.

1. **Settings → Loading areas → Add area**, one per loading bay.
2. **Settings → Cameras → Add camera.** The RTSP URL is probed *before* the row is
   created; a failure returns the reason verbatim (`401 Unauthorized`, `connection
   refused`) so a wrong password is a 30-second fix.
3. **Mark one camera Primary per area.** Only the Primary commits counts — a second
   Primary would double-count every sack, so assigning one demotes the others in the
   same transaction.
4. **Calibrate every camera**: click the frame to trace the loading-zone polygon, then
   drag the two orange lines to the top and bottom of the vehicle bed. A zone with
   fewer than 3 points or a bed band thinner than 2% of the frame is refused, because
   both make the camera count zero while reporting healthy.

   **Which of the two modes this camera needs depends on where it points, and getting
   it wrong counts nothing under a green dot.** Look at the camera's own picture:

   | What you see | Mode | What to do |
   |---|---|---|
   | The whole vehicle, from the side or at an angle | **Standard (FS-306)** | Loading zone + bed band. Leave the bed outline empty. |
   | The inside of the bed — no vehicle shape, just cargo and the bay floor | **Fixed bed (FS-308)** | Also press *Draw fixed bed* and trace the bed area itself. |

   A bed-mounted camera in standard mode looks perfectly configured and counts zero
   for ever: the system derives its counting region from a detected vehicle, and there
   is no vehicle in that picture to detect. If you are unsure, trace the bed — a bed
   outline on a camera that also sees the vehicle is harmless.

   ⚠️ **A fixed-bed camera cannot START a loading session on its own**, for the same
   reason: a session opens when a sack is seen inside a *detected vehicle*. If every
   camera in a bay is fixed-bed, the Loading areas panel says so, and that bay must be
   driven with **Start loading / End loading** rather than Auto. One camera anywhere in
   the bay with a view of the vehicle removes the limitation for the whole bay.
5. **Set the recording policy per camera.** Set it to **On** for a camera whose loads you
   want to keep and download (FS-902). The worker then records that camera's session video
   to the media volume as an `ANNOTATED` MP4, and the session archive (POST
   `/api/sessions/{id}/archive`) includes it in the downloadable zip. It records the
   annotated view — the boxes and the +1s — because that is the frame the pipeline produces;
   the retention you set here is honoured. **Off is the default** (BRD OQ-14, unattended
   sessions): a camera left Off records nothing and its archives contain the count sheet
   without a video, which the zip's README states plainly.
6. **Check `/api/health`, not a Settings page.**

   > This step used to read *"Check Settings → System. Every service chip
   > (`session-manager`, `camera-supervisor`) must be green ... and the model versions
   > table should show the active model marked not validated"*. **That page does not
   > exist.** The dashboard has five routes and Settings holds loading points, how
   > loads start, what each camera counts, recording retention and cross-checking —
   > no System section, no service chips, no model versions table. Checked by loading
   > every page in a browser against a healthy stack (`docs/LOCAL-SETUP.md` §9).

   The same facts, from the place that really reports them:

   ```bash
   curl -sS http://127.0.0.1/api/health | python3 -m json.tool
   ```

   `workers["session-manager"]` and `workers["camera-supervisor"]` must both be `true`,
   and each camera appears under `cameras[]` with its status. The active model and
   whether it has been validated come from `GET /api/models` — `validated: false` is
   correct until the detection-quality floor is measured on real footage.

   If a worker reads `false`, **nothing is being counted**, and every camera will read
   OFFLINE with "No worker is processing this camera". Check
   `docker compose logs session-manager camera-workers`. Green camera dots on a stack
   with no workers is the most misleading thing this dashboard could show, which is why
   the health payload is the thing to read rather than the dots.

## 3a-ter. Before you put a SECOND camera on one bed (SAC-117, SAC-118)

Two cameras watching one truck have their crossings matched to each other and each sack
counted once, instead of the load taking the higher of the two totals (FS-507). That matching
has an **operational precondition, and it is not optional.**

**The matcher pairs two cameras' events within `pipeline.reconcile_window_s` (0.5 s)**, which
is two frames at `pipeline.min_analysis_fps` (4.0). The further apart a camera's frames are,
the more often one camera's stamp of a sack lands outside the other's window — and an unpaired
crossing is counted separately, so the load reads high.

Measured on this product, 40 sacks both cameras saw, 300 trials per rate:

| both cameras analysing at | loads overcounted | worst |
|---|---:|---:|
| 4.0 fps — `min_analysis_fps` | 0 % | — |
| 3.4 fps — measured on 4 vCPU, two cameras | 0 % | — |
| **1.8 fps** | **19 %** | **+20 %** |
| 1.8 and 4.0 mixed | 30 % | +7 % |

**RETIRED 2026-09-06 (SAC-119).** This section read *"Both cameras must be analysing at or
above `pipeline.min_analysis_fps` (4.0)"* and *"Below that floor … the same sack lands outside
it and gets counted twice"* — contradicted by row 2 of its own table, where 3.4 fps
overcounted **0 %** of 300 trials, and by the pilot, which
[SAC-87](https://sharpmindlabs.atlassian.net/browse/SAC-87) records running two cameras at
**3.35 fps each**. An installer was being told a deployment this page's own measurement
supports is unsupported. What is measured: 4.0 and 3.4 are both clean, 1.8 is not, and
nothing on this page measures anything between 1.8 and 3.4 — so where the behaviour turns is
**NOT VERIFIED**, and a rate under 3.4 has no measurement behind it either way.

`config/config.yaml` documents ~1.8 fps for a CPU-only host, which is the one rate here that
was measured overcounting. **So a CPU-only host is not a supported home for a second counting
camera on the same bed**, and one camera there is the correct configuration until the host has
a GPU or fewer cameras.

Two things to check before enabling the second camera:

1. **Clocks.** `chronyc tracking` on the analysis host — the matcher trusts one system clock
   (FR-704). A *constant* offset larger than the window doubles the count and nothing
   currently detects it (**SAC-118**, open).
2. **Rate.** Watch for the orange `BELOW_FLOOR` banner on either camera after a few minutes of
   real loading. It fires on the rate, not on the pairing, so it is the only warning you get
   and it is upstream of the count.

Neither check applies to a single-camera bed, and nothing about a single-camera count changes.

## 3a-bis. Teaching the model this site's sacks (SAC-22)

The shipped detector learned generated scenes. It will find bag-shaped objects in the
abstract and it has never seen *your* sacks, through *your* encoder, in *your* light.
Closing that gap used to mean labelling thousands of boxes by hand; it now takes about
fifteen minutes of looking per camera.

```bash
# 1. Record 2-10 minutes of ordinary work from one camera, as a file.
python3 training/site_dataset.py propose --video north-out.mp4 --out work/site-north-out

# 2. Open work/site-north-out/review/tracks_*.png. Each ROW is one candidate
#    carrying event, shown at five moments. Write down the row numbers that are
#    really sacks — the rest are usually workers in pale clothing.
cat > work/site-north-out/decisions.json <<'JSON'
{"reviewer": "your name", "verified": false, "accepted": [0, 1, 2, 4, 7]}
JSON

# 3. Build the dataset, mix it with the synthetic set, fine-tune, evaluate.
python3 training/site_dataset.py build --out work/site-north-out
python3 training/site_dataset.py mix --site work/site-north-out/dataset \
    --out work/site-north-out/mixed.yaml
python3 training/finetune.py --data work/site-north-out/mixed.yaml \
    --weights training/artifacts/best.pt --lr0 0.002 --epochs 14 \
    --name sack-detector-north-out --out work/site-north-out/best.pt
python3 training/evaluate.py --weights work/site-north-out/best.pt \
    --data work/site-north-out/mixed.yaml --split test
```

Two things this does **not** do, stated because the difference decides whether a
number can go on a docket:

- The `mix` step is not optional. A site clip labels sacks and nothing else, so
  training on it alone teaches the model that vehicles do not exist — which breaks
  standard-mode counting at every camera that is not this one.
- These labels are **assisted**: a brightness threshold drew the boxes and a person
  accepted or rejected whole events. Good enough to train on. Not good enough to
  certify with, and `training/evaluate.py` enforces that — it will report `BRING_UP`,
  not `PASS`, however good the numbers look. Clearing the banner needs a clip where a
  person counted the sacks and wrote the number down (`verified: true`, and boxes
  checked one by one).

Repeat per camera position. Each site's decisions and dataset manifest belong in
`training/sites/<name>/` so a later reader can see what was accepted and by whom.

## 3b. Model bring-up and replacement (TDD §14)

The shipped detector is trained on synthetic scenes. Replacing it with one trained on
this mill's footage is the only thing that clears the bring-up banner.

```bash
# 1. Train. Resumes from the last checkpoint if a previous run was interrupted,
#    so re-running after a reboot never loses completed epochs.
training/run_bringup.sh 40          # or: DATA=path/to/real/data.yaml training/run_bringup.sh 60

# 2. Evaluate. Returns PASS only for a dataset that is NOT synthetic; a synthetic
#    set returns BRING_UP however good the numbers are.
python3 training/evaluate.py --weights training/artifacts/best.pt --data <data.yaml>

# 3. Export to ONNX and VERIFY the export agrees with the PyTorch model. This step
#    fails the build if they disagree beyond tolerance — a silently changed export
#    produces a detector that runs, returns plausible boxes, and counts wrongly.
python3 training/export.py --weights training/artifacts/best.pt

# 4. Build the TensorRT engine on the deployment GPU (not portable between GPUs).
trtexec --onnx=training/artifacts/best.onnx --saveEngine=/data/models/sack.engine --fp16

# 5. Register it. Use the script, NOT a hand-written INSERT: it copies the verdict
#    from evaluate.py's own report and refuses to take one from the command line.
#    A `PASS` typed by hand for a model that never earned it is the one lie this
#    system cannot detect, because every downstream check trusts that field.
python3 training/register.py \
  --name sack-2026-09-mill-a \
  --engine /data/models/sack.engine \
  --report training/artifacts/eval.json \
  --card training/artifacts/model_card.json \
  --activate
```

The script prints, in plain words, whether the bring-up banner will stay up. It
refuses to register a model with no evaluation report at all, because that would be
indistinguishable from a validated one. Activating also demotes every other row:
two active models make "which model produced this count" unanswerable for every
session recorded while both were set.

Reload the dashboard to confirm. If the banner is still there, `GET /api/models` →
the `validated` column explains why.

## 4. Logs, upgrades, backups

- Logs: JSON to `/data/logs/<service>/`, 14-day rotation.
- Upgrade: `sudo ./ops/deploy.sh`. It pulls, rebuilds every image, migrates,
  health-checks and rolls back on failure (`ops/DEPLOY.md` §3).

  **Migrations do NOT run on api start.** An earlier version of this line said they
  did; they do not, and `session-manager` crash-looped on
  `column sessions.human_count does not exist` after a deploy that looked fine because
  of it. If you upgrade by hand, the migration is a step of its own:

  ```bash
  git pull
  docker compose build                 # every image: `build api` builds ONE of five
  docker compose run --rm --no-deps -T api alembic upgrade head
  docker compose up -d
  ```
- Backups: nightly `ops/backup.sh` via cron — `pg_dump` + config → 
  `/data/backups/`, 7-day rotation.

```cron
30 1 * * * /srv/sackdetection/ops/backup.sh >> /data/logs/backup.log 2>&1
```

**A backup nobody has restored is not a backup.** Rehearse it once before go-live:

```bash
ops/backup.sh
createdb sackcount_restore_test
gunzip -c /data/backups/$(ls -t /data/backups | head -1) | psql sackcount_restore_test
psql sackcount_restore_test -c "SELECT count(*) FROM count_events"   # non-zero
dropdb sackcount_restore_test
```

## 5. Troubleshooting

| Symptom | Most likely cause | Check |
|---|---|---|
| Counts stay at 0 with every camera green | A camera with no calibration, or a loading-zone polygon that excludes the bed | Settings → Cameras: each should read "calibrated". An uncalibrated camera monitors the whole frame; a *wrongly* calibrated one monitors nothing. |
| Counts stay at 0 on a camera that looks *into* the bed | It is in standard mode, so the system is waiting for a vehicle it will never see | Recalibrate with *Draw fixed bed* (step 4). This is the single most common cause of a healthy camera counting nothing. |
| A bay never opens a session, though sacks are clearly moving | Every camera in the bay is fixed-bed, so nothing can trigger auto-start | Settings → Loading areas shows the warning. Use Start loading / End loading, or add a camera with a view of the vehicle. |
| An uploaded video's count disagrees with the live count for the same load | The upload was submitted without naming its camera, so it was analysed against the whole frame instead of that camera's zone | Re-upload and pick the camera in the "Footage from" selector. |
| Live screen says no truck is loading while one is | The area has no Primary camera, so nothing commits | Settings → Cameras → "make primary" |
| The bring-up banner will not go away | The active model's metrics do not record a `PASS` on a non-synthetic dataset | `GET /api/models` → the `validated` column |
| A session shows "Unverified / Missing Video" | The worker was down for that window and no NVR is configured | Expected behaviour, not a fault. The count for that session is genuinely incomplete. |
| Uploads return 429 | The concurrency (3) or hourly (10) bound | Wait, or raise `uploads.max_concurrent` in `config/config.yaml` |
| An upload sits at PREEMPTED | Live cameras are busy; uploads yield to them (NFR-105) | Expected. It resumes when the bay is idle. |
| Storage at 95%: recording and uploads refused | FS-905 guard | Counting continues by design. Free space or shorten retention. |
| A camera shows POOR_VIEW after being cleaned | The lens was moved; the view no longer matches the calibration reference | Recalibrate — the Settings screen shows a "recalibration recommended" notice |
