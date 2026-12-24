from functools import reduce
import inspect
from operator import or_
from types import CodeType, GenericAlias, NoneType, UnionType
from typing import (
    Any,
    Callable,
    ForwardRef,
    Literal,
    NamedTuple,
    cast,
    get_origin,
    get_type_hints,
)

from pydit.utils.annotations import (
    get_raw_annotations,
    get_signature_safe,
    resolve_annotation,
)

_CO_VARARGS = 0x04
_CO_VARKEYWORDS = 0x08
_EMPTY_FROZENSET: frozenset[str] = frozenset()


class _MethodSignature(NamedTuple):
    """Normalized structural representation of a callable's signature."""

    posonly_params: tuple[str, ...]
    pos_or_kw_params: tuple[str, ...]
    kwonly_params: tuple[str, ...]
    has_var_pos: bool
    var_pos_name: str | None
    has_var_kw: bool
    var_kw_name: str | None
    pos_defaults_count: int
    kwonly_defaults: frozenset[str]


def _unwrap_function(func: Callable[..., Any]) -> Callable[..., Any]:
    """Unwrap decorator chains only when __wrapped__ is present."""
    if hasattr(func, "__wrapped__"):
        return cast(Callable[..., Any], inspect.unwrap(func))
    return func


def _extract_from_code(
    target: Callable[..., Any],
    code: CodeType,
    *,
    skip_first_param: bool,
) -> _MethodSignature:
    """Extract signature metadata directly from a function's code object."""
    posonly_count = code.co_posonlyargcount
    arg_count = code.co_argcount
    kwonly_count = code.co_kwonlyargcount
    varnames = code.co_varnames

    posonly = varnames[:posonly_count]
    pos_or_kw = varnames[posonly_count:arg_count]
    kwonly = varnames[arg_count : arg_count + kwonly_count]

    if skip_first_param and arg_count > 0:
        if posonly_count > 0:
            posonly = posonly[1:]
        else:
            pos_or_kw = pos_or_kw[1:]

    defaults: tuple[Any, ...] | None = getattr(target, "__defaults__", None)
    raw_defaults = len(defaults) if defaults else 0
    pos_defaults_count = min(raw_defaults, len(posonly) + len(pos_or_kw))

    kwdefaults: dict[str, Any] | None = getattr(target, "__kwdefaults__", None)
    kwonly_defaults = frozenset(kwdefaults) if kwdefaults else _EMPTY_FROZENSET

    has_var_pos = bool(code.co_flags & _CO_VARARGS)
    has_var_kw = bool(code.co_flags & _CO_VARKEYWORDS)
    var_idx = arg_count + kwonly_count
    var_pos_name = varnames[var_idx] if has_var_pos else None
    var_kw_idx = var_idx + (1 if has_var_pos else 0)
    var_kw_name = varnames[var_kw_idx] if has_var_kw else None

    return _MethodSignature(
        posonly_params=posonly,
        pos_or_kw_params=pos_or_kw,
        kwonly_params=kwonly,
        has_var_pos=has_var_pos,
        var_pos_name=var_pos_name,
        has_var_kw=has_var_kw,
        var_kw_name=var_kw_name,
        pos_defaults_count=pos_defaults_count,
        kwonly_defaults=kwonly_defaults,
    )


def _extract_from_inspect_signature(
    target: Callable[..., Any],
    *,
    skip_first_param: bool,
) -> _MethodSignature:
    """Fallback signature extractor using safe signature inspection."""
    sig = get_signature_safe(target)
    params = list(sig.parameters.values())

    if skip_first_param and params and params[0].kind in (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ):
        params = params[1:]

    posonly: list[str] = []
    pos_or_kw: list[str] = []
    kwonly: list[str] = []
    kwonly_defaults: set[str] = set()
    pos_defaults_count = 0
    has_var_pos = False
    var_pos_name: str | None = None
    has_var_kw = False
    var_kw_name: str | None = None

    for param in params:
        kind = param.kind
        has_default = param.default is not inspect.Parameter.empty
        if kind == inspect.Parameter.POSITIONAL_ONLY:
            posonly.append(param.name)
            if has_default:
                pos_defaults_count += 1
        elif kind == inspect.Parameter.POSITIONAL_OR_KEYWORD:
            pos_or_kw.append(param.name)
            if has_default:
                pos_defaults_count += 1
        elif kind == inspect.Parameter.KEYWORD_ONLY:
            kwonly.append(param.name)
            if has_default:
                kwonly_defaults.add(param.name)
        elif kind == inspect.Parameter.VAR_POSITIONAL:
            has_var_pos = True
            var_pos_name = param.name
        elif kind == inspect.Parameter.VAR_KEYWORD:
            has_var_kw = True
            var_kw_name = param.name

    return _MethodSignature(
        posonly_params=tuple(posonly),
        pos_or_kw_params=tuple(pos_or_kw),
        kwonly_params=tuple(kwonly),
        has_var_pos=has_var_pos,
        var_pos_name=var_pos_name,
        has_var_kw=has_var_kw,
        var_kw_name=var_kw_name,
        pos_defaults_count=pos_defaults_count,
        kwonly_defaults=(
            frozenset(kwonly_defaults) if kwonly_defaults else _EMPTY_FROZENSET
        ),
    )


def extract_method_signature(
    func: Callable[..., Any],
    *,
    skip_first_param: bool = True,
) -> _MethodSignature:
    """Extract normalized signature metadata from a method or callable."""
    if hasattr(func, "__signature__"):
        return _extract_from_inspect_signature(func, skip_first_param=skip_first_param)
    target = _unwrap_function(func)
    if hasattr(target, "__signature__"):
        return _extract_from_inspect_signature(
            target, skip_first_param=skip_first_param
        )
    code: CodeType | None = getattr(target, "__code__", None)
    if code is not None:
        return _extract_from_code(target, code, skip_first_param=skip_first_param)
    return _extract_from_inspect_signature(target, skip_first_param=skip_first_param)


def _has_unresolved_annotation(annotation: Any) -> bool:
    """Return True when an annotation contains string or ForwardRef nodes."""
    if annotation is None or annotation is Any or type(annotation) is type:
        return False
    if isinstance(annotation, (str, ForwardRef)):
        return True
    if isinstance(annotation, list):
        return any(
            _has_unresolved_annotation(item) for item in cast(list[Any], annotation)
        )
    args: Any = getattr(annotation, "__args__", None)
    if not isinstance(args, (tuple, list)):
        return False
    if get_origin(annotation) is Literal:
        return False
    typed_args = cast(tuple[Any, ...] | list[Any], args)
    return any(_has_unresolved_annotation(arg) for arg in typed_args)


def _hints_from_signature(sig: inspect.Signature) -> dict[str, Any]:
    """Extract annotation dictionary from an explicit PEP 362 Signature."""
    hints = {
        name: param.annotation
        for name, param in sig.parameters.items()
        if param.annotation is not inspect.Parameter.empty
    }
    if sig.return_annotation is not inspect.Signature.empty:
        hints["return"] = sig.return_annotation
    return hints


def _resolve_nested_forward_refs(
    annotation: Any, globalns: dict[str, Any]
) -> Any:
    """Resolve string and ForwardRef nodes nested inside PEP 585 generics."""
    if get_origin(annotation) is Literal:
        return annotation
    if isinstance(annotation, str):
        evaluated = eval(annotation, globalns)
        return (
            _resolve_nested_forward_refs(evaluated, globalns)
            if evaluated is not annotation and _has_unresolved_annotation(evaluated)
            else evaluated
        )
    if isinstance(annotation, ForwardRef):
        evaluated = eval(annotation.__forward_arg__, globalns)
        return (
            _resolve_nested_forward_refs(evaluated, globalns)
            if _has_unresolved_annotation(evaluated)
            else evaluated
        )
    if isinstance(annotation, list):
        return [
            _resolve_nested_forward_refs(item, globalns)
            for item in cast(list[Any], annotation)
        ]
    if isinstance(annotation, GenericAlias):
        resolved_args = tuple(
            _resolve_nested_forward_refs(arg, globalns)
            for arg in annotation.__args__
        )
        if any(
            resolved is not orig
            for resolved, orig in zip(resolved_args, annotation.__args__)
        ):
            return GenericAlias(annotation.__origin__, resolved_args)
        return annotation
    if isinstance(annotation, UnionType):
        resolved_args = tuple(
            _resolve_nested_forward_refs(arg, globalns)
            for arg in annotation.__args__
        )
        if any(
            resolved is not orig
            for resolved, orig in zip(resolved_args, annotation.__args__)
        ):
            return reduce(or_, resolved_args)
        return annotation
    return annotation


def _read_annotations_direct(target: Callable[..., Any]) -> dict[str, Any] | None:
    """Read __annotations__ without swallowing AttributeError from PEP 649 __annotate__."""
    if getattr(target, "__annotate__", None) is not None:
        return cast(dict[str, Any] | None, cast(Any, target).__annotations__)
    return getattr(target, "__annotations__", None)


def get_hints_fast(func: Callable[..., Any]) -> dict[str, Any]:
    """Return resolved annotations without get_type_hints overhead on fast path."""
    explicit_sig: inspect.Signature | None = getattr(func, "__signature__", None)
    if explicit_sig is not None:
        return _hints_from_signature(explicit_sig)
    target = _unwrap_function(func)
    target_sig: inspect.Signature | None = getattr(target, "__signature__", None)
    if target_sig is not None:
        return _hints_from_signature(target_sig)
    annotations = _read_annotations_direct(target)
    if not annotations:
        return {}
    if any(_has_unresolved_annotation(val) for val in annotations.values()):
        resolved = get_type_hints(target, include_extras=True)
        if any(_has_unresolved_annotation(val) for val in resolved.values()):
            globalns: dict[str, Any] = getattr(target, "__globals__", {})
            return {
                key: _resolve_nested_forward_refs(val, globalns)
                for key, val in resolved.items()
            }
        return resolved
    return annotations


def _extra_required_satisfied_by_kwonly(
    proto: _MethodSignature,
    dep: _MethodSignature,
    p_pos_len: int,
    req_p: int,
    req_d: int,
    d_pos: tuple[str, ...],
) -> bool:
    """Allow extra required pos_or_kw params in dep when proto requires them as kwonly."""
    if req_p != p_pos_len or proto.has_var_pos:
        return False
    proto_req_kwonly = set(proto.kwonly_params) - proto.kwonly_defaults
    dep_posonly_len = len(dep.posonly_params)
    for idx in range(p_pos_len, req_d):
        if idx < dep_posonly_len or d_pos[idx] not in proto_req_kwonly:
            return False
    return True


def _check_positional_compatibility(
    proto: _MethodSignature,
    dep: _MethodSignature,
) -> bool:
    """Verify every valid positional call to proto is valid for dep."""
    if proto.has_var_pos and not dep.has_var_pos:
        return False

    p_pos = proto.posonly_params + proto.pos_or_kw_params
    d_pos = dep.posonly_params + dep.pos_or_kw_params
    req_p = len(p_pos) - proto.pos_defaults_count
    req_d = len(d_pos) - dep.pos_defaults_count

    if req_d > req_p and not _extra_required_satisfied_by_kwonly(
        proto, dep, len(p_pos), req_p, req_d, d_pos
    ):
        return False

    if not dep.has_var_pos and len(d_pos) < len(p_pos):
        return False

    dep_posonly_len = len(dep.posonly_params)
    if proto.has_var_kw:
        for idx in range(min(len(proto.posonly_params), len(d_pos))):
            if idx >= dep_posonly_len:
                return False

    if proto.has_var_pos:
        for idx in range(len(p_pos), len(d_pos)):
            if idx >= dep_posonly_len and d_pos[idx] in proto.kwonly_params:
                return False

    for idx in range(len(proto.posonly_params), len(p_pos)):
        p_name = p_pos[idx]
        if idx < len(d_pos):
            if idx < dep_posonly_len or d_pos[idx] != p_name:
                return False
        else:
            if not dep.has_var_kw and p_name not in dep.kwonly_params:
                return False
            if p_name in dep.kwonly_params and p_name not in dep.kwonly_defaults:
                return False

    return True


def _check_keyword_compatibility(
    proto: _MethodSignature,
    dep: _MethodSignature,
) -> bool:
    """Verify every valid keyword call to proto is valid for dep."""
    if proto.has_var_kw and not dep.has_var_kw:
        return False

    d_pos = dep.posonly_params + dep.pos_or_kw_params
    req_d = len(d_pos) - dep.pos_defaults_count
    dep_pos_or_kw_defaults = {
        d_pos[idx]: idx >= req_d
        for idx in range(len(dep.posonly_params), len(d_pos))
    }
    dep_kwonly_set = set(dep.kwonly_params)
    proto_req_kwonly = set(proto.kwonly_params) - proto.kwonly_defaults

    for dkw in dep.kwonly_params:
        if dkw not in dep.kwonly_defaults and dkw not in proto_req_kwonly:
            return False

    for pkw in proto.kwonly_params:
        p_is_optional = pkw in proto.kwonly_defaults
        if pkw in dep_kwonly_set:
            if p_is_optional and pkw not in dep.kwonly_defaults:
                return False
        elif pkw in dep_pos_or_kw_defaults:
            if p_is_optional and not dep_pos_or_kw_defaults[pkw]:
                return False
        elif not dep.has_var_kw:
            return False

    return True


def _get_return_hint(hints: dict[str, Any]) -> Any:
    """Return normalized return annotation, treating None and omitted as NoneType."""
    ret = hints.get("return", NoneType)
    return NoneType if ret is None else ret


def _get_param_hint(hints: dict[str, Any], name: str) -> Any:
    """Return normalized parameter annotation, defaulting to Any when omitted."""
    if name not in hints:
        return Any
    val = hints[name]
    return NoneType if val is None else val


def _check_positional_type_hints(
    proto: _MethodSignature,
    dep: _MethodSignature,
    proto_hints: dict[str, Any],
    dep_hints: dict[str, Any],
) -> bool:
    """Check type annotations for positional and pos-or-kw protocol parameters."""
    p_pos = proto.posonly_params + proto.pos_or_kw_params
    d_pos = dep.posonly_params + dep.pos_or_kw_params
    posonly_count = len(proto.posonly_params)

    for idx, p_name in enumerate(p_pos):
        p_type = _get_param_hint(proto_hints, p_name)
        if idx < len(d_pos):
            if p_type != _get_param_hint(dep_hints, d_pos[idx]):
                return False
            continue

        if dep.var_pos_name and dep.var_pos_name in dep_hints:
            d_var_pos_type = _get_param_hint(dep_hints, dep.var_pos_name)
            if d_var_pos_type is not Any and p_type != d_var_pos_type:
                return False

        if idx >= posonly_count:
            if p_name in dep.kwonly_params:
                if p_type != _get_param_hint(dep_hints, p_name):
                    return False
            elif dep.var_kw_name and dep.var_kw_name in dep_hints:
                d_var_kw_type = _get_param_hint(dep_hints, dep.var_kw_name)
                if d_var_kw_type is not Any and p_type != d_var_kw_type:
                    return False

    return True


def _check_kwonly_type_hints(
    proto: _MethodSignature,
    dep: _MethodSignature,
    proto_hints: dict[str, Any],
    dep_hints: dict[str, Any],
) -> bool:
    """Check type annotations for keyword-only protocol parameters."""
    dep_named = set(dep.kwonly_params) | set(dep.pos_or_kw_params)
    for kw in proto.kwonly_params:
        p_type = _get_param_hint(proto_hints, kw)
        if kw in dep_named:
            if p_type != _get_param_hint(dep_hints, kw):
                return False
        elif dep.var_kw_name and dep.var_kw_name in dep_hints:
            d_var_kw_type = _get_param_hint(dep_hints, dep.var_kw_name)
            if d_var_kw_type is not Any and p_type != d_var_kw_type:
                return False
    return True


def _check_variadic_type_hints(
    proto: _MethodSignature,
    dep: _MethodSignature,
    proto_hints: dict[str, Any],
    dep_hints: dict[str, Any],
) -> bool:
    """Check type annotations for *args and **kwargs across proto and dep."""
    if proto.has_var_pos and proto.var_pos_name:
        p_var_pos_type = _get_param_hint(proto_hints, proto.var_pos_name)
        if dep.var_pos_name:
            d_var_pos_type = _get_param_hint(dep_hints, dep.var_pos_name)
            if d_var_pos_type is not Any and p_var_pos_type != d_var_pos_type:
                return False
        p_pos_len = len(proto.posonly_params) + len(proto.pos_or_kw_params)
        d_pos = dep.posonly_params + dep.pos_or_kw_params
        for extra_name in d_pos[p_pos_len:]:
            d_extra_type = _get_param_hint(dep_hints, extra_name)
            if d_extra_type is not Any and p_var_pos_type != d_extra_type:
                return False

    if proto.has_var_kw and proto.var_kw_name:
        p_var_kw_type = _get_param_hint(proto_hints, proto.var_kw_name)
        if dep.var_kw_name:
            d_var_kw_type = _get_param_hint(dep_hints, dep.var_kw_name)
            if d_var_kw_type is not Any and p_var_kw_type != d_var_kw_type:
                return False
        proto_kw_names = set(proto.pos_or_kw_params) | set(proto.kwonly_params)
        for extra_name in dep.pos_or_kw_params + dep.kwonly_params:
            if extra_name not in proto_kw_names:
                d_extra_type = _get_param_hint(dep_hints, extra_name)
                if d_extra_type is not Any and p_var_kw_type != d_extra_type:
                    return False

    return True


def _needs_dep_var_kw(
    proto: _MethodSignature,
    dep: _MethodSignature,
    p_pos: tuple[str, ...],
    d_pos: tuple[str, ...],
    dep_named: set[str],
) -> bool:
    if not dep.var_kw_name:
        return False
    if proto.has_var_kw:
        return True
    if any(kw not in dep_named for kw in proto.kwonly_params):
        return True
    start_idx = max(len(d_pos), len(proto.posonly_params))
    return any(name not in dep.kwonly_params for name in p_pos[start_idx:])


def _collect_compared_hint_names(
    proto: _MethodSignature,
    dep: _MethodSignature,
) -> tuple[set[str], set[str]]:
    """Collect parameter and return names that participate in type comparison."""
    p_pos = proto.posonly_params + proto.pos_or_kw_params
    d_pos = dep.posonly_params + dep.pos_or_kw_params
    dep_named = set(dep.kwonly_params) | set(dep.pos_or_kw_params)

    proto_names: set[str] = {"return", *p_pos, *proto.kwonly_params}
    if proto.var_pos_name:
        proto_names.add(proto.var_pos_name)
    if proto.var_kw_name:
        proto_names.add(proto.var_kw_name)

    dep_names: set[str] = {"return", *d_pos[: len(p_pos)]}
    dep_names.update(name for name in proto.pos_or_kw_params if name in dep.kwonly_params)
    dep_names.update(kw for kw in proto.kwonly_params if kw in dep_named)
    if dep.var_pos_name and (len(p_pos) > len(d_pos) or proto.has_var_pos):
        dep_names.add(dep.var_pos_name)
    if dep.var_kw_name and _needs_dep_var_kw(proto, dep, p_pos, d_pos, dep_named):
        dep_names.add(dep.var_kw_name)
    if proto.has_var_pos:
        dep_names.update(d_pos[len(p_pos):])
    if proto.has_var_kw:
        proto_kw_names = set(proto.pos_or_kw_params) | set(proto.kwonly_params)
        dep_names.update(
            name
            for name in dep.pos_or_kw_params + dep.kwonly_params
            if name not in proto_kw_names
        )
    return proto_names, dep_names


def _get_hints_for_names(func: Callable[..., Any], names: set[str]) -> dict[str, Any]:
    """Return hints via fast path, falling back to resolving only compared names."""
    try:
        return get_hints_fast(func)
    except (NameError, AttributeError):
        target = _unwrap_function(func)
        raw = get_raw_annotations(target)
        return {
            name: resolve_annotation(raw[name], target, include_extras=True)
            for name in names
            if name in raw
        }


def _check_type_compatibility(
    proto_sig: _MethodSignature,
    dep_sig: _MethodSignature,
    proto_func: Callable[..., Any],
    dep_func: Callable[..., Any],
) -> bool:
    """Verify parameter and return type annotations are compatible."""
    proto_names, dep_names = _collect_compared_hint_names(proto_sig, dep_sig)
    try:
        proto_hints = _get_hints_for_names(proto_func, proto_names)
        dep_hints = _get_hints_for_names(dep_func, dep_names)
    except (NameError, AttributeError, TypeError):
        return False

    if _get_return_hint(proto_hints) != _get_return_hint(dep_hints):
        return False

    if not proto_hints and not dep_hints:
        return True

    return (
        _check_positional_type_hints(proto_sig, dep_sig, proto_hints, dep_hints)
        and _check_kwonly_type_hints(proto_sig, dep_sig, proto_hints, dep_hints)
        and _check_variadic_type_hints(proto_sig, dep_sig, proto_hints, dep_hints)
    )


def are_method_signatures_compatible(
    proto_method: Callable[..., Any],
    dep_method: Callable[..., Any],
    *,
    is_proto_static: bool = False,
    is_dep_static: bool = False,
) -> bool:
    """Return True when every valid call to proto_method works on dep_method."""
    proto_sig = extract_method_signature(
        proto_method, skip_first_param=not is_proto_static
    )
    dep_sig = extract_method_signature(
        dep_method, skip_first_param=not is_dep_static
    )

    if not _check_positional_compatibility(proto_sig, dep_sig):
        return False
    if not _check_keyword_compatibility(proto_sig, dep_sig):
        return False
    return _check_type_compatibility(proto_sig, dep_sig, proto_method, dep_method)
