"""Request/response models mirroring TDD §6.

Every response model is explicit rather than "whatever the ORM row had". Two
reasons that matter here: the API is the only thing the dashboard can see, so a
field silently disappearing is a screen silently going blank; and a count is a
number someone may dispute months later, so what the API says a session contains
has to be pinned by a schema and a test rather than by an ORM default.

Where a count could be misread, the field name says which count it is:
``loaded_count``/``removed_count`` are the AI's own tallies and never change,
``net_count`` is derived by the database, and ``corrected_net`` is an operator's
override that sits alongside them instead of replacing them (BR-23).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Severity = Literal["red", "orange"]
SessionStatus = Literal["ACTIVE", "DEPARTING", "COMPLETED", "PROCESSING", "FAILED"]
CameraStatusName = Literal["OK", "OFFLINE", "POOR_VIEW", "UNREACHABLE"]
#: SAC-65/SAC-68. Which kind of source a camera is, and therefore what shape its
#: `stream_url` has: RTSP CCTV, or the IP Webcam app on an Android phone. A `Literal`
#: rather than a plain `str` so a typo in a PUT is a 422 naming both values instead of
#: a stored kind no probe knows how to build candidates for.
CameraKindName = Literal["RTSP", "IPWEBCAM"]


class Model(BaseModel):
    """Base for every request and response body.

    `extra="forbid"` is the load-bearing part. Without it, a request body carrying a
    field this schema does not declare was **silently dropped and the call answered
    200** — so `PUT /api/site {"site_nane": "…"}` reported that a write had happened,
    returned the row unchanged, and left the operator to work out from the screen that
    their new site name had gone nowhere. A 2xx on a PUT is a claim the write landed.

    That is this project's defining failure shape at the API boundary: an operation
    reports success for something it did not do, and nothing surfaces the fact. A 422
    naming the field it does not recognise is the whole fix, and it is one line.

    Safe on responses too, which share this base: they are built from declared fields
    (`from_attributes` reads only those), so forbidding extras there catches a typo in
    an outgoing model rather than shipping a key no client expects.
    """

    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="forbid")


# ── Areas & cameras ────────────────────────────────────────────────────────


class AreaIn(Model):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    #: SAC-65. The yard's own words for where this loading point is — "Front weighbridge
    #: side". Optional, and NOT in contract §3, which only adds `note` to the response;
    #: it is here because a column nobody can write is a column that stays NULL for ever,
    #: and the Settings screen's "+ Add" offers the field.
    #:
    #: On a rename, a request that does not mention `note` leaves the stored note alone —
    #: see `rename_area`, which checks `model_fields_set` rather than the value. Treating
    #: an absent field as `null` would let renaming a loading point silently delete the
    #: note somebody wrote about it, and neither the client nor the operator would see it
    #: happen.
    note: Annotated[str, Field(max_length=2000)] | None = None


class AreaOut(Model):
    id: int
    name: str
    #: SAC-65 · contract §3. The yard's own words for this place, or `None` when nobody
    #: has written any. `None` and `""` are kept apart deliberately: a loading point with
    #: no note renders without one, where an empty string would render a blank line under
    #: the name that reads as a note that was lost.
    note: str | None = None
    #: Whether BR-11 auto-start can work in this area at all.
    #:
    #: A session opens when a sack is seen inside a *detected vehicle*, so an area
    #: whose every camera is in FS-103 fixed-bed mode can never open one: those
    #: cameras look INTO a bed and never see a vehicle-shaped object. They count
    #: perfectly well once a session exists — the operator has to start it.
    #:
    #: On the wire so the Settings screen can say so. Without it, tracing a bed
    #: produces a calibrated camera, a green dot, and a permanent zero, which is
    #: the fault fixed-bed mode was added to remove rather than relocate.
    auto_sessions_possible: bool = True


class AreaModeIn(Model):
    mode: Literal["AUTO", "MANUAL"]


class CameraIn(Model):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    area_id: int
    stream_url: Annotated[str, Field(min_length=1, max_length=2000)]
    is_primary: bool = False
    #: SAC-65/SAC-68. What kind of source this is. `RTSP` — the default and what every
    #: existing caller means — takes `stream_url` exactly as typed; `IPWEBCAM` treats it
    #: as a phone's *address* and discovers which of the app's endpoints answers, storing
    #: the one that did.
    kind: CameraKindName = "RTSP"
    #: SAC-65. Whether this camera's own sack tally counts towards the loads it watches.
    #: Several cameras in one area may have it, and that is the cross-check rather than a
    #: mistake — see `CameraOut.counts_sacks`.
    counts_sacks: bool = False


class CameraPatch(Model):
    name: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    stream_url: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    is_primary: bool | None = None
    #: SAC-61. Which sack detector this camera runs. `""` clears it back to the global
    #: default; `None` means "not part of this request", like every other field here.
    #:
    #: The empty string is a real value rather than a quirk: a model fine-tuned on this
    #: camera can be wrong for it later — a re-mount, a new lens — and an operator needs a
    #: way back to the default without knowing what the default is called.
    detect_model: str | None = None
    #: SAC-65/SAC-68. Change what kind of source this camera is. `None` means "not part of
    #: this request", like every other field here. Changing the kind does NOT re-probe on
    #: its own — `POST /api/cameras/{id}/test` is the call that probes and stores what
    #: answered, and keeping the two apart means an operator can correct a mis-typed kind
    #: on a phone that is currently switched off.
    kind: CameraKindName | None = None
    #: SAC-65. Whether this camera contributes a sack count. Written from the camera screen
    #: and from Settings' "where the count is cross-checked". Not in contract §3, which
    #: adds it to the response only; a flag no client can set would leave the cross-check
    #: permanently off.
    counts_sacks: bool | None = None


class BedBand(Model):
    """Vehicle-bed band as a fraction of frame height (0 = top, 1 = bottom)."""

    y1: Annotated[float, Field(ge=0.0, le=1.0)]
    y2: Annotated[float, Field(ge=0.0, le=1.0)]


#: Normalised point. The bound is the contract: the pipeline works in pixels, and a
#: pixel value arriving here would be stored as a calibration ~1900x larger than the
#: frame, which silently rejects every detection.
NormalisedPoint = tuple[
    Annotated[float, Field(ge=0.0, le=1.0)], Annotated[float, Field(ge=0.0, le=1.0)]
]


class CountingLineIn(Model):
    """A hand-drawn counting line, in normalised 0-1 coordinates.

    Two endpoints and a point on the truck ('in') side. The side is marked rather
    than inferred from the order of the endpoints, so the drawing order cannot
    silently flip which direction of crossing scores +1.
    """

    a: NormalisedPoint
    b: NormalisedPoint
    inside: NormalisedPoint


class CalibrationIn(Model):
    """FS-103 calibration **in normalised 0-1 coordinates**.

    Normalised rather than pixels so a zone drawn once survives an encoder
    resolution change. The conversion to pixels happens in exactly one place
    (`Calibration.from_normalised`), and both ends refuse the other unit.
    """

    loading_zone: list[NormalisedPoint]
    bed_band: BedBand
    ref_frame: bool = True
    #: FS-103/OQ-18 — the truck bed, drawn directly, for cameras where no whole
    #: vehicle is ever in shot.
    #:
    #: FS-306's counting region is `vehicle bbox ∩ bed band`, which assumes the truck
    #: is visible as an object. At an unloading point the camera commonly looks down
    #: *into* the bed and the truck fills the frame — nothing vehicle-shaped exists to
    #: detect, the derived zone is degenerate every frame, and the camera counts zero
    #: with a perfect detector. Drawing the bed is what makes that mounting work, and
    #: FR-101 requires the mill's existing cameras to work.
    #:
    #: Omitted (the default) keeps FS-306, which is better where the whole truck IS
    #: visible because the zone follows a truck that parks differently each time.
    fixed_bed_zone: list[NormalisedPoint] | None = None
    #: An optional line-crossing counting mode. When present the camera counts a sack
    #: as its track crosses this line, instead of when it settles in the bed zone.
    #: Omitted (the default) keeps the bed-zone counting the camera has today.
    counting_line: CountingLineIn | None = None


class RecordingIn(Model):
    policy: Literal["OFF", "ON", "ASK"]
    retention_days: Annotated[int, Field(ge=1, le=3650)] | None = None


class CameraOut(Model):
    id: int
    name: str
    area_id: int
    stream_url: str
    #: SAC-65 · contract §3. RTSP CCTV, or the IP Webcam app on a phone.
    kind: CameraKindName = "RTSP"
    #: SAC-65 · contract §3. This camera contributes a sack count at its loading point.
    #:
    #: More than one camera per area may have it set, and that is the point rather than a
    #: state to guard against: two tallies over one bed are the cross-check, and the gap
    #: between them is what tells a mill a camera needs moving. Deliberately NOT
    #: `is_primary`, which answers a different question — whose picture is this area's
    #: main view — and can only ever be true for one camera.
    counts_sacks: bool = False
    is_primary: bool
    status: CameraStatusName
    below_floor: bool
    #: Frames per second the detector is actually managing on this camera (SAC-45).
    #: None until a worker has measured it — which is not the same as "slow".
    analysis_fps: float | None = None
    #: What the operator should be told about this camera right now, ready to render.
    #: Built server-side so every surface says the same thing about the same camera.
    banners: list[str] = Field(default_factory=list)
    probe: dict | None = None
    calibration: dict | None = None
    recording_policy: str
    recording_retention_days: int | None = None
    #: SAC-61. This camera's own sack detector, or `None` for the global default.
    #:
    #: Reported so an operator can see WHICH model produced a count on WHICH camera. A
    #: dashboard that showed one model name for an installation running two of them would
    #: attribute a number to the wrong detector, which is the kind of wrong that survives
    #: into a dispute six months later.
    detect_model: str | None = None


class RelayCameraIn(Model):
    """SAC-82. Add a camera this server cannot reach, so it publishes to us instead.

    No `stream_url`, deliberately: the whole point is that the operator has no address
    that works from here, and asking them for an internal one is how the pilot's camera
    row came to be written by hand. The address is generated
    (`app.services.relay.next_ingest_path`) and the publish target is returned.
    """

    name: Annotated[str, Field(min_length=1, max_length=120)]
    area_id: int
    is_primary: bool = False
    counts_sacks: bool = False


class RelayTargetOut(Model):
    """Where to send this camera's video, and what has to be true before it arrives."""

    #: `app/stream` — the ingest path this camera owns and no other camera may share.
    path: str
    #: The RTMP address the camera (or `ops/push-camera.*`) publishes to. Carries no
    #: credential: this response reaches a browser on a stack with no login of its own
    #: (R-06), which is the same reason `CameraOut.stream_url` is redacted.
    publish_url: str
    #: The `.env` keys holding this path's publish user and password — the NAMES, so an
    #: operator is told where to read them without the secret travelling.
    publish_user_setting: str
    publish_pass_setting: str
    #: What has to be run before the ingest server knows this path exists.
    config_command: str
    #: True when this is the path an untouched `.env` already renders, so nothing has to
    #: be regenerated or restarted before this camera can publish.
    ready: bool


class RelayCameraOut(Model):
    """The stored camera, and the target it is waiting on."""

    camera: CameraOut
    relay: RelayTargetOut


# ── Sessions ───────────────────────────────────────────────────────────────


class CountEventOut(Model):
    id: int
    camera_id: int | None = None
    track_id: int
    vehicle_label: str
    type: Literal["LOAD", "REMOVE"]
    source: str
    ts: datetime
    confidence: float
    evidence_asset_id: int | None = None
    #: Seconds from the start of the source video (FS-805, FS-806).
    #:
    #: The pipeline has always computed this and stored it in `extra.video_ts`; it
    #: had no field on the wire, so it never left the database. For an UPLOAD that
    #: made the whole event list unreadable — `ts` is when the *analysis* ran, so a
    #: recording of yesterday's 16:00 load showed timestamps from whenever somebody
    #: happened to press Upload — and it made FS-806's "jump to event" impossible to
    #: build, because there was no time to seek to.
    #:
    #: Null on a live session, where `ts` is the real world and is the right answer.
    video_ts: float | None = None


class CorrectionOut(Model):
    id: int
    original_net: int
    corrected_net: int
    reason: str | None = None
    evidence_ref: str | None = None
    actor: str
    created_at: datetime


class CorrectionIn(Model):
    corrected_net: Annotated[int, Field(ge=0, le=100_000)]
    reason: Annotated[str, Field(max_length=2000)] | None = None
    evidence_ref: Annotated[str, Field(max_length=500)] | None = None


class AlertOut(Model):
    id: int
    session_id: int | None = None
    camera_id: int | None = None
    code: str
    severity: str
    message: str
    #: The FS-601 catalogue's heading for this code — the words FS-602's table quotes,
    #: built server-side for the reason `CameraOut.banners` is: every surface then says
    #: the same thing about the same condition, and the browser cannot hold a second,
    #: staler copy of the catalogue. `message` is this row's own detail underneath it.
    #:
    #: Empty for a code the catalogue does not know rather than raising: an alert row is
    #: a record of something that went wrong, and refusing to serve the whole list
    #: because one row has an unrecognised code would take away every OTHER diagnosis on
    #: the screen. `AlertService.spec_for` already refuses unknown codes on the way IN,
    #: which is where a typo can still be fixed.
    banner: str = ""
    started_at: datetime
    ended_at: datetime | None = None
    evidence_asset_id: int | None = None
    reviewed_at: datetime | None = None
    #: Evidence provenance: `clip` is complete | partial | unavailable | failed, with
    #: `clip_coverage` when partial. Without this on the wire, the migration that
    #: added the column changes nothing an operator can see — and a 40%-covered clip
    #: reaches the reviewer looking complete, which is the BR-19 claim it exists to
    #: prevent.
    extra: dict | None = None

    @model_validator(mode="after")
    def _fill_banner(self) -> AlertOut:
        """Look the FS-601 heading up from `code`, unless a caller supplied one.

        On the model rather than at the four `AlertOut.model_validate` call sites. A fifth
        site added later would otherwise ship `banner: ""` and the banner strip would
        render a blank line — the shape of failure this whole change exists to close, one
        layer in. Here it cannot be forgotten.

        The import is function-local for the reason `camera_worker.build_pipeline`'s are:
        this module is otherwise pure pydantic, and importing a service at module scope
        would pull the ORM in behind it wherever a schema is imported.
        """
        if not self.banner:
            from app.services.alerts import CATALOGUE

            spec = CATALOGUE.get(self.code)
            if spec is not None:
                self.banner = spec.banner
        return self


class GapOut(Model):
    id: int
    camera_id: int
    started_at: datetime
    ended_at: datetime
    status: str


class MediaOut(Model):
    id: int
    kind: str
    size_bytes: int
    #: Where the bytes are. A filesystem path relative to the media root, or an
    #: `s3://bucket/key` URI for a SAC-59 session archive.
    #:
    #: Exposed because the two are served by different endpoints, and a client that
    #: cannot tell them apart will send an archive to `/api/media/{id}` and get a 409
    #: it has no way to interpret. The scheme is the discriminator.
    path: str
    camera_id: int | None = None
    ts_start: datetime | None = None
    ts_end: datetime | None = None
    retention_until: datetime | None = None


class SessionSummary(Model):
    id: int
    type: str
    area_id: int | None = None
    vehicle_label: str
    status: str
    mode: str
    preexisting_sacks: bool
    loaded_count: int
    removed_count: int
    net_count: int
    #: Aliased to the DDL's `corrected_count` column. The alias is deliberate: the
    #: API speaks of a net figure (it is compared against `net_count`), the schema
    #: column is named `corrected_count`, and writing to a name the table does not
    #: have is a silent no-op — which is exactly the bug this alias replaced.
    corrected_net: int | None = Field(default=None, validation_alias="corrected_count")
    started_at: datetime | None = None
    ended_at: datetime | None = None
    finalized_at: datetime | None = None
    #: SAC-58. Whole seconds between start and end, derived by the database.
    #:
    #: NULL while the load is open, and the UI must render that as a running clock from
    #: `started_at` rather than as a dash — an open load has an elapsed time even though
    #: it does not yet have a duration.
    duration_s: int | None = None
    #: SAC-58. When the most recent count landed. Written in the same transaction as the
    #: count, so it never disagrees with the totals beside it.
    #:
    #: This is the field that separates "this load is finished" from "this load has gone
    #: quiet", which a total on its own cannot.
    last_count_at: datetime | None = None
    #: Populated by the list endpoint so the History screen can badge a row
    #: without a second request per session (FS-706).
    alert_count: int = 0
    unreviewed_alert_count: int = 0
    #: FS-305 · the load's own count-integrity sentence, or NULL when there is nothing to
    #: say. Composed by `services.count_integrity` from this load's SYSTEM alerts.
    #:
    #: **On the LIST payload and not only the detail one**, and that placement is the
    #: point. `Caveats.tsx` records the gap it closes: the two coverage flags travel on
    #: the list precisely so a day of loads can be scanned without opening each one, and
    #: `notes` — which carries the comparable facts — is detail-only, so a row in the
    #: table cannot know. A load whose total is short by one deserves the stronger of
    #: those two treatments, not the weaker: somebody scanning yesterday's loads for the
    #: one that disagrees with the weighbridge is the person this field is for.
    #:
    #: Derived, so no migration and no column: it is read from the `alerts` rows that
    #: already exist, by the same one grouped query `alert_count` uses. A stored column
    #: would be a second copy of a fact the alerts table already holds, and the two would
    #: eventually disagree about whether a load is short.
    count_integrity: str | None = None
    #: Whether any window of this session went unwatched (FS-1103/BR-19). A history
    #: row for an incomplete count must not look identical to a clean one, and the
    #: flag has to travel with the LIST payload — an operator scanning a day of loads
    #: will not open each row to find out.
    has_unverified_gap: bool = False
    #: SAC-67 · FS-503. **The load's count** — the one figure to display, resolved by
    #: `services.counts.resolve_load_count`, which ranks FOUR sources and not three: a
    #: correction if one was made, otherwise the reconciled count (SAC-117 · FS-507 — each
    #: distinct sack counted once across the cameras that saw it), otherwise the highest
    #: per-camera tally, otherwise `net_count`.
    #:
    #: Rank 2 was missing from this line for the whole of SAC-117, and it is the rank that
    #: IS the figure on every two-camera load taken since: a reader of this docstring alone
    #: would conclude a cross-checked load displays the higher camera's tally, which is the
    #: rule SAC-117 superseded.
    #:
    #: On the LIST payload and not only on the detail one, because the Loads table shows a
    #: count per row. Without it every client would have to re-derive the ranking from
    #: `corrected_net` and `net_count`, could not see the per-camera tallies from a list
    #: response at all, and would therefore show a two-camera load's total — the sum of
    #: both cameras' events — where its page shows the resolved figure: the reconciliation
    #: on a matched two-camera load, and the highest tally only on a load no reconciliation
    #: could be computed for. Two numbers for one load on two screens is the fault this
    #: field exists to prevent.
    #:
    #: It is also what the FS-706 `count`/`count_min`/`count_max` filters match, so the
    #: figure a row is found by is the figure the row displays.
    #:
    #: **Required, with no default.** It had `= 0`, and two of the three handlers that
    #: build a summary did not set it — so `POST /api/sessions/{id}/end` answered
    #: `final_count: 0` for a load that had just counted 12, while `GET` on the same load
    #: answered 12. Zero is the one default that reads as a real count rather than as a
    #: missing one, which is contract non-negotiable #1 exactly. With the default gone, a
    #: handler that forgets it raises a validation error on the way out instead of
    #: reporting that a truck was loaded with nothing.
    final_count: int


class PerCameraOut(Model):
    """One camera's own tally on one load (SAC-67 · FS-503).

    **Every count here is THIS CAMERA's, not a session total.** That distinction is the
    whole reason the three fields are on the wire. On a cross-checked load the session
    columns hold the sum of both cameras' events — `loaded_count` 77 for a truck that took
    40 — so a screen that printed those beside the load's headline said "77 put on, 0 taken
    off" under a count of 40, and its detail line read "Counted 77 / Final count 40". Both
    sentences are true about the columns and both assert that 37 sacks came back off a truck
    nothing came off. The figures that make the sentence true are the WINNING camera's own,
    which is what `is_highest` identifies.
    """

    camera_id: int
    camera_name: str
    net_count: int
    #: This camera's own +1s: sacks it saw settle on the bed. Never a session total.
    loaded_count: int
    #: This camera's own -1s: sacks it saw come back off. Never a session total — and on a
    #: load where nothing came off this is 0 on every camera, which is the point.
    removed_count: int
    #: True for EVERY camera holding the highest tally, so a tie reads as a tie. Crowning
    #: one of two cameras that agreed would tell an operator the comparison came out
    #: one-sided when it did not.
    is_highest: bool
    #: When this camera's most recent count landed, or `None` if it has not counted since
    #: the tally was rebuilt. A load whose two cameras are 30 apart is a different problem
    #: depending on whether the low one stopped an hour ago or is still counting.
    last_count_at: datetime | None = None


class ConsolidatedOut(Model):
    """What the cameras on one truck agree and disagree about (SAC-67 · FS-503).

    Only present when TWO OR MORE cameras counted. `null` otherwise, and that is not a
    missing value to be filled in with an agreement: one camera is not a cross-check, and
    a panel reporting "0 apart, they agree" about a single tally would read as
    corroboration that never happened.
    """

    #: The **highest per-camera tally** on this load. It is the load's count only where no
    #: rule above rank 3 applies — false on every reconciled load and on every corrected one,
    #: which is why `SessionSummaryOut.final_count` and not this field is the figure to show.
    #: Named `count` because that is what it meant when rank 3 was the top rule; the name is
    #: on the wire and kept, the claim it used to carry is not.
    count: int
    #: Highest minus lowest. A gap that widens over days is how a mill learns a camera
    #: needs moving, so it is reported rather than resolved away.
    gap: int
    agree: bool
    #: The server's sentence about the gap, shown verbatim so the load's page, the live
    #: card and the count sheet cannot word one disagreement three ways.
    note: str


class ReconciledOut(Model):
    """The load's count as DISTINCT sacks across its cameras (SAC-117 · FS-507).

    Present only when two or more cameras produced events, and `null` otherwise for the
    same reason `consolidated` is: one camera cannot corroborate itself, and a panel
    reporting "every sack confirmed" over a single stream would claim a cross-check that
    never happened.

    When present this IS the load's `final_count` (unless an operator has corrected it),
    and `per_camera` below becomes the evidence for it rather than the source of it. The
    two are served together on purpose: the figure is what an operator records, and the
    split between corroborated and single-camera sacks is how they judge whether to trust
    it without watching the video back.
    """

    #: Distinct sacks, LOAD clusters minus REMOVE clusters.
    net: int
    loaded: int
    removed: int
    #: Sacks two or more cameras saw. Counted once each, not once per camera.
    corroborated: int
    #: Sacks exactly one camera saw and that were confident enough to keep. A load where
    #: this is most of the total is a load whose figure deserves a hand count.
    single_camera: int
    #: Every crossing not counted, both reasons together — the margin on this figure.
    dropped: int
    #: Single-camera LOAD crossings below the confidence bar. These probably never
    #: happened, so the figure is right without them.
    dropped_unconfident: int = 0
    #: Single-camera REMOVE crossings with nothing to corroborate them. These probably DID
    #: happen — one camera saw a sack come off where the other could not — so the figure
    #: reads HIGH by this many. Counted apart from the unconfident ones because rolled
    #: together they are indistinguishable, and a truck emptied out of one camera's view
    #: then reads as "10 put on, 0 taken off" with the reason invisible.
    dropped_uncorroborated_remove: int = 0
    camera_count: int
    #: The server's sentence, shown verbatim so no two screens word one reconciliation
    #: differently.
    note: str


class SessionDetail(SessionSummary):
    """The FS-705 payload. `notes` is what tells a reader why a count is odd."""

    #: SAC-67 · contract §3. Every camera that counted on this load, highest first. `[]`
    #: for every load taken before per-camera tallies existed — which is an absence of
    #: evidence, and is why `final_count` falls back to `net_count` rather than to zero.
    per_camera: list[PerCameraOut] = Field(default_factory=list)
    consolidated: ConsolidatedOut | None = None
    #: SAC-117 · FS-507. The reconciled figure and its breakdown, or `null` for every load
    #: one camera watched, every upload, and every load that finished before SAC-117.
    reconciled: ReconciledOut | None = None
    notes: list[dict] = Field(default_factory=list)
    events: list[CountEventOut] = Field(default_factory=list)
    corrections: list[CorrectionOut] = Field(default_factory=list)
    alerts: list[AlertOut] = Field(default_factory=list)
    gaps: list[GapOut] = Field(default_factory=list)
    media: list[MediaOut] = Field(default_factory=list)
    model_version_name: str | None = None
    #: True while no model has cleared NFR-204 — the UI keeps its banner up.
    bring_up_model: bool = False


class SessionArchiveOut(Model):
    """SAC-59. What was stored, and how big it turned out.

    `raw_bytes` beside `size_bytes` is deliberate: it lets an operator see that a zip of
    video is almost exactly the size of the video, which is the honest answer to "why is
    the compressed archive not smaller". H.264 is already entropy-coded — measured on
    this site's own footage, deflate returns 99.5%-99.9% of the original — so the zip is
    a container that bundles the counts with the footage, not a space saving.
    """

    session_id: int
    key: str
    uri: str
    size_bytes: int
    raw_bytes: int
    #: How many video files went in. Zero is legitimate and is stated in the archive's
    #: own README rather than left as an empty folder.
    videos: int


class SessionStartIn(Model):
    area_id: int


class Page(Model):
    total: int
    page: int
    per_page: int


class SessionPage(Model):
    items: list[SessionSummary]
    page: Page


# ── Uploads ────────────────────────────────────────────────────────────────


class UploadOut(Model):
    id: int
    filename: str
    size_bytes: int
    status: str
    progress: float
    error: str | None = None
    total_frames: int | None = None
    session_id: int | None = None
    #: Which camera's calibration this file was analysed with, if the operator said.
    #: On the wire so the Uploads screen can show it: two analyses of the same
    #: footage with different calibrations give different counts, and "which zone
    #: was this counted against?" is the first question when they disagree.
    camera_id: int | None = None
    created_at: datetime
    eta_seconds: int | None = None
    #: When this row last actually moved. On the wire because a dead worker is
    #: otherwise indistinguishable from a slow one: PROCESSING, a 60% bar, and an ETA
    #: that grows on every poll all render exactly like work in progress. With this,
    #: the Uploads screen can say the analysis has stopped responding rather than
    #: leaving an operator watching a bar that will never move again.
    updated_at: datetime | None = None


# ── System ─────────────────────────────────────────────────────────────────


class CameraHealthOut(Model):
    id: int
    name: str
    status: CameraStatusName
    below_floor: bool
    fps: float | None = None
    lag_ms: int | None = None
    analysis_fps: float | None = None
    banners: list[str] = Field(default_factory=list)


class HealthOut(Model):
    cameras: list[CameraHealthOut]
    db: bool
    redis: bool
    #: Per-service liveness from the heartbeat keys. A service that is not running —
    #: or one that is an idle stub — reads False here, so the dashboard cannot show
    #: green for a system that is not counting.
    workers: dict[str, bool] = Field(default_factory=dict)
    gpu: dict | None = None
    #: The model that ACTUALLY loaded in the workers, not the one configured in the
    #: registry (SAC-103). Normally "sack-detector-cuval-v1", the trained counting model.
    #: Falls back to the configured name only when no worker has reported yet — a fresh
    #: stack still answers rather than crashing.
    model_version_name: str | None = None
    #: True when the workers are running a DEGRADED fallback rather than the configured
    #: counting model (SAC-103). With a single counting model it is always False; the field
    #: is kept as the place a future degraded-model path would surface to an operator — there
    #: is no model-selection control anywhere else — and it is False while no worker has reported.
    model_fallback_active: bool = False
    bring_up_model: bool = True


class ModelVersionOut(Model):
    """A row of the registry table on the Settings screen (UX §4.7)."""

    id: int
    name: str
    engine_path: str
    is_active: bool
    created_at: datetime
    precision: float | None = None
    recall: float | None = None
    dataset: str | None = None
    #: Whether this model cleared NFR-204. Computed from the metrics by the same
    #: rule the bring-up banner uses, so the table and the banner cannot disagree.
    validated: bool = False


class DetectorOut(Model):
    """One installed sack detector, offered as a choice with its evidence attached.

    SAC-61 · FS-1401. `precision`/`recall` are `None` when nobody measured them, and that
    is the whole reason this response exists rather than a list of filenames: the detector
    this repository ships as the default has never been measured, the one fine-tuned on
    this site's own camera has, and choosing between them on name alone is choosing at
    random. A `None` here must be rendered as "never measured" and never as a zero.
    """

    #: The value to send back as `CameraPatch.detect_model`. Repo-relative, the same
    #: spelling `config.yaml`'s `model.active` uses.
    path: str
    name: str
    #: Whether this is what `model.active` names — i.e. what a camera with no override
    #: is running right now.
    is_default: bool
    layout: str
    input_size: int
    classes: list[str]
    precision: float | None = None
    recall: float | None = None
    map50: float | None = None
    label_provenance: str | None = None
    #: The evaluation's own sentence about what was *not* measured, verbatim.
    caveat: str | None = None
    #: True only when precision and recall are both present and both clear NFR-204's
    #: 0.97 floor. Unmeasured is False, not unknown.
    meets_floor: bool = False
    measured: bool = False
    #: Why this file cannot be chosen, when it cannot. Present in the list rather than
    #: filtered out of it, so an operator whose sidecar has a typo can see the typo.
    problem: str | None = None


class StorageOut(Model):
    used_pct: float
    total_bytes: int
    free_bytes: int
    by_kind: dict[str, int]
    #: Which storage threshold has been crossed, if any (FS-903).
    level: Literal["OK", "WARN", "ALERT", "STOP"]


# ── Site settings, day figures and the camera probe (SAC-66, contract §3) ───


class SiteSettingsOut(Model):
    """This installation's own settings — the single `site_settings` row."""

    site_name: str
    #: FS-405's Automatic/Manual selector, site-wide. Does not rewrite `sessions.mode`,
    #: which records how a particular load DID start and stays true about that load
    #: however the setting is changed afterwards.
    auto_start_loads: bool
    #: FS-904's clip window, made settable. Defaults to 90 in the database, not the 30 the
    #: Settings mock showed: keeping video too long costs disk, which is recoverable, and
    #: sweeping it early destroys the only evidence behind a disputed count, which is not.
    clip_retention_days: int


class SiteSettingsIn(Model):
    """Any subset of the settings. Absent means "leave it alone".

    `None` is not a value any of these can take, so an omitted field and a `null` one are
    treated the same way — unlike `CameraPatch.detect_model`, where `""` is a real
    instruction. The handler checks `model_fields_set` so that a client sending only
    `site_name` cannot reset the retention window to a default it never mentioned.
    """

    site_name: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    auto_start_loads: bool | None = None
    #: Bounded rather than free: 0 would delete every clip the moment it was written, and
    #: the retention worker deletes on this number without a second opinion.
    clip_retention_days: Annotated[int, Field(ge=1, le=3650)] | None = None


class LoadStartIn(Model):
    """`POST /api/areas/{id}/loads` — start a load by hand at this loading point.

    No `area_id`: it is in the path. That is the whole difference from `SessionStartIn`,
    and both go through one function so two routes cannot open a load two ways.

    An empty body is allowed (`POST` with nothing), which is what pressing Start with no
    extra options means.
    """


class DayBarOut(Model):
    """One bar on a last-days chart: a local calendar day and its sack count.

    `day` is `YYYY-MM-DD` in the plant's timezone (`TZ`), not UTC's, for the same reason
    FS-401's vehicle labels reset on the plant's calendar day: in India a UTC day boundary
    would move the mill's rollover to 05:30 local, and the morning's loads would be filed
    under yesterday.
    """

    day: str
    #: Zero is a measured fact here, not an unknown — no loads that day means no sacks
    #: that day — so unlike an average it is reported as a number.
    sacks: int


class BusiestAreaOut(Model):
    id: int
    name: str
    #: How many loads this point had today, running ones included: a truck being loaded
    #: right now is a load at that point today.
    loads: int


class DashboardTodayOut(Model):
    """The front page's figures, recomputed on every read (contract §3).

    Never cached, and that is the requirement rather than an implementation note: a day
    total frozen at render time sitting beside a live count that has moved past it is the
    fault the prototype was built to expose. Every figure here is derived from the
    durable rows at the moment of the request, through `services.counts`.
    """

    #: Today in the plant's timezone, `YYYY-MM-DD`.
    date: str
    #: Sacks on every load STARTED today, running loads included — the sacks are on the
    #: truck already. Each load contributes its resolved count, which ranks FOUR sources and
    #: not three: a correction if one was made, otherwise the reconciled count (SAC-117 ·
    #: FS-507 — each distinct sack counted once across the cameras that saw it), otherwise
    #: the highest per-camera tally, otherwise its own net. So this total and each load's own
    #: page cannot disagree.
    #:
    #: This line listed three ranks and omitted rank 2 — the identical omission corrected on
    #: `final_count` above, and the rank that IS the figure on every matched two-camera load.
    #: A reader of this docstring alone would have concluded the day total sums the higher
    #: camera's tally, which is the rule SAC-117 superseded.
    sacks_today: int
    loads_finished: int
    #: Loads open RIGHT NOW, whatever day they started. The one figure here that is not
    #: about a day: it is read against the live cards on the same screen, and a load that
    #: began at 23:50 and is still counting is still counting.
    loads_running: int
    #: `null` when nothing has been loaded today. A busiest point of "— , 0 loads" would
    #: be a claim the mill did not make.
    busiest_area: BusiestAreaOut | None = None
    #: Seven entries, oldest first, today last.
    week: list[DayBarOut] = Field(default_factory=list)


class AreaTodayOut(Model):
    """The same arithmetic as `DashboardTodayOut`, narrowed to one loading point."""

    sacks_today: int
    loads_finished: int
    #: `null` when nothing has finished here today, and the screen says so in words. An
    #: average of zero sacks a truck is a claim, and it is not the one being made.
    avg_per_load: int | None = None
    #: Whole minutes across the loads that FINISHED here today, from the database's own
    #: `duration_s`. A load still running contributes nothing: the duration of something
    #: still happening is a stopwatch reading, not a fact.
    minutes_total: int
    #: Six entries, oldest first, today last.
    week: list[DayBarOut] = Field(default_factory=list)


class CameraProbeOut(Model):
    """SAC-68 · contract §3. What happened when the camera was probed just now.

    `detail` is one sentence in an operator's words and is shown verbatim: for an IP Webcam
    phone it names which candidate answered, or every candidate that was tried and how each
    failed. `ops/usb-to-cloud.md` records "cannot reach the camera" with no detail as the
    message that wasted hours, so the words travel from the prober to the screen without
    being summarised on the way.
    """

    ok: bool
    detail: str
    #: The URL that answered, which is also what was stored. `None` on failure — a camera
    #: must never be left pointing at a guess.
    url: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    #: Every candidate tried, with how each one failed. The whole point of the ticket: a
    #: caller that drops this turns the response back into "cannot reach the camera".
    attempts: list[dict] = Field(default_factory=list)
