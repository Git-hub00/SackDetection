# Using an Android phone as a camera, over a USB cable

No Wi-Fi. The phone stays plugged into the laptop and the video travels down the cable.

---

## How this works, in one paragraph

The system talks to cameras over **RTSP**, and that does not change here — a USB cable
is not a video protocol, it is a wire. So the phone still runs a small RTSP server, and
the cable is used to carry that connection instead of Wi-Fi. `adb forward` (part of
Android's own developer tools) publishes the phone's port on your laptop's `localhost`,
and the system connects to it exactly as it would to any camera on the network. Nothing
in the counting pipeline knows or cares that a cable is involved.

```
  phone camera → IP Webcam (RTSP server, port 8080)
        │  USB cable
        ▼
  adb forward → laptop localhost:8080
        │
        ▼
  API container → rtsp://host.docker.internal:8080/h264_ulaw.sdp → camera worker → boxes + count
```

---

## What you need once

| | |
|---|---|
| On the phone | **IP Webcam** (Play Store, free). Any app that serves **RTSP** works. |
| On the laptop | **Android platform-tools** (gives you `adb`). Windows: `winget install Google.PlatformTools` · macOS: `brew install android-platform-tools` · Linux: `sudo apt install adb` |
| On the phone, once | **Developer options → USB debugging**, switched on |

**Turning on Developer options:** Settings → About phone → tap **Build number** seven
times. Then Settings → System → Developer options → **USB debugging**.

**Use a data cable.** Many charging cables carry power only. If `adb devices` shows
nothing, this is the first thing to suspect.

---

## Every time you plug in

### 1. On the phone — start the camera server

Open **IP Webcam** and set:

| Setting | Value |
|---|---|
| Video resolution | `1920x1080` |
| Video quality | ~70 |
| FPS limit | `15` |
| Prevent going to sleep | **ON** |

Scroll to the bottom → **Start server**. Leave the app open.

### 2. Plug in the cable

The first time, the phone shows *"Allow USB debugging?"* — tick **Always allow** and
accept. Until you do, the laptop sees the phone but is not permitted to talk to it, and
that looks exactly like "not plugged in".

### 3. On the laptop — open the tunnel

```powershell
cd G:\SackDetection
.\ops\usb-camera.ps1
```

macOS/Linux: `./ops/usb-camera.sh`

It checks five things in order and stops at the first that is wrong, telling you what to
do. On success it prints the URL to paste. Each check exists because each of these
failures otherwise produces a camera that saves fine and never yields a frame:

1. `adb` is installed
2. exactly one phone is connected **and authorised**
3. the phone really is serving (forwarding a dead port succeeds silently)
4. the tunnel is open
5. **the port answers through it** — the only step that proves anything

### 4. In the dashboard — add the camera, once ever

`http://localhost` → **Settings → Cameras → Add camera**

| Field | Value |
|---|---|
| Name | `Phone (USB)` |
| Loading area | pick one (create it under **Loading areas** first) |
| Stream URL | `rtsp://host.docker.internal:8080/h264_ulaw.sdp` |
| Primary | ticked |

> **`host.docker.internal`, not `127.0.0.1`.** The services run in containers, and a
> container's `localhost` is the container itself — `127.0.0.1` there points at nothing.
> `host.docker.internal` means "the laptop this container is running on", which is where
> `adb` published the phone.
>
> **Not using Docker** (Route B in the setup guide)? Then `rtsp://127.0.0.1:8080/h264_ulaw.sdp`
> is correct, because there is no container boundary to cross.

The form **tests the connection before saving**. If it saves, the whole chain works. If
it refuses, the tunnel is not up — re-run the script.

### 5. Calibrate, once per camera position

**Settings → Cameras → Phone (USB) → Calibrate.**

| Where the phone points | What to draw |
|---|---|
| From the side, whole truck visible | **Draw loading zone** — 3+ points around the loading area |
| Down into the truck bed | **Draw fixed bed** — trace the bed floor |

### 6. Watch it

**Live** → green dot, and the video **with tracking boxes already drawn on it**. The
boxes and running count are rendered before the picture reaches your browser.

If you drew a **fixed bed**, press **Start session** — there is no whole truck in view
for the system to recognise, so it cannot start one by itself. Settings says so beside
the Auto button.

---

## After unplugging

The tunnel dies with the cable. **Re-run the script** — that is all. The camera row,
the calibration and the loading area all survive; only the tunnel needs rebuilding.

While it is down the camera reads **OFFLINE** with *"No worker is processing this
camera"*, which is correct and deliberate: a camera nobody is watching must never show
a green dot.

---

## The alternative: USB tethering, no adb

If you cannot install platform-tools, **USB tethering** gives the same result with no
extra software:

1. Phone: **Settings → Hotspot & tethering → USB tethering**, on.
2. The phone becomes a network device on the cable with its own IP — usually
   `192.168.42.129`. IP Webcam shows its address at the bottom of its screen.
3. Use that address directly: `rtsp://192.168.42.129:8080/h264_ulaw.sdp`

Simpler, but the IP can change between reconnections, whereas the adb route is always
`localhost:8080`. Tethering is also disabled by some carriers and by work-profile policy.

---

## When it does not work

| Symptom | Cause | Fix |
|---|---|---|
| Script: *adb is not installed* | platform-tools missing | Install it, then reopen the terminal so `PATH` refreshes |
| Script: *not authorised* | The prompt was dismissed or never appeared | Unlock the phone, replug, tap **Always allow** |
| Script: *no phone detected* | Charge-only cable, or USB debugging off | Try a different cable first — it is usually the cable |
| Script: *nothing listening on 8080* | IP Webcam is not serving | Open it and tap **Start server** |
| Camera refuses to save | Tunnel down, or `127.0.0.1` used instead of `host.docker.internal` | Re-run the script; check the URL |
| Camera saves, then goes OFFLINE | Cable unplugged, or the phone slept | Re-run the script; turn on **Prevent going to sleep** |
| Live view frozen | The phone's server stopped | Restart it in IP Webcam |
| Green dot, count stays 0 | Wrong calibration mode, or no session open | See steps 5 and 6 |

---

## What has not been tested

Nobody has run this against a real phone from this repository — the build environment
has no USB, no Android device and no Docker daemon. What **is** verified: the compose
file grants `host.docker.internal` on every platform (three tests in
`backend/tests/test_compose.py`), and the URL form the script prints is the same RTSP
form the camera worker already accepts and probes.

The step that will tell you the truth is **adding the camera** — the form opens the
stream before it saves the row, so a camera that saves is a camera that works.
