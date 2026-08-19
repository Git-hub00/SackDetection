"""SAC-61 · FS-1401, FS-1402, FS-1404 — the per-camera detector, API to worker.

`test_detector_choice.py` covers the catalogue: what is offered and what is refused. This
covers the wiring, and the wiring has three places to go wrong, each with its own class
below:

1. **The API stores something a worker cannot load.** A `detect_model` accepted here and
   refused at worker start is a camera that goes OFFLINE hours later, behind a red dot
   whose only text is OFFLINE. So the value is validated at set time.
2. **The stored value never reaches the detector.** A column written, read by nothing, and
   a screen reporting the site-tuned model while the general one counts. The worst of the
   three, because every surface says the right thing.
3. **The live path uses it and the upload path does not.** FS-804 promises an uploaded file
   is analysed by the identical pipeline; an upload run with a different detector from the
   camera it came from is guaranteed to disagree with the live count about the same
   footage, which is the one thing the upload feature exists to settle.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.models import Camera, LoadingArea

pytestmark = pytest.mark.postgres


CUVAL = "models/sack-detector-cuval-v1.onnx"
NORTH_OUT = "models/sack-detector-north-out-v1.onnx"


@pytest.fixture()
def camera_id(api_engine: sa.engine.Engine) -> int:
    from app.core.db import make_session_factory

    with make_session_factory(api_engine)() as db:
        area = db.execute(sa.select(LoadingArea)).scalars().first()
        if area is None:
            area = LoadingArea(name="bay-detector")
            db.add(area)
            db.flush()
        row = Camera(
            name="detector-under-test",
            area_id=area.id,
            stream_url="rtsp://cam/detector",
            is_primary=False,
            status="OK",
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _stored(api_engine: sa.engine.Engine, camera_id: int) -> str | None:
    with api_engine.begin() as conn:
        return conn.execute(
            sa.text("select detect_model from cameras where id = :i"), {"i": camera_id}
        ).scalar_one()


# ── 1. The API refuses what a worker could not load ────────────────────────


class TestSettingACamerasDetector:
    def test_an_installed_detector_is_accepted_and_stored(
        self, client: TestClient, api_engine: sa.engine.Engine, camera_id: int
    ) -> None:
        response = client.put(f"/api/cameras/{camera_id}", json={"detect_model": NORTH_OUT})
        assert response.status_code == 200
        assert response.json()["detect_model"] == NORTH_OUT
        # Read from the table, not from the response. A response echoing its own input
        # would pass this test with nothing persisted, and the worker reads the table.
        assert _stored(api_engine, camera_id) == NORTH_OUT

    def test_a_typo_is_refused_with_422_and_nothing_is_stored(
        self, client: TestClient, api_engine: sa.engine.Engine, camera_id: int
    ) -> None:
        """The whole reason validation happens at set time.

        Accepted here, this would be a camera that starts, fails to open its weights, and
        dies — hours later, behind a dot that says only OFFLINE. Refused here, it is a
        message the operator reads while they are still looking at the field.
        """
        response = client.put(
            f"/api/cameras/{camera_id}", json={"detect_model": "models/sack-detector-typo.onnx"}
        )
        assert response.status_code == 422
        assert "not an installed counting detector" in json.dumps(response.json())
        assert _stored(api_engine, camera_id) is None

    def test_the_refusal_names_the_detectors_that_do_exist(
        self, client: TestClient, camera_id: int
    ) -> None:
        response = client.put(f"/api/cameras/{camera_id}", json={"detect_model": "nope"})
        assert CUVAL in json.dumps(response.json())

    def test_the_context_model_is_refused_through_the_api(
        self, client: TestClient, api_engine: sa.engine.Engine, camera_id: int
    ) -> None:
        """The guard has to be server-side, not a filtered dropdown.

        COCO class 0 is `person`. This request names a real file that really loads, and
        accepting it would leave the camera counting workers as sacks with "sack" drawn on
        every box. A UI-only filter is not a guard; it is a preference.
        """
        response = client.put(
            f"/api/cameras/{camera_id}", json={"detect_model": "models/coco-context-yolov8m.onnx"}
        )
        assert response.status_code == 422
        assert _stored(api_engine, camera_id) is None

    def test_an_absolute_path_outside_models_is_refused(
        self, client: TestClient, camera_id: int
    ) -> None:
        """A field arriving over HTTP must not be able to name any readable file.

        `model.active` in config.yaml can, and that is fine — it is an operator editing a
        file on the box. This is a request body.
        """
        response = client.put(f"/api/cameras/{camera_id}", json={"detect_model": "/etc/passwd"})
        assert response.status_code == 422

    def test_the_empty_string_clears_it_back_to_the_default(
        self, client: TestClient, api_engine: sa.engine.Engine, camera_id: int
    ) -> None:
        """NULL, not the default's path written in.

        A copied-in path would freeze this camera against a `model.active` that has since
        changed — the camera would go on running last month's decision while the config
        file says otherwise and no screen shows the disagreement.
        """
        client.put(f"/api/cameras/{camera_id}", json={"detect_model": NORTH_OUT})
        response = client.put(f"/api/cameras/{camera_id}", json={"detect_model": ""})
        assert response.status_code == 200
        assert response.json()["detect_model"] is None
        assert _stored(api_engine, camera_id) is None

    def test_whitespace_only_clears_it_rather_than_storing_a_blank_path(
        self, client: TestClient, api_engine: sa.engine.Engine, camera_id: int
    ) -> None:
        client.put(f"/api/cameras/{camera_id}", json={"detect_model": NORTH_OUT})
        blank = client.put(f"/api/cameras/{camera_id}", json={"detect_model": "   "})
        assert blank.status_code == 200
        assert _stored(api_engine, camera_id) is None

    def test_omitting_the_field_leaves_an_existing_choice_alone(
        self, client: TestClient, api_engine: sa.engine.Engine, camera_id: int
    ) -> None:
        """`None` means "not part of this request", like every other field on this PUT.
        Renaming a camera must not silently reset which model it counts with."""
        client.put(f"/api/cameras/{camera_id}", json={"detect_model": NORTH_OUT})
        assert client.put(f"/api/cameras/{camera_id}", json={"name": "renamed"}).status_code == 200
        assert _stored(api_engine, camera_id) == NORTH_OUT

    def test_a_new_camera_has_no_override(self, client: TestClient, camera_id: int) -> None:
        body = client.get("/api/cameras").json()
        row = next(c for c in body if c["id"] == camera_id)
        assert row["detect_model"] is None


# ── The listing the UI offers a choice from ────────────────────────────────


class TestTheDetectorListing:
    def test_it_lists_the_shipped_sack_detectors_and_no_coco_model(
        self, client: TestClient
    ) -> None:
        body = client.get("/api/detectors").json()
        paths = [d["path"] for d in body]
        assert CUVAL in paths
        assert NORTH_OUT in paths
        assert not any("coco" in p for p in paths)

    def test_the_measured_figures_reach_the_response(self, client: TestClient) -> None:
        """The reason this endpoint exists rather than a list of filenames."""
        body = {d["path"]: d for d in client.get("/api/detectors").json()}
        assert body[NORTH_OUT]["precision"] == pytest.approx(0.6851)
        assert body[NORTH_OUT]["recall"] == pytest.approx(0.676)
        assert body[NORTH_OUT]["measured"] is True
        assert body[NORTH_OUT]["label_provenance"] == "assisted"

    def test_an_unmeasured_detector_reports_null_and_not_zero(self, client: TestClient) -> None:
        """Over the wire, where a Pydantic default of `0.0` would be easiest to introduce
        and hardest to notice: a dashboard rendering 0% would be asserting the model was
        measured and failed, which is a stronger and different claim from "nobody
        measured it"."""
        body = {d["path"]: d for d in client.get("/api/detectors").json()}
        assert body[CUVAL]["precision"] is None
        assert body[CUVAL]["recall"] is None
        assert body[CUVAL]["measured"] is False

    def test_neither_shipped_detector_claims_to_clear_the_floor(self, client: TestClient) -> None:
        assert not any(d["meets_floor"] for d in client.get("/api/detectors").json())

    def test_exactly_one_entry_is_flagged_as_the_default(self, client: TestClient) -> None:
        body = client.get("/api/detectors").json()
        assert sum(1 for d in body if d["is_default"]) == 1
        assert next(d for d in body if d["is_default"])["path"] == CUVAL

    def test_every_listed_path_is_settable(self, client: TestClient, camera_id: int) -> None:
        """The list and the validator have to agree, or the UI offers a choice the API
        then rejects — and the operator has no way to tell which of the two is wrong."""
        for detector in client.get("/api/detectors").json():
            if detector["problem"]:
                continue
            response = client.put(
                f"/api/cameras/{camera_id}", json={"detect_model": detector["path"]}
            )
            assert response.status_code == 200, detector["path"]


# ── 2 & 3. The stored value reaches both workers ───────────────────────────


def _settings(tmp_path: Path, default: Path, *, context: str = "") -> Any:
    return SimpleNamespace(
        model=SimpleNamespace(active=str(default), context=context, context_confidence=0.45)
    )


def _weights(tmp_path: Path, name: str) -> Path:
    weights = tmp_path / f"{name}.onnx"
    weights.write_bytes(b"x")
    weights.with_suffix(".meta.json").write_text(
        json.dumps({"layout": "yolov5", "classes": {"0": "sack"}}), encoding="utf-8"
    )
    return weights


class TestTheChoiceReachesTheDetector:
    """`build_counting_detector` is the one place both workers construct a detector.

    Asserted through `model_version_name`, which is the string stamped on every
    observation and carried onto the session row — so this is not "did the argument
    arrive", it is "does the record name the model that produced the number".
    """

    def test_the_override_is_what_gets_loaded(self, tmp_path: Path) -> None:
        from app.vision.model_meta import build_counting_detector

        default, mine = _weights(tmp_path, "general"), _weights(tmp_path, "site-tuned")
        built = build_counting_detector(_settings(tmp_path, default), model=str(mine))
        assert built.model_version_name == "site-tuned"

    def test_no_override_loads_the_configured_default(self, tmp_path: Path) -> None:
        from app.vision.model_meta import build_counting_detector

        default = _weights(tmp_path, "general")
        built = build_counting_detector(_settings(tmp_path, default), model=None)
        assert built.model_version_name == "general"

    def test_an_empty_override_is_the_default_not_a_path_of_nothing(self, tmp_path: Path) -> None:
        """A column edited to blank through some other route must resolve to the default
        rather than to `Path("")`, which is a worker that will not start."""
        from app.vision.model_meta import build_counting_detector

        default = _weights(tmp_path, "general")
        for blank in ("", "   "):
            built = build_counting_detector(_settings(tmp_path, default), model=blank)
            assert built.model_version_name == "general"

    def test_the_live_worker_passes_its_cameras_choice(self, tmp_path: Path) -> None:
        """Through `camera_worker._detector`, the function the pipeline actually calls."""
        from app.vision import camera_worker

        default, mine = _weights(tmp_path, "general"), _weights(tmp_path, "site-tuned")
        built = camera_worker._detector(_settings(tmp_path, default), None, model=str(mine))
        assert built.model_version_name == "site-tuned"

    def test_the_upload_worker_passes_the_same_choice(self, tmp_path: Path) -> None:
        """FS-804. An upload analysed with a different detector from the camera it came
        from is guaranteed to disagree with the live count about the same footage — which
        is precisely the question an upload is used to settle."""
        from app.services import upload_worker_main
        from app.vision import camera_worker

        default, mine = _weights(tmp_path, "general"), _weights(tmp_path, "site-tuned")
        settings = _settings(tmp_path, default)
        live = camera_worker._detector(settings, None, model=str(mine))
        upload = upload_worker_main._detector(settings, None, model=str(mine))
        assert live.model_version_name == upload.model_version_name == "site-tuned"


class TestTheUploadWorkerReadsTheCamerasChoice:
    def test_an_upload_naming_a_camera_uses_that_cameras_detector(
        self, client: TestClient, api_engine: sa.engine.Engine, camera_id: int
    ) -> None:
        from app.core.db import make_session_factory
        from app.services.upload_worker_main import _upload_model

        client.put(f"/api/cameras/{camera_id}", json={"detect_model": NORTH_OUT})
        assert _upload_model(make_session_factory(api_engine), camera_id) == NORTH_OUT

    def test_an_upload_naming_no_camera_uses_the_default(
        self, api_engine: sa.engine.Engine
    ) -> None:
        from app.core.db import make_session_factory
        from app.services.upload_worker_main import _upload_model

        assert _upload_model(make_session_factory(api_engine), None) is None

    def test_a_camera_deleted_between_upload_and_analysis_falls_back(
        self, api_engine: sa.engine.Engine
    ) -> None:
        """The footage is still worth counting. Raising here would turn a deleted camera
        into an upload that can never be analysed, and the same argument already governs
        the calibration lookup beside it."""
        from app.core.db import make_session_factory
        from app.services.upload_worker_main import _upload_model

        assert _upload_model(make_session_factory(api_engine), 10_000) is None
