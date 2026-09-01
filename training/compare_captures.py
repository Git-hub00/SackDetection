"""Per-clip old-vs-new comparison from two capture dumps.

The metric that decides whether a model ships is NOT boxes-per-frame (more boxes can be
more false positives) and NOT mAP on a leaky split. It is DROPOUT LENGTH: how many frames
a track that the counter is following disappears for. A dropout longer than the tracker's
tolerance splits one sack into two tracks, or loses it entirely, and that is what makes a
count wrong. So the headline columns are `gaps>1f` and `longest`.
"""
import json
import sys
from collections import defaultdict


def stats(path):
    d = json.load(open(path))
    frames = d["frames"]
    per_track = defaultdict(list)          # id -> [analysed-frame index k, ...]
    n_boxes = 0
    tall = 0
    empty = 0
    for f in frames:
        s = f["sacks"]
        if not s:
            empty += 1
        n_boxes += len(s)
        for b in s:
            tid, x1, y1, x2, y2 = b[0], b[1], b[2], b[3], b[4]
            w, h = x2 - x1, y2 - y1
            if w > 0 and h / w > 1.6:
                tall += 1
            per_track[tid].append(f["k"])
    gaps = []
    for tid, ks in per_track.items():
        ks.sort()
        for a, b in zip(ks, ks[1:]):
            if b - a > 1:
                gaps.append((b - a - 1, tid, a, b))
    gaps.sort(reverse=True)
    long_tracks = sum(1 for ks in per_track.values() if len(ks) >= 4)
    return {
        "frames": len(frames),
        "boxes": n_boxes,
        "boxes_per_frame": round(n_boxes / max(1, len(frames)), 2),
        "empty_frames": empty,
        "empty_pct": round(100.0 * empty / max(1, len(frames)), 1),
        "tall_over_1p6": tall,
        "tracks": len(per_track),
        "tracks_ge4": long_tracks,
        "gaps_over_1f": len(gaps),
        "longest_gap": gaps[0][0] if gaps else 0,
        "top5_gaps": [g[0] for g in gaps[:5]],
    }


def pct(new, old):
    if old == 0:
        return "n/a" if new == 0 else f"+{new} (from 0)"
    return f"{(new - old) / old * 100:+.1f}%"


rows = []
for label, oldp, newp in [tuple(a.split("=")) for a in sys.argv[1:]]:
    o, n = stats(oldp), stats(newp)
    rows.append((label, o, n))

keys = ["frames", "boxes", "boxes_per_frame", "empty_frames", "empty_pct", "tall_over_1p6",
        "tracks", "tracks_ge4", "gaps_over_1f", "longest_gap"]
for label, o, n in rows:
    print(f"\n===== {label} =====")
    print(f"{'metric':>16} {'v1 (shipping)':>15} {'v2 (new)':>12} {'change':>14}")
    for k in keys:
        print(f"{k:>16} {str(o[k]):>15} {str(n[k]):>12} {pct(n[k], o[k]):>14}")
    print(f"{'top5 gaps v1':>16} {o['top5_gaps']}")
    print(f"{'top5 gaps v2':>16} {n['top5_gaps']}")

print("\n\n===== SHIP DECISION TABLE (the two columns that matter) =====")
print(f"{'clip':>6} {'gaps>1f v1':>11} {'gaps>1f v2':>11} {'chg':>8}   {'longest v1':>11} {'longest v2':>11} {'chg':>8}")
for label, o, n in rows:
    print(f"{label:>6} {o['gaps_over_1f']:>11} {n['gaps_over_1f']:>11} {pct(n['gaps_over_1f'], o['gaps_over_1f']):>8}   "
          f"{o['longest_gap']:>11} {n['longest_gap']:>11} {pct(n['longest_gap'], o['longest_gap']):>8}")
