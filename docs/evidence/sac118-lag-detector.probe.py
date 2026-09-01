"""B4: find a rule that kills the interleaved-coverage false positive without
killing real-lag detection. Empirical, all candidates on the same trials."""
import random

# The withdrawn module's internals, inlined verbatim so this probe stays runnable after
# backend/app/services/camera_lag.py was removed from the tree. Copied from 287ecd8.
SEARCH_TOLERANCE_S = 0.10
LAG_STEP_S = 0.05
MIN_EVENTS = 6
MIN_PEAK_SHARE = 0.5
MIN_PEAK_ADVANTAGE = 0.25


def _pair_residuals(a, b, lag_s, tolerance_s):
    """Greedy one-to-one pairing of two sorted streams with b shifted back by lag_s."""
    shifted = [t - lag_s for t in b]
    i = j = 0
    residuals = []
    while i < len(a) and j < len(shifted):
        gap = a[i] - shifted[j]
        if abs(gap) <= tolerance_s:
            residuals.append(b[j] - a[i])
            i += 1
            j += 1
        elif gap > 0:
            j += 1
        else:
            i += 1
    return residuals


def _median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def _underlying_spacing(times):
    """10th percentile of adjacent gaps - the shipped estimate of true sack spacing."""
    gaps = sorted(y - x for x, y in zip(times, times[1:]) if y > x)
    if not gaps:
        return 0.0
    return gaps[max(0, int(0.10 * (len(gaps) - 1)))]

QUANT = 0.25  # analysis interval at the 4.0 fps floor

def p(vals, q):
    v = sorted(vals)
    if not v:
        return 0.0
    return v[max(0, min(len(v) - 1, int(q * (len(v) - 1))))]

def union_gaps(a, b):
    u = sorted(a + b)
    return [y - x for x, y in zip(u, u[1:]) if y - x > 1e-9]

def estimate(a, b, window_s, *, cap_mode, cap_frac, alias_veto):
    a, b = sorted(a), sorted(b)
    if len(a) < MIN_EVENTS or len(b) < MIN_EVENTS:
        return None
    smaller = min(len(a), len(b))
    max_lag = 3.0
    if cap_mode == "stream":
        sp = min(_underlying_spacing(a), _underlying_spacing(b))
    elif cap_mode == "union_p50":
        g = union_gaps(a, b); sp = p(g, 0.50)
    elif cap_mode == "union_p10":
        g = union_gaps(a, b); sp = p(g, 0.10)
    else:
        sp = 0.0
    if sp > 0:
        max_lag = min(max_lag, sp * cap_frac)
    zero_share = len(_pair_residuals(a, b, 0.0, window_s)) / smaller
    best_lag = 0.0
    best_paired = len(_pair_residuals(a, b, 0.0, SEARCH_TOLERANCE_S))
    steps = int(round(max_lag / LAG_STEP_S))
    for k in range(-steps, steps + 1):
        lag = k * LAG_STEP_S
        n = len(_pair_residuals(a, b, lag, SEARCH_TOLERANCE_S))
        if n > best_paired or (n == best_paired and abs(lag) < abs(best_lag)):
            best_lag, best_paired = lag, n
    res = _pair_residuals(a, b, best_lag, SEARCH_TOLERANCE_S)
    refined = _median(res) if res else best_lag
    peak_share = len(_pair_residuals(a, b, refined, window_s)) / smaller
    sharp = (smaller >= MIN_EVENTS and peak_share >= MIN_PEAK_SHARE
             and peak_share - zero_share >= MIN_PEAK_ADVANTAGE)
    if sharp and alias_veto is not None:
        g = union_gaps(a, b)
        med = p(g, 0.50)
        if med > 0 and abs(refined) / med >= alias_veto:
            sharp = False
    return round(refined, 3), peak_share, zero_share, sharp

def quant(t, rng):
    return round(t / QUANT) * QUANT

def truth_times(n, spacing, rng, jitter=0.15):
    t, out = 0.0, []
    for _ in range(n):
        out.append(t)
        t += spacing * (1.0 + rng.uniform(-jitter, jitter))
    return out

def indep(n, spacing, recall, lag, rng):
    T = truth_times(n, spacing, rng)
    a = [quant(t, rng) for t in T if rng.random() < recall]
    b = [quant(t + lag, rng) for t in T if rng.random() < recall]
    return a, b

def interleaved(n, spacing, rng, dropout=0.0):
    T = truth_times(n, spacing, rng)
    a = [quant(t, rng) for i, t in enumerate(T) if i % 2 == 0 and rng.random() >= dropout]
    b = [quant(t, rng) for i, t in enumerate(T) if i % 2 == 1 and rng.random() >= dropout]
    return a, b

CANDS = {
    "R0 current  stream x0.50": dict(cap_mode="stream", cap_frac=0.50, alias_veto=None),
    "R1 stream x0.45         ": dict(cap_mode="stream", cap_frac=0.45, alias_veto=None),
    "R2 stream x0.40         ": dict(cap_mode="stream", cap_frac=0.40, alias_veto=None),
    "R3 union_p50 x0.90      ": dict(cap_mode="union_p50", cap_frac=0.90, alias_veto=None),
    "R4 stream0.5+veto0.80   ": dict(cap_mode="stream", cap_frac=0.50, alias_veto=0.80),
    "R5 stream0.5+veto0.90   ": dict(cap_mode="stream", cap_frac=0.50, alias_veto=0.90),
}
WINDOW = 0.5
SEEDS = 200

print("=== A. INTERLEAVED coverage, no lag, truth exact -> ANY fault is B4 ===")
for name, kw in CANDS.items():
    bad = 0; tot = 0
    for sp in (1.0, 1.5, 2.0, 2.5, 3.0):
        for drop in (0.0, 0.15, 0.30):
            for s in range(SEEDS // 5):
                rng = random.Random(hash((sp, drop, s)) & 0xFFFF)
                a, b = interleaved(80, sp, rng, drop)
                e = estimate(a, b, WINDOW, **kw)
                if e is None: continue
                tot += 1
                if e[3] and abs(e[0]) > WINDOW: bad += 1
    print(f"  {name}  false faults {bad:5d}/{tot:5d}  ({100*bad/max(tot,1):5.1f}%)")

print("\n=== B. NO lag, independent missing (the original FP suite) -> must stay 0 ===")
for name, kw in CANDS.items():
    bad = 0; tot = 0
    for rec in (0.33, 0.42, 0.485, 0.55, 0.676, 0.85):
        for sp in (2.0, 3.0, 5.0):
            for s in range(SEEDS // 6):
                rng = random.Random(hash((rec, sp, s, 7)) & 0xFFFF)
                a, b = indep(60, sp, rec, 0.0, rng)
                e = estimate(a, b, WINDOW, **kw)
                if e is None: continue
                tot += 1
                if e[3] and abs(e[0]) > WINDOW: bad += 1
    print(f"  {name}  false faults {bad:5d}/{tot:5d}  ({100*bad/max(tot,1):5.1f}%)")

print("\n=== C. REAL constant lag -> detection rate, and SIGN correctness ===")
for name, kw in CANDS.items():
    hit = 0; tot = 0; flip = 0
    for lag in (0.6, 0.8, 1.0, 1.2):
        for sp in (2.0, 3.0, 5.0):
            for rec in (1.0, 0.85, 0.676, 0.5):
                for s in range(12):
                    rng = random.Random(hash((lag, sp, rec, s, 13)) & 0xFFFF)
                    a, b = indep(60, sp, rec, lag, rng)
                    e = estimate(a, b, WINDOW, **kw)
                    if e is None: continue
                    tot += 1
                    if e[3] and abs(e[0]) > WINDOW:
                        hit += 1
                        if e[0] < 0: flip += 1
    print(f"  {name}  detected {hit:5d}/{tot:5d} ({100*hit/max(tot,1):5.1f}%)  sign-flipped {flip}")
