from collections.abc import Iterable
import inspect
from typing import Any, Callable, TypeVar, overload

from pydit.core import PyDit
from pydit.core.lifetimes import (
    Lifetime,
    LifetimeLiteral,
    normalize_lifetime,
)
from pydit.core.metadata import (
    InjectableMetadata,
    attach_metadata,
    is_default_registration_suppressed,
    normalize_tags,
)
from pydit.exceptions.lifetime_conflict import LifetimeConflictException


default_container = PyDit()

T = TypeVar("T")
F = TypeVar("F", bound=Callable[..., Any])
_MISSING: Any = object()


def _detect_owner_module(target: Any) -> str | None:
    if inspect.isclass(target) or inspect.isfunction(target) or inspect.ismethod(target):
        return None
    frame = inspect.currentframe()
    current = None
    try:
        current = frame.f_back if frame is not None else None
        while current is not None:
            module_name = current.f_globals.get("__name__")
            if isinstance(module_name, str) and module_name not in (
                "pydit.core.register",
                "pydit.core.metadata",
            ):
                return module_name
            current = current.f_back
        return None
    finally:
        del frame, current


def _apply_injectable_registration(
    target: Any,
    *,
    token: str | None,
    tags: Iterable[str] | str | None,
    is_factory: bool,
    lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
) -> None:
    normalized_lifetime = normalize_lifetime(lifetime)
    if (
        not is_factory
        and normalized_lifetime is Lifetime.SCOPED
        and not callable(target)
    ):
        raise LifetimeConflictException(
            "Non-callable instances cannot be registered with lifetime='scoped'."
        )

    metadata = InjectableMetadata(
        token=token,
        is_factory=is_factory,
        tags=normalize_tags(tags),
        owner_module=_detect_owner_module(target),
        lifetime=normalized_lifetime,
    )
    attach_metadata(target, metadata)

    if is_default_registration_suppressed():
        return

    if is_factory:
        default_container.add_factory(
            target, token=token, lifetime=normalized_lifetime
        )
    else:
        default_container.add_dependency(
            target, token=token, lifetime=normalized_lifetime
        )


@overload
def injectable(
    value: T,
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
    lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
) -> T:
    pass


@overload
def injectable(
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
    lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
) -> Callable[[T], T]:
    pass


def injectable(
    value: Any = _MISSING,
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
    lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
) -> Any:
    """Attach discovery metadata and register a dependency in the default container."""
    if value is _MISSING:

        def decorator(target: T) -> T:
            _apply_injectable_registration(
                target,
                token=token,
                tags=tags,
                is_factory=False,
                lifetime=lifetime,
            )
            return target

        return decorator

    _apply_injectable_registration(
        value,
        token=token,
        tags=tags,
        is_factory=False,
        lifetime=lifetime,
    )
    return value


@overload
def injectable_factory(
    factory: F,
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
    lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
) -> F:
    pass


@overload
def injectable_factory(
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
    lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
) -> Callable[[F], F]:
    pass


def injectable_factory(
    factory: Any = _MISSING,
    *,
    token: str | None = None,
    tags: Iterable[str] | str | None = None,
    lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
) -> Any:
    """Attach discovery metadata and register a factory in the default container."""
    if factory is _MISSING:

        def decorator(fn: F) -> F:
            _apply_injectable_registration(
                fn,
                token=token,
                tags=tags,
                is_factory=True,
                lifetime=lifetime,
            )
            return fn

        return decorator

    _apply_injectable_registration(
        factory,
        token=token,
        tags=tags,
        is_factory=True,
        lifetime=lifetime,
    )
    return factory
