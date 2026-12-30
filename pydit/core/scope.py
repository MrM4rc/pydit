from collections.abc import Mapping
from contextlib import AbstractContextManager
from contextvars import Token
import inspect
import threading
from types import TracebackType
from typing import TYPE_CHECKING, Any, Callable, TypeVar

from pydit.core.lifetimes import Lifetime, LifetimeLiteral
from pydit.core.teardown import TeardownStack
from pydit.exceptions.scope_closed import ScopeClosedException

if TYPE_CHECKING:
    from pydit.core import PyDit


R = TypeVar("R")


class Scope:
    """Isolated execution scope backed by a container-local ContextVar and LIFO teardown stack."""

    def __init__(
        self,
        container: "PyDit",
        overrides: Mapping[type[Any] | str, Any] | None = None,
    ) -> None:
        self._container = container
        self._overrides: dict[type[Any] | str, Any] = (
            dict(overrides) if overrides is not None else {}
        )
        self._parent: Scope | None = None
        self._scoped_instances: dict[Any, Any] = {}
        self._teardown_stack = TeardownStack()
        self._lock = threading.RLock()
        self._closed = False
        self._entered = False
        self._context_token: Token[Scope | None] | None = None

    @property
    def is_closed(self) -> bool:
        """Return True after the scope has been exited or closed."""
        with self._lock:
            return self._closed

    def __enter__(self) -> "Scope":
        with self._lock:
            if self._closed:
                raise ScopeClosedException()
            if self._entered:
                raise RuntimeError(
                    "Scope is already active and cannot be re-entered."
                )
            self._entered = True
            self._parent = self._container._current_scope.get()
            self._context_token = self._container._current_scope.set(self)
        return self

    def _try_reset_context_token(self) -> None:
        with self._lock:
            context_token = self._context_token
            if context_token is None:
                return
            if self._container._current_scope.get() is not self:
                return
            try:
                self._container._current_scope.reset(context_token)
            except ValueError:
                return
            self._context_token = None

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        with self._lock:
            if self._closed:
                already_closed = True
            else:
                already_closed = False
                self._closed = True
        if already_closed:
            self._try_reset_context_token()
            return False
        try:
            return self._teardown_stack.close(exc_type, exc_val, exc_tb)
        finally:
            with self._lock:
                self._scoped_instances.clear()
                self._parent = None
                self._entered = False
            self._try_reset_context_token()

    def close(self) -> None:
        """Close the scope and execute all registered teardowns in LIFO order."""
        self.__exit__(None, None, None)

    def get_value(
        self,
        type_: type[R] | Callable[..., Any] | None = None,
        token: str | None = None,
        singleton: bool = False,
        lifetime: Lifetime | LifetimeLiteral | None = None,
    ) -> R:
        """Resolve a dependency explicitly against this scope."""
        if self.is_closed:
            raise ScopeClosedException()
        return self._container._get_value_in_scope(
            type_=type_,
            token=token,
            singleton=singleton,
            lifetime=lifetime,
            target_scope=self,
        )

    def lookup_override(
        self, type_: Any, token: str | None
    ) -> tuple[bool, Any]:
        """Search this scope and parent scopes for a matching override constant."""
        current: Scope | None = self
        while current is not None:
            if current._overrides:
                found, value = self._match_overrides(
                    current._overrides, type_, token
                )
                if found:
                    return True, value
            current = current._parent
        return False, None

    def _match_overrides(
        self,
        overrides: dict[type[Any] | str, Any],
        type_: Any,
        token: str | None,
    ) -> tuple[bool, Any]:
        if token:
            if token in overrides:
                return True, overrides[token]
            return False, None

        if type_ is None:
            return False, None

        found, value = self._match_exact_type(overrides, type_)
        if found:
            return True, value

        if not inspect.isclass(type_) or type_ is object:
            return False, None

        return self._match_class_override(overrides, type_)

    def _match_exact_type(
        self, overrides: dict[type[Any] | str, Any], type_: Any
    ) -> tuple[bool, Any]:
        try:
            if type_ in overrides:
                return True, overrides[type_]
        except TypeError:
            pass
        return False, None

    def _match_class_override(
        self, overrides: dict[type[Any] | str, Any], type_: type[Any]
    ) -> tuple[bool, Any]:
        items = list(reversed(list(overrides.items())))
        for key, value in items:
            if inspect.isclass(key) and type_ in key.__mro__:
                return True, value

        resolver = self._container._dep_resolver
        for key, value in items:
            if inspect.isclass(key) and resolver.is_class_compatible(type_, key):
                return True, value

        return False, None

    def _get_cached(self, key: Any) -> tuple[bool, Any]:
        with self._lock:
            if key in self._scoped_instances:
                return True, self._scoped_instances[key]
            return False, None

    def _set_cached(self, key: Any, value: Any) -> None:
        with self._lock:
            if self._closed:
                raise ScopeClosedException()
            self._scoped_instances[key] = value

    def _register_teardown(self, cm: AbstractContextManager[Any]) -> None:
        with self._lock:
            if self._closed:
                raise ScopeClosedException()
            self._teardown_stack.push_sync(cm)
