from dataclasses import InitVar, KW_ONLY, dataclass, field
import inspect
from typing import Any

from pydit.core.lifetimes import (
    Lifetime,
    LifetimeLiteral,
    normalize_lifetime,
    resolve_call_site_lifetime,
)


@dataclass
class EmptyDependency:
    _: KW_ONLY
    singleton: InitVar[bool] = False
    lifetime: InitVar[Lifetime | LifetimeLiteral | None] = None
    __pydit_meta__: dict[str, Any] = field(default_factory=dict)

    def __post_init__(
        self,
        singleton: bool = False,
        lifetime: Lifetime | LifetimeLiteral | None = None,
    ) -> None:
        resolved = resolve_call_site_lifetime(lifetime, singleton)
        self.__pydit_meta__["singleton"] = resolved is Lifetime.SINGLETON
        self.__pydit_meta__["lifetime"] = resolved


@dataclass
class Dependency:
    value: Any
    token: str

    _: KW_ONLY
    singleton: InitVar[bool] = False
    is_factory: bool = False
    return_type: Any = None
    lifetime: Lifetime = Lifetime.TRANSIENT
    is_generator: bool = False
    is_async: bool = False
    requested_lifetime: InitVar[Lifetime | LifetimeLiteral | None] = None
    __pydit_meta__: dict[str, Any] = field(default_factory=dict)

    def __post_init__(
        self,
        singleton: bool = False,
        requested_lifetime: Lifetime | LifetimeLiteral | None = None,
    ) -> None:
        self.lifetime = normalize_lifetime(self.lifetime)
        resolved = resolve_call_site_lifetime(requested_lifetime, singleton)
        self.__pydit_meta__["singleton"] = resolved is Lifetime.SINGLETON
        if resolved is not None:
            self.__pydit_meta__["lifetime"] = resolved


def is_dependency_parameter(parameter: inspect.Parameter) -> bool:
    """Return True when a parameter's default is a PyDIT injection marker."""
    default_value = parameter.default
    return default_value is not inspect.Parameter.empty and isinstance(
        default_value, (Dependency, EmptyDependency)
    )
