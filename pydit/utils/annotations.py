import collections.abc
import functools
from functools import reduce
import inspect
from operator import or_
import sys
import types
from types import GenericAlias, ModuleType, UnionType
from typing import Annotated, Any, Callable, ForwardRef, Literal, cast, get_origin


_C_CALLABLE_TYPES: tuple[type[Any], ...] = (
    types.BuiltinFunctionType,
    types.BuiltinMethodType,
    types.MethodWrapperType,
    types.WrapperDescriptorType,
    types.MethodDescriptorType,
    types.ClassMethodDescriptorType,
)


def _lookup_module_globals(module_name: Any) -> dict[str, Any] | None:
    if isinstance(module_name, str):
        module = sys.modules.get(module_name)
        if module is not None:
            return vars(module)
    return None


def _owner_globals(owner: Any) -> dict[str, Any] | None:
    if owner is None:
        return None
    if isinstance(owner, ModuleType):
        return vars(owner)
    if isinstance(owner, type):
        return _lookup_module_globals(getattr(owner, "__module__", None))
    return _get_callable_globals_or_none(owner, set())


def _select_forward_ref_globals(
    ref: ForwardRef, globalns: dict[str, Any]
) -> dict[str, Any]:
    ref_globals = getattr(ref, "__globals__", None)
    if isinstance(ref_globals, dict):
        return cast(dict[str, Any], ref_globals)
    module_globals = _lookup_module_globals(getattr(ref, "__forward_module__", None))
    if module_globals is not None:
        return module_globals
    owner_globals = _owner_globals(getattr(ref, "__owner__", None))
    return owner_globals if owner_globals is not None else globalns


def _is_concrete_type(annotation: Any) -> bool:
    return (
        isinstance(annotation, type) and not isinstance(annotation, GenericAlias)
    ) or annotation is Any


def _is_annotatable(target: Any) -> bool:
    return isinstance(target, (type, ModuleType)) or callable(target)


def _read_legacy_annotations(target: Any) -> dict[str, Any]:
    if not _is_annotatable(target):
        return {}
    if isinstance(target, type):
        annotations: Any = target.__dict__.get("__annotations__")
    elif isinstance(target, ModuleType) or inspect.isroutine(target):
        annotations = getattr(target, "__annotations__", None)
    else:
        try:
            annotations = cast(dict[str, Any], vars(target)).get("__annotations__")
        except TypeError:
            return {}
    if isinstance(annotations, dict):
        return dict(cast(dict[str, Any], annotations))
    return {}


def _eval_legacy_forward_ref(
    ref: ForwardRef,
    globalns: dict[str, Any],
    localns: dict[str, Any] | None = None,
) -> Any:
    return eval(ref.__forward_arg__, globalns, localns)


if sys.version_info >= (3, 14):
    import annotationlib

    def get_signature_safe(target: Callable[..., Any]) -> inspect.Signature:
        """Inspect signature without failing on unresolved TYPE_CHECKING annotations."""
        return inspect.signature(
            target, annotation_format=annotationlib.Format.FORWARDREF
        )

    def get_raw_annotations(target: Any) -> dict[str, Any]:
        """Read annotations without swallowing __annotate__ errors."""
        if not _is_annotatable(target):
            return {}
        return annotationlib.get_annotations(
            target, format=annotationlib.Format.FORWARDREF
        )

    def _evaluate_forward_ref(
        ref: ForwardRef,
        globalns: dict[str, Any],
        localns: dict[str, Any] | None = None,
    ) -> Any:
        if getattr(ref, "__owner__", None) is not None:
            return ref.evaluate() if localns is None else ref.evaluate(locals=localns)
        return ref.evaluate(globals=globalns, locals=localns)

else:
    get_signature_safe = inspect.signature
    get_raw_annotations = _read_legacy_annotations
    _evaluate_forward_ref = _eval_legacy_forward_ref


def _unwrap_partial(target: Any) -> Any:
    current = target
    while isinstance(current, (functools.partial, functools.partialmethod)):
        current = current.func
    return current


def _is_c_callable(target: Any) -> bool:
    return isinstance(target, _C_CALLABLE_TYPES) or inspect.isbuiltin(target)


def _get_func_globals(func: Any) -> dict[str, Any] | None:
    if func is None:
        return None
    func_globals = getattr(func, "__globals__", None)
    if isinstance(func_globals, dict):
        return cast(dict[str, Any], func_globals)
    return None


def _get_static_class_attr(cls: type[Any], name: str) -> Any:
    for base in cls.__mro__:
        if name in base.__dict__:
            return base.__dict__[name]
    return None


def _extract_descriptor_callable(attr: Any) -> Any:
    if isinstance(attr, (staticmethod, classmethod)):
        attr = cast(Any, attr).__func__
    return _unwrap_partial(attr)


def _resolve_attr_globals(
    attr: Any, default_impl: Any, seen: set[int]
) -> dict[str, Any] | None:
    if attr is None or attr is default_impl:
        return None
    return _get_callable_globals_or_none(_extract_descriptor_callable(attr), seen)


def _get_class_globals(cls: type[Any], seen: set[int]) -> dict[str, Any] | None:
    meta_call = _get_static_class_attr(type(cls), "__call__")
    meta_globals = _resolve_attr_globals(meta_call, type.__call__, seen)
    if meta_globals is not None:
        return meta_globals

    for base in cls.__mro__:
        if base is object:
            continue
        for attr_name, default_impl in (
            ("__new__", object.__new__),
            ("__init__", object.__init__),
        ):
            if attr_name not in base.__dict__:
                continue
            found = _resolve_attr_globals(base.__dict__[attr_name], default_impl, seen)
            if found is not None:
                return found
    return None


def _try_wrapped_globals(target: Any, seen: set[int]) -> dict[str, Any] | None:
    if inspect.isclass(target) or not hasattr(target, "__wrapped__"):
        return None
    wrapped_target = inspect.unwrap(target)
    if wrapped_target is target:
        return None
    return _get_callable_globals_or_none(wrapped_target, seen)


def _get_callable_globals_or_none(
    target: Any, seen: set[int]
) -> dict[str, Any] | None:
    unwrapped = _unwrap_partial(target)
    if _is_c_callable(unwrapped):
        return None
    target_id = id(unwrapped)
    if target_id in seen:
        return None
    seen.add(target_id)

    wrapped_globals = _try_wrapped_globals(unwrapped, seen)
    if wrapped_globals is not None:
        return wrapped_globals

    if inspect.isclass(unwrapped):
        return _get_class_globals(unwrapped, seen)
    if inspect.ismethod(unwrapped):
        return _get_callable_globals_or_none(unwrapped.__func__, seen)
    if inspect.isfunction(unwrapped):
        return _get_func_globals(unwrapped)
    if callable(unwrapped):
        call_attr = _get_static_class_attr(type(unwrapped), "__call__")
        return _resolve_attr_globals(call_attr, type.__call__, seen)
    return None


def _get_callable_globals(target: Any) -> dict[str, Any]:
    resolved = _get_callable_globals_or_none(target, set())
    if resolved is not None:
        return resolved

    unwrapped = _unwrap_partial(target)
    module_globals = _lookup_module_globals(getattr(unwrapped, "__module__", None))
    return module_globals if module_globals is not None else {}


def _is_recursable_annotation(annotation: Any) -> bool:
    return isinstance(
        annotation, (str, ForwardRef, list, GenericAlias, UnionType)
    ) or hasattr(annotation, "__args__")


def _rebuild_generic_alias(
    annotation: GenericAlias, resolved_args: tuple[Any, ...]
) -> Any:
    callable_origin: Any = collections.abc.Callable
    origin: Any = annotation.__origin__
    if origin is callable_origin and resolved_args:
        if resolved_args[0] is Ellipsis:
            return callable_origin[..., resolved_args[-1]]
        return callable_origin[list(resolved_args[:-1]), resolved_args[-1]]
    return GenericAlias(annotation.__origin__, resolved_args)


def _get_type_params_namespace(target: Any) -> dict[str, Any]:
    type_params: tuple[Any, ...] = getattr(target, "__type_params__", ())
    return {param.__name__: param for param in type_params}


def _get_class_localns(cls: type[Any]) -> dict[str, Any]:
    localns = dict(cast(dict[str, Any], vars(cls)))
    localns.update(_get_type_params_namespace(cls))
    return localns


def _get_callable_localns(owner: Any) -> dict[str, Any] | None:
    unwrapped = _unwrap_partial(owner)
    if not inspect.isclass(unwrapped) and hasattr(unwrapped, "__wrapped__"):
        unwrapped = _unwrap_partial(inspect.unwrap(unwrapped))
    type_params = _get_type_params_namespace(unwrapped)
    return type_params if type_params else None


def _resolve_evaluated_expr(
    original: Any,
    evaluated: Any,
    globalns: dict[str, Any],
    *,
    include_extras: bool,
    normalize_none: bool,
    seen_exprs: frozenset[str],
    localns: dict[str, Any] | None = None,
) -> Any:
    if evaluated is None:
        return type(None) if normalize_none else None
    if isinstance(evaluated, str) and evaluated in seen_exprs:
        return evaluated
    if evaluated is not original and _is_recursable_annotation(evaluated):
        return _resolve_type_expr(
            evaluated,
            globalns,
            include_extras=include_extras,
            normalize_none=normalize_none,
            seen_exprs=seen_exprs,
            localns=localns,
        )
    return evaluated


def _resolve_args_tuple(
    args: tuple[Any, ...],
    globalns: dict[str, Any],
    *,
    include_extras: bool,
    seen_exprs: frozenset[str],
    localns: dict[str, Any] | None = None,
) -> tuple[tuple[Any, ...], bool]:
    resolved_args = tuple(
        _resolve_type_expr(
            arg,
            globalns,
            include_extras=include_extras,
            normalize_none=False,
            seen_exprs=seen_exprs,
            localns=localns,
        )
        for arg in args
    )
    changed = any(new is not old for new, old in zip(resolved_args, args))
    return resolved_args, changed


def _resolve_annotated(
    annotation: Any,
    globalns: dict[str, Any],
    *,
    include_extras: bool,
    normalize_none: bool,
    seen_exprs: frozenset[str],
    localns: dict[str, Any] | None = None,
) -> Any:
    args: tuple[Any, ...] = annotation.__args__
    resolved_first = _resolve_type_expr(
        args[0],
        globalns,
        include_extras=include_extras,
        normalize_none=normalize_none if not include_extras else False,
        seen_exprs=seen_exprs,
        localns=localns,
    )
    if not include_extras:
        return resolved_first
    if resolved_first is args[0]:
        return annotation
    metadata: tuple[Any, ...] = getattr(annotation, "__metadata__", ())
    return Annotated[(resolved_first, *metadata)]


def _resolve_container_type(
    annotation: Any,
    globalns: dict[str, Any],
    *,
    include_extras: bool,
    normalize_none: bool,
    seen_exprs: frozenset[str],
    localns: dict[str, Any] | None = None,
) -> Any:
    origin = get_origin(annotation)
    if origin is Literal:
        return annotation
    if origin is Annotated:
        return _resolve_annotated(
            annotation,
            globalns,
            include_extras=include_extras,
            normalize_none=normalize_none,
            seen_exprs=seen_exprs,
            localns=localns,
        )
    if isinstance(annotation, GenericAlias):
        resolved_args, changed = _resolve_args_tuple(
            annotation.__args__,
            globalns,
            include_extras=include_extras,
            seen_exprs=seen_exprs,
            localns=localns,
        )
        return _rebuild_generic_alias(annotation, resolved_args) if changed else annotation
    if isinstance(annotation, UnionType):
        resolved_args, changed = _resolve_args_tuple(
            annotation.__args__,
            globalns,
            include_extras=include_extras,
            seen_exprs=seen_exprs,
            localns=localns,
        )
        if not changed:
            return annotation
        normalized = tuple(type(None) if arg is None else arg for arg in resolved_args)
        return reduce(or_, normalized)
    if hasattr(annotation, "__args__") and hasattr(annotation, "copy_with"):
        raw_args = cast(tuple[Any, ...], annotation.__args__)
        resolved_args, changed = _resolve_args_tuple(
            raw_args,
            globalns,
            include_extras=include_extras,
            seen_exprs=seen_exprs,
            localns=localns,
        )
        return annotation.copy_with(resolved_args) if changed else annotation
    return annotation


def _resolve_type_expr(
    annotation: Any,
    globalns: dict[str, Any],
    *,
    include_extras: bool = False,
    normalize_none: bool = False,
    seen_exprs: frozenset[str] = frozenset(),
    localns: dict[str, Any] | None = None,
) -> Any:
    if annotation is None:
        return type(None) if normalize_none else None
    if isinstance(annotation, str):
        if annotation in seen_exprs:
            return annotation
        return _resolve_evaluated_expr(
            annotation,
            eval(annotation, globalns, localns),
            globalns,
            include_extras=include_extras,
            normalize_none=normalize_none,
            seen_exprs=seen_exprs | {annotation},
            localns=localns,
        )
    if isinstance(annotation, ForwardRef):
        arg = annotation.__forward_arg__
        if arg in seen_exprs:
            return annotation
        ref_globals = _select_forward_ref_globals(annotation, globalns)
        ref_localns = localns if ref_globals is globalns else None
        return _resolve_evaluated_expr(
            annotation,
            _evaluate_forward_ref(annotation, ref_globals, ref_localns),
            ref_globals,
            include_extras=include_extras,
            normalize_none=normalize_none,
            seen_exprs=seen_exprs | {arg},
            localns=ref_localns,
        )
    if isinstance(annotation, list):
        return [
            _resolve_type_expr(
                item,
                globalns,
                include_extras=include_extras,
                normalize_none=False,
                seen_exprs=seen_exprs,
                localns=localns,
            )
            for item in cast(list[Any], annotation)
        ]
    return _resolve_container_type(
        annotation,
        globalns,
        include_extras=include_extras,
        normalize_none=normalize_none,
        seen_exprs=seen_exprs,
        localns=localns,
    )


def resolve_annotation(
    annotation: Any,
    owner: Any,
    *,
    include_extras: bool = False,
    normalize_none: bool = False,
) -> Any:
    """Resolve a single parameter or return annotation using owner's namespace."""
    if annotation is inspect.Parameter.empty:
        return annotation
    if annotation is None:
        return type(None) if normalize_none else None
    if _is_concrete_type(annotation):
        return annotation
    return _resolve_type_expr(
        annotation,
        _get_callable_globals(owner),
        include_extras=include_extras,
        normalize_none=normalize_none,
        localns=_get_callable_localns(owner),
    )


def resolve_return_annotation(target: Callable[..., Any]) -> Any:
    """Resolve only the return annotation of target, returning None if unavailable."""
    try:
        raw = get_raw_annotations(target)
        if "return" not in raw:
            return None
        return resolve_annotation(raw["return"], target)
    except (TypeError, NameError, AttributeError):
        return None


def resolve_public_class_annotations(
    cls: type[Any],
    is_private: Callable[[str, Any], bool],
    *,
    include_extras: bool = False,
) -> dict[str, Any]:
    """Resolve only public class annotations across MRO using each base's module globals."""
    resolved: dict[str, Any] = {}
    for base in reversed(cls.__mro__):
        base_globals = _lookup_module_globals(getattr(base, "__module__", None)) or {}
        base_localns = _get_class_localns(base)
        for key, ann in get_raw_annotations(base).items():
            if is_private(key, base) or is_private(key, cls):
                continue
            resolved[key] = (
                ann
                if _is_concrete_type(ann)
                else _resolve_type_expr(
                    ann,
                    base_globals,
                    include_extras=include_extras,
                    normalize_none=True,
                    localns=base_localns,
                )
            )
    return resolved
