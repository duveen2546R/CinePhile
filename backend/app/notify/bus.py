"""In-memory pub/sub that feeds the Server-Sent Events stream.

Messages with a user_id only reach that user's browsers; messages without one
(like source health) reach everyone.
"""

from __future__ import annotations

import asyncio
from typing import Any


class EventBus:
    def __init__(self, max_queue: int = 200) -> None:
        self._subscribers: dict[asyncio.Queue, int | None] = {}
        self._max_queue = max_queue

    def subscribe(self, user_id: int | None = None) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue)
        self._subscribers[q] = user_id
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.pop(q, None)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, kind: str, data: Any, user_id: int | None = None) -> None:
        msg = {"type": kind, "data": data}
        for q, owner in list(self._subscribers.items()):
            if user_id is not None and owner != user_id:
                continue
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                # A stuck client should not block alerts for everyone else.
                pass


bus = EventBus()
