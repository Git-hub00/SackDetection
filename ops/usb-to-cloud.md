# Phone camera → USB cable → the cloud VM

No Larix, so no watermark. The phone is plugged into your laptop; the laptop passes
the video up to the VM.

---

## Why a laptop is in the middle at all

The counting stack runs on a VM in Azure. Your USB cable ends at your laptop. A cable
only connects the two things it physically touches, so it cannot deliver anything to a
computer in a data centre — something on the laptop has to carry the last hop.

```
  phone camera → IP Webcam (server on the phone)
        │  USB cable          ← adb carries it down the wire
        ▼
  laptop  localhost:8080
        │  internet           ← ffmpeg pushes it up
        ▼
  VM  rtmp://<vm-ip>:1935/phone/live  →  MediaMTX  →  camera worker  →  boxes + count
```

**Nothing changes on the VM.** The stream arrives at the same address under the same
name Larix used, so the camera row, its calibration and any open session keep working.
The VM cannot tell the two apart.

---

## What this fixes, and what it does not

| | |
|---|---|
| ✅ **Watermark** | Gone. IP Webcam adds nothing to the picture. Larix's free tier printed `TEST STREAM POWERED BY LARIX BROADCASTER` across the middle of the frame — exactly where the sacks are. |
| ✅ **Phone battery and heat** | The phone charges on the cable and does less work: no encoding for a mobile uplink. |
| ⚠️ **Network delay** | The internet hop remains. It is tens of milliseconds and was never the real problem. |
| ❌ **Counting rate** | Still about 1.7 frames per second. That is the detector needing ~0.75 s per frame on the VM's four shared CPUs. No cable changes it — a GPU does. The dashboard says so on the camera and on the video. |

Be clear about the last row before spending an afternoon on this: it is a fix for the
watermark, not for accuracy.

---

## What you need once

| Where | What | How |
|---|---|---|
| Phone | **IP Webcam** (Play Store, free) | install it |
| Phone | **Developer options → USB debugging** ON | Settings → About phone → tap **Build number** seven times, then Settings → System → Developer options |
| Laptop | **adb** — carries the video down the cable | `winget install Google.PlatformTools` |
| Laptop | **ffmpeg** — sends it to the VM | `winget install Gyan.FFmpeg` |

After either `winget` command, **open a new terminal** — the old one does not know about
the new program.

**Use a data cable.** Many cables carry power only, and that failure looks exactly like
"not plugged in".

---

## Settings in IP Webcam

Open the app. It has a long list; only these matter.

| Setting | Value | Why |
|---|---|---|
| **Video preferences → Video resolution** | `1280x720` | 1080p costs the VM more decoding for no gain — the detector shrinks every frame to 640×640 anyway. |
| **Video preferences → FPS limit** | `15` | More frames than the VM can analyse just adds work. |
| **Video preferences → Quality** | `70` | |
| **Login/password** | **leave both blank** | A password here would have to be repeated in the stream URL. |
| **Prevent going to sleep** | **ON** | A sleeping screen stops the camera. |

Scroll to the bottom → **Start server**. Leave the app on that screen.

You do **not** need the Wi-Fi address it shows. The cable is the path.

---

## Every time you plug in

```powershell
cd <where you cloned the repo>
.\ops\usb-relay.ps1 -Target "rtmp://<vm-ip>:1935/phone/live?user=<user>&pass=<pass>"
```

macOS/Linux: `./ops/usb-relay.sh --target "rtmp://..."`

The script checks six things in order and stops at the first that is wrong, saying what
to do about it. Each check is there because each of these failures otherwise shows up as
"no video" with nothing to point at:

1. `adb` is installed
2. `ffmpeg` is installed
3. exactly one phone is connected **and has allowed this laptop** — "plugged in but not
   allowed" looks identical to "not plugged in" from the laptop, and the fix is on the
   phone's screen
4. the tunnel opens
5. **IP Webcam actually answers through it** — forwarding a dead port succeeds silently,
   so opening the tunnel proves nothing on its own
6. **a video stream can be opened** — and which one is *probed*, not assumed, because
   IP Webcam's endpoints differ between versions and a hard-coded guess fails as a blank
   screen

Then it starts sending, and prints one line per reconnect. **Leave the window open.**
Ctrl+C stops it.

H264 from the phone is **copied through untouched** — no re-encoding, so the laptop does
almost no work and the picture the model sees is the picture the phone captured. Only if
the phone offers MJPEG does the script convert, because RTMP cannot carry MJPEG.

---

## When the cable is pulled

The relay stops. The camera goes OFFLINE in the dashboard within a few seconds, which is
correct — a camera nobody is streaming must never show a green dot. Plug back in, run the
script again, and the camera returns within about three seconds. The camera row, the
calibration and the session all survive; only the relay needs restarting.

---

## If something is wrong

| What you see | What it means |
|---|---|
| `No phone found on the cable` | Charging-only cable, or USB debugging is off. |
| `plugged in but has not allowed this laptop` | Look at the phone and press **Allow**. |
| `Nothing answered on the phone's port` | IP Webcam is installed but **Start server** was not pressed. |
| `no video stream could be opened` | A username/password is set in IP Webcam. Clear both. |
| Relay reconnects every few seconds | The phone's screen is sleeping — turn **Prevent going to sleep** on. |
