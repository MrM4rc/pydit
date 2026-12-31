from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import threading
from typing import Any

from pydit.core.lifetimes import Lifetime


PYDIT_METADATA_ATTR = "__pydit_injectable__"
_scan_state = threading.local()


@dataclass(frozen=True)
class InjectableMetadata:
    """Discovery metadata attached to targets decorated with @injectable or @injectable_factory."""

    token: str | None = None
    is_factory: bool = False
    tags: frozenset[str] = field(default_factory=frozenset)
    owner_module: str | None = None
    lifetime: Lifetime = Lifetime.TRANSIENT


def is_default_registration_suppressed() -> bool:
    """Return True while the current thread is executing PyDit.scan()."""
    return getattr(_scan_state, "depth", 0) > 0


@contextmanager
def suppress_default_registration() -> Iterator[None]:
    """Temporarily suppress implicit registration into default_container during scan()."""
    current_depth = getattr(_scan_state, "depth", 0)
    _scan_state.depth = current_depth + 1
    try:
        yield
    finally:
        _scan_state.depth = current_depth


def normalize_tags(tags: Iterable[str] | str | None) -> frozenset[str]:
    """Normalize a tag string or iterable of tags into a frozenset."""
    if tags is None:
        return frozenset()
    if isinstance(tags, str):
        return frozenset((tags,)) if tags else frozenset()
    return frozenset(tag for tag in tags if tag)


def attach_metadata(target: Any, metadata: InjectableMetadata) -> None:
    """Attach discovery metadata to target if it supports custom attributes."""
    try:
        setattr(target, PYDIT_METADATA_ATTR, metadata)
    except (AttributeError, TypeError):
        # Imperative calls may pass literals, None, or built-in dicts that reject attributes.
        return


def get_metadata(target: Any) -> InjectableMetadata | None:
    """Return discovery metadata defined directly on target, avoiding MRO inheritance."""
    try:
        target_dict = vars(target)
    except TypeError:
        return None

    meta = target_dict.get(PYDIT_METADATA_ATTR)
    if isinstance(meta, InjectableMetadata):
        return meta
    return None
