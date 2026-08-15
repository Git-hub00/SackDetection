"""Turning a stored camera calibration into a pipeline `Calibration` (FS-103, FS-308).

One function, used by both the live camera worker and the upload worker. FS-804
requires an uploaded file to be analysed by the *identical* pipeline the live
cameras use, and the counting region is part of that pipeline: a camera whose bed
is traced by hand counts one way and the same camera's recording counted another
way is exactly the disagreement an operator uploads a file to settle.

The stored shape is normalised 0–1 (`camera.calibration["current"]`); a
`Calibration` is in pixels. Everything here is that conversion and its defaults.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - import cycle at runtime, types only
    from app.vision.pipeline import Calibration

#: Used when no zone was drawn: monitor the whole frame, with a band wide enough to
#: cover any bed. Less accurate than a drawn zone and it still counts, which is the
#: right trade — the Settings screen says "not calibrated" so the operator can fix
#: it, whereas a narrow guessed band would report a confident zero.
DEFAULT_BED_BAND = (0.35, 0.95)


def calibration_from_stored(stored: dict[str, Any] | None, width: int, height: int) -> Calibration:
    """`camera.calibration` (or None) as a pixel-space `Calibration` for this frame."""
    from app.vision.pipeline import Calibration

    current = (stored or {}).get("current") or {}
    zone = [(float(x), float(y)) for x, y in current.get("loading_zone", [])]
    band = current.get("bed_band") or {}
    bed = current.get("fixed_bed_zone")
    return Calibration.from_normalised(
        zone,
        (
            float(band.get("y1", DEFAULT_BED_BAND[0])),
            float(band.get("y2", DEFAULT_BED_BAND[1])),
        ),
        width=width,
        height=height,
        # FS-103/OQ-18: when the operator drew the bed, counting happens against it
        # rather than against a detected vehicle. Dropping it here would silently
        # revert to FS-306 — and on a bed-mounted camera FS-306 counts zero, which
        # is exactly the fault this mode exists to fix.
        fixed_bed_zone=[(float(x), float(y)) for x, y in bed] if bed else None,
    )
