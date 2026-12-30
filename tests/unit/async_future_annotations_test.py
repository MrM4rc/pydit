from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator as AbcAsyncGenerator
from collections.abc import AsyncIterator as AbcAsyncIterator
from typing import AsyncGenerator as TypingAsyncGenerator
from typing import AsyncIterator as TypingAsyncIterator
import unittest

from pydit import PyDit
from pydit.exceptions.dependency_not_found import PyDitDependencyNotFoundException


class FutureAsyncClient:
    def __init__(self, label: str) -> None:
        self.label = label


class FutureAbcIterResource:
    def __init__(self, name: str) -> None:
        self.name = name


class FutureTypingIterResource:
    def __init__(self, name: str) -> None:
        self.name = name


class FutureAbcGenResource:
    def __init__(self, name: str) -> None:
        self.name = name


class FutureTypingGenResource:
    def __init__(self, name: str) -> None:
        self.name = name


class FutureStreamItem:
    def __init__(self, value: int) -> None:
        self.value = value


class AsyncFutureAnnotationsTest(unittest.TestCase):
    def test_async_factories_and_generators_with_future_annotations(self) -> None:
        async def scenario() -> None:
            container = PyDit()
            events: list[str] = []

            @container.factory
            async def make_client() -> FutureAsyncClient:
                return FutureAsyncClient(label="future-coro")

            @container.factory(lifetime="scoped")
            async def make_abc_iter() -> AbcAsyncIterator[FutureAbcIterResource]:
                events.append("abc_iter:enter")
                yield FutureAbcIterResource(name="abc-iter")
                events.append("abc_iter:exit")

            @container.factory(lifetime="scoped")
            async def make_typing_iter() -> TypingAsyncIterator[FutureTypingIterResource]:
                events.append("typing_iter:enter")
                yield FutureTypingIterResource(name="typing-iter")
                events.append("typing_iter:exit")

            async def make_abc_gen() -> AbcAsyncGenerator[FutureAbcGenResource, None]:
                events.append("abc_gen:enter")
                yield FutureAbcGenResource(name="abc-gen")
                events.append("abc_gen:exit")

            async def make_typing_gen() -> TypingAsyncGenerator[FutureTypingGenResource, None]:
                events.append("typing_gen:enter")
                yield FutureTypingGenResource(name="typing-gen")
                events.append("typing_gen:exit")

            container.add_factory(make_abc_gen, lifetime="scoped")
            container.add_factory(make_typing_gen, lifetime="scoped")

            async with container.async_scope() as scope:
                client = await scope.aget_value(FutureAsyncClient)
                abc_iter = await scope.aget_value(FutureAbcIterResource)
                typing_iter = await scope.aget_value(FutureTypingIterResource)
                abc_gen = await scope.aget_value(FutureAbcGenResource)
                typing_gen = await scope.aget_value(FutureTypingGenResource)

                self.assertEqual(client.label, "future-coro")
                self.assertEqual(abc_iter.name, "abc-iter")
                self.assertEqual(typing_iter.name, "typing-iter")
                self.assertEqual(abc_gen.name, "abc-gen")
                self.assertEqual(typing_gen.name, "typing-gen")

            self.assertEqual(
                events,
                [
                    "abc_iter:enter",
                    "typing_iter:enter",
                    "abc_gen:enter",
                    "typing_gen:enter",
                    "typing_gen:exit",
                    "abc_gen:exit",
                    "typing_iter:exit",
                    "abc_iter:exit",
                ],
            )

        asyncio.run(scenario())

    def test_regular_async_factory_returning_async_iterator_is_not_unwrapped_with_future_annotations(
        self,
    ) -> None:
        async def scenario() -> None:
            container = PyDit()

            async def produce_stream() -> AbcAsyncIterator[FutureStreamItem]:
                async def _stream() -> AbcAsyncIterator[FutureStreamItem]:
                    yield FutureStreamItem(value=42)

                return _stream()

            container.add_factory(produce_stream, token="future_stream")

            with self.assertRaises(PyDitDependencyNotFoundException):
                await container.aget_value(FutureStreamItem)

            stream = await container.aget_value(token="future_stream")
            items = [item.value async for item in stream]
            self.assertEqual(items, [42])

        asyncio.run(scenario())
