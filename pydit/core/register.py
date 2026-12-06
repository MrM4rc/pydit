from collections.abc import Iterable, Iterator
from contextlib import contextmanager
import threading
from typing import Any, Callable, TypeVar, overload

from pydit.core import PyDit
from pydit.core.metadata import InjectableMetadata, attach_metadata, normalize_tags


default_container = PyDit()

T = TypeVar("T")
F = TypeVar("F", bound=Callable[..., Any])
_MISSING: Any = object()
_scan_state = threading.local()


def _is_default_registration_suppressed() -> bool:
    return getattr(_scan_state, "depth", 0) > 0


@contextmanager
def _suppress_default_registration() -> Iterator[None]:
    current_depth = getattr(_scan_state, "depth", 0)
    _scan_state.depth = current_depth + 1
    try:
        yield
    finally:
        _scan_state.depth = current_depth


setattr(default_container, "_scan_context_factory", _suppress_default_registration)


def _apply_injectable_registration(
    target: Any,
    *,
    token: str | None,
    tags: Iterable[str] | str | None,
    is_factory: bool,
) -> None:
    metadata = InjectableMetadata(
        token=token,
        is_factory=is_factory,
        tags=normalize_tags(tags),
    )
    attach_metadata(target, metadata)

    if _is_default_registration_suppressed():
        return

    if is_factory:
        default_container.add_factory(target, token=token)
    else:
        default_container.add_dependency(target, token=token)


@overload
def injectable(
    value: T,
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
) -> T:
    pass


@overload
def injectable(
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
) -> Callable[[T], T]:
    pass


def injectable(
    value: Any = _MISSING,
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
) -> Any:
    """Attach discovery metadata and register a dependency in the default container."""
    if value is _MISSING:

        def decorator(target: T) -> T:
            _apply_injectable_registration(
                target, token=token, tags=tags, is_factory=False
            )
            return target

        return decorator

    _apply_injectable_registration(value, token=token, tags=tags, is_factory=False)
    return value


@overload
def injectable_factory(
    factory: F,
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
) -> F:
    pass


@overload
def injectable_factory(
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
) -> Callable[[F], F]:
    pass


def injectable_factory(
    factory: Any = _MISSING,
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
) -> Any:
    """Attach discovery metadata and register a factory in the default container."""
    if factory is _MISSING:

        def decorator(fn: F) -> F:
            _apply_injectable_registration(fn, token=token, tags=tags, is_factory=True)
            return fn

        return decorator

    _apply_injectable_registration(factory, token=token, tags=tags, is_factory=True)
    return factory
