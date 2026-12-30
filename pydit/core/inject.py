from typing import Any, Callable

from pydit.core.dependencies import Dependency, EmptyDependency
from pydit.core.lifetimes import (
    Lifetime,
    LifetimeLiteral,
    resolve_call_site_lifetime,
)


def FunctionInject(
    type_: type[Any] | Callable[..., Any] | None = None,
    token: str | None = None,
    *,
    singleton: bool = False,
    lifetime: Lifetime | LifetimeLiteral | None = None,
) -> Any:
    resolved = resolve_call_site_lifetime(lifetime, singleton)
    if not type_ and not token:
        return EmptyDependency(singleton=singleton, lifetime=resolved)

    return Dependency(
        value=type_,
        token=token or "",
        singleton=singleton,
        requested_lifetime=resolved,
    )
