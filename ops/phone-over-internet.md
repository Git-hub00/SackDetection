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
                                    rtsp://mediamtx:8554/phone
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

There are two ways to keep strangers out of the ingest port, and **which one you can use
depends on your phone app, not on your preference.**

| | **Address-restricted** (`-Open`) | **Password** |
|---|---|---|
| What stops strangers | Cloud firewall: only your phone's IP may connect | A publish password |
| Works with **Larix Broadcaster** | **Yes** | **No** — see below |
| Works with ffmpeg / OBS | Yes | Yes |
| Cost | Re-check the IP when it changes on mobile data | None |

**If you are using Larix Broadcaster on a phone — which is what this guide recommends —
use the address-restricted mode.** Not as a shortcut. The password mode *cannot* work
with that client, for a reason that is in the server's source code:

> MediaMTX builds the stream path by joining the two segments of your URL —
> `"/" + app + "/" + stream` — and reads the publish credentials from the **query string
> of that same joined URL**. Larix sends the first segment and not the second: proof is
> that a URL of `…/live/phone` made the server log `path 'live' is not configured`, when
> a server that had received both segments would have said `path 'live/phone'`. A
> `?user=…&pass=…` written after the second segment therefore travels with the segment
> that never arrives. The server sees no credentials at all and answers
> `authentication failed` — with the correct password typed correctly.
>
> There is also no fallback: MediaMTX implements the challenge-response handshake that
> Larix's "RTMP authorization" target type performs for **RTSP only, not for RTMP**. So
> that mode fails too, and for a different reason.
>
> This cost a real operator several rounds of re-checking a password that was never the
> problem. The address restriction is the control that actually holds here.

---

## Setup

### 1. On the VM — render the ingest server's config

Edit `.env` — both keys must be present even in `-Open` mode, because compose checks for
them before it mounts anything:

```
MTX_PUBLISH_USER=phone
MTX_PUBLISH_PASS=change-me-long-and-random
```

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

### 2. On the VM — start the ingest service

```powershell
docker compose --profile ingest up -d --force-recreate mediamtx
```

The `--profile ingest` is required every time; without it the service is simply not
started, which is the right default for anyone not in this situation.
`--force-recreate` matters: MediaMTX reads its config **once at startup**, so a container
that is already running keeps the old file.

Check it:
```powershell
docker compose --profile ingest ps mediamtx
docker compose logs mediamtx --tail 5
```

Expect `Up …` and a **fresh** `configuration loaded from /mediamtx.yml` line. The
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

> **Two segments, and the FIRST one is the path.** RTMP addresses are
> `rtmp://host:port/APP/STREAM`, and Larix refuses to save a URL with only one —
> *"Can't find rtmp app and stream"*.
>
> MediaMTX resolves the path from the **app** segment, so `/phone/live` lands on path
> `phone` — the one this config declares. The second segment is a throwaway;
> `/phone/anything` behaves identically. **The first segment is what must be `phone`.**
>
> This was established from a real server, not from the documentation. An earlier
> version of this guide said the LAST segment was the path and gave `/live/phone`;
> MediaMTX answered `closed: path 'live' is not configured`, five times, while the
> credentials and the firewall were both already correct. If the docs and the log
> disagree, believe the log.
>
> **Take the path name from the log rather than from here.** When it connects,
> MediaMTX prints `is publishing to path 'X'`. Whatever `X` is, that is what goes in
> the camera's RTSP URL: `rtsp://mediamtx:8554/X`.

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
| Stream URL | `rtsp://mediamtx:8554/phone` |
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
| `mediamtx` exits immediately | `ops/mediamtx.yml` missing or stale | Run `ops/make-ingest-config` and start again |
| MediaMTX log: `path 'X' is not configured` | The FIRST URL segment is not `phone` | Use `rtmp://<IP>:1935/phone/live` — app segment first |
| MediaMTX log: `no one is publishing to path 'phone'` | Correct and expected before the phone starts | Start broadcasting, then add the camera |
| Camera refuses to save | Nothing is publishing | Start the phone broadcasting first, then add the camera |
| Camera saves then goes OFFLINE | Phone stopped, mobile signal dropped, or the IP changed | Reopen Larix and press record; re-check the firewall source IP |
| Video is far behind | Bitrate too high for the uplink | Drop to 1 Mbps / 720p in Larix |
| Everything green, count 0 | Wrong calibration mode, or no session | See step 6 |

### If you must keep a password

Only worth trying with a client that puts the query string on the **first** URL
segment. ffmpeg does:

```
ffmpeg -re -i input.mp4 -c copy -f flv "rtmp://<IP>:1935/phone?user=USER&pass=PASS"
```

**Untested from a phone.** Larix might be coaxed into it by writing the URL as
`rtmp://<IP>:1935/phone?user=USER&pass=PASS&x=/live`, so that the query lands on the app
segment and `/live` is swallowed by a throwaway parameter. If the log then says
`is publishing to path 'phone'`, it worked. If it says anything else, stop and use
`-Open`; the address restriction is a real control, not a weaker one.

---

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

What is verified by a real operator's server logs: the path comes from the first URL
segment; a single-segment URL is refused by Larix; `authentication failed` survives a
correct password. The claim about *why* it survives comes from MediaMTX 1.9.3's own
source — `createURL` joins `"/" + app + "/" + play` and the credentials are read from
that URL's query string — combined with a logged path of `live` for a URL of
`/live/phone`, which is only possible if the second segment arrived empty.

The first version of this shipped a config using settings that **do not exist in this
version of MediaMTX**, and the tests passed because they searched the file for a string
instead of parsing it. That is why the tests now parse, and why the generator is
exercised for real in `backend/tests/test_compose.py` rather than inspected.

The step that tells you the truth is **`is publishing to path 'phone'` in the log**, and
then **adding the camera** — the form opens the stream before writing the row, so a
camera that saves is a camera that works.
