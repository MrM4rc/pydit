from collections.abc import Iterable, Sequence
import functools
import inspect
import threading
from types import ModuleType
from typing import (
    Any,
    Callable,
    NamedTuple,
    Protocol,
    TypeVar,
    cast,
    overload,
)

from pydit.core.dependencies import is_dependency_parameter
from pydit.core.metadata import suppress_default_registration
from pydit.core.registry import DependencyRegistry
from pydit.core.resolver import DependencyMapping, DependencyResolver
from pydit.core.scanner import scan_packages
from pydit.exceptions.circular_factory_dependency import (
    CircularFactoryDependencyException,
)
from pydit.exceptions.missing_property_type import MissingPropertyTypeException
from pydit.types.dependency import IDependency
from pydit.types.dependency_property import DependencyPropertyType
from pydit.types.dependency_proxy import DependencyProxy, UnresolvedDependency
from pydit.utils.annotations import (
    get_raw_annotations,
    get_signature_safe,
    resolve_annotation,
)
from pydit.utils.logging import LoggerInterface, NoOpLogger


R = TypeVar("R")
F = TypeVar("F", bound=Callable[..., Any])
_MISSING: Any = object()
_UNRESOLVED_TYPE: Any = object()


def _resolve_property_return_type(
    func: Callable[..., Any], raw_return: Any
) -> Any:
    """Resolve only a property's return annotation without evaluating its parameters."""
    return resolve_annotation(raw_return, func, normalize_none=True)


class GetInstanceFnType(Protocol[R]):
    def __call__(
        self,
        type_: type[R] | Callable[..., Any] | None = None,
        token: str | None = None,
        singleton: bool = False,
    ) -> R: ...


def _creates_proxy_cycle(proxy: DependencyProxy, target: Any) -> bool:
    """Return True if assigning target to proxy creates a proxy reference cycle."""
    seen: set[int] = set()
    current = target

    while isinstance(current, DependencyProxy):
        if current is proxy or id(current) in seen:
            return True
        seen.add(id(current))
        current = getattr(current, "_pydit_value")

    return False


def _unwrap_proxy(value: Any) -> Any:
    """Unwrap nested DependencyProxy instances and guard against unresolved cycles."""
    seen: set[int] = set()
    while isinstance(value, DependencyProxy):
        if id(value) in seen:
            raise CircularFactoryDependencyException("<cyclic proxy>")
        seen.add(id(value))
        value = getattr(value, "_pydit_value")
    if isinstance(value, UnresolvedDependency):
        raise CircularFactoryDependencyException(value.dependency_name)
    return value


def _unwrap_proxies(
    args: tuple[Any, ...], kwargs: dict[str, Any]
) -> tuple[list[Any], dict[str, Any]]:
    new_args = [_unwrap_proxy(arg) for arg in args]
    new_kwargs = {key: _unwrap_proxy(val) for key, val in kwargs.items()}
    return new_args, new_kwargs


class _InjectedCallSpec(NamedTuple):
    signature: inspect.Signature
    bindings: tuple[tuple[str, Any], ...]
    posonly_names: frozenset[str]
    var_kw_name: str | None


def _get_injected_call_spec(
    fn: Callable[..., Any], injected_args: Sequence[Any]
) -> _InjectedCallSpec | None:
    """Precompute signature metadata and bindings for an injected function."""
    if not injected_args:
        return None

    sig = get_signature_safe(fn)
    injected_param_names: list[str] = []
    posonly_names: set[str] = set()
    var_kw_name: str | None = None

    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            var_kw_name = param.name
            continue
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            continue
        if param.kind == inspect.Parameter.POSITIONAL_ONLY:
            posonly_names.add(param.name)
        if is_dependency_parameter(param):
            injected_param_names.append(param.name)

    bindings = tuple(zip(injected_param_names, injected_args, strict=True))
    return _InjectedCallSpec(
        signature=sig,
        bindings=bindings,
        posonly_names=frozenset(posonly_names),
        var_kw_name=var_kw_name,
    )


def _bind_injected_call(
    spec: _InjectedCallSpec,
    call_args: tuple[Any, ...],
    call_kwargs: dict[str, Any],
) -> tuple[list[Any], dict[str, Any]]:
    """Bind caller arguments by parameter name and fill missing injected defaults."""
    has_posonly_var_kw = (
        spec.var_kw_name is not None
        and bool(spec.posonly_names)
        and any(key in spec.posonly_names for key in call_kwargs)
    )
    bind_kwargs = (
        {
            key: val
            for key, val in call_kwargs.items()
            if key not in spec.posonly_names
        }
        if has_posonly_var_kw
        else call_kwargs
    )

    bound = spec.signature.bind(*call_args, **bind_kwargs)
    for param_name, injected_value in spec.bindings:
        if param_name not in bound.arguments:
            bound.arguments[param_name] = injected_value
    bound.apply_defaults()

    if has_posonly_var_kw and spec.var_kw_name is not None:
        existing_var_kw = cast(dict[str, Any], bound.arguments[spec.var_kw_name])
        bound.arguments[spec.var_kw_name] = {
            key: val
            for key, val in call_kwargs.items()
            if key in spec.posonly_names or key in existing_var_kw
        }

    return _unwrap_proxies(bound.args, bound.kwargs)


def _is_coroutine_callable(fn: Callable[..., Any]) -> bool:
    """Return True for coroutine functions, partials, or async __call__ objects."""
    target: Any = fn
    while isinstance(target, functools.partial):
        target = target.func
    if inspect.iscoroutinefunction(target):
        return True
    if not inspect.isclass(target):
        return inspect.iscoroutinefunction(getattr(target, "__call__", None))
    return False


def _wrap_injected_function(
    fn: Callable[..., Any], injected_args: Sequence[Any]
) -> Callable[..., Any]:
    spec = _get_injected_call_spec(fn, injected_args)

    def resolve_call_args(
        *call_args: Any, **call_kwargs: Any
    ) -> tuple[list[Any], dict[str, Any]]:
        if spec is None:
            return _unwrap_proxies(call_args, call_kwargs)
        return _bind_injected_call(spec, call_args, call_kwargs)

    if _is_coroutine_callable(fn):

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


def _invoke_factory(
    factory: Callable[..., Any], resolved_args: Sequence[Any]
) -> Any:
    """Invoke a factory callable, binding positional and keyword-only parameters."""
    call_args: list[Any] = []
    call_kwargs: dict[str, Any] = {}

    parameters = [
        param
        for param in get_signature_safe(factory).parameters.values()
        if param.kind
        not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]

    for param, arg in zip(parameters, resolved_args, strict=True):
        if param.kind == inspect.Parameter.KEYWORD_ONLY:
            call_kwargs[param.name] = arg
        else:
            call_args.append(arg)

    return factory(*call_args, **call_kwargs)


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

    def _register_dependency(self, value: Any, token: str | None = None) -> IDependency:
        with self._singleton_lock:
            resolved_token = self._registry.resolve_token(value, token)
            existing = self._registry.get_by_token(resolved_token)
            if existing is not None:
                self._singleton_instances.pop(self._get_singleton_key(existing), None)
            return self._registry.register(value, token=token)

    def _register_factory(
        self, factory: Callable[..., Any], token: str | None = None
    ) -> IDependency:
        with self._singleton_lock:
            resolved_token = self._registry.resolve_token(factory, token)
            existing = self._registry.get_by_token(resolved_token)
            dependency = self._registry.register_factory(factory, token=token)
            if existing is not None:
                self._singleton_instances.pop(self._get_singleton_key(existing), None)
            return dependency

    def add_dependency(self, value: Any, token: str | None = None) -> None:
        """Register a dependency and invalidate any previously cached singleton."""
        self._register_dependency(value, token=token)

    def add_factory(
        self, factory: Callable[..., Any], token: str | None = None
    ) -> None:
        """Register a factory callable and invalidate any cached singleton."""
        self._register_factory(factory, token=token)

    def scan(
        self,
        *packages: str | ModuleType,
        exclude: Iterable[str] | str | None = None,
        tags: Iterable[str] | str | None = None,
    ) -> list[IDependency]:
        """Discover and register @injectable and @injectable_factory targets from packages."""
        registered: list[IDependency] = []

        with suppress_default_registration():
            discovered = scan_packages(packages, exclude=exclude, tags=tags)
            for target, meta in discovered:
                if meta.is_factory:
                    dependency = self._register_factory(target, token=meta.token)
                else:
                    dependency = self._register_dependency(target, token=meta.token)

                self._dep_resolver.logger.debug(
                    f"Scanned and registered dependency '{dependency.token}' "
                    f"(factory={meta.is_factory})."
                )
                registered.append(dependency)

        return registered

    @overload
    def factory(self, fn: F, *, token: str | None = None) -> F:
        pass

    @overload
    def factory(self, *, token: str | None = None) -> Callable[[F], F]:
        pass

    def factory(self, fn: Any = _MISSING, *, token: str | None = None) -> Any:
        """Register or decorate a factory callable bound to this container."""
        if fn is _MISSING:

            def decorator(target: F) -> F:
                self.add_factory(target, token=token)
                return target

            return decorator

        self.add_factory(fn, token=token)
        return fn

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
        _func: Callable[..., R]
        _inject_type: type[R] | Callable[..., Any] | None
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
            self._func = func
            self._token = token
            self._get_value_fn = get_value_fn
            self._singleton = singleton
            self._attr_name = func.__name__

            raw_annotations = get_raw_annotations(func)
            if "return" not in raw_annotations:
                raise MissingPropertyTypeException

            # With a truthy token, lookup ignores type_; skip evaluating return annotation.
            if self._token:
                self._inject_type = None
                return

            try:
                resolved = _resolve_property_return_type(
                    func, raw_annotations["return"]
                )
            except (NameError, AttributeError):
                self._inject_type = _UNRESOLVED_TYPE
                return

            self._inject_type = cast(type[R], resolved)

        def _resolve_inject_type(self) -> type[R] | Callable[..., Any] | None:
            if self._inject_type is not _UNRESOLVED_TYPE:
                return self._inject_type

            raw_annotations = get_raw_annotations(self._func)
            if "return" not in raw_annotations:
                raise MissingPropertyTypeException

            resolved = _resolve_property_return_type(
                self._func, raw_annotations["return"]
            )
            self._inject_type = cast(type[R], resolved)
            return self._inject_type

        def __set_name__(self, owner: Any, name: str) -> None:
            self._attr_name = name

        def _resolve_value(self) -> R:
            return self._get_value_fn(
                type_=self._resolve_inject_type(),
                token=self._token,
                singleton=self._singleton,
            )

        def _get_instance_cache(self, instance: Any) -> dict[str, Any] | None:
            return getattr(instance, "__dict__", None)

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
        if dependency.is_factory:
            return ("factory", dependency.token)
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
        if singleton:
            with self._singleton_lock:
                dependency = self._dep_resolver.lookup(type_, token)
                singleton_key = self._get_singleton_key(dependency)
                if singleton_key in self._singleton_instances:
                    return cast(R, self._singleton_instances[singleton_key])

                resolver_response = self._dep_resolver.resolve_dependency(
                    dependency, singleton=True
                )
                return cast(
                    R,
                    self._resolve_non_cached(
                        dependency, resolver_response, True, singleton_key
                    ),
                )

        resolver_response = self._dep_resolver.resolve(
            type_, token, singleton=False
        )
        dependency = resolver_response[0][0]
        singleton_key = self._get_singleton_key(dependency)
        return cast(
            R,
            self._resolve_non_cached(
                dependency, resolver_response, False, singleton_key
            ),
        )

    def _resolve_non_cached(
        self,
        dependency: IDependency,
        resolver_response: DependencyMapping,
        singleton: bool,
        singleton_key: Any,
    ) -> Any:
        if not callable(dependency.value):
            result = dependency.value
            if singleton:
                self._singleton_instances[singleton_key] = result
            return result

        return self._instantiate_type(resolver_response)[0]

    def _instantiate_type(
        self,
        resolver_response: DependencyMapping,
        solved_klasses: dict[Any, Any] | None = None,
    ) -> list[Any]:
        active_solved: dict[Any, Any] = (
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
        solved_klasses: dict[Any, Any],
    ) -> Any:
        if not callable(dependency.value):
            return dependency.value

        cache_key = self._get_singleton_key(dependency)

        if is_singleton:
            with self._singleton_lock:
                if cache_key in self._singleton_instances:
                    return self._singleton_instances[cache_key]
                if cache_key in solved_klasses:
                    return solved_klasses[cache_key]
                return self._build_and_populate(
                    dependency, parameters, solved_klasses, cache_key
                )

        if cache_key in solved_klasses:
            return solved_klasses[cache_key]

        return self._build_and_populate(dependency, parameters, solved_klasses)

    def _build_and_populate(
        self,
        dependency: IDependency,
        parameters: DependencyMapping,
        solved_klasses: dict[Any, Any],
        singleton_key: Any = None,
    ) -> Any:
        if dependency.is_factory:
            return self._build_factory(
                dependency, parameters, solved_klasses, singleton_key
            )
        return self._build_class_or_function(
            dependency, parameters, solved_klasses, singleton_key
        )

    def _build_factory(
        self,
        dependency: IDependency,
        parameters: DependencyMapping,
        solved_klasses: dict[Any, Any],
        singleton_key: Any = None,
    ) -> Any:
        cache_key = self._get_singleton_key(dependency)
        placeholder = DependencyProxy(UnresolvedDependency(dependency.token))
        solved_klasses[cache_key] = placeholder

        try:
            solved_params = (
                self._instantiate_type(parameters, solved_klasses)
                if parameters
                else []
            )
            solved = _invoke_factory(dependency.value, solved_params)
            if _creates_proxy_cycle(placeholder, solved):
                raise CircularFactoryDependencyException(dependency.token)
            setattr(placeholder, "_pydit_value", solved)
            if singleton_key is not None:
                self._singleton_instances[singleton_key] = solved
            return solved
        finally:
            solved_klasses.pop(cache_key, None)

    def _build_class_or_function(
        self,
        dependency: IDependency,
        parameters: DependencyMapping,
        solved_klasses: dict[Any, Any],
        singleton_key: Any = None,
    ) -> Any:
        cache_key = self._get_singleton_key(dependency)
        proxies: list[DependencyProxy] = [
            DependencyProxy(UnresolvedDependency(param_dep.token))
            for param_dep, _, _ in parameters
        ]

        if inspect.isclass(dependency.value):
            solved = dependency.value(*proxies)
        else:
            solved = _wrap_injected_function(dependency.value, proxies)

        solved_klasses[cache_key] = solved

        try:
            if parameters:
                solved_params = self._instantiate_type(parameters, solved_klasses)
                for proxy, real in zip(proxies, solved_params):
                    if _creates_proxy_cycle(proxy, real):
                        raise CircularFactoryDependencyException(dependency.token)
                    setattr(proxy, "_pydit_value", real)
            if singleton_key is not None:
                self._singleton_instances[singleton_key] = solved
        finally:
            solved_klasses.pop(cache_key, None)

        return solved
