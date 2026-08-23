# RTSP addresses by make of camera

A lookup table, for when you cannot get into the camera's own web page. **It is not the
first thing to try, and using it first is how people lose an afternoon.**

> ## Read this before using the table below
>
> **Almost every camera prints its own correct RTSP address on its own web page.** Open
> `http://<camera-ip>` in a browser, log in, and find the page that shows the RTSP **port
> number** — the format string sits beside it. That is the camera in front of you telling
> you the answer, and it beats any table, including this one.
>
> This is not a preference. On the first real camera connected to this system, the
> **documented** address for its make returned `404`. So did eleven other documented
> candidates — twelve tried, twelve refused. The camera's own page said
> `/video/live?channel=1&subtype=1`, which worked first time. One page, ten seconds,
> against an hour of guessing.
>
> [`ops/first-camera.md`](first-camera.md) §3 is the order to work in. This file is step
> three of four in it.

---

## What is measured here and what is not

This project's documentation marks the difference everywhere, and this file is the one
where almost everything falls on the unverified side.

| | |
|---|---|
| **Measured on hardware** | **one row.** Dahua-OEM `/video/live?channel=1&subtype=1`, on a CP Plus CP-UNC-TA41L3C-LQ — connected, decoded, relayed and counted from |
| **From vendor documentation, not tested here** | **every other row.** Transcribed from each manufacturer's own published integration notes. No camera of these makes has ever been connected to this system |
| **Firmware varies inside one make** | proven by the row above: the *documented* Dahua path failed on a Dahua OEM. A make is a good guess and never a promise |

So a row below that does not work is not a surprise and not a fault in this file. Read the
address off the camera and, if you have five minutes, **correct the row** — a path that
turned out to be right on real firmware is worth more written down than remembered.

---

## The table

`<ip>` is the camera's address, `<user>`/`<pass>` its login. Percent-encode the password —
see [`ops/first-camera.md`](first-camera.md) §3d, which measures which characters break a
URL and which survive.

| Make | Main stream | Second (smaller) stream | Where the camera prints its own format | Verified |
|---|---|---|---|---|
| **Hikvision** | `/Streaming/Channels/101` | `/Streaming/Channels/102` | Configuration → Network → Advanced → Integration Protocol; the port is under Network → Basic → Port | documentation only |
| **Dahua** | `/cam/realmonitor?channel=1&subtype=0` | `/cam/realmonitor?channel=1&subtype=1` | Setting → Network → Port, beside the RTSP port | documentation only |
| **CP Plus** (Dahua OEM) | `/cam/realmonitor?channel=1&subtype=0` **or** `/video/live?channel=1&subtype=0` | `/cam/realmonitor?channel=1&subtype=1` **or** `/video/live?channel=1&subtype=1` | Setting → Network → Port | **`/video/live?channel=1&subtype=1` measured on hardware.** `/cam/realmonitor` is documented and **returned 404 on that unit** |
| **Amcrest** (Dahua OEM) | `/cam/realmonitor?channel=1&subtype=0` | `/cam/realmonitor?channel=1&subtype=1` | Setting → Network → Port | documentation only |
| **Axis** | `/axis-media/media.amp` | `/axis-media/media.amp?resolution=640x360` | Settings → System → Plain config, or the product's own API help page | documentation only |
| **Reolink** | `/h264Preview_01_main` | `/h264Preview_01_sub` | Settings → Network → Advanced → Port Settings | documentation only |
| **TP-Link / Tapo** | `/stream1` | `/stream2` | the Tapo app, under the camera's Advanced Settings → Camera Account | documentation only |
| **Uniview (UNV)** | `/media/video1` | `/media/video2` | Setup → Network → Port | documentation only |
| **Anything else, over ONVIF** | ask the camera — see below | ask the camera | — | not applicable |

Two makes whose paths turn up often enough to be worth a line, both documentation only:
**Foscam** `/videoMain` and `/videoSub`; **Vivotek** `/live.sdp`.

### Channel numbers, if it is a recorder rather than a camera

The paths above are for a camera. A **DVR or NVR** with several cameras on it uses the
same shape with the channel changed — Hikvision `/Streaming/Channels/201` is channel 2's
main stream and `/Streaming/Channels/202` its second; Dahua `channel=2&subtype=1`
likewise.

Take **one stream per truck bed**, not the recorder's multi-view page. A four-way mosaic
is one picture as far as this system is concerned, and a sack in a quarter of a frame is a
quarter of the pixels.

---

## Which stream to use: the smaller one

**Use the second stream, not the main one** — `subtype=1`, `/Streaming/Channels/102`,
`_sub`, `/stream2`, `/media/video2`.

The reason is measured on this system's own hardware: **looking at the picture is the slow
part, not carrying it**. A 1080p main stream costs frame rate you will notice and buys
nothing a smaller stream does not, because a sack is a large object in the frame either
way. [`ops/first-camera.md`](first-camera.md) §7 has the figures.

One consequence to expect: the dashboard will say **"Below recommended quality — accuracy
not warranted"** for any stream under 1920x1080. That sentence is honest and it is not an
error — it is the system declining to claim an accuracy it has not earned. It still counts.

---

## ONVIF: asking the camera instead of guessing

Almost every camera sold in the last decade speaks **ONVIF**, and ONVIF has a call whose
whole job is to hand back the RTSP address: `GetStreamUri`. That is better than any table,
because the camera answers for its own firmware.

Two steps, and **neither has been executed here** — this host has no camera on it, and no
ONVIF tooling ships with this project:

1. **Find the camera.** ONVIF devices answer WS-Discovery, a multicast probe sent to
   `239.255.255.250` on **UDP 3702**. Tools that do it: *ONVIF Device Manager* (Windows,
   free), the `onvif-zeep` Python package, or the discovery screen in most
   video-management software.
2. **Ask for the stream address.** The same tools call `GetProfiles` and then
   `GetStreamUri`, and print an `rtsp://…` address — usually **without** credentials in
   it, so add `user:pass@` yourself before the host.

Marked plainly, because it matters: **this system does not speak ONVIF.** There is no
ONVIF camera type to choose in the dashboard, and adding one is not a setting. ONVIF here
is a *way of discovering the RTSP address*, and what you paste into the dashboard
afterwards is an ordinary RTSP URL like any other. Nothing about the camera record
changes.

Two practical notes, both from vendor documentation rather than from a run here:

* ONVIF often has to be **switched on** in the camera before it answers — commonly under
  a Network or Integration page, sometimes needing its own separate ONVIF user.
* WS-Discovery is **multicast**, so it does not cross routers. It finds cameras on the
  same network segment as the machine running it and nothing beyond that.

---

## Things that are true of a make, not of one camera

Worth knowing before you decide a correct address is wrong. Each of these is expanded,
with what the error looks like, in [`ops/first-camera.md`](first-camera.md) §3c.

| Make | What to expect |
|---|---|
| **Dahua and its OEMs, CP Plus included** | **`RTSP over TLS` is factory-enabled on at least some firmware** — measured. The camera then resets a plain RTSP request with no reply at all. *Setting → System → Safety → System Service*, untick it |
| **Dahua and its OEMs** | ships **un-activated**: the first visit to the web page makes you create the admin password. There is nothing to look up |
| **Dahua and its OEMs** | factory static address commonly **`192.168.1.108`** when no DHCP server answers |
| **Hikvision** | ships un-activated in the same way. Some firmware serves **HTTPS only**, which does not stop RTSP on 554 but does stop you reaching the page that prints the path — try `https://<ip>` before deciding the camera is dead |
| **Hikvision** | older firmware used `/Streaming/Channels/1` and `/Streaming/Channels/2`, with no third digit |
| **Axis** | usually reachable by name as well as by address, and its own web page carries a stream-URL builder |
| **Reolink** | some models serve RTSP only once it is enabled under Settings → Network → Advanced. Battery models may not serve RTSP at all |
| **TP-Link / Tapo** | RTSP needs a **camera account** created in the Tapo app. The cloud login you use in the app is *not* the RTSP credential, and using it fails looking exactly like a wrong password |
| **Uniview** | some firmware exposes a second address shape, `/unicast/c1/s1/live`, alongside `/media/video1` |
| **Any make** | **H.265 is a common factory default.** It is fine for a stack that reads the camera directly, and it **cannot be carried by the relay** — see [`ops/first-camera.md`](first-camera.md) §3c |

---

## What the shipped sweep covers, and what it misses

When the configured path returns `404`, [`ops/push-camera.sh`](push-camera.sh) and
[`ops/push-camera.ps1`](push-camera.ps1) try **twelve** known paths and report which one
answered. Read off the script rather than assumed:

```
/cam/realmonitor?channel=1&subtype=0     /cam/realmonitor?channel=1&subtype=1
/video/live?channel=1&subtype=0          /video/live?channel=1&subtype=1
/Streaming/Channels/101                  /Streaming/Channels/102
/live                                    /live/ch0
/h264/ch1/main/av_stream                 /stream1
/video1                                  /media/video1
```

That covers Dahua and its OEMs, Hikvision, TP-Link/Tapo (`/stream1`) and Uniview
(`/media/video1`, `/video1`).

**It does not cover Axis (`/axis-media/media.amp`) or Reolink
(`/h264Preview_01_main`).** On those two makes the sweep will report that none of the
twelve answered, which is true and is *not* the same as "this camera has no RTSP". Take
the address from the table above or off the camera's own page, and pass it with
`--stream-path` (macOS/Linux) or `-StreamPath` (Windows).

---

## Correcting this file

If you connect a camera of any make listed here, one line is worth adding: the make, the
firmware version off its web page, and the path that actually worked. The **Verified**
column exists so that the day this table stops being mostly guesswork is visible in the
table itself.
