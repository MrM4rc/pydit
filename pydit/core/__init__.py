from collections.abc import Sequence
import functools
import inspect
import threading
from typing import Any, Callable, Protocol, TypeVar, cast, get_type_hints
from typing_extensions import override

from pydit.core.registry import DependencyRegistry
from pydit.core.resolver import DependencyMapping, DependencyResolver
from pydit.exceptions.missing_property_type import MissingPropertyTypeException
from pydit.types.dependency import IDependency
from pydit.types.dependency_property import DependencyPropertyType
from pydit.types.dependency_proxy import DependencyProxy
from pydit.utils.logging import LoggerInterface, NoOpLogger


R = TypeVar("R")


class GetInstanceFnType(Protocol[R]):
    def __call__(
        self,
        type_: type[R] | Callable[..., Any],
        token: str | None = None,
        singleton: bool = False,
    ) -> R: ...


def _unwrap_proxies(
    args: tuple[Any, ...], kwargs: dict[str, Any]
) -> tuple[list[Any], dict[str, Any]]:
    new_args = [
        getattr(arg, "_pydit_value") if isinstance(arg, DependencyProxy) else arg
        for arg in args
    ]
    new_kwargs = {
        key: (
            getattr(val, "_pydit_value")
            if isinstance(val, DependencyProxy)
            else val
        )
        for key, val in kwargs.items()
    }
    return new_args, new_kwargs


def _wrap_injected_function(
    fn: Callable[..., Any], injected_args: Sequence[Any]
) -> Callable[..., Any]:
    def resolve_call_args(
        *call_args: Any, **call_kwargs: Any
    ) -> tuple[list[Any], dict[str, Any]]:
        merged_args = (*call_args, *injected_args)
        return _unwrap_proxies(merged_args, call_kwargs)

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*call_args: Any, **call_kwargs: Any) -> Any:
            new_args, new_kwargs = resolve_call_args(*call_args, **call_kwargs)
            return await fn(*new_args, **new_kwargs)

        return async_wrapper

    @functools.wraps(fn)
    def sync_wrapper(*call_args: Any, **call_kwargs: Any) -> Any:
        new_args, new_kwargs = resolve_call_args(*call_args, **call_kwargs)
        return fn(*new_args, **new_kwargs)

    return sync_wrapper


class PyDit:
    """Isolated dependency injection container."""

    def __init__(self, logger: LoggerInterface | None = None) -> None:
        self._registry = DependencyRegistry()
        self._dep_resolver = DependencyResolver(self._registry, logger=logger)
        self._singleton_instances: dict[Any, Any] = {}
        self._singleton_lock = threading.RLock()

    def disable_logging(self) -> None:
        """Disable logging for this container instance only."""
        self._dep_resolver.logger = NoOpLogger()

    def clear(self) -> None:
        """Clear all registered dependencies and cached singletons in this container."""
        with self._singleton_lock:
            self._registry.clear()
            self._singleton_instances.clear()

    def add_dependency(self, value: Any, token: str | None = None) -> None:
        """Register a dependency and invalidate any previously cached singleton."""
        with self._singleton_lock:
            resolved_token = self._registry.resolve_token(value, token)
            existing = self._registry.get_by_token(resolved_token)
            if existing is not None:
                self._singleton_instances.pop(self._get_singleton_key(existing), None)
            self._registry.register(value, token=token)

    def inject(
        self, *, token: str | None = None, singleton: bool = False
    ) -> Callable[[Callable[..., R]], DependencyPropertyType[R]]:
        """Decorate a method as a lazily injected property bound to this container."""

        def decorator(func: Callable[..., R]) -> DependencyPropertyType[R]:
            return self.DependencyProperty(
                func=func,
                token=token,
                get_value_fn=self.get_value,
                singleton=singleton,
            )

        return decorator

    class DependencyProperty(DependencyPropertyType[R]):
        _inject_type: type[R] | Callable[..., Any]
        _token: str | None = None
        _get_value_fn: GetInstanceFnType[R]
        _singleton: bool = False
        _attr_name: str

        def __init__(
            self,
            *,
            func: Callable[..., R],
            token: str | None = None,
            get_value_fn: GetInstanceFnType[R],
            singleton: bool = False,
        ) -> None:
            hints = get_type_hints(func)

            self._inject_type = cast(type[R], hints.get("return"))
            self._token = token
            self._get_value_fn = get_value_fn
            self._singleton = singleton
            self._attr_name = func.__name__

            if self._inject_type is None:
                raise MissingPropertyTypeException

        def __set_name__(self, owner: Any, name: str) -> None:
            self._attr_name = name

        def _resolve_value(self) -> R:
            return self._get_value_fn(
                type_=self._inject_type,
                token=self._token,
                singleton=self._singleton,
            )

        def _get_instance_cache(self, instance: Any) -> dict[str, Any] | None:
            return getattr(instance, "__dict__", None)

        @override
        def __get__(self, instance: Any, obj: Any = None) -> R:
            if instance is None:
                return cast(R, self)

            cache = self._get_instance_cache(instance)
            if cache is not None and self._attr_name in cache:
                return cast(R, cache[self._attr_name])

            resolved = self._resolve_value()
            if cache is not None:
                cache[self._attr_name] = resolved

            return resolved

    def _get_singleton_key(self, dependency: IDependency) -> Any:
        value = dependency.value
        if getattr(value, "__hash__", None) is not None:
            try:
                hash(value)
                return value
            except TypeError:
                pass
        return (dependency.token, id(value))

    def get_value(
        self,
        type_: type[R] | Callable[..., Any] | None = None,
        token: str | None = None,
        singleton: bool = False,
    ) -> R:
        """Resolve and instantiate a dependency from this container."""
        resolver_response = self._dep_resolver.resolve(
            type_, token, singleton=singleton
        )
        dependency = resolver_response[0][0]
        singleton_key = self._get_singleton_key(dependency)

        if singleton:
            with self._singleton_lock:
                if singleton_key in self._singleton_instances:
                    return cast(R, self._singleton_instances[singleton_key])
                return self._resolve_non_cached(
                    dependency, resolver_response, singleton, singleton_key
                )

        return self._resolve_non_cached(
            dependency, resolver_response, singleton, singleton_key
        )

    def _resolve_non_cached(
        self,
        dependency: IDependency,
        resolver_response: DependencyMapping,
        singleton: bool,
        singleton_key: Any,
    ) -> R:
        if not callable(dependency.value):
            result = cast(R, dependency.value)
        else:
            result = cast(R, self._instantiate_type(resolver_response)[0])

        if singleton:
            self._singleton_instances[singleton_key] = result

        return result

    def _instantiate_type(
        self,
        resolver_response: DependencyMapping,
        solved_klasses: dict[type[Any] | Callable[..., Any], Any] | None = None,
    ) -> list[Any]:
        active_solved: dict[type[Any] | Callable[..., Any], Any] = (
            {} if solved_klasses is None else solved_klasses
        )
        response: list[Any] = []

        for dependency, parameters, is_singleton in resolver_response:
            response.append(
                self._instantiate_entry(
                    dependency, parameters, is_singleton, active_solved
                )
            )

        return response

    def _instantiate_entry(
        self,
        dependency: IDependency,
        parameters: DependencyMapping,
        is_singleton: bool,
        solved_klasses: dict[type[Any] | Callable[..., Any], Any],
    ) -> Any:
        if not callable(dependency.value):
            return dependency.value

        if is_singleton:
            singleton_key = self._get_singleton_key(dependency)
            with self._singleton_lock:
                if singleton_key in self._singleton_instances:
                    return self._singleton_instances[singleton_key]
                if dependency.value in solved_klasses:
                    return solved_klasses[dependency.value]
                return self._build_and_populate(
                    dependency, parameters, solved_klasses, singleton_key
                )

        if dependency.value in solved_klasses:
            return solved_klasses[dependency.value]

        return self._build_and_populate(dependency, parameters, solved_klasses)

    def _build_and_populate(
        self,
        dependency: IDependency,
        parameters: DependencyMapping,
        solved_klasses: dict[type[Any] | Callable[..., Any], Any],
        singleton_key: Any | None = None,
    ) -> Any:
        proxies: list[DependencyProxy] = [DependencyProxy(None) for _ in parameters]

        if inspect.isclass(dependency.value):
            solved = dependency.value(*proxies)
        else:
            solved = _wrap_injected_function(dependency.value, proxies)

        solved_klasses[dependency.value] = solved
        if singleton_key is not None:
            self._singleton_instances[singleton_key] = solved

        try:
            if parameters:
                solved_params = self._instantiate_type(parameters, solved_klasses)
                for proxy, real in zip(proxies, solved_params):
                    setattr(proxy, "_pydit_value", real)
        finally:
            solved_klasses.pop(dependency.value, None)

        return solved
