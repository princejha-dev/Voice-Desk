"""Async test runner helper that works both in normal Python and restricted sandboxes."""
from __future__ import annotations

from unittest.mock import patch


async def _immediate_to_thread(func, /, *args, **kwargs):
    return func(*args, **kwargs)


def run_sync(coro):
    """Drive a pure-coroutine test without allocating OS socketpairs."""
    with patch("asyncio.to_thread", new=_immediate_to_thread):
        try:
            while True:
                coro.send(None)
        except StopIteration as exc:
            return exc.value
