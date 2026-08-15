"""Per-frame observation records (FS-203) — the counting engine's sole input.

Counting logic never re-reads pixels: M2 emits these records and M3 consumes
them.

``zones`` carries the FS-203 zone-membership flags. The tracker cannot fill
them (it has no calibration), so the pipeline stage that owns the camera's
calibration populates them right after tracking — see
``app/vision/pipeline.py``. The field is a mapping of zone key → membership so
one track can be inside a loading zone and a specific vehicle's interior zone
at the same time.

Naming: ``model_version_name`` is the detector's human-readable version string.
It is deliberately NOT called ``model_version_id`` — that name belongs to the
integer foreign key on ``sessions``/``count_events`` (TDD §5), and conflating a
string tag with a database id is how a bad model becomes unattributable.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TrackedObject:
    track_id: int
    class_name: str  # "sack" | "vehicle"
    bbox: tuple[float, float, float, float]
    confidence: float
    # FS-203 zone-membership flags, filled by the calibration-aware stage.
    zones: dict[str, bool] = field(default_factory=dict)

    def in_zone(self, key: str) -> bool:
        return self.zones.get(key, False)


@dataclass(frozen=True)
class FrameObservation:
    #: None for an offline run over a file: no camera produced these frames.
    camera_id: int | None
    ts: float  # system-clock seconds (DR-104); the ONLY ordering time base
    video_ts: float  # video-relative seconds (uploads/catch-up provenance)
    model_version_name: str  # required: provenance is never optional (OQ-19)
    sacks: list[TrackedObject] = field(default_factory=list)
    vehicles: list[TrackedObject] = field(default_factory=list)
