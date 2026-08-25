"""The worker-status helpers — liveness and the SAC-103 loaded-model channel.

`publish_loaded_model`/`loaded_model` are the worker→API channel `/api/health` reads to
report which counting model actually loaded and whether it is a degraded fallback. These
pin the contract that both ends agree on, and the guarantee that a broken Redis reports
*unknown*, never a healthy model.
"""

from __future__ import annotations

from typing import Any

from app.core.heartbeat import LOADED_MODEL_KEY, loaded_model, publish_loaded_model


class DictRedis:
    """A minimal stand-in: only get/set are exercised by the helpers."""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    def set(self, key: str, value: Any, **_: Any) -> None:
        self.store[key] = value

    def get(self, key: str) -> Any:
        return self.store.get(key)


class BrokenRedis:
    def set(self, *_: Any, **__: Any) -> None:
        raise RuntimeError("redis down")

    def get(self, *_: Any, **__: Any) -> Any:
        raise RuntimeError("redis down")


def test_roundtrip_reports_the_name_and_the_fallback_flag() -> None:
    # Two distinct real model names, both flag values, so the round-trip proves the NAME
    # and the flag travel independently — not that one fixed pair happens to survive.
    client = DictRedis()
    publish_loaded_model(client, "sack-detector-cuval-v1", False)
    assert loaded_model(client) == ("sack-detector-cuval-v1", False)
    publish_loaded_model(client, "sack-detector-north-out-v1", True)
    assert loaded_model(client) == ("sack-detector-north-out-v1", True)


def test_the_key_is_the_shared_one_both_ends_use() -> None:
    client = DictRedis()
    publish_loaded_model(client, "sack-detector-cuval-v1", False)
    assert LOADED_MODEL_KEY in client.store


def test_nothing_published_reads_as_none() -> None:
    assert loaded_model(DictRedis()) is None


def test_a_publish_failure_never_raises() -> None:
    # The whole point: a status write must not stop the count it reports on.
    publish_loaded_model(BrokenRedis(), "sack-detector-cuval-v1", False)


def test_an_unreachable_redis_reads_as_unknown_not_healthy() -> None:
    assert loaded_model(BrokenRedis()) is None


def test_a_malformed_value_reads_as_unknown() -> None:
    client = DictRedis()
    client.store[LOADED_MODEL_KEY] = b"not json"
    assert loaded_model(client) is None
    client.store[LOADED_MODEL_KEY] = b'{"model_version_name": "x"}'  # missing the flag
    assert loaded_model(client) is None


def test_bytes_from_a_real_client_decode() -> None:
    # make_redis uses decode_responses=False, so get() returns bytes; json.loads handles it.
    client = DictRedis()
    publish_loaded_model(client, "sack-detector-cuval-v1", False)
    client.store[LOADED_MODEL_KEY] = client.store[LOADED_MODEL_KEY].encode()
    assert loaded_model(client) == ("sack-detector-cuval-v1", False)
