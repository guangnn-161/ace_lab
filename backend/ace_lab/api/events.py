"""WebSocket fan-out for API threads and SQLite-backed stdio events."""

import asyncio
import json
from concurrent.futures import Future
from contextlib import suppress
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from ..db.repository import LabRepository, new_id, utc_now
from ..redaction import redact_obj


class EventHub:
    def __init__(self, relay: LabRepository | None = None) -> None:
        self._relay = relay
        self._listener: asyncio.Task | None = None
        self._clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sending = asyncio.Lock()

    async def serve(self, socket: WebSocket) -> None:
        self._loop = asyncio.get_running_loop()
        since = utc_now()
        await socket.accept()
        self._clients.add(socket)
        if self._listener is None:
            self._listener = asyncio.create_task(self._listen(socket.app.state.repo, since))
        try:
            while (await socket.receive())["type"] != "websocket.disconnect":
                pass
        except WebSocketDisconnect:
            pass
        finally:
            self._clients.discard(socket)
            if not self._clients and self._listener:
                task, self._listener = self._listener, None
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def _listen(self, repo: LabRepository, since: str) -> None:
        # Stdio workers share SQLite with the API, but do not share its event loop.
        def drain():
            with repo.connection() as db:
                if not db.execute(
                    "SELECT 1 FROM kv WHERE key GLOB 'event.relay.*' LIMIT 1"
                ).fetchone():
                    return []
                rows = db.execute(
                    "DELETE FROM kv WHERE key GLOB 'event.relay.*' RETURNING value_json,updated_at"
                )
                return [json.loads(data) for data, at in rows if at >= since]

        while True:
            await asyncio.sleep(0.2)
            for envelope in await asyncio.to_thread(drain):
                await self.publish(**envelope)

    async def publish(
        self, event: str, data: Any, *, project_id: str | None = None, thread_id: str | None = None
    ) -> None:
        envelope = {"event": event, "data": redact_obj(data), "at": utc_now()}
        if project_id is not None:
            envelope["project_id"] = project_id
        if thread_id is not None:
            envelope["thread_id"] = thread_id

        async def send(socket: WebSocket) -> None:
            try:
                await asyncio.wait_for(socket.send_json(envelope), timeout=5)
            except (OSError, RuntimeError, WebSocketDisconnect, TimeoutError):
                self._clients.discard(socket)

        async with self._sending:
            await asyncio.gather(*(send(socket) for socket in self._clients))

    def publish_sync(
        self, event: str, data: Any, *, project_id: str | None = None, thread_id: str | None = None
    ) -> Future[None] | None:
        """Schedule on the socket loop without blocking the caller or creating another loop."""
        if self._relay and event in {
            "auto_approve.updated",
            "mission.updated",
            "pending.created",
            "pending.resolved",
            "studio.context",
            "gate.completed",
            "ui.cmd",
            "watch.updated",
        }:
            envelope = {
                "event": event,
                "data": redact_obj(data),
                "project_id": project_id,
                "thread_id": thread_id,
            }
            with self._relay.connection(write=True) as db:
                db.execute(
                    "DELETE FROM kv WHERE key GLOB 'event.relay.*' AND "
                    "updated_at < strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 minute')"
                )
                db.execute(
                    "INSERT INTO kv VALUES (?,?,?)",
                    ("event.relay." + new_id(), json.dumps(envelope), utc_now()),
                )
            return None
        loop = self._loop
        if loop is None or not loop.is_running():
            return None
        delivery = self.publish(event, data, project_id=project_id, thread_id=thread_id)
        try:
            return asyncio.run_coroutine_threadsafe(delivery, loop)
        except RuntimeError:
            delivery.close()  # The server shut down during scheduling.
            return None
