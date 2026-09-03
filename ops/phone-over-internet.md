# Phone camera → a Docker host you reach over Remote Desktop

For the case where **the phone is plugged into your laptop but the system runs on a
remote VM**. The USB guide (`ops/usb-camera.md`) does not work here, and the reason is
worth understanding before you start.

---

## Why the cable does not reach

```
[Your laptop] ──USB cable──▶ [Phone]        the cable is HERE
      │
      │  Remote Desktop  (screen, keyboard, mouse — that is all)
      ▼
[Windows 11 VM, public IP]  ──▶ Docker + the counting system run HERE
```

Remote Desktop shows you the VM's screen. It does not move a USB port. `adb` running on
the VM looks at the VM's own USB bus, finds nothing, and is right — your phone is on a
different computer, possibly a different continent.

**And you cannot simply point the VM at the phone.** IP Webcam is a *server*: something
has to dial it. Your phone sits behind carrier NAT with no address anyone can reach, so
the VM has nothing to dial.

## So invert the direction

The VM has a public IP. The phone can reach *it*. So the phone **pushes** video to the
VM, and the counting system reads it back from inside Docker.

```
[Phone] ──RTMP push over the internet──▶ [VM :1935  mediamtx]
                                              │  (compose network, not public)
                                              ▼
                                    rtsp://mediamtx:8554/phone/live
                                              │
                                              ▼
                                     camera worker → boxes + count
```

`mediamtx` is one small container that accepts the push and republishes it as RTSP.
Nothing in the counting pipeline changes — it still reads an ordinary RTSP camera.

---

## ⚠️ Read this before you open the port

Your stack is on a **public IP** and this system **has no login** (BRD C6, risk R-06).
The threat model assumed an isolated LAN, and a public VM is not that. Opening an
ingest port does not create that problem, but it is a good moment to face it:

- **Anyone who can reach port 8080 can see your footage and post corrections.** Not just
  the ingest port — the dashboard and API too.
- Put the VM's firewall / cloud security group in front of everything, and give **each**
  port the narrowest source you can (step 3).

If this ever holds real production counts, that has to be solved properly rather than
worked around here.

---

## Which of the two modes you want

There are two ways to keep strangers out of the ingest port.

| | **Address-restricted** (`-Open`) | **Password** |
|---|---|---|
| What stops strangers | Cloud firewall: only your phone's IP may connect | A publish password |
| Verified to reach the server from Larix | **Yes** | Not yet |
| Works with ffmpeg / OBS | Yes | Yes |
| Cost | Re-check the IP when it changes on mobile data | None |

**Start with `-Open`.** It is the mode a real phone has been observed getting through, and
it takes the credential question out of the way while you get the path, the firewall and
the camera row working. Once video is flowing you can try the password mode if you want
it; the note at the end of this guide says what to expect.

> **Why the password mode is "not yet" rather than "no".** An earlier version of this
> guide claimed a phone could never send RTMP credentials at all. That claim rested on
> reading a partial log — `path 'live' is not configured` — as proof that the second URL
> segment never reached the server. It does reach the server: with authentication removed,
> the same setup logged `path 'phone/live' is not configured`, naming **both** segments.
>
> The likelier explanation for the `authentication failed` that was seen is much duller:
> the publish permission in the config was scoped to path `phone` while the stream
> actually arrives on `phone/live`, and MediaMTX reports a permission that does not cover
> the requested path as an authentication failure. That mismatch is fixed now. Whether
> Larix then carries `?user=…&pass=…` through to the server is untested, which is why the
> table says what it says.
>
> One thing about the password mode *is* settled: do not use Larix's **"RTMP
> authorization"** target type. That performs a challenge-response handshake MediaMTX
> implements for RTSP only, never for RTMP.

---

## Setup

### 1. On the VM — render the ingest server's config

Edit `.env` — both keys must be present even in `-Open` mode, because compose checks for
them before it mounts anything:

```
MTX_PUBLISH_USER=phone
MTX_PUBLISH_PASS=<paste 24+ random characters; letters, digits, - and _ only>
```

That second line is a fill-in, not a value to copy. The generator refuses **every**
placeholder `.env.example` ships as well as the older `change-me-long-and-random` this
guide used to print here, and it refuses `: # & = ?` and spaces outright rather than
escaping them — the credential travels as `?user=&pass=` on an RTMP URL and MediaMTX has
no other way to receive one. See the security note in
[`docs/release-notes.md`](../docs/release-notes.md) for why that guard was rewritten.

Then render the config. **Larix users, use this:**

```powershell
.\ops\make-ingest-config.ps1 -Open
```

macOS/Linux: `./ops/make-ingest-config.sh --open`

It prints a warning and the address-restriction step, because in this mode the firewall
*is* the security. The values in `.env` are ignored; nothing else in the file changes.

For ffmpeg, OBS or any client that puts the query string on the **first** URL segment,
drop the flag and use a password instead:

```powershell
.\ops\make-ingest-config.ps1
```

That mode refuses a missing, example, short or malformed password. Either way the output
is `ops/mediamtx.yml` — **gitignored**, because in password mode it holds the secret.

> **Why a generator and not just environment variables.** MediaMTX does not expand
> `${VAR}` inside its YAML. An earlier version of this guide told you to set the
> password by environment variable; that would have made the literal text
> `${MTX_PUBLISH_PASS}` the password. It also used `publishUser`/`publishPass`, which
> were removed from MediaMTX in 1.x. Substituting the value here is the version that
> can be checked before it reaches a public port.

Re-run the generator whenever you change modes or the password.

### 1b. More than one camera on the same ingest server

Everything above describes one path, `phone/live`, because for a long time that was the
only path there was. It is now a **list**. `MTX_INGEST_PATHS` in `.env` is comma-separated
and every entry is `app/stream` — both segments, because MediaMTX builds the path from the
whole RTMP URL:

```
MTX_INGEST_PATHS=phone/live,cam2/live
MTX_PUBLISH_USER=phone                 # entry 1
MTX_PUBLISH_PASS=<24+ random characters>
MTX_PUBLISH_USER_2=yardcam             # entry 2
MTX_PUBLISH_PASS_2=<24+ different random characters>
```

Leave `MTX_INGEST_PATHS` out entirely and nothing changes: the generator declares
`phone/live` alone with the two unsuffixed keys, byte for byte the file it has always
written. That matters because a camera is publishing to `phone/live` right now.

**One path per camera, and the generator refuses a repeated one.** Two publishers on one
path is a wrong count that nothing reports: MediaMTX accepts the second stream, the camera
worker reads whichever frames arrive, and both cameras go on looking healthy. It refuses a
shared publish user for the same reason — one credential covering two paths means a stolen
one is not contained to the camera it was taken from.

Two things about this are load-bearing, and neither is enforced for you.

> **The list is POSITIONAL.** Entry 1 takes `MTX_PUBLISH_USER` / `MTX_PUBLISH_PASS` —
> `docker-compose.yml` requires those two by name — and entry *N* takes
> `MTX_PUBLISH_USER_N` / `MTX_PUBLISH_PASS_N`. **Reordering the list moves the credentials
> with it.** Swap two entries and both cameras still authenticate and both still publish,
> each filling the other's stream. Nothing in the stack can tell that apart from working,
> which is why the generator **prints which credential went to which path on every run**:
> it cannot check what you meant, so it shows you what you got. Read that block. It is the
> only place the pairing is visible before a camera is pointed at the wrong path.

> **Applying a path change drops whatever is publishing.** The change takes effect through
> `docker compose --profile ingest up -d --force-recreate mediamtx`, which **recreates the
> container**: any publisher streaming at that moment is disconnected and has to reconnect,
> and a camera tile goes Offline until it does. Nothing else in the stack restarts. Schedule
> it, rather than discovering it mid-load.

### 2. On the VM — check the preconditions, then start the ingest service

**Before you start the profile — one prerequisite.** The preflight below parses
`ops/mediamtx.yml` with a real YAML parser, so it needs **python3 with PyYAML**. A check
that cannot run must not report success, so a host without it is **refused (exit 3)**
rather than waved through — which makes PyYAML a hard prerequisite for deploying the
ingest profile, not a convenience:

```bash
python3 -c 'import yaml'          # silence = you have it
sudo apt install python3-yaml     # Debian/Ubuntu;  or:  pip install PyYAML
```

**macOS/Linux — then run this first:**

```bash
./ops/preflight-ingest.sh      # exit 0 = safe to start; exit 3 = it says what to run
```

`ops/deploy.sh` runs it for you whenever a deploy includes the ingest profile. Run it by
hand when you are starting `mediamtx` yourself, which is what the rest of this section
does. It checks the three things nothing else can:

1. `ops/mediamtx.yml` **exists and is a regular, non-empty file**.
2. **Publishing to every path it declares requires a password.** Not "the file mentions
   authentication" — for each declared path it looks for a `publish` grant and checks that
   the grant needs a credential. A config that declares `phone/live` and carries no
   `authInternalUsers` block reads as complete and, measured against mediamtx 1.9.3,
   accepts video from anyone: with that key absent MediaMTX uses a built-in `user: any`
   default rather than failing closed.
3. The ingest credentials in `.env` are not still `.env.example` placeholders.

Those are independent failures — any one alone loses the port — and none is visible to
`docker compose config`, which reads the file and never looks at the host.

**If you deliberately rendered an open config** with `./ops/make-ingest-config.sh --open`,
the preflight refuses it, because nothing in the file distinguishes an `--open` render from
a config that has lost its credentials. Say which it is:

```bash
INGEST_ALLOW_ANONYMOUS=1 ./ops/preflight-ingest.sh    # or: --allow-anonymous
```

That variable also reaches the check through `ops/deploy.sh`. It acknowledges anonymous
publishing only — it is not a `--force`, and a missing or unreadable config is still
refused with it set. With anonymous publishing on, **the firewall is the only control on
port 1935**: restrict the ingest rule to the publisher's address, and re-check it whenever
that address changes (§1).

> **What the preflight does not tell you.** It reads the config **file**. MediaMTX also
> takes configuration from its environment and the environment wins, and **one variable is
> enough** — measured against `mediamtx:1.9.3`, with the verdict read from the server log
> because `ffmpeg` exits 0 even on a publish the server refused:
>
> | environment | anonymous publish |
> |---|---|
> | *(none)* | `closed: authentication failed` |
> | `MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION=publish` | **`is publishing to path 'phone/live'`** |
> | `MTX_AUTHINTERNALUSERS_0_USER=any` | `closed: authentication failed` |
>
> So the **permission** variable is the whole recipe and the user variable is decoration.
> This paragraph previously said it took **two** variables together; that understated the
> exposure, which is the worse direction to be wrong in. The mechanism is that the
> environment form *appends* a list entry rather than replacing the list — the file's own
> credential keeps working alongside it — and an entry appended by the permission variable
> alone has an **empty user and an empty password**, which authorises everyone: on that
> container an anonymous publish and a publish with deliberately wrong credentials are both
> accepted.
>
> No compose file in this repository passes an `MTX_AUTH*` variable, and tests assert that
> for every compose filename `docker compose` loads (**both** `.yml` and `.yaml`), for what
> `docker compose` resolves for each documented `-f` invocation with the GPU overlay
> included, **and** for what a bare `docker compose --profile ingest config` resolves —
> which is this section's own recipe, and the only one that reads
> `docker-compose.override.y{a,}ml`. A clean preflight is still a statement about the file
> on disk at that moment, not a certificate for the running server.

**Windows:** there is no full PowerShell twin of that script, but the part that decides
whether the port is safe now runs on its own:

```powershell
.\ops\check-ingest.ps1 -ConfigOnly      # exit 0 = safe, exit 3 = refused
.\ops\check-ingest.ps1 -ConfigOnly -AllowAnonymous   # acknowledge an -Open render
```

Same exit codes as `preflight-ingest.sh`, and the same verdicts: missing, a directory,
empty, **no `authInternalUsers` block at all**, a publish grant with no user name, a
publish grant whose password is empty, anonymous publishing, and a declared path with no
authenticated publisher. It refuses anything it cannot classify.

Until round 4 of SAC-93 it did none of that: it read the **first** `- user:` line in the
file and printed `[ OK ] publishing requires a password` for a config measured as
*accepting* an anonymous publish, and printed **nothing at all** when the
`authInternalUsers` block was missing — which is the breach itself. On Windows that was
the only check an operator had.

It is still weaker than `preflight-ingest.sh`, and the reason is stated rather than
implied: PowerShell has no YAML parser in the box, so it is a line walk rather than a real
parse. It refuses what it cannot read, so a **failure** from it is a failure; a **pass**
from it is weaker than a pass from the shell script. What actually stops a bad start on
Windows is still `docker-compose.yml` itself: see the box below.

> **What happens if you skip this.** Nothing dangerous, now. `docker-compose.yml` passes
> the config path to MediaMTX as an argument and mounts `./ops` as a directory, so
> MediaMTX opens the file itself and **exits 1** when it cannot:
> `open /ops/mediamtx.yml: no such file or directory`, or
> `read /ops/mediamtx.yml: is a directory`. The container crash-loops under
> `restart: unless-stopped` and nothing ever listens.
>
> It was dangerous before SAC-93. The mount used to name the single file
> (`./ops/mediamtx.yml:/mediamtx.yml:ro`), and Docker **fabricates a missing bind-mount
> source as an empty directory** — so a tree where the generator had never run got a
> directory created at that path, and depending on the Docker version MediaMTX either
> crash-looped or came up on its **built-in defaults**. Those defaults are `user: any`
> with a `publish` permission and an empty IP list: anyone on the internet who found
> port 1935 could publish video into the counter. `${MTX_PUBLISH_PASS:?...}` did not
> catch it, because `:?` fires only on unset or empty and every placeholder
> `.env.example` ships is a non-empty string.
>
> **If your tree has a directory at `ops/mediamtx.yml`**, that is the leftover. It is
> empty and nothing reads it. `rmdir ops/mediamtx.yml` (PowerShell:
> `Remove-Item -Recurse ops\mediamtx.yml`) and run the generator — it cannot overwrite a
> directory and fails with a bare `Is a directory` until you do.

Then start it:

```powershell
docker compose --profile ingest up -d --force-recreate mediamtx
```

The `--profile ingest` is required every time; without it the service is simply not
started, which is the right default for anyone not in this situation.
`--force-recreate` matters: MediaMTX reads its config **once at startup**, so a container
that is already running keeps the old file.

**It also drops whatever is publishing at that moment.** Recreating the container breaks
every live RTMP connection into it, and each publisher has to reconnect — the phone stops
until you restart the broadcast, and a camera relay reconnects on its own retry loop. The
camera tile reads Offline in between, which is the system reporting the truth. This is the
cost of every path or credential change, so it is worth doing once deliberately rather than
twice by accident.

Check it:
```powershell
docker compose --profile ingest ps mediamtx
docker compose logs mediamtx --tail 5
```

Expect `Up …` and a **fresh** `configuration loaded from /ops/mediamtx.yml` line. The
timestamp on that line is the only proof the file you just rendered is in effect.

To see what the server is actually using, read the file **on the host**:

```powershell
Select-String -Path ops\mediamtx.yml -Pattern "user:|pass:"
```

In `-Open` mode the first entry reads `user: any` with an empty `pass:`. That is correct
and is what makes the phone work.

Not `docker compose exec mediamtx cat …` — the image is minimal and has no `cat`, so
that returns nothing at all and reads like an empty config rather than a missing
command. The file is bind-mounted, so the copy on disk *is* the copy the container
reads.

### 3. On the VM — open the port, to your phone only

Two firewalls, both needed: **Windows Firewall** on the VM *and* your cloud provider's
security group. A cloud VM blocks everything inbound by default, and this is the step
people forget — the phone just says "connection failed" with no other clue.

Windows Firewall, in an **Administrator** PowerShell:

```powershell
New-NetFirewallRule -DisplayName "RTMP ingest 1935" -Direction Inbound `
  -Protocol TCP -LocalPort 1935 -Action Allow
```

Cloud security group (Azure: **Networking → Network security group → Inbound rules**):

| Port | Source | Why |
|---|---|---|
| 1935 | **your phone's public IP** | In `-Open` mode this is the only thing stopping strangers publishing into your counter |
| 80, 8080 | your own IP | Dashboard and API. There is no login on either |

Find the phone's public address by opening **ifconfig.me** in the phone's browser, on
the same connection it will stream over. **On mobile data it changes**; when publishing
suddenly stops working, re-check it here first. Wi-Fi with a fixed office address is
easier to live with.

### 4. On the phone — install a *push* app

**Larix Broadcaster** (Play Store, free). IP Webcam will not do: it serves, it does not
push, and serving is the direction that cannot work here.

**Settings → Connections → New connection:**

| Field | Value |
|---|---|
| Name | anything, e.g. `Mill VM` |
| URL | `rtmp://<VM-public-IP>:1935/phone/live` |
| Mode | Publish (Video+Audio is fine) |
| Target type | **Default (no authorization)** |
| Login | leave empty |
| Password | leave empty |

> **"Default (no authorization)" — the dropdown has no plain "RTMP" entry.** The five
> options are `Default (no authorization)`, `RTMP authorization`, `Akamai/Dacast`,
> `Limelight Networks` and `Telegram`. Earlier versions of this guide named "RTMP
> authorization" and then "RTMP"; the first performs a handshake MediaMTX does not
> implement over RTMP, and the second does not exist. `Default (no authorization)` is
> the one that publishes a plain RTMP stream — and, unlike "RTMP authorization", it
> will save with the credential fields blank.
>
> **No `?user=…&pass=…` on the URL.** In `-Open` mode there is nothing to authenticate
> with, and as explained above the server would not receive it anyway.

> **Two segments, and the path is BOTH of them joined.** RTMP addresses are
> `rtmp://host:port/APP/STREAM`, and Larix refuses a URL with only one —
> *"Can't find rtmp app and stream"*.
>
> MediaMTX joins them: `rtmp://…/phone/live` arrives as the stream path
> **`phone/live`**, which is what this config declares. The second segment is not a
> throwaway — change it and you are publishing somewhere else.
>
> This took three attempts, all corrected from a real server rather than from the
> documentation:
>
> | The guide said | The server answered |
> |---|---|
> | `/phone` | Larix: *"Can't find rtmp app and stream"* |
> | `/live/phone` | `closed: path 'live' is not configured` |
> | `/phone/live`, with `phone` declared | `closed: path 'phone/live' is not configured` |
>
> The second answer was read as "the FIRST segment is the path". It is not, and the
> mistake survived because the next attempt produced a *different* error — an
> authentication one — which felt like progress. It was the same fault, hidden by the
> fact that MediaMTX checks credentials before it looks the path up.
>
> **Take the path from the log, not from here.** On success MediaMTX prints
> `is publishing to path 'X'`. Whatever `X` is, that exact string is what goes in the
> camera's RTSP URL: `rtsp://mediamtx:8554/X`.

Settings → Video: **1280x720**, **15 fps**, bitrate **2 Mbps**. Higher costs mobile data
and adds delay for no counting benefit — the pipeline samples 12 fps anyway.

Press the big record button. It should say *Connected*, and on the VM:

```powershell
docker compose logs mediamtx --tail 5
```

must show `is publishing to path 'phone'`. **Do not go to step 5 until you have seen
that line** — it is the one message that proves the phone, both firewalls, the port and
the config are all right.

### 5. On the VM dashboard — add the camera, once ever

`http://localhost` → **Settings → Cameras → Add camera**

| Field | Value |
|---|---|
| Name | `Phone` |
| Loading area | pick one (create it under **Loading areas** first) |
| Stream URL | `rtsp://mediamtx:8554/phone/live` |
| Primary | ticked |

> **`mediamtx`, not the public IP.** That is the service's name on Docker's internal
> network — the containers talk to each other by name. Using the public IP would send
> the video out to the internet and back for no reason, and port 8554 is not published
> anyway.

The form **tests the stream before saving**. Keep the phone broadcasting: if nothing is
publishing, there is nothing to open and the camera will be refused.

### 6. Calibrate and watch

**Settings → Cameras → Phone → Calibrate.**

| Where the phone points | Draw |
|---|---|
| From the side, whole truck visible | **Draw loading zone** |
| Down into the truck bed | **Draw fixed bed** |

Then **Live** — the video with tracking boxes drawn on it. With a fixed bed, press
**Start session**: there is no whole truck in view for the system to recognise, so it
cannot start one by itself.

---

## Every time after

Only step 4: open Larix and press record. The camera row, calibration and area all
persist. While the phone is not broadcasting the camera reads **OFFLINE** with *"No
worker is processing this camera"* — correct, and deliberate.

On mobile data, also re-check the phone's IP against the firewall rule from step 3.

---

## One command that checks all of it

```powershell
.\ops\check-ingest.ps1
```

Runs every check below in the order that eliminates the most, prints the exact Larix URL
and camera URL **read from the config rather than from this document**, then waits 30
seconds while you press record and tells you what the server saw.

It stops before the phone step if the VM is not ready — being asked to press record while
mediamtx is down produces a "nothing arrived" verdict that blames your network.

Its verdict is the fastest thing to paste to anyone helping you.

---

## When it does not work

| Symptom | Cause | Fix |
|---|---|---|
| Larix: *connection failed* / *unknown connection failure* | Port 1935 closed, or the rule does not list the phone's current IP | Open it in **both** Windows Firewall and the cloud security group; re-check **ifconfig.me** on the phone |
| MediaMTX log: `authentication failed` | The config still has a publish password. Larix cannot send one — the credentials ride on a URL segment MediaMTX never receives | Re-render with `-Open` and `--force-recreate`, then restrict port 1935 to the phone's IP |
| Larix will not save with the credential fields empty | Target type is "RTMP authorization" | Change it to **Default (no authorization)** first, then clear them |
| You cannot find a "RTMP" target type | There isn't one | **Default (no authorization)** is the plain-RTMP option |
| `authentication failed` persists after re-rendering | The container was reused and kept the old config | `docker compose --profile ingest up -d --force-recreate mediamtx`, then check the timestamp on `configuration loaded` |
| `Select-String` on the config prints nothing | You ran it inside the container | Read the host file; the image has no `cat` |
| `docker compose` errors before starting anything | `MTX_PUBLISH_*` unset in `.env` | Set them, then run the generator. Required in `-Open` mode too, though the values are ignored |
| MediaMTX log: `open /ops/mediamtx.yml: no such file or directory` | The generator has not run. This is the container refusing to start rather than starting with no publish auth (SAC-93) | `./ops/make-ingest-config.sh` (Windows: `.\ops\make-ingest-config.ps1`), then `up -d --force-recreate mediamtx` |
| MediaMTX log: `read /ops/mediamtx.yml: is a directory` | The leftover directory an older `docker-compose.yml` had Docker create. Empty, and nothing reads it | `rmdir ops/mediamtx.yml` (PowerShell: `Remove-Item -Recurse ops\mediamtx.yml`), then run the generator. It cannot overwrite a directory and fails with a bare `Is a directory` until you do |
| `mediamtx` exits immediately, log says something else | `ops/mediamtx.yml` stale or malformed | Run `./ops/preflight-ingest.sh` for a named cause, then `./ops/make-ingest-config.sh` (Windows: `.\ops\make-ingest-config.ps1`) and start again |
| MediaMTX log: `path 'phone/live' is not configured` | Old config declaring `phone` only | `git pull`, re-run the generator, `up -d --force-recreate mediamtx` |
| MediaMTX log: `path 'X' is not configured` for some other X | The URL path and the declared path differ | Both segments joined must equal one of the paths in `MTX_INGEST_PATHS` — the generator prints the list it declared |
| `authentication failed` on a **second** camera with the right password typed in | `MTX_INGEST_PATHS` is positional and the entries were reordered, so `_2`'s credentials now belong to a different path | Compare the pairing the generator printed against the camera you are pointing where. Nothing validates it — the print is the check |
| MediaMTX log: `no one is publishing to path 'phone'` | Correct and expected before the phone starts | Start broadcasting, then add the camera |
| Camera refuses to save | Nothing is publishing | Start the phone broadcasting first, then add the camera |
| Camera saves then goes OFFLINE | Phone stopped, mobile signal dropped, or the IP changed | Reopen Larix and press record; re-check the firewall source IP |
| Video is far behind | Bitrate too high for the uplink | Drop to 1 Mbps / 720p in Larix |
| Everything green, count 0 | Wrong calibration mode, or no session | See step 6 |

### If you want the password mode

Now that the declared path is `phone/live`, the publish permission covers the path the
stream actually arrives on, so this is worth a try — it was not before.

```powershell
.\ops\make-ingest-config.ps1            # no -Open
docker compose --profile ingest up -d --force-recreate mediamtx
```

In Larix, keep Target type on **Default (no authorization)** and append the credentials
to the URL:

```
rtmp://<VM-public-IP>:1935/phone/live?user=USER&pass=PASS
```

Then read the log. `is publishing to path 'phone/live'` means it worked and you can
narrow nothing else. `authentication failed` means Larix is not forwarding the query
string, in which case go back to `-Open` — the address restriction is a real control, not
a weaker one, and there is no third option to hunt for.

ffmpeg puts the query on the app segment and is known to work:

```
ffmpeg -re -i input.mp4 -c copy -f flv "rtmp://<IP>:1935/phone/live?user=USER&pass=PASS"
```

## The simpler alternative

If the VM is not actually required, run the stack **on the laptop the phone is plugged
into** and follow `ops/usb-camera.md` instead. No public port, no ingest server, no
firewall rule to maintain, and none of the exposure described above. Worth ten seconds'
thought before setting all this up.

---

## What has not been tested

No VM, no phone, no Docker daemon and no public IP exist in the environment this was
built in, so **nobody has run this end to end from here**.

What is verified by tests: the compose file parses with the profile, refuses to start
without the credentials and publishes only 1935; both generator modes render valid YAML
against MediaMTX 1.9.x's actual auth schema, leave no placeholder behind, keep the
publish permission scoped to the one declared path, turn every other listener off, and
in `-Open` mode leave no copy of the password in the file; and the camera URL is the same
RTSP form the worker already accepts and probes.

What is verified by a real operator's server logs, in the order it was learned:

- Larix refuses a single-segment URL.
- With `/live/phone` the server logged `path 'live' is not configured`.
- With `/phone/live` and `phone` declared, and authentication removed so nothing masked
  it, the server logged **`path 'phone/live' is not configured`** — so the stream path is
  both segments joined, exactly as `createURL` in MediaMTX 1.9.3 says
  (`url.ParseRequestURI("/" + app + "/" + play)`). The config now declares `phone/live`.
- The phone's packets reach the VM, and anonymous publishing passes authentication.

Not verified: whether Larix forwards `?user=…&pass=…` to the server. The
`authentication failed` that was seen is most plausibly the publish permission having
been scoped to `phone` while the stream arrived on `phone/live` — MediaMTX reports a
permission that does not cover the requested path as an authentication failure, and it
checks credentials *before* it looks the path up, which is why the real fault stayed
hidden behind an auth error for two rounds. That mismatch is fixed; the credential
question is untested and `-Open` does not depend on the answer.

The first version of this shipped a config using settings that **do not exist in this
version of MediaMTX**, and the tests passed because they searched the file for a string
instead of parsing it. That is why the tests now parse, why the generator is exercised
for real in `backend/tests/test_compose.py`, and why the path assertion there compares
the WHOLE URL path against the declared one rather than picking a segment — the two
wrong versions of this guide would both have passed a per-segment check.

The step that tells you the truth is **`is publishing to path 'phone/live'` in the log**,
and then **adding the camera** — the form opens the stream before writing the row, so a
camera that saves is a camera that works.
