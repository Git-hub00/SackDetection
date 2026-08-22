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

## 0. Before anything: can the VM even reach your camera?

**Read this first. It decides which of two completely different setups you are doing.**

The counting stack runs on a VM in Azure. Your camera will be on the mill's own network.
A cable and an IP address only reach the things they physically touch, so:

> **A camera on your mill LAN is not reachable from Azure.** `rtsp://192.168.x.x/...`
> means "on the network of whoever is asking", and the VM is asking from a data centre.
> The probe will refuse it with a 422 and it will be right to.

Three ways out. Pick one before you buy anything.

| option | what it means | when it is right |
| --- | --- | --- |
| **Run the stack on the LAN** | the stack runs on a laptop or mill PC that is on the camera's own network, so it reaches the camera directly | **the simplest by a wide margin, and the one to try first.** No relay, no ffmpeg, no ingest credentials, no open ports. [`docs/LOCAL-SETUP.md`](../docs/LOCAL-SETUP.md) §9a is the whole path |
| **Push to the VM** | something on the mill LAN pushes the stream *out* to the VM's RTMP port 1935. Nothing inbound needs opening | when the stack has to stay in Azure. This is what the VM is already set up for |
| **Port-forward** | your router forwards a port to the camera, and the camera's RTSP is exposed to the internet | fastest to try, worst to keep — it puts a camera with a default-ish password on the public internet |

> **The first row used to say "out of scope".** It is not, and it is now the recommended
> route for a pilot: the stack runs on macOS, Windows or Linux, and a stack on the
> camera's LAN can simply open `rtsp://192.168.x.x/…` the way VLC does. Everything in
> §0b below — the relay, the ingest credentials, the FLV codec constraint — exists **only**
> because the VM cannot. If you are running locally, skip §0b entirely.

**For the push option, one thing is already wired and one is not.** `ops/mediamtx.yml`
today defines **one** path — `phone/live` — with two internal credentials scoped to it and
no anonymous access. That is no longer a ceiling: the path list is `MTX_INGEST_PATHS` in
`.env`, comma-separated, and a second camera is a line of config rather than a change of
code. Each entry is `app/stream`, each gets its own credential pair, and the generator
refuses a repeated path or a shared publish user — two publishers on one path is a wrong
count that nothing reports.

```
MTX_INGEST_PATHS=phone/live,cam2/live
MTX_PUBLISH_USER=phone                 # entry 1
MTX_PUBLISH_PASS=<24+ random characters>
MTX_PUBLISH_USER_2=yardcam             # entry 2
MTX_PUBLISH_PASS_2=<24+ different random characters>
```

Then `./ops/make-ingest-config.sh` to render it. Two things about that are worth knowing
before you type it, because neither is checked for you:

* **The list is positional.** Entry 1 takes `MTX_PUBLISH_USER` / `MTX_PUBLISH_PASS`, entry
  *N* takes `MTX_PUBLISH_USER_N` / `MTX_PUBLISH_PASS_N`, so **reordering the list moves the
  credentials between paths**. Swap two entries and both cameras still authenticate and
  both still publish — into each other's streams. The generator **prints which credential
  went to which path on every run** precisely because it cannot validate what you meant.
  That printout is the check. Read it.
* **Applying it drops whatever is publishing.** `docker compose --profile ingest up -d
  --force-recreate mediamtx` recreates the container, so any publisher streaming at that
  moment is disconnected and has to reconnect, and its camera tile reads Offline until it
  does. Nothing else in the stack restarts. Do it deliberately, not mid-load.

Full detail in [`ops/phone-over-internet.md`](phone-over-internet.md) §1b.

The phone route in step 1 sidesteps all of this, which is the other reason to start there.

---

## 0b. The actual command, if the camera is on the mill LAN *and the stack is in Azure*

> **Skip this whole section if you are running the stack locally.** A local stack on the
> camera's network opens the camera directly — [`docs/LOCAL-SETUP.md`](../docs/LOCAL-SETUP.md)
> §9a. The relay below is for the Azure VM only.

Step 0 said a camera on your LAN is not reachable from Azure and gave three options. This is
the **push** option — written out, because it is the only one that needs no router change and
it is what the VM is already set up for. Everything below was **measured on the pilot VM**, not
assumed.

```
  CP Plus camera            laptop on the same LAN              Azure VM
  192.168.x.x  ──RTSP──►    ffmpeg (pulls, then pushes) ──RTMP──►  :1935
                                                                     │
                                                        the stack reads it back
                                                        internally at
                                                        rtsp://mediamtx:8554/phone/live
```

**What is already in place on the VM** — checked, so you are not setting it up:

| | |
| --- | --- |
| RTMP ingest running | `mediamtx` container **up**, port **1935 published** on all interfaces |
| Firewall | the network security group **allows inbound 1935** |
| Ingest path | **`phone/live`**, with one publish account and one read account. More paths are a line in `.env` — `MTX_INGEST_PATHS`, see §0 |
| Camera record | camera **`id 2`** already points at `rtsp://mediamtx:8554/phone/live` |

So you do not need to add a camera in the dashboard at all for a first test. Publish to the
path and camera 2 becomes live.

### The command to run on the laptop

Replace only the camera's own address and password. The publish user and password are **not
written here on purpose** — read them from `.env` on the VM (`MTX_PUBLISH_USER`,
`MTX_PUBLISH_PASS`), or from `/opt/sackcount/SackDetection/ops/mediamtx.yml`.

```bash
ffmpeg -rtsp_transport tcp \
  -i "rtsp://admin:CAMERA_PASS@192.168.1.108:554/cam/realmonitor?channel=1&subtype=1" \
  -an -c:v copy \
  -f flv "rtmp://20.219.133.103:1935/phone/live?user=PUBLISH_USER&pass=PUBLISH_PASS"
```

* `-rtsp_transport tcp` — UDP loses packets over Wi-Fi and you get a smeared picture that
  looks like a detector fault and is not one.
* `-an` — drop audio. Nothing here uses it, and several camera audio codecs cannot go into FLV
  at all, which makes ffmpeg fail for a reason that has nothing to do with video.
* `-c:v copy` — no re-encoding, so an ordinary laptop can do this.

**If it exits complaining about the codec, your camera is sending H.265.** FLV cannot carry it,
and H.265 is a common factory default. Either switch the camera's **sub-stream** to H.264 in
its own web page (**Setting → Camera → Video**), which is better, or re-encode on the laptop,
which costs CPU:

```bash
  -an -c:v libx264 -preset veryfast -tune zerolatency -b:v 1500k
```

> **Do not run the raw command above by hand if you can avoid it.** Use the wrapper for your
> platform — [`ops/push-camera.sh`](push-camera.sh) on macOS and Linux,
> [`ops/push-camera.ps1`](push-camera.ps1) on Windows. They do four things this command does
> not: percent-encode the password (an `@` in it splits the URL at the wrong place and fails
> looking exactly like a wrong password), prove the camera with `ffprobe` before relaying so a
> camera fault and a relay fault cannot be confused, detect H.265 and say so instead of dying
> mid-stream, and restart the relay when it drops — because a mounted camera gets knocked, and
> a silently stopped relay reads as a counting fault. They prompt for credentials rather than
> taking them as arguments, so nothing lands in shell history.

Leave the command running. Closing that terminal stops the stream, and the tile goes Offline
within seconds — which is the system telling the truth, not a fault.

### Then two things, or it will count nothing

Both are the traps from §4 and §5, and camera 2 is currently in both:

1. **`counts_sacks` is `false`** on camera 2. Tick **Sacks** on the camera before starting a
   load, or it streams a perfect picture and contributes nothing to any count.
2. **Its truck bed is a whole-frame placeholder.** Clear it (`fixed_bed_zone: null`) or trace a
   real one. A whole-frame bed is worse than none — see §5 — and it also silently disables
   one of the accuracy rules, because that rule measures a sack against the width of the
   traced bed.

### One thing to know about port 1935

It is open to **the whole internet**, not just to your mill. It is password-protected, so
publishing needs the credential — but anyone may try. Restricting it to your own outbound IP is
a one-line firewall change and it needs an address only you know; the same is true of port 80,
which has no login at all. See `ops/DEPLOY.md` §7. This is recorded rather than changed,
because narrowing a firewall rule on a machine somebody is about to test from is a good way to
lock them out of it.

---

## 1. What to buy

For a **network (IP) camera** such as the CP Plus CP-UNC-TA41L3C-LQ:

| item | why |
| --- | --- |
| **PoE injector** (~₹600–900) or a small **PoE switch** (~₹1,500) | one cable carries data *and* power |
| **Cat6 cable**, camera to injector and injector to router | Cat5e works; Cat6 costs almost the same |

**A USB-Ethernet adapter cannot power the camera** — PoE is 48 V and USB gives 5 V. So an
adapter is not a substitute for the injector or for the camera's 12 V supply.

It *is*, however, a perfectly good way to carry the video: a real adapter is a real network
interface, and RTSP over it is ordinary traffic. §2b is the whole setup written out, and it
is a good one — plugging the camera straight into a laptop is the fastest way to a first
count.

This paragraph previously read *"There is no Ethernet-to-USB path for this camera. An adapter
of that kind neither powers the camera nor carries RTSP."* The second half of that was simply
wrong, and it is corrected here rather than deleted, because it would have talked somebody out
of a setup that works.

**One thing to check before you buy or trust one.** A thin lead with RJ45 on one end and USB-A
on the other and no module in the middle is a **console/rollover cable**, not an adapter: no
chipset, no network interface, nothing will ever appear. A real adapter is a small box
(AX88179, RTL8153 or similar) and your laptop shows **a new network connection appear** when
you plug it in. If no new connection appears, stop there — that is the fault.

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

## 2b. If the camera is plugged straight into your laptop

No router in the path. This is the **fastest route to a first count** and it needs one thing
doing by hand, which is the step everybody misses.

```
  camera ──Cat6── PoE injector ──Cat6── USB-Ethernet adapter ── laptop
                  (or the camera's 12 V supply)                    │
                                                          Wi-Fi still ON — you need it
```

**Leave Wi-Fi on.** The laptop ends up on two networks at once, and that is what makes this
work: the adapter reaches the camera, Wi-Fi reaches the VM, and `ffmpeg` reads from one and
writes to the other. **No IP forwarding and no router configuration** — the bridging happens
in the application, not in the kernel.

### Give the laptop an address, because nothing is handing them out

Plugged into a router the camera is given an IP. Plugged into a laptop **nothing hands out
addresses**, so the camera falls back to its factory static — on CP Plus (a Dahua OEM) almost
always **`192.168.1.108`**. Your laptop has to be put on that subnet manually:

| | |
| --- | --- |
| Windows | Settings → Network → *the new Ethernet adapter* → Edit IP settings → **Manual**, IPv4 on. IP `192.168.1.10`, mask `255.255.255.0`, **gateway blank** |
| macOS | System Settings → Network → *the new adapter* → Details → TCP/IP → Configure IPv4 **Manually**. IP `192.168.1.10`, mask `255.255.255.0`, **router blank**. By command line: `sudo ifconfig en5 192.168.1.10 netmask 255.255.255.0 up` — replace `en5`; `networksetup -listallhardwareports` names the ports, and a USB adapter is the one that appears only when the lead is plugged in. **Not verified — written from `ifconfig(8)` and `networksetup(8)`, not run on a Mac** |
| Linux | `sudo ip addr add 192.168.1.10/24 dev <iface>` then `sudo ip link set <iface> up`. `ip -brief link` names the interfaces |

Leave the gateway / router **empty**. Filling it in points the laptop's default route down a
cable with no internet on it, and Wi-Fi stops working.

> **macOS is stricter about this than Windows.** It ranks network services in a fixed order
> (System Settings → Network → ⋯ → Set Service Order) and sends default-route traffic to the
> highest one that has a router. Give the camera adapter a router and it can outrank Wi-Fi,
> which takes the machine off the internet while the relay still needs it. Leaving it blank is
> what keeps both networks working at once.

Then `ping 192.168.1.108`.

> **The clash to watch for.** Home and office routers very often use `192.168.1.x` themselves.
> If your Wi-Fi is on that range too, the two collide and traffic goes to the wrong interface.
> Fix it from the camera's side once you are logged in: move the **camera** to an unused range
> such as `10.10.10.108`, and set the adapter to `10.10.10.10`.

### If the ping fails

1. **CP Plus IPC Config Tool** (Windows; it is Dahua's *ConfigTool*). **The right tool for
   this.** It discovers cameras by broadcast, so it finds them *even when the subnet is
   wrong* — which on a direct link is the usual state — and it can change the camera's IP from
   inside itself. Try this before anything else. **There is no macOS build.** On a Mac the
   substitutes are the scripts below, or borrowing a Windows machine once to set a static
   address on the camera and never needing the tool again.
2. The ARP table, about a minute after powering the camera. The command differs:
   `arp -an` on macOS, `ip neigh` on Linux (which has no `arp` on a minimal install),
   `arp -a` on Windows. **[`ops/find-camera.sh`](find-camera.sh)** does the right one for you
   and matches by MAC — and by MAC is how you want to search, because the address moves.
3. `nmap -sn 192.168.1.0/24`, once the laptop is static on that range.
   `brew install nmap` on macOS, `sudo apt install nmap` on Linux.

### The password is one you set, not one you find

There is nothing to discover. Current firmware ships **un-activated**: the first visit to the
camera's web page forces you to create the admin password. Older units accept `admin`/`admin`
once and then force a change. A second-hand camera whose password nobody has needs the physical
**reset** button held 10–15 s while powered.

**The page to use is the camera's own: `http://192.168.1.108` in a browser.**

> **Not the cloud apps.** gCMOB, gDMSS and Easy4ip reach the camera through CP Plus's servers by
> serial number and **never expose a LAN RTSP address**. They are a dead end for this, however
> convenient they look.

From there, carry on at §3 for the RTSP path, and use §0b's `ffmpeg` command to push it to the
VM — the address in the `-i` argument is just the camera's own, exactly as VLC proved it.

---

## 3. Get the RTSP link, and prove it before touching this system

Open `http://<camera-ip>` in a browser and log in. The factory default is commonly
`admin` / `admin`, and the camera will **force a password change on first login**. Set
one and write it down — you will need it in the URL.

> ### ⚠ Read the stream path off the camera's own page. Do not guess it, and do not sweep for it.
>
> **This is the single biggest time-saver in this document.**
>
> The documented Dahua path for CP Plus is `/cam/realmonitor?channel=1&subtype=1`. On the
> first real camera it returned **404**. So did eleven other documented candidates —
> **twelve paths tried, twelve 404s**, one after another, each taking a minute.
>
> The path that actually worked was:
>
> ```
> /video/live?channel=1&subtype=1
> ```
>
> **The camera prints its own correct format**, on its web page under
> **Setting → Network → Port**, beside the RTSP port. One page. Read it off there *first*
> and the entire sweep below never happens.
>
> (Older firmware and other documentation put this under *Setup → Network → RTSP*. If the
> page is not where this says, look for whichever Network page shows the RTSP port number —
> the format string sits next to it.)

CP Plus is a Dahua OEM, so the stream address is *often*:

```
rtsp://admin:YOURPASS@<camera-ip>:554/cam/realmonitor?channel=1&subtype=1
```

…and was not, on the camera this was measured against. Take the format from the camera.

* `subtype=0` — main stream, full resolution
* `subtype=1` — sub-stream, smaller

**Use `subtype=1`.** The deployment VM has 4 vCPUs, and analysis is the bottleneck, not
the network. A 1080p main stream buys nothing a sub-stream does not, and costs frame
rate you will notice. The same is true on a laptop.

### Two settings on the camera that make a correct URL fail

Both were hit on the first real camera, and both produce errors that point nowhere near the
cause.

**`RTSP over TLS`, under Setting → System → Safety → System Service.** Factory-enabled on at
least some CP Plus firmware. With it on, the camera accepts the TCP connection on 554 and then
**resets it the instant a plaintext RTSP request arrives** — no `401`, no `404`, no response
line at all. In ffmpeg that surfaces as:

```
[tcp] Successfully connected to 192.168.137.50 port 554
[rtsp] Failed reading RTSP data: Error number -10054 occurred
```

`-10054` is `WSAECONNRESET`. Nothing in it suggests TLS, and it is indistinguishable at a
glance from a wrong password, a connection limit or a firewall. The tell is that the reset
arrives **before any RTSP status line** — a wrong password gets you a `401`, so no response at
all means the conversation never started.

**Untick it.** This is not a workaround: `ffmpeg`, `mediamtx` and the OpenCV reader inside the
counting workers all speak plain RTSP, and `rtsps://` is not a supported transport anywhere in
this product. The link that actually crosses the internet — the relay in §0b — stays
authenticated regardless.

**`Digest Algorithm for Authentication`** sits on the same page and is worth knowing about for
the same reason: it changes how credentials are answered, and getting it wrong looks like a
password problem rather than a settings problem.

**H.265 on the sub-stream, under *Setting → Camera → Video*.** **H.265 is a common factory
default and it cannot be stream-copied into FLV**, which is the container the RTMP relay in
§0b uses. ffmpeg exits complaining about the codec, and nothing in the message suggests the
camera's own encoder setting is the thing to change.

**Set the sub-stream to H.264 there.** That is better than re-encoding, which costs CPU on the
relaying machine for no gain. `ops/push-camera.sh` and `ops/push-camera.ps1` both detect H.265
in the `ffprobe` output and refuse to start rather than failing halfway, and both offer a
re-encode switch if you cannot change the camera.

> This constraint is **the relay's**, not the counting stack's. A local stack reads the RTSP
> stream directly and H.265 is not in its way — see
> [`docs/LOCAL-SETUP.md`](../docs/LOCAL-SETUP.md) §9a. Normalise it to H.264 anyway while you
> are in the settings; the sub-stream is small either way.

### Reading the errors in the order they arrive

Each of these is *progress* over the one above it, which is the useful thing to know when you
are staring at a terminal wondering whether you are getting closer:

| what ffmpeg says | what it means | what to do |
| --- | --- | --- |
| `Failed reading RTSP data … -10054` | reset before any reply — RTSP is not serving plaintext | untick **RTSP over TLS** |
| `401 Unauthorized` | RTSP works, the password did not | check it; a password with `@` must be `%40` in the URL |
| `404 Not Found` | RTSP works, the password worked, the **path** is wrong | **read the path off the camera — *Setting → Network → Port***. Only sweep if that page is unreadable |
| a moving `frame=` counter | it works | leave the window open |

### Finding the stream path when the documented one 404s

**Read it off the camera first.** *Setting → Network → Port* prints the camera's own RTSP
format string. On the one camera this was measured on, that page said
`/video/live?channel=1&subtype=1` and **all twelve** of the candidates below returned 404 —
including the documented Dahua path. Sweeping found nothing that reading would not have found
in ten seconds.

Sweep only when you cannot get into the camera's web page at all — and if you are using the
wrapper scripts, **you do not have to sweep by hand at all**:
[`ops/push-camera.sh`](push-camera.sh) and [`ops/push-camera.ps1`](push-camera.ps1) sweep
their own twelve-candidate list whenever the configured path returns 404, print which one
answered, use it for that run, and tell you to pass it as `--stream-path` / `-StreamPath`
next time. They also point you at *Setting → Network → Port* first, for the same reason this
section does. The loops below are for when you are working without them.

**macOS / Linux:**

```bash
# Percent-encode the password: @ becomes %40. See the warning in section 0b.
for p in \
  "/video/live?channel=1&subtype=1" \
  "/cam/realmonitor?channel=1&subtype=0" "/cam/realmonitor?channel=1&subtype=1" \
  "/cam/realmonitor?channel=1&subtype=2" "/Streaming/Channels/101" \
  "/Streaming/Channels/102" "/live" "/live/ch0" "/h264/ch1/main/av_stream" \
  "/stream1" "/video1" "/media/video1" "/11" "/12"
do
  if out=$(ffprobe -v error -rtsp_transport tcp -timeout 5000000 \
             -show_entries stream=codec_name,width,height -of csv=p=0 \
             "rtsp://admin:PASSWORD@CAMERA_IP:554$p" 2>&1); then
    printf 'WORKS -> %s   (%s)\n' "$p" "$out"
  fi
done
```

**Windows:**

```powershell
$paths = @(
  "/video/live?channel=1&subtype=1",
  "/cam/realmonitor?channel=1&subtype=0", "/cam/realmonitor?channel=1&subtype=1",
  "/cam/realmonitor?channel=1&subtype=2", "/Streaming/Channels/101",
  "/Streaming/Channels/102", "/live", "/live/ch0", "/h264/ch1/main/av_stream",
  "/stream1", "/video1", "/media/video1", "/11", "/12"
)
foreach ($p in $paths) {
  $u = "rtsp://admin:PASSWORD@CAMERA_IP:554$p"
  $out = & ffprobe -v error -rtsp_transport tcp -timeout 5000000 `
           -show_entries stream=codec_name,width,height -of csv=p=0 $u 2>&1
  if ($LASTEXITCODE -eq 0) { "WORKS -> $p   ($out)" }
}
```

`/video/live?channel=1&subtype=1` is first in both lists because it is the one that has
actually been seen to work on this hardware. Percent-encode the password. Whatever prints
`WORKS` is the path; pass it as `--stream-path` to `ops/push-camera.sh`, or `-StreamPath` to
`ops/push-camera.ps1`.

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

**It takes about ten seconds and the box says how long.** Saving a camera is a probe, not
a save: the server opens the stream, waits up to 8 s for a picture, and if none comes
dials the address once more to work out why. The box counts the seconds and states the
worst case, so a long wait is not the same thing as a hang. It is not stuck; wait for it.

**For a CCTV camera the refusal now says which of three things happened**, and they need
three different actions:

| what you read | what it means | what to do |
| --- | --- | --- |
| *this server cannot reach that address at all* | no reply of any kind came back. The address is almost certainly correct and simply not reachable from a data centre | **§0b above.** Push the stream to the VM; nothing about the camera needs changing |
| *refused the connection* | the host IS there and nothing is serving on that port | check the camera's RTSP port, and that RTSP is switched on in the camera |
| *something IS listening there* | the address and port are right and what came back was not a readable stream | check the username, password and the stream path after the host |

The first of those is the one a mill LAN produces, and before this it read the same as a
mistyped password — which sent the first person who tried it to check a password that was
never wrong.

**The one field that will catch you: `counts_sacks` defaults to `false`.**

A camera saved without it streams a picture, appears healthy, shows a live tile — and
contributes **nothing** to any load's count. The camera already on the pilot VM is in
exactly that state. If you are adding through the API rather than the screens, send it:

```json
{"name":"Unload North CCTV","area_id":1,
 "stream_url":"rtsp://admin:PASS@10.0.0.42:554/cam/realmonitor?channel=1&subtype=1",
 "kind":"RTSP","counts_sacks":true,"is_primary":true}
```

`is_primary: true` demotes whatever was primary before, which is what you want when
replacing a test camera. Unknown keys are refused with a 422 naming the key, so a typo
cannot silently do nothing.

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

### A bed that is the whole frame is worse than no bed

The camera on the pilot VM has a `fixed_bed_zone` of
`[[0.02,0.02],[0.98,0.02],[0.98,0.98],[0.02,0.98]]` — **the entire picture**, byte-identical
to its watched region. Somebody stored a placeholder to get past the form.

It is worse than leaving it empty, for two reasons that are easy to miss:

* **It silences the diagnostics.** A load that counts zero is explained when *no bed was
  traced* — and one is traced here. Or when *the bed sits outside the watched part* — and
  here they are the same shape. So a zero on that camera is still a **silent** zero,
  which is the exact failure the explanation was built to remove.
* **It disables automatic load start.** Any zone of three or more points makes the system
  treat the camera as pointed into a bed, so the loading point reports
  `auto_sessions_possible: false` even with "start a load on its own" switched on.

Clear it by sending `fixed_bed_zone: null` — omitting the field does the same thing — or
trace a real one. Do not leave a rectangle covering the frame.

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
