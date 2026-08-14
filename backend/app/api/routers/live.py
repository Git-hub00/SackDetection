"""Live view — WebSocket push and the MJPEG relay (TDD §6, FS-703/FS-707).

Both endpoints read from the Redis frame bus that camera workers publish to. The
API holds no frames of its own, so a browser refresh cannot desynchronise it from
what the worker actually saw.

Two rules shape the code:

* **A slow client is dropped, never buffered.** MJPEG at 10 fps to a browser that
  has stopped reading will fill any queue you give it; the relay sends the newest
  frame and skips the rest, because a live view that is thirty seconds behind is
  worse than one that stutters.
* **The socket says when it cannot be trusted.** On connect the client is told to
  resync (FS-707), and every message carries the server's view of the model's
  validation state so the bring-up banner cannot be lost in a reconnect.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.api.deps import _session_factory, active_model, get_settings, is_bring_up
from app.models import Camera

log = structlog.get_logger("api.live")

router = APIRouter(tags=["live"])

FRAME_CHANNEL = "frames:{camera_id}"
EVENT_CHANNELS = ("ws:events", "ws:sessions", "ws:alerts", "ws:cameras", "ws:uploads")
BOUNDARY = "sackcountframe"
#: How long the relay waits for a new frame before sending a keep-alive part.
FRAME_TIMEOUT_S = 5.0


def _redis():  # noqa: ANN202 - the redis client type is not worth importing here
    import redis.asyncio as aioredis

    return aioredis.Redis.from_url(get_settings().redis_url)


@router.get("/stream/{camera_id}.mjpeg")
async def mjpeg_stream(camera_id: int) -> StreamingResponse:
    """multipart/x-mixed-replace at ``stream_out.mjpeg_fps`` (FS-703)."""
    factory = _session_factory()
    with factory() as db:
        if db.get(Camera, camera_id) is None:
            raise HTTPException(status_code=404, detail="camera not found")
    settings = get_settings()
    interval = 1.0 / max(1, settings.stream_out.mjpeg_fps)

    async def frames():
        client = _redis()
        pubsub = client.pubsub()
        await pubsub.subscribe(FRAME_CHANNEL.format(camera_id=camera_id))
        try:
            while True:
                newest: bytes | None = None
                deadline = asyncio.get_running_loop().time() + interval
                # Drain to the NEWEST frame each tick. Queuing them would make the
                # live view drift further behind the longer the client lags.
                while True:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        break
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True, timeout=min(remaining, FRAME_TIMEOUT_S)
                    )
                    if message is None:
                        break
                    data = message.get("data")
                    if isinstance(data, bytes):
                        newest = data
                if newest is None:
                    continue
                yield (
                    b"--" + BOUNDARY.encode() + b"\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(newest)).encode() + b"\r\n\r\n" + newest + b"\r\n"
                )
        except asyncio.CancelledError:  # pragma: no cover - client disconnected
            raise
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe()
                await pubsub.close()
                await client.close()

    return StreamingResponse(
        frames(),
        media_type=f"multipart/x-mixed-replace; boundary={BOUNDARY}",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.websocket("/ws")
async def websocket(socket: WebSocket) -> None:
    """Fan out worker events to the dashboard (TDD §6 message shapes)."""
    await socket.accept()
    factory = _session_factory()
    with factory() as db:
        model = active_model(db)
        cameras = [
            {"camera_id": row.id, "status": row.status, "below_floor": row.below_floor}
            for row in db.execute(select(Camera).order_by(Camera.id)).scalars()
        ]
    # FS-707: tell the client to resync rather than assuming it saw everything that
    # happened while it was away.
    await socket.send_text(
        json.dumps(
            {
                "t": "hello",
                "resync": ["/api/sessions?status=ACTIVE", "/api/alerts?unreviewed=true"],
                "model_version_name": model.name if model else None,
                "bring_up_model": is_bring_up(model),
                "cameras": cameras,
                "ts": datetime.now(UTC).isoformat(),
            }
        )
    )

    client = _redis()
    pubsub = client.pubsub()
    await pubsub.subscribe(*EVENT_CHANNELS)
    reader = asyncio.create_task(_pump(socket, pubsub))
    try:
        while True:
            # The client sends nothing meaningful; this read is how a disconnect is
            # noticed promptly instead of on the next publish.
            await socket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001 - one client must not affect others
        log.info("ws_client_error", error=str(exc))
    finally:
        reader.cancel()
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await reader
        with contextlib.suppress(Exception):
            await pubsub.unsubscribe()
            await pubsub.close()
            await client.close()


async def _pump(socket: WebSocket, pubsub) -> None:  # noqa: ANN001
    while True:
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=30.0)
        if message is None:
            with contextlib.suppress(Exception):
                await socket.send_text(json.dumps({"t": "ping"}))
            continue
        data = message.get("data")
        if isinstance(data, bytes):
            data = data.decode("utf-8", "replace")
        if not isinstance(data, str):
            continue
        try:
            await socket.send_text(data)
        except Exception:  # noqa: BLE001 - the client went away
            return
