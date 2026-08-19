#!/usr/bin/env python3
"""Run one video through the real product, end to end, and print what it counted.

    python3 tools/analyse_clip.py --video clip.mp4 \
        --bed 0.30,0.42 0.95,0.36 0.98,0.86 0.28,0.92

Not a test double and not a script that calls the pipeline directly: it drives the
same HTTP API and the same worker an operator's browser would. Camera created
through `POST /api/cameras`, calibration through `PUT /api/cameras/{id}/calibration`,
file through `POST /api/uploads`, analysis through `UploadRunner.run`, results read
back through `GET /api/uploads/{id}/result`.

That matters because the interesting failures live in the wiring, not in the
pipeline. A units mismatch between the editor's 0–1 coordinates and the pipeline's
pixels, a calibration that never reaches the worker, a session opened against the
wrong model — each of those leaves every unit test green and every count zero.
Driving the seams is the only thing that catches them.

Prints the counts, the events with their video timestamps, the alerts, and the
notes. A zero is reported as a zero: the point of the exercise is to find out what
the system actually says about a piece of footage, so nothing here rounds a bad
answer into a good-looking one.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))


def point(text: str) -> tuple[float, float]:
    x, _, y = text.partition(",")
    return (float(x), float(y))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument(
        "--bed",
        nargs="*",
        type=point,
        default=[],
        metavar="X,Y",
        help="fixed bed outline, normalised 0-1, three or more points",
    )
    parser.add_argument(
        "--zone",
        nargs="*",
        type=point,
        default=[],
        metavar="X,Y",
        help="loading zone outline, normalised 0-1; defaults to the whole frame",
    )
    parser.add_argument("--band", default="0.35,0.95", help="bed band as y1,y2")
    parser.add_argument(
        "--model",
        default=None,
        help="detector to run for this clip, e.g. models/sack-detector-north-out-v1.onnx. "
        "Omitted uses the installation default (SAC-61). Set on the camera, so this "
        "exercises the same path an operator's dropdown does rather than a second one.",
    )
    parser.add_argument("--media-root", type=Path, default=None)
    parser.add_argument("--json", type=Path, default=None, help="also write the result here")
    args = parser.parse_args()

    if not args.video.is_file():
        raise SystemExit(f"{args.video} does not exist")

    media_root = args.media_root or (REPO / "work" / "analyse-media")
    media_root.mkdir(parents=True, exist_ok=True)
    os.environ["MEDIA_ROOT"] = str(media_root)

    from fastapi.testclient import TestClient

    from app.api.main import app
    from app.core.db import make_engine, make_session_factory
    from app.core.settings import load_settings
    from app.services.upload_worker_main import build_pipeline_factory
    from app.services.uploads import UploadRunner

    settings = load_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    client = TestClient(app)

    # Reused by name when it already exists. Re-running this against the same clip
    # is the normal case — a different calibration, a retrained model — and a 409
    # on the first line would make the tool single-use.
    label = f"clip-{args.video.stem[:20]}"
    area = client.post("/api/areas", json={"name": label})
    if area.status_code == 409:
        area_id = next(a["id"] for a in client.get("/api/areas").json() if a["name"] == label)
    else:
        area.raise_for_status()
        area_id = area.json()["id"]

    existing = [c for c in client.get("/api/cameras").json() if c["name"] == label]
    if existing:
        camera_id = existing[0]["id"]
    else:
        camera = client.post(
            "/api/cameras",
            json={
                "area_id": area_id,
                "name": label,
                "stream_url": f"file://{args.video}",
                "is_primary": True,
            },
        )
        camera.raise_for_status()
        camera_id = camera.json()["id"]

    if args.model is not None:
        chosen = client.put(f"/api/cameras/{camera_id}", json={"detect_model": args.model})
        if chosen.status_code >= 400:
            raise SystemExit(f"detector refused: {chosen.status_code} {chosen.text}")
        print(f"detector: {chosen.json()['detect_model'] or 'installation default'}")

    y1, y2 = (float(v) for v in args.band.split(","))
    zone = args.zone or [(0.02, 0.02), (0.98, 0.02), (0.98, 0.98), (0.02, 0.98)]
    calibration = client.put(
        f"/api/cameras/{camera_id}/calibration",
        json={
            "loading_zone": [list(p) for p in zone],
            "bed_band": {"y1": y1, "y2": y2},
            "fixed_bed_zone": [list(p) for p in args.bed] if args.bed else None,
        },
    )
    if calibration.status_code >= 400:
        raise SystemExit(f"calibration refused: {calibration.status_code} {calibration.text}")
    print(f"camera {camera_id} calibrated · fixed bed: {bool(args.bed)}")

    with args.video.open("rb") as handle:
        created = client.post(
            "/api/uploads",
            files={"file": (args.video.name, handle, "video/mp4")},
            data={"camera_id": str(camera_id)},
        )
    if created.status_code >= 400:
        raise SystemExit(f"upload refused: {created.status_code} {created.text}")
    upload = created.json()
    print(f"upload {upload['id']} queued · {upload['total_frames']} frames")

    runner = UploadRunner(
        factory,
        pipeline_factory=build_pipeline_factory(settings, factory),
        media_root=media_root,
        progress_every=200,
    )
    session_id = runner.run(upload["id"])
    if session_id is None:
        row = client.get(f"/api/uploads/{upload['id']}").json()
        raise SystemExit(f"analysis failed: {row.get('error')}")

    # Two calls because they answer two questions. `/result` is the Uploads
    # screen's summary; the session detail is the FS-805 view with the per-event
    # breakdown, and it is the one that shows WHY a number is what it is.
    summary: dict[str, Any] = client.get(f"/api/uploads/{upload['id']}/result").json()
    result: dict[str, Any] = client.get(f"/api/sessions/{session_id}").json()
    result["upload_result"] = summary
    session = result
    print("\n─── counts ───")
    for key in ("loaded_count", "removed_count", "net_count", "corrected_net", "status"):
        print(f"  {key:<16} {session.get(key)}")
    print(f"  events           {len(result.get('events', []))}")
    print(f"  alerts           {len(result.get('alerts', []))}")

    for event in result.get("events", [])[:40]:
        print(f"    {event.get('ts')}  {event.get('type'):<8} track {event.get('track_id')}")
    for alert in result.get("alerts", [])[:20]:
        print(f"    ALERT {alert.get('code')} {alert.get('message')}")
    for note in session.get("notes") or []:
        print(f"    NOTE  {note.get('kind')}: {note.get('message')}")

    if args.json:
        args.json.write_text(json.dumps(result, indent=2, default=str))
        print(f"\nresult -> {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
