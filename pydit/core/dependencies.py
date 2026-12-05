from dataclasses import InitVar, KW_ONLY, dataclass, field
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
