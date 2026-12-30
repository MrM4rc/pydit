from contextlib import AbstractContextManager
from dataclasses import dataclass
import threading
from types import TracebackType
from typing import Any, Callable


ExitCallback = Callable[
    [type[BaseException] | None, BaseException | None, TracebackType | None],
    Any,
]


@dataclass(frozen=True)
class TeardownEntry:
    """Single resource teardown callback stored in a LIFO teardown stack."""

    exit_fn: ExitCallback
    is_async: bool = False


def _fix_exception_context(
    new_exc: BaseException, old_exc: BaseException
) -> None:
    """Attach old_exc as context of new_exc without creating reference cycles."""
    seen: set[int] = set()
    current: BaseException = new_exc
    while True:
        seen.add(id(current))
        exc_context = current.__context__
        if exc_context is None:
            current.__context__ = old_exc
            return
        if exc_context is old_exc or id(exc_context) in seen:
            return
        current = exc_context


def _invoke_sync_entry(
    entry: TeardownEntry,
    exc_type: type[BaseException] | None,
    exc_val: BaseException | None,
    exc_tb: TracebackType | None,
    pending_raise: bool,
) -> tuple[
    type[BaseException] | None,
    BaseException | None,
    TracebackType | None,
    bool,
    bool,
]:
    suppressed = False
    try:
        if entry.exit_fn(exc_type, exc_val, exc_tb):
            suppressed = True
            pending_raise = False
            exc_type = None
            exc_val = None
            exc_tb = None
    except BaseException as new_exc:
        if exc_val is not None:
            _fix_exception_context(new_exc, exc_val)
        exc_type = type(new_exc)
        exc_val = new_exc
        exc_tb = new_exc.__traceback__
        pending_raise = True
    return exc_type, exc_val, exc_tb, pending_raise, suppressed


class TeardownStack:
    """Unified ordered LIFO teardown stack supporting future sync and async entries."""

    def __init__(self) -> None:
        self._entries: list[TeardownEntry] = []
        self._lock = threading.RLock()

    def push(
        self, exit_fn: ExitCallback, *, is_async: bool = False
    ) -> TeardownEntry:
        """Register a teardown callback to run in strict LIFO order."""
        entry = TeardownEntry(exit_fn=exit_fn, is_async=is_async)
        with self._lock:
            self._entries.append(entry)
        return entry

    def push_sync(self, cm: AbstractContextManager[Any]) -> TeardownEntry:
        """Register a synchronous context manager's __exit__ method."""
        return self.push(cm.__exit__, is_async=False)

    def remove_and_close(
        self,
        targets: list[TeardownEntry],
        exc_type: type[BaseException] | None = None,
        exc_val: BaseException | None = None,
        exc_tb: TracebackType | None = None,
    ) -> None:
        """Remove specific entries and close them in strict LIFO order."""
        if not targets:
            return
        target_ids = {id(entry) for entry in targets}
        with self._lock:
            removed = [
                entry for entry in self._entries if id(entry) in target_ids
            ]
            self._entries = [
                entry for entry in self._entries if id(entry) not in target_ids
            ]
        pending_raise = False
        for entry in reversed(removed):
            if entry.is_async:
                with self._lock:
                    self._entries.append(entry)
                raise RuntimeError(
                    "Cannot synchronously close an async teardown resource."
                )
            exc_type, exc_val, exc_tb, pending_raise, _ = _invoke_sync_entry(
                entry, exc_type, exc_val, exc_tb, pending_raise
            )
        if pending_raise and exc_val is not None:
            raise exc_val

    def _pop_entry(self) -> TeardownEntry | None:
        with self._lock:
            if not self._entries:
                return None
            return self._entries.pop()

    def close(
        self,
        exc_type: type[BaseException] | None = None,
        exc_val: BaseException | None = None,
        exc_tb: TracebackType | None = None,
    ) -> bool:
        """Run all sync teardown callbacks in LIFO order with PEP 343 semantics."""
        received_exc = exc_val is not None
        suppressed_exc = False
        pending_raise = False

        while True:
            entry = self._pop_entry()
            if entry is None:
                break
            if entry.is_async:
                with self._lock:
                    self._entries.append(entry)
                raise RuntimeError(
                    "Cannot synchronously close an async teardown resource."
                )
            exc_type, exc_val, exc_tb, pending_raise, entry_suppressed = (
                _invoke_sync_entry(
                    entry, exc_type, exc_val, exc_tb, pending_raise
                )
            )
            if entry_suppressed:
                suppressed_exc = True

        if pending_raise and exc_val is not None:
            raise exc_val

        return received_exc and suppressed_exc

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def __bool__(self) -> bool:
        return len(self) > 0
