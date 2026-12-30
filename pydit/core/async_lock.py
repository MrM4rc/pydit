import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import threading
from typing import Any
from weakref import WeakKeyDictionary

from pydit.exceptions.circular_factory_dependency import (
    CircularFactoryDependencyException,
)


@dataclass
class _KeyLockEntry:
    lock: asyncio.Lock
    refcount: int = 0
    owner: asyncio.Task[Any] | None = None


@dataclass
class _LoopLockState:
    entries: dict[Any, _KeyLockEntry] = field(default_factory=dict)
    waiting_on: dict[asyncio.Task[Any], Any] = field(default_factory=dict)


def _check_wait_cycle(
    state: _LoopLockState, key: Any, current_task: asyncio.Task[Any]
) -> None:
    """Detect reentrant or cross-key async wait cycles before awaiting a lock."""
    entry = state.entries.get(key)
    if entry is None:
        return

    seen: set[int] = set()
    owner = entry.owner
    while owner is not None:
        owner_id = id(owner)
        if owner_id in seen:
            return
        seen.add(owner_id)
        if owner is current_task:
            raise CircularFactoryDependencyException(str(key))
        next_key = state.waiting_on.get(owner)
        if next_key is None:
            break
        next_entry = state.entries.get(next_key)
        if next_entry is None:
            break
        owner = next_entry.owner


class PerKeyAsyncLock:
    """Event-loop-scoped per-key async lock with reference counting and cycle detection."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._loop_states: WeakKeyDictionary[
            asyncio.AbstractEventLoop, _LoopLockState
        ] = WeakKeyDictionary()

    def _get_loop_state(self, loop: asyncio.AbstractEventLoop) -> _LoopLockState:
        state = self._loop_states.get(loop)
        if state is None:
            state = _LoopLockState()
            self._loop_states[loop] = state
        return state

    @asynccontextmanager
    async def acquire(self, key: Any) -> AsyncIterator[None]:
        """Acquire the lock for key on the running event loop."""
        loop = asyncio.get_running_loop()
        current_task = asyncio.current_task()

        with self._guard:
            state = self._get_loop_state(loop)
            if current_task is not None:
                _check_wait_cycle(state, key, current_task)
            entry = state.entries.get(key)
            if entry is None:
                entry = _KeyLockEntry(lock=asyncio.Lock())
                state.entries[key] = entry
            entry.refcount += 1
            if current_task is not None:
                state.waiting_on[current_task] = key

        acquired = False
        try:
            await entry.lock.acquire()
            acquired = True
            with self._guard:
                if current_task is not None:
                    state.waiting_on.pop(current_task, None)
                    entry.owner = current_task
            yield
        finally:
            with self._guard:
                if current_task is not None:
                    state.waiting_on.pop(current_task, None)
                if acquired and entry.owner is current_task:
                    entry.owner = None
            if acquired:
                entry.lock.release()
            with self._guard:
                entry.refcount -= 1
                if entry.refcount == 0 and state.entries.get(key) is entry:
                    del state.entries[key]
