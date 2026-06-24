from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar


T = TypeVar("T")


async def retry_async(
    operation: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    delay_seconds: float = 1.0,
) -> T:
    last_error: BaseException | None = None
    for attempt in range(attempts):
        try:
            return await operation()
        except Exception as exc:  # noqa: BLE001 - retry boundary must preserve original exception
            last_error = exc
            if attempt == attempts - 1:
                break
            await asyncio.sleep(delay_seconds * (2**attempt))
    assert last_error is not None
    raise last_error

