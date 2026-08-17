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
- Put the VM's firewall / cloud security group in front of everything: allow **1935**
  from anywhere (your phone's IP changes on mobile data), and allow **80** and **8080**
  **only from your own IP**.
- The publish password below is what stops strangers feeding video *into* your counter.
  It is not what protects the rest of the system. Nothing currently does.

If this ever holds real production counts, that has to be solved properly rather than
worked around here.

---

## Setup

### 1. On the VM — set the publish credentials

Edit `.env`:

```
MTX_PUBLISH_USER=phone
MTX_PUBLISH_PASS=<long random string>
```

These have **no defaults**. The stack refuses to start the ingest service without them,
because an anonymous publisher on a public address is worse than no ingest at all.

### 2. On the VM — start the ingest service

```powershell
docker compose --profile ingest up -d
```

The `--profile ingest` is required every time; without it the service is simply not
started, which is the right default for anyone not in this situation.

Check it:
```powershell
docker compose ps mediamtx
docker compose logs mediamtx
```

### 3. On the VM — open the port

Windows Firewall **and** your cloud provider's security group need inbound **TCP 1935**.
A cloud VM usually blocks everything by default, and this is the step people forget —
the phone will just say "connection failed" with no other clue.

### 4. On the phone — install a *push* app

**Larix Broadcaster** (Play Store, free). IP Webcam will not do: it serves, it does not
push, and serving is the direction that cannot work here.

New connection:

| Field | Value |
|---|---|
| URL | `rtmp://<VM-public-IP>:1935/phone` |
| Mode | Publish |
| Login | the `MTX_PUBLISH_USER` you set |
| Password | the `MTX_PUBLISH_PASS` you set |

Settings → Video: **1280x720**, **15 fps**, bitrate **2 Mbps**. Higher costs mobile data
and adds delay for no counting benefit — the pipeline samples 12 fps anyway.

Press the big record button. It should say *Connected*.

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

The form **tests the stream before saving**. Start the phone broadcasting *first*: if
nothing is publishing, there is nothing to open and the camera will be refused.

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

---

## When it does not work

| Symptom | Cause | Fix |
|---|---|---|
| Larix: *connection failed* | Port 1935 closed | Open it in **both** Windows Firewall and the cloud security group |
| Larix: *authentication failed* | Credentials disagree | They must match `.env` exactly; restart the service after editing |
| `mediamtx` container will not start | `MTX_PUBLISH_*` unset | Set them in `.env` — this refusal is deliberate |
| Camera refuses to save | Nothing is publishing | Start the phone broadcasting first, then add the camera |
| Camera saves then goes OFFLINE | Phone stopped, or mobile signal dropped | Reopen Larix and press record |
| Video is far behind | Bitrate too high for the uplink | Drop to 1 Mbps / 720p in Larix |
| Everything green, count 0 | Wrong calibration mode, or no session | See step 6 |

---

## The simpler alternative

If the VM is not actually required, run the stack **on the laptop the phone is plugged
into** and follow `ops/usb-camera.md` instead. No public port, no ingest server, no
password to manage, and none of the exposure described above. Worth ten seconds'
thought before setting all this up.

---

## What has not been tested

No VM, no phone, no Docker daemon and no public IP exist in the environment this was
built in, so **nobody has run this end to end**. What is verified: the compose file
parses with the profile, refuses to start without the credentials, publishes only 1935,
and the camera URL is the same RTSP form the worker already accepts and probes
(four tests in `backend/tests/test_compose.py`).

The step that tells you the truth is **adding the camera** — the form opens the stream
before writing the row, so a camera that saves is a camera that works.
