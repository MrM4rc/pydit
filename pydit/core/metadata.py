from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any


PYDIT_METADATA_ATTR = "__pydit_injectable__"


@dataclass(frozen=True)
class InjectableMetadata:
    """Discovery metadata attached to targets decorated with @injectable or @injectable_factory."""

    token: str | None = None
    is_factory: bool = False
    tags: frozenset[str] = field(default_factory=frozenset)


def normalize_tags(tags: Iterable[str] | str | None) -> frozenset[str]:
    """Normalize a tag string or iterable of tags into a frozenset."""
    if tags is None:
        return frozenset()
    if isinstance(tags, str):
        return frozenset((tags,))
    return frozenset(tags)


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
