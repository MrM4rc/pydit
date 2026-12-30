from collections.abc import AsyncGenerator, Iterator, Sequence
from contextlib import AbstractAsyncContextManager, contextmanager
import inspect
from types import TracebackType
from typing import Any, Callable, cast

from pydit.exceptions.invalid_factory import InvalidFactoryException
from pydit.utils.annotations import get_signature_safe


def invoke_factory(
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
def generator_factory_cm(
    factory: Callable[..., Any],
    resolved_args: Sequence[Any],
) -> Iterator[Any]:
    """Wrap a sync generator factory with contextlib.contextmanager semantics."""
    gen = invoke_factory(factory, resolved_args)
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
            raise
        except BaseException as exc:
            _throw_into_generator(gen, exc)
        else:
            _advance_generator_after_normal_exit(gen)
    finally:
        gen.close()


class _AsyncGeneratorFactoryContextManager(AbstractAsyncContextManager[Any]):
    """Wrap an async generator factory with asynccontextmanager semantics."""

    def __init__(self, agen: AsyncGenerator[Any, Any]) -> None:
        self._agen = agen

    async def __aenter__(self) -> Any:
        try:
            return await self._agen.__anext__()
        except StopAsyncIteration as exc:
            await self._agen.aclose()
            raise InvalidFactoryException(
                "Async generator factory did not yield a value."
            ) from exc
        except BaseException:
            await self._agen.aclose()
            raise

    async def _advance_after_normal_exit(self) -> bool:
        try:
            await self._agen.__anext__()
        except StopAsyncIteration:
            return False
        raise InvalidFactoryException(
            "Async generator factory must yield exactly once."
        )

    async def _throw_exception(
        self, exc_val: BaseException, exc_tb: TracebackType | None
    ) -> bool:
        try:
            await self._agen.athrow(exc_val)
        except StopAsyncIteration as stop_exc:
            return stop_exc is not exc_val
        except RuntimeError as rt_exc:
            if rt_exc is exc_val:
                return False
            if (
                isinstance(exc_val, (StopIteration, StopAsyncIteration))
                and rt_exc.__cause__ is exc_val
            ):
                if exc_tb is not None:
                    exc_val.__traceback__ = exc_tb
                return False
            raise
        except BaseException as new_exc:
            if new_exc is not exc_val:
                raise
            return False
        raise InvalidFactoryException(
            "Async generator factory must yield exactly once."
        )

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        try:
            if exc_type is None:
                return await self._advance_after_normal_exit()
            if exc_val is None:
                exc_val = exc_type()
            return await self._throw_exception(exc_val, exc_tb)
        finally:
            await self._agen.aclose()


def async_generator_factory_cm(
    factory: Callable[..., Any],
    resolved_args: Sequence[Any],
) -> AbstractAsyncContextManager[Any]:
    """Wrap an async generator factory into an async context manager."""
    agen = invoke_factory(factory, resolved_args)
    if not inspect.isasyncgen(agen):
        raise InvalidFactoryException(
            "Async generator factory did not return an async generator object."
        )
    return _AsyncGeneratorFactoryContextManager(cast(AsyncGenerator[Any, Any], agen))
