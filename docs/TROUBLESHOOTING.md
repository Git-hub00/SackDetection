# When it is not doing what you expect

**Who this is for.** Somebody at a mill, standing in front of the dashboard, with a
number that looks wrong or a camera that will not come up. It is organised by **what you
can see**, not by which part of the system is at fault, because from where you are
standing there is no way to know which part is at fault. That is the whole point of the
document.

**How to use it.** Read §1 first — *what working actually looks like*. Most of the time
what somebody calls a fault is a working system saying something honest, and you cannot
recognise a broken screen if you have never looked closely at a healthy one. Then find
your symptom in §2 and follow it.

**What this covers.** Any number of cameras, of any mix of makes, some on the same
network as the counting server and some pushed to it through a relay, some counting
sacks and some only watching. Nothing here assumes one camera.

**Where this fits with the other documents:**

| Document | What it is for |
|---|---|
| [`ops/first-camera.md`](../ops/first-camera.md) | **connecting** cameras: finding them, the RTSP address, the relay, tracing the truck bed, running several |
| [`ops/camera-brands.md`](../ops/camera-brands.md) | the RTSP address by make of camera, and ONVIF |
| [`docs/LOCAL-SETUP.md`](LOCAL-SETUP.md) | getting the software running on a machine, per platform |
| [`docs/failure-messages.md`](failure-messages.md) | the engineers' audit of all 68 failure paths, graded. Not written for an operator |
| **this document** | you are looking at a screen and something is wrong |

This document does not repeat those. It links.

> **2026-08-31 — sentences the owner had taken off the screens.** On this date the owner
> asked for the explanatory sentences to be removed from the cameras grid, the camera's own
> page, the load detail and the correct-count box, and for the `Check this camera now`
> button to go with them. This guide has been corrected where it quoted words that are no
> longer printed. **Two things changed for you:**
>
> * a camera tile now carries only its name, its loading point and a `Live`/`Offline` tag —
>   the server's per-camera diagnosis sentences reach no screen at all at present, so §3's
>   "find your sentence" route has to be replaced by the health endpoint in §4.4, whose
>   `banners` field carries the same server wording verbatim;
> * the probe is still there, as `POST /api/cameras/<id>/test` (§4.4) — only the button that
>   called it is gone.
>
> Everywhere below that sends you to a sentence on a tile or to that button, use those two
> instead. The removals were a deliberate product decision, not a fault.

---

## Contents

1. [What working looks like](#1-what-working-looks-like)
2. [Find your symptom](#2-find-your-symptom)
3. [The observations](#3-the-observations)
4. [Commands, in all three forms](#4-commands-in-all-three-forms)
5. [What the system will not tell you](#5-what-the-system-will-not-tell-you)
6. [If none of this worked: exactly what to collect](#6-if-none-of-this-worked-exactly-what-to-collect)
7. [What is verified, by whom, and what is not](#7-what-is-verified-by-whom-and-what-is-not)

---

## 1. What working looks like

Screen by screen. If what you see matches, you do not have a problem — whatever else is
bothering you is somewhere below.

### 1.1 Three facts that explain most of §3

Read these three before the screens. Nearly every entry in §3 turns on one of them.

**a. Where the counting server runs decides what it can reach.** A private address —
`10.x`, `172.16–31.x`, `192.168.x` — means *"on the network of whoever is asking"*. A
server in a data centre asking for `192.168.1.50` is asking about its own data-centre
network, and there is nothing there. The camera is fine; the packets have nowhere to go.
A stack on a mill PC on the same LAN as the camera opens it directly with no relay at
all. This one fact is the first section of both camera documents
([`ops/first-camera.md`](../ops/first-camera.md) §0 and
[`docs/LOCAL-SETUP.md`](LOCAL-SETUP.md) "Read this first").

**b. Every sentence about a camera's health is the server's own words, shown unchanged.** The
server works out which fault it is and writes the sentence; the screen prints it. So the
sentence is worth reading slowly — it is not a generic label, and two sentences that look
similar send you to different places. `frontend/src/components/CameraBanners.tsx` is the
component that does it, and it re-words nothing. **It has exactly one home: the camera's own
page** (`frontend/src/pages/CameraDetail.tsx:356`, the only place in `frontend/src/` that
renders it, measured 2026-09-06).

> ~~Every sentence on a camera **tile** is the server's own words~~ — **RETIRED 2026-09-06
> (SAC-145).** A tile carries no health sentence at all since 2026-08-31 (§1.2). Read them on
> the camera's own page, or from `curl -s http://localhost/api/health` (§4.4).

**c. Each camera is a separate process.** One camera failing does not touch the others,
and one camera coming back does not need the system restarted. A change you save to a
camera — a corrected address, a traced bed — reaches its process within about **30
seconds** (`RESCAN_S` in `backend/app/vision/camera_supervisor.py`), because the process
is replaced rather than reconfigured. If you save a fix and nothing happens, wait half a
minute before concluding it did not work.

### 1.2 The Cameras screen — the one to learn

`/cameras`. One tile per camera. A healthy counting camera's tile has **all** of:

| On the tile | Where it comes from |
|---|---|
| a moving picture | the worker is decoding this camera and publishing frames |
| a **`Live`** tag with a dot, top-right of the picture | `frontend/src/components/CameraTile.tsx:54` |
| the camera's name, then one pill: **`Counting`**, **`Waiting for a truck`**, or **`Watching`** | `CameraTile.tsx` |
| the loading point it belongs to, on the line under the name | `CameraTile.tsx` |
| **nothing else** | since 2026-08-31. See below |

**The tile no longer carries any sentence about the camera's health** (2026-08-31, at the
owner's request). Before that date a fault or a caveat printed under the tile and §3 was
organised around reading it. That route is closed: the server still works the diagnosis out
and still sends it, but nothing on the grid prints it. **Read it from
`curl -s http://localhost/api/health` instead (§4.4) — the `banners` field per camera is the
same server wording, unchanged.**

A camera that is a **second view** rather than a counting camera reads `Watching` and
nothing more. That is correct and healthy — it is not a broken camera.

A camera with **no picture** shows the words `No picture` and an `Offline` pill
(`CameraTile.tsx:47`, `:63`). Never an empty black box: "no picture" and "nothing is
happening in the bay" must not look the same.

### 1.3 A camera's own page

`/cameras/<id>`. Healthy:

- the picture, with a `Live` tag (`CameraDetail.tsx:212`);
- over the picture, one of `second view`, `N sacks`, or `waiting for a truck`
  (`CameraDetail.tsx:215-219`);
- **nothing** in the notes strip directly under the picture (`CameraDetail.tsx:346-357`,
  `CameraBanners` at `:356` — this is the ONLY place the health sentences are rendered;
  ~~same component as the tile, same sentences~~ — **RETIRED 2026-09-06 (SAC-145):** the tile
  has not rendered them since 2026-08-31, and the citation was 115 lines out of date);
- a **This camera** card giving the loading point, `Counts sacks here: Yes` or
  `No — extra view only`, `What it is:` either `CCTV camera over RTSP` or
  `Phone running the IP Webcam app` (`CameraDetail.tsx:46-47`), and the address —
  **which is printed exactly as it was saved, password and all** (`CameraDetail.tsx:423-428`).
  A camera saved with a password in its URL renders that whole string under **Address**,
  password included. Treat this page as credential-bearing: it is
  the one screen you must not photograph, screen-share or paste. Filed as
  [SAC-96](https://sharpmindlabs.atlassian.net/browse/SAC-96);
- three buttons: `Stop counting on this camera` / `Count sacks on this camera`,
  and `Remove camera` (red). The `Check this camera now` button was removed on
  2026-08-31; the probe behind it is still there as `POST /api/cameras/<id>/test`.

Where there is no picture this page says `No picture from this camera`
(`CameraDetail.tsx:223`) — the longer form of the tile's `No picture`. On its own that
sentence is true and points nowhere, which is why the notes strip underneath it exists:
**read what is under the words, not the words.**

**Probing the camera *now* is the single most useful thing you can do**, and since
2026-08-31 it is a request rather than a button: `POST /api/cameras/<id>/test`
(`backend/app/api/routers/system.py`). It opens the camera at that moment and answers with
whether it replied, the server's own sentence about it, and the frame size. Do that before
you believe anything else on this page — everything else on the page is up to 30 seconds
old (§1.1c), and the probe is the only thing that is now.

### 1.4 The Dashboard

`/`. Healthy, with loading going on:

- four tiles — sacks today, trucks, people, busiest point;
- **Loading points right now**: one row per loading point. A row with a load running says
  `started HH:MM · N sacks so far` and carries a **`Counting`** pill;
- a row with no load says **`waiting for a truck`** and its `Start a load` button is
  **enabled**.

**If a row says anything other than `waiting for a truck` or a running load, that
sentence is the diagnosis** — it is `cannotStartHere` in `frontend/src/yard.ts:64-72`,
and it is one of exactly three sentences. See §3.7.

### 1.5 A finished load's page

`/loads/<id>`. Healthy:

- the count, large;
- **nothing under it** except, where they are true, `Some footage from this load is
  missing.` or `This truck already had sacks on it when the load started, so they are not
  in this count.` (`frontend/src/components/Caveats.tsx:23`, `:27-28`);
- with **two or more counting cameras**, a **`How each camera counted`** card
  (`frontend/src/components/PerCameraBuildUp.tsx:201`) carrying a pill that reads either
  `they agree` or `N apart` (`:205`), and under it each camera's own tally (`:238`).

  **RETIRED 2026-09-06 (SAC-119), twice over.** This bullet cited `PerCamera.tsx:67` until
  this ticket's first round, which measured that file at 66 lines and so found the citation
  pointing past its end. That round replaced it with `PerCamera.tsx:44`, `:46`, `:51` and
  named the card `Counted by N cameras` — a real card, in the wrong file. `/loads/<id>`
  renders `PerCameraBuildUp` (`pages/LoadDetail.tsx:526`) and never `PerCameraPane`, whose
  only caller in the app is `LiveLoadCard` and which has no pill in it at all (`grep -c Pill`
  over `PerCamera.tsx` is 0). No length is quoted here now: a present-tense line count is a
  claim that goes false on the next edit to the file, which is how the `:67` citation went
  wrong in the first place.

**A sentence under the count is the thing to read.** Those sentences mean *the number
above may never have been a measurement at all*. §3.3.

**With one counting camera the cross-check card is absent entirely** — deliberately. A
panel listing one camera would imply a comparison nobody made.

### 1.6 Settings

`/settings`. The one panel worth checking on a multi-camera site is **Where the count is
cross-checked** (`frontend/src/pages/Settings.tsx:232`). Per loading point it shows a pill
and a sentence:

| Pill | Sentence | Healthy? |
|---|---|---|
| `N cameras` | `These cameras count the same truck; each sack is matched across them and counted once, and the gap between their own tallies is shown.` | yes — this is the cross-check working |
| `one camera` | `A missed sack here would go unnoticed. A second camera would catch it.` | working, not cross-checked |
| `nothing counting` | `A load started here would count nothing.` | **no.** §3.7 |

Lines: `Settings.tsx:265`, `:267`, `:268`.

**RETIRED 2026-09-06 (SAC-119).** Row 1 read *"Both count the same truck; the higher figure
is the load, the gap is shown."* — the rule SAC-117 replaced, still being explained on the
one screen that describes the cross-check with no load in hand. The higher tally is now rank
3 and the fallback; each sack matched across the cameras and counted once is rank 2 and the
figure. The citations beside it were stale in the same pass: `Settings.tsx:319`, `:348`,
`:350` and `:351` all pointed past the end of a 301-line file.

### 1.7 Working, with four cameras of three makes

Nothing about several cameras or several makes changes the above. What it adds:

- **each camera has its own page with its own sentences.** Two of four carrying a sentence
  and two clean is normal on a mixed site, and it tells you exactly which two to work on.
  ~~each camera has its own **tile** with its own sentences~~ — **RETIRED 2026-09-06
  (SAC-145):** a tile carries name, loading point and one pill (§1.2). Comparing four cameras
  at a glance means four camera pages, or one `curl -s http://localhost/api/health` (§4.4).
- **`Counts:` differs per camera and that is the design.** A camera watching the gate for
  vehicles and a camera over the bed counting sacks are both healthy; they read
  differently. A camera showing `Looks for:` rather than `Counts:` is a second view
  (`CameraTile.tsx:84`).
- **the make of camera stops mattering the moment the address works.** There is no
  per-make code path anywhere in this system. Everything make-specific is in getting the
  RTSP address right, which is [`ops/camera-brands.md`](../ops/camera-brands.md).
- **relayed and direct cameras look identical on screen.** A camera pushed to the server
  through the relay is an ordinary `RTSP` camera whose address happens to be the ingest
  server. Its tile says nothing about the relay.
- **frame rate is shared.** Cameras contend for the same CPU, so adding one can push all
  of them under the rate needed to follow a sack, and each affected camera then carries the
  `Analysing at …` sentence; every camera of that host also carries one further sentence, the
  same on each, saying how many cameras share it and what they together need — including a
  camera that is above the floor and has no `Analysing at …` line of its own. This is the
  most common multi-camera fault and it is §3.4.

---

## 2. Find your symptom

| What you can see | Go to |
|---|---|
| Adding a camera was refused | [§3.1](#31-i-added-a-camera-and-it-says-it-cannot-connect) |
| Adding a camera just sits on `Adding…` | [§3.2](#32-adding-the-camera-just-sits-there-saying-adding) |
| A picture, and the count stays at zero | [§3.3](#33-the-camera-shows-a-picture-but-the-count-stays-at-zero) |
| The count moves but the numbers look wrong | [§3.4](#34-the-count-is-going-up-but-the-numbers-look-wrong) |
| `Camera Offline`, and the camera is plainly on | [§3.5](#35-the-dashboard-says-camera-offline-and-the-camera-is-plainly-on) |
| A load is running and its count has never left `0 sacks so far` | [§3.5(b)](#35-the-dashboard-says-camera-offline-and-the-camera-is-plainly-on) |
| A picture, and a sentence under it | [§3.6](#36-there-is-a-picture-and-a-sentence-under-it) |
| `Start a load` is greyed out | [§3.7](#37-start-a-load-is-greyed-out) |
| Several cameras, only some work | [§3.8](#38-i-have-several-cameras-and-only-some-of-them-work) |
| The page will not load, or every panel says it could not be read | [§3.9](#39-the-page-will-not-load-at-all) |
| It worked yesterday and does not today | [§3.10](#310-it-worked-yesterday-and-does-not-today) |
| Uploaded a video and got nothing back | [§3.11](#311-i-uploaded-a-video-and-got-nothing-back) |
| The count on screen has stopped moving | [§3.12](#312-the-count-on-screen-has-stopped-moving) |
| Two cameras on one truck disagree | [§3.13](#313-two-cameras-on-one-truck-report-different-numbers) |

---

## 3. The observations

### 3.1 "I added a camera and it says it cannot connect"

**What it means.** Adding a camera is not a save, it is a **probe**. The server opens the
stream and reads a frame out of it before it will store the row, so a camera that cannot
be opened is refused rather than accepted and left silently producing nothing. The refusal
is shown under the form (`frontend/src/components/SetupDialogs.tsx:195`) and it is the
**server's whole sentence**, which names the address it tried, what happened, and what to
do about it.

**The sentence tells you which of four it is.** Read the second half — that is the fix.
These are the four, built from `RTSP_FIXES` in
`backend/app/vision/sources.py:169-190` and quoted here exactly as the code produces them:

---

#### (a) Nothing answered at all

> `rtsp://…@192.0.2.10:554/Streaming/Channels/102 could not be opened: nothing at
> 192.0.2.10:554 answered within 3s. This server cannot reach that address at all — no
> reply came back from it. A camera on the mill's own network is not reachable from the
> counting server, however correct its address is: the stream has to be pushed to the
> server instead. See ops/first-camera.md §0b.`

**What it can be:** the counting server is not on the camera's network (§1.1a) — by far
the most common; or a firewall between them; or the camera is powered off; or the camera
has moved to a different address.

**How to tell them apart.** From **the machine the counting server runs on**, not your
laptop:

```bash
# macOS / Linux
ffprobe -rtsp_transport tcp -v error -show_entries stream=codec_name,width,height \
        -of default=nw=1 "rtsp://USER:PASS@192.0.2.10:554/YOUR/PATH"
```

```powershell
# Windows PowerShell
ffprobe -rtsp_transport tcp -v error -show_entries stream=codec_name,width,height `
        -of default=nw=1 "rtsp://USER:PASS@192.0.2.10:554/YOUR/PATH"
```

If `ffprobe` prints a `codec_name` and a size, the address is good and the fault is this
system — go to §6. If `ffprobe` also hangs until it gives up, the server genuinely cannot
reach the camera and no amount of retrying in the dashboard changes that.

**The fix.** Either move the stack onto the camera's network
([`docs/LOCAL-SETUP.md`](LOCAL-SETUP.md) §9a) or **push** the camera to the stack through
the relay ([`ops/first-camera.md`](../ops/first-camera.md) §0b). Those are the only two
outcomes; there is no third.

---

#### (b) The connection was refused

> `… could not be opened: 192.0.2.10:554 refused the connection. A refusal means that host
> IS reachable and nothing is serving on that port. Check the camera's RTSP port, and that
> RTSP is switched on in the camera.`

**Why this is good news:** a refusal **proves the host is there**. The address is right;
the port or a camera setting is wrong.

**What it can be:** RTSP is switched off in the camera; RTSP is on a port other than 554
(some recorders use 555, 8554, or a port per channel); or the camera serves RTSP over TLS
only, which will not answer plaintext.

**How to tell them apart.** Open the camera's own web page — `http://<camera-address>` in
a browser on a machine that can reach it — and read **Setting → Network → Port**. The
camera prints its own RTSP port and, on most makes, its own stream path. Do not guess
either. Encryption settings that make a correct address fail are
[`ops/first-camera.md`](../ops/first-camera.md) §3c.

**The fix.** Correct the port in the address, or switch RTSP on, or untick the encryption
setting. Then probe it again with `POST /api/cameras/<id>/test`.

---

#### (c) Something is listening and would not give up a picture

> `… could not be opened: 192.0.2.10:554 accepted a connection, but no frame could be
> decoded from it (…). Something IS listening there, so the address and the port are right
> and what came back is not a stream this can read. Check the username and password in the
> URL, and the stream path after the host.`

**What it can be, in the order it usually is:**

1. **the stream path is wrong** — the commonest by a distance, because paths differ by
   make and by whether the box is a camera or a recorder;
2. **the password is wrong**, or is right and got destroyed by punctuation (below);
3. the camera is sending a codec this cannot read — H.265 into a relay is the usual case
   ([`ops/first-camera.md`](../ops/first-camera.md) §3c).

**How to tell them apart.** Run the `ffprobe` command from (a). Its error separates them
where the dashboard's single sentence cannot:

| `ffprobe` says | It is |
|---|---|
| `401 Unauthorized` | the credentials |
| `404 Not Found` | the path — the credentials are fine |
| a codec complaint | the codec |

The full ladder, with more rungs, is [`ops/first-camera.md`](../ops/first-camera.md) §3e.

**About punctuation in the password — get this right, it is easy to have backwards.**
Measured on this codebase's own URL parser and on ffmpeg 6.1.1
([`ops/first-camera.md`](../ops/first-camera.md) §3d):

- **`/`, `?` and `#` destroy the URL outright.** The authority ends at the first one, so
  `rtsp://admin:Mill/North@10.0.0.5:554/live` does not parse at all — the host comes back
  as `admin` and the port comes out as the text `Mill`. These **must** be percent-encoded.
- **A raw `@` does not break it.** Both parsers split the userinfo at the **last** `@`, so
  the host comes back correct. Encode it anyway (`%40`), because not every RTSP client in
  the world splits at the last `@` — but do not spend an afternoon on an `@` when a `/` is
  the thing that is actually broken.
- Encodings: `@` → `%40`, `/` → `%2F`, `?` → `%3F`, `#` → `%23`, `:` → `%3A`, `%` → `%25`.
- The simplest fix is a camera password with **no punctuation in it at all** — letters and
  digits, and long.

**The fix.** Read the stream path off the camera's own page (**Setting → Network → Port**)
rather than sweeping for it. [`ops/camera-brands.md`](../ops/camera-brands.md) is the
by-make fallback for when that page is unreachable.

---

#### (d) The address could not be turned into a host and port

> `… could not be opened: that address has no host in it to dial. Check the address as
> typed — this server could not turn it into a host and port to dial. If it is a name
> rather than an IP address, this server may have no way to look that name up.`

**What it can be:** a typo; punctuation in the password (see (c)); or a hostname the
counting server has no DNS for.

**How to tell them apart.** Replace the name with the numeric address and try again. If
the numeric address works, it was DNS.

**The fix.** Use the numeric address. Then stop the camera moving: set a static address in
the camera (**Setting → Network → TCP/IP → Mode Static**), which is also the real fix for
§3.10.

---

**Any make, any number.** All four of the above are about one address. Adding the fourth
camera of the third make takes exactly the same path as the first — there is no per-make
branch. What differs by make is only the stream path and the port.

**A limitation that has been LIFTED, and it used to be stated here.** The **Add a camera**
form **CAN now add a phone**: `frontend/src/pages/Cameras.tsx` sends `kind` explicitly
(SAC-65/SAC-68), so choosing the phone kind in the form works and no API call is needed. This
section used to tell you the opposite — that the form always creates an `RTSP` camera and a
phone had to go through `POST /api/cameras` with `"kind": "IPWEBCAM"` — and that was true
until PR #22 merged.

What has NOT changed is what an omitted `kind` does: the API still defaults it to `RTSP`
(`backend/app/schemas/api.py`). So a request that leaves it out still gets an RTSP camera, and
if you sent a phone's address that way you still get a refusal naming one address rather than
three. That is why the default is worth knowing even though the form now sets it for you.

Both halves of that are pinned (§7): PR #22 changed this surface, and when it landed the test
fails and this paragraph has to be rewritten rather than quietly becoming untrue.

---

### 3.2 "Adding the camera just sits there saying `Adding…`"

**What it means.** It is probing, and probing takes real time. While the request is out the
form shows a **live counter and the worst case**
(`frontend/src/components/SetupDialogs.tsx:68-75`):

> `Trying <the address> — 7s so far. Opening a camera takes up to about 11s: 8s to read a
> picture out of it, then 3s more to work out why if none came. It has not stopped.`

**Eleven seconds is normal.** Eight seconds to try to decode, plus three to work out why it
failed (`DECODE_TIMEOUT_S` and `CONNECT_TIMEOUT_S`,
`backend/app/vision/sources.py:91-95`).

**What it can be:**

1. **it is working normally** — the counter is moving and is under about 11 s. Wait;
2. **the counter has passed ~11 s and is still going** — the request is not coming back.
   Almost always the backend rather than the camera: §3.9;
3. **no counter at all and no message** — the page is not running the current build.

**How to tell them apart.** Watch the number. If it moves, nothing is stuck. If it passes
15 s, check the backend with the commands in §4.3.

**The fix.** For (1), wait. For (2), §3.9.

---

### 3.3 "The camera shows a picture but the count stays at zero"

**What it means.** The camera and the network are fine. Either nothing crossed the place
the count happens, or **there was no such place**. Those are completely different answers,
and the system now says which.

**Where to look: the load's own page, not the camera.** The camera tile cannot tell you
this. Open `/loads/<id>` for the load that counted zero and read the sentence directly
under the figure (`frontend/src/pages/LoadDetail.tsx:329`, rendered by
`frontend/src/components/Caveats.tsx:142`).

There are **nine** states — eight sentences and a deliberate silence — and the sentence
names which one it is. Quoted as `backend/app/services/counting_region.py` produces them.

*This said "six" for two rounds after the seventh arrived and again after the eighth, and
`test_troubleshooting_guide.py` could not notice: its `COMPOSED_SENTENCES` map is an
allow-list of what this file already quotes, so a kind the file never mentions is not a
mismatch to it. The count and the sections are checked by reading; the WORDING of every
sentence below is checked against a real builder run.*

---

#### (a) No truck bed has been marked out, and no truck was ever in shot

**Only on a camera whose model can recognise a truck** —
`models/sack-detector-north-out-v1.onnx`, which has a `vehicle` class. The model that
ships as the default (`models/sack-detector-cuval-v1.onnx`) has only `sack`, so it can
never produce a truck to work the bed out from, and a camera running it lands in **(f)**
below instead: it counts, against the whole picture. This state is a camera that *could*
have seen a truck and did not.

> `No sacks were counted on this load: the truck bed has not been marked out for this
> camera, and no whole truck was ever in shot for the system to work it out on its own, so
> there was nowhere for a sack to be counted onto. Sacks were in the picture on 1,770 of
> the 1,775 frames looked at, so this count of nothing is about the truck bed and not about
> what the camera saw. Draw the counting line on this camera's page so the next load can be
> counted.`

Read the middle sentence. *Sacks were in the picture on 1,770 of 1,775 frames and the count
was zero* — the footage was fine and the setup was not.

**The fix.** ~~Trace the truck bed for that camera. Open the camera in the dashboard: the
card **What this camera watches** is on that camera's own page … click the corners of the
watched part, then of the truck bed, then **Save this tracing**.~~ — **RETIRED 7 September
2026 (SAC-149): that screen was replaced on 31 August 2026 by the counting line (SAC-125,
`d69feb5`). This section went on giving the instruction for the **seven days** after the
screen was replaced — and for the **last of those seven** it contradicted §7 of this same
file, which had recorded the replacement on 6 September.** Neither string is
rendered anywhere in `frontend/src/`; the only remaining occurrence of "What this camera
watches" is a stale section comment in `CameraDetail.tsx`.

**Draw the counting line for that camera.** Open the camera in the dashboard. The card is
headed **The counting line** — `CameraDetail.tsx` titles it, and the buttons below are
`BedTracer.tsx`'s — on that camera's own page, over its live picture:

1. **Draw the counting line.** Press it, then click **one end of the line, where sacks cross
   into the truck**, then **the other end**. Put the line where sacks are actually carried
   in: every crossing of it is one sack.
2. **Check the arrow.** It points the way *into* the truck — a sack crossing toward it is
   counted, the other way is a removal. **Flip the in/out direction** if it points the wrong
   way. **Undo the last point** is available while you are drawing.
3. **Save the counting line.**

`Save` stays disabled, with the reason printed under the picture, while the line is
unfinished or has both ends in the same place.

**A line replaces the bed; it does not supplement it.** `Calibration.counts_on_a_line`
is documented as *"whether this camera counts by line crossing rather than the zone FSM"*,
so a camera with a line counts crossings and the bed plays no part.

**The bed is now an API-only concept, which is why this section had to be rewritten rather
than corrected.** The card sends `fixed_bed_zone: null` with every save, so it cannot trace
a bed and it clears one that is stored. If you specifically need a bed-counted camera — a
scripted install, or a camera that must use the zone FSM — the
`PUT /api/cameras/<id>/calibration` body in [`ops/first-camera.md`](../ops/first-camera.md) §5
is unchanged and is still the way to set one. Its shape refusals apply to that request and
come back as the server's own sentence: an outline that MEETS itself (it crosses, touches or
doubles back onto another part of itself), too few corners, a shape enclosing no area, an
upside-down band, a bed whose box covers the watched part, and three that need the camera's
frame size — a bed, a band or a watched part too small in **pixels**.

Two traps in §5 worth naming here, because they produce this same zero:

- a `fixed_bed_zone` covering the **whole frame** is worse than none: it USED to silence this
  very diagnostic, so the zero went back to being a *silent* zero. Since SAC-80 it does not —
  such a load carries §3.3(g) with the percentage in it — but the bed is still not a bed, and
  it still stops loads starting on their own. **The qualifier "while a watched part was
  drawn" was needed here until 6 September 2026 and is now needed only for part of the
  case.** [SAC-143](https://sharpmindlabs.atlassian.net/browse/SAC-143) made §3.3(g) and the
  write guard measure the bed against the region the camera really watches, which with an
  empty `loading_zone` is the **whole frame** — that is what `Calibration.contains` tests
  against on such a camera. The 95% threshold did not move, so nothing measured against a
  drawn watched part changed. Measured on a migrated database: a bed over the whole frame is
  **100%**, refused on write and named on the load; a 1% inset is **96%**, likewise. **What
  is left**: a 2% inset — the pilot camera's own rectangle — is **92%** of the frame, under
  the threshold, so with no watched part drawn it is still accepted and still silent. Draw
  the watched part and the same rectangle measures 100%;
- trace it **generously**. A bed too small to hold a sack is refused with the measurement
  in it, in the server's own words.

---

#### (b) The bed was marked out and the watched part misses it

> `No sacks were counted on this load: every sack seen was outside the part of the picture
> this camera watches, so none of them could ever reach the truck bed marked out for
> this camera. Sacks were in the picture and outside the watched part on 900 of the 1,775
> frames looked at, so this count of nothing is about the two shapes marked out on this
> camera and not about what the camera saw. Check that the part of the picture being watched
> takes in the whole truck bed, before the next load.`

Two shapes exist and they do not meet. **The fix:** widen the watched part
(`loading_zone`) so it takes in the whole bed.

---

#### (c) No bed marked out, and a truck was in shot but outside the watched part

> `No sacks were counted on this load: a truck was in shot but outside the part of the
> picture this camera watches, so the system could not work out where its truck bed was and
> there was nowhere for a sack to be counted onto. A truck was in the picture and outside
> the watched part on 900 of the 1,775 frames looked at, so this count of nothing is about
> the part of the picture this camera watches and not about what the camera saw. Check that
> the part of the picture being watched takes in the whole truck, before the next load.`

Note how this **contradicts** (a): a truck *was* there. **The fix:** widen the watched part
to take in the whole truck, or trace the bed directly.

---

#### (d) The truck was only in shot for part of the time

> `The truck was only in shot for part of this load — 430 of the 1,775 frames looked at —
> so this is a count of that part and not of the whole load.`

Not a zero, but the same family: the count is real and covers part of the load. **The fix:**
trace the bed — a traced bed applies on every frame regardless of what was detected — or
move the camera.

---

#### (e) Nothing at all under the figure

A region existed throughout, and nothing crossed it. **This is a real zero and a real
answer** — a truck that was loaded with nothing. The system deliberately says nothing here,
because a warning on every zero is worth the same as no warning at all.

---

#### (f) The count was taken against the whole picture, which nobody measured

**The one to expect on a first camera at a mill**, because the shipped model has no
`vehicle` class: with no truck bed marked out and no truck it can recognise, the system
counts against the whole picture rather than counting nothing.

> `The sacks on this load were counted against the whole picture and not against the truck
> bed: no truck bed has been marked out for this camera, and the system cannot recognise the
> truck itself to work out where the bed is. A sack that never went onto the truck can be
> counted the same as one that did. Draw the counting line on this camera's page so the next
> load is not counted against the whole picture.`

**Not a zero.** This is one of the three that sit under a figure that counted — (g) and (h)
are the others — and what it says is where the figure came from: a sack resting on the ground
in the picture counts the same as one on the bed. **The fix is (a)'s fix** — trace the
truck bed ([`ops/first-camera.md`](../ops/first-camera.md) §5) — and until it is done the
number is usable rather than trustworthy.

~~"a guessed strip of the picture"~~ — **RETIRED 6 September 2026 (SAC-121).** Until then this
entry's heading, its opening paragraph ("the whole picture narrowed to a wide horizontal
strip") and the note itself ("counted against a wide strip of the picture") all described the
region as a strip. It is the whole frame: `CameraPipeline._derive_zones` has returned the
frame's own box for it since 24 August 2026 (PR #32, `5a6332b`), and the strip wording was
left over from PR #31 (`36253ae`) the same day, which built the region as the frame narrowed
to the bed band — the shape `PROVISIONAL_BED_KEY` (`"frame-band"`) is still named after. The
key is kept because it is written into the count rows that mode produces; the words were wrong
and the key is a label. Three tests hold the replacement: the shape by
`test_pipeline.py::TestTheProvisionalGateDoesNotOverfire::test_a_sack_only_detector_covers_the_whole_frame_and_draws_no_box`,
the quote above by `test_troubleshooting_guide.py::TestTheComposedSentencesAreQuotedAsBuilt`,
and the words "strip" and "band" staying out of the note by
`test_unexplained_zero.py::TestWhichKindOfZeroThisIs::test_the_wording_carries_no_jargon`.

---

#### (g) The truck bed is marked out over the whole of the watched part

**A filled-in field, not an empty one**, and worse than leaving the bed blank: every other
check reads the SHAPE and each one is individually satisfied, so a zero on such a camera used
to arrive with no sentence at all. It fires from 95% (SAC-80).

> `The box the counting happens inside covers 100% of the part of the picture this camera
> watches, so it barely narrows anything down. (Counting happens inside the box around the
> marked-out bed, not inside its outline, so a bed that is not a rectangle has a bigger box than
> shape.) A sack seen almost anywhere in the watched part is inside that box, so the count on
> this video is not a count against the truck bed — and neither is a count of nothing: every
> check that would explain one compares the bed against the watched part, and here there is next
> to nothing between them. Draw the counting line on this camera's page instead — a line counts
> each sack as it crosses rather than testing it against the bed — and put the file through again
> for a count that is not taken against the whole picture. Saving the line clears this camera's
> marked-out bed, which is the shape this note is about.`

**The percentage is printed** because a sentence saying "covers the whole watched part" about
a bed measuring 96% would be the nearly-true label this whole diagnosis exists to refuse — and
because it is what an operator checks their retrace against. **The fix** is to trace the bed
around the truck bed itself: generously is fine, the whole picture is not.

---

#### (h) The part of the picture the camera watches is not a shape that can be measured

**The seventh state's own fix leaving the same silence one shape over.** (g) is measured
against the watched part, and that measurement has no answer when the watched part itself
meets its own outline or encloses no area at all — so for one round a camera in THAT
state was returned to exactly the silence (g) had just been taken out of.

> `The part of the picture this camera watches is not a shape that can be measured, so nothing
> about the count on this video could be checked against the truck bed marked out for this camera. Its outline either meets
> itself or encloses no area at all. What the camera really counted inside is not the shape
> anybody drew — and where it encloses no area, nothing could be inside it at all, which makes a
> count of zero certain rather than measured. Draw the counting line on this camera's page —
> saving it drops the shape that cannot be measured so the camera watches everything it can see —
> and put the file through again for a count that is not taken against the whole picture. Saving
> the line also clears the truck bed marked out for this camera, which the line does not count
> against.`

**Why it is the sharpest of the set.** Membership is an even-odd ray cast, so on an outline
that meets itself the region really tested is the odd-winding lobes rather than the shape
drawn; and on one enclosing no area, no sack's bottom-centre can land on it, so the total is
guaranteed zero rather than measured. ~~**The fix** is to retrace the watched part on
the camera's own page — before the bed, since nothing about the bed can be checked until it
is a usable shape.~~ — **RETIRED 7 September 2026 (SAC-149): no screen has a watched-part
control.** SAC-125 replaced bed tracing with the counting line on 31 August, and the card
sends the whole frame as the watched part on every save. **The fix** is to send a usable
`loading_zone` with `PUT /api/cameras/<id>/calibration` — see [`ops/first-camera.md`](../ops/first-camera.md) §5 — or,
if this camera should count on a line instead, draw one with **Draw the counting line** on its
own page and the watched part stops mattering.

> **The server's sentence quoted above used to say "Retrace the watched part on the camera's
> own screen" — fixed 8 September 2026 (SAC-157), twice over.** The first fix said no screen
> could redraw the watched part and sent the operator to find whoever installed the camera.
> **Review proved that false:** the counting-line card sends `loading_zone: WHOLE_FRAME` on
> every save, so pressing **Save the counting line** replaces an unusable shape with a usable
> one in one click, on the page the operator is already looking at — which is what the
> paragraph directly above this one says. The sentence now names that button. The quote above
> is the corrected wording; this section documents what the product prints.
>
> **Five messages carried the same fault, not the one SAC-157 named.** Four told the operator
> to "mark out the truck bed on this camera's picture" — no screen has drawn a bed since
> 31 August either — and they now say **Draw the counting line on this camera's page**, which
> is a control that exists and is the mechanism that actually counts. Both shared tails were
> reworded too: they promised a count "against the bed itself", which is false when the remedy
> is a line.
>
> **Round 3 added one clause to this section and to (g): saving the line CLEARS the marked-out
> bed.** `BedTracer` builds its tracing as `{watched: WHOLE_FRAME, bed: []}`, so
> `CameraDetail.saveTracing` posts `fixed_bed_zone: null` and the server writes `None`. Both
> of these two states require a traced bed to fire at all, so both had one to lose, and
> neither sentence said so — a stored shape disappearing with nothing on any screen saying it
> moved is the same silence this whole section documents. On (g) the loss is the point: the
> bed it is about is the useless one, so re-saving the line ends the state rather than
> repeating it. On (h) the bed may be perfectly good, which is why the sentence names it.

---

**If the tile has no picture either, this is not your section** — go to §3.5.

**Two more causes worth ruling out before you re-trace anything:**

- **This camera is set not to count.** Open the camera: the row **Counts sacks here** reads
  `No — extra view only`, and the button at the bottom reads **Count sacks on this camera**.
  Press it. **This is the default for every camera after the first** —
  `frontend/src/pages/Cameras.tsx` creates them with `counts_sacks: first` — false for every
  camera but the first at a point — deliberately,
  so that installation order does not decide which camera is authoritative — so a second
  camera added to a bay and counting nothing is behaving exactly as configured.

  > ~~**`Counts: …` on the tile does not include sacks.** A camera set to watch only people
  > and vehicles counts no sacks and is behaving correctly. Open the camera and tick Sacks.~~
  > — **RETIRED 8 September 2026 (SAC-159): both control names were deleted, and the bullet
  > above replaces it.** There is no `Counts: …` label on any tile (`grep -r "Counts:"
  > frontend/src` returns nothing — `-r`, because without it grep reports that a directory
  > is a directory and exits 2, which is not the same as finding nothing) and no Sacks checkbox; the four counting categories went with
  > people-and-animal detection, so "set to watch only people and vehicles" is not a state a
  > camera can be in. **Round 4 correction: the first version of this retirement deleted the
  > cause along with the wording** and said "this cause cannot arise". It can — `counts_sacks`
  > is still a real per-camera flag with a real control, under a different name. Retiring a
  > true cause because its old control names were wrong is the same class of harm as keeping
  > the wrong names: both leave the operator without the step that fixes it.
- **This camera is not a counting camera.** The tile says `Watching` and, since 2026-08-31,
  nothing more. Check Settings → *Where
  the count is cross-checked*: a loading point reading `nothing counting` has no camera
  counting there, and `A load started here would count nothing.`
  (`frontend/src/pages/Settings.tsx:268`).

---

#### (i) Sacks were seen and the part of the picture being watched threw them away

**SAC-160, and the only state here that is not about a counting region.** The other eight
ask what the count was taken against; this one says the sacks never reached the counting
place at all. `CameraPipeline.contains()` discards a detection outside the watched part
before `counting_engine_for` picks an engine, so the loss happens upstream of both engines
and the shape responsible is the watched part rather than the bed.

> `Sacks were in the picture and outside the part of the picture this camera watches on 900 of
> the 1,775 frames looked at. Those sacks were thrown away before they could reach the
> counting line, so the count on this video may be short by however many of them never came
> back into it. Save the counting line on this camera's page again: saving it has the camera
> watch everything it can see, and put the file through again.`

**It reports a LOSS and never a zero.** It fires when a fifth of the analysed frames held a
discarded sack, so most of the run may hold sacks that reached the line and crossed it: a
load that counted five is not a load that counted nothing. That is why it borrows no word
from the states that open "No sacks were counted".

**Why it exists.** Before it, a camera counting on a line with no marked-out bed had no
state for this at all — (b) and (h) both need a bed, and saving a counting line clears the
bed. So the commonest way to lose every sack on a line camera produced silence.

**It says only what was measured.** A run where the watched part shut the *truck* out but no
sack was ever seen outside it stays silent: nothing measured a sack being lost, and a note
there would be inferring a sack loss from a truck count.

### 3.4 "The count is going up but the numbers look wrong"

Split it first: **too low** and **too high** are different faults.

#### Too low

**(a) The camera is being looked at too slowly to follow a dropping sack.** The most common
cause of a quietly low count on any site with more than one camera. The camera's own page
says so (~~the tile says so~~ — **RETIRED 2026-09-06 (SAC-145):** not since 2026-08-31):

> `Analysing at 2.1 fps — only 1 look per sack, counts may be low (needs 4 fps)`

Built by `low_rate_banner`, `backend/app/vision/health.py:57-72`, and rendered on the camera's
own page through `CameraBanners.tsx:52` — ~~on the tile and the camera page~~, **RETIRED
2026-09-06 (SAC-145)**, and contradicted about twenty lines further down by this same section. The floor is `4.0` fps
(`config/config.yaml`, `pipeline.min_analysis_fps`) and the decision window is `0.5 s`
(`fsm.t_confirm_in_s`), so 2.1 fps really is **one look** at each sack.

**On a host with more than one camera a second sentence follows it, the same sentence on
every camera of that host:**

> `2 cameras share this host — together they are analysed at about 6.7 fps, and 2 cameras need 8 fps (4 each) to count reliably. Run fewer cameras on this host, or give it more cores or a GPU`

Built by `host_capacity_banner`, `backend/app/vision/health.py:74-116`, from the sum of the
rates the workers have measured against the floor times the number of cameras on the host,
and attached by `/api/cameras`, `/api/health` and the single-camera endpoints — including the
response that confirms adding a camera, before the new camera's own rate has been measured,
so a camera that will leave the host short is told so at the moment it is added. The figures
quoted are two cameras measured at 3.43 and 3.27 fps on 4 vCPU (`f54c440`, recorded in
`backend/app/vision/detect.py`), and the sentence is pinned by `test_troubleshooting_guide.py`
against the shipped floor. It names the cause the slow cameras share: every worker runs the
same detector on the same cores, so adding a camera divides the analysis rate rather than
adding to it. The remedy is the host's, not one camera's — fewer cameras on it, or more cores
or a GPU. A host with one camera never carries it. It needed no frontend change to appear:
`CameraBanners` renders whatever sentences the server puts in `banners`, verbatim and in
order, so a new one arrives wherever that list is already rendered — which is the camera's
own page and, outside the component's own test, nowhere else: `CameraDetail.tsx:356` is the
only place in `frontend/src/` that renders `CameraBanners`.

*How to tell it apart:* the sentence is on the camera's own page or it is not. It is a
measurement of that camera, not a guess. (~~the sentence is on the **tile** or it is not~~ —
**RETIRED 2026-09-06 (SAC-145)**; if you would rather not click through four cameras,
`curl -s http://localhost/api/health` lists `banners` for all of them at once, §4.4.)

*The fix, in the order worth trying* — all three from
[`ops/first-camera.md`](../ops/first-camera.md) §7:

1. **use each camera's second, smaller stream.** Free, and the biggest single win;
2. **more CPU.** Measured: 2.08 fps with one camera on 4 vCPU and 0.47 with two — worse
   than halving, because the cameras contend for the same cores. Two cameras on 4 vCPU is
   below what this system needs to count accurately;
3. a GPU.

**(b) The truck bed is traced too tightly.** Sacks that settle outside the traced bed are
not counted. *How to tell:* the count is low but non-zero, and the load's page carries no
sentence. *The fix:* re-trace more generously — §5 of the camera guide.

**(c) The camera physically cannot see part of the loading.** Sacks passing behind a worker
or leaving frame early are missed. *How to tell:* a **second camera on the same bed counts
higher** — which is exactly what the cross-check is for. §3.13.

#### Too high

**Known, measured, and not yet solved.** The standing pile of sacks already on a
part-loaded truck can be counted as newly loaded sacks. On one measured clip **four of nine
counts were the pile**.

*How to tell it apart:* the count runs ahead early in a load, on a truck that arrived with
sacks already on it. A load whose page says `This truck already had sacks on it when the
load started, so they are not in this count.` (`Caveats.tsx:27-28`) is the flag for this
shape.

*The fix:* correct the load from its own page. Corrections are **visible, never silent** —
the counted figure stays on screen beside the corrected one, and the cross-check note says
so too. There is no camera setting that fixes this today.

#### One trap that applies to both, on a multi-camera site

**Two cameras must never share one relay ingest path.** MediaMTX accepts the second
publisher, the worker reads whichever frames happen to arrive, **both cameras go on looking
perfectly healthy**, and the count is wrong with nothing reporting it. One path per camera
— [`ops/first-camera.md`](../ops/first-camera.md) §0b. This is the one silent wrong-count
in §5 that you can prevent outright.

---

### 3.5 "The dashboard says `Camera Offline` and the camera is plainly on"

**What it means.** `Camera Offline — Sack Count May Be Incomplete`
(`backend/app/vision/health.py:46`) means **frames are not arriving here**. It does not mean
the camera is dead, and it is not always about the camera at all.

**First: read whether there is a second sentence under it.** The server distinguishes these
cases and the camera's own page shows them all (`_banners_for`,
`backend/app/api/routers/system.py:1556-1625`). ~~the **tile** shows them all~~ — **RETIRED
2026-09-06 (SAC-145):** it has shown none since 2026-08-31, and the citation was 342 lines out
of date.

---

#### (a) `Camera Offline` on its own

The stream has stopped arriving and nothing more specific is known.

**What it can be:** power or cable; the camera has moved to a new address; a network change
between the camera and the server.

**How to tell them apart.** Probe the camera: **`POST /api/cameras/<id>/test`**
(`backend/app/api/routers/system.py`). The answer is the whole of §3.1 — it will say *nothing answered* /
*refused* / *something is listening and would not give up a picture*, each with its own fix.
If it says the camera answered and the tile still says Offline, the fault is between the
two: go to (b).

**The fix.** Whatever the probe named. A **PoE injector with its two ports swapped** gives
exactly this symptom and is worth checking early
([`ops/first-camera.md`](../ops/first-camera.md) §1).

---

#### (b) `Camera Offline` **plus** `No worker is processing this camera — nothing is being counted`

(`BANNER_NO_WORKER`, `backend/app/api/routers/system.py:1366` — this citation read `:1059`
until 2026-09-06, 307 lines out of date, SAC-145.)

**These two appear together on purpose** and they are not the same fault. The second means
**nothing is decoding this camera** — a service to start, not a cable to chase.

**What it can be:**

1. the camera-worker service is not running, or is crash-looping;
2. **Redis is unreachable from the API.** Worker liveness is read from Redis, and
   `_worker_liveness` reports *unknown as down*
   (`backend/app/api/routers/system.py:1369-1389` — this citation read `:1072-1077` until
   2026-09-06, 297 lines out of date, SAC-145). So a Redis outage makes **every camera**
   read Offline with this sentence **while the workers are in fact running**. Whether they
   are also still *counting* is a different question, and the answer is not the same for
   every truck. Read the box below before telling anyone their counts are safe.

**How to tell them apart.** **All cameras at once, or one?** All of them → suspect Redis.
One → suspect that camera's worker. Then the status and log commands in §4.3: a
crash-looping `camera-workers` container names its own reason, and a `redis` container that
is not healthy is unmistakable.

**Read `session-manager` too, because it fails in two different ways and only one of them
looks like a failure.** The second row was run against a closed port on this host and the
first was measured by the reviewer of this change (§7):

| Which happened | What `session-manager` does |
|---|---|
| Redis went down **under a running** `session-manager` | the container **stays up** and logs `cycle_failed` **once a second** for as long as the outage lasts — `error='Error 111 connecting to …'`, then `error='Connection closed by server.'` for the first one. The loop survives the failure; the lifecycle tick inside it never runs |
| the service **started while Redis was already down** | the process **exits 1 with a traceback** before it reaches that loop — `redis.exceptions.ConnectionError: Error 111 connecting to …`, raised out of `psubscribe`. So there are **no** `cycle_failed` lines at all, and `docker compose ps` shows it `Restarting` |

Both mean the same thing for the trucks (the box below), but a `session-manager` quietly
logging once a second is **not** evidence that Redis is fine.

**The fix.** Start or fix whatever is down. **Nothing needs doing to the camera.**

---

##### What a Redis outage does to the counts: it depends on when the truck arrived

This is the one place in this document where *your counts are safe* is true of one truck and
false of the next, so it gets the space. **A load that was already open keeps counting. A
truck that arrives while Redis is down is not counted at all, and no screen says so.**

The reason is one sentence. A camera worker learns *which load to count into* from a Redis
channel, `session:assign` (`backend/app/services/session_manager.py:48`), and that channel
has **no replay** — a message published while Redis is down is gone, not queued. A worker
that never hears about a load holds `NO_SESSION` and every count for that load is thrown
away, which the code calls a `shadow` commit
(`backend/app/vision/camera_worker.py:294-304`).

> **FIXED, 1 September 2026 ([SAC-92](https://sharpmindlabs.atlassian.net/browse/SAC-92)).**
> Everything above and below is what the code did until this date and is left standing,
> because it is the evidence the fix was aimed at and the measurements are still the record
> of what an unfixed build does. **What changed:** a lost `session:assign` is no longer
> permanent, so the row *"a truck arrives and somebody presses `Start a load`"* now recovers
> on its own within seconds instead of losing the whole load.
>
> Two paths, and **which of them covers a given row differs** — the first draft of this
> block said "two independent paths" for every row and a review showed that is not true:
>
> * the session manager records an assignment as published **only if the publish
>   succeeded**, so it re-offers a missed one on its next tick — once a second — instead of
>   caching a message that never left the process. This covers loads the **session manager**
>   opens by itself;
> * a camera worker **re-reads the open load from the database every few seconds**
>   (`AssignmentListener.reconcile`), so it recovers even if the message never arrives at
>   all — including the step-4 case below, where its subscription is dead for good.
>
> **The row below that matters most — somebody pressed `Start a load` — is covered by the
> SECOND path only.** That announcement is published from the API request handler
> (`_announce_assignment`, `backend/app/api/routers/sessions.py`), which is best-effort by
> design and deliberately so: an operator pressing a button must not get a 500 because
> Redis blinked, and there is no tick loop there to retry from. So for that row the
> recovery is the worker's database re-read, and its window is the re-read interval.
>
> **What this changes about the advice below.** *Step 4 is obsolete.* Its diagnosis is still
> correct — a worker started during the outage never receives another `session:assign`, for
> ever — but that worker now picks the load up out of the database anyway, so **the restart
> it demands is no longer needed for any case**. Step 3 remains the gentler move when you
> want a clean record boundary, but neither step is protecting a count any more.
>
> **What is NOT fixed, and is unchanged above.** The row *"a truck arrives, and the load
> starts automatically"* still counts nothing: the camera observations the session manager
> decides from travel over Redis too, so no load is opened at all and there is nothing for a
> worker to adopt. Nothing on screen says so, and the pill still inverts to `Counting` when
> Redis returns. The recovery bounds the loss to seconds; it does not make a screen honest.

**Every row below was run, both columns.** The counts column: a real Redis stopped and
restarted under the shipped `SessionGatedSink`, `AssignmentListener`, `EventCommitter` and
`SessionManager`, against a real migrated Postgres, plus a real
`app.services.session_manager_main` for the automatic-start row. The **What you see** column:
the real screens loaded in Chromium against the real API, with **only Redis changed** between
readings — so the sentences below are copied off a rendered page, not traced through the
render path.

| What was happening when Redis went down | What the counts do | What you see |
|---|---|---|
| **a load already open** | **counted, and durable.** The worker read this load's id from the *database* when it started (`AssignmentListener.current`, `camera_worker.py:554-584`) and still holds it. Counts go straight to Postgres and do not pass through Redis | the load's figure keeps climbing when you reload the page, and the pill beside it reads `Last count N ago` rather than a beating `Counting`. The live card still says `No picture — the count is still being kept`, and here that is **true**. Every camera tile says Offline anyway — that part is the liveness read, not the counting |
| **a truck arrives, and the load starts automatically** | **not counted.** The session manager decides a load has started from camera observations, and those travel over Redis too — so no load is opened at all. Run: with Redis stopped, `session_manager_main` opened no session row in either of the two failure modes above | **the bay's row does not say `waiting for a truck`.** It says `The camera that counts here is not sending. Open it to see what it says.`, the pill beside it reads `Offline`, and `Start a load` is **greyed out** with that same sentence as its hover text. `waiting for a truck` is what the row says when Redis is **up** and no truck is there. So the sentence you actually get is §3.7's third row — and here it is about Redis, with a camera that is perfectly fine |
| **a truck arrives and somebody presses `Start a load`** (reachable only as described under the table) | **not counted.** The load row is written to the database and reads ACTIVE — run through the real API with Redis stopped: `HTTP 201`, `status ACTIVE`, `loaded_count 0` — but the message telling the workers about it is lost, and `_announce_assignment` swallows the failure by design (`sessions.py:440-454`). Every sack is computed and discarded | the load appears and **stays at `0 sacks so far`** (`0 sacks on the truck` on the live card). This is the dangerous one: the screen shows a running load and a plausible-looking zero. The pill reads `No count yet` **while Redis is down** and something else entirely once it is back — see the two tells below |
| **a load ends during the outage** | **nothing wrong is recorded.** The worker keeps the closed load's id, and the commit choke point refuses a finalised session (`refused`, `backend/app/services/events.py:210-246`). The counts are lost, not misfiled — and each one raises an alert row | the finished load keeps the figure it had. The alert rows are internal only (§5) |
| **a load that started before and ends after** | **counted throughout** | nothing unusual once Redis is back |

**How the third row is reached, since the button is greyed.** Once any screen has re-read
`/api/cameras` with Redis down, `Start a load` is disabled — measured in a browser (§7).
Three ways in remain,
and they are the ones to ask about:

- **a blink shorter than a page's own reads.** The button is drawn from the camera list the
  page already has, so a Redis outage of a few seconds leaves a live button on a stale list.
  Press it and the load is created (the database write does not need Redis) while the
  announcement is lost. This is the common case at a mill: Redis restarting under a config
  change, not Redis dying;
- **a page open since before the outage** that has not refetched yet — same thing, longer
  window;
- **the API**, which never greys anything: `POST /api/areas/{id}/loads` and
  `POST /api/sessions/start` answer `201` throughout.

**How to tell, on screen — and what each tell does when the outage ends.** Read on one
shadowed load with only Redis changed between the two columns (§7 — the reviewer's readings,
not re-run here):

| | Redis **down** | Redis **back**, same load, still shadowed |
|---|---|---|
| the bay's row | `started HH:MM · 0 sacks so far` | unchanged — `0 sacks so far`, and now **the only tell left** |
| the pill beside the count | `No count yet` | **`Counting`, with a beating dot** — `Counting now` on the live card, also beating |
| the live card | `No picture — the count is still being kept` | the picture area, and no sentence at all |

**The pill inverts the moment Redis comes back, and everything under *What to do* below
happens after that.** `CountingPill.tsx:53` returns the live pill on the socket's state alone
and never looks at `lastCountAt`, so a load that has counted nothing all morning reads
`Counting` as soon as the socket reopens. **Once Redis is back, the pill is not a tell — the
figure is.** Before Redis is back, `No count yet` is worth reading, and note it is the same
words a load that genuinely has not started loading yet shows (`CountingPill.tsx:64`).

**`No picture — the count is still being kept` (`LiveLoadCard.tsx:47`) is a false reassurance
in exactly this case.** It appears whenever the camera reads Offline, which a Redis outage
guarantees. On a load that was already open it is true. On a load that started during the
outage the count is *not* being kept, and the product says it is. An earlier version of this
section claimed nothing on screen spoke to this state at all. Something does, and it points
the wrong way.

**Nothing else says it.** The on-video "count not durable" warning is deliberately
suppressed while a worker holds no load — `_count_contradicts_states` returns false whenever
the sink is not committing (`backend/app/vision/overlay.py:452`) — and a `shadow` commit
raises no alert, because that status also means *a second camera declining by design*, which
is normal. This gap is filed as **[SAC-92](https://sharpmindlabs.atlassian.net/browse/SAC-92)**;
until it is closed, the figure itself is the whole of what the product will tell you.

**Which rows actually need you to do something.** Three of the five do not:

| Row | What it needs once Redis is back |
|---|---|
| a load already open | **nothing.** It counted throughout. Do not restart anything over it — that is what would break it |
| a load spanning the outage | **nothing** |
| a truck arrives and the load starts **automatically** | **nothing but the paperwork.** No load was ever opened, so there is nothing on the system to repair: the session manager resumes on its own, and the next truck it sees opens a load and announces it normally. What is gone is the sacks loaded during the outage, and those are a hand-written figure, not a recovery step. **Do not restart the workers for this row** — there is no load for a worker to adopt |
| a truck arrives and somebody pressed `Start a load` | steps 1, 3 and possibly 4 below. This is the only row with a live load in the wrong state |
| a load ends during the outage | step 1 only. The closed record is already right; the lost counts are a hand-written figure |

**So the steps below are about one row.** Reaching for them when the symptom was actually the
first, second or third row is how a Redis outage that cost nothing becomes one that cost a
count.

**What to do once Redis is back. Read step 2 before running anything.**

1. **Look at any load that was open during the outage.** If its figure is zero or plainly
   short, it did not count and the number is not recoverable — record the truck by hand.
   Do this first, because the figure is the only tell left now that the pill has flipped.

2. **`docker compose restart camera-workers` loses counts. It is not the first thing to
   reach for.** It does make a worker adopt a load it never heard about — and
   **since 1 September 2026 that is no longer the only way**: a worker re-reads the open
   load from the database every few seconds on its own (`AssignmentListener.reconcile`),
   so the sentence that used to be here, *"a worker reads the open load out of the database
   at start-up and never again"*, is no longer true and was the reason this step looked
   unavoidable. It costs this — pinned by a test in this repository, which runs the real pipeline, the
   real tracker, the real counting engine and the real committer against a real database, so
   it fails if the cost ever changes (§7):

   > Eight physical sacks over one load, one worker restart in the middle. Four counted
   > before, four different sacks after. `loaded_count` afterwards: **4**. The four
   > post-restart commits all came back `duplicate`, and each raised a **SYSTEM alert row**.

   **UPDATED, 1 September 2026.** That block used to end by saying no alert rows were raised
   and no screen showed anything. The first half is now false and the second is still true.

   **Rows: yes.** Each lost count raises one SYSTEM alert row, written by
   `EventCommitter._raise_system_alert` (`backend/app/services/events.py`) with the message
   *"suppressed as a duplicate of another sack on the same track (vehicle …, crossing …) — this
   count was not stored"*. One row per lost count, with no rate limit — measured at 2 rows for
   2 lost counts. (`pipeline.py` also raises its own `unexpected-duplicate` alert on this path,
   but that one goes to the worker's `on_alert` callback, which logs and returns without
   writing a row, and it is rate-limited to one per 30 s. The rows you can count are the
   committer's.)

   **Screen: still no.** Those rows reach no alert screen — see §5 — so step 4's grep is still
   the check, and it works with no browser. What the load's own page does show is
   `count_integrity`: the total is marked short there and on the loads table.

   The cause is not the adoption: it is that a fresh worker's tracker starts its track ids at
   1 again (`tracker.py:74`) while the deduplication key is
   `(load, camera, track, type)`, so the first sacks after the restart collide with the first
   sacks before it and are dropped as repeats. And **`docker compose restart camera-workers`
   restarts the supervisor for every camera at every loading point**, so a restart done to
   rescue one shadowed load silently shortens the count on every *other* bay that was
   loading normally — the two rows of the table above that say *counted, and durable*.
   Filed as **[SAC-95](https://sharpmindlabs.atlassian.net/browse/SAC-95)**.

   > **FIXED, 26 August 2026 (SAC-95).** The measurement above is what the code did until
   > this date and is left standing, because it is the evidence the fix was aimed at. A
   > restarted worker now seeds its tracker's id floor past the highest track id already
   > stored for that load and camera, so the ids no longer collide with the deduplication
   > key and the post-restart sacks commit. Re-measured against the real committer: eight
   > physical sacks over one load with a restart in the middle now give `loaded_count` of
   > **8**, and all four post-restart commits return `committed`.
   >
   > **What this changes about the advice below:** step 3's *"do not restart the workers for
   > this row"* was written against a restart that silently halved the count. That cost is
   > gone. A restart still throws away the video continuity and the in-memory state of every
   > load in progress, and it still restarts every camera at every loading point, so
   > finishing the shadowed load and starting a new one remains the gentler move — but it is
   > now a preference, not a rule protecting a count.

3. **Prefer this instead: finish the shadowed load and start a new one.** Measured: with
   Redis back, a worker that was running through the outage picks up the new load's
   assignment on its own — its subscription re-establishes itself within a few polls of Redis
   returning, and the frame loop polls several times a second, so it is back long before
   anybody can press a button. No restart, and the new load has a new id, so there is no
   track-id collision to lose counts to. The cost is one truck across two records, which is
   visible on the Loads screen instead of silent. That is the trade: a split record you can
   see, against a short count you cannot.

   One caveat from the same measurement: a message published in the first instants after
   Redis returns, before that reconnect completes, is still lost. If the new load also sits
   at zero, wait a few seconds and end-and-restart it once more before concluding anything.

4. **~~A restart *is* required for one case: a worker that was started while Redis was down.~~
   OBSOLETE since 1 September 2026 — see the SAC-92 note above. The diagnosis below is still
   right and the tell is still worth knowing, but the worker now recovers from the database
   on its own and does not need the restart.**
   `AssignmentListener.__init__` subscribes once and, on failure, gives up permanently
   (`camera_worker.py:546-552`) — measured: such a worker's `poll()` returns nothing for ever,
   even hours after Redis is healthy. Step 3 will not reach it. Tell them apart with
   `docker compose logs camera-workers | grep camera_worker_started` (§4.3): a
   `camera_worker_started` timestamp inside the outage window is a worker that needs the
   restart.

   **If you restart anyway** — and after the SAC-92 fix there is no case that requires it,
   so this is now only for an unrelated reason — do it **while no other bay is loading** if
   you possibly can, and then **check for the loss** rather than assuming there was none:

   ```
   docker compose logs --tail=200 camera-workers | grep "count not stored"
   ```

   One line per sack that was computed and dropped, each naming its track. If that grep is
   empty, the restart cost nothing. If it is not, the loads it names are short by the number
   of lines and must be recorded by hand. Nothing on any screen will tell you this.

5. **Then check the load's page.** If the load re-opened around a truck that was already
   half loaded, it will carry `This truck already had sacks on it when the load started, so
   they are not in this count.` (`frontend/src/components/Caveats.tsx:27-28`) — which is the
   product telling you the figure is *sacks loaded from now on*, not sacks on the truck.

**Restarting is not the safe move here, and it is not the safe move in §3.9(b) or §3.12
either.** What is different about this section is only that *doing nothing* also loses
counts: those two are about a screen that has gone quiet over a count that is landing, and
this is a count that is not landing at all. Step 3 is how you fix that without paying step
2's price.

---

#### (c) A sentence naming something that is not the camera

Instead of `Camera Offline` you may get one of these, and it **replaces** the offline
sentence rather than sitting under it — because "Camera Offline" would be a false claim
about a camera sitting there perfectly reachable
(`backend/app/vision/camera_worker.py:1085-1123`):

| The sentence names | What it means | The fix |
|---|---|---|
| a missing detector file, and where it looked | the worker has no model to run | install or register a detector; the sentence names the paths it checked |
| `config.yaml` and a key in it | the configuration is invalid, so no worker will start | fix that key — see below, this one is worth knowing about |
| `This camera is not being watched because the counting system's database is not answering. Nothing is wrong with the camera. The system needs restarting, or its database does.` | Postgres | restart the database, or the stack |
| `This camera stopped because of a fault in the counting system, not in the camera: …` plus a log line to search for | an unrecognised fault | collect it and go to §6 |

All four end with `This camera has stopped counting until that is fixed.`
(`camera_worker.py:1082`).

**The `config.yaml` one is worth a paragraph, because it takes down everything at once and
looks like total failure.** A configuration file containing a key the running build does not
know about stops **every** backend service, deliberately, rather than silently ignoring it.
Observed on this host while writing this document — the api, session-manager, camera-workers
and upload-worker containers all restarting, with:

```
app.core.settings.SettingsError: config invalid (/srv/config/config.yaml):
2 validation errors for FileConfig
pipeline.max_sack_bed_width_frac
  Extra inputs are not permitted [type=extra_forbidden, ...]
fsm.exit_continuity_iou
  Extra inputs are not permitted [type=extra_forbidden, ...]
```

**Since 1 September 2026 ([SAC-97](https://sharpmindlabs.atlassian.net/browse/SAC-97)) the
first line reads differently** — the wording above is what an older build prints, and it is
kept because that is the build you are most likely to be looking at when this happens. A
current build says:

```
config has keys this build does not know (/srv/config/config.yaml).
Unknown to this build: pipeline.max_sack_bed_width_frac, fsm.exit_continuity_iou
```

…followed by the three possibilities and the action each needs. The old wording named a file
and a path and nothing else, so the action it invited was editing that file — which in the
case below would have deleted two keys the code needs.

Both keys are valid in the current source. The **running images were older than the
configuration file** — somebody updated the config and did not rebuild. **Note that an
unknown-key error (pydantic's `extra_forbidden`) does not by itself mean the image is the
stale one:** a key REMOVED by an upgrade produces the identical error with the config as the
stale half, and then deleting it is right. The message now spells out both; check the list against the config
that ships with the build you mean to run. If every camera is
Offline *and* every screen says it could not be read, this is a strong candidate: §4.3, and
[`docs/LOCAL-SETUP.md`](LOCAL-SETUP.md) §10 under `SettingsError: config invalid`.

---

#### (d) `Waiting for the camera to start — no video yet`

(`health.py:54`.) Shown **instead of** `Camera Offline`.

**This is not an outage**, and the sentence exists specifically to stop you hunting a
network fault. The stream server answered; **nothing is publishing to it**.

**What it can be:** the relay is not running (a pushed camera —
[`ops/first-camera.md`](../ops/first-camera.md) §0b); or, for a phone, *Start server* has
not been pressed in the IP Webcam app.

**How to tell them apart.** Was this camera set up as a relayed/pushed camera or a direct
one? A direct camera should never show this.

**The fix.** Start the publisher. **Do not go looking at the network.**

---

### 3.6 "There is a picture, and a sentence under it"

A camera can be sending a perfectly good picture and still be worth acting on. These
sentences appear **with** a live picture and a green `Live` dot, which is exactly why they
are easy to miss.

| The sentence | What it means | What to do |
|---|---|---|
| `Poor Camera View — Counting Accuracy May Be Affected` (`health.py:47`) | the lens is blocked, the picture is blurred or dark, **or the camera has been knocked** | look at the lens. **If it was knocked, redraw the calibration** — on a line-counted camera that is **Redraw the counting line** on its own page (§5); on a bed-counted one it is a fresh `PUT`. The old geometry no longer lines up with the picture, and every count against it is suspect. This is the one on this list that quietly invalidates the setup |
| `Below recommended quality — accuracy not warranted` (`health.py:48`) | the stream is below the quality floor, or its frame rate cannot be measured at all | nothing, unless you want the accuracy claim. It still counts. A phone camera **always** shows this, because MJPEG has no readable frame rate |
| `Analysing at N fps — only M looks per sack, counts may be low (needs 4 fps)` | too slow to follow a dropping sack | §3.4 |
| `N cameras share this host — together they are analysed at about X fps, and N cameras need Y fps (4 each) to count reliably. Run fewer cameras on this host, or give it more cores or a GPU` | the other cameras on this host are why this one is slow: all the host's cameras together are analysed at less than the floor times their number. The same sentence is on every camera of the host | fewer cameras on this host, or more cores or a GPU — §3.4 |
| `The camera stopped sending — trying again` (`frontend/src/components/CameraPicture.tsx:57`) | the picture dropped and the browser is retrying, every 10 s | nothing. It does retry. If it does not come back, §3.5 |

**More than one can be true at once, and they stack.** A camera can be poor-view *and*
below the floor *and* slow, and you will see three sentences. Each is a separate fact with
its own fix.

---

### 3.7 "`Start a load` is greyed out"

**What it means.** The dashboard names which of three things is wrong, both on the row and
on the button's hover text (`frontend/src/yard.ts:64-72`, rendered at
`frontend/src/pages/Dashboard.tsx:247` and `:267`). Read it — the three have three
different fixes and often three different people.

| The sentence | The fix |
|---|---|
| `No camera is attached to this loading point yet. Add one in Settings.` | add a camera to that loading point |
| `No camera here is set to count sacks. Open a camera and press “Count sacks on this camera”.` | a camera is there and is only watching. Turn counting on |
| `The camera that counts here is not sending. Open it to see what it says.` | §3.5 — **and read §3.5(b) before you touch the camera** |

On a camera's own page there is no equivalent sentence any more (2026-08-31): the page
simply offers no way to start a load while the camera is not connected. Probe it
(`POST /api/cameras/<id>/test`) to find out why.

**The third sentence has a second cause, and the sentence cannot tell you which.** A Redis
outage makes **every** camera read Offline while the cameras and their workers are perfectly
healthy (§3.5(b)), and this row is what the dashboard then says about each of them. Measured
in a browser with only Redis changed (§7 — the reviewer's readings): Redis up → the row reads
`waiting for a truck` with `Start a load` enabled; Redis stopped → this sentence, the pill on
`Offline`, and the button greyed. **So: if it says this on one bay, go and look at that camera. If it says this on
every bay at once, do not — go to §3.5(b), because a truck may be being loaded uncounted
while you probe a camera that is fine.**

**One catch on a single-camera bed.** Pressing `Stop counting on this camera` where it is
the only counting camera at that point is refused with a toast: `This is the only camera
counting here — another one has to count first` (`CameraDetail.tsx:443`). That is
deliberate: it stops you turning a loading point into one that counts nothing.

---

### 3.8 "I have several cameras and only some of them work"

**What it means.** Cameras are independent processes, so this is normal — and it is
diagnostic. Whatever is wrong is specific to the ones that are failing, and the ones that
work have already ruled out everything shared.

**Do this in order. Each step eliminates a whole class.**

**Step 1 — is it all of them or some of them?** Look at `/cameras`. If **every** tile is
Offline, it is not the cameras: go to §3.5(b) and §3.5(c) — Redis, the database, or a
configuration file that stops every service. If **some** tiles are healthy, the shared
infrastructure is fine and you have per-camera faults.

**Step 2 — group the failing ones by what their sentence says.** Not by make, not by
location. Cameras sharing a sentence share a fix, and §3.1 and §3.5 say which. Four cameras
with four different sentences is four jobs, and the tiles have already sorted them for you.

**Step 3 — group by how they reach the server.** Split the failing cameras into:

- **direct on the LAN** — the server opens them itself. A failure here is address, port,
  path, credentials or power;
- **pushed through the relay** — something else opens the camera and publishes to the
  server. A failure here is usually **the relay**, not the camera, and it shows as `Waiting
  for the camera to start — no video yet` rather than as Offline (§3.5(d)).

If every direct camera works and every relayed camera does not, the relay is the fault and
no camera needs touching.

**Step 4 — check whether they are simply starving each other.** If the "failing" cameras are
not failing but *counting low*, and their `Analysing at …` sentence is up, this is throughput
and not connectivity: §3.4. Under that sentence sits one more, the same on every camera of
the host, saying how many share it and what they together need — which is the answer to
"which camera caused it": none of them on its own. **Adding a camera makes every other camera
slower.** Two cameras on a 4 vCPU box is already below what this system needs.

**Step 5 — only then look at the make.** Make matters for exactly one thing: the RTSP
address, meaning the port and the stream path.
[`ops/camera-brands.md`](../ops/camera-brands.md) is the by-make table, and the camera's own
web page under **Setting → Network → Port** beats the table every time. There is no other
per-make behaviour anywhere in this system.

**Finding several cameras on a network.** `ops/find-camera.sh` (macOS/Linux) and
`ops/find-camera.ps1` (Windows) sweep a subnet and report the address of **one** camera,
identified by the hardware address you pass in.

> **`NOT VERIFIED: these scripts do not list every device on a subnet.`** Read as shipped
> on `main`, both take a MAC and print one address; there is no all-devices mode, and both
> carry a hard-coded default MAC that is not yours. On a site with several cameras, run them
> once per camera with that camera's own MAC.

```bash
# macOS / Linux — once per camera
./ops/find-camera.sh --mac 02:00:5e:10:00:01 --subnet 192.168.1
./ops/find-camera.sh --mac 02:00:5e:10:00:02 --subnet 192.168.1
```

```powershell
# Windows — once per camera
.\ops\find-camera.ps1 -Mac 02-00-5e-10-00-01 -Subnet 192.168.1
.\ops\find-camera.ps1 -Mac 02-00-5e-10-00-02 -Subnet 192.168.1
```

Note the separator: **Windows `arp -a` prints MAC addresses with dashes** where macOS and
Linux print colons. `find-camera.sh` normalises either, so write down whichever your machine
showed you.

**The real fix for a multi-camera site is a static address in each camera** — *Setting →
Network → TCP/IP → Mode Static*. A camera left on DHCP moves, and on a site with several
cameras a moved address is indistinguishable from a dead camera. See §3.10.

---

### 3.9 "The page will not load at all"

**Three different situations. Tell them apart before doing anything.**

#### (a) The browser shows nothing — a connection error, not the product

The web server itself is not answering. Check the address is right, then §4.3.

#### (b) The page loads, the rail and the headings are there, and every panel says it could not be read

This is the common one, and it means the front end is fine and **the API is not**. Each
panel says so in its own words — for example `The cameras could not be read: <reason>` with
a **Try again** button (`frontend/src/pages/CameraDetail.tsx:136`, `:152`), and `The loads
could not be read: <reason>` (`frontend/src/components/LoadTable.tsx:55` via
`frontend/src/components/ui.tsx:242`).

**Read the `<reason>` — it is the diagnosis:**

| The reason reads | What it means |
|---|---|
| `502 Bad Gateway` | the web server is up and **the API process is not**. Verified on this host: `GET /api/health` answered `HTTP/1.1 502 Bad Gateway` from nginx while the dashboard itself answered `200` |
| `500 Internal Server Error` | the API is running and something behind it failed — most often the database |
| `this screen cannot reach the counting system. Counting itself may well be running — the cameras record straight to the database and do not go through this screen. If the system was just restarted, wait a moment and try again; otherwise it needs starting.` | nothing answered at all. This is `NO_RESPONSE_MESSAGE`, `frontend/src/api/client.ts:414-417` |

**That third message is the important one, and the second half of it is not obvious: the
counting is probably still running.** The cameras write straight to the database and do not
pass through this screen. A blank dashboard during a load does **not** mean the count has
been lost — and restarting things is the way to actually lose it.

**That holds for the API being down, which is what this section is about.** It does not hold
for the message bus being down, because that is what tells a worker which load to count into:
see §3.5(b) — and note that its recovery is *finish the load and start a new one*, not a
restart, because a camera-worker restart loses counts of its own
([SAC-95](https://sharpmindlabs.atlassian.net/browse/SAC-95)). If you cannot reach any screen
you cannot tell the two apart — `docker compose ps` (§4.3) can, and the `redis` container is
the one to look at first.

#### (c) `That screen does not exist.`

(`frontend/src/App.tsx:110`.) A bad URL. The product has five screens: `/`, `/cameras`,
`/loads`, `/settings`, and a camera's or a load's own page.

**How to tell (a) from (b):** if you can see the left rail and the headings, it is (b).

**The fix for (b):** §4.3, then §3.5(c) — a configuration file that stops every service
produces exactly this, and so does a database that is not answering.

---

### 3.10 "It worked yesterday and does not today"

**What it means.** Something moved. Almost always one of five things, and they are quick to
separate.

| What moved | How it shows | How to confirm | The fix |
|---|---|---|---|
| **the camera's address** (its DHCP lease changed) | `Camera Offline`; the probe says *nothing answered* | find the camera again by its hardware address (§3.8) and compare against the address shown on its page — since 2026-09-01 that field shows the address with the **credential redacted** — usually host, port and path intact (`rtsp://…@10.0.0.5:554/ch1`), so it is safe to read out and to paste into a ticket ([SAC-96](https://sharpmindlabs.atlassian.net/browse/SAC-96)). The stored address still carries the password; only the response does not | correct the address, then **set a static address in the camera** so it cannot happen again |
| **the camera's password** (rotated) | the probe says *something is listening and would not give up a picture* | `ffprobe` the URL (§4.1) — a `401` names it | update the address with the new password, percent-encoded (§3.1c) |
| **a service stopped** | every camera Offline, or `No worker is processing this camera` | §4.3 | start it |
| **the configuration, or the images** | every screen says it could not be read | §3.5(c) | rebuild — or revert the config key, with the caveat below |
| **the camera was knocked** | a picture, and `Poor Camera View — Counting Accuracy May Be Affected` | compare the picture with where it used to point | re-aim it **and redraw the calibration** — **Redraw the counting line** on a line-counted camera, a fresh `PUT` on a bed-counted one. This is the case that quietly invalidates every count until the geometry is redone |

**The caveat on "revert the config key".** §3.5(c) is this host's own state:
`config/config.yaml` carries `pipeline.max_sack_bed_width_frac` and
`fsm.exit_continuity_iou`, and the running images predate both. Deleting the two keys does
get those images booting again, and while they are what is running it is
**behaviour-neutral** — the shipped values, `0.80` and `0.01`, are exactly the defaults
those builds already use (`counting_fsm.py:342` and `:275`). Nothing is quietly switched
off, and an earlier draft of this section said otherwise.

**The hazard runs the other way.** Both keys are **required, with no default, by design**
(`settings.py:74` and `:95`, where the comments say why: a key that changes the number a
mill acts on has to stop a process rather than be guessed at). So a config edited to suit
the stale images makes the next **rebuilt** image refuse to start, naming both keys —
`config invalid (…): 2 validation errors … Field required`. Verified in this pass by loading
the shipped config with both keys removed.

So deleting them is a **temporary accommodation to an old image, not a fix.** It fails
loudly rather than silently, which is the good news — but it fails *after* the rebuild
everybody expects to put things right. Prefer the rebuild. If you delete them to get
counting back today, write down that you did, because the next deploy will not boot until
they are restored.

**Two more, for when nothing was touched at all:**

- **you added a camera yesterday.** Every camera is now slower. Check the tiles for
  `Analysing at …` — §3.4;
- **the disk filled up.** Uploads stop. `Storage is full — uploads are stopped until space
  is freed. Counting continues.` (`backend/app/api/routers/uploads.py:50`).
  **`NOT VERIFIED: no screen in frontend/src/ reads GET /api/storage.`** You will meet that
  sentence only through the API (§4.4), never on a screen — and **do not read its second
  half as a promise about your counts.** §3.11(a) says why.

**One thing that is *not* a cause.** A change you saved to a camera takes up to **30
seconds** to reach that camera's process (§1.1c). If you fixed something a moment ago and
nothing has changed yet, wait.

---

### 3.11 "I uploaded a video and got nothing back"

**Read this first. `NOT VERIFIED: there is no upload screen.`**
`frontend/src/App.tsx:99-114` routes five screens and none of them is uploads, and nothing
in `frontend/src/` posts to `/api/uploads` except the client function itself. **Uploading is
an API operation**, so everything below is about the response to a request you made with
`curl` or a similar tool, not about something on a screen.

**What it means.** Either the upload was refused, or it was accepted and the analysis
produced nothing.

#### (a) It was refused

The response body carries the sentence. These are the exact strings
(`backend/app/api/routers/uploads.py:42-50`):

| Status | The sentence | What to do |
|---|---|---|
| 422 | `Unsupported format — allowed: MP4, MKV, AVI, MOV (H.264/H.265)` | convert it |
| 422 | `File is corrupt or unreadable` | the file itself — re-export it |
| 422 | `No video stream found` | the container has no video track. Deliberately a different message from the one above, because the two send you to different places |
| 413 | `File exceeds the 2 GB limit` | split it |
| 422 | `Video resolution …x… exceeds the …x… limit.` — with the measurement in it | re-encode smaller |
| 429 | `Too many uploads are already being processed. Wait for one to finish.` | wait |
| 507 | `Storage is full — uploads are stopped until space is freed. Counting continues.` | free space. **Do not read `Counting continues.` as a guarantee — see below** |
| 422 | `That camera does not exist. Pick one from the list, or leave it unset.` | fix the camera id |

**About the 507's second sentence, `Counting continues.`** It is the product's own wording and
is quoted here as such, but it is a narrower claim than it reads, in two ways:

- **what is measured is one directory.** `storage_verdict` calls
  `shutil.disk_usage(media_root)` and nothing else (`backend/app/services/retention.py:191-207`).
  It says nothing about the volume Postgres writes to, and Postgres is where a count actually
  lands. On the shipped `docker-compose.yml` the media bind mount and the `pgdata` volume sit
  on the **same host filesystem**, so a disk 95% full by this measurement is 95% full for the
  database as well;
- **nothing acts on the recording half of the verdict.** `stop_recording` is set on the
  verdict and has no consumer anywhere in `backend/app/` — grep it. Neither does
  `recording_policy` reach the vision path. So "new recording … are stopped" describes an
  intent, not a mechanism.

What *is* certain: uploads are refused, with this sentence. What counting does depends on
whether the database can still write, and a count that cannot be written comes back `failed`,
raises an alert row, and **reaches no screen** (§5). So a full disk is the same shape of
defect as §3.5(b) — a number that may be quietly short with nothing saying so — and the fix
is the same either way: free space, then reconcile any load that was running against the
paperwork.

#### (b) It was accepted and the count came back zero

This is §3.3, and it is the same nine states — but the wording is about a *file* rather than
a load, and it tells you to put the file through again once you have traced the bed. Open
the resulting load's page at `/loads/<id>` and read the sentence under the figure.

**Attribute the upload to a camera.** A file with no camera named has no traced bed to count
against, and its zero says exactly that:

> `No sacks were counted on this video: this file was not attributed to a camera, so nothing
> said which part of the picture is the truck bed, and no whole truck was ever in shot for
> the system to work that out on its own, so there was nowhere for a sack to be counted
> onto. Sacks were in the picture on 1,770 of the 1,775 frames looked at, so this count of
> nothing is about the truck bed and not about the video. Say which camera this footage came
> from, then draw the counting line on that camera's page, and put the file through again.`

#### (c) The analysis failed

The upload row carries an error — `Analysis failed: …`, or `The uploaded file is no longer
on disk.` (`backend/app/services/uploads.py:284`). Both are API-only, and the first is a raw
fault with no direction in it. Collect it and go to §6.

---

### 3.12 "The count on screen has stopped moving"

**What it means.** Distinguish *the count has stopped* from *the screen has stopped hearing
about it*. The product tells you which, deliberately.

**Look at the pill beside the count** (`frontend/src/components/CountingPill.tsx`):

| The pill says | What it means |
|---|---|
| `Counting`, with a beating dot | **the live socket is open.** That is all it means — see the warning under this table. On the live card the same pill reads `Counting now` |
| `Last count 4 min ago` | **the live feed is not delivering.** The number on screen is the last one that really happened, and it is four minutes old. `format.ts:55` renders minutes as `N min`, so the pill reads `4 min` and not `4m` |
| `No count yet` | **not connected either**, and nothing has been counted on this load yet. Same branch as the row above — `CountingPill.tsx:53` returns the beating pill whenever the socket is open, so this text can only appear when it is not. On a load that has been running for a while, this is §3.5(b) |

Lines: `CountingPill.tsx:53` (the beating pill) and `:64` (the other two).

**`Counting` is a statement about the socket, not about the count.** `CountingPill.tsx:53`
returns the live pill on socket state alone and never looks at `lastCountAt`, so a load that
has counted nothing for an hour reads `Counting`, with a beating dot, the moment the socket
is up. Measured by the reviewer of this change (§7): one load at `loaded_count 0` and `last_count_at` null showed
`No count yet` with Redis stopped and `Counting` / `Counting now`, beating, with Redis back
— nothing about the load changed in between. **A beating pill is never evidence that
counting is happening. The figure beside it is.**

**`Last count N ago` is the honest state, not a fault in itself.** The count is not being
contradicted; it has stopped being *current*. What it can be:

1. the live message bus is down. **For a load that was already open, counting continues and
   is durable** — it goes straight to the database, not through this screen. Reload the page
   and the figure will be right. **For a load that started after the bus went down, it does
   not** — and this pill shows that only while the bus is still down. Once it is back the
   pill flips to `Counting` over the same uncounted load, and the figure is the only tell
   left: §3.5(b);
2. the API is unreachable — §3.9;
3. genuinely nothing has been counted for four minutes, and the feed is fine.

**How to tell (1)/(2) from (3):** reload the page. If the figure jumps, the feed was stale.
If it does not, either nothing *has been* counted or nothing *is being* counted, and those are
different: a load whose figure has been stuck at zero since it opened is §3.5(b), not this
section.

**Do not restart anything to fix a stale feed** — over a load whose figure moves on reload,
the counting is the part that is working, and a restart is what would break it.

**A load whose figure has never moved at all is a different problem, and restarting is still
not the first move.** That is §3.5(b): the remedy there is to finish the load and start a new
one, which a running worker picks up without a restart. A camera-worker restart is measured
to lose counts on every load that *was* counting — 8 physical sacks recorded as 4, silently
([SAC-95](https://sharpmindlabs.atlassian.net/browse/SAC-95)) — so it belongs in the one case
§3.5(b) step 4 names, with the check it gives, and not here — noting that step 4's restart
itself became obsolete on 1 September 2026 (SAC-92), so what survives there is the check, not
the remedy
([SAC-92](https://sharpmindlabs.atlassian.net/browse/SAC-92)).

---

### 3.13 "Two cameras on one truck report different numbers"

**What it means.** This is the cross-check doing its job, and it is not double counting.

- each counting camera keeps **its own tally**;
- **the load's figure is never the sum.** Where the two cameras' crossings could be matched
  to each other it is each distinct sack counted once (rank 2, FS-507 — §3.14); where they
  could not, it is the highest of the tallies (rank 3), on the argument that a camera
  undercounts when a sack passes behind a worker and does not invent a sack that was never
  carried;
- the lower figure is shown anyway, with the gap named
  (`frontend/src/components/PerCamera.tsx:46`, `:51`, from the server's sentence in
  `backend/app/services/counts.py:239-310`):

  **RETIRED 2026-09-06 (SAC-119).** This read *"the load's figure is the highest of them,
  never the sum"*, which stopped being true for a matched two-camera load when SAC-117 made
  the reconciliation rank 2. The two citations beside it were stale in the same pass:
  `PerCamera.tsx:67` pointed past the end of a file this ticket measured at 66 lines (it has
  since grown, which is why no length is quoted in §1.5), and `counts.py:224-241` names
  the tail of `resolve_load_count` rather than `_consolidate`, which builds the sentence
  quoted below and now sits at `:239-310`.

> `12 apart. Using the higher: a camera misses a sack, it does not invent one.`

or, when they match:

> `Both cameras counted 340 — they agree.`

(That reads `All 3 cameras counted 340 — they agree.` with three or more.)

**A widening gap over days is how a mill learns a camera needs moving.** One load 12 apart
is ordinary. The same pair drifting further apart every day is a camera whose view has
degraded — check it for `Poor Camera View` and for `Analysing at …`, and consider re-aiming
it.

**If you are reading the database directly, be careful here.** Two cameras each write their
own `+1` for one physical sack, and the resolution to a single figure happens when the
figure is *read*. Every screen shows the resolved figure; the raw event total is not the
number of sacks on the truck.

### 3.14 "The count reads about double, on a bay with two cameras"

**What it means.** Two cameras on one bay have their counts *reconciled*: a crossing both
cameras saw inside `pipeline.reconcile_window_s` (ships at **0.5 s**) is one sack, and a
crossing only one camera saw is still one sack. That works while the two cameras stamp the
same physical sack within that half-second of each other. Past it, nothing pairs, every
crossing counts separately, and the figure is **exactly twice** the truth.

Measured, 40 sacks both cameras saw, camera 2 running a constant amount behind:

| constant skew | reported | what happened |
|---|---|---|
| 0.5 s | 40 | 40 corroborated, 0 single — exactly right |
| 0.6 s | 80 | 0 corroborated, 80 single — exactly double |

It is a cliff, not a slope: there is no "slightly out of step" reading between those two
rows. So a bay whose figure reads roughly double, consistently, load after load, is the
symptom to match here — not a bay whose figure is 5% high.

**Nothing in the product detects this, and §5 records that.** It cannot be inferred from
the counts themselves: two cameras that share no crossings look identical whether one is
running late or each is simply seeing the sacks the other missed
(`backend/app/services/reconcile.py`, the SAC-118 block, has the measurement that proves
it). The skew is measurable directly instead, from outside the counting path.

**The check, on each host running a camera worker:**

```
chronyc tracking | grep -i 'system time'
```

Read the **offset**, on both hosts, and compare them to each other rather than to zero.
Two hosts each within ~0.1 s of true time are at most 0.2 s apart, which is inside the
window and cannot cause this. For the cliff you need the two offsets to differ by **more
than the window itself — more than 0.5 s.** Measured, 40 sacks both cameras saw: a 0.25 s
and a 0.30 s skew both reconcile to 40 of 40 correctly, and 0.51 s reports 80. An earlier
version of this section named a quarter of a second instead, which would send you chasing a
clock difference that provably cannot produce the symptom — measured above.

If the offsets are fine, the skew is downstream of the clock — check stream buffering
(`ops/mediamtx.template.yml`, rendered to `mediamtx.yml` on the host) and then host load, since a host that cannot keep up delivers frames
late and the analysis rate falls with it. `Analysing at …` on each camera card is the
second reading to take: a pair where one camera reads 5 fps and the other 1.5 fps is a
pair whose crossings cannot land in the same half-second window.

**While it is happening, the load's figure is wrong and there is no safe correction to
apply on the screen.** Halving it by hand is not right either — the doubling is only exact
when both cameras saw every sack, and neither does. Fix the skew, then re-run the affected
period from the NVR if the footage is still in retention.

---

## 4. Commands, in all three forms

None of these is hard-coded to one operating system. Where a flag differs, both forms are
given — and one of them differs by three orders of magnitude, which is why this section
exists at all.

### 4.1 Prove the camera's address, from the machine the server runs on

The single most useful command in the document, because it settles whose fault it is (§4.5).

```bash
# macOS / Linux
ffprobe -rtsp_transport tcp -v error \
        -show_entries stream=codec_name,width,height,avg_frame_rate \
        -of default=nw=1 "rtsp://USER:PASS@198.51.100.20:554/YOUR/PATH"
```

```powershell
# Windows PowerShell — same tool, backtick continuation
ffprobe -rtsp_transport tcp -v error `
        -show_entries stream=codec_name,width,height,avg_frame_rate `
        -of default=nw=1 "rtsp://USER:PASS@198.51.100.20:554/YOUR/PATH"
```

Percent-encode punctuation in the password first — `/ ? #` **must** be encoded or the URL
will not parse at all (§3.1c).

### 4.2 Is anything at that address at all

```bash
# Linux — -W is in SECONDS
ping -c 1 -W 1 198.51.100.20

# macOS — -W is in MILLISECONDS. Same flag letter, three orders of magnitude apart: the
# Linux value here asks macOS to wait one millisecond and finds nothing, and the macOS
# value on Linux asks it to wait 300 seconds per address.
ping -c 1 -W 300 198.51.100.20
```

```powershell
# Windows — different flags again: -n is the count, -w the timeout in milliseconds
ping -n 1 -w 300 198.51.100.20
```

**A camera that never answers a ping may still be perfectly alive** — some firmware ignores
ICMP entirely and still serves RTSP happily. Use §4.1 as the real test; a failed ping proves
nothing on its own.

Reading the address table, when you need to match a camera to an address:

```bash
# Linux
ip neigh show

# macOS — there is no `ip` command on macOS at all. This is the single most common reason
# a Linux-written instruction fails on a Mac.
arp -an
```

```powershell
# Windows — prints MAC addresses with DASHES where macOS and Linux print colons
arp -a
```

### 4.3 Is the system itself running

Run from the directory that holds `docker-compose.yml`.

```bash
# macOS / Linux / Windows — identical
docker compose ps
docker compose logs --tail=100 api
docker compose logs --tail=100 camera-workers
docker compose logs --tail=100 session-manager
```

The service names are `api`, `camera-workers`, `session-manager`, `upload-worker`,
`postgres`, `redis`, `minio` and `frontend`. A service showing `Restarting` is crash-looping,
and its log names why — a configuration key the running build does not know about
crash-loops **every** backend service on purpose (§3.5(c)).

**`healthy` on a container is not `working` on the product, and this is the trap in §4.3
rather than an aside.** Each `healthcheck` in `docker-compose.yml` asks its own container one
question about itself. `frontend`'s asks `wget http://127.0.0.1/` — *is the dashboard being
served* — and touches nothing behind it. So a stack whose `api`, `session-manager`,
`camera-workers` and `upload-worker` are all crash-looping still reports `frontend`,
`postgres`, `redis` and `minio` **healthy**, four out of eight green, and the dashboard opens
and looks like a working product.

That is the state this host is in while this is being written: four healthy, four
`Restarting`, tracked as SAC-97 and SAC-90. So:

- **read the `Restarting` column, not the `healthy` ones.** Four green services is the normal
  appearance of a completely dead product;
- **`/api/health` will not tell you either** — it *reports* rather than fails, returning `db`,
  `redis` and a per-worker map as fields, so something is always answered. And no screen calls
  it (§4.4), so nobody sees the fields;
- the one thing that does distinguish them is §3.9(b): a dashboard that loads, with every
  panel saying it could not be read, is the API being gone. A dashboard that will not load at
  all is the `frontend` container or the network.

**Do not** use `docker compose down -v`, and do not remove a volume. `-v` destroys the
database, which is where every count lives.

### 4.4 What the system says about itself

```bash
# macOS / Linux
curl -s http://localhost/api/health
```

```powershell
# Windows PowerShell
curl.exe -s http://localhost/api/health
# or:  Invoke-RestMethod http://localhost/api/health
```

Read the fields, not the status code — this endpoint answers `200` with `"db": false` on
purpose, so that the dashboard can explain the fault rather than fail to load. `db`,
`redis`, `workers` (one entry per service **and one per camera**), and each camera's
`banners`.

**`NOT VERIFIED: nothing in frontend/src/ fetches /api/health.`** Confirmed by grep: the
dashboard reads `/api/cameras`, and `/api/health` is a command-line diagnostic only. It is
the one place `db` and `redis` are reported, which is why §3.5(b) tells you to look at the
containers rather than at a screen.

### 4.5 The one rule that saves the most time

> **If `ffprobe` or VLC on the machine the counting server runs on can open the URL, and
> the dashboard cannot, it is this system.** If `ffprobe` cannot open it either, it is the
> camera, the address or the network — and no amount of retrying in the dashboard changes
> that.

**"The same machine" is load-bearing.** `ffprobe` on your laptop proving a URL says nothing
about whether a server in a data centre can reach it. That is §1.1a, and it is the mistake
that costs the most days.

---

## 5. What the system will not tell you

Honesty about the gaps, so that a number which is quietly wrong is not a mystery. These are
real, and there is mostly nothing to do about them except know they exist. Each is recorded
in [`docs/failure-messages.md`](failure-messages.md).

- **An entire load counted into nowhere** while the message bus is down, because the worker
  never heard which load to count into. `shadow` commits raise no alert and the on-video
  "count not durable" warning is suppressed for exactly this case, so the only tell that
  survives the outage is the load's own figure never leaving zero — the pill beside it says
  `Counting` again the moment the bus is back, and the live card says
  `No picture — the count is still being kept` while it is down, which is the opposite of the
  truth for this load. §3.5(b) has the detail, both tells in both states, and the recovery;
  the defect is [SAC-92](https://sharpmindlabs.atlassian.net/browse/SAC-92). This is the most
  serious entry on this list: every other one is a number wrong by one, and this one is a
  whole truck. **PARTLY FIXED, 1 September 2026 (SAC-92).** A lost `session:assign` now
  recovers on its own within seconds — the manager re-offers one it failed to send, and a
  worker re-reads the open load from the database — so a load that started during the outage
  is no longer lost for its whole duration. What is NOT fixed is the row where the outage
  stops the load being *opened* at all (the session manager's own observations travel over
  the same bus), and none of the screen tells above changed: the pill still inverts to
  `Counting`, and the live card still says the count is being kept. Read §3.5(b)'s FIXED
  block before acting on this entry.
- **Restarting the camera workers over an open load loses counts, silently.** A restarted
  worker adopts the load correctly and then re-issues track ids from 1, which the
  deduplication key reads as repeats. Measured: **8 physical sacks, `loaded_count` 4.**
  **UPDATED, 1 September 2026 — it is no longer silent, and both halves of that changed.**
  Each lost count now raises a **SYSTEM alert row**, written by
  `EventCommitter._raise_system_alert` (`backend/app/services/events.py`): *"suppressed as a
  duplicate of another sack on the same track (vehicle …, crossing …) — this count was not
  stored"*. One per lost count, measured at 2 rows for 2. **Those rows reach no alert screen** —
  see the entry below on a count that failed to be written — so the figure is still wrong by
  half and the `count not stored` line in the `camera-workers` log is still the fastest
  confirmation. What the load's own page does show is `count_integrity`, marking the total
  short. §3.5(b) step 2 has the numbers and step 4 the check;
  [SAC-95](https://sharpmindlabs.atlassian.net/browse/SAC-95). It is on this list because the
  action that causes it is an action this document has to keep recommending for one case.
- **A count that failed to be written** raises an internal alert row, and **no alert screen
  shows it.** The load's own page does say the total is short, and that is where to look.

  This entry has now been wrong in both directions and the second was mine, so it is written
  out carefully. It used to carry a NOT VERIFIED marker saying nothing in `frontend/src/`
  fetched `GET /api/alerts`. That went stale — the endpoint does have a reader now
  (`frontend/src/hooks/useAlerts.ts`) — and on 1 September 2026 I rewrote this entry to say a
  screen reads it and to send an operator to FS-604's unreviewed queue. **That queue has no
  screen.**
  `useUnreviewedAlerts` is exported and called by nothing; the only consumer of the endpoint is
  `useActiveAlerts` in `Dashboard.tsx`, feeding the FS-602 banner strip, which
  `AlertBanners.tsx` says is *deliberately* driven off `active` and not `unreviewed`. And a
  failed count write is written **closed** (`ended_at = started_at`, because the write failed at
  an instant rather than being an ongoing condition), so it can never appear in that strip. FS-604's
  unreviewed set is a database index and an API filter with no screen in front of it.

  **What DOES say so, and there are three places:** the load's own page carries
  `count_integrity` — the server's sentence, verbatim, in red; the loads table carries a
  `total may be short` pill on that row (`Caveats.tsx`); and on a LIVE load the row's raw
  server message is printed beside the camera it belongs to, in the per-camera build-up on the
  same page (`PerCameraBuildUp.tsx`, whose `cameraFault` ranks `CAMERA_OFFLINE` then
  `POOR_VIEW`/`BELOW_FLOOR` and then falls through to *any* remaining code, `SYSTEM`
  included). That third one is worth knowing because it is unformatted — you will see
  *"Event write failed — count unchanged: suppressed as a duplicate…"* verbatim rather than an
  operator sentence — and because it only appears when the row carries a camera id, which an
  upload's rows do not. So the sack was counted, the write failed, the total is low by one, and the
  place that says so is the load, not the Dashboard. Still no operator action beyond a manual
  tally; it is here so a total low by one is not a mystery, and so the next person to find a
  reader for `/api/alerts` does not mistake that for a screen.
- **On a LIVE load, a counting line in the wrong place gives a figure of the wrong sign and
  nothing says so.** Measured on the product owner's own footage: eight sacks carried onto a
  truck and the reported figure is **−1**, because the line's loaded side was marked on the
  ramp the sacks come up rather than on the truck bed, and because the line sits at the height
  a sack rides at on a worker's shoulder so carries cross it and cross straight back and the
  pairs cancel. §3.14 has the symptom and the check. **FIXED, 3 September 2026
  (SAC-134), and left on this list as a correction rather than deleted.** Both paths explain
  themselves now: an uploaded video did already, and a live load does too — the load's page
  carries the sentence and names the calibration screen. The entry used to say the live path
  "does not: it uses the same note mechanism … and this is not wired into it", which was true
  when written. It is wired now, through `camera_worker.LoadCoverage._write_line_note`, and it
  reads only the crossings of the camera whose line is being judged — a load with two cameras
  gets a verdict per camera rather than one pooled from both.
  **What is still true:** the figure itself is not corrected, only explained. A load counted
  on a badly placed line keeps its wrong number until somebody moves the line on the
  calibration screen, which is what the sentence tells them to do.
  [SAC-130](https://sharpmindlabs.atlassian.net/browse/SAC-130),
  [SAC-134](https://sharpmindlabs.atlassian.net/browse/SAC-134).
- **A constant skew between two cameras on one bay doubles that bay's figure, and nothing
  detects it.** Measured: a 0.5 s skew reports 40 of 40 correctly, a 0.6 s skew reports 80 —
  a cliff at `pipeline.reconcile_window_s`, with no gradual reading in between. A detector
  for it was built twice and withdrawn twice, and the second time it was measured before
  shipping: on two cameras with genuinely complementary coverage and no skew at all it
  raised a false fault on **597 of 600 loads**, because "B is one sack behind" and "B sees
  the sacks A missed" produce the identical pair of event streams. Six variants were tried;
  the best still raised 6.8% false faults while catching only 53.8% of real skews. The
  reference and the full measurement are in `backend/app/services/reconcile.py`, and the
  operator check that *does* work — comparing the two hosts' clock offsets directly — is
  §3.14. [SAC-118](https://sharpmindlabs.atlassian.net/browse/SAC-118).
- **A suppressed duplicate count** is honest internally and silent on screen.
  This entry used to pair that with *"a person seen but not recorded"*, and that half is
  **RETIRED, and was false from 25 August 2026**: `8ed5971` (SAC-106) removed multi-category
  detection entirely, so there is no person detection to be silent about — no
  `counts_people`, no context detector in `config/config.yaml`, and no column on any table.
  Retired rather than deleted, because the entry was correct when it was written on
  23 August and the pattern of it going false unremarked is what SAC-132 is about.
- **The database or the message bus being down** is reported on `/api/health`, which no
  screen renders (§4.4). What you *will* see is panels failing to read and counts marked
  stale — honest about the symptom, silent about the cause.
- **The storage meter** has no screen either (`GET /api/storage`). A volume filling up
  surfaces as uploads being refused, and nowhere else — and the guard measures `media_root`
  alone, so it is not a statement about the volume the counts are written to. Its
  `stop_recording` verdict has no consumer at all. §3.11(a).
- **The camera address you can SEE is safe to share. The one in the database is not.**
  This entry used to say the opposite — *"A camera's password is on screen and in the API …
  this field does not [redact]"* — and it went false the day SAC-96 shipped, three sections
  from a §3.10 row that says so correctly. §3.10 is the one to believe, and it is not restated
  here: the response and the camera page both show the address with the credential replaced
  by a marker (`redacted()`, called at `backend/app/api/routers/system.py`), so it is safe to
  read out and to paste into a ticket, which is what §6 needs.
  **The part that remains a real caveat, and the reason this entry is not simply deleted:**
  the STORED `stream_url` still carries the password. A database dump, a backup, or a query
  against `cameras` exposes it, and the credential committed to this repository's history
  before SAC-84 is still unrotated. Nothing is wrong with a count because of any of this.
  [SAC-96](https://sharpmindlabs.atlassian.net/browse/SAC-96),
  [SAC-132](https://sharpmindlabs.atlassian.net/browse/SAC-132).
- **Which windows of a load went unwatched** (`SessionDetail.gaps`) has no screen. The
  *fact* that some window went unwatched does appear, as `Some footage from this load is
  missing.` (`Caveats.tsx:23`) — but not which window.
- **Two publishers on one relay ingest path** is a wrong count with nothing reporting it.
  This is the one on the list you can prevent outright: one path per camera (§3.4).
- **A `fixed_bed_zone` covering the whole frame** is no longer on this list, and it is left
  here as a correction rather than deleted. It used to silence the zero-count diagnostics
  entirely; since SAC-80 such a load carries §3.3(g) naming the percentage, so it is reported
  rather than silent. The old wording also said "a camera that counts nothing" — a bed on
  every frame produces real totals, taken against a shape that narrows nothing down. Never
  store a placeholder rectangle (§3.3a). A new one can no longer be created **while a watched
  part is drawn** — the API refuses 95% or more of the watched area — but a camera that
  already holds one still has it. That qualifier was missing here for a round and the sentence
  was false without it: the guard divides by the watched polygon that was drawn, the coverage
  is unanswerable when `loading_zone` is `[]`, and `[]` is legal and means *watch the whole
  frame*. Measured through the real endpoint against a migrated database on 6 September 2026:
  an empty `loading_zone` with a bed covering the frame was accepted with a **200**, and such
  a load was the one exception to this entry's opening — **silent**, because §3.3(g) needed a
  coverage figure and §3.3(h) needs a drawn watched part, and neither existed. Reachable
  since the guard shipped (`568453a`), never a regression. **Narrowed the same day by
  [SAC-143](https://sharpmindlabs.atlassian.net/browse/SAC-143)**: the coverage is now taken
  against the whole frame when no watched part is drawn, so a bed over the frame is 100% —
  refused on write, and §3.3(g) on any row already holding one. The threshold is unmoved at
  95%, which leaves the pilot camera's own 2% inset at **92%** of the frame: accepted, and
  silent, on a camera with no watched part drawn. A watched part that is drawn
  but *unusable* is not affected: three corners on one line are refused on write, and a stored
  one that cannot be measured gets §3.3(h) rather than silence.
  ~~the screen disables **Save** ... the camera page reports that as *bed covers everything*~~
  — **RETIRED 6 September 2026: both went stale on 31 August 2026 when the counting line
  replaced bed tracing (SAC-125, `d69feb5`).** The camera page now draws a counting line and
  never a bed, so the screen cannot create a placeholder at all, and no pill names a bed state
  — `tracingState` in `BedTracer.tsx` is called by nothing outside its own tests. A camera
  holding a placeholder is named on its loads (§3.3g) and in the camera page's sentence about
  loads not starting on their own. Saving a counting line on that page clears it: the page
  sends `fixed_bed_zone: null` with every save and the API stores exactly that.
- **There is no upload screen** (§3.11). The **Add a camera** form CAN now add a phone
  (§3.1). Those are missing surfaces, not faults — but looking for them wastes an afternoon.
  The bed-tracing screen that used to head this line was built and then replaced:
  ~~it now exists: **What this camera watches**, on the camera's own page~~ — **RETIRED
  6 September 2026: stale from 31 August 2026, when the counting line replaced bed tracing
  (SAC-125, `d69feb5`).** The card in that place is now headed **The counting line**, it
  draws one line rather than two polygons, and it saves no bed at all. Pinned by
  `TestTheBedPillTheGuideOnceDescribed`.

---

## 6. If none of this worked: exactly what to collect

Collect **all six**, in this order, before asking for help. Every one of them answers a
question that otherwise gets asked back at you and costs another day.

1. **The sentence off the screen, word for word.** Not "it says offline" — the whole
   sentence, including anything underneath it. The sentences are the diagnosis, and they are
   different from each other.
2. **A probe of each camera that is failing.** `POST /api/cameras/<id>/test` (§4.4). Copy
   the whole reply, including whether the camera answered, the server's sentence and the
   frame size. This is the highest-value single item on the list, and it is the one thing
   here that reports the present moment rather than the last 30 seconds.
3. **What the system says about itself:** `curl -s http://localhost/api/health` (§4.4).
   Include all of it — `db`, `redis`, `workers`, and every camera's `banners`.
4. **Service status and logs:** `docker compose ps` and
   `docker compose logs --tail=100 api camera-workers session-manager` (§4.3).
5. **`ffprobe` against the camera's URL, run on the machine the counting server runs on**
   (§4.1) — with the password replaced by `xxxx` before you send it anywhere.
6. **How many cameras, of what makes, and which of them work.** "Four cameras, two makes,
   the two on the relay are down and the two direct ones are fine" is a diagnosis on its
   own. So is "all four went down at once".

**Never send a real password, in a URL or anywhere else.** Replace it with `xxxx`.

**The system does this for its own failure sentences and does *not* do it on the camera page.**
A failure sentence prints `rtsp://…@192.0.2.10:554/path`, never the password. But the
**Address** field on `/cameras/<id>` prints the stored URL exactly as saved
(`CameraDetail.tsx:423-428` renders `camera.stream_url` with no masking), and so does
`GET /api/cameras`. So:

- item 1 above (**the sentence off the screen**) is safe to paste as it stands;
- **a screenshot of a camera's page, or of the Settings list, is not.** Crop the Address row
  out, or redact it, before it goes anywhere;
- the `/api/health` output in item 3 carries `banners`, which are sentences, so it is safe;
  `/api/cameras` is not.

[SAC-96](https://sharpmindlabs.atlassian.net/browse/SAC-96) tracks the screen. Until it is
closed, the redaction on that field is yours to do.

---

## 7. What is verified, by whom, and what is not

Stated rather than smoothed over, because a document that cannot be told apart from a guess
is worth less than one that says which parts are which. This section names **who** established
each claim as well as **how**, because "measured" with no owner is the same shape of defect as
a count with nobody's name on it.

Three kinds of claim appear in this document, and they are not equally strong:

| | how it is held true | what breaks it |
|---|---|---|
| **pinned** | a test in `backend/tests/test_troubleshooting_guide.py` or `..._process.py` runs the shipped code and then reads the cell or step of this document that describes the outcome | the suite fails, and the guide has to change in the same commit |
| **attributed** | measured by somebody, once, and written down here with a pointer to where the measurement is recorded | nothing. It goes stale silently. Treat it as the weakest kind |
| **marked** | `NOT VERIFIED` or `BLOCKED CAPABILITY`, inline and here | nothing — it is already labelled |

### Pinned

**Every message quoted here as operator-visible was traced from the code that writes it to
the component that renders it**, and the renderer's file and line is given inline. The
sentences in §3.1, §3.3, §3.4 and §3.6 were produced by **running the real functions that
build them**, so the wording is the code's and not a paraphrase.

That parity is now **mechanical rather than asserted**. `TestEveryQuotedSentenceExistsInTheCode`
extracts every quoted operator-visible sentence from this file and fails if one of them is not
in `frontend/src/` or `backend/app/` verbatim, and `TestTheComposedSentencesAreQuotedAsBuilt`
runs the builders for the sentences that are assembled from f-strings and cannot be grepped —
**all ten of them**, compared byte-for-byte against the allow-list that names them, so a
sentence reworded in the code and left standing here fails, and so does an entry added to that
list without a builder behind it. Until this pass the list ran two of its ten and excused the
other eight on its own say-so — the same shape of defect as the uncommitted parity script
described next.
An earlier version of this document claimed a parity script had checked 48 strings; the script
was not committed and the strings were not listed, so the strongest claim in the change was the
one a reader could not re-run. It is a test now.

**The five outage rows in §3.5(b) are pinned, both ways round.** Each row runs a real Redis
outage under the shipped `SessionGatedSink`, `AssignmentListener`, `EventCommitter` and
`SessionManager` against a real migrated Postgres, takes the real `CommitResult.status` and the
real session counters, and then asserts that **this document's own table cell describes that
outcome and does not describe a different one**. `committed` for a load already open and for
one spanning the outage, `shadow` for one started during it, `refused` for one ended during it.

That "and does not describe a different one" is the point. An independent review of this
document inverted nine of its sentences — row 1's *counted, and durable* to *not counted*, the
restart advice, the tells — and the previous test module stayed green through every one of
them, because every assertion was `"some substring" in guide`. Reproduced in this pass:
inverting row 1's verdict in the file now fails
`test_row_1_a_load_already_open_keeps_counting` with the measured status and the offending
cell quoted back.

**The restart's cost in step 2 is pinned** — eight sacks through the real committer with one
restart in the middle, the four post-restart commits coming back `duplicate`, `loaded_count`
ending at 4, and the alert count asserted to be **zero**. So is the recovery in step 3, and the
never-recovers case in step 4.

**The worker's own start-up adoption is pinned through a real process.**
`camera_worker.run()` carries `# pragma: no cover` because it is a process entry point, so
nothing in-process reaches the three lines step 2's mechanism rests on.
`backend/tests/test_troubleshooting_guide_process.py` spawns `run()` in a real subprocess,
stubs only `build_pipeline`, and asserts on a row in the database rather than on an attribute.
Verified in this pass by removing `gate.session_id = opening` from `camera_worker.py` in an
isolated copy of the tree: the whole rest of the suite stays green and this test fails, naming
the load the gate should have adopted. The line was never removed from this branch — the
mutation was run against a copy and the copy discarded.

**`session-manager` fails in two different ways and only one of them looks like a failure.**
The started-while-Redis-was-down case was run in this pass: `python3 -m
app.services.session_manager_main` against a closed port exits **1** with
`redis.exceptions.ConnectionError`, raised out of `psubscribe` at
`session_manager_main.py:75` — which sits **outside** the loop's `try` — and writes **no**
`cycle_failed` line at all.

### Attributed — measured once, by the independent review of `7d8a02d`, and not re-run here

**The screen readings in §3.5(b), §3.7 and §3.12 were read in a browser by the reviewer of
this pull request, not by its author.** Chromium 1194 against a `vite` dev server on this
branch's `frontend/src` and a `uvicorn` API on a private migrated Postgres, with **only Redis
changed** between paired readings. Those readings are why three claims in this document are
the opposite of what an earlier version said, and the record of them is the review on PR #24:

- the bay row with Redis down renders the third `cannotStartHere` sentence and **not**
  `waiting for a truck`, with `Start a load` disabled (§3.5(b) row 2, §3.7);
- a load that is shadowing every sack reads `0 sacks so far · No count yet` with Redis down
  and `0 sacks so far · Counting`, beating, with Redis back (§3.5(b), §3.12);
- `Camera Offline — Sack Count May Be Incomplete` renders **above** `No worker is processing
  this camera — nothing is being counted`, on both `/cameras` and `/cameras/<id>`, read out of
  the DOM in document order. This closes an earlier `NOT VERIFIED` about the ordering.

**Why they are only attributed.** No browser was driven in this pass, so nothing above was
re-observed. What *was* done is to check each of them against the source that produces it, and
each holds there: `CountingPill.tsx:53` returns the beating pill on the socket's state alone and
never reads `lastCountAt`; `yard.ts:64-72` returns its third sentence once no counting camera
`isConnected`; `LiveLoadCard.tsx:47` renders `No picture — the count is still being kept`
whenever the camera is not connected, which a Redis outage guarantees. Source agreement is not
the same as having looked, and the distinction is kept rather than collapsed.

**BLOCKED CAPABILITY: no browser was driven in this pass.** The `NOT VERIFIED` markers about
rendering in earlier versions of this section were removed on the strength of somebody else's
readings, above — not on the strength of new ones.

### Marked

**`NOT VERIFIED: the short-blink route into §3.5(b)'s third row.`** That a Redis outage short
enough to leave a stale camera list in a page's hands lets `Start a load` be pressed is
reasoned from two measurements either side of it — the button is enabled with Redis up and
disabled once the page has re-read `/api/cameras` with Redis down — plus `CAMERA_POLL_MS`,
which is how long a page may hold a stale list. The intermediate case, a browser holding a list
from before the outage, was never staged. The API route into that row *was* run and answers
`201` throughout.

**BLOCKED CAPABILITY: no camera.** There is no camera on the host this was written on. No
step in §3.1, §3.5 or §3.10 was performed against real hardware. The failure sentences are
the real output of the real classifier, driven with each failure it can produce.

**BLOCKED CAPABILITY: `POST /api/cameras/{id}/test` was never exercised against hardware.**
The probe is the highest-value thing you can do in the product (§6 item 2) and the only
thing established about it here is that the endpoint and its sentences exist in the source
and that the classifier behind it produces them. What it reports for a real unreachable
camera comes from running that classifier directly, not from calling the endpoint. Since
2026-08-31 there is no button in front of it, which does not change what is unverified.

**BLOCKED CAPABILITY: `ping`, `arp` and `ip` are not installed on this host.** None of the
commands in §4.2 was run, and no output of any of them is quoted anywhere in this document.
The macOS forms in particular come from the macOS manual pages — exactly as
`ops/find-camera.sh` records for its own macOS branches.

**The deployed stack on this host does not start**, for the reason §3.5(c) gives: its
configuration file carries two keys the running images do not know, so `api`,
`session-manager`, `camera-workers` and `upload-worker` are in a restart loop while
`frontend`, `postgres`, `redis` and `minio` all report healthy. That state is a live example
of §3.9(b) and of the point §1 makes about four green services proving nothing, and it is
tracked as SAC-97 and SAC-90. It was **not** touched, restarted or reconfigured for this
document; every measurement above was taken against private services on their own ports.

**Not measured here:** the frame-rate figures in §3.4 (2.08 fps with one camera and 0.47 with
two, on 4 vCPU) are carried over from [`ops/first-camera.md`](../ops/first-camera.md) §7,
which itself records that they were supplied as measurements and have no commit behind them
in this repository. Treat them as indicative and measure on your own hardware — each
camera's own page states that camera's own rate (~~each camera's **tile**~~ — **RETIRED
2026-09-06 (SAC-145)**), so this is something you can check rather than
trust.

### The claims that go stale when something else merges, and what stops them silently

Every statement in the table below is true of `main` and would become false if another open
change lands. A wrong honesty marker discredits every other marker, so each is held by a test
that fails the moment the thing it describes changes — the guide then has to be edited in the
same commit rather than quietly going wrong. **No count is given for how many there are:** an
earlier version said "Five", this commit adds two, and a number that has to be edited whenever
a row is added is the same defect this table exists to catch.

**And no single commit is given either.** The middle column used to be headed "True of `main`
at `2d96fc7`", which review measured false for the two rows added in September: at `2d96fc7`
(23 August) the camera address was not yet redacted in the response, and
`app/vision/categories.py` still existed, so both rows are false at the commit that header
claimed them true of. One fixed hash cannot date rows added at different times — each row now
names its own ticket, and the test beside it is what actually keeps it honest.

| The claim | True of `main` because | What makes it fail loudly |
|---|---|---|
| no screen reads `GET /api/storage` (§3.10, §5) | `client.ts` defines `api.storage()` and nothing calls it | `test_the_storage_meter_still_has_no_screen` |
| the alert rows reach no alerts LIST, QUEUE or BANNER. A failed count write cannot reach the banner strip even in principle — it is written closed (`ended_at = started_at`) and the strip is driven off `active` deliberately — and FS-604's unreviewed set has no UI at all. What it DOES reach on a live load is the per-camera fault line on the load's own page, unformatted (§5, §3.5(b)) | `hooks/useAlerts.ts` exports `useUnreviewedAlerts` and **nothing calls it**; `Dashboard.tsx:54` calls `useActiveAlerts` only; `PerCameraBuildUp.tsx:150` reads `SessionDetail.alerts` and its `cameraFault` falls through to any code | `test_a_failed_count_write_still_reaches_no_alert_screen`. **This marker was retired on 1 September 2026 and REINSTATED the same day**: the endpoint gaining a reader was mistaken for the surface existing, and §5 was rewritten to send an operator to a "review queue" that has no UI. The marker now asserts a *page* consumes the hook, not that a caller exists somewhere |
| nothing *calls* `/api/health` (§4.4) | `client.ts` defines the fetch; no caller. Stated as "nothing calls it", not "nothing fetches it" — the client function is itself in `frontend/src/` | `test_nothing_calls_the_health_endpoint` |
| `ops/find-camera.*` report one camera rather than listing a subnet, and ship one site's defaults (§3.8) | both twins carry a hard-coded default MAC and a hard-coded `SUBNET` | `test_find_camera_still_reports_one_camera` |
| the camera address in `GET /api/cameras` and on the camera page has its credential replaced by a marker, while the STORED value still carries it (§5, §3.10) | `system.py` calls `redacted(row.stream_url)` on the response only, and its own docstring records that the stored row is untouched | `test_the_camera_address_is_still_redacted_in_the_api`. **This row exists because §5 said the OPPOSITE for two days after SAC-96 shipped the redaction** — the marker asserts the redaction from both ends, the function and the call site, so removing either fails rather than quietly making §5 true again (SAC-132) |
| this system counts sacks and nothing else — no person, animal or vehicle detection anywhere (§5, and `PACKAGING.md` §5) | no `counts_people`/`counts_animals`/`counts_vehicles` in `backend/app/`, `frontend/src/` or `config/`; no such column on any table; `config/config.yaml` ships one model | `test_there_is_still_no_category_detection_to_be_silent_about`. `8ed5971` (SAC-106) removed it on 25 August and left two documents promising it — one of them telling an installer to untick tick-boxes that do not exist (SAC-132) |
| ~~the **Add a camera** form always creates an `RTSP` camera, so only an RTSP camera could be added from the dashboard~~ — **RETIRED 1 September 2026: this went stale exactly as predicted.** `Cameras.tsx` now sends `kind: draft.kind` (SAC-65/SAC-68), so the form can add a phone, and §3.1 no longer claims otherwise | `Cameras.tsx:48` sends `kind` explicitly; its own comment says omitting it "silently put an IP Webcam phone through the single-fixed-URL probe and refused it" | `test_the_add_camera_form_can_now_add_a_phone_and_the_guide_says_so` replaces the marker. The prediction in this row — *"PR #22 changes this surface, so of the five this is the one most likely to go stale on a merge"* — was right, and the marker fired on the merge. Nobody saw it for the eight days between that merge (`a7126fb`, 23 August 2026, 23:43 UTC) and its retirement in `7bc6fec` on 1 September (17:18 UTC), because CI was dying at `ruff format --check` before pytest ran (SAC-131). This row first said *"four weeks"*, a figure nobody had measured, and named its test by a prefix of the real name; both corrected 5 September 2026 (SAC-120) |

**One document-to-document conflict, named rather than left for a reader to trip over.** The
low-analysis-rate sentence appears in three documents with three different sets of numbers:

| Where | What it says | Status |
|---|---|---|
| this document, §3.4 | `Analysing at 2.1 fps — only 1 look per sack, counts may be low (needs 4 fps)` | **correct.** Produced by running `low_rate_banner(2.1, 4.0, 0.5)` against the shipped `config/config.yaml` (`min_analysis_fps: 4.0` at `:31`, `t_confirm_in_s: 0.5` at `:86`), and pinned by a test |
| [`ops/first-camera.md`](../ops/first-camera.md) §7 | a generic `N fps` paired with a hard-coded singular `1 look` | **wrong in a small way.** `N` and `1` cannot both vary; at most rates the sentence reads `looks` |
| [`docs/failure-messages.md`](failure-messages.md) §1.2b | `2.1 fps — only 3 looks per sack … (needs 5 fps)` | **not the numbers this release prints.** That document is a dated audit snapshot and is right to stay one; the figures in it were taken against different config values |

If the three disagree, this one is the one to believe, and the reason is that it is the only
one with a test behind it. `docs/failure-messages.md` is deliberately not edited to match:
quietly rewriting a dated snapshot destroys its value as a record of what was true when it was
taken.

**Addresses in this document** are documentation ranges (`192.0.2.x`, `198.51.100.x`,
`203.0.113.x`) or private ranges, and the MAC addresses are locally-administered
placeholders. None of them belongs to any real installation, and no address, credential,
hardware address or subnet anywhere in this document came from a working site.
