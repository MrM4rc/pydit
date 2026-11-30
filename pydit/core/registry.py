from collections.abc import ValuesView
import inspect
from typing import Any, Callable

from pydit.core.dependencies import Dependency
from pydit.types.dependency import IDependency
from pydit.utils.get_class_token import get_class_token


class DependencyRegistry:
    """Isolated per-container registry for dependency tokens and type hierarchies."""

    def __init__(self) -> None:
        self._dependencies: dict[str, IDependency] = {}
        self._subclasses_map: dict[
            type[Any] | Callable[..., Any], list[IDependency]
        ] = {}

    def register(self, value: Any, *, token: str | None = None) -> IDependency:
        """Register a dependency value or class and index its type hierarchy."""
        resolved_token = self.resolve_token(value, token)
        dependency = Dependency(value=value, token=resolved_token)

        # Pop before re-inserting so re-registered tokens stay newest in iteration order.
        self._dependencies.pop(resolved_token, None)
        self._dependencies[resolved_token] = dependency

        self._register_hierarchy(value, dependency)
        return dependency

    def resolve_token(self, value: Any, token: str | None) -> str:
        """Resolve a deterministic unique token for a value when none is provided."""
        if token is not None:
            return token
        if inspect.isclass(value):
            return get_class_token(value)
        if inspect.isfunction(value) or inspect.ismethod(value):
            return f"{value.__module__}.{value.__qualname__}"
        return f"{type(value).__module__}.{type(value).__qualname__}@{id(value)}"

    def get_by_token(self, token: str) -> IDependency | None:
        """Look up a registered dependency by its exact token."""
        return self._dependencies.get(token)

    def get_by_subclass(
        self, type_: type[Any] | Callable[..., Any]
    ) -> IDependency | None:
        """Return the latest dependency registered for a base class or function."""
        entries = self._subclasses_map.get(type_)
        if not entries:
            return None
        return entries[-1]

    def values(self) -> ValuesView[IDependency]:
        """Return a view of registered dependencies in registration order."""
        return self._dependencies.values()

    def clear(self) -> None:
        """Remove all registered dependencies and subclass mappings."""
        self._dependencies.clear()
        self._subclasses_map.clear()

    def _register_hierarchy(self, value: Any, dependency: IDependency) -> None:
        if inspect.isfunction(value) or inspect.ismethod(value):
            self._append_subclass_entry(value, dependency)
            return

        is_klass = inspect.isclass(value)
        if not is_klass and type(value).__module__ == "builtins":
            return

        klass: type[Any] = value if is_klass else value.__class__
        for base in klass.__mro__:
            if base is object:
                continue
            self._append_subclass_entry(base, dependency)

    def _append_subclass_entry(
        self, key: type[Any] | Callable[..., Any], dependency: IDependency
    ) -> None:
        entries = self._subclasses_map.setdefault(key, [])
        filtered = [entry for entry in entries if entry.token != dependency.token]
        filtered.append(dependency)
        self._subclasses_map[key] = filtered
