"""
In-process reference-counted presence.

Every WebSocket connection increments a per-user counter; the user is
"online" while that counter is > 0. The Redis presence flag (from
`services.redis.presence_service`) is set/cleared only on 0 -> 1 and
1 -> 0 transitions.

This module is process-local — multi-worker deployments need every
worker to publish presence transitions through Redis pub/sub (handled by
the WS managers). The counter itself stays per-worker so a worker crash
cannot leave another worker's counter stale.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict

from backend.services.redis import presence_service

_lock = asyncio.Lock()
_counts: dict[int, int] = defaultdict(int)


async def add_connection(user_id: int) -> bool:
    """
    Register one live connection for `user_id`.

    Returns True when this is the first connection (0 -> 1 transition),
    i.e. the user just came online.
    """
    async with _lock:
        was_offline = _counts[user_id] == 0
        _counts[user_id] += 1

    if was_offline:
        await presence_service.set_online(user_id)

    return was_offline


async def remove_connection(user_id: int) -> bool:
    """
    Unregister one live connection for `user_id`.

    Returns True when this was the last connection (1 -> 0 transition),
    i.e. the user just went offline. No-op when the counter is already
    zero.
    """
    async with _lock:
        if _counts.get(user_id, 0) <= 0:
            return False

        _counts[user_id] -= 1
        went_offline = _counts[user_id] == 0

        if went_offline:
            del _counts[user_id]

    if went_offline:
        await presence_service.set_offline(user_id)

    return went_offline
