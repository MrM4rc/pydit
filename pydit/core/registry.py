import collections.abc
from collections.abc import ValuesView
import functools
import inspect
import types
from typing import Any, Callable, Generic, Protocol, get_args, get_origin

from pydit.core.dependencies import Dependency
from pydit.core.lifetimes import (
    Lifetime,
    LifetimeLiteral,
    normalize_lifetime,
)
from pydit.exceptions.invalid_factory import InvalidFactoryException
from pydit.exceptions.lifetime_conflict import LifetimeConflictException
from pydit.types.dependency import IDependency
from pydit.utils.annotations import resolve_return_annotation
from pydit.utils.get_class_token import get_class_token


_IGNORED_RETURN_TYPES = (object, Protocol, Generic)


def _unwrap_partial(factory: Callable[..., Any]) -> Any:
    """Unwrap nested functools.partial objects to the underlying callable."""
    target: Any = factory
    while isinstance(target, functools.partial):
        target = target.func
    return target


def _matches_callable_kind(
    factory: Callable[..., Any],
    predicate: Callable[[Any], bool],
) -> bool:
    """Check predicate on a partial-unwrapped callable or its non-class ``__call__``.

    Does not unwrap ``__wrapped__`` so context manager decorators are not
    misclassified as generator factories.
    """
    target = _unwrap_partial(factory)
    if predicate(target):
        return True
    if not inspect.isclass(target):
        call_method = getattr(target, "__call__", None)
        return predicate(call_method)
    return False


def _is_async_generator_callable(factory: Callable[..., Any]) -> bool:
    """Return True for async generator functions or async generator ``__call__`` objects."""
    return _matches_callable_kind(factory, inspect.isasyncgenfunction)


def _is_coroutine_factory_callable(factory: Callable[..., Any]) -> bool:
    """Return True for coroutine functions or coroutine ``__call__`` objects."""
    return _matches_callable_kind(factory, inspect.iscoroutinefunction)


def _is_sync_generator_callable(factory: Callable[..., Any]) -> bool:
    """Return True for sync generator functions or generator ``__call__`` objects."""
    return _matches_callable_kind(factory, inspect.isgeneratorfunction)


def _unwrap_generator_return_type(return_type: Any, *, is_async: bool) -> Any:
    """Extract yielded type T from (Async)Iterator[T] or (Async)Generator[T, ...]."""
    expected_origins = (
        (collections.abc.AsyncIterator, collections.abc.AsyncGenerator)
        if is_async
        else (collections.abc.Iterator, collections.abc.Generator)
    )
    if get_origin(return_type) in expected_origins:
        args = get_args(return_type)
        if not args:
            return None
        yielded = args[0]
        if yielded is None or yielded is type(None) or yielded is Any:
            return None
        return yielded
    return return_type


def _extract_factory_return_type(
    factory: Callable[..., Any],
    *,
    is_generator: bool = False,
    is_async: bool = False,
) -> Any:
    """Extract a concrete or abstract return type annotation from a factory."""
    target = _unwrap_partial(factory)
    if not inspect.isclass(target) and hasattr(target, "__wrapped__"):
        unwrapped = _unwrap_partial(inspect.unwrap(target))
        if is_generator or (
            not inspect.isgeneratorfunction(unwrapped)
            and not inspect.isasyncgenfunction(unwrapped)
        ):
            target = unwrapped

    if inspect.isfunction(target) or inspect.ismethod(target):
        hint_target: Any = target
    elif callable(target) and not inspect.isclass(target):
        hint_target = target.__call__
    else:
        return None

    return_type = resolve_return_annotation(hint_target)
    if return_type is None or return_type is type(None) or return_type is Any:
        return None

    if is_generator:
        return_type = _unwrap_generator_return_type(return_type, is_async=is_async)
        if return_type is None or return_type is type(None) or return_type is Any:
            return None

    return return_type


class DependencyRegistry:
    """Isolated per-container registry for dependency tokens and type hierarchies."""

    def __init__(self) -> None:
        self._dependencies: dict[str, IDependency] = {}
        self._subclasses_map: dict[
            type[Any] | Callable[..., Any], list[IDependency]
        ] = {}

    def register(
        self,
        value: Any,
        *,
        token: str | None = None,
        lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
    ) -> IDependency:
        """Register a dependency value or class and index its type hierarchy."""
        normalized_lifetime = normalize_lifetime(lifetime)
        if normalized_lifetime is Lifetime.SCOPED and not callable(value):
            raise LifetimeConflictException(
                "Non-callable instances cannot be registered with lifetime='scoped'."
            )

        resolved_token = self.resolve_token(value, token)
        dependency = Dependency(
            value=value,
            token=resolved_token,
            lifetime=normalized_lifetime,
        )

        # Pop before re-inserting so re-registered tokens stay newest in iteration order.
        if self._dependencies.pop(resolved_token, None) is not None:
            self._remove_token_from_subclasses_map(resolved_token)
        self._dependencies[resolved_token] = dependency

        self._register_hierarchy(value, dependency)
        return dependency

    def register_factory(
        self,
        factory: Callable[..., Any],
        *,
        token: str | None = None,
        lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
    ) -> IDependency:
        """Register a factory callable and index its return type hierarchy."""
        normalized_lifetime = normalize_lifetime(lifetime)
        if not callable(factory):
            raise InvalidFactoryException("Factory must be callable.")

        is_async_gen = _is_async_generator_callable(factory)
        is_sync_gen = (not is_async_gen) and _is_sync_generator_callable(factory)
        is_generator = is_async_gen or is_sync_gen
        is_async = is_async_gen or _is_coroutine_factory_callable(factory)
        return_type = _extract_factory_return_type(
            factory, is_generator=is_generator, is_async=is_async
        )
        has_indexable_return = (
            return_type is not None
            and inspect.isclass(return_type)
            and not isinstance(return_type, types.GenericAlias)
            and get_origin(return_type) is None
            and return_type not in _IGNORED_RETURN_TYPES
        )
        if token is None and not has_indexable_return:
            raise InvalidFactoryException(
                "Factory must declare a class or Protocol return type annotation, "
                "or be registered with an explicit token."
            )

        resolved_token = self.resolve_token(factory, token)
        dependency = Dependency(
            value=factory,
            token=resolved_token,
            is_factory=True,
            return_type=return_type,
            lifetime=normalized_lifetime,
            is_generator=is_generator,
            is_async=is_async,
        )

        # Pop before re-inserting so re-registered tokens stay newest in iteration order.
        if self._dependencies.pop(resolved_token, None) is not None:
            self._remove_token_from_subclasses_map(resolved_token)
        self._dependencies[resolved_token] = dependency

        if has_indexable_return:
            self._register_factory_hierarchy(return_type, dependency)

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

    def _register_factory_hierarchy(
        self, return_type: type[Any], dependency: IDependency
    ) -> None:
        for base in return_type.__mro__:
            if base in _IGNORED_RETURN_TYPES:
                continue
            self._append_subclass_entry(base, dependency)

    def _remove_token_from_subclasses_map(self, token: str) -> None:
        for key, entries in list(self._subclasses_map.items()):
            filtered = [entry for entry in entries if entry.token != token]
            if not filtered:
                del self._subclasses_map[key]
            else:
                self._subclasses_map[key] = filtered

    def _append_subclass_entry(
        self, key: type[Any] | Callable[..., Any], dependency: IDependency
    ) -> None:
        entries = self._subclasses_map.setdefault(key, [])
        filtered = [entry for entry in entries if entry.token != dependency.token]
        filtered.append(dependency)
        self._subclasses_map[key] = filtered
