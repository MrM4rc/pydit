from collections.abc import Iterable, Iterator, Sequence
import fnmatch
import importlib
import inspect
import pkgutil
from types import ModuleType
from typing import Any

from pydit.core.metadata import InjectableMetadata, get_metadata, normalize_tags
from pydit.exceptions.scan_error import ScanImportException


def _normalize_exclude(exclude: Iterable[str] | str | None) -> tuple[str, ...]:
    if exclude is None:
        return ()
    if isinstance(exclude, str):
        return (exclude,)
    return tuple(exclude)


def _is_excluded(module_name: str, exclude_patterns: tuple[str, ...]) -> bool:
    return any(
        fnmatch.fnmatchcase(module_name, pattern) for pattern in exclude_patterns
    )


def _import_module_checked(module_name: str) -> ModuleType:
    try:
        return importlib.import_module(module_name)
    except Exception as exc:
        raise ScanImportException(module_name, exc) from exc


def _resolve_root_module(
    target: str | ModuleType, exclude_patterns: tuple[str, ...]
) -> ModuleType | None:
    if isinstance(target, str):
        if _is_excluded(target, exclude_patterns):
            return None
        return _import_module_checked(target)

    if isinstance(target, ModuleType):
        if _is_excluded(target.__name__, exclude_patterns):
            return None
        return target

    raise TypeError(
        f"Scan target must be a module name (str) or ModuleType, got {type(target).__name__}."
    )


def _iter_package_modules(
    root_module: ModuleType,
    exclude_patterns: tuple[str, ...],
    visited_modules: set[str],
) -> Iterator[ModuleType]:
    if root_module.__name__ in visited_modules:
        return

    visited_modules.add(root_module.__name__)
    yield root_module

    package_path = getattr(root_module, "__path__", None)
    if package_path is None:
        return

    discovered_modules = sorted(
        pkgutil.iter_modules(package_path, prefix=f"{root_module.__name__}."),
        key=lambda info: info.name,
    )
    for module_info in discovered_modules:
        if _is_excluded(module_info.name, exclude_patterns):
            continue
        if module_info.name in visited_modules:
            continue

        submodule = _import_module_checked(module_info.name)
        yield from _iter_package_modules(submodule, exclude_patterns, visited_modules)


def _matches_tags(
    meta: InjectableMetadata, requested_tags: frozenset[str] | None
) -> bool:
    if requested_tags is None:
        return True
    if not meta.tags:
        return True
    return bool(meta.tags & requested_tags)


def _is_module_owned_target(
    obj: Any, meta: InjectableMetadata, module_name: str
) -> bool:
    if meta.owner_module is not None:
        return meta.owner_module == module_name
    obj_module = getattr(obj, "__module__", None)
    if inspect.isclass(obj) or inspect.isfunction(obj) or inspect.ismethod(obj):
        return obj_module == module_name
    return obj_module in (None, module_name)


def _collect_module_targets(
    module: ModuleType,
    requested_tags: frozenset[str] | None,
    seen_ids: set[int],
) -> list[tuple[Any, InjectableMetadata]]:
    discovered: list[tuple[Any, InjectableMetadata]] = []

    for obj in list(vars(module).values()):
        meta = get_metadata(obj)
        if meta is None:
            continue
        if not _is_module_owned_target(obj, meta, module.__name__):
            continue

        obj_id = id(obj)
        if obj_id in seen_ids:
            continue
        seen_ids.add(obj_id)

        if _matches_tags(meta, requested_tags):
            discovered.append((obj, meta))

    return discovered


def scan_packages(
    targets: Sequence[str | ModuleType],
    *,
    exclude: Iterable[str] | str | None = None,
    tags: Iterable[str] | str | None = None,
) -> list[tuple[Any, InjectableMetadata]]:
    """Walk target packages/modules and return matching injectable targets with metadata."""
    exclude_patterns = _normalize_exclude(exclude)
    requested_tags: frozenset[str] | None = (
        None if tags is None else normalize_tags(tags)
    )

    visited_modules: set[str] = set()
    seen_ids: set[int] = set()
    discovered: list[tuple[Any, InjectableMetadata]] = []

    for target in targets:
        root_module = _resolve_root_module(target, exclude_patterns)
        if root_module is None:
            continue

        for module in _iter_package_modules(
            root_module, exclude_patterns, visited_modules
        ):
            discovered.extend(
                _collect_module_targets(module, requested_tags, seen_ids)
            )

    return discovered
