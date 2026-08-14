"""Redis handles: frame bus, observation streams, upload queue, WS fan-out (TDD §1).

Channel/key naming is centralized here so producers and consumers cannot
drift apart.
"""

from __future__ import annotations

import redis


def make_redis(redis_url: str) -> redis.Redis:
    return redis.Redis.from_url(redis_url, decode_responses=False)


def frames_key(camera_id: int) -> str:
    return f"frames:{camera_id}"


def observations_channel(area_id: int) -> str:
    return f"obs:{area_id}"


def ws_events_channel() -> str:
    return "ws:events"


def upload_queue_key() -> str:
    return "q:uploads"


def live_lag_key(camera_id: int) -> str:
    return f"lag:{camera_id}"


def model_reload_channel() -> str:
    return "model:reload"
