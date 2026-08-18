"""Object storage for session archives — SAC-59 · FS-1301.

The mill asked for session video to live in MinIO rather than only on the box's own
disk, and for an operator to be able to download a session as a zip.

## Why a separate store at all

The media volume is a single machine's filesystem. Every fault this project has hit on
real hardware has been of the form *the system produced nothing and looked healthy*, and
a full or lost media volume is that fault applied to evidence: the counts survive in
PostgreSQL, the video they were derived from does not. An object store is a different
failure domain, versioned and replicable, which is the whole reason to have one.

## Two rules this module exists to enforce

**A write that did not happen is never reported as one.** Every method either succeeds
or raises `ObjectStoreError`. There is deliberately no "best effort" mode and no
no-op fallback implementation: a `NullObjectStore` that silently accepted `put` would
give an operator a dashboard saying *archived* about bytes that went nowhere, which is
strictly worse than a dashboard saying *not configured*.

**Counting never waits on it.** Nothing on the counting path calls into here. Archiving
happens after a session is finalised, from the API or a worker, so a MinIO outage
delays an archive and cannot drop a count. That ordering is the reason `archive` is a
separate step rather than part of `finalize`.

## Credentials

From the environment, never from `config.yaml`. The config file is committed and
bind-mounted read-only; a secret in it is a secret in git history. `enabled` is a
config decision, the keys are an environment one, and the loader refuses a store that
is switched on with no credentials rather than starting and failing on first use.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import structlog

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.core.settings import Settings

log = structlog.get_logger("object_store")


class ObjectStoreError(RuntimeError):
    """Any failure to read, write or reach the object store.

    One exception type rather than several, because every caller does the same thing
    with it: record that the archive did not happen and say so on the row. Callers that
    need the detail read `__cause__`.
    """


@dataclass(frozen=True)
class StoredObject:
    """What came back from a successful write. `size` is the store's own figure.

    Reading the size back from the store rather than trusting the length of what was
    sent is the point: a truncated upload that returned success is exactly the case a
    locally-computed size cannot detect, and it is the case that leaves an operator
    with a zip that will not open.
    """

    bucket: str
    key: str
    size: int
    etag: str

    @property
    def uri(self) -> str:
        """`s3://bucket/key` — what goes in `media_assets.path`.

        A scheme rather than a bare key, so a reader of that column can tell a stored
        object from a filesystem path without consulting a second column.
        """
        return f"s3://{self.bucket}/{self.key}"


class ObjectStore(Protocol):
    """The narrow surface the archive service needs. Four methods, no more."""

    bucket: str

    def put(self, key: str, data: bytes, *, content_type: str) -> StoredObject: ...

    def get(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def remove(self, key: str) -> None: ...


class MinioObjectStore:
    """MinIO / S3-compatible implementation.

    The bucket is created on first use if it is absent. That is a deliberate
    convenience for a single-mill deployment where nobody is going to run a
    provisioning step, and it is safe because the name comes from config rather than
    from a request.
    """

    def __init__(
        self,
        *,
        endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        secure: bool = False,
        region: str | None = None,
    ) -> None:
        try:
            from minio import Minio
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise ObjectStoreError("the minio client is not installed") from exc
        self.bucket = bucket
        self._client = Minio(
            endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=secure,
            region=region,
        )
        self._ensured = False

    # ── Surface ────────────────────────────────────────────────────────────

    def put(self, key: str, data: bytes, *, content_type: str) -> StoredObject:
        self._ensure_bucket()
        try:
            self._client.put_object(
                self.bucket,
                key,
                io.BytesIO(data),
                length=len(data),
                content_type=content_type,
            )
            # Read the size back from the store. A `put` that returned success having
            # written fewer bytes is the failure mode that produces an unopenable zip,
            # and `len(data)` cannot see it.
            stat = self._client.stat_object(self.bucket, key)
        except ObjectStoreError:
            raise
        except Exception as exc:
            raise ObjectStoreError(f"could not store {key!r}: {exc}") from exc

        size = int(stat.size or 0)
        if size != len(data):
            raise ObjectStoreError(
                f"{key!r} stored {size} bytes of {len(data)} — the object is truncated"
            )
        log.info("object_stored", bucket=self.bucket, key=key, size=size)
        return StoredObject(bucket=self.bucket, key=key, size=size, etag=str(stat.etag or ""))

    def get(self, key: str) -> bytes:
        self._ensure_bucket()
        response = None
        try:
            response = self._client.get_object(self.bucket, key)
            return bytes(response.read())
        except Exception as exc:
            raise ObjectStoreError(f"could not read {key!r}: {exc}") from exc
        finally:
            if response is not None:
                response.close()
                response.release_conn()

    def exists(self, key: str) -> bool:
        self._ensure_bucket()
        try:
            self._client.stat_object(self.bucket, key)
        except Exception as exc:
            # `stat_object` raises for a missing key and for an unreachable server, and
            # the two must not be conflated: "no archive yet" invites the operator to
            # make one, "MinIO is down" does not. Only a genuine NoSuchKey is False.
            if getattr(exc, "code", None) in {"NoSuchKey", "NoSuchObject", "NotFound"}:
                return False
            raise ObjectStoreError(f"could not stat {key!r}: {exc}") from exc
        return True

    def remove(self, key: str) -> None:
        self._ensure_bucket()
        try:
            self._client.remove_object(self.bucket, key)
        except Exception as exc:
            raise ObjectStoreError(f"could not remove {key!r}: {exc}") from exc

    # ── Internals ──────────────────────────────────────────────────────────

    def _ensure_bucket(self) -> None:
        if self._ensured:
            return
        try:
            if not self._client.bucket_exists(self.bucket):
                self._client.make_bucket(self.bucket)
                log.info("bucket_created", bucket=self.bucket)
        except Exception as exc:
            raise ObjectStoreError(f"object store unreachable: {exc}") from exc
        self._ensured = True


def build_object_store(settings: Settings) -> ObjectStore | None:
    """The configured store, or None when object storage is switched off.

    `None` means *not configured*, and every caller renders that as its own answer
    rather than as a failure — an installation that has not been given a MinIO is not
    broken, it just cannot offer archives. What is never returned is an object that
    accepts writes and drops them.
    """
    cfg = settings.object_store
    if not cfg.enabled:
        return None
    if not settings.minio_access_key or not settings.minio_secret_key:
        # Refused at construction, not on first upload. A store switched on without
        # credentials would otherwise pass startup and fail hours later, at the moment
        # an operator asked for the one thing it exists to do.
        raise ObjectStoreError(
            "object_store.enabled is true but MINIO_ACCESS_KEY / MINIO_SECRET_KEY are "
            "not set in the environment"
        )
    return MinioObjectStore(
        endpoint=cfg.endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        bucket=cfg.bucket,
        secure=cfg.secure,
        region=cfg.region or None,
    )
