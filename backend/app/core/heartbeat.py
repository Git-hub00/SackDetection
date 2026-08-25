"""Worker liveness — so a service that is not running cannot look like one that is.

Every long-running service writes a short-lived Redis key on a timer. The key
expires, so "alive" means *recently written* rather than *written once at some
point*, and a worker that dies stops looking alive within one TTL.

This exists because of a specific failure: the deployed stack ran a service that
was an idle stub, no camera was ever read, and `GET /api/health` still reported
every camera `OK` with green dots on the dashboard. Nothing anywhere said "nobody
is watching". A count of zero and a system that is not counting are indistinguishable
to an operator unless the system says which one it is.

The rule this encodes: **absence of a heartbeat is reported as unknown-or-down, never
as healthy.** If Redis itself is unreachable the answer is also "unknown", for the
same reason.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

import structlog

log = structlog.get_logger("heartbeat")

#: How often a worker should beat. Chosen well below the TTL so one missed write
#: (a slow frame, a GC pause) does not read as a death.
BEAT_INTERVAL_S = 5.0
#: How long a beat stays valid. A worker silent for longer is reported down.
BEAT_TTL_S = 20


def worker_key(service: str, instance: str | int | None = None) -> str:
    return f"alive:{service}" if instance is None else f"alive:{service}:{instance}"


def beat(client, service: str, instance: str | int | None = None) -> None:
    """Record that this worker is alive right now. Never raises.

    A heartbeat failure must not kill the worker whose liveness it reports — the
    counting is what matters, and a missing beat is already interpreted safely.
    """
    try:
        client.set(worker_key(service, instance), str(time.time()), ex=BEAT_TTL_S)
    except Exception as exc:  # noqa: BLE001 - see the docstring
        log.warning("heartbeat_failed", service=service, instance=instance, error=str(exc))


@dataclass(frozen=True)
class Liveness:
    service: str
    instance: str | None
    alive: bool
    #: Seconds since the last beat, or None when nothing has ever been recorded or
    #: Redis could not be reached. None is deliberately distinct from a large
    #: number: "we do not know" is not "we know it is old".
    age_s: float | None


def check(client, service: str, instance: str | int | None = None) -> Liveness:
    """Report a worker's liveness. Unknown is reported as not-alive."""
    name = None if instance is None else str(instance)
    try:
        raw = client.get(worker_key(service, instance))
    except Exception:  # noqa: BLE001 - unreachable Redis means unknown, not healthy
        return Liveness(service, name, alive=False, age_s=None)
    if raw is None:
        return Liveness(service, name, alive=False, age_s=None)
    try:
        age = time.time() - float(raw)
    except (TypeError, ValueError):
        return Liveness(service, name, alive=False, age_s=None)
    return Liveness(service, name, alive=age <= BEAT_TTL_S, age_s=age)


#: Where a worker records the counting model it ACTUALLY loaded (SAC-103), so
#: `/api/health` reports which counting model is running and whether it is a degraded
#: fallback — a fact the DB's *configured* model cannot give, because the loaded model is
#: decided inside the worker process at load time and never written back to the registry.
#: (With a single counting model nothing is degraded, so the flag is always False today.)
#: Written by every
#: worker that builds a detector (camera + upload), read by the health endpoint. A single
#: global key rather than a per-worker one: the answer is a fact about this deployment's
#: default counting model, and the `workers` map already reports which processes are alive.
#: Deliberately no TTL — "the model that loaded" stays the useful answer even after a worker
#: exits, and liveness is reported separately; a fresh stack that has never run a worker
#: leaves this absent, which the reader turns into "fall back to the configured name".
LOADED_MODEL_KEY = "model:loaded"


def publish_loaded_model(client, model_version_name: str, fallback_active: bool) -> None:
    """Record which counting model this worker loaded. Never raises.

    Guarded exactly like `beat`: a failed status write must never stop the counting it
    reports on, so any Redis error is logged and swallowed.
    """
    try:
        client.set(
            LOADED_MODEL_KEY,
            json.dumps(
                {
                    "model_version_name": model_version_name,
                    "fallback_active": bool(fallback_active),
                }
            ),
        )
    except Exception as exc:  # noqa: BLE001 - see the docstring
        log.warning("loaded_model_publish_failed", model=model_version_name, error=str(exc))


def loaded_model(client) -> tuple[str, bool] | None:
    """The counting model a worker last reported loading, or None if none ever has.

    None is the fresh-stack answer — no worker has published yet — and is deliberately
    distinct from a reported name: the caller falls back to the configured model for None,
    not to a fabricated default. Never raises; an unreachable or malformed value reads as
    None (unknown), never as a healthy model.
    """
    try:
        raw = client.get(LOADED_MODEL_KEY)
    except Exception:  # noqa: BLE001 - unreachable Redis means unknown, not a loaded model
        return None
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        return str(data["model_version_name"]), bool(data["fallback_active"])
    except (TypeError, ValueError, KeyError):
        return None
