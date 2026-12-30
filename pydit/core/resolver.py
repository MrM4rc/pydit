from dataclasses import dataclass, field
import inspect
from time import time
from types import MappingProxyType
from typing import Any, Callable, Literal, cast, get_type_hints

from pydit.core.dependencies import (
    Dependency,
    EmptyDependency,
    is_dependency_parameter,
)
from pydit.core.lifetimes import (
    Lifetime,
    resolve_call_site_lifetime,
    resolve_effective_lifetime,
)
from pydit.core.registry import DependencyRegistry
from pydit.core.signature import are_method_signatures_compatible
from pydit.exceptions.async_dependency_in_sync_context import (
    AsyncDependencyInSyncContextException,
)
from pydit.exceptions.captive_dependency import CaptiveDependencyException
from pydit.exceptions.dependency_not_found import PyDitDependencyNotFoundException
from pydit.exceptions.lifetime_conflict import LifetimeConflictException
from pydit.exceptions.missing_default_value import MissingDefaultValueException
from pydit.exceptions.no_active_scope import NoActiveScopeException
from pydit.types.dependency import IDependency
from pydit.utils.annotations import (
    get_signature_safe,
    resolve_annotation,
    resolve_public_class_annotations,
)
from pydit.utils.is_dunder import is_dunder
from pydit.utils.logging import LoggerInterface, get_logger
from pydit.utils.remove_dunders import remove_dunders
from pydit.utils.remove_private_protected import (
    is_private_or_protected,
    remove_private_and_protected_items,
)


DependencyMapping = list[tuple[IDependency, "DependencyMapping", bool]]
SolvedTypesCache = dict[str, DependencyMapping]
OverrideLookup = Callable[[Any, str | None], tuple[bool, Any]]


@dataclass
class ResolvedNode:
    """Resolved dependency node carrying effective lifetime and scope metadata."""

    dependency: IDependency
    parameters: list["ResolvedNode"]
    effective_lifetime: Lifetime
    is_override: bool = False
    is_common_default: bool = False
    in_singleton: bool = False


@dataclass
class PlanContext:
    """State carried across graph resolution for scope, override, and captive checks."""

    override_lookup: OverrideLookup | None = None
    has_scope: bool = False
    in_singleton: bool = False
    touched_scope: bool = False
    solved_nodes: dict[tuple[str, bool], list[ResolvedNode]] = field(
        default_factory=dict
    )
    root_node: ResolvedNode | None = None
    allow_async: bool = False
    scope_supports_async_teardown: bool = False


def node_graph_has_async(root: ResolvedNode) -> bool:
    """Return True if any non-override, non-default node in the graph is async."""
    seen: set[int] = set()
    stack: list[ResolvedNode] = [root]
    while stack:
        node = stack.pop()
        node_id = id(node)
        if node_id in seen:
            continue
        seen.add(node_id)
        if node.is_override or node.is_common_default:
            continue
        if node.dependency.is_async:
            return True
        stack.extend(node.parameters)
    return False


def _is_staticmethod(owner: Any, attr_name: str) -> bool:
    """Check owner's MRO directly to detect a staticmethod without getattr_static."""
    cls = owner if isinstance(owner, type) else type(owner)
    mro: tuple[type[Any], ...] | None = getattr(cls, "__mro__", None)
    if mro is None:
        return False
    for base in mro:
        if attr_name in base.__dict__:
            return isinstance(base.__dict__[attr_name], staticmethod)
    return False


def _validate_node_lifetime(
    dependency: IDependency,
    effective_lifetime: Lifetime,
    plan_context: PlanContext,
) -> None:
    if dependency.is_async and not plan_context.allow_async:
        raise AsyncDependencyInSyncContextException(
            f"Cannot resolve async factory '{dependency.token}' in a synchronous context. "
            "Use 'await container.aget_value(...)' instead."
        )
    if effective_lifetime is Lifetime.SCOPED and not callable(dependency.value):
        raise LifetimeConflictException(
            f"Non-callable dependency '{dependency.token}' cannot have lifetime='scoped'."
        )
    if effective_lifetime is Lifetime.SCOPED and plan_context.in_singleton:
        raise CaptiveDependencyException(
            f"Singleton cannot depend on scoped dependency '{dependency.token}'."
        )
    if effective_lifetime is Lifetime.SCOPED and not plan_context.has_scope:
        raise NoActiveScopeException(
            f"Cannot resolve scoped dependency '{dependency.token}' outside an active scope."
        )
    if (
        effective_lifetime is Lifetime.SCOPED
        and dependency.is_async
        and dependency.is_generator
        and not plan_context.scope_supports_async_teardown
    ):
        raise AsyncDependencyInSyncContextException(
            f"Cannot resolve scoped async generator factory '{dependency.token}' "
            "inside a synchronous scope. Use 'async with container.async_scope():' instead."
        )
    if (
        effective_lifetime is Lifetime.TRANSIENT
        and dependency.is_generator
        and not plan_context.in_singleton
    ):
        if not plan_context.has_scope:
            raise NoActiveScopeException(
                f"Cannot resolve transient generator dependency '{dependency.token}' "
                "outside an active scope."
            )
        if dependency.is_async and not plan_context.scope_supports_async_teardown:
            raise AsyncDependencyInSyncContextException(
                f"Cannot resolve transient async generator factory '{dependency.token}' "
                "inside a synchronous scope. Use 'async with container.async_scope():' instead."
            )


def _node_touches_scope(
    dependency: IDependency,
    effective_lifetime: Lifetime,
    child_in_singleton: bool,
) -> bool:
    if effective_lifetime is Lifetime.SCOPED:
        return True
    return (
        effective_lifetime is Lifetime.TRANSIENT
        and dependency.is_generator
        and not child_in_singleton
    )


def _make_override_node(
    annotation_type: Any,
    token: str | None,
    override_value: Any,
) -> ResolvedNode:
    override_token = token or getattr(annotation_type, "__qualname__", "override")
    dep = Dependency(value=override_value, token=override_token)
    return ResolvedNode(
        dependency=dep,
        parameters=[],
        effective_lifetime=Lifetime.TRANSIENT,
        is_override=True,
        in_singleton=False,
    )


def _extract_param_target(
    owner: type[Any] | Callable[..., Any],
    parameter: inspect.Parameter,
) -> tuple[Any, str | None, Any]:
    constructor_dependency = parameter.default
    if isinstance(constructor_dependency, EmptyDependency):
        annotation_type = resolve_annotation(parameter.annotation, owner)
        return annotation_type, None, constructor_dependency
    if isinstance(constructor_dependency, Dependency):
        return (
            constructor_dependency.value,
            constructor_dependency.token,
            constructor_dependency,
        )
    raise PyDitDependencyNotFoundException()


class DependencyResolver:
    """Resolve dependency trees and parameter injections from a registry."""

    def __init__(
        self,
        registry: DependencyRegistry | None = None,
        logger: LoggerInterface | None = None,
    ) -> None:
        self._registry = registry if registry is not None else DependencyRegistry()
        self.logger: LoggerInterface = (
            logger if logger is not None else get_logger("pydit.core.resolver")
        )

    def lookup(self, type_: Any, token: str | None = None) -> IDependency:
        """Look up the root dependency matching type_ or token without walking parameters."""
        start = time()
        dependency = self._lookup_dependency(type_, token)
        if dependency is None:
            raise PyDitDependencyNotFoundException

        elapsed_ms = round((time() - start) * 1000, 2)
        self.logger.debug(
            f"Resolved dependency '{dependency.token}' in {elapsed_ms} ms"
        )
        return dependency

    def resolve_dependency(
        self,
        dependency: IDependency,
        singleton: bool | None = None,
        solved_types: SolvedTypesCache | None = None,
        *,
        requested_lifetime: Lifetime | None = None,
        plan_context: PlanContext | None = None,
    ) -> DependencyMapping:
        """Build the parameter dependency graph for an already looked-up dependency."""
        if plan_context is not None:
            node = self._resolve_node(
                dependency,
                singleton=singleton,
                requested_lifetime=requested_lifetime,
                plan_context=plan_context,
            )
            plan_context.root_node = node
            return [
                (
                    node.dependency,
                    [],
                    node.effective_lifetime is Lifetime.SINGLETON,
                )
            ]

        dependency_mapping: DependencyMapping = []
        if callable(dependency.value):
            dependency_mapping = self._get_callable_dependencies(
                dependency, solved_types
            )

        is_singleton = (
            singleton
            if singleton is not None
            else self._extract_singleton_from_meta(dependency)
        )
        return [(dependency, dependency_mapping, is_singleton)]

    def resolve(
        self,
        type_: Any,
        token: str | None = None,
        singleton: bool | None = None,
        solved_types: SolvedTypesCache | None = None,
    ) -> DependencyMapping:
        """
        Resolve a dependency and its constructor/function parameter graph.

        Returns:
            List of tuples with (dependency, parameter_mappings, is_singleton).
        """
        dependency = self.lookup(type_, token)
        return self.resolve_dependency(
            dependency, singleton=singleton, solved_types=solved_types
        )

    def _resolve_node(
        self,
        dependency: IDependency,
        *,
        singleton: bool | None,
        requested_lifetime: Lifetime | None,
        plan_context: PlanContext,
    ) -> ResolvedNode:
        resolved_requested = self._determine_requested_lifetime(
            dependency, singleton=singleton, requested_lifetime=requested_lifetime
        )
        effective_lifetime = resolve_effective_lifetime(
            dependency.lifetime, resolved_requested
        )
        _validate_node_lifetime(dependency, effective_lifetime, plan_context)

        child_in_singleton = plan_context.in_singleton or (
            effective_lifetime is Lifetime.SINGLETON
        )
        if _node_touches_scope(dependency, effective_lifetime, child_in_singleton):
            plan_context.touched_scope = True

        node_params: list[ResolvedNode] = []
        if callable(dependency.value):
            node_params = self._get_node_parameters(
                dependency,
                plan_context=plan_context,
                child_in_singleton=child_in_singleton,
                is_singleton_root=effective_lifetime is Lifetime.SINGLETON,
            )

        return ResolvedNode(
            dependency=dependency,
            parameters=node_params,
            effective_lifetime=effective_lifetime,
            in_singleton=plan_context.in_singleton,
        )

    def _get_node_parameters(
        self,
        dependency: IDependency,
        *,
        plan_context: PlanContext,
        child_in_singleton: bool,
        is_singleton_root: bool,
    ) -> list[ResolvedNode]:
        cache_key = (dependency.token, child_in_singleton)
        if cache_key in plan_context.solved_nodes:
            return plan_context.solved_nodes[cache_key]

        node_params: list[ResolvedNode] = []
        plan_context.solved_nodes[cache_key] = node_params

        child_ctx = self._build_child_plan_context(
            plan_context, child_in_singleton, is_singleton_root
        )
        node_params.extend(
            self._resolve_signature_nodes(
                dependency.value,
                child_ctx,
                is_factory=dependency.is_factory,
            )
        )
        if not child_in_singleton and child_ctx is not plan_context:
            if child_ctx.touched_scope:
                plan_context.touched_scope = True
        return node_params

    def _build_child_plan_context(
        self,
        plan_context: PlanContext,
        child_in_singleton: bool,
        is_singleton_root: bool,
    ) -> PlanContext:
        if child_in_singleton == plan_context.in_singleton and not is_singleton_root:
            return plan_context
        return PlanContext(
            override_lookup=plan_context.override_lookup,
            has_scope=plan_context.has_scope,
            in_singleton=child_in_singleton,
            touched_scope=False,
            solved_nodes=plan_context.solved_nodes,
            allow_async=plan_context.allow_async,
            scope_supports_async_teardown=(
                plan_context.scope_supports_async_teardown
            ),
        )

    def _resolve_signature_nodes(
        self,
        type_: type[Any] | Callable[..., Any],
        plan_context: PlanContext,
        *,
        is_factory: bool = False,
    ) -> list[ResolvedNode]:
        parameters = self._get_callable_parameters(type_)
        require_default = inspect.isclass(type_) or is_factory
        nodes: list[ResolvedNode] = []

        for parameter in parameters.values():
            if parameter.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                continue

            if not is_dependency_parameter(parameter):
                if require_default:
                    default_dep = self._handle_common_parameter(parameter)
                    nodes.append(
                        ResolvedNode(
                            dependency=default_dep,
                            parameters=[],
                            effective_lifetime=Lifetime.TRANSIENT,
                            is_common_default=True,
                            in_singleton=plan_context.in_singleton,
                        )
                    )
                continue

            nodes.append(
                self._resolve_dependency_parameter_node(
                    type_, parameter, plan_context
                )
            )

        return nodes

    def validate_override_lifetime(
        self,
        type_: Any,
        token: str | None,
        requested: Lifetime,
    ) -> None:
        """Validate requested lifetime against an existing registered dependency."""
        existing = self._lookup_dependency(type_, token)
        if existing is None:
            return
        effective = resolve_effective_lifetime(existing.lifetime, requested)
        if effective is Lifetime.SCOPED and not callable(existing.value):
            raise LifetimeConflictException(
                f"Non-callable dependency '{existing.token}' cannot have "
                "lifetime='scoped'."
            )

    def _resolve_dependency_parameter_node(
        self,
        owner: type[Any] | Callable[..., Any],
        parameter: inspect.Parameter,
        plan_context: PlanContext,
    ) -> ResolvedNode:
        annotation_type, token, constructor_dependency = _extract_param_target(
            owner, parameter
        )
        param_requested = self._extract_requested_lifetime_from_meta(
            constructor_dependency
        )

        if (
            not plan_context.in_singleton
            and plan_context.override_lookup is not None
        ):
            found, override_val = plan_context.override_lookup(
                annotation_type, token
            )
            if found:
                if param_requested is not None:
                    self.validate_override_lifetime(
                        annotation_type, token, param_requested
                    )
                plan_context.touched_scope = True
                return _make_override_node(annotation_type, token, override_val)

        child_dep = self._lookup_dependency(annotation_type, token)
        if child_dep is None:
            if (
                plan_context.in_singleton
                and plan_context.override_lookup is not None
            ):
                found, _ = plan_context.override_lookup(annotation_type, token)
                if found:
                    target_name = token or getattr(
                        annotation_type, "__qualname__", repr(annotation_type)
                    )
                    raise CaptiveDependencyException(
                        f"Singleton cannot depend on scope-override-only dependency "
                        f"'{target_name}'."
                    )
            raise PyDitDependencyNotFoundException()

        self.resolve_dependency(
            child_dep,
            requested_lifetime=param_requested,
            plan_context=plan_context,
        )
        assert plan_context.root_node is not None
        return plan_context.root_node

    def _lookup_dependency(
        self, type_: Any, token: str | None
    ) -> IDependency | None:
        if token:
            return self._registry.get_by_token(token)
        if callable(type_):
            return self._resolve_by_type(type_)
        return None

    def _resolve_by_type(
        self,
        type_: type[Any] | Callable[..., Any],
        *,
        check_dunders: bool = False,
        dunders_to_check: Literal["all"] | list[str] = "all",
    ) -> IDependency | None:
        subclass_match = self._registry.get_by_subclass(type_)
        if subclass_match is not None:
            self.logger.debug(
                f"Resolved dependency by subclass map {type_}: {subclass_match}"
            )
            return subclass_match

        for dependency in reversed(list(self._registry.values())):
            if self._check_compatibility_by_annotations(
                type_, dependency, check_dunders, dunders_to_check
            ):
                self.logger.debug(
                    "Resolved dependency by annotations compatibility "
                    f"{type_}: {dependency}"
                )
                return dependency

        return None

    def _get_callable_dependencies(
        self,
        dependency: IDependency,
        solved_types: SolvedTypesCache | None = None,
    ) -> DependencyMapping:
        if not callable(dependency.value):
            return []

        active_solved: SolvedTypesCache = {} if solved_types is None else solved_types
        if dependency.token in active_solved:
            return active_solved[dependency.token]

        dependency_mapping: DependencyMapping = []
        active_solved[dependency.token] = dependency_mapping
        dependency_mapping.extend(
            self._resolve_signature(
                dependency.value,
                active_solved,
                is_factory=dependency.is_factory,
            )
        )
        return dependency_mapping

    def is_class_compatible(
        self,
        type_: type[Any],
        dep_klass: type[Any],
        *,
        check_dunders: bool = False,
        dunders_to_check: Literal["all"] | list[str] = "all",
    ) -> bool:
        """Check whether dep_klass satisfies type_'s public annotations and methods."""
        if not inspect.isclass(type_) or not inspect.isclass(dep_klass):
            return False

        type_attributes = self._get_public_class_hints(type_)
        dep_attributes = self._get_public_class_hints(dep_klass)
        if (
            type_attributes is None
            or dep_attributes is None
            or type_attributes != dep_attributes
        ):
            return False

        type_properties = self._get_properties(type_, check_dunders, dunders_to_check)
        remaining_properties = [
            prop for prop in type_properties if prop not in type_attributes
        ]
        remaining_properties = remove_private_and_protected_items(
            remaining_properties, type_
        )

        if not remaining_properties and not type_attributes:
            return False

        return self._are_methods_compatible(type_, dep_klass, remaining_properties)

    def _check_compatibility_by_annotations(
        self,
        type_: type[Any] | Callable[..., Any],
        dependency: IDependency,
        check_dunders: bool = False,
        dunders_to_check: Literal["all"] | list[str] = "all",
    ) -> bool:
        if not inspect.isclass(type_):
            return False

        if dependency.is_factory:
            if dependency.return_type is None or not inspect.isclass(
                dependency.return_type
            ):
                return False
            dep_klass: Any = dependency.return_type
        else:
            if inspect.isfunction(dependency.value) or inspect.ismethod(
                dependency.value
            ):
                return False
            dep_klass = (
                dependency.value
                if inspect.isclass(dependency.value)
                else dependency.value.__class__
            )

        return self.is_class_compatible(
            type_,
            dep_klass,
            check_dunders=check_dunders,
            dunders_to_check=dunders_to_check,
        )

    def _get_public_class_hints(self, klass: type[Any]) -> dict[str, Any] | None:
        try:
            return remove_private_and_protected_items(get_type_hints(klass), klass)
        except (NameError, AttributeError, TypeError):
            pass
        try:
            return resolve_public_class_annotations(klass, is_private_or_protected)
        except (NameError, AttributeError, TypeError):
            return None

    def _are_methods_compatible(
        self,
        type_: type[Any] | Callable[..., Any],
        dep_klass: Any,
        method_names: list[str],
    ) -> bool:
        for method_name in method_names:
            type_method = getattr(type_, method_name, None)
            if type_method is None or not inspect.isfunction(type_method):
                continue

            dependency_method = getattr(dep_klass, method_name, None)
            if dependency_method is None or not inspect.isfunction(dependency_method):
                return False

            if not are_method_signatures_compatible(
                type_method,
                dependency_method,
                is_proto_static=_is_staticmethod(type_, method_name),
                is_dep_static=_is_staticmethod(dep_klass, method_name),
            ):
                return False

        return True

    def _get_properties(
        self,
        type_: type[Any] | Callable[..., Any],
        check_dunders: bool,
        dunders_to_check: Literal["all"] | list[str] = "all",
    ) -> list[str]:
        type_properties = dir(type_)

        if not check_dunders:
            return remove_dunders(type_properties)

        if dunders_to_check != "all":
            return [
                prop
                for prop in type_properties
                if not is_dunder(prop) or prop in dunders_to_check
            ]

        return type_properties

    def _resolve_signature(
        self,
        type_: type[Any] | Callable[..., Any],
        solved_types: SolvedTypesCache,
        *,
        is_factory: bool = False,
    ) -> DependencyMapping:
        parameters = self._get_callable_parameters(type_)
        is_klass = inspect.isclass(type_)
        require_default = is_klass or is_factory
        response: DependencyMapping = []

        for parameter in parameters.values():
            if parameter.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                continue

            if not is_dependency_parameter(parameter):
                if require_default:
                    default_value = self._handle_common_parameter(parameter)
                    response.append((default_value, [], False))
                continue

            response.extend(
                self._handle_dependency_parameter(type_, parameter, solved_types)
            )

        return response

    def _handle_dependency_parameter(
        self,
        owner: type[Any] | Callable[..., Any],
        parameter: inspect.Parameter,
        solved_types: SolvedTypesCache,
    ) -> DependencyMapping:
        annotation_type, token, constructor_dependency = _extract_param_target(
            owner, parameter
        )
        return self.resolve(
            type_=annotation_type,
            token=token,
            singleton=self._extract_singleton_from_meta(constructor_dependency),
            solved_types=solved_types,
        )

    def _handle_common_parameter(
        self,
        parameter: inspect.Parameter,
    ) -> IDependency:
        default_value = parameter.default
        if default_value is inspect.Parameter.empty:
            raise MissingDefaultValueException(parameter.name)
        return Dependency(value=default_value, token=f"{parameter.name}")

    def _get_callable_parameters(
        self, type_: type[Any] | Callable[..., Any]
    ) -> MappingProxyType[str, inspect.Parameter]:
        signature = get_signature_safe(type_)
        return signature.parameters

    def _determine_requested_lifetime(
        self,
        dependency: IDependency,
        *,
        singleton: bool | None,
        requested_lifetime: Lifetime | None,
    ) -> Lifetime | None:
        if requested_lifetime is not None or singleton is not None:
            return resolve_call_site_lifetime(
                requested_lifetime, bool(singleton)
            )
        return self._extract_requested_lifetime_from_meta(dependency)

    def _extract_requested_lifetime_from_meta(
        self, dependency: IDependency
    ) -> Lifetime | None:
        if not hasattr(dependency, "__pydit_meta__"):
            return None
        meta = cast(dict[str, Any], getattr(dependency, "__pydit_meta__"))
        if "lifetime" in meta:
            return cast(Lifetime | None, meta["lifetime"])
        if meta.get("singleton", False):
            return Lifetime.SINGLETON
        return None

    def _extract_singleton_from_meta(self, dependency: IDependency) -> bool:
        if not hasattr(dependency, "__pydit_meta__"):
            return False
        meta = cast(dict[str, Any], getattr(dependency, "__pydit_meta__"))
        return bool(meta.get("singleton", False))
