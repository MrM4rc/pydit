from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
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

from pydit.core.dependencies import is_dependency_parameter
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
)
from pydit.core.scanner import scan_packages
from pydit.core.scope import Scope
from pydit.core.teardown import TeardownEntry, TeardownStack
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


def _advance_generator_after_normal_exit(gen: Any) -> None:
    try:
        next(gen)
    except StopIteration:
        return
    raise InvalidFactoryException("Generator factory must yield exactly once.")


def _throw_into_generator(gen: Any, exc: BaseException) -> None:
    try:
        gen.throw(exc)
    except StopIteration as stop_exc:
        if stop_exc is exc:
            raise
        return
    raise InvalidFactoryException("Generator factory must yield exactly once.")


@contextmanager
def _generator_factory_cm(
    factory: Callable[..., Any],
    resolved_args: Sequence[Any],
) -> Iterator[Any]:
    """Wrap a sync generator factory with contextlib.contextmanager semantics."""
    gen = _invoke_factory(factory, resolved_args)
    if not inspect.isgenerator(gen):
        raise InvalidFactoryException(
            "Generator factory did not return a generator object."
        )
    try:
        try:
            value = next(gen)
        except StopIteration as exc:
            raise InvalidFactoryException(
                "Generator factory did not yield a value."
            ) from exc
        try:
            yield value
        except GeneratorExit:
            return
        except BaseException as exc:
            _throw_into_generator(gen, exc)
        else:
            _advance_generator_after_normal_exit(gen)
    finally:
        gen.close()


class PyDit:
    """Isolated dependency injection container."""

    def __init__(self, logger: LoggerInterface | None = None) -> None:
        self._registry = DependencyRegistry()
        self._dep_resolver = DependencyResolver(self._registry, logger=logger)
        self._singleton_instances: dict[Any, Any] = {}
        self._singleton_lock = threading.RLock()
        self._teardown_stack = TeardownStack()
        self._current_scope: ContextVar[Scope | None] = ContextVar(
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

    def scope(
        self, overrides: Mapping[type[Any] | str, Any] | None = None
    ) -> Scope:
        """Create a new isolated scope bound to this container instance."""
        return Scope(self, overrides=overrides)

    def close(self) -> None:
        """Execute singleton teardowns in LIFO order and clear cached singletons."""
        self._close_singletons(None, None, None)

    def _close_singletons(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        with self._singleton_lock:
            try:
                return self._teardown_stack.close(exc_type, exc_val, exc_tb)
            finally:
                self._singleton_instances.clear()

    def disable_logging(self) -> None:
        """Disable logging for this container instance only."""
        self._dep_resolver.logger = NoOpLogger()

    def clear(self) -> None:
        """Close pending teardowns, then clear registry and cached singletons."""
        with self._singleton_lock:
            try:
                self._teardown_stack.close()
            finally:
                self._registry.clear()
                self._singleton_instances.clear()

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
                self._singleton_instances.pop(
                    self._get_singleton_key(existing), None
                )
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
                self._singleton_instances.pop(
                    self._get_singleton_key(existing), None
                )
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

    def _validate_override_lifetime(
        self,
        type_: Any,
        token: str | None,
        requested: Lifetime,
    ) -> None:
        existing = self._dep_resolver._lookup_dependency(type_, token)
        if existing is not None:
            resolve_effective_lifetime(existing.lifetime, requested)

    def _get_value_in_scope(
        self,
        *,
        type_: type[R] | Callable[..., Any] | None,
        token: str | None,
        singleton: bool,
        lifetime: Lifetime | LifetimeLiteral | None,
        target_scope: Scope | None,
        return_scope_info: bool = False,
    ) -> Any:
        requested = resolve_call_site_lifetime(lifetime, singleton)
        prev_scope = self._current_scope.get()
        active_scope = target_scope if target_scope is not None else prev_scope
        if active_scope is not None and active_scope.is_closed:
            raise ScopeClosedException()

        rebind_token: Token[Scope | None] | None = None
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
        active_scope: Scope | None,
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
        active_scope: Scope | None,
    ) -> tuple[Any, bool]:
        with self._singleton_lock:
            singleton_key = self._get_singleton_key(dependency)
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
        active_scope: Scope | None,
    ) -> tuple[Any, bool]:
        if active_scope is None:
            raise NoActiveScopeException(
                f"Cannot resolve scoped dependency '{dependency.token}' "
                "outside an active scope."
            )
        with active_scope._lock:
            found, cached = active_scope._get_cached(
                self._get_scoped_key(dependency)
            )
            if found:
                return cached, True
            return self._build_root_plan(dependency, requested, active_scope)

    def _build_root_plan(
        self,
        dependency: IDependency,
        requested: Lifetime | None,
        active_scope: Scope | None,
    ) -> tuple[Any, bool]:
        plan_ctx = PlanContext(
            override_lookup=(
                active_scope.lookup_override
                if active_scope is not None
                else None
            ),
            has_scope=active_scope is not None,
            in_singleton=False,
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
        active_scope: Scope | None,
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
        active_scope: Scope | None,
        solved_klasses: dict[Any, Any],
    ) -> Any:
        singleton_key = self._get_singleton_key(node.dependency)
        scoped_key = self._get_scoped_key(node.dependency)
        with self._singleton_lock:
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
        active_scope: Scope | None,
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
        active_scope: Scope | None,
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
        active_scope: Scope | None,
        solved_klasses: dict[Any, Any],
        *,
        singleton_key: Any,
        cache_scope: Scope | None,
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
        active_scope: Scope | None,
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
            if active_scope is None:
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
        active_scope: Scope | None,
        solved_klasses: dict[Any, Any],
        *,
        singleton_key: Any,
        cache_scope: Scope | None,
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
                cm = _generator_factory_cm(dependency.value, solved_params)
                solved = cm.__enter__()
            else:
                solved = _invoke_factory(dependency.value, solved_params)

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
        active_scope: Scope | None,
        solved_klasses: dict[Any, Any],
        *,
        singleton_key: Any,
        cache_scope: Scope | None,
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
