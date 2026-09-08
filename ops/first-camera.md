# Connecting cameras

Written for somebody standing in front of a mill with a camera in one hand and no
knowledge of this repository. **Any make, any number of them.**

Everything here has been measured on this system or read off its deployed code. Where
something comes from a manufacturer's documentation rather than from a run, it says so at
the point of use — that marking is not decoration, and this document has already been
wrong once in a way it now records rather than hides.

**Two things decide whether you get a count at all**, and neither is the camera:

1. **§0 — where the counting stack runs relative to the camera.** Get this wrong and a
   perfectly good address fails with an error that reads like a wrong password. It cost a
   day.
2. **§5 — tracing the truck bed.** A camera can be perfectly connected, streaming a sharp
   picture, and count against the whole frame for ever because the bed was never traced —
   every sack anywhere in shot, including ones that never went onto a truck. That was the
   single largest defect found in this product. It is now *reported* rather than silent, and
   the total is no longer zero, which is more useful and more dangerous: a wrong number looks
   like a right one, where a zero at least looked wrong.

Everything between those two is easier than it looks.

| If you want | Go to |
|---|---|
| To know which of two completely different setups you are doing | **§0** |
| The RTSP address for a camera of any make | **§3**, then [`ops/camera-brands.md`](camera-brands.md) |
| To add a second, third or fourth camera | **§7** |
| Something is broken and you want the fix, not the theory | **§8** |
| The specific camera this guide was learned on | **§9** |

---

## 0. First: can the stack reach the camera?

**Read this before buying anything. It decides which of two completely different setups
you are doing, and almost everything else in this document follows from it.**

An address like `192.168.x.x` means *"on the network of whoever is asking"*. So the same
URL, unchanged, works or fails depending only on where the asking happens:

| Asking from | The camera's address | What happens |
|---|---|---|
| **a laptop or mill PC on the camera's own network** | `rtsp://192.168.x.x/…` | **connects.** Add the camera, paste the link, save. No relay, no extra parts |
| **a server in a data centre** (the deployed Azure VM) | `rtsp://192.168.x.x/…` — the same URL | **fails.** Measured from inside the deployed api container: 8.0 s, then `ok=False`, `failure=not_decodable`, `Stream timeout triggered after 8012.8 ms` |

Nothing was wrong with the camera in the second row. The packets had nowhere to go.

**So:**

| Where your stack runs | What you need |
|---|---|
| **On the camera's network** — a laptop or mill PC on the mill LAN | **nothing extra.** Skip §0b entirely. Go §1 → §2 → §3 → §4 → §5 → §6 |
| **In a data centre**, or on any network with no route to the camera | **the relay in §0b.** Something on the mill LAN pulls from the camera and pushes out to the stack |

Three ways to close the gap, if your stack cannot reach the camera. Pick one before you
buy anything.

| Option | What it means | When it is right |
| --- | --- | --- |
| **Run the stack on the LAN** | the stack runs on a laptop or mill PC on the camera's own network, so it reaches the camera directly | **the simplest by a wide margin, and the one to try first.** No relay, no ffmpeg, no ingest credentials, no open ports. [`docs/LOCAL-SETUP.md`](../docs/LOCAL-SETUP.md) §9a is the whole path |
| **Push to the stack** | something on the mill LAN pushes the stream *out* to the stack's RTMP port 1935. Nothing inbound needs opening | when the stack has to stay in a data centre. **§0b** |
| **Port-forward** | your router forwards a port to the camera, and the camera's RTSP is exposed to the internet | fastest to try, worst to keep — it puts a camera with a default-ish password on the public internet. Not recommended and not documented further here |

> **This is the distinction that cost a day.** A camera on a mill LAN reported *"the
> stream could not be opened"*, which reads exactly like a mistyped password, and sent
> somebody to check a password that was never wrong. The dashboard now names the three
> cases apart (§4), and this section exists so you never meet them.

> **If you have read §0b, or [`ops/push-camera.sh`](push-camera.sh), and concluded that
> relaying is part of connecting a camera — it is not.** It is for one case only: the
> stack cannot reach the camera.

---

## 0b. Pushing a camera to a stack that cannot reach it — the relay

> **Skip this whole section if the stack is on the camera's network.** A local stack opens
> the camera directly — [`docs/LOCAL-SETUP.md`](../docs/LOCAL-SETUP.md) §9a. Everything
> below exists **only** because a data-centre server cannot.

A machine that is on **both** networks bridges them **in the application** — no IP
forwarding, no router change, no port forwarding, no kernel routing. `ffmpeg` reads from
one network and writes to the other.

```
  any camera, any make          a laptop on the same LAN            the counting stack
  192.168.x.x  ──RTSP──►    ffmpeg (pulls, then pushes) ──RTMP──►  :1935
                                                                     │
                                                        the stack reads it back
                                                        internally at
                                                        rtsp://mediamtx:8554/<path>
```

### Use the wrapper, not the raw command

| Platform | Script |
|---|---|
| **macOS / Linux** | [`ops/push-camera.sh`](push-camera.sh) |
| **Windows** | [`ops/push-camera.ps1`](push-camera.ps1) |

They do five things a hand-typed `ffmpeg` line does not:

* **percent-encode the password** — a `/` in it destroys the URL outright (§3d, measured);
* **prove the camera with `ffprobe` first**, so a camera fault and a relay fault cannot be
  confused;
* **detect H.265 and say so**, instead of dying halfway through with a codec message that
  names nothing you can act on;
* **sweep the twelve known stream paths** when the configured one returns `404`, print
  which answered, and tell you to pass it as `--stream-path` / `-StreamPath` next time;
* **restart the relay when it drops** — a mounted camera gets knocked, and a silently
  stopped relay reads as a counting fault.

They **prompt** for credentials rather than taking them as arguments, and refuse
`--camera-pass` explicitly: a password in `argv` is readable by every process on the
machine and lands in shell history.

### The raw command, for when you need to understand what the wrapper does

```bash
ffmpeg -rtsp_transport tcp \
  -i "rtsp://admin:CAMERA_PASS@<camera-ip>:554/<stream-path>" \
  -an -c:v copy \
  -f flv "rtmp://<stack-host>:1935/<ingest-path>?user=PUBLISH_USER&pass=PUBLISH_PASS"
```

* `-rtsp_transport tcp` — UDP loses packets over Wi-Fi and you get a smeared picture that
  looks like a detector fault and is not one.
* `-an` — drop audio. Nothing here uses it, and several camera audio codecs cannot go into
  FLV at all, which makes ffmpeg fail for a reason that has nothing to do with video.
* `-c:v copy` — no re-encoding, so an ordinary laptop can do this.

The publish credentials are **not written here on purpose** — read them from `.env`
(`MTX_PUBLISH_USER`, `MTX_PUBLISH_PASS`) or from `ops/mediamtx.yml` on the stack's host.

**If it exits complaining about the codec, the camera is sending H.265.** FLV cannot carry
it. §3c is the fix, and switching the camera to H.264 is better than the re-encode
alternative:

```bash
  -an -c:v libx264 -preset veryfast -tune zerolatency -b:v 1500k
```

Leave the command running. Closing that terminal stops the stream and the tile goes
Offline within seconds — which is the system telling the truth, not a fault.

### One ingest path per camera

`MTX_INGEST_PATHS` in `.env` is a comma-separated list, one entry per camera, each
`app/stream` — **both** segments, because MediaMTX builds the path from the whole RTMP
URL. Then `./ops/make-ingest-config.sh` renders it. §7 covers several cameras properly;
three things about the list matter whatever the count:

* **It is positional.** Entry 1 takes `MTX_PUBLISH_USER` / `MTX_PUBLISH_PASS`, entry *N*
  takes `MTX_PUBLISH_USER_N` / `MTX_PUBLISH_PASS_N`, so **reordering the list moves the
  credentials between paths**. Swap two entries and both cameras still authenticate and
  both still publish — into each other's streams. The generator **prints which credential
  went to which path on every run** precisely because it cannot validate what you meant.
  That printout is the check. Read it.
* **Never two cameras on one path.** MediaMTX accepts the second publisher, the worker
  reads whichever frames arrive, both cameras go on looking healthy, and the count is
  wrong with nothing reporting it. The generator refuses a repeated path and a shared
  publish user for exactly this.
* **The publish password cannot be percent-encoded.** It travels as `?user=&pass=` on the
  RTMP URL, which has no other way to carry one, so `: # & = ?` and spaces are **refused**
  rather than escaped. Letters, digits and `-_` only, twelve characters or more.

Applying a change recreates the container, so **anything publishing at that moment is
dropped** and its tile reads Offline until it reconnects. Nothing else in the stack
restarts. Do it deliberately, not mid-load.

Full detail in [`ops/phone-over-internet.md`](phone-over-internet.md) §1b and
[`.env.example`](../.env.example).

### One thing to know about port 1935

On the deployed VM it is open to **the whole internet**, not just to your mill. It is
password-protected, so publishing needs the credential — but anyone may try. Restricting
it to your own outbound address is a one-line firewall change; the same is true of port
80, which has no login at all. See `ops/DEPLOY.md` §7.

---

## 1. What you need

Nothing here is brand-specific. Any camera that serves RTSP will do, and §3 is how you
find its address whatever the badge on it says.

| Item | Why |
| --- | --- |
| **The camera** — any make that serves RTSP | which is almost all of them. See [`ops/camera-brands.md`](camera-brands.md) |
| **PoE injector** (~₹600–900) or a small **PoE switch** (~₹1,500) | one cable carries data *and* power. Not needed if the camera has its own 12 V supply |
| **Cat6 cable**, camera to injector and injector to router | Cat5e works; Cat6 costs almost the same |

```
  camera ──Cat6── PoE injector  (the "PoE" / "P+D" port)
                       │
                       │ Cat6, from the "LAN" / "Data" port
                       ▼
                   your router
```

Both ports are labelled on the injector and swapping them does nothing — no damage, no
picture. **Check the labels before assuming a fault**; a picture that never appears and a
tile that says Offline is exactly what swapped injector ports look like.

**A USB-Ethernet adapter cannot power the camera** — PoE is 48 V and USB gives 5 V. So an
adapter is not a substitute for the injector or for the camera's 12 V supply. It *is*,
however, a perfectly good way to carry the video: a real adapter is a real network
interface, and RTSP over it is ordinary traffic. §2b is that setup written out, and it is
the fastest route to a first count.

> **Check this before you trust an adapter.** A thin lead with RJ45 on one end and USB-A
> on the other and no module in the middle is a **console/rollover cable**, not an
> adapter: no chipset, no network interface, nothing will ever appear. A real adapter is a
> small box (AX88179, RTL8153 or similar) and your laptop shows **a new network connection
> appear** when you plug it in. If no new connection appears, stop there — that is the
> fault.

**The zero-hardware alternative**, worth doing first if the injector has not arrived: an
Android phone with the **IP Webcam** app. Press *Start server*, read the address off the
bottom of its screen, and skip to §4 with the IP Webcam camera type. It proves the whole
chain — network, probe, relay, browser, counting — before any cable exists.

---

## 2. Find the camera on the network

Power it and give it thirty seconds. Then, in rough order of how well each works:

| Method | Notes |
|---|---|
| **The router's admin page** → *Connected devices* / *DHCP clients* | works when the camera got a lease. The quickest thing to try |
| **The maker's own discovery tool** | finds cameras with **no lease at all**, because it discovers by broadcast rather than by address. Dahua/CP Plus ship *ConfigTool* / *IPC Config Tool* — **used, and it worked**; Hikvision *SADP*, Axis *AXIS IP Utility*, and the Reolink and Tapo phone apps are **from vendor documentation, not used here**. **Windows-only for most makes** |
| **ONVIF discovery** | make-independent, and it can hand you the RTSP address as well as the IP — [`ops/camera-brands.md`](camera-brands.md). Multicast, so it does not cross routers |
| **[`ops/find-camera.sh`](find-camera.sh)** (macOS/Linux) / **[`ops/find-camera.ps1`](find-camera.ps1)** (Windows) | sweeps the subnet and reads the ARP table. With no `--mac` it **lists every device that answered**, each with its hardware address and its URLs; with `--mac` it picks out the one you name, which is what you want once a camera is mounted, because its IP moves and its MAC does not |

**First list, then narrow.** With no MAC the script prints everything on the subnet, which
is the only thing it can usefully do before you have read a label — and the only thing you
want when there are four cameras up a wall and you do not yet know which is which:

```
./ops/find-camera.sh  --subnet 192.168.1
.\ops\find-camera.ps1 -Subnet 192.168.1
```

Not everything it lists is a camera. Your own machine and the router answer ARP as well;
open each `http://` address to see which ones show a camera login.

**Then search by MAC, not by address.** A camera on DHCP moves: one unit was observed on
four different addresses in a single afternoon, because every DHCP server resets its lease
table when it restarts or a cable is unplugged, and both happen repeatedly while a camera
is being mounted. A hardware address does not change.

```
./ops/find-camera.sh  --mac aa:bb:cc:dd:ee:ff --subnet 192.168.1
.\ops\find-camera.ps1 -Mac aa-bb-cc-dd-ee-ff -Subnet 192.168.1
```

Any spelling of the MAC works — colons, dashes, either case, or the twelve run-together
digits printed on the label. macOS `arp` drops leading zeros (`0:15:5d:1:2:3`); that form
is accepted too, and is printed back in full.

The two are twins and print the same thing. **Then stop it moving:** set a static address
in the camera — commonly *Network → TCP/IP → Mode Static* — and neither script is needed
again.

> **A camera that never answers a ping may still be there.** Some firmware ignores ICMP
> completely while answering ARP perfectly, because ARP is how the packet gets addressed
> at all. Both scripts read the ARP table for that reason and discard the ping replies.

If the camera came up on a **fixed factory address** (Dahua and its OEMs commonly
`192.168.1.108`) and your router hands out a different range, either set the camera to
DHCP from its web page, or put your laptop temporarily on the camera's range to reach it —
which is §2b.

### The password is one you set, not one you find

There is nothing to discover. Current firmware on most makes ships **un-activated**: the
first visit to the camera's web page forces you to create the admin password. Older units
accept a factory default such as `admin`/`admin` once and then force a change. A
second-hand camera whose password nobody has needs the physical **reset** button held
10–15 s while powered.

**The page to use is the camera's own — `http://<camera-ip>` in a browser.**

> **Not the maker's cloud app.** gCMOB, gDMSS, Easy4ip, Reolink and Tapo's phone apps all
> reach the camera through the manufacturer's servers by serial number, and **none of them
> exposes a LAN RTSP address**. They are a dead end for this, however convenient they
> look. The exception is Tapo, where the app is where you *create* the RTSP credential —
> but you still read the address off the camera, not the app.

---

## 2b. If the camera is plugged straight into your laptop

No router in the path. This needs one thing doing by hand, which is the step everybody
misses.

```
  camera ──Cat6── PoE injector ──Cat6── USB-Ethernet adapter ── laptop
                  (or the camera's 12 V supply)                    │
                                                          Wi-Fi still ON — you need it
```

**Leave Wi-Fi on.** The laptop ends up on two networks at once, and that is what makes
this work: the adapter reaches the camera, Wi-Fi reaches the internet, and the stack — or
`ffmpeg` — reads from one and writes to the other.

### Give the laptop an address, because nothing is handing them out

Plugged into a router, the camera is given an IP. Plugged into a laptop **nothing hands
out addresses**, so the camera falls back to its factory static. Your laptop has to be put
on that subnet manually:

| | |
| --- | --- |
| Windows | Settings → Network → *the new Ethernet adapter* → Edit IP settings → **Manual**, IPv4 on. IP `192.168.1.10`, mask `255.255.255.0`, **gateway blank**. **Not verified — written from the Windows settings UI, not run** |
| macOS | System Settings → Network → *the new adapter* → Details → TCP/IP → Configure IPv4 **Manually**. IP `192.168.1.10`, mask `255.255.255.0`, **router blank**. By command line: `sudo ifconfig en5 192.168.1.10 netmask 255.255.255.0 up` — replace `en5`; `networksetup -listallhardwareports` names the ports, and a USB adapter is the one that appears only when the lead is plugged in. **Not verified — written from `ifconfig(8)` and `networksetup(8)`, not run on a Mac** |
| Linux | `sudo ip addr add 192.168.1.10/24 dev <iface>` then `sudo ip link set <iface> up`. `ip -brief link` names the interfaces. **Not verified — this host has no `ip` command installed** |

Replace `192.168.1.x` with whatever range the camera's factory address is on.

**Leave the gateway / router empty.** Filling it in points the laptop's default route down
a cable with no internet on it, and Wi-Fi stops working.

> **macOS is stricter about this than Windows.** It ranks network services in a fixed
> order (System Settings → Network → ⋯ → Set Service Order) and sends default-route
> traffic to the highest one that has a router. Give the camera adapter a router and it can
> outrank Wi-Fi, which takes the machine off the internet while the relay still needs it.
> Leaving it blank is what keeps both networks working at once.

Then ping the camera's address.

> **The clash to watch for.** Home and office routers very often use `192.168.1.x`
> themselves. If your Wi-Fi is on that range too, the two collide and traffic goes to the
> wrong interface. Fix it from the camera's side once you are logged in: move the
> **camera** to an unused range such as `10.10.10.108`, and set the adapter to
> `10.10.10.10`.

### If the ping fails

1. **The maker's discovery tool**, if there is one for your make (§2). It discovers by
   broadcast, so it finds cameras *even when the subnet is wrong* — which on a direct link
   is the usual state — and most of them can change the camera's IP from inside the tool.
   Try this before anything else. **Most are Windows-only.** On a Mac the substitutes are
   the scripts below, or borrowing a Windows machine once to set a static address on the
   camera and never needing the tool again.
2. **The ARP table**, about a minute after powering the camera. The command differs by
   platform — `arp -an` on macOS, `ip neigh` on Linux (which has no `arp` on a minimal
   install), `arp -a` on Windows. [`ops/find-camera.sh`](find-camera.sh) and
   [`ops/find-camera.ps1`](find-camera.ps1) run the right one for you, list everything they
   find, and narrow to one camera when you pass its MAC.
3. **`nmap -sn 192.168.1.0/24`**, once the laptop is static on that range.
   `brew install nmap` on macOS, `sudo apt install nmap` on Linux. **Not verified — nmap
   is not installed on this host.**

From here, carry on at §3.

---

## 3. Get the RTSP address

**Four methods, and they are in this order for a reason.** Work down the list and stop at
the first that answers. Almost everybody stops at step 1.

### 3.1 — Read it off the camera's own page. Start here.

> ### ⚠ This is the single biggest time-saver in this document.
>
> **The camera prints its own correct RTSP format on its own web page.** Open
> `http://<camera-ip>`, log in, and find the page showing the RTSP **port number** — the
> format string sits beside it.
>
> On the first real camera connected to this system, the **documented** address for its
> make returned `404`. So did eleven other documented candidates — **twelve paths tried,
> twelve refusals**, each taking a minute. The camera's own page had the right answer on
> it the whole time.
>
> Where that page lives, by make, is in
> [`ops/camera-brands.md`](camera-brands.md). It is commonly *Setting → Network → Port* or
> *Configuration → Network → Advanced*. If your camera's menus do not match, look for
> **whichever network page shows the RTSP port number** — the format string sits next to
> it.

### 3.2 — Ask the camera over ONVIF

Make-independent, and it answers for the firmware in front of you rather than for the make
in general. `GetStreamUri` is the call; the tools that make it are listed in
[`ops/camera-brands.md`](camera-brands.md). **Not executed here** — this host has no camera
on it.

### 3.3 — Look up the make

[`ops/camera-brands.md`](camera-brands.md) — Hikvision, Dahua and its OEMs (CP Plus,
Amcrest), Axis, Reolink, TP-Link/Tapo, Uniview and others. **One row in that table is
verified on hardware and every other row is transcribed from vendor documentation**, and
the table says which is which on every line. A make is a good guess and never a promise:
the documented Dahua path failed on a Dahua OEM.

### 3.4 — Sweep the candidates

Only when you cannot get into the camera's web page at all.

**If you are using the wrapper scripts you do not have to sweep by hand:**
[`ops/push-camera.sh`](push-camera.sh) and [`ops/push-camera.ps1`](push-camera.ps1) sweep
their own twelve-candidate list whenever the configured path returns `404`, print which
one answered, use it for that run, and tell you to pass it as `--stream-path` /
`-StreamPath` next time.

By hand — **macOS / Linux**:

```bash
# Percent-encode the password first: / ? # MUST be encoded. See §3d.
for p in \
  "/cam/realmonitor?channel=1&subtype=1" "/cam/realmonitor?channel=1&subtype=0" \
  "/video/live?channel=1&subtype=1" "/video/live?channel=1&subtype=0" \
  "/Streaming/Channels/102" "/Streaming/Channels/101" \
  "/axis-media/media.amp" "/h264Preview_01_sub" "/h264Preview_01_main" \
  "/stream2" "/stream1" "/media/video2" "/media/video1" \
  "/live" "/live/ch0" "/h264/ch1/main/av_stream" "/video1" "/videoMain" "/live.sdp"
do
  if out=$(ffprobe -v error -rtsp_transport tcp -timeout 5000000 \
             -show_entries stream=codec_name,width,height -of csv=p=0 \
             "rtsp://admin:PASSWORD@CAMERA_IP:554$p" 2>&1); then
    printf 'WORKS -> %s   (%s)\n' "$p" "$out"
  fi
done
```

**Windows**:

```powershell
$paths = @(
  "/cam/realmonitor?channel=1&subtype=1", "/cam/realmonitor?channel=1&subtype=0",
  "/video/live?channel=1&subtype=1", "/video/live?channel=1&subtype=0",
  "/Streaming/Channels/102", "/Streaming/Channels/101",
  "/axis-media/media.amp", "/h264Preview_01_sub", "/h264Preview_01_main",
  "/stream2", "/stream1", "/media/video2", "/media/video1",
  "/live", "/live/ch0", "/h264/ch1/main/av_stream", "/video1", "/videoMain", "/live.sdp"
)
foreach ($p in $paths) {
  $u = "rtsp://admin:PASSWORD@CAMERA_IP:554$p"
  $out = & ffprobe -v error -rtsp_transport tcp -timeout 5000000 `
           -show_entries stream=codec_name,width,height -of csv=p=0 $u 2>&1
  if ($LASTEXITCODE -eq 0) { "WORKS -> $p   ($out)" }
}
```

Whatever prints `WORKS` is the path. The list is wider than the scripts' twelve — it adds
Axis, Reolink, Foscam and Vivotek shapes, which the scripts do not carry.

**The `ffprobe` invocation above was executed here** against an unroutable address, which
confirms these flags are accepted by this build and that it exits non-zero rather than
hanging. The **loops around it** have not been run against a camera, because there is no
camera on this host.

### 3b. Which stream, and prove it before touching the dashboard

**Use the camera's second (smaller) stream, not its main one.** Looking at the picture is
the slow part, not carrying it — measured, and §7 has the figures. A 1080p main stream
costs frame rate you will notice and buys nothing a smaller stream does not.

Then prove the address outside this system, which separates two faults that look identical
from the dashboard and one of which is not ours:

```bash
ffprobe -v error -rtsp_transport tcp -timeout 8000000 \
  -select_streams v:0 -show_entries stream=codec_name,width,height -of default=nw=1 \
  "rtsp://admin:PASSWORD@<camera-ip>:554/<stream-path>"
```

Executed here against an unroutable address, to show what a clean failure looks like:

```
$ ffprobe -v error -rtsp_transport tcp -timeout 3000000 -select_streams v:0 \
    -show_entries stream=codec_name,width,height -of default=nw=1 \
    "rtsp://admin:EXAMPLE%40pass@192.0.2.1:554/Streaming/Channels/102"
[tcp @ 0x…] Connection to tcp://192.0.2.1:554?timeout=3000000 failed: Connection refused
rtsp://admin:EXAMPLE%40pass@192.0.2.1:554/Streaming/Channels/102: Connection refused
$ echo $?
1
```

Working, it prints `codec_name`, `width` and `height` instead. **VLC does the same job with
no terminal** — *Media → Open Network Stream*, paste the URL. If VLC shows a picture, the
address is right and any later failure belongs to this system.

> **`ffprobe` echoes the URL, password included, into its own error text** — visible in the
> transcript above. Do not paste that line into a chat or a ticket without deleting the
> credential. `ops/push-camera.sh` masks it before printing; a command you type yourself
> does not.

### 3c. Settings on the camera that break a correct address

Every one of these produces an error that points nowhere near the cause. The first two
were **hit on real hardware**; the rest are the same class of problem and are marked.

**Transport-layer encryption on the RTSP port.** On Dahua and its OEMs this is
**`RTSP over TLS`**, under *Setting → System → Safety → System Service*, and it is
**factory-enabled on at least some firmware** — measured. Other makes call it *HTTPS
only*, *secure RTSP* or *RTSPS*. With it on, the camera accepts the TCP connection on 554
and then **resets it the instant a plaintext RTSP request arrives** — no `401`, no `404`,
no response line at all:

```
[tcp] Successfully connected to <camera-ip> port 554
[rtsp] Failed reading RTSP data: Error number -10054 occurred
```

`-10054` is `WSAECONNRESET`. Nothing in it suggests encryption, and it is indistinguishable
at a glance from a wrong password, a connection limit or a firewall. **The tell is that the
reset arrives before any RTSP status line** — a wrong password gets you a `401`, so no
reply at all means the conversation never started.

**Untick it.** This is not a workaround: `ffmpeg`, `mediamtx` and the OpenCV reader inside
the counting workers all speak plain RTSP, and **`rtsps://` is not a supported transport
anywhere in this product**. The link that crosses the internet — the relay in §0b — stays
authenticated regardless.

**H.265, commonly on by default.** *Setting → Camera → Video* on Dahua-style menus; the
video or encode page on any make. Measured on the first real camera and true of many:
**H.265 is a common factory default and it cannot be stream-copied into FLV**, which is
the container the relay in §0b uses. `ffmpeg` exits complaining about the codec and nothing
in the message suggests the camera's own encoder setting is the thing to change.

Set the second stream to **H.264** there. That is better than re-encoding, which costs CPU
on the relaying machine for no gain. Both push scripts detect H.265 in the `ffprobe` output
and refuse to start rather than failing halfway, and both offer a re-encode switch if you
cannot change the camera.

> **This constraint is the relay's, not the counting stack's.** A local stack reads the
> RTSP stream directly and H.265 is not in its way. Normalise it to H.264 anyway while you
> are in the settings; the second stream is small either way.

**A non-standard RTSP port.** Plenty of installs move RTSP off 554 — and some firmware
ships it elsewhere. **Put the port in the URL**: `rtsp://user:pass@<ip>:8554/<path>`. This
works and needs no other change, because **an RTSP address is used exactly as typed**:
nothing in this system rewrites it, adds a port to it, or probes anything but it. The
camera's own page prints the port beside the format string (§3.1), which is the same page
and the same reason.

**Digest versus basic authentication.** *From vendor documentation, not measured here.*
Cameras offer both, and some firmware lets you switch — on Dahua-style menus it sits on
the same *System Service* page as the TLS setting, as *Digest Algorithm for
Authentication*. Getting it wrong looks like a password problem rather than a settings
problem: you get `401` with a correct password. `ffmpeg` and the OpenCV reader handle both,
so this is usually only worth touching if a correct password keeps returning `401`.

**A concurrent-connection limit.** *From vendor documentation, not measured here.* Many
cameras serve only a handful of RTSP clients at once — often two to four on the second
stream. So VLC left open on your desk, plus a colleague's phone app, plus the relay, plus
the stack, is enough to exhaust it. The symptom is a stream that worked yesterday failing
now, or working for one viewer and not the next, with no setting having changed. **Close
VLC and the phone apps before deciding the camera is broken**, and prefer one relay
feeding the stack over several clients each pulling from the camera.

**A camera that has been knocked.** Not a setting, but it belongs in the same list: moving
the camera invalidates the traced bed (§5), and the dashboard will say **"Poor Camera View
— Counting Accuracy May Be Affected"** while still showing a picture. A knocked camera
looks healthy at a glance. Re-trace the bed after any physical work on the mount.

### 3d. Passwords in a URL: what actually breaks, measured

The credentials go in the URL, so URL punctuation in a password is a real trap. **Measured
on this host** — Python 3.11.15's URL parser (which the backend uses) and ffmpeg 6.1.1:

| A password containing | What happens | Verdict |
|---|---|---|
| **`/`** | **breaks outright.** ffmpeg: `Port missing in uri` → `Invalid argument`. The parser: the host becomes `admin` and the password is lost entirely | **must be encoded** |
| **`?`** | **breaks outright.** Host becomes `admin`, password lost, path empty | **must be encoded** |
| **`#`** | **breaks outright.** Host becomes `admin`, password lost, path empty | **must be encoded** |
| **`@`** | **survived on both.** Both parsers split at the *last* `@`, so the host came back correct | encode it anyway |
| **`:`** | survived on both | encode it anyway |

```
$ ffprobe … "rtsp://admin:EX/pass@192.0.2.1:554/Streaming/Channels/102"
[tcp @ 0x…] Port missing in uri
rtsp://admin:EX/pass@192.0.2.1:554/Streaming/Channels/102: Invalid argument
```

> **This corrects what this document used to say.** It previously stated that a `@` in the
> password *"splits the URL at the wrong place"* and gave a worked example of the host
> coming back wrong. Measured here, that is **not** what this ffmpeg build or this Python
> parser does — both split at the last `@` and both got the host right. It is corrected
> rather than deleted because the *advice* was right for the wrong reason: percent-encode
> the password. `/`, `?` and `#` genuinely destroy the URL, and not every RTSP client in
> the world splits at the last `@`.

**Encode `: / ? # @ %`** — the same table `.env.example` gives for `DATABASE_URL`, for the
same reason. `@` → `%40`, `/` → `%2F`, `?` → `%3F`, `#` → `%23`, `:` → `%3A`, `%` → `%25`.
Verified here: `EXAMPLE@pass` → `EXAMPLE%40pass`, round-tripped through a URL parser back
to host `192.0.2.10`, port `554`, username `admin`.

`ops/push-camera.sh` and `ops/push-camera.ps1` do this for you. **The simplest fix is a
password with no punctuation in it at all** — letters and digits, and long.

### 3e. Reading the errors in the order they arrive

Each of these is *progress* over the one above it, which is the single most useful thing to
know when you are staring at a terminal wondering whether you are getting closer.

| What you see | What it means | What to do |
| --- | --- | --- |
| `Port missing in uri` / `Invalid argument` | the URL never parsed — punctuation in the password | §3d. Encode `/ ? #` |
| connection **refused** | the host is there and **nothing is serving on that port** | check the RTSP port, and that RTSP is switched on in the camera |
| nothing at all until the timeout | the address is not reachable **from where you are asking** | §0. This is the mill-LAN-versus-data-centre case |
| reset with **no RTSP reply at all** (`Failed reading RTSP data`, `-10054` on Windows) | RTSP is not serving plaintext | untick the encryption setting — §3c |
| **`401 Unauthorized`** | RTSP works, the password did not | check it; encode the punctuation (§3d). If it is definitely right, see digest-versus-basic in §3c |
| **`404 Not Found`** | RTSP works, the password worked, **the path is wrong** | read the path off the camera's own page — §3.1. Sweep only if that page is unreachable |
| a codec complaint from `ffmpeg -c:v copy` | the camera is sending H.265 into the relay | §3c. Set the second stream to H.264 |
| a moving **`frame=`** counter, or `ffprobe` printing `codec_name`/`width`/`height` | **it works** | go to §4 |

---

## 4. Add it

1. **Settings → Loading points → + Add** — or reuse an existing point. A camera has to
   belong to one.
2. **Cameras → + Add a camera.**
3. Choose **CCTV (RTSP)** and paste the URL. For a phone, choose the IP Webcam type and
   type just `192.168.x.x:8080` — the address, nothing else. It tries `/video`, then
   `/videofeed`, then the RTSP endpoint, and tells you which one answered.
4. Pick the loading point.
5. Save.

**Saving is a probe, not a save.** The server opens a real connection before storing
anything: it waits up to 8 s for a picture and, if none comes, dials the address once more
to work out why. The box counts the seconds and states the worst case, so **a long wait is
not a hang.** Roughly ten seconds. Wait for it.

**The refusal says which of four things happened**, and they need four different actions:

| What you read | What it means | What to do |
| --- | --- | --- |
| *that address is on a private network and did not answer* | SAC-82. The same as the row below, plus one thing the address itself told us: it is in `10.x.x.x`, `172.16-31.x.x`, `192.168.x.x` or `169.254.x.x`, so it names a device on **your** network rather than one this server can name. The probe still ran and still failed — the address is not refused for its shape, and on a stack sitting on the camera's own LAN it is opened and the camera is added | **§0b.** Send the camera's video to the server: choose *this camera cannot be reached from the internet* in the add-camera dialog and publish to the address it gives back. Nothing about the camera's own settings is wrong |
| *this server cannot reach that address at all* | no reply of any kind came back. The address is almost certainly correct and simply not reachable from where the stack is standing | **§0.** Either run the stack on the camera's network, or push the stream to it — §0b. Nothing about the camera needs changing |
| *refused the connection* | the host IS there and nothing is serving on that port | check the camera's RTSP port, and that RTSP is switched on in the camera |
| *something IS listening there* | the address and port are right and what came back was not a readable stream | check the username, password and the stream path after the host |

The first two are what a mill LAN produces, and before this they read the same as a
mistyped password — which sent the first person who tried it to check a password that was
never wrong. The first is the second narrowed: same finding, but the address said which
network it is on, so the dialog can offer the route that works instead of leaving it to
this table.

**The one field that will catch you: `counts_sacks` defaults to `false`.** A camera saved
without it streams a picture, appears healthy, shows a live tile — and contributes
**nothing** to any load's count. On the camera's own page the row **Counts sacks here**
reads `No — extra view only`, and the button at the bottom reads
**Count sacks on this camera**. Press it. ~~Tick **Sacks** on the camera.~~ — **RETIRED 8 September 2026
(SAC-159): there is no Sacks tick.** It went with the four object categories; `grep -rn
">Sacks<" frontend/src --include=*.tsx` finds one hit, `LoadTable.tsx`'s loads-table column
header, and no control anywhere. The cause is real and this is its control. If you are adding through the API rather
than the screens, send it:

```json
{"name":"Unload North CCTV","area_id":1,
 "stream_url":"rtsp://admin:EXAMPLE%40pass@192.0.2.10:554/Streaming/Channels/102",
 "kind":"RTSP","counts_sacks":true,"is_primary":true}
```

`is_primary: true` demotes whatever was primary before, which is what you want when
replacing a test camera and is **not** what you want when adding a second camera to the
same bed — §7. Unknown keys are refused with a `422` naming the key, so a typo cannot
silently do nothing.

**On credentials in the URL:** the system stores them because an RTSP camera will not open
without them, but it never prints them back. A refusal quotes the address with the username
and password replaced, so a password cannot leak into a response body or a log line. That
was a real defect, fixed and tested.

---

## 5. Draw the counting line — the step that decides everything

**Do this before the first load.** A camera with no traced bed **counts against the whole
picture** — every sack anywhere in shot, including sacks that never went onto the truck.
The region a count happens in is otherwise worked out from a detected vehicle, and the
shipped detector has no vehicle class at all, so with nothing traced there is nothing to
narrow it down to.

*It used to count nothing at all, and that is worth knowing because the old symptom is
what most of this section was written about.* Measured on real mill footage: sack boxes
found on **1,770 of 1,775 frames** at 0.84–0.92 confidence, and a final count of **0**.
Nothing was wrong with the camera, the network or the detector. That zero is now a total
instead — which is more useful and more dangerous, because a wrong number looks like a
right one and a zero at least looked wrong.

Either way the load says so on its own record. That is a report, not a fix: an untraced
camera's total is not a count against the truck bed.

### Trace it on the camera's own picture

> **RETIRED 6 September 2026: the screen this walkthrough describes was replaced on
> 31 August 2026 (SAC-125, `d69feb5`).** The card on the camera's own page is now headed
> **The counting line**. It draws one line and which side of it is into the truck; it draws
> no bed, and it saves none — every save from that card sends `fixed_bed_zone: null`. The
> `PUT /api/cameras/<id>/calibration` body further down is unchanged and is still how a bed
> is traced.
>
> **UPDATED 7 September 2026 (SAC-149): the rewrite this note called a separate change has
> been done.** ~~So the steps, the buttons and the six-state pill described below no longer
> exist.~~ was true when written and is not now — **the steps and buttons below are the live
> ones**. The six-state pill is still gone; it is retired in place further down.

**This is the rewrite the note above said was a separate change (SAC-149).** The
**walkthrough and the controls** below were read off `CameraDetail.tsx` and `BedTracer.tsx`
rather than written from memory.

Deliberately not "everything below is now true": an earlier version of this sentence said
that, and the first review of this change found three sentences further down that it had
certified without reading — one of which was hiding a real data loss (SAC-156). A blanket
warranty over 300 lines is a claim nobody checks. Each section below carries its own dated
note where it was corrected, and anything without one has not been re-verified by this pass.

Open the camera in the dashboard. The card **The counting line** is on that camera's own
page, over its live picture:

1. **Draw the counting line** — press the button, then click **one end of the line, where
   sacks cross into the truck**, then **the other end**. Put the line where sacks are
   actually carried in. Every crossing of it is one sack.
2. **Check the arrow.** It points the way *into* the truck: a sack crossing toward it is
   counted, the other way is a removal. Press **Flip the in/out direction** if it points
   the wrong way.
3. **Save the counting line.**

Three things about the card are worth knowing before you use it:

* **It starts disarmed.** Nothing is drawn until you press **Draw the counting line**, so a
  first click on the picture cannot leave a stray point behind. **Undo the last point**
  appears while you are drawing; pressing **Draw the counting line** again disarms it. Once
  a line is complete the button reads **Redraw the counting line**.
* **The pill in the card head has two states**, not six: *counting line set* and *no
  counting line*. ~~The pill in the card head has six states, not two — *no bed traced*,
  *watched part unusable*, *bed meets itself*, *bed covers nothing*, *bed covers everything*,
  *bed traced*.~~ — **RETIRED 7 September 2026 (SAC-149).** Those six belong to
  `tracingState`, which SAC-125 left behind: it is called by nothing outside its own tests,
  so no screen shows any of them. The states are enumerated in `LINE_PILL`.
* **`Save the counting line` is disabled while the line is unfinished**, or while both its
  ends are in the same place, with the reason printed under the picture.

### The bed, and where its rules now live

**The card cannot trace a bed and it clears one that is stored** — every save from it sends
`fixed_bed_zone: null`. A bed is now set only by the `PUT` below.

**The measurements and refusals below are unchanged, but they are enforced by the API on that
request and no longer by a screen before it** — the sentences arrive as the server's own words
after the call rather than greying out a button. **Sentences about what "the screen" draws or
sends are not covered by that**, and three of them below were false: each is struck where it
stands. An earlier version of this paragraph asserted that everything remaining in the section
was still true, which certified those three instead of catching them; review caught it.

~~It tells you what is wrong before you save — for the faults it can see from the fractions
alone.~~ — **RETIRED 7 September 2026 (SAC-149): there is no bed-drawing screen to warn
before a save.** The measurements themselves are unchanged, and are what the request is
judged on:

* **What the coverage figure measures.** The share of the watched part covered by the
  **box around your bed's corners** — not by the outline you sent. The two are the same only
  for a rectangle, and it is the box that the counting is done inside, so the box is what the
  figure measures.
* **What the request is refused for.** An outline that meets itself, a shape with too few
  corners, a watched part or a bed that marks out no area, an upside-down band, and a bed
  whose box covers the watched part. Three more need the camera's frame size — a bed, a band
  or a watched part too small in **pixels**. All of them come back as the server's own
  sentence, word for word; none of them is caught before the call any more, because there is
  no longer a screen making it. (Three, not *exactly* three: a fourth needs the frame size
  too and takes an absurd calibration to reach — a watched part and a band both small enough
  to land inside a single pixel — and its message is written for a developer rather than for
  you.)
* **The four calibrations that have corners and do no work.** These were once the middle
  states of a six-state pill on the bed-tracing card; that pill is retired above and no
  screen shows any of them. They are kept because **the shapes are still reachable through
  the `PUT`**, and each is a stored calibration that looks set and counts nothing:

  * *watched part unusable* — the part of the picture the camera watches runs into itself, or
    it encloses no area at all. The area a sack is really tested against is then not the shape
    on screen, and where there is no area nothing can be tested into it at all, so a total of
    zero is certain rather than measured. Nothing about the count can be checked.
  * *bed meets itself* — the outline crosses, touches or doubles back onto another part of
    itself, so nothing can measure it and counting happens inside a rectangle nobody drew.
  * *bed covers nothing* — the bed marks out no area at all. **On a level line the rectangle
    round its corners has no height, so nothing is ever counted; on a sloping one that
    rectangle is as wide as the corners are spread and as tall as they climb, and totals ARE
    taken inside it.** How big it gets depends entirely on the line: a bed drawn
    `(0.1,0.35) → (0.9,0.85)` gives 1536x540 px on a 1920x1080 frame — two fifths of it — while
    `(0,0.5) → (1,0.51)` gives 1920x10.8 px, and `(0,0.05) → (1,0.95)` gives nine tenths of the
    frame. The rule is the area, not the rectangle, which is why a sloping line is caught too:
    for two rounds it was not, and such a bed showed a green *bed traced* pill on a shape the
    server refuses.
  * *bed covers everything* — drawn over the whole picture, the failure described below.

  Calling any of them "traced" is what let them survive.
* **What the percentage is about.** Counting happens inside the **box** around the bed's
  corners, not inside the outline — the system tests whether a sack is inside a rectangle
  (FS-308). ~~So the screen draws that box faintly over your outline and the percentage is
  the box's.~~ — **RETIRED 7 September 2026 (SAC-149): nothing draws either shape.** The SVG
  in `BedTracer.tsx` renders three things and no more — the counting line, the in-arrow and
  the two end points. `pathFor`, the polygon renderer, has no production caller; only
  `bed-tracer.test.tsx` imports it. The **measurement** is unchanged and is still what the
  `PUT` is judged on: on a bed sent as a rectangle the box and the outline coincide, and on
  any other shape the gap between them is counted too — you just cannot see it, which is a
  reason to send a rectangle unless you have a reason not to.

~~Underneath the picture is **every camera at this loading point**, with whether each has a
bed.~~ — **RETIRED 7 September 2026 (SAC-149): no screen renders that list.**
`countingCams` is still called in `CameraDetail.tsx`, but its only use is to guard the
*counts sacks* toggle — turning the last counting camera off raises the toast *"This is the
only camera counting here — another one has to count first"*. **No screen names a camera and
says whether it has a bed** — the nearest thing is the sentence a camera's own page prints
when loads cannot start by themselves, *"every camera here has a bed marked out"*, which is
about the whole loading point and never says which camera. Only a camera's *own* page shows
whether it has a line —
the pill in the counting-line card reads *counting line set* or *no counting line*. Neither
fact appears on any list, so there is no screen that answers "which cameras here are
calibrated" without opening each one. Two screens do
list the cameras themselves: the camera's own page has a **Which camera** picker in its
heading, over every camera, and choosing one goes straight to that camera's page; and
Settings' *Where the count is cross-checked* shows, per loading point, which cameras are
counting. So "which cameras are there" and "how many count here" are both answerable on
screen, and **"which of them is calibrated" is not**.
**Each camera is still calibrated separately, on its own picture** — see §7.

The API call is still there, and is the right thing for a scripted install — and, for a bed,
now the only thing.

**Decide which of the two a camera is first, because they are alternatives and not layers.**
A stored `counting_line` makes the camera count crossings instead of running the zone FSM
(`Calibration.counts_on_a_line`), so a `fixed_bed_zone` sent alongside one is stored and then
plays no part in any count. Send **one** of these two bodies, not a merge of them.

**A bed-counted camera** — the zone FSM, tested against the box around the bed:

```
PUT /api/cameras/<id>/calibration
{
  "loading_zone":   [[0.05,0.30],[0.95,0.30],[0.95,0.97],[0.05,0.97]],
  "bed_band":       {"y1": 0.40, "y2": 0.90},
  "fixed_bed_zone": [[0.08,0.35],[0.92,0.35],[0.94,0.95],[0.06,0.95]]
}
```

**A line-counted camera** — every crossing of the line is one sack, which is what the
dashboard's own card creates:

```
PUT /api/cameras/<id>/calibration
{
  "loading_zone":   [[0.05,0.30],[0.95,0.30],[0.95,0.97],[0.05,0.97]],
  "bed_band":       {"y1": 0.40, "y2": 0.90},
  "counting_line":  {"a": [0.20,0.55], "b": [0.80,0.55], "inside": [0.50,0.85]}
}
```

> **Both directions are silent, so read this before scripting either.** The write is a **full
> replacement** of every field. `counting_line` defaults to `None`, so a call that omits it
> **clears a line the camera had** and switches it back to the zone FSM — which, on the
> shipped sack-only detector, means the whole-picture provisional region this section opens by
> warning about. And a call that *includes* it **makes any `fixed_bed_zone` in the same body
> inert**: it is stored, the camera reports a bed, and nothing counts against it. Neither
> direction warns. Every version of this example before 7 September omitted `counting_line`
> entirely, and no runbook mentioned the field at all.
>
> `a` and `b` are the line's two ends, `inside` is any point on the truck side of it — only
> which side it falls on is read. Both ends here sit inside the watched part on purpose: a
> line end outside it still works, because the line is tested geometrically rather than
> clipped, but it invites the question of whether the discarded region matters.

Coordinates are **fractions of the frame, 0 to 1** — `0,0` top-left, `1,1` bottom-right —
not pixels, so a bed traced once survives the camera changing resolution. Pixel values are
refused.

~~The screen sends the same two polygons to the same endpoint, so a tracing made by hand and
one made by clicking cannot disagree about the shapes. It sends `bed_band` too — it has to,
the field is required — but it sends the band it is **showing**: the stored one, or the same
0.35–0.95 default an uncalibrated camera has always had.~~ — **RETIRED 7 September 2026
(SAC-149): both halves are false, and the second one hides a real loss.**

**What the card actually sends.** `BedTracer.tsx` builds one shape —
`{ watched: WHOLE_FRAME, bed: [], band: stored?.band ?? DEFAULT_BAND, line }` — so every save
from the screen sends the **whole frame** as the watched part, **no bed**, the **stored band**
(the 0.35–0.95 default only on a camera with no calibration at all), and the line. It does not
send the two polygons above; it cannot draw them.

> **The watched part is replaced the same way the band used to be, and this one changes the
> count.** A `loading_zone` you set with the call below — to keep a neighbouring bay out of
> shot, say — is **discarded the next time anyone presses Save the counting line**, because
> the card always sends the whole frame and the write is a full replacement. Unlike the band
> this is deliberate: a camera counting on a line has to watch the whole picture, or a sack
> crossing near the edge is thrown away before the line ever sees it. But it is silent, and
> `contains()` tests every detection against that polygon, so an operator who set one gets no
> notice that it is gone. **If you need both, send them in one call** — put `counting_line`
> in the same `PUT` as `loading_zone`, using the body above. An earlier version of this note
> said to set the line first and the watched part after; that is worse than useless, because
> the second call clears the line it tells you to draw first. Review caught it before it
> shipped.

> **Saving a counting line used to overwrite a custom `bed_band`, silently — fixed
> 7 September 2026 (SAC-156).** The write is a full replacement and the screen has no band
> control, so while the payload hard-coded the 0.35–0.95 default, a camera whose band had
> been set by the call below **lost it the next time anyone pressed Save the counting line**,
> with no warning and nothing on screen showing it had moved. The card now sends the band it
> was given, so a custom band survives a line save; the order you set them in no longer
> matters. Pinned by *saves the STORED band, not the default* in `bed-tracer.test.tsx`.
> Found by review of the change that wrote this section — the first version of this note
> documented the loss as permanent instead of fixing it.

`ref_frame` is the one field the screen omits; the server defaults it.

`fixed_bed_zone` is the truck bed drawn directly, and it is what you want where **the
camera looks down into the bed and the truck fills the frame** — nothing vehicle-shaped
exists to detect there, so the derived version is degenerate every frame and the camera
counts zero with a perfect detector. Leave it out where the **whole truck is visible**,
which is better in that case because the counting then follows a truck that parks
differently each time.

Refusals here are specific and worth reading. A bed too small to hold a sack is refused
with the measurement in it, in the server's own words — *"the loading zone covers 812 px²
of a 1920x1080 frame — too small to contain a sack, so the camera would count nothing"* —
rather than stored and silently counting zero.

### A bed that is the whole frame is worse than no bed

A `fixed_bed_zone` of `[[0.02,0.02],[0.98,0.02],[0.98,0.98],[0.02,0.98]]` is **the entire
picture**. Somebody stored a placeholder to get past the form. It is worse than leaving it
empty, for two reasons that are easy to miss:

* **It silences the diagnostics.** A load that counts zero is explained when *no bed was
  traced* — and one is traced here. Or when *the bed sits outside the part of the picture
  the camera watches* — and here there is next to nothing between the two shapes. So a zero
  on that camera used to be a **silent** zero, which is the exact failure the explanation was
  built to remove. Since SAC-80 it is not: any load on a camera whose bed covers 95% or more
  of its watched part carries a note saying so and naming the percentage. The note is a
  report, not a fix — retrace the bed.
* **It stops loads starting on their own.** Any bed of three or more points makes the
  system treat the camera as pointed into a bed, so the loading point reports
  `auto_sessions_possible: false` even with "start a load on its own" switched on.

Clear it by sending `fixed_bed_zone: null` — omitting the field does the same thing — or
trace a real one. **Do not leave a rectangle covering the frame.**

Both halves of that sentence are run rather than asserted, by
`backend/tests/test_per_camera_calibration.py::TestTheCameraThatAlreadyHoldsThePlaceholder`:
a camera row holding the placeholder above, the null sent through the real endpoint, the
stored bed gone, the old value kept in `history`, and the loading point's
`auto_sessions_possible` back to `true`. The two remedies do not have the same consequence
and the tests say which: **clearing** the bed brings automatic load start back, **tracing a
real bed** does not — that camera is still pointed into a bed with no truck in its picture.

**Since SAC-80 you cannot newly create one while you have drawn a watched part.** A bed
covering 95% or more of the watched area is refused by the API with the measurement in it.
A camera that already holds one keeps it — storage was never
rewritten. ~~the screen disables **Save** and says the same thing
before a request is made ... the card head reports it as *bed covers everything* rather than
as a traced bed~~ — **RETIRED 6 September 2026: both went stale on 31 August 2026 when the
counting line replaced bed tracing (SAC-125, `d69feb5`).** The camera page now draws a
counting line and never a bed, so it cannot create a placeholder at all, and no pill names a
bed state — the bed-tracing screen §5 **used to** describe is the one SAC-125 replaced, and
§5 now describes the counting line that replaced it.
Saving a counting line on that page clears a stored placeholder: the page sends
`fixed_bed_zone: null` with every save and the API stores exactly that.

> **Do not read the heading above as "the API cannot be made to store a placeholder".** It
> can, and this paragraph said the stronger thing for a round. The guard measures the bed
> against the watched polygon *you drew*, and if you draw none the measurement has no
> answer, so the refusal never fires. Sending `loading_zone: []` — which is legal, and means
> *watch the whole frame* — together with a bed covering the frame was **accepted with a 200**,
> measured through this endpoint against a real database, with the exact rectangle this
> section warns about. Such a camera was also the quiet kind: the two notes that would point
> at the bed both need something it has not got — one needs a coverage figure, the other
> needs a drawn watched part — so a zero on it arrived with nothing naming the bed, which is
> the exact failure SAC-80 exists to end. Reachable since the guard shipped in `568453a`.
>
> **PARTLY CLOSED 6 September 2026 by
> [SAC-143](https://sharpmindlabs.atlassian.net/browse/SAC-143).** The guard now measures the
> bed against the region the camera really watches: with no watched part drawn, that is the
> whole frame, because `Calibration.contains` returns `True` for every detection on such a
> camera. The threshold is unmoved at 95%, so nothing measured against a *drawn* watched part
> changed at all. Measured through the endpoint on a migrated database, `loading_zone: []`
> with the bed named: the whole frame `[[0,0],[1,0],[1,1],[0,1]]` is **100%** and refused;
> `[[0.01,0.01],[0.99,0.01],[0.99,0.99],[0.01,0.99]]` is **96%** and refused; the same
> load's zero now carries the bed-covers-everything note instead of nothing.
>
> **What is still open, and it is the rectangle in this very section.** A 2% inset —
> `[[0.02,0.02],[0.98,0.02],[0.98,0.98],[0.02,0.98]]`, the pilot camera's own — covers
> **92%** of the frame, which is under 95%, so on a camera with no watched part drawn it is
> still accepted and a zero on it is still silent. On a camera that *does* draw that same
> rectangle as its watched part it measures 100% and is refused. So the advice below stands:
> **always draw the watched part** — that is what makes the refusal exact. Drawing a *bad*
> one is safe: a watched part whose three corners lie on one line is refused on its own
> account (*"the loading zone covers 0 px² of a 1920x1080 frame"*), and a stored one that
> cannot be measured puts **The part of the picture this camera watches is not a shape that
> can be measured** on the load. Only drawing *nothing* can still be silent, and only for a
> bed between 0% and 95% of the frame.

### Trace it generously

Take in the tailgate and the approach to it, not just the deck. **Err outward.**

The reason is measured. On footage where the bed was traced tightly, the carries that went
**uncounted** spent **0–3 frames** with their box centre inside the traced bed. The carries
that **counted** spent **14–45**. Same detector, same confidence, same clip — the
difference was entirely the shape.

On one clip, re-tracing the bed **4% higher** lifted recall from 0.42 to 0.50 with no code
change at all. **This one choice is worth more than every threshold in the system.**

And re-trace it after any physical work on the mount: a knocked camera invalidates the bed
under it, and the picture still looks fine.

---

## 6. Start counting

1. Open the camera. If the row **Counts sacks here** reads `No — extra view only`, press
   **Count sacks on this camera**. A camera counting nothing is a camera nobody notices is
   misconfigured, which is why this is step 1 and not a footnote.
   ~~Tick **Sacks** — Start stays disabled until something is ticked.~~ — **RETIRED
   8 September 2026 (SAC-159): no such tick, and Start is not gated on it.**
2. **Start loading.**
3. Watch the count. It should move within a second or two of a sack going on.

### What to expect, none of which is a fault

| What you see | Why |
| --- | --- |
| The picture updates about **1–2 times a second** | it shows the *analysed* rate, not the camera's. Measured on 4 vCPU: 1.2 fps at 320×240, 0.38 at 640×360. A smooth 25 fps picture with a count derived from 1 fps would be the dishonest option |
| **"Below recommended quality — accuracy not warranted"** | any stream under 1920x1080, and any MJPEG stream, because MJPEG carries no frame rate and inventing one would be an accuracy claim |
| A phone always shows below the quality floor | same reason. It still counts |
| **"Analysing at N fps — only 1 look per sack, counts may be low (needs 4 fps)"** | honest and important. §7 — this is what adding cameras costs |
| The count moves in steps, not smoothly | a sack is counted once, when it settles on the bed — not while it is in the air |

---

## 7. More than one camera

Several cameras are supported and are a deliberate feature, not a workaround. **They are
not free**, and the cost is frame rate.

### The two flags are separate, and neither is overloaded

| Flag | The question it answers | How many per loading point |
|---|---|---|
| **`counts_sacks`** | does *this* camera's sack tally count towards the load it is watching | **any number.** Several cameras in one loading point may have it set, and that is the feature |
| **`is_primary`** | whose picture is this loading point's main view | **exactly one** |

Overloading one flag with both would mean a site could not start cross-checking a count
without also moving the picture on the dashboard, and could not choose which picture to
show without changing which cameras count. **The two decisions are made by different
people for different reasons** — which is why one primary per loading point is a rule and
several counting cameras is not.

Setting `is_primary: true` on a camera **demotes whatever was primary before**,
automatically. So when you add a second camera to a bed that already has one, leave
`is_primary` alone and set `counts_sacks: true`:

```json
{"name":"Unload North — tailgate view","area_id":1,
 "stream_url":"rtsp://admin:EXAMPLE%40pass@192.0.2.11:554/Streaming/Channels/102",
 "kind":"RTSP","counts_sacks":true}
```

### Two cameras over one bed is a cross-check, not a mistake

This is worth stating because it looks like double counting and is not.

Each counting camera keeps **its own tally** for the load, and the load's figure is
**never their sum**. What it *is* has four ranks, and rank 2 changed in SAC-117:

| | The load's figure | When |
|---|---|---|
| 1 | **an operator's correction** | somebody counted by hand and decided |
| 2 | **the reconciled count** | the two cameras' crossings grouped into one cluster per physical sack and counted once each |
| 3 | **the highest per-camera tally** | no reconciliation was computed — one camera, an upload, or a load finished before SAC-117 |
| 4 | **the session's own counters** | a load taken before per-camera tallies existed |

Rank 2 counts distinct sacks. Rank 3 compares totals, which needs an assumption: that a
camera undercounts when a sack passes behind a worker but **never invents a sack that was
never carried**. The first half holds; the second needs precision of exactly 1.0, which no
real detector has — so the highest-total rule crowns whichever camera erred upward. That is
why it is now the fallback rather than the rule. Where it *is* the rule it remains the best
available argument.

Either way the lower figure is shown, with the gap named, on the load's own page and on the
live card. **A widening gap is how a mill learns a camera needs moving** — averaging would
destroy exactly that signal.

Three consequences worth knowing before you look at a screen and think something is wrong:

* **With one counting camera the cross-check panel renders nothing at all.** A panel
  listing a single camera would imply a comparison that never happened.
* **An operator's own correction outranks everything**, including the reconciliation.
  Rank 1 is a person who counted by hand and decided.
* **The raw event total is not the number of sacks on the truck** where two cameras count.
  Two cameras each commit their own +1 for one physical sack, and the resolution to one
  figure happens when the figure is read, not when the events are written. Every screen
  shows the resolved figure. If you are reading the database directly, this is the one
  place to be careful.

Cameras that do **not** count still earn their place: they run full detection and tracking
for the picture, for corroboration and for health, and their own uncertainty conditions
still raise against the same load.

### Every camera is traced separately

**One tracing cannot serve two cameras**, and this is the mistake most likely to make a
second camera worthless. Two cameras watch the same truck from different angles: the
polygon that is the truck bed in one picture is the cab and the yard in the other. The bed
is stored per camera (`cameras.calibration` is a column on the camera row, not a site
setting), so tracing one leaves the other exactly as it was — including its version
history.

An untraced second camera is the quiet version of this. It reports healthy on every other
screen, its total is measured against the whole frame rather than against a bed, and the
cross-check it was mounted for silently never happens — the two cameras are no longer
counting the same thing. ~~The **What this camera watches** card therefore lists every camera
at the loading point with whether each has a bed, and an untraced one is a link straight to
its page.~~ — **RETIRED 7 September 2026 (SAC-149): false in both halves.** There is no card
of that name — see §5. The **Which camera** picker in the camera page's heading does list
every camera and does link to each, and Settings' *Where the count is cross-checked* names
the cameras counting at each loading point. **Neither says anything about whether any of them
is calibrated**, which is the half the retired sentence was for. So the quiet
untraced-second-camera failure above is real and **nothing in the dashboard surfaces it**,
which is why it is worth checking by hand.

### What it costs: frame rate, and more than you would guess

**Measured on 4 vCPU: 2.08 analysed frames a second with one camera, and 0.47 with two.**

More than the halving you would expect, because the cameras contend for the same CPU.

> **The provenance of those two figures, stated plainly.** They were supplied to this
> document as measurements and are **not** recorded in `GATES.md` or
> `docs/release-notes.md`, unlike every other number in this file — so there is no commit
> behind them in this repository. The *direction* is corroborated by the figures that are
> recorded: 1.2 fps at 320×240 and 0.38 at 640×360 on the same 4 vCPU, and 3.6 fps at
> 1280×720 on a 16 vCPU host with one model, dropping to 2.1 fps with two models running.
> Treat the exact numbers as indicative and **measure on your own hardware** — the
> low-frame-rate banner on each camera's own page states that camera's own analysed rate, so
> this is a thing you can check rather than trust. ~~on each camera's **tile**~~ — **RETIRED
> 6 September 2026 (SAC-145):** the health sentences came off the grid on 31 August 2026.

What that means in practice, because a frame rate is not self-explanatory:

The system needs about **4 analysed frames a second** to follow a dropping sack. Below
that the tracker starts losing sacks between frames and **the count drifts down** — which
is why the dashboard says *"Analysing at 2.1 fps — only 1 look per sack, counts may be low
(needs 4 fps)"* rather than quoting you a rate. At 2.08 fps that banner is already up. At
0.47 fps it is up and the number under it is further from the truth.

**So adding a camera is a throughput decision, not a free improvement.** Three ways to buy
the frame rate back, in the order they are worth trying:

| | |
|---|---|
| **Use each camera's second (smaller) stream** | free, and the single biggest win. §3b |
| **More CPU** | measured on a 16 vCPU host, one camera at 1280×720: **275 ms a frame — 3.6 fps** with the sack model alone, and 470 ms — 2.1 fps — with a second model running. Cores are the thing this is short of |
| **A GPU** | not currently available on the deployed subscription — every GPU family in that Azure region shows a quota of zero. On a local machine with an NVIDIA card, [`docs/LOCAL-SETUP.md`](../docs/LOCAL-SETUP.md) §4.6 |

**Two cameras on a 4 vCPU box is below what this system needs to count accurately.** That
is not an argument against a second camera — it is an argument for sizing the machine to
the number of cameras before mounting them.

### A detector per camera

Which sack detector a camera runs is a **per-camera** choice, not an installation-wide one,
because a detector fine-tuned on one camera is sharper there and close to blind elsewhere.

Measured on one site's own 148 s clip, 50 frames sampled: the general default put **82% of
its detections on the static background stack**, and 76% of those reappeared in the same
place three seconds later — while the model fine-tuned on that camera put **0%** there, and
ran in ~54 ms against ~296 ms. Sharper *and* five times faster, on that camera.

Leave it unset to follow the site-wide setting, which is what you want until you have
fine-tuned something. Set it per camera with `detect_model`; a name that is not installed
is refused with a `422` **naming the detectors that are**, so a typo cannot quietly leave
the camera on the wrong model. `GET /api/detectors` lists them with what is measured about
each.

### One ingest path per camera, if you are relaying

Covered in §0b: `MTX_INGEST_PATHS` is a list, the credentials are positional, and **two
cameras must never share one path** — MediaMTX accepts the second publisher, the worker
reads whichever frames arrive, both cameras go on looking healthy, and the count is wrong
with nothing reporting it.

**Name a path after its slot, not after what is plugged into it.** `phone/live` has a CCTV
camera on it on the deployed stack today, and renaming a path drops whatever is publishing
to it.

---

## 8. When it does not work

Every camera-relevant failure this product has, what the operator sees, and what to do.
The full audit of all 68 failure paths — including the ones with no camera in them — is
[`docs/failure-messages.md`](../docs/failure-messages.md); this is the camera half of it,
turned into actions.

> **If the fault is not obviously about connecting a camera**, use
> [`docs/TROUBLESHOOTING.md`](../docs/TROUBLESHOOTING.md) instead. It is organised by what
> is on the screen rather than by subsystem, and it covers the cases this section does not:
> a count that is wrong rather than absent, a page that will not load, several cameras
> where only some work, and what a *working* install looks like screen by screen.

### First: work down the ladder

Each step separates two faults that look the same from the screen.

1. **VLC or `ffprobe` cannot open the URL** — the camera or the address, not this system.
   §3, and the error ladder in §3e.
2. **The dashboard refuses to save the camera** — read the message. It names every address
   it tried and what each one did, and it distinguishes *cannot reach at all* from
   *refused* from *something answered but not with video*. §4.
3. **The tile says Offline** — the worker cannot reach the camera *now*, even though it
   could when you saved it. See the table below: "Offline" has more than one cause and they
   are not all the camera.
4. **A picture, but the count stays at zero** — almost always the truck bed. Open the
   load's own page: if the bed was never traced, it says so in plain words. §5.
5. **A picture and a count that is too low** — the bed again, traced too tightly (§5), or
   the frame rate (§7). Each has its own surface: the **load's page** names a bed problem,
   the **camera's own page** names a frame-rate one. (~~the **camera's tile**~~ — **RETIRED
   6 September 2026 (SAC-145):** the tile carries no health sentence since 31 August 2026.)
6. **A count that is too high** — the standing pile on a part-loaded truck being counted
   as sacks. Known, measured, not yet solved: on one clip four of nine counts were the pile.
   Correct the load from its own page; corrections are visible, never silent, and the
   counted figure stays beside the corrected one.

### What each sentence on the screen actually means

The camera's own page shows the server's sentences verbatim (`CameraBanners`, mounted at
`frontend/src/pages/CameraDetail.tsx:356` and nowhere else in `frontend/src/`, measured
6 September 2026). ~~The camera **tile** and the camera's own page show them~~ — **RETIRED
6 September 2026 (SAC-145):** the tile stopped carrying them on 31 August 2026. If you would
rather not click through each camera, `curl -s http://localhost/api/health` returns the same
wording per camera in its `banners` field. These are the ones you will meet:

| What the screen says | What it means | What to do |
|---|---|---|
| **"Camera Offline — Sack Count May Be Incomplete"** | the picture has stopped arriving | Power and cable first. **A PoE injector with the ports swapped gives exactly this** (§1). Then the camera's own page: if that loads, the fault is between the camera and the stack, not in the camera |
| **"Waiting for the camera to start — no video yet"** | **not an outage.** The stream server answered and nothing is publishing to it | Press *Start server* on the phone, or start the relay (§0b). Do not go looking for a network fault — this sentence exists specifically to stop that |
| **"No worker is processing this camera — nothing is being counted"** | the stream may be fine; **nothing is decoding it** | A service to restart, not a cable to chase. This appears alongside the offline sentence rather than instead of it, because both can be true |
| **"Analysing at N fps — only M looks per sack, counts may be low (needs 4 fps)"** | the camera is online and sharp and **being looked at too slowly to follow a dropping sack.** The count drifts down | §7. Use the smaller stream, or add CPU, or run fewer cameras on this box |
| **"Below recommended quality — accuracy not warranted"** | the stream is under 1920x1080, or is MJPEG | Nothing, unless you want the accuracy claim. It still counts. A phone always shows this |
| **"Poor Camera View — Counting Accuracy May Be Affected"** | lens blocked, blurred, dark, **or the camera has been knocked** | Look at the lens. If it was knocked, **redraw the calibration** — **Redraw the counting line** on the camera's page, or send a fresh bed with the `PUT` in §5. The old geometry no longer lines up with the picture. This one shows a picture with a green dot, so it is easy to miss |
| **A sentence naming a missing detector, a bad `config.yaml`, or a database it cannot reach** | the worker could not start, and the reason is **not** the camera | Fix what the sentence names. It is shown in place of "Camera Offline" precisely because "Camera Offline" is a false claim about a camera sitting there perfectly reachable, and it sent somebody to the cable and the switch |
| **"The camera stopped sending — trying again"** | the picture dropped and the browser is retrying | Nothing. It does retry |
| **"The cameras could not be read: …"**, with a **Try again** button | the dashboard could not reach the backend | Try again. If it persists, the backend, not the camera |
| ***Start a load* greyed out** | it names which of three reasons: no camera on this loading point, the camera is offline, or a load is already open here | Three different fixes — add a camera in Settings, go and look at the camera, or finish the load that is open |
| **A refusal naming a bed too small to hold a sack**, with the measurement in it | the traced bed, or the bed band, is too small for the count to ever happen in | §5. Send it again, more generously than feels necessary — or draw a counting line instead, which needs no bed |

### Things that fail silently — worth knowing exist

Honesty about the gaps, from the audit. These are the cases where the screen will *not*
tell you, so they are worth a periodic look:

* **A count that failed to be written** raises an internal alert and **no screen reads
  it**. The sack was counted, the write failed, and the total is low by one with nothing
  saying so. Rare, and there is no operator action — it is recorded here so a total that is
  low by one is not a mystery.
* **A duplicate count suppressed** by the engine, and **a presence sighting that could not
  be recorded**, are the same shape: honest internally, silent on screen.
* **The database or Redis being down** is reported on a health endpoint **no screen
  renders**. What you *will* see is loads failing to read and counts marked stale, which is
  honest about the symptom and does not name the cause.
* **Two publishers on one relay path** (§0b) is a wrong count that nothing reports. This is
  the one on the list you can actually prevent, by never sharing a path.

### Deciding whether it is your camera or this system

One rule, and it saves the most time:

> **If VLC on the same machine as the stack can open the URL and the dashboard cannot, it
> is this system.** If VLC cannot open it either, it is the camera, the address or the
> network — and no amount of retrying in the dashboard changes that.

The *same machine* matters. VLC on your laptop proving a URL says nothing about whether a
server in a data centre can reach it. That is §0.

---

## 9. Worked examples

The general case is above. These are the specific ones, kept because a real transcript is
worth more than a generalisation — and put here, at the end, so that they read as *examples
of a class* rather than as *the instructions*.

### 9.1 A CP Plus dome on a mill LAN, with the stack in Azure

The camera this whole document was learned on: a **CP Plus CP-UNC-TA41L3C-LQ**, a Dahua
OEM, on the mill's own network, with the counting stack on an Azure VM. **This is the
hardest configuration in the document** — everything in §0b existed for it.

What actually happened, in order:

| | |
|---|---|
| **The address moved four times in an afternoon** | DHCP. Found by MAC with `find-camera.sh` each time (§2), then fixed with a static address in the camera |
| **The documented path returned 404** | `/cam/realmonitor?channel=1&subtype=1` — the Dahua path, on a Dahua OEM. Eleven more documented candidates also returned 404 |
| **The camera's own page had the answer** | *Setting → Network → Port* printed `/video/live?channel=1&subtype=1`. **This is the one hardware-verified path in this documentation** |
| **`RTSP over TLS` was factory-enabled** | *Setting → System → Safety → System Service*. The camera reset every plaintext RTSP request with no reply at all — `-10054`, `WSAECONNRESET`, which looks like a wrong password and is not (§3c) |
| **The sub-stream was H.265** | which the relay's FLV container cannot carry. Switched to H.264 in *Setting → Camera → Video* (§3c) |
| **The stack could not reach it** | 8.0 s, then `failure=not_decodable`. Correct address, no route. The relay in §0b is the answer |
| **`counts_sacks` was `false`** | a perfect picture contributing nothing to any count (§4) |
| **The bed was a whole-frame placeholder** | `[[0.02,0.02],[0.98,0.02],[0.98,0.98],[0.02,0.98]]` — worse than none, because it silenced the zero-count explanation (§5) |

Every one of those is a general problem with a general fix, which is why the sections above
exist. **The only CP-Plus-specific fact in the list is which menu each setting is under.**

### 9.2 A Hikvision on a mill LAN, with the stack on a mill PC

The same mill, one make over and the stack moved onto the LAN — the configuration most
readers will actually have, and much shorter. **Documentation-derived: no Hikvision has
been connected to this system.**

1. **§0** — the stack is on the camera's network, so there is no relay. §0b does not apply
   and neither does the H.265 constraint.
2. **§2** — Hikvision's *SADP* tool finds it, including with no DHCP lease. Set a static
   address in the camera.
3. **§3.1** — read the format off *Configuration → Network → Advanced → Integration
   Protocol*. Expect `/Streaming/Channels/102` for the second stream, per
   [`ops/camera-brands.md`](camera-brands.md) — **and check the page rather than trusting
   that**, which is the whole lesson of 9.1.
4. If the camera's page will not load at all, try `https://<ip>` — some Hikvision
   firmware serves HTTPS only, and that blocks the page, not RTSP on 554. The per-make
   notes of this kind are in [`ops/camera-brands.md`](camera-brands.md).
5. **§3b** — prove it with `ffprobe` or VLC **on the machine running the stack**.
6. **§4** — add it, then press **Count sacks on this camera** (~~tick **Sacks**~~ —
   **RETIRED 8 September 2026, SAC-159**: no such control).
7. **§5** — draw the counting line. This is still the step that decides whether you get a count.

### 9.3 Two cameras over one bed

Add the first as in §4, with `counts_sacks: true` and `is_primary: true`. Add the second
with `counts_sacks: true` and **leave `is_primary` alone** — one primary per loading point,
and setting it would silently demote the first (§7).

Expect: two tallies, the higher one as the load's figure, the gap named underneath, and —
on a 4 vCPU box — the low-frame-rate banner on both cameras. That last one is the honest
cost, not a fault.

---

## 10. What this system does not yet do, stated plainly

* **Accuracy is not certified.** The target is 0.97. Measured on two real clips: one gave
  9 of 9; the other gave 6 counts where 12 sacks were carried. The number of sacks *found*
  is the weak half, and it is a bed-tracing problem more than a detector problem.
* **One real camera has been connected, of one make.** A CP Plus Dahua OEM. Every other
  make in [`ops/camera-brands.md`](camera-brands.md) is transcribed from vendor
  documentation, and the table says so on every line.
* **This system does not speak ONVIF.** ONVIF is useful here as a way to *discover* an
  RTSP address; what you paste into the dashboard is an ordinary RTSP URL.
* **`rtsps://` is not supported anywhere in this product.**
* **The dashboard has no login**, and on the deployed VM port 80 answers the whole
  internet. Restricting it to your own network needs your source address — see
  `ops/DEPLOY.md` §7.
* **Nothing on any screen says the counts are not production-valid.** That is an open
  decision, not an oversight.
* **If you are the owner of the first camera this project met, change its password.** Its
  password was committed to this repository as a default in the operator scripts, so every
  copy of this tool carried it. The scripts are fixed and their defaults are empty now, but
  the password is in the git history and cannot be taken back out of the clones that
  already exist. **The scrub closed the recurrence, not the exposure — only changing it on
  the camera does that.** The stack has no login of its own (see the bullet above), so on
  that camera the password is the only thing in front of its video. Details and the steps:
  [`docs/security-verdict.md`](../docs/security-verdict.md) R-24.

---

## Reference

| | |
|---|---|
| RTSP addresses by make, and ONVIF | [`ops/camera-brands.md`](camera-brands.md) |
| Running the stack on the camera's own network | [`docs/LOCAL-SETUP.md`](../docs/LOCAL-SETUP.md) §9a |
| Every failure path in the product, audited | [`docs/failure-messages.md`](../docs/failure-messages.md) |
| The relay scripts | [`ops/push-camera.sh`](push-camera.sh), [`ops/push-camera.ps1`](push-camera.ps1) |
| Listing every camera on a subnet, or finding one by MAC | [`ops/find-camera.sh`](find-camera.sh), [`ops/find-camera.ps1`](find-camera.ps1) |
| A phone as a camera | [`ops/phone-over-internet.md`](phone-over-internet.md), [`ops/usb-camera.md`](usb-camera.md) |
| Ingest paths and credentials | [`.env.example`](../.env.example), [`ops/phone-over-internet.md`](phone-over-internet.md) §1b |
| Request shapes, and the deployment's rollback path | [`ops/DEPLOY.md`](DEPLOY.md) |
| The measurements quoted here, with the commits that produced them | [`docs/release-notes.md`](../docs/release-notes.md), [`GATES.md`](../GATES.md) |
