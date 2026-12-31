from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from contextvars import ContextVar, Token
import functools
import inspect
import threading
from types import ModuleType, TracebackType
from typing import (
    Any,
    Callable,
    NamedTuple,
    Protocol,
    TypeVar,
    cast,
    overload,
)

from pydit.core.async_lock import PerKeyAsyncLock
from pydit.core.dependencies import is_dependency_parameter
from pydit.core.factories import (
    async_generator_factory_cm,
    generator_factory_cm,
    invoke_factory,
)
from pydit.core.lifetimes import (
    Lifetime,
    LifetimeLiteral,
    normalize_lifetime,
    resolve_call_site_lifetime,
    resolve_effective_lifetime,
)
from pydit.core.metadata import suppress_default_registration
from pydit.core.registry import DependencyRegistry
from pydit.core.resolver import (
    DependencyResolver,
    PlanContext,
    ResolvedNode,
    node_graph_has_async,
)
from pydit.core.scanner import scan_packages
from pydit.core.scope import AsyncScope, BaseScope, Scope
from pydit.core.teardown import TeardownEntry, TeardownStack
from pydit.exceptions.async_dependency_in_sync_context import (
    AsyncDependencyInSyncContextException,
)
from pydit.exceptions.circular_factory_dependency import (
    CircularFactoryDependencyException,
)
from pydit.exceptions.invalid_factory import InvalidFactoryException
from pydit.exceptions.lifetime_conflict import LifetimeConflictException
from pydit.exceptions.missing_property_type import MissingPropertyTypeException
from pydit.exceptions.no_active_scope import NoActiveScopeException
from pydit.exceptions.scope_closed import ScopeClosedException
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
        lifetime: Lifetime | LifetimeLiteral | None = None,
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


class PyDit:
    """Isolated dependency injection container."""

    def __init__(self, logger: LoggerInterface | None = None) -> None:
        self._registry = DependencyRegistry()
        self._dep_resolver = DependencyResolver(self._registry, logger=logger)
        self._singleton_instances: dict[Any, Any] = {}
        self._async_singleton_keys: set[Any] = set()
        self._singleton_lock = threading.RLock()
        self._async_singleton_locks = PerKeyAsyncLock()
        self._teardown_stack = TeardownStack()
        self._current_scope: ContextVar[BaseScope | None] = ContextVar(
            f"pydit_current_scope_{id(self)}", default=None
        )

    def __enter__(self) -> "PyDit":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        return self._close_singletons(exc_type, exc_val, exc_tb)

    async def __aenter__(self) -> "PyDit":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        return await self._aclose_singletons(exc_type, exc_val, exc_tb)

    def scope(
        self, overrides: Mapping[type[Any] | str, Any] | None = None
    ) -> Scope:
        """Create a new isolated scope bound to this container instance."""
        return Scope(self, overrides=overrides)

    def async_scope(
        self, overrides: Mapping[type[Any] | str, Any] | None = None
    ) -> AsyncScope:
        """Create a new isolated async scope bound to this container instance."""
        return AsyncScope(self, overrides=overrides)

    def close(self) -> None:
        """Execute singleton teardowns in LIFO order and clear cached singletons."""
        self._close_singletons(None, None, None)

    async def aclose(self) -> None:
        """Execute sync and async singleton teardowns in LIFO order and clear cache."""
        await self._aclose_singletons(None, None, None)

    def _close_singletons(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        with self._singleton_lock:
            if self._teardown_stack.has_async_entries():
                raise AsyncDependencyInSyncContextException(
                    "Cannot synchronously close container with pending async teardown resources. "
                    "Use 'await container.aclose()' instead."
                )
            try:
                return self._teardown_stack.close(exc_type, exc_val, exc_tb)
            finally:
                self._singleton_instances.clear()
                self._async_singleton_keys.clear()

    async def _aclose_singletons(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        try:
            return await self._teardown_stack.aclose(exc_type, exc_val, exc_tb)
        finally:
            with self._singleton_lock:
                if len(self._teardown_stack) == 0:
                    self._singleton_instances.clear()
                    self._async_singleton_keys.clear()

    def disable_logging(self) -> None:
        """Disable logging for this container instance only."""
        self._dep_resolver.logger = NoOpLogger()

    def clear(self) -> None:
        """Close pending teardowns, then clear registry and cached singletons."""
        with self._singleton_lock:
            if self._teardown_stack.has_async_entries():
                raise AsyncDependencyInSyncContextException(
                    "Cannot synchronously clear container with pending async teardown resources. "
                    "Call 'await container.aclose()' before 'container.clear()'."
                )
            try:
                self._teardown_stack.close()
            finally:
                self._registry.clear()
                self._singleton_instances.clear()
                self._async_singleton_keys.clear()

    def _register_dependency(
        self,
        value: Any,
        token: str | None = None,
        *,
        lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
    ) -> IDependency:
        normalized_lifetime = normalize_lifetime(lifetime)
        if normalized_lifetime is Lifetime.SCOPED and not callable(value):
            raise LifetimeConflictException(
                "Non-callable instances cannot be registered with lifetime='scoped'."
            )
        with self._singleton_lock:
            resolved_token = self._registry.resolve_token(value, token)
            existing = self._registry.get_by_token(resolved_token)
            if existing is not None:
                singleton_key = self._get_singleton_key(existing)
                self._singleton_instances.pop(singleton_key, None)
                self._async_singleton_keys.discard(singleton_key)
            return self._registry.register(
                value, token=token, lifetime=normalized_lifetime
            )

    def _register_factory(
        self,
        factory: Callable[..., Any],
        token: str | None = None,
        *,
        lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
    ) -> IDependency:
        normalized_lifetime = normalize_lifetime(lifetime)
        with self._singleton_lock:
            resolved_token = self._registry.resolve_token(factory, token)
            existing = self._registry.get_by_token(resolved_token)
            dependency = self._registry.register_factory(
                factory, token=token, lifetime=normalized_lifetime
            )
            if existing is not None:
                singleton_key = self._get_singleton_key(existing)
                self._singleton_instances.pop(singleton_key, None)
                self._async_singleton_keys.discard(singleton_key)
            return dependency

    def add_dependency(
        self,
        value: Any,
        token: str | None = None,
        *,
        lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
    ) -> None:
        """Register a dependency and invalidate any previously cached singleton."""
        self._register_dependency(value, token=token, lifetime=lifetime)

    def add_factory(
        self,
        factory: Callable[..., Any],
        token: str | None = None,
        *,
        lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
    ) -> None:
        """Register a factory callable and invalidate any cached singleton."""
        self._register_factory(factory, token=token, lifetime=lifetime)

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
                    dependency = self._register_factory(
                        target, token=meta.token, lifetime=meta.lifetime
                    )
                else:
                    dependency = self._register_dependency(
                        target, token=meta.token, lifetime=meta.lifetime
                    )

                self._dep_resolver.logger.debug(
                    f"Scanned and registered dependency '{dependency.token}' "
                    f"(factory={meta.is_factory}, lifetime={meta.lifetime})."
                )
                registered.append(dependency)

        return registered

    @overload
    def factory(
        self,
        fn: F,
        *,
        token: str | None = None,
        lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
    ) -> F:
        pass

    @overload
    def factory(
        self,
        *,
        token: str | None = None,
        lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
    ) -> Callable[[F], F]:
        pass

    def factory(
        self,
        fn: Any = _MISSING,
        *,
        token: str | None = None,
        lifetime: Lifetime | LifetimeLiteral = Lifetime.TRANSIENT,
    ) -> Any:
        """Register or decorate a factory callable bound to this container."""
        if fn is _MISSING:

            def decorator(target: F) -> F:
                self.add_factory(target, token=token, lifetime=lifetime)
                return target

            return decorator

        self.add_factory(fn, token=token, lifetime=lifetime)
        return fn

    def inject(
        self,
        *,
        token: str | None = None,
        singleton: bool = False,
        lifetime: Lifetime | LifetimeLiteral | None = None,
    ) -> Callable[[Callable[..., R]], DependencyPropertyType[R]]:
        """Decorate a method as a lazily injected property bound to this container."""
        resolved_lifetime = resolve_call_site_lifetime(lifetime, singleton)

        def decorator(func: Callable[..., R]) -> DependencyPropertyType[R]:
            return self.DependencyProperty(
                func=func,
                token=token,
                get_value_fn=self.get_value,
                singleton=resolved_lifetime is Lifetime.SINGLETON,
                lifetime=resolved_lifetime,
                container=self,
            )

        return decorator

    class DependencyProperty(DependencyPropertyType[R]):
        _func: Callable[..., R]
        _inject_type: type[R] | Callable[..., Any] | None
        _token: str | None = None
        _get_value_fn: GetInstanceFnType[R]
        _singleton: bool = False
        _lifetime: Lifetime | None = None
        _container: "PyDit | None" = None
        _attr_name: str

        def __init__(
            self,
            *,
            func: Callable[..., R],
            token: str | None = None,
            get_value_fn: GetInstanceFnType[R],
            singleton: bool = False,
            lifetime: Lifetime | LifetimeLiteral | None = None,
            container: "PyDit | None" = None,
        ) -> None:
            resolved_lifetime = resolve_call_site_lifetime(lifetime, singleton)
            self._func = func
            self._token = token
            self._get_value_fn = get_value_fn
            self._singleton = resolved_lifetime is Lifetime.SINGLETON
            self._lifetime = resolved_lifetime
            self._container = container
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

        def _resolve_value_with_scope_info(self) -> tuple[R, bool]:
            inject_type = self._resolve_inject_type()
            if self._container is not None:
                return cast(
                    tuple[R, bool],
                    self._container._get_value_in_scope(
                        type_=inject_type,
                        token=self._token,
                        singleton=self._singleton,
                        lifetime=self._lifetime,
                        target_scope=None,
                        return_scope_info=True,
                    ),
                )
            return (
                self._get_value_fn(
                    type_=inject_type,
                    token=self._token,
                    singleton=self._singleton,
                    lifetime=self._lifetime,
                ),
                False,
            )

        def _check_active_override(self) -> tuple[bool, Any]:
            if self._container is None:
                return False, None
            active_scope = self._container._current_scope.get()
            if active_scope is None:
                return False, None
            if active_scope.is_closed:
                raise ScopeClosedException()
            inject_type = self._resolve_inject_type()
            found, override_value = active_scope.lookup_override(
                type_=inject_type, token=self._token
            )
            if found and self._lifetime is not None:
                self._container._validate_override_lifetime(
                    inject_type, self._token, self._lifetime
                )
            return found, override_value

        def _get_instance_cache(self, instance: Any) -> dict[str, Any] | None:
            return getattr(instance, "__dict__", None)

        def __get__(self, instance: Any, obj: Any = None) -> R:
            if instance is None:
                return cast(R, self)

            has_override, override_value = self._check_active_override()
            if has_override:
                return cast(R, override_value)

            cache = self._get_instance_cache(instance)
            if cache is not None and self._attr_name in cache:
                return cast(R, cache[self._attr_name])

            resolved, touched_scope = self._resolve_value_with_scope_info()
            if cache is not None and not touched_scope:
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

    def _get_scoped_key(self, dependency: IDependency) -> Any:
        kind = "factory" if dependency.is_factory else "dep"
        return (kind, dependency.token)

    def get_value(
        self,
        type_: type[R] | Callable[..., Any] | None = None,
        token: str | None = None,
        singleton: bool = False,
        lifetime: Lifetime | LifetimeLiteral | None = None,
    ) -> R:
        """Resolve and instantiate a dependency from this container."""
        return self._get_value_in_scope(
            type_=type_,
            token=token,
            singleton=singleton,
            lifetime=lifetime,
            target_scope=None,
        )

    async def aget_value(
        self,
        type_: type[R] | Callable[..., Any] | None = None,
        token: str | None = None,
        singleton: bool = False,
        lifetime: Lifetime | LifetimeLiteral | None = None,
    ) -> R:
        """Asynchronously resolve and instantiate a dependency from this container."""
        return cast(
            R,
            await self._aget_value_in_scope(
                type_=type_,
                token=token,
                singleton=singleton,
                lifetime=lifetime,
                target_scope=None,
            ),
        )

    def _validate_override_lifetime(
        self,
        type_: Any,
        token: str | None,
        requested: Lifetime,
    ) -> None:
        self._dep_resolver.validate_override_lifetime(type_, token, requested)

    def _get_value_in_scope(
        self,
        *,
        type_: type[R] | Callable[..., Any] | None,
        token: str | None,
        singleton: bool,
        lifetime: Lifetime | LifetimeLiteral | None,
        target_scope: BaseScope | None,
        return_scope_info: bool = False,
    ) -> Any:
        requested = resolve_call_site_lifetime(lifetime, singleton)
        prev_scope = self._current_scope.get()
        active_scope = target_scope if target_scope is not None else prev_scope
        if active_scope is not None and active_scope.is_closed:
            raise ScopeClosedException()

        rebind_token: Token[BaseScope | None] | None = None
        if target_scope is not None and prev_scope is not target_scope:
            rebind_token = self._current_scope.set(target_scope)

        try:
            result, touched = self._resolve_root_value(
                type_=type_,
                token=token,
                requested=requested,
                active_scope=active_scope,
            )
            if return_scope_info:
                return result, touched
            return result
        finally:
            if rebind_token is not None:
                self._current_scope.reset(rebind_token)

    def _resolve_root_value(
        self,
        *,
        type_: Any,
        token: str | None,
        requested: Lifetime | None,
        active_scope: BaseScope | None,
    ) -> tuple[Any, bool]:
        if active_scope is not None:
            has_override, override_value = active_scope.lookup_override(
                type_, token
            )
            if has_override:
                if requested is not None:
                    self._validate_override_lifetime(type_, token, requested)
                return override_value, True

        dependency = self._dep_resolver.lookup(type_, token)
        if dependency.is_async:
            raise AsyncDependencyInSyncContextException(
                f"Cannot resolve async factory '{dependency.token}' in a synchronous context. "
                "Use 'await container.aget_value(...)' instead."
            )
        effective = resolve_effective_lifetime(dependency.lifetime, requested)
        if effective is Lifetime.SCOPED and not callable(dependency.value):
            raise LifetimeConflictException(
                f"Non-callable dependency '{dependency.token}' cannot have lifetime='scoped'."
            )

        if effective is Lifetime.SINGLETON:
            return self._resolve_root_singleton(
                dependency, requested, active_scope
            )
        if effective is Lifetime.SCOPED:
            return self._resolve_root_scoped(
                dependency, requested, active_scope
            )
        if dependency.is_generator and active_scope is None:
            raise NoActiveScopeException(
                f"Cannot resolve transient generator dependency '{dependency.token}' "
                "outside an active scope."
            )
        return self._build_root_plan(dependency, requested, active_scope)

    def _resolve_root_singleton(
        self,
        dependency: IDependency,
        requested: Lifetime | None,
        active_scope: BaseScope | None,
    ) -> tuple[Any, bool]:
        with self._singleton_lock:
            singleton_key = self._get_singleton_key(dependency)
            if singleton_key in self._async_singleton_keys:
                raise AsyncDependencyInSyncContextException(
                    f"Cannot resolve async singleton '{dependency.token}' "
                    "in a synchronous context. Use 'await container.aget_value(...)' instead."
                )
            if singleton_key in self._singleton_instances:
                return self._singleton_instances[singleton_key], False
            value, _ = self._build_root_plan(
                dependency, requested, active_scope
            )
            return value, False

    def _resolve_root_scoped(
        self,
        dependency: IDependency,
        requested: Lifetime | None,
        active_scope: BaseScope | None,
    ) -> tuple[Any, bool]:
        if active_scope is None:
            raise NoActiveScopeException(
                f"Cannot resolve scoped dependency '{dependency.token}' "
                "outside an active scope."
            )
        scoped_key = self._get_scoped_key(dependency)
        with active_scope._lock:
            if active_scope._has_async_cached_key(scoped_key):
                raise AsyncDependencyInSyncContextException(
                    f"Cannot resolve async scoped dependency '{dependency.token}' "
                    "in a synchronous context. Use 'await container.aget_value(...)' instead."
                )
            found, cached = active_scope._get_cached(scoped_key)
            if found:
                return cached, True
            return self._build_root_plan(dependency, requested, active_scope)

    def _build_root_plan(
        self,
        dependency: IDependency,
        requested: Lifetime | None,
        active_scope: BaseScope | None,
    ) -> tuple[Any, bool]:
        plan_ctx = PlanContext(
            override_lookup=(
                active_scope.lookup_override
                if active_scope is not None
                else None
            ),
            has_scope=active_scope is not None,
            in_singleton=False,
            allow_async=False,
            scope_supports_async_teardown=(
                active_scope.supports_async_teardown
                if active_scope is not None
                else False
            ),
        )
        self._dep_resolver.resolve_dependency(
            dependency,
            requested_lifetime=requested,
            plan_context=plan_ctx,
        )
        assert plan_ctx.root_node is not None
        value = self._instantiate_node(plan_ctx.root_node, active_scope, {})
        return value, plan_ctx.touched_scope

    def _instantiate_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        if node.is_override or node.is_common_default:
            return node.dependency.value

        if not callable(node.dependency.value):
            if node.effective_lifetime is Lifetime.SINGLETON:
                with self._singleton_lock:
                    key = self._get_singleton_key(node.dependency)
                    self._singleton_instances[key] = node.dependency.value
            return node.dependency.value

        if node.effective_lifetime is Lifetime.SINGLETON:
            return self._instantiate_singleton_node(
                node, active_scope, solved_klasses
            )
        if node.effective_lifetime is Lifetime.SCOPED:
            return self._instantiate_scoped_node(
                node, active_scope, solved_klasses, pending_singleton_teardowns
            )
        return self._instantiate_transient_node(
            node, active_scope, solved_klasses, pending_singleton_teardowns
        )

    def _instantiate_singleton_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
    ) -> Any:
        singleton_key = self._get_singleton_key(node.dependency)
        scoped_key = self._get_scoped_key(node.dependency)
        with self._singleton_lock:
            if singleton_key in self._async_singleton_keys:
                raise AsyncDependencyInSyncContextException(
                    f"Cannot resolve async singleton '{node.dependency.token}' "
                    "in a synchronous context. Use 'await container.aget_value(...)' instead."
                )
            if singleton_key in self._singleton_instances:
                return self._singleton_instances[singleton_key]
            if scoped_key in solved_klasses:
                return solved_klasses[scoped_key]
            owned_teardowns: list[TeardownEntry] = []
            try:
                return self._build_and_populate_node(
                    node,
                    active_scope,
                    solved_klasses,
                    singleton_key=singleton_key,
                    cache_scope=None,
                    pending_singleton_teardowns=owned_teardowns,
                )
            except BaseException as exc:
                self._teardown_stack.remove_and_close(
                    owned_teardowns, type(exc), exc, exc.__traceback__
                )
                raise

    def _instantiate_scoped_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        if active_scope is None:
            raise NoActiveScopeException(
                f"Cannot resolve scoped dependency '{node.dependency.token}' "
                "outside an active scope."
            )
        scoped_key = self._get_scoped_key(node.dependency)
        with active_scope._lock:
            if active_scope._has_async_cached_key(scoped_key):
                raise AsyncDependencyInSyncContextException(
                    f"Cannot resolve async scoped dependency '{node.dependency.token}' "
                    "in a synchronous context. Use 'await container.aget_value(...)' instead."
                )
            found, cached = active_scope._get_cached(scoped_key)
            if found:
                return cached
            if scoped_key in solved_klasses:
                return solved_klasses[scoped_key]
            return self._build_and_populate_node(
                node,
                active_scope,
                solved_klasses,
                singleton_key=None,
                cache_scope=active_scope,
                pending_singleton_teardowns=pending_singleton_teardowns,
            )

    def _instantiate_transient_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        scoped_key = self._get_scoped_key(node.dependency)
        if scoped_key in solved_klasses:
            return solved_klasses[scoped_key]
        return self._build_and_populate_node(
            node,
            active_scope,
            solved_klasses,
            singleton_key=None,
            cache_scope=None,
            pending_singleton_teardowns=pending_singleton_teardowns,
        )

    def _build_and_populate_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        *,
        singleton_key: Any,
        cache_scope: BaseScope | None,
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        if node.dependency.is_factory:
            return self._build_factory_node(
                node,
                active_scope,
                solved_klasses,
                singleton_key=singleton_key,
                cache_scope=cache_scope,
                pending_singleton_teardowns=pending_singleton_teardowns,
            )
        return self._build_class_or_function_node(
            node,
            active_scope,
            solved_klasses,
            singleton_key=singleton_key,
            cache_scope=cache_scope,
            pending_singleton_teardowns=pending_singleton_teardowns,
        )

    def _register_factory_teardown(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        cm: AbstractContextManager[Any],
        pending_singleton_teardowns: list[TeardownEntry] | None,
    ) -> None:
        try:
            if node.effective_lifetime is Lifetime.SINGLETON or node.in_singleton:
                entry = self._teardown_stack.push_sync(cm)
                if (
                    node.effective_lifetime is Lifetime.TRANSIENT
                    and node.in_singleton
                    and pending_singleton_teardowns is not None
                ):
                    pending_singleton_teardowns.append(entry)
                return
            if not isinstance(active_scope, (Scope, AsyncScope)):
                raise NoActiveScopeException(
                    f"Cannot register teardown for '{node.dependency.token}' "
                    "outside an active scope."
                )
            active_scope._register_teardown(cm)
        except BaseException as exc:
            cm.__exit__(type(exc), exc, exc.__traceback__)
            raise

    def _build_factory_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        *,
        singleton_key: Any,
        cache_scope: BaseScope | None,
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        dependency = node.dependency
        scoped_key = self._get_scoped_key(dependency)
        placeholder = DependencyProxy(UnresolvedDependency(dependency.token))
        solved_klasses[scoped_key] = placeholder

        try:
            solved_params = [
                self._instantiate_node(
                    param,
                    active_scope,
                    solved_klasses,
                    pending_singleton_teardowns,
                )
                for param in node.parameters
            ]
            cm: AbstractContextManager[Any] | None = None
            if dependency.is_generator:
                cm = generator_factory_cm(dependency.value, solved_params)
                solved = cm.__enter__()
            else:
                solved = invoke_factory(dependency.value, solved_params)

            if _creates_proxy_cycle(placeholder, solved):
                cycle_exc = CircularFactoryDependencyException(dependency.token)
                if cm is not None:
                    cm.__exit__(
                        type(cycle_exc), cycle_exc, cycle_exc.__traceback__
                    )
                raise cycle_exc

            if cm is not None:
                self._register_factory_teardown(
                    node, active_scope, cm, pending_singleton_teardowns
                )

            setattr(placeholder, "_pydit_value", solved)
            if singleton_key is not None:
                self._singleton_instances[singleton_key] = solved
            if cache_scope is not None:
                cache_scope._set_cached(scoped_key, solved)
            return solved
        finally:
            solved_klasses.pop(scoped_key, None)

    def _build_class_or_function_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        *,
        singleton_key: Any,
        cache_scope: BaseScope | None,
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        dependency = node.dependency
        scoped_key = self._get_scoped_key(dependency)
        proxies: list[DependencyProxy] = [
            DependencyProxy(UnresolvedDependency(param.dependency.token))
            for param in node.parameters
        ]

        if inspect.isclass(dependency.value):
            solved = dependency.value(*proxies)
        else:
            solved = _wrap_injected_function(dependency.value, proxies)

        solved_klasses[scoped_key] = solved

        try:
            if node.parameters:
                solved_params = [
                    self._instantiate_node(
                        param,
                        active_scope,
                        solved_klasses,
                        pending_singleton_teardowns,
                    )
                    for param in node.parameters
                ]
                for proxy, real in zip(proxies, solved_params):
                    if _creates_proxy_cycle(proxy, real):
                        raise CircularFactoryDependencyException(
                            dependency.token
                        )
                    setattr(proxy, "_pydit_value", real)
            if singleton_key is not None:
                self._singleton_instances[singleton_key] = solved
            if cache_scope is not None:
                cache_scope._set_cached(scoped_key, solved)
        finally:
            solved_klasses.pop(scoped_key, None)

        return solved

    async def _aget_value_in_scope(
        self,
        *,
        type_: type[R] | Callable[..., Any] | None,
        token: str | None,
        singleton: bool,
        lifetime: Lifetime | LifetimeLiteral | None,
        target_scope: BaseScope | None,
        return_scope_info: bool = False,
    ) -> Any:
        requested = resolve_call_site_lifetime(lifetime, singleton)
        prev_scope = self._current_scope.get()
        active_scope = target_scope if target_scope is not None else prev_scope
        if active_scope is not None and active_scope.is_closed:
            raise ScopeClosedException()

        rebind_token: Token[BaseScope | None] | None = None
        if target_scope is not None and prev_scope is not target_scope:
            rebind_token = self._current_scope.set(target_scope)

        try:
            result, touched = await self._aresolve_root_value(
                type_=type_,
                token=token,
                requested=requested,
                active_scope=active_scope,
            )
            if return_scope_info:
                return result, touched
            return result
        finally:
            if rebind_token is not None:
                self._current_scope.reset(rebind_token)

    async def _aresolve_root_value(
        self,
        *,
        type_: Any,
        token: str | None,
        requested: Lifetime | None,
        active_scope: BaseScope | None,
    ) -> tuple[Any, bool]:
        if active_scope is not None:
            has_override, override_value = active_scope.lookup_override(
                type_, token
            )
            if has_override:
                if requested is not None:
                    self._validate_override_lifetime(type_, token, requested)
                return override_value, True

        dependency = self._dep_resolver.lookup(type_, token)
        effective = resolve_effective_lifetime(dependency.lifetime, requested)
        if effective is Lifetime.SCOPED and not callable(dependency.value):
            raise LifetimeConflictException(
                f"Non-callable dependency '{dependency.token}' cannot have lifetime='scoped'."
            )

        if effective is Lifetime.SINGLETON:
            return await self._aresolve_root_singleton(
                dependency, requested, active_scope
            )
        if effective is Lifetime.SCOPED:
            return await self._aresolve_root_scoped(
                dependency, requested, active_scope
            )
        if dependency.is_generator:
            if active_scope is None:
                raise NoActiveScopeException(
                    f"Cannot resolve transient generator dependency '{dependency.token}' "
                    "outside an active scope."
                )
            if dependency.is_async and not active_scope.supports_async_teardown:
                raise AsyncDependencyInSyncContextException(
                    f"Cannot resolve async generator factory '{dependency.token}' "
                    "inside a synchronous scope. Use 'async with container.async_scope():' instead."
                )
        return await self._abuild_root_plan(
            dependency, requested, active_scope
        )

    async def _aresolve_root_singleton(
        self,
        dependency: IDependency,
        requested: Lifetime | None,
        active_scope: BaseScope | None,
    ) -> tuple[Any, bool]:
        singleton_key = self._get_singleton_key(dependency)
        with self._singleton_lock:
            if singleton_key in self._singleton_instances:
                return self._singleton_instances[singleton_key], False
        value, _ = await self._abuild_root_plan(
            dependency, requested, active_scope
        )
        return value, False

    async def _aresolve_root_scoped(
        self,
        dependency: IDependency,
        requested: Lifetime | None,
        active_scope: BaseScope | None,
    ) -> tuple[Any, bool]:
        if active_scope is None:
            raise NoActiveScopeException(
                f"Cannot resolve scoped dependency '{dependency.token}' "
                "outside an active scope."
            )
        scoped_key = self._get_scoped_key(dependency)
        with active_scope._lock:
            found, cached = active_scope._get_cached(scoped_key)
            if found:
                return cached, True
        return await self._abuild_root_plan(
            dependency, requested, active_scope
        )

    async def _abuild_root_plan(
        self,
        dependency: IDependency,
        requested: Lifetime | None,
        active_scope: BaseScope | None,
    ) -> tuple[Any, bool]:
        plan_ctx = PlanContext(
            override_lookup=(
                active_scope.lookup_override
                if active_scope is not None
                else None
            ),
            has_scope=active_scope is not None,
            in_singleton=False,
            allow_async=True,
            scope_supports_async_teardown=(
                active_scope.supports_async_teardown
                if active_scope is not None
                else False
            ),
        )
        self._dep_resolver.resolve_dependency(
            dependency,
            requested_lifetime=requested,
            plan_context=plan_ctx,
        )
        assert plan_ctx.root_node is not None
        value = await self._ainstantiate_node(
            plan_ctx.root_node, active_scope, {}
        )
        return value, plan_ctx.touched_scope

    async def _ainstantiate_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        if node.is_override or node.is_common_default:
            return node.dependency.value

        if not callable(node.dependency.value):
            if node.effective_lifetime is Lifetime.SINGLETON:
                with self._singleton_lock:
                    key = self._get_singleton_key(node.dependency)
                    self._singleton_instances[key] = node.dependency.value
            return node.dependency.value

        if node.effective_lifetime is Lifetime.SINGLETON:
            return await self._ainstantiate_singleton_node(
                node, active_scope, solved_klasses
            )
        if node.effective_lifetime is Lifetime.SCOPED:
            return await self._ainstantiate_scoped_node(
                node, active_scope, solved_klasses, pending_singleton_teardowns
            )
        return await self._ainstantiate_transient_node(
            node, active_scope, solved_klasses, pending_singleton_teardowns
        )

    async def _ainstantiate_singleton_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
    ) -> Any:
        singleton_key = self._get_singleton_key(node.dependency)
        scoped_key = self._get_scoped_key(node.dependency)
        with self._singleton_lock:
            if singleton_key in self._singleton_instances:
                return self._singleton_instances[singleton_key]
        if scoped_key in solved_klasses:
            return solved_klasses[scoped_key]
        async with self._async_singleton_locks.acquire(singleton_key):
            with self._singleton_lock:
                if singleton_key in self._singleton_instances:
                    return self._singleton_instances[singleton_key]
            if scoped_key in solved_klasses:
                return solved_klasses[scoped_key]
            owned_teardowns: list[TeardownEntry] = []
            try:
                return await self._abuild_and_populate_node(
                    node,
                    active_scope,
                    solved_klasses,
                    singleton_key=singleton_key,
                    cache_scope=None,
                    pending_singleton_teardowns=owned_teardowns,
                )
            except BaseException as exc:
                await self._teardown_stack.aremove_and_close(
                    owned_teardowns, type(exc), exc, exc.__traceback__
                )
                raise

    async def _ainstantiate_scoped_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        if active_scope is None:
            raise NoActiveScopeException(
                f"Cannot resolve scoped dependency '{node.dependency.token}' "
                "outside an active scope."
            )
        scoped_key = self._get_scoped_key(node.dependency)
        with active_scope._lock:
            found, cached = active_scope._get_cached(scoped_key)
            if found:
                return cached
        if scoped_key in solved_klasses:
            return solved_klasses[scoped_key]
        async with active_scope._async_locks.acquire(scoped_key):
            with active_scope._lock:
                found, cached = active_scope._get_cached(scoped_key)
                if found:
                    return cached
            if scoped_key in solved_klasses:
                return solved_klasses[scoped_key]
            return await self._abuild_and_populate_node(
                node,
                active_scope,
                solved_klasses,
                singleton_key=None,
                cache_scope=active_scope,
                pending_singleton_teardowns=pending_singleton_teardowns,
            )

    async def _ainstantiate_transient_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        scoped_key = self._get_scoped_key(node.dependency)
        if scoped_key in solved_klasses:
            return solved_klasses[scoped_key]
        return await self._abuild_and_populate_node(
            node,
            active_scope,
            solved_klasses,
            singleton_key=None,
            cache_scope=None,
            pending_singleton_teardowns=pending_singleton_teardowns,
        )

    async def _abuild_and_populate_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        *,
        singleton_key: Any,
        cache_scope: BaseScope | None,
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        if node.dependency.is_factory:
            return await self._abuild_factory_node(
                node,
                active_scope,
                solved_klasses,
                singleton_key=singleton_key,
                cache_scope=cache_scope,
                pending_singleton_teardowns=pending_singleton_teardowns,
            )
        return await self._abuild_class_or_function_node(
            node,
            active_scope,
            solved_klasses,
            singleton_key=singleton_key,
            cache_scope=cache_scope,
            pending_singleton_teardowns=pending_singleton_teardowns,
        )

    async def _aclose_unregistered_factory_cm(
        self,
        *,
        cm: AbstractContextManager[Any] | None,
        acm: AbstractAsyncContextManager[Any] | None,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if acm is not None:
            await acm.__aexit__(exc_type, exc_val, exc_tb)
        elif cm is not None:
            cm.__exit__(exc_type, exc_val, exc_tb)

    async def _aregister_factory_teardown(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        *,
        cm: AbstractContextManager[Any] | None,
        acm: AbstractAsyncContextManager[Any] | None,
        pending_singleton_teardowns: list[TeardownEntry] | None,
        singleton_key: Any = None,
        singleton_value: Any = None,
        is_async_graph: bool = False,
    ) -> None:
        try:
            if node.effective_lifetime is Lifetime.SINGLETON or node.in_singleton:
                with self._singleton_lock:
                    if acm is not None:
                        entry = self._teardown_stack.push_async(acm)
                    else:
                        assert cm is not None
                        entry = self._teardown_stack.push_sync(cm)
                    if singleton_key is not None:
                        self._singleton_instances[singleton_key] = singleton_value
                        if is_async_graph:
                            self._async_singleton_keys.add(singleton_key)
                    if (
                        node.effective_lifetime is Lifetime.TRANSIENT
                        and node.in_singleton
                        and pending_singleton_teardowns is not None
                    ):
                        pending_singleton_teardowns.append(entry)
                return
            if acm is not None:
                if not isinstance(active_scope, AsyncScope):
                    raise AsyncDependencyInSyncContextException(
                        f"Cannot register async teardown for '{node.dependency.token}' "
                        "inside a synchronous scope. Use 'async with container.async_scope():' instead."
                    )
                active_scope._register_async_teardown(acm)
                return
            assert cm is not None
            if not isinstance(active_scope, (Scope, AsyncScope)):
                raise NoActiveScopeException(
                    f"Cannot register teardown for '{node.dependency.token}' "
                    "outside an active scope."
                )
            active_scope._register_teardown(cm)
        except BaseException as exc:
            await self._aclose_unregistered_factory_cm(
                cm=cm,
                acm=acm,
                exc_type=type(exc),
                exc_val=exc,
                exc_tb=exc.__traceback__,
            )
            raise

    async def _aregister_scoped_teardown_and_cache(
        self,
        *,
        cache_scope: BaseScope,
        scoped_key: Any,
        solved: Any,
        cm: AbstractContextManager[Any] | None,
        acm: AbstractAsyncContextManager[Any] | None,
        is_async_graph: bool,
        token: str,
    ) -> None:
        try:
            if isinstance(cache_scope, AsyncScope):
                cache_scope._register_teardown_and_cache(
                    scoped_key,
                    solved,
                    cm=cm,
                    acm=acm,
                    is_async_graph=is_async_graph,
                )
                return
            if acm is not None:
                raise AsyncDependencyInSyncContextException(
                    f"Cannot register async teardown for '{token}' "
                    "inside a synchronous scope. Use 'async with container.async_scope():' instead."
                )
            assert isinstance(cache_scope, Scope)
            cache_scope._register_teardown_and_cache(
                scoped_key,
                solved,
                cm=cm,
                is_async_graph=is_async_graph,
            )
        except BaseException as exc:
            await self._aclose_unregistered_factory_cm(
                cm=cm,
                acm=acm,
                exc_type=type(exc),
                exc_val=exc,
                exc_tb=exc.__traceback__,
            )
            raise

    async def _ainvoke_factory_async(
        self,
        dependency: IDependency,
        solved_params: list[Any],
    ) -> tuple[
        Any,
        AbstractContextManager[Any] | None,
        AbstractAsyncContextManager[Any] | None,
    ]:
        if dependency.is_async and dependency.is_generator:
            acm = async_generator_factory_cm(dependency.value, solved_params)
            solved = await acm.__aenter__()
            return solved, None, acm
        if dependency.is_async:
            coro = invoke_factory(dependency.value, solved_params)
            if not inspect.isawaitable(coro):
                raise InvalidFactoryException(
                    "Async factory did not return an awaitable."
                )
            return await coro, None, None
        if dependency.is_generator:
            cm = generator_factory_cm(dependency.value, solved_params)
            solved = cm.__enter__()
            return solved, cm, None
        return invoke_factory(dependency.value, solved_params), None, None

    async def _abuild_factory_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        *,
        singleton_key: Any,
        cache_scope: BaseScope | None,
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        dependency = node.dependency
        scoped_key = self._get_scoped_key(dependency)
        placeholder = DependencyProxy(UnresolvedDependency(dependency.token))
        solved_klasses[scoped_key] = placeholder

        try:
            solved_params: list[Any] = []
            for param in node.parameters:
                solved_params.append(
                    await self._ainstantiate_node(
                        param,
                        active_scope,
                        solved_klasses,
                        pending_singleton_teardowns,
                    )
                )

            solved, cm, acm = await self._ainvoke_factory_async(
                dependency, solved_params
            )

            if _creates_proxy_cycle(placeholder, solved):
                cycle_exc = CircularFactoryDependencyException(dependency.token)
                await self._aclose_unregistered_factory_cm(
                    cm=cm,
                    acm=acm,
                    exc_type=type(cycle_exc),
                    exc_val=cycle_exc,
                    exc_tb=cycle_exc.__traceback__,
                )
                raise cycle_exc

            is_async_graph = node_graph_has_async(node)
            if (
                cache_scope is not None
                and node.effective_lifetime is Lifetime.SCOPED
            ):
                await self._aregister_scoped_teardown_and_cache(
                    cache_scope=cache_scope,
                    scoped_key=scoped_key,
                    solved=solved,
                    cm=cm,
                    acm=acm,
                    is_async_graph=is_async_graph,
                    token=dependency.token,
                )
            else:
                if cm is not None or acm is not None:
                    await self._aregister_factory_teardown(
                        node,
                        active_scope,
                        cm=cm,
                        acm=acm,
                        pending_singleton_teardowns=pending_singleton_teardowns,
                        singleton_key=singleton_key,
                        singleton_value=solved,
                        is_async_graph=is_async_graph,
                    )
                elif singleton_key is not None:
                    with self._singleton_lock:
                        self._singleton_instances[singleton_key] = solved
                        if is_async_graph:
                            self._async_singleton_keys.add(singleton_key)

            setattr(placeholder, "_pydit_value", solved)
            return solved
        finally:
            solved_klasses.pop(scoped_key, None)

    async def _abuild_class_or_function_node(
        self,
        node: ResolvedNode,
        active_scope: BaseScope | None,
        solved_klasses: dict[Any, Any],
        *,
        singleton_key: Any,
        cache_scope: BaseScope | None,
        pending_singleton_teardowns: list[TeardownEntry] | None = None,
    ) -> Any:
        dependency = node.dependency
        scoped_key = self._get_scoped_key(dependency)
        proxies: list[DependencyProxy] = [
            DependencyProxy(UnresolvedDependency(param.dependency.token))
            for param in node.parameters
        ]

        if inspect.isclass(dependency.value):
            solved = dependency.value(*proxies)
        else:
            solved = _wrap_injected_function(dependency.value, proxies)

        solved_klasses[scoped_key] = solved

        try:
            if node.parameters:
                solved_params: list[Any] = []
                for param in node.parameters:
                    solved_params.append(
                        await self._ainstantiate_node(
                            param,
                            active_scope,
                            solved_klasses,
                            pending_singleton_teardowns,
                        )
                    )
                for proxy, real in zip(proxies, solved_params):
                    if _creates_proxy_cycle(proxy, real):
                        raise CircularFactoryDependencyException(
                            dependency.token
                        )
                    setattr(proxy, "_pydit_value", real)
            is_async_graph = node_graph_has_async(node)
            if singleton_key is not None:
                with self._singleton_lock:
                    self._singleton_instances[singleton_key] = solved
                    if is_async_graph:
                        self._async_singleton_keys.add(singleton_key)
            if cache_scope is not None:
                cache_scope._set_cached(
                    scoped_key, solved, is_async_graph=is_async_graph
                )
        finally:
            solved_klasses.pop(scoped_key, None)

        return solved
