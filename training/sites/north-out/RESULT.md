# north-out — first site model, measured

Camera: "Unload point North", 352×288 H.265, 148 s clip supplied 15 August 2026.
Two lorries side by side; workers carry white woven sacks from the left load across
the bay. The camera is mounted over the tailgate looking **into** the bed, so this
site uses FS-308 fixed-bed calibration.

## The model

| | Before (synthetic only) | After (site fine-tune) |
|---|---|---|
| Sacks found on this camera's frames | none — boxes on empty background | P 0.685 / R 0.676, mAP50 0.666 |
| Counted on the 148 s clip | **0** | **9** |
| Export parity (ONNX, and as the product serves it) | — | 1.000, IoU median 0.992 |
| NFR-204 verdict | BRING_UP | **BRING_UP** — unchanged, and correctly so |

Trained 14 epochs from the synthetic checkpoint at `lr0=0.002`, on 990 site frames
mixed with the 3 200 synthetic ones so the `vehicle` class survives. 2.2 hours on 4
CPU cores.

## Is the 9 right?

Three checks, none of them a substitute for a person counting.

**1. Every counted event is a real sack.** The frame at each of the nine
`video_ts` values was pulled from the annotated output and looked at: nine white
sacks, boxes tight, all inside the drawn bed. No false positives.

**2. Nothing was missed that the detector can see.** An independent sweep — raw
video, detector called directly, confidence 0.45, every 5th frame, no tracker and no
FSM — found sacks inside the bed zone in 60 of the 148 seconds, grouping into **nine
runs**. Each run matches a counted event within 0.4 s. So the tracker, the FSM and
the zone are neither dropping detections nor double-counting them.

```
 run(s)      len  peakconf  nearest counted   matched
   1-7       7s   0.88         2.3s ( 0.3s)   yes
  33-41      8s   0.89        34.4s ( 0.4s)   yes
  44-49      5s   0.90        45.7s ( 0.3s)   yes
  54-61      8s   0.90        56.1s ( 0.1s)   yes
  69-74      6s   0.86        70.1s ( 0.1s)   yes
  99-105     7s   0.92       101.0s ( 0.0s)   yes
 111-119     8s   0.90       113.1s ( 0.1s)   yes
 127-134     8s   0.84       130.0s ( 0.0s)   yes
 145-147     3s   0.84       146.8s ( 0.2s)   yes
```

**3. The spacing is plausible.** Events fall 11–32 s apart, which is what two
workers carrying one sack at a time across a bay look like.

## What none of that establishes

Both checks above use **the same model**. They prove the pipeline around it is
faithful — they cannot prove the model isn't blind to a sack neither pass sees. The
training labels came from a brightness heuristic that a person then accepted or
rejected in whole tracks, so measuring the model against held-out frames from that
same process measures *agreement*, not correctness.

That is why `training/evaluate.py` reports **BRING_UP** on numbers that look
respectable, and will keep doing so until a dataset declares
`label_provenance: human-verified`. One clip where somebody counted the sacks and
wrote the number down converts every figure on this page from "consistent" to
"measured", and nothing in software substitutes for it (DR-102).

## Reproducing

Weights and ONNX are gitignored. Everything needed to rebuild them is here:
`decisions.json` (which tracks a reviewer accepted), `dataset.json` (what that
produced), `model_card.json` (how it was trained), `evaluation.json`, `export.json`.
The commands are in `ops/install.md` §3a-bis.
