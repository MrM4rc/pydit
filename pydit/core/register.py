from typing import Any, Callable, TypeVar, overload

from pydit.core import PyDit


default_container = PyDit()

T = TypeVar("T")
F = TypeVar("F", bound=Callable[..., Any])
_MISSING: Any = object()


@overload
def injectable(value: T, *, token: str | None = None) -> T:
    pass


@overload
def injectable(*, token: str | None = None) -> Callable[[T], T]:
    pass


def injectable(value: Any = _MISSING, *, token: str | None = None) -> Any:
    """Register a dependency in the module-level default container."""
    if value is _MISSING:

        def decorator(target: T) -> T:
            default_container.add_dependency(target, token=token)
            return target

        return decorator

    default_container.add_dependency(value, token=token)
    return value


@overload
def injectable_factory(factory: F, *, token: str | None = None) -> F:
    pass


@overload
def injectable_factory(*, token: str | None = None) -> Callable[[F], F]:
    pass


def injectable_factory(
    factory: Any = _MISSING, *, token: str | None = None
) -> Any:
    """Register a factory callable in the module-level default container."""
    if factory is _MISSING:

        def decorator(fn: F) -> F:
            default_container.add_factory(fn, token=token)
            return fn

        return decorator

    default_container.add_factory(factory, token=token)
    return factory
