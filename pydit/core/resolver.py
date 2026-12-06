import inspect
from time import time
from types import MappingProxyType
from typing import Any, Callable, Literal, cast, get_type_hints

from pydit.core.dependencies import Dependency, EmptyDependency
from pydit.core.registry import DependencyRegistry
from pydit.core.signature import are_method_signatures_compatible
from pydit.exceptions.dependency_not_found import PyDitDependencyNotFoundException
from pydit.exceptions.missing_default_value import MissingDefaultValueException
from pydit.types.dependency import IDependency
from pydit.utils.is_dunder import is_dunder
from pydit.utils.logging import LoggerInterface, get_logger
from pydit.utils.remove_dunders import remove_dunders
from pydit.utils.remove_private_protected import remove_private_and_protected_items


DependencyMapping = list[tuple[IDependency, "DependencyMapping", bool]]
SolvedTypesCache = dict[str, DependencyMapping]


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
    ) -> DependencyMapping:
        """Build the parameter dependency graph for an already looked-up dependency."""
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

    def _check_compatibility_by_annotations(
        self,
        type_: type[Any] | Callable[..., Any],
        dependency: IDependency,
        check_dunders: bool = False,
        dunders_to_check: Literal["all"] | list[str] = "all",
    ) -> bool:
        if dependency.is_factory:
            if dependency.return_type is None or not inspect.isclass(
                dependency.return_type
            ):
                return False
            dep_klass: Any = dependency.return_type
        else:
            dep_klass = (
                dependency.value
                if callable(dependency.value)
                else dependency.value.__class__
            )

        type_attributes = remove_private_and_protected_items(
            get_type_hints(type_), type_
        )
        dep_attributes = remove_private_and_protected_items(
            get_type_hints(dep_klass), dep_klass
        )
        if type_attributes != dep_attributes:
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
            if str(parameter.kind) in ("VAR_POSITIONAL", "VAR_KEYWORD"):
                continue

            if not self._is_dependency_parameter(parameter):
                default_value = self._handle_common_parameter(
                    parameter, require_default=require_default
                )
                if default_value is not None:
                    response.append((default_value, [], False))
                continue

            response.extend(
                self._handle_dependency_parameter(parameter, solved_types)
            )

        return response

    def _handle_dependency_parameter(
        self,
        parameter: inspect.Parameter,
        solved_types: SolvedTypesCache,
    ) -> DependencyMapping:
        constructor_dependency = parameter.default
        annotation_type: Any = None
        token: str | None = None

        if isinstance(constructor_dependency, EmptyDependency):
            annotation_type = parameter.annotation
        elif isinstance(constructor_dependency, Dependency):
            annotation_type = constructor_dependency.value
            token = constructor_dependency.token
        else:
            raise PyDitDependencyNotFoundException()

        return self.resolve(
            type_=annotation_type,
            token=token,
            singleton=self._extract_singleton_from_meta(constructor_dependency),
            solved_types=solved_types,
        )

    def _handle_common_parameter(
        self,
        parameter: inspect.Parameter,
        require_default: bool,
    ) -> IDependency | None:
        default_value = parameter.default

        if default_value is inspect.Parameter.empty and require_default:
            raise MissingDefaultValueException(parameter.name)

        if not require_default and default_value is inspect.Parameter.empty:
            return None

        return Dependency(value=default_value, token=f"{parameter.name}")

    def _is_dependency_parameter(self, parameter: inspect.Parameter) -> bool:
        default_value = parameter.default
        return default_value is not inspect.Parameter.empty and (
            isinstance(default_value, Dependency)
            or isinstance(default_value, EmptyDependency)
        )

    def _get_callable_parameters(
        self, type_: type[Any] | Callable[..., Any]
    ) -> MappingProxyType[str, inspect.Parameter]:
        signature = inspect.signature(type_, eval_str=True)
        return signature.parameters

    def _extract_singleton_from_meta(self, dependency: IDependency) -> bool:
        if not hasattr(dependency, "__pydit_meta__"):
            return False
        meta = cast(dict[str, Any], getattr(dependency, "__pydit_meta__"))
        return bool(meta.get("singleton", False))
