from enum import Enum
from typing import Literal

from pydit.exceptions.lifetime_conflict import LifetimeConflictException


LifetimeLiteral = Literal["transient", "scoped", "singleton"]


class Lifetime(str, Enum):
    """Supported dependency lifetimes compatible with Python 3.10+."""

    TRANSIENT = "transient"
    SCOPED = "scoped"
    SINGLETON = "singleton"

    def __str__(self) -> str:
        return self.value


def normalize_lifetime(lifetime: Lifetime | LifetimeLiteral | str) -> Lifetime:
    """Convert a lifetime enum or string literal into a Lifetime member."""
    if isinstance(lifetime, Lifetime):
        return lifetime
    if isinstance(lifetime, str):
        return Lifetime(lifetime)
    raise ValueError(f"Invalid lifetime value: {lifetime!r}")


def resolve_call_site_lifetime(
    lifetime: Lifetime | LifetimeLiteral | None,
    singleton: bool,
) -> Lifetime | None:
    """Normalize and validate lifetime and singleton flags at a single call site."""
    if lifetime is not None:
        normalized = normalize_lifetime(lifetime)
        if singleton and normalized is not Lifetime.SINGLETON:
            raise LifetimeConflictException(
                f"Cannot combine singleton=True with lifetime='{normalized}'."
            )
        return normalized
    if singleton:
        return Lifetime.SINGLETON
    return None


def resolve_effective_lifetime(
    registered: Lifetime,
    requested: Lifetime | None,
) -> Lifetime:
    """Compute effective lifetime from registration and lookup lifetimes."""
    if requested is None or requested is registered:
        return registered
    if registered is Lifetime.TRANSIENT:
        return requested
    raise LifetimeConflictException(
        f"Requested lifetime '{requested}' conflicts with registered lifetime '{registered}'."
    )
