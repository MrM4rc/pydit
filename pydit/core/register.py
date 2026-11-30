from typing import Any, overload

from pydit.core import PyDit


default_container = PyDit()


@overload
def injectable(value: type[Any], *, token: str | None = None) -> None:
    pass


@overload
def injectable(value: Any, *, token: str) -> None:
    pass


def injectable(value: Any, *, token: str | None = None) -> None:
    """Register a dependency in the module-level default container."""
    default_container.add_dependency(value, token=token)
