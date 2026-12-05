"""Bounded blocking-call helper with separate read and background thread pools."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import functools
import logging
import threading
import time
from typing import Any, Callable

_timing_log = logging.getLogger("timing")

BG_POOL_SIZE = 8
READ_POOL_SIZE = 16

BACKGROUND_EXECUTOR = ThreadPoolExecutor(
    max_workers=BG_POOL_SIZE,
    thread_name_prefix="bg-worker",
)
READ_EXECUTOR = ThreadPoolExecutor(
    max_workers=READ_POOL_SIZE,
    thread_name_prefix="read-worker",
)

_lock = threading.Lock()
_busy_counts = {"bg": 0, "read": 0}


async def run_blocking(
    name: str,
    fn: Callable[..., Any],
    *args: Any,
    pool: str = "bg",
    proposal_id: str | None = None,
    operation_id: str | None = None,
    timeout: float | None = 25.0,
    **kwargs: Any,
) -> Any:
    """Run a synchronous function on the selected executor with timing and busy-thread logging."""
    use_read = pool == "read"
    pool_key = "read" if use_read else "bg"
    executor = READ_EXECUTOR if use_read else BACKGROUND_EXECUTOR
    max_workers = READ_POOL_SIZE if use_read else BG_POOL_SIZE
    prop_log = proposal_id or "n/a"
    op_log = operation_id or "n/a"

    with _lock:
        _busy_counts[pool_key] += 1
        busy_now = _busy_counts[pool_key]

    _timing_log.warning(
        "[TIMING] blocking_start name=%s pool=%s busy=%s/%s proposal_id=%s operation_id=%s",
        name,
        pool_key,
        busy_now,
        max_workers,
        prop_log,
        op_log,
    )
    t0 = time.perf_counter()
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs)
    try:
        coro = loop.run_in_executor(executor, call)
        if timeout is not None and timeout > 0:
            return await asyncio.wait_for(coro, timeout=timeout)
        return await coro
    finally:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        with _lock:
            _busy_counts[pool_key] = max(0, _busy_counts[pool_key] - 1)
            busy_after = _busy_counts[pool_key]
        if elapsed_ms > 5000.0:
            _timing_log.warning(
                "[TIMING] blocking_end SLOW (>5s) name=%s pool=%s duration_ms=%.1f busy=%s/%s proposal_id=%s operation_id=%s",
                name,
                pool_key,
                elapsed_ms,
                busy_after,
                max_workers,
                prop_log,
                op_log,
            )
        else:
            _timing_log.warning(
                "[TIMING] blocking_end name=%s pool=%s duration_ms=%.1f busy=%s/%s proposal_id=%s operation_id=%s",
                name,
                pool_key,
                elapsed_ms,
                busy_after,
                max_workers,
                prop_log,
                op_log,
            )


def shutdown_executors() -> None:
    """Cancel pending futures and shut down executors without blocking reload."""
    for exc in (BACKGROUND_EXECUTOR, READ_EXECUTOR):
        try:
            exc.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
