#!/usr/bin/env python3
"""Register a trained model in `model_versions` (TDD §14 step 5).

    python3 training/register.py --name sack-2026-08-bringup \
        --engine /data/models/sack.onnx --activate

Why this is a script and not a `psql` one-liner: the metrics blob is what decides
whether the dashboard's "counts not production-valid" banner comes down. Typing that
INSERT by hand means a `verdict: "PASS"` can be written for a model that never
earned one — the one lie this system genuinely cannot detect, because every
downstream check trusts the recorded verdict by design.

So this script:

* copies the verdict from `evaluate.py`'s own report and **refuses to accept one on
  the command line**;
* refuses to register at all if the report is missing or does not name a verdict;
* prints, in plain words, whether the banner will stay up — so the operator finds
  out now rather than by looking at the dashboard and guessing.

It does not decide anything about accuracy. `evaluate.py` does that, and it returns
`BRING_UP` for synthetic data however good the numbers are.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--name", required=True, help="version name, e.g. sack-2026-08-mill-a"
    )
    parser.add_argument(
        "--engine", required=True, type=Path, help="deployed .onnx/.engine path"
    )
    parser.add_argument(
        "--report", type=Path, default=Path("training/artifacts/eval.json")
    )
    parser.add_argument(
        "--card", type=Path, default=None, help="optional model_card.json"
    )
    parser.add_argument(
        "--parity",
        type=Path,
        default=None,
        help="export parity report (default: export.json beside --report)",
    )
    parser.add_argument(
        "--activate", action="store_true", help="make this the active model"
    )
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    args = parser.parse_args()

    if not args.database_url:
        print(
            "DATABASE_URL is not set and --database-url was not given", file=sys.stderr
        )
        return 2
    if not args.report.is_file():
        print(
            f"no evaluation report at {args.report}. Run training/evaluate.py first — a model "
            "registered without one would be indistinguishable from a validated one.",
            file=sys.stderr,
        )
        return 2

    if not args.engine.is_file():
        print(
            f"no engine file at {args.engine}. Refusing to register: the row would name "
            "a model nobody can load, every camera would fail to start, and the registry "
            "would still show it as the active version.",
            file=sys.stderr,
        )
        return 2

    metrics = json.loads(args.report.read_text(encoding="utf-8"))
    verdict = metrics.get("verdict")
    if verdict not in ("PASS", "FAIL", "BRING_UP"):
        print(
            f"the report at {args.report} records verdict {verdict!r}, which is not one "
            "evaluate.py produces. Refusing to register: the API reads this field to "
            "decide whether the bring-up banner comes down.",
            file=sys.stderr,
        )
        return 2

    # The report must be about THIS engine. `ops/install.md` writes `evaluation.json`
    # in one step and this reads `eval.json` in another, so a stale report from the
    # previous model registered cleanly against a new engine — the numbers on the
    # Settings page, and the bring-up decision, described a model that was no longer
    # deployed. Nobody has to lie for that to happen; the filenames did it.
    weights = str(metrics.get("weights") or "")
    if weights and Path(weights).stem != args.engine.stem:
        print(
            f"the report at {args.report} evaluated {weights!r}, which is not "
            f"{args.engine}. Refusing to register a model against another model's "
            "numbers — that is how a validated verdict ends up attached to an "
            "unvalidated engine.",
            file=sys.stderr,
        )
        return 2

    # And the export must have passed parity. An ONNX file that decodes differently
    # from the weights that were measured makes the whole evaluation irrelevant: the
    # numbers describe one model and the mill runs another.
    parity = args.parity if args.parity else args.report.with_name("export.json")
    if parity.is_file():
        report = json.loads(parity.read_text(encoding="utf-8"))
        if not report.get("parity_ok"):
            print(
                f"{parity} records parity_ok={report.get('parity_ok')!r}. Refusing to "
                "register: the deployed engine does not reproduce the weights these "
                f"metrics were measured on (agreement {report.get('agreement')}, "
                f"as served {report.get('served_agreement')}).",
                file=sys.stderr,
            )
            return 2
        metrics["export_parity"] = {
            "agreement": report.get("agreement"),
            "served_agreement": report.get("served_agreement"),
        }
    elif verdict == "PASS":
        # A BRING_UP model may legitimately predate the parity check; a PASS may not,
        # because PASS is the verdict that clears the banner.
        print(
            f"no export parity report at {parity}, and this report claims PASS. "
            "Refusing to clear the bring-up banner for an engine whose fidelity to the "
            "measured weights has never been checked.",
            file=sys.stderr,
        )
        return 2
    if args.card and args.card.is_file():
        # Provenance travels with the metrics: which weights it started from, and the
        # licence note. A customer build must not be able to lose that.
        metrics["model_card"] = json.loads(args.card.read_text(encoding="utf-8"))

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from sqlalchemy import create_engine, text

    engine = create_engine(args.database_url)
    with engine.begin() as connection:
        row = connection.execute(
            text(
                """
                INSERT INTO model_versions (name, engine_path, metrics, is_active)
                VALUES (:name, :engine_path, CAST(:metrics AS jsonb), :is_active)
                RETURNING id
                """
            ),
            {
                "name": args.name,
                "engine_path": str(args.engine),
                "metrics": json.dumps(metrics),
                "is_active": bool(args.activate),
            },
        ).one()
        if args.activate:
            # Exactly one active model: two would make "which model produced this
            # count" unanswerable for every session recorded while both were set.
            connection.execute(
                text("UPDATE model_versions SET is_active = false WHERE id <> :id"),
                {"id": row.id},
            )

    from app.api.deps import is_bring_up

    class _Row:
        pass

    probe = _Row()
    probe.metrics = metrics  # type: ignore[attr-defined]
    bring_up = is_bring_up(probe)  # type: ignore[arg-type]

    print(
        f"registered model_versions id={row.id} name={args.name} active={bool(args.activate)}"
    )
    print(f"verdict from {args.report}: {verdict}")
    precision, recall = metrics.get("precision"), metrics.get("recall")
    if precision is not None and recall is not None:
        print(f"precision {precision:.4f}  recall {recall:.4f}")
    if bring_up:
        print(
            "\nThe dashboard will KEEP showing 'Bring-up model — counts not "
            "production-valid'.\nThat is correct unless this verdict is PASS on a "
            "dataset from this mill's own cameras."
        )
    else:
        print(
            "\nThe bring-up banner will be CLEARED. Counts will be presented as valid."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
