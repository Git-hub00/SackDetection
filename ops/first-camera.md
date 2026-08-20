# Connecting the first camera

Written for somebody standing in front of a mill with a camera in one hand and no
knowledge of this repository. Everything here has been measured on this system or read
off its deployed code; where something is a guess it says so.

The order matters. **The step that decides whether you get a count at all is step 5,
tracing the truck bed** — not the wiring, not the URL. A camera can be perfectly
connected, streaming a sharp picture, and count zero forever because the bed was never
traced. That was the single largest defect found in this product, and it is now at least
*reported* rather than silent — but it is still a zero.

---

## 1. What to buy

For a **network (IP) camera** such as the CP Plus CP-UNC-TA41L3C-LQ:

| item | why |
| --- | --- |
| **PoE injector** (~₹600–900) or a small **PoE switch** (~₹1,500) | one cable carries data *and* power |
| **Cat6 cable**, camera to injector and injector to router | Cat5e works; Cat6 costs almost the same |

**There is no Ethernet-to-USB path for this camera.** An adapter of that kind neither
powers the camera nor carries RTSP. If somebody suggests one, it is the wrong shape of
answer to the question.

```
  camera ──Cat6── PoE injector  (the "PoE" / "P+D" port)
                       │
                       │ Cat6, from the "LAN" / "Data" port
                       ▼
                   your router
```

Both ports are labelled on the injector and swapping them does nothing — no damage, no
picture. Check the labels before assuming a fault.

**The zero-hardware alternative**, worth doing first if the injector has not arrived:
an Android phone with the **IP Webcam** app. Press *Start server*, read the address off
the bottom of its screen, and skip to step 4 with `kind: IPWEBCAM`. It proves the whole
chain — network, probe, relay, browser, counting — before any cable exists.

---

## 2. Find the camera on the network

Power it and give it thirty seconds.

* Router admin page → *Connected devices* / *DHCP clients*, or
* CP Plus's own **IPC Config Tool** (Windows), which finds cameras that have no DHCP
  lease yet.

Note the IP. If the camera came up on a fixed factory address (often `192.168.1.108`)
and your router hands out a different range, either set the camera to DHCP from its web
page or put your laptop temporarily on the camera's range to reach it.

---

## 3. Get the RTSP link, and prove it before touching this system

Open `http://<camera-ip>` in a browser and log in. The factory default is commonly
`admin` / `admin`, and the camera will **force a password change on first login**. Set
one and write it down — you will need it in the URL.

CP Plus is a Dahua OEM, so the stream address is almost always:

```
rtsp://admin:YOURPASS@<camera-ip>:554/cam/realmonitor?channel=1&subtype=0
```

* `subtype=0` — main stream, full resolution
* `subtype=1` — sub-stream, smaller

**Use `subtype=1`.** The deployment VM has 4 vCPUs, and analysis is the bottleneck, not
the network. A 1080p main stream buys nothing a sub-stream does not, and costs frame
rate you will notice.

If that path is wrong for your firmware, the web page lists the real one under
**Setup → Network → RTSP**. Do not guess twice; read it.

### Prove it in VLC first

*Media → Open Network Stream →* paste the URL. If VLC shows the picture, the URL is
correct and any later failure is this system's problem rather than yours. If VLC cannot
open it, nothing downstream will either, and no amount of retrying in the dashboard
changes that.

This step exists because it separates two faults that look identical from the
dashboard, and one of them is not ours.

---

## 4. Add it

Open the dashboard. Then:

1. **Settings → Loading points → + Add** — or reuse an existing point. A camera has to
   belong to one.
2. **Cameras → + Add a camera.**
3. Choose **CCTV (RTSP)** and paste the URL. For a phone, choose the IP Webcam type and
   type just `192.168.x.x:8080` — the address, nothing else. It tries `/video`, then
   `/videofeed`, then the RTSP endpoint, and tells you which one answered.
4. Pick the loading point.
5. Save. **It opens a real connection before storing anything.** A refusal names what
   it tried and what to do about it — "nothing is listening, press Start server on the
   phone" is a different message from "something answered but not with video", because
   they have different fixes.

**On credentials in the URL:** the system stores them because an RTSP camera will not
open without them, but it never prints them back. A refusal quotes the address with the
username and password replaced, so a password cannot leak into a response body or a log
line. That was a real defect, fixed and tested.

---

## 5. Trace the truck bed — the step that decides everything

**Do this before the first load.** A camera with no traced bed counts **zero**, because
the counting region is otherwise derived from a detected vehicle, and the shipped
detector has no vehicle class at all.

Measured on real mill footage: sack boxes on **1,770 of 1,775 frames** at 0.84–0.92
confidence, and a final count of **0**. Nothing was wrong with the camera, the network
or the detector.

A live load that closes at zero for this reason now says so on its own record. That is
a report, not a fix — the count is still zero.

### Trace it generously

Take in the tailgate and the approach to it, not just the deck. Err outward.

The reason is measured. On footage where the bed was traced tightly, the carries that
went **uncounted** spent **0–3 frames** with their box centre inside the traced bed. The
carries that **counted** spent **14–45**. Same detector, same confidence, same clip —
the difference was entirely the shape.

On one clip, re-tracing the bed **4% higher** lifted recall from 0.42 to 0.50 with no
code change at all. This one choice is worth more than every threshold in the system.

---

## 6. Start counting

1. Open the camera. Tick **Sacks** — Start stays disabled until something is ticked, on
   purpose: a camera counting nothing is a camera nobody notices is misconfigured.
2. **Start loading.**
3. Watch the count. It should move within a second or two of a sack going on.

---

## What to expect, none of which is a fault

| what you see | why |
| --- | --- |
| The picture updates about **1–2 times a second** | it shows the *analysed* rate, not the camera's. Measured on 4 vCPU: 1.2 fps at 320×240, 0.38 at 640×360. A smooth 25 fps picture with a count derived from 1 fps would be the dishonest option |
| **"Quality below what we recommend"** | any stream under 1920×1080, and any MJPEG stream, because MJPEG carries no frame rate and inventing one would be an accuracy claim |
| A phone always shows below the quality floor | same reason. It still counts |
| The count moves in steps, not smoothly | a sack is counted once, when it settles on the bed — not while it is in the air |

---

## When it does not work

Work down this list. Each step separates two faults that look the same from the screen.

1. **VLC cannot open the URL** — the camera or the URL, not this system. Recheck the
   password and the path in the camera's own web page.
2. **The dashboard refuses to save the camera** — read the message. It names every
   address it tried and what each one did. "Nothing is listening" means the port is
   shut; "answered but not with video" means the path is wrong.
3. **The tile says Offline** — the worker cannot reach the camera *now*, even though it
   could when you saved it. Check power and cable first; a PoE injector with the ports
   swapped gives exactly this.
4. **A picture, but the count stays at zero** — almost always the truck bed. Open the
   load's own page: if the bed was never traced, it now says so in plain words. Trace it
   and run another load.
5. **A picture and a count that is too low** — the bed again, but traced too tightly.
   See step 5. This is the common case and it is not a detector problem.
6. **A count that is too high** — the standing pile on a part-loaded truck being counted
   as sacks. Known, measured, and not yet solved: on one clip four of nine counts were
   the pile. Correct the load from its own page; corrections are visible, never silent,
   and the counted figure stays beside the corrected one.

---

## What this system does not yet do, stated plainly

* **Accuracy is not certified.** NFR-204 asks for 0.97. Measured on two real clips:
  one gave 9 of 9; the other gave 6 counts where 12 sacks were carried. The number of
  sacks *found* is the weak half, and it is a bed-tracing problem more than a detector
  problem.
* **No real camera had been connected when this was written.** Both camera kinds are
  proven against faithful local servers, including credentialed RTSP against mediamtx.
  Your camera is the first.
* **The dashboard has no login**, and on the pilot VM port 80 answers the whole
  internet. Restricting it to your own network needs your source IP — see
  `ops/DEPLOY.md` §7.
* **Nothing on any screen says the counts are not production-valid.** That is an open
  decision, not an oversight.

---

## Reference

The exact request shapes, the four ways a zero gets explained, and the deployment's own
rollback path are in `ops/DEPLOY.md`. The measurements quoted above are in
`docs/release-notes.md` and `GATES.md`, with the commits that produced them.
