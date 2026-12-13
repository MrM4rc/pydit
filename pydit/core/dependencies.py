from dataclasses import InitVar, KW_ONLY, dataclass, field
import inspect
from typing import Any


@dataclass
class EmptyDependency:
    _: KW_ONLY
    singleton: InitVar[bool] = False
    __pydit_meta__: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self, singleton: bool = False) -> None:
        self.__pydit_meta__["singleton"] = singleton


@dataclass
class Dependency:
    value: Any
    token: str

    _: KW_ONLY
    singleton: InitVar[bool] = False
    is_factory: bool = False
    return_type: Any = None
    __pydit_meta__: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self, singleton: bool = False) -> None:
        self.__pydit_meta__["singleton"] = singleton


def is_dependency_parameter(parameter: inspect.Parameter) -> bool:
    """Return True when a parameter's default is a PyDIT injection marker."""
    default_value = parameter.default
    return default_value is not inspect.Parameter.empty and isinstance(
        default_value, (Dependency, EmptyDependency)
    )
