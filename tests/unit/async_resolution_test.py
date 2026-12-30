import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial
import inspect
import types
from typing import (
    Any,
    AsyncGenerator as TypingAsyncGenerator,
    AsyncIterator as TypingAsyncIterator,
    cast,
)
import unittest
from uuid import uuid4

from pydit import (
    AsyncDependencyInSyncContextException,
    CaptiveDependencyException,
    FunctionInject,
    Lifetime,
    LifetimeConflictException,
    NoActiveScopeException,
    PyDit,
    ScopeClosedException,
    default_container,
    injectable_factory,
)
from pydit.exceptions.invalid_factory import InvalidFactoryException
from pydit.types.dependency_proxy import DependencyProxy


# --- Module-level types for forward-ref and circular async dependency tests ---


class ForwardAsyncProduct:
    def __init__(self, label: str) -> None:
        self.label = label


class ForwardAsyncGenResource:
    def __init__(self, tag: str) -> None:
        self.tag = tag


async def make_forward_async_product() -> "ForwardAsyncProduct":
    await asyncio.sleep(0)
    return ForwardAsyncProduct(label="fwd")


async def make_forward_async_gen_resource() -> AsyncIterator[
    "ForwardAsyncGenResource"
]:
    await asyncio.sleep(0)
    yield ForwardAsyncGenResource(tag="fwd-gen")


class AsyncCycleA:
    def __init__(self, peer: "AsyncCycleB") -> None:
        self.peer = peer
        self.name = "A"
        self.id = uuid4()


class AsyncCycleB:
    def __init__(self, peer: AsyncCycleA) -> None:
        self.peer = peer
        self.name = "B"
        self.id = uuid4()


async def make_async_cycle_a(
    peer: AsyncCycleB = FunctionInject(),
) -> AsyncCycleA:
    await asyncio.sleep(0)
    return AsyncCycleA(peer=peer)


async def make_async_cycle_b(
    peer: AsyncCycleA = FunctionInject(),
) -> AsyncCycleB:
    await asyncio.sleep(0)
    return AsyncCycleB(peer=peer)


class AsyncSingletonCycleA:
    def __init__(self, peer: "AsyncSingletonCycleB") -> None:
        self.peer = peer
        self.tag = "SA"
        self.id = uuid4()


class AsyncSingletonCycleB:
    def __init__(self, peer: AsyncSingletonCycleA) -> None:
        self.peer = peer
        self.tag = "SB"
        self.id = uuid4()


async def make_async_singleton_cycle_a(
    peer: AsyncSingletonCycleB = FunctionInject(),
) -> AsyncSingletonCycleA:
    await asyncio.sleep(0)
    return AsyncSingletonCycleA(peer=peer)


async def make_async_singleton_cycle_b(
    peer: AsyncSingletonCycleA = FunctionInject(),
) -> AsyncSingletonCycleB:
    await asyncio.sleep(0)
    return AsyncSingletonCycleB(peer=peer)


class _DummyAsyncCM:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def __aenter__(self) -> str:
        self.events.append("aenter")
        return "entered"

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> bool:
        self.events.append("aexit")
        return False


class _DummyAsyncIter:
    def __init__(self, items: list[int]) -> None:
        self._items = items
        self._idx = 0

    def __aiter__(self) -> "_DummyAsyncIter":
        return self

    async def __anext__(self) -> int:
        if self._idx >= len(self._items):
            raise StopAsyncIteration
        value = self._items[self._idx]
        self._idx += 1
        return value


class _UnitOfWork:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def commit(self) -> None:
        await asyncio.sleep(0)
        self.log.append("commit")

    async def rollback(self) -> None:
        await asyncio.sleep(0)
        self.log.append("rollback")


# --- 1. Registration & kind detection ---


class AsyncRegistrationAndKindTest(unittest.TestCase):
    def setUp(self) -> None:
        default_container.clear()
        self.container = PyDit()

    def tearDown(self) -> None:
        default_container.clear()

    def test_plain_and_generator_async_factory_variants(self) -> None:
        class PlainTarget:
            def __init__(self, value: str) -> None:
                self.value = value

        class CallableObjTarget:
            def __init__(self, value: str) -> None:
                self.value = value

        class GenTarget:
            def __init__(self, value: str) -> None:
                self.value = value

        class GenObjTarget:
            def __init__(self, value: str) -> None:
                self.value = value

        class AsyncCallableFactory:
            async def __call__(self, tag: str = "obj") -> CallableObjTarget:
                await asyncio.sleep(0)
                return CallableObjTarget(tag)

        class AsyncGenCallableFactory:
            async def __call__(self, tag: str = "obj-gen") -> AsyncIterator[GenObjTarget]:
                await asyncio.sleep(0)
                yield GenObjTarget(tag)

        async def make_plain(prefix: str) -> PlainTarget:
            await asyncio.sleep(0)
            return PlainTarget(prefix)

        async def make_gen(prefix: str) -> AsyncIterator[GenTarget]:
            await asyncio.sleep(0)
            yield GenTarget(prefix)

        class DecoratedTarget:
            def __init__(self, value: str) -> None:
                self.value = value

        @self.container.factory(lifetime="singleton")
        async def decorated_plain() -> DecoratedTarget:
            await asyncio.sleep(0)
            return DecoratedTarget("ok")

        @self.container.factory(token="decorated_token")
        async def decorated_token_only():  # type: ignore[no-untyped-def]
            await asyncio.sleep(0)
            return 123

        self.container.add_factory(partial(make_plain, "partial-plain"))
        self.container.add_factory(partial(make_gen, "partial-gen"))
        self.container.add_factory(AsyncCallableFactory())
        self.container.add_factory(AsyncGenCallableFactory())

        async def run() -> None:
            async with self.container.async_scope():
                plain = await self.container.aget_value(PlainTarget)
                callable_obj = await self.container.aget_value(CallableObjTarget)
                gen = await self.container.aget_value(GenTarget)
                gen_obj = await self.container.aget_value(GenObjTarget)
                dec_plain = await self.container.aget_value(DecoratedTarget)
                dec_tok = await self.container.aget_value(token="decorated_token")

                self.assertEqual(plain.value, "partial-plain")
                self.assertEqual(callable_obj.value, "obj")
                self.assertEqual(gen.value, "partial-gen")
                self.assertEqual(gen_obj.value, "obj-gen")
                self.assertEqual(dec_plain.value, "ok")
                self.assertEqual(dec_tok, 123)

        asyncio.run(run())

    def test_scan_registers_injectable_async_factories(self) -> None:
        class ScannedPlain:
            def __init__(self, name: str) -> None:
                self.name = name

        class ScannedGen:
            def __init__(self, name: str) -> None:
                self.name = name

        @injectable_factory(lifetime="singleton")
        async def make_scanned_plain() -> ScannedPlain:
            await asyncio.sleep(0)
            return ScannedPlain("plain")

        @injectable_factory(lifetime="scoped")
        async def make_scanned_gen() -> AsyncIterator[ScannedGen]:
            await asyncio.sleep(0)
            yield ScannedGen("gen")

        module_name = "pydit_test_async_scan_module"
        mod = types.ModuleType(module_name)
        make_scanned_plain.__module__ = module_name
        make_scanned_gen.__module__ = module_name
        mod.make_scanned_plain = make_scanned_plain  # type: ignore[attr-defined]
        mod.make_scanned_gen = make_scanned_gen  # type: ignore[attr-defined]

        registered = self.container.scan(mod)
        self.assertEqual(len(registered), 2)

        async def run() -> None:
            async with self.container.async_scope():
                plain = await self.container.aget_value(ScannedPlain)
                gen = await self.container.aget_value(ScannedGen)
                self.assertEqual(plain.name, "plain")
                self.assertEqual(gen.name, "gen")

        asyncio.run(run())

    def test_return_type_extraction_for_async_iterators_and_generators(self) -> None:
        class AbcIterItem:
            pass

        class TypingIterItem:
            pass

        class AbcGenItem:
            pass

        class TypingGenItem:
            pass

        async def f_abc_iter() -> AsyncIterator[AbcIterItem]:
            yield AbcIterItem()

        async def f_typing_iter() -> TypingAsyncIterator[TypingIterItem]:
            yield TypingIterItem()

        async def f_abc_gen() -> AsyncGenerator[AbcGenItem, None]:
            yield AbcGenItem()

        async def f_typing_gen() -> TypingAsyncGenerator[TypingGenItem, None]:
            yield TypingGenItem()

        self.container.add_factory(f_abc_iter)
        self.container.add_factory(f_typing_iter)
        self.container.add_factory(f_abc_gen)
        self.container.add_factory(f_typing_gen)
        self.container.add_factory(make_forward_async_product)
        self.container.add_factory(make_forward_async_gen_resource)

        async def run() -> None:
            async with self.container.async_scope():
                self.assertIsInstance(
                    await self.container.aget_value(AbcIterItem), AbcIterItem
                )
                self.assertIsInstance(
                    await self.container.aget_value(TypingIterItem), TypingIterItem
                )
                self.assertIsInstance(
                    await self.container.aget_value(AbcGenItem), AbcGenItem
                )
                self.assertIsInstance(
                    await self.container.aget_value(TypingGenItem), TypingGenItem
                )
                fwd = await self.container.aget_value(ForwardAsyncProduct)
                fwd_gen = await self.container.aget_value(ForwardAsyncGenResource)
                self.assertEqual(fwd.label, "fwd")
                self.assertEqual(fwd_gen.tag, "fwd-gen")

        asyncio.run(run())

    def test_token_only_async_factory_without_return_annotation(self) -> None:
        async def untyped_async():  # type: ignore[no-untyped-def]
            await asyncio.sleep(0)
            return {"mode": "async"}

        async def untyped_async_gen():  # type: ignore[no-untyped-def]
            await asyncio.sleep(0)
            yield "streamed"

        self.container.add_factory(untyped_async, token="untyped_async")
        self.container.add_factory(untyped_async_gen, token="untyped_async_gen")

        async def run() -> None:
            async with self.container.async_scope():
                self.assertEqual(
                    await self.container.aget_value(token="untyped_async"),
                    {"mode": "async"},
                )
                self.assertEqual(
                    await self.container.aget_value(token="untyped_async_gen"),
                    "streamed",
                )

        asyncio.run(run())

    def test_regular_async_def_returning_async_iterator_is_not_unwrapped(self) -> None:
        async def produce_stream() -> AsyncIterator[int]:
            await asyncio.sleep(0)

            async def _gen() -> AsyncIterator[int]:
                yield 10
                yield 20

            return _gen()

        self.container.add_factory(produce_stream, token="stream")

        async def run() -> None:
            stream = await self.container.aget_value(token="stream")
            self.assertTrue(inspect.isasyncgen(stream))
            values = [item async for item in stream]
            self.assertEqual(values, [10, 20])

        asyncio.run(run())

    def test_asynccontextmanager_factory_is_not_misclassified_as_generator(
        self,
    ) -> None:
        events: list[str] = []

        @asynccontextmanager
        async def make_cm() -> AsyncIterator[str]:
            events.append("enter")
            try:
                yield "resource"
            finally:
                events.append("exit")

        self.container.add_factory(make_cm, token="cm_factory")
        dep = self.container._dep_resolver.lookup(None, token="cm_factory")
        self.assertFalse(dep.is_generator)
        self.assertFalse(dep.is_async)

        async def run() -> None:
            cm: AbstractAsyncContextManager[str] = await self.container.aget_value(
                token="cm_factory"
            )
            self.assertEqual(events, [])
            async with cm as val:
                self.assertEqual(val, "resource")
                self.assertEqual(events, ["enter"])
            self.assertEqual(events, ["enter", "exit"])

        asyncio.run(run())

    def test_async_factory_returning_non_awaitable_raises_invalid_factory(self) -> None:
        if not hasattr(inspect, "markcoroutinefunction"):
            self.skipTest("inspect.markcoroutinefunction unavailable on this Python.")

        def fake_coro() -> int:
            return 42

        marked = inspect.markcoroutinefunction(fake_coro)
        self.container.add_factory(marked, token="fake_async")

        async def run() -> None:
            with self.assertRaises(InvalidFactoryException):
                await self.container.aget_value(token="fake_async")

        asyncio.run(run())


# --- 2. Async generator lifecycle & exception semantics ---


class AsyncGeneratorLifecycleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.container = PyDit()

    def test_zero_yields_raises_invalid_factory(self) -> None:
        async def empty_gen() -> AsyncIterator[int]:
            if False:  # pragma: no cover
                yield 1

        self.container.add_factory(empty_gen, token="empty")

        async def run() -> None:
            async with self.container.async_scope():
                with self.assertRaises(InvalidFactoryException):
                    await self.container.aget_value(token="empty")

        asyncio.run(run())

    def test_two_yields_raises_invalid_factory_and_closes_generator(self) -> None:
        closed = False

        async def double_gen() -> AsyncIterator[int]:
            nonlocal closed
            try:
                yield 1
                yield 2
            finally:
                closed = True

        self.container.add_factory(double_gen, token="double")

        async def run() -> None:
            with self.assertRaises(InvalidFactoryException):
                async with self.container.async_scope():
                    value = await self.container.aget_value(token="double")
                    self.assertEqual(value, 1)
            self.assertTrue(closed)

        asyncio.run(run())

    def test_exception_in_async_scope_propagates_via_athrow_for_rollback(self) -> None:
        log: list[str] = []

        async def make_uow() -> AsyncIterator[_UnitOfWork]:
            uow = _UnitOfWork(log)
            try:
                yield uow
                await uow.commit()
            except BaseException:
                await uow.rollback()
                raise

        self.container.add_factory(make_uow, lifetime="scoped")

        async def run() -> None:
            with self.assertRaises(ValueError):
                async with self.container.async_scope():
                    await self.container.aget_value(_UnitOfWork)
                    raise ValueError("boom")
            self.assertEqual(log, ["rollback"])

            log.clear()
            async with self.container.async_scope():
                await self.container.aget_value(_UnitOfWork)
            self.assertEqual(log, ["commit"])

        asyncio.run(run())

    def test_cancelled_error_propagates_via_athrow_and_triggers_rollback(self) -> None:
        log: list[str] = []

        async def make_uow() -> AsyncIterator[_UnitOfWork]:
            uow = _UnitOfWork(log)
            try:
                yield uow
                await uow.commit()
            except BaseException:
                await uow.rollback()
                raise

        self.container.add_factory(make_uow, lifetime="scoped")

        async def run() -> None:
            with self.assertRaises(asyncio.CancelledError):
                async with self.container.async_scope():
                    await self.container.aget_value(_UnitOfWork)
                    raise asyncio.CancelledError("cancelled")
            self.assertEqual(log, ["rollback"])

        asyncio.run(run())

    def test_pep479_stop_async_iteration_propagates_unwrapped(self) -> None:
        async def make_res() -> AsyncIterator[str]:
            yield "ok"

        self.container.add_factory(make_res, token="res")

        async def run() -> None:
            with self.assertRaises(StopAsyncIteration):
                async with self.container.async_scope():
                    await self.container.aget_value(token="res")
                    raise StopAsyncIteration("stop")

        asyncio.run(run())

    def test_pep479_stop_iteration_propagates_unwrapped_and_rolls_back(self) -> None:
        log: list[str] = []

        async def make_uow() -> AsyncIterator[_UnitOfWork]:
            uow = _UnitOfWork(log)
            try:
                yield uow
                await uow.commit()
            except BaseException:
                await uow.rollback()
                raise

        self.container.add_factory(make_uow, lifetime="scoped")

        async def run() -> None:
            with self.assertRaises(StopIteration):
                async with self.container.async_scope():
                    await self.container.aget_value(_UnitOfWork)
                    raise StopIteration("stop-sync")
            self.assertEqual(log, ["rollback"])

        asyncio.run(run())

    def test_exception_suppression_returns_true_from_aexit(self) -> None:
        suppressed: list[str] = []

        async def suppressing_gen() -> AsyncIterator[str]:
            try:
                yield "ok"
            except KeyError:
                suppressed.append("handled")

        self.container.add_factory(suppressing_gen, token="sup")

        async def run() -> None:
            scope = self.container.async_scope()
            await scope.__aenter__()
            await scope.aget_value(token="sup")
            handled = await scope.__aexit__(KeyError, KeyError("missing"), None)
            self.assertTrue(handled)
            self.assertEqual(suppressed, ["handled"])

        asyncio.run(run())


# --- 3. Async resolution API & mixed graphs ---


class AsyncResolutionAndMixedGraphsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.container = PyDit()

    def test_aget_value_and_sync_get_value_on_async_scope(self) -> None:
        events: list[str] = []

        class SyncDep:
            def __init__(self) -> None:
                self.id = uuid4()

        async def make_async_dep() -> str:
            await asyncio.sleep(0)
            events.append("async_built")
            return "async-val"

        self.container.add_dependency(SyncDep, lifetime="scoped")
        self.container.add_factory(make_async_dep, token="a")

        async def run() -> None:
            async with self.container.async_scope() as scope:
                s1 = scope.get_value(SyncDep)
                s2 = await scope.aget_value(SyncDep)
                self.assertIs(s1, s2)
                self.assertEqual(await scope.aget_value(token="a"), "async-val")
                self.assertEqual(events, ["async_built"])

        asyncio.run(run())

    def test_mixed_sync_and_async_dependency_graph_with_teardowns(self) -> None:
        events: list[str] = []

        class DbConn:
            def __init__(self, tag: str) -> None:
                self.tag = tag

        class SyncCache:
            def __init__(self, tag: str) -> None:
                self.tag = tag

        class Service:
            def __init__(
                self,
                conn: DbConn = FunctionInject(),
                cache: SyncCache = FunctionInject(),
            ) -> None:
                self.conn = conn
                self.cache = cache

        async def make_conn() -> AsyncIterator[DbConn]:
            events.append("open_db")
            try:
                yield DbConn("pg")
            finally:
                events.append("close_db")

        def make_cache() -> Iterator[SyncCache]:
            events.append("open_cache")
            try:
                yield SyncCache("redis")
            finally:
                events.append("close_cache")

        self.container.add_factory(make_conn, lifetime="scoped")
        self.container.add_factory(make_cache, lifetime="scoped")
        self.container.add_dependency(Service)

        async def run() -> None:
            async with self.container.async_scope():
                svc = await self.container.aget_value(Service)
                self.assertEqual(svc.conn.tag, "pg")
                self.assertEqual(svc.cache.tag, "redis")
                self.assertEqual(events, ["open_db", "open_cache"])
            self.assertEqual(events, ["open_db", "open_cache", "close_cache", "close_db"])

        asyncio.run(run())

    def test_lifetime_conflict_and_captive_dependency_exceptions(self) -> None:
        async def make_scoped_dep() -> str:
            await asyncio.sleep(0)
            return "scoped"

        async def make_singleton_capturing(
            dep: str = FunctionInject(token="scoped_dep"),
        ) -> dict[str, str]:
            await asyncio.sleep(0)
            return {"dep": dep}

        self.container.add_factory(make_scoped_dep, token="scoped_dep", lifetime="scoped")
        self.container.add_factory(
            make_singleton_capturing, token="captive", lifetime="singleton"
        )

        async def run() -> None:
            with self.assertRaises(LifetimeConflictException):
                await self.container.aget_value(
                    token="scoped_dep", lifetime=Lifetime.SINGLETON
                )

            with self.assertRaises(LifetimeConflictException):
                await self.container.aget_value(token="scoped_dep", singleton=True)

            async with self.container.async_scope():
                with self.assertRaises(CaptiveDependencyException):
                    await self.container.aget_value(token="captive")

        asyncio.run(run())

    def test_transient_async_generator_requires_active_async_scope(self) -> None:
        async def make_temp() -> AsyncIterator[str]:
            yield "tmp"

        self.container.add_factory(make_temp, token="tmp")

        async def run() -> None:
            with self.assertRaises(NoActiveScopeException):
                await self.container.aget_value(token="tmp")

        asyncio.run(run())


# --- 4. Concurrency, single-flight locking & multi-loop ---


class AsyncConcurrencyAndLockingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.container = PyDit()

    def test_concurrent_scopes_have_zero_cross_tenant_leakage(self) -> None:
        class TenantId:
            def __init__(self, name: str) -> None:
                self.name = name

        class TenantContext:
            def __init__(self, tenant: TenantId) -> None:
                self.tenant = tenant

        async def make_ctx(
            tenant: TenantId = FunctionInject(),
        ) -> TenantContext:
            await asyncio.sleep(0.01)
            return TenantContext(tenant)

        self.container.add_factory(make_ctx, lifetime="scoped")

        async def resolve_for_tenant(name: str) -> tuple[str, str]:
            async with self.container.async_scope(overrides={TenantId: TenantId(name)}):
                ctx = await self.container.aget_value(TenantContext)
                return name, ctx.tenant.name

        async def run() -> None:
            results = await asyncio.gather(
                *(resolve_for_tenant(f"tenant-{i}") for i in range(10))
            )
            for expected, actual in results:
                self.assertEqual(expected, actual)

        asyncio.run(run())

    def test_single_flight_deduplication_within_same_async_scope(self) -> None:
        session_creations = 0

        class AsyncSession:
            def __init__(self) -> None:
                self.id = uuid4()

        class UserRepo:
            def __init__(self, session: AsyncSession = FunctionInject()) -> None:
                self.session = session

        class OrderRepo:
            def __init__(self, session: AsyncSession = FunctionInject()) -> None:
                self.session = session

        async def make_session() -> AsyncSession:
            nonlocal session_creations
            session_creations += 1
            await asyncio.sleep(0.02)
            return AsyncSession()

        self.container.add_factory(make_session, lifetime="scoped")
        self.container.add_dependency(UserRepo)
        self.container.add_dependency(OrderRepo)

        async def run() -> None:
            async with self.container.async_scope():
                user_repo, order_repo = await asyncio.gather(
                    self.container.aget_value(UserRepo),
                    self.container.aget_value(OrderRepo),
                )
                # Class constructor parameters are injected as DependencyProxy instances.
                self.assertEqual(user_repo.session.id, order_repo.session.id)
                self.assertEqual(user_repo.session, order_repo.session)
                self.assertEqual(session_creations, 1)

        asyncio.run(run())

    def test_nested_async_singletons_do_not_deadlock(self) -> None:
        class SingletonB:
            def __init__(self) -> None:
                self.id = uuid4()

        class SingletonA:
            def __init__(self, b: SingletonB) -> None:
                self.b = b
                self.id = uuid4()

        async def make_b() -> SingletonB:
            await asyncio.sleep(0.01)
            return SingletonB()

        async def make_a(b: SingletonB = FunctionInject()) -> SingletonA:
            await asyncio.sleep(0.01)
            return SingletonA(b)

        self.container.add_factory(make_b, lifetime="singleton")
        self.container.add_factory(make_a, lifetime="singleton")

        async def run() -> None:
            a1, a2, b1 = await asyncio.gather(
                self.container.aget_value(SingletonA),
                self.container.aget_value(SingletonA),
                self.container.aget_value(SingletonB),
            )
            self.assertIs(a1, a2)
            self.assertIs(a1.b, b1)

        asyncio.run(run())

    def test_circular_async_factories_resolve_via_proxy_without_deadlock(self) -> None:
        self.container.add_factory(make_async_cycle_a)
        self.container.add_factory(make_async_cycle_b)
        self.container.add_factory(make_async_singleton_cycle_a, lifetime="singleton")
        self.container.add_factory(make_async_singleton_cycle_b, lifetime="singleton")

        async def run() -> None:
            a = await self.container.aget_value(AsyncCycleA)
            self.assertEqual(a.name, "A")
            self.assertEqual(a.peer.name, "B")
            self.assertEqual(a.peer.peer.name, "A")

            sa = await self.container.aget_value(AsyncSingletonCycleA)
            self.assertEqual(sa.tag, "SA")
            self.assertEqual(sa.peer.tag, "SB")
            self.assertIs(sa.peer.peer.id, sa.id)

        asyncio.run(run())

    def test_singleton_construction_failure_rolls_back_transient_subresource(
        self,
    ) -> None:
        events: list[str] = []
        attempts = 0

        class SubResource:
            def __init__(self, tag: str) -> None:
                self.tag = tag

        class FailingSingleton:
            pass

        async def make_sub() -> AsyncIterator[SubResource]:
            events.append("sub_enter")
            try:
                yield SubResource("s1")
            finally:
                events.append("sub_exit")

        async def make_singleton(
            sub: SubResource = FunctionInject(),
        ) -> FailingSingleton:
            nonlocal attempts
            attempts += 1
            events.append(f"singleton_attempt_{attempts}")
            if attempts == 1:
                raise RuntimeError("init failed")
            return FailingSingleton()

        self.container.add_factory(make_sub, lifetime="transient")
        self.container.add_factory(make_singleton, lifetime="singleton")

        async def run() -> None:
            with self.assertRaises(RuntimeError):
                await self.container.aget_value(FailingSingleton)

            self.assertEqual(events, ["sub_enter", "singleton_attempt_1", "sub_exit"])

            recovered = await self.container.aget_value(FailingSingleton)
            self.assertIsInstance(recovered, FailingSingleton)
            self.assertEqual(
                events,
                [
                    "sub_enter",
                    "singleton_attempt_1",
                    "sub_exit",
                    "sub_enter",
                    "singleton_attempt_2",
                ],
            )
            await self.container.aclose()
            self.assertEqual(events[-1], "sub_exit")

        asyncio.run(run())

    def test_multi_loop_reuse_of_same_container(self) -> None:
        class LoopResource:
            def __init__(self, value: str) -> None:
                self.value = value

        async def make_res() -> LoopResource:
            await asyncio.sleep(0)
            return LoopResource("ok")

        self.container.add_factory(make_res, lifetime="scoped")

        async def run_once() -> str:
            async with self.container.async_scope():
                res = await self.container.aget_value(LoopResource)
                return res.value

        self.assertEqual(asyncio.run(run_once()), "ok")
        self.assertEqual(asyncio.run(run_once()), "ok")
        self.assertEqual(asyncio.run(run_once()), "ok")

    def test_cancelled_waiter_on_async_lock_does_not_leak_or_break_callers(
        self,
    ) -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        creations = 0

        async def slow_singleton() -> dict[str, int]:
            nonlocal creations
            creations += 1
            started.set()
            await release.wait()
            return {"count": creations}

        self.container.add_factory(slow_singleton, token="slow", lifetime="singleton")

        async def run() -> None:
            first = asyncio.create_task(self.container.aget_value(token="slow"))
            await started.wait()

            waiter = asyncio.create_task(self.container.aget_value(token="slow"))
            await asyncio.sleep(0.01)
            waiter.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiter

            release.set()
            res1 = await first
            res2 = await self.container.aget_value(token="slow")
            self.assertIs(res1, res2)
            self.assertEqual(creations, 1)

            loop = asyncio.get_running_loop()
            state = self.container._async_singleton_locks._loop_states.get(loop)
            if state is not None:
                self.assertEqual(state.entries, {})
                self.assertEqual(state.waiting_on, {})

        asyncio.run(run())


# --- 5. Lifecycle, LIFO teardown & atomic sync guards ---


class AsyncLifecycleAndSyncGuardsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.container = PyDit()

    def test_async_context_manager_lifo_teardown_preserves_registry(self) -> None:
        events: list[str] = []

        def sync_first() -> Iterator[str]:
            events.append("enter_1_sync")
            try:
                yield "s1"
            finally:
                events.append("exit_1_sync")

        async def async_second() -> AsyncIterator[str]:
            events.append("enter_2_async")
            try:
                yield "a2"
            finally:
                events.append("exit_2_async")

        def sync_third() -> Iterator[str]:
            events.append("enter_3_sync")
            try:
                yield "s3"
            finally:
                events.append("exit_3_sync")

        self.container.add_factory(sync_first, token="s1", lifetime="singleton")
        self.container.add_factory(async_second, token="a2", lifetime="singleton")
        self.container.add_factory(sync_third, token="s3", lifetime="singleton")

        async def run() -> None:
            async with self.container:
                self.assertEqual(await self.container.aget_value(token="s1"), "s1")
                self.assertEqual(await self.container.aget_value(token="a2"), "a2")
                self.assertEqual(await self.container.aget_value(token="s3"), "s3")

            self.assertEqual(
                events,
                [
                    "enter_1_sync",
                    "enter_2_async",
                    "enter_3_sync",
                    "exit_3_sync",
                    "exit_2_async",
                    "exit_1_sync",
                ],
            )
            self.assertEqual(self.container._singleton_instances, {})

            # Registry stays intact; can re-resolve afterward.
            events.clear()
            self.assertEqual(await self.container.aget_value(token="a2"), "a2")
            await self.container.aclose()
            self.assertEqual(events, ["enter_2_async", "exit_2_async"])

        asyncio.run(run())

    def test_sync_get_value_rejects_direct_transitive_and_inject_async_deps(
        self,
    ) -> None:
        async def async_leaf() -> str:
            await asyncio.sleep(0)
            return "leaf"

        class SyncConsumer:
            def __init__(self, leaf: str = FunctionInject(token="leaf")) -> None:
                self.leaf = leaf

        class InjectConsumer:
            @self.container.inject(token="leaf")
            def leaf(self) -> str: ...  # type: ignore[empty-body]

        self.container.add_factory(async_leaf, token="leaf")
        self.container.add_dependency(SyncConsumer)

        with self.assertRaises(AsyncDependencyInSyncContextException):
            self.container.get_value(token="leaf")

        with self.assertRaises(AsyncDependencyInSyncContextException):
            self.container.get_value(SyncConsumer)

        with self.assertRaises(AsyncDependencyInSyncContextException):
            _ = InjectConsumer().leaf

    def test_sync_get_value_rejects_already_cached_async_and_transitive_singletons(
        self,
    ) -> None:
        async def async_singleton() -> str:
            await asyncio.sleep(0)
            return "as"

        class SyncTransitiveSingleton:
            def __init__(self, dep: str = FunctionInject(token="as")) -> None:
                self.dep = dep

        self.container.add_factory(async_singleton, token="as", lifetime="singleton")
        self.container.add_dependency(SyncTransitiveSingleton, lifetime="singleton")

        async def run() -> None:
            await self.container.aget_value(token="as")
            await self.container.aget_value(SyncTransitiveSingleton)

        asyncio.run(run())

        with self.assertRaises(AsyncDependencyInSyncContextException):
            self.container.get_value(token="as")

        with self.assertRaises(AsyncDependencyInSyncContextException):
            self.container.get_value(SyncTransitiveSingleton)

    def test_sync_scope_get_value_rejects_already_cached_async_transitive_scoped(
        self,
    ) -> None:
        async def async_leaf() -> str:
            await asyncio.sleep(0)
            return "leaf"

        class SyncScopedConsumer:
            def __init__(self, leaf: str = FunctionInject(token="leaf")) -> None:
                self.leaf = leaf

        self.container.add_factory(async_leaf, token="leaf", lifetime="scoped")
        self.container.add_dependency(SyncScopedConsumer, lifetime="scoped")

        async def run() -> None:
            async with self.container.async_scope() as scope:
                await scope.aget_value(SyncScopedConsumer)
                with self.assertRaises(AsyncDependencyInSyncContextException):
                    scope.get_value(SyncScopedConsumer)

        asyncio.run(run())

    def test_atomic_precheck_on_sync_close_and_clear_with_pending_async_teardown(
        self,
    ) -> None:
        events: list[str] = []

        def sync_gen() -> Iterator[str]:
            events.append("sync_enter")
            try:
                yield "sync"
            finally:
                events.append("sync_exit")

        async def async_gen() -> AsyncIterator[str]:
            events.append("async_enter")
            try:
                yield "async"
            finally:
                events.append("async_exit")

        self.container.add_factory(sync_gen, token="s", lifetime="singleton")
        self.container.add_factory(async_gen, token="a", lifetime="singleton")

        async def run() -> None:
            await self.container.aget_value(token="s")
            await self.container.aget_value(token="a")
            self.assertEqual(events, ["sync_enter", "async_enter"])

            with self.assertRaises(AsyncDependencyInSyncContextException):
                self.container.close()
            self.assertEqual(events, ["sync_enter", "async_enter"])
            self.assertEqual(len(self.container._singleton_instances), 2)

            with self.assertRaises(AsyncDependencyInSyncContextException):
                self.container.clear()
            self.assertEqual(events, ["sync_enter", "async_enter"])
            self.assertEqual(len(self.container._singleton_instances), 2)

            await self.container.aclose()
            self.assertEqual(
                events, ["sync_enter", "async_enter", "async_exit", "sync_exit"]
            )
            self.assertEqual(self.container._singleton_instances, {})

            # After aclose(), sync clear() succeeds cleanly.
            self.container.clear()

        asyncio.run(run())

    def test_sync_scope_rejects_scoped_and_transient_async_yield(self) -> None:
        async def scoped_gen() -> AsyncIterator[str]:
            yield "scoped"

        async def transient_gen() -> AsyncIterator[str]:
            yield "transient"

        self.container.add_factory(scoped_gen, token="sg", lifetime="scoped")
        self.container.add_factory(transient_gen, token="tg", lifetime="transient")

        async def run() -> None:
            with self.container.scope():
                with self.assertRaises(AsyncDependencyInSyncContextException):
                    await self.container.aget_value(token="sg")
                with self.assertRaises(AsyncDependencyInSyncContextException):
                    await self.container.aget_value(token="tg")

        asyncio.run(run())

    def test_singleton_async_yield_in_sync_scope_attaches_to_container(self) -> None:
        events: list[str] = []

        async def singleton_gen() -> AsyncIterator[str]:
            events.append("enter")
            try:
                yield "singleton"
            finally:
                events.append("exit")

        self.container.add_factory(singleton_gen, token="sg", lifetime="singleton")

        async def run() -> None:
            with self.container.scope():
                val = await self.container.aget_value(token="sg")
                self.assertEqual(val, "singleton")
            # Sync scope exited without running singleton teardown.
            self.assertEqual(events, ["enter"])
            await self.container.aclose()
            self.assertEqual(events, ["enter", "exit"])

        asyncio.run(run())

    def test_sync_override_shadows_async_factory_in_sync_scope(self) -> None:
        async def async_dep() -> str:
            await asyncio.sleep(0)
            return "async"

        self.container.add_factory(async_dep, token="dep")

        with self.container.scope(overrides={"dep": "sync-override"}):
            self.assertEqual(self.container.get_value(token="dep"), "sync-override")

    def test_concurrent_aclose_calls_preserve_strict_lifo_order(self) -> None:
        events: list[str] = []

        async def first_gen() -> AsyncIterator[str]:
            try:
                yield "first"
            finally:
                events.append("exit_1_start")
                await asyncio.sleep(0.01)
                events.append("exit_1_end")

        async def second_gen() -> AsyncIterator[str]:
            try:
                yield "second"
            finally:
                events.append("exit_2_start")
                await asyncio.sleep(0.01)
                events.append("exit_2_end")

        self.container.add_factory(first_gen, token="first", lifetime="singleton")
        self.container.add_factory(second_gen, token="second", lifetime="singleton")

        async def run() -> None:
            await self.container.aget_value(token="first")
            await self.container.aget_value(token="second")
            await asyncio.gather(self.container.aclose(), self.container.aclose())
            self.assertEqual(
                events,
                ["exit_2_start", "exit_2_end", "exit_1_start", "exit_1_end"],
            )
            self.assertEqual(self.container._singleton_instances, {})

        asyncio.run(run())

    def test_sync_close_and_clear_rejected_while_aclose_is_inflight(self) -> None:
        closing_started = asyncio.Event()
        release_close = asyncio.Event()
        sync_exited = False

        def sync_gen() -> Iterator[str]:
            nonlocal sync_exited
            try:
                yield "sync"
            finally:
                sync_exited = True

        async def async_gen() -> AsyncIterator[str]:
            try:
                yield "async"
            finally:
                closing_started.set()
                await release_close.wait()

        self.container.add_factory(sync_gen, token="sync_dep", lifetime="singleton")
        self.container.add_factory(async_gen, token="async_dep", lifetime="singleton")

        async def run() -> None:
            await self.container.aget_value(token="sync_dep")
            await self.container.aget_value(token="async_dep")

            aclose_task = asyncio.create_task(self.container.aclose())
            await closing_started.wait()

            with self.assertRaises(AsyncDependencyInSyncContextException):
                self.container.close()
            with self.assertRaises(AsyncDependencyInSyncContextException):
                self.container.clear()
            self.assertFalse(sync_exited)
            self.assertIsNotNone(self.container._registry.get_by_token("sync_dep"))

            release_close.set()
            await aclose_task
            self.assertTrue(sync_exited)
            self.assertEqual(self.container._singleton_instances, {})

        asyncio.run(run())


# --- 6. Mixed scope nesting & closed-scope guards ---


class AsyncScopeNestingAndGuardsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.container = PyDit()

    def test_nested_sync_and_async_scopes_shadow_overrides_and_cleanup(self) -> None:
        events: list[str] = []

        async def async_res() -> AsyncIterator[str]:
            events.append("async_enter")
            try:
                yield "a"
            finally:
                events.append("async_exit")

        def sync_res() -> Iterator[str]:
            events.append("sync_enter")
            try:
                yield "s"
            finally:
                events.append("sync_exit")

        self.container.add_factory(async_res, token="ares", lifetime="scoped")
        self.container.add_factory(sync_res, token="sres", lifetime="scoped")

        async def run() -> None:
            async with self.container.async_scope(overrides={"cfg": "outer"}):
                self.assertEqual(await self.container.aget_value(token="ares"), "a")
                self.assertEqual(await self.container.aget_value(token="cfg"), "outer")

                with self.container.scope(overrides={"cfg": "inner"}):
                    self.assertEqual(self.container.get_value(token="cfg"), "inner")
                    self.assertEqual(self.container.get_value(token="sres"), "s")

                self.assertIn("sync_exit", events)
                self.assertNotIn("async_exit", events)
                self.assertEqual(await self.container.aget_value(token="cfg"), "outer")

            self.assertIn("async_exit", events)

            events.clear()
            with self.container.scope(overrides={"cfg": "sync-outer"}):
                self.assertEqual(self.container.get_value(token="cfg"), "sync-outer")
                async with self.container.async_scope(
                    overrides={"cfg": "async-inner"}
                ):
                    self.assertEqual(
                        await self.container.aget_value(token="cfg"), "async-inner"
                    )
                    self.assertEqual(await self.container.aget_value(token="ares"), "a")
                self.assertIn("async_exit", events)
                self.assertEqual(self.container.get_value(token="cfg"), "sync-outer")

        asyncio.run(run())

    def test_closed_async_scope_guards_idempotency_and_reentry(self) -> None:
        self.container.add_dependency("v", token="k")

        async def run() -> None:
            scope = self.container.async_scope()
            async with scope:
                with self.assertRaises(RuntimeError):
                    async with scope:
                        pass
                self.assertEqual(await scope.aget_value(token="k"), "v")

            # Idempotent aclose
            await scope.aclose()
            await scope.aclose()

            with self.assertRaises(ScopeClosedException):
                await scope.aget_value(token="k")

            with self.assertRaises(ScopeClosedException):
                scope.get_value(token="k")

            with self.assertRaises(ScopeClosedException):
                async with scope:
                    pass

        asyncio.run(run())

    def test_inject_property_in_async_scope_respects_overrides_and_rejects_async_cached_scoped(
        self,
    ) -> None:
        async def async_leaf() -> str:
            await asyncio.sleep(0)
            return "leaf"

        class ScopedSyncConsumer:
            def __init__(self, leaf: str = FunctionInject(token="leaf")) -> None:
                self.leaf = leaf

        class PropertyHolder:
            @self.container.inject(token="tenant")
            def tenant(self) -> str: ...  # type: ignore[empty-body]

            @self.container.inject()
            def consumer(self) -> ScopedSyncConsumer: ...  # type: ignore[empty-body]

        self.container.add_factory(async_leaf, token="leaf", lifetime="scoped")
        self.container.add_dependency(ScopedSyncConsumer, lifetime="scoped")
        holder = PropertyHolder()

        async def run() -> None:
            async with self.container.async_scope(overrides={"tenant": "t1"}):
                self.assertEqual(holder.tenant, "t1")
                await self.container.aget_value(ScopedSyncConsumer)
                with self.assertRaises(AsyncDependencyInSyncContextException):
                    _ = holder.consumer

            async with self.container.async_scope(overrides={"tenant": "t2"}):
                self.assertEqual(holder.tenant, "t2")

        asyncio.run(run())

    def test_concurrent_async_scope_closure_during_inflight_resolution_closes_yielded_resource(
        self,
    ) -> None:
        started = asyncio.Event()
        proceed = asyncio.Event()
        events: list[str] = []

        async def slow_scoped_gen() -> AsyncIterator[str]:
            events.append("before_wait")
            started.set()
            await proceed.wait()
            events.append("yielding")
            try:
                yield "resource"
            finally:
                events.append("closed")

        self.container.add_factory(slow_scoped_gen, token="slow_gen", lifetime="scoped")

        async def run() -> None:
            scope = self.container.async_scope()
            await scope.__aenter__()

            resolver_task = asyncio.create_task(scope.aget_value(token="slow_gen"))
            await started.wait()

            await scope.aclose()
            proceed.set()

            with self.assertRaises(ScopeClosedException):
                await resolver_task

            self.assertEqual(events, ["before_wait", "yielding", "closed"])

        asyncio.run(run())


# --- 7. Async injected functions & DependencyProxy ---


class AsyncInjectedFunctionAndProxyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.container = PyDit()

    def test_aget_value_on_async_function_resolves_params_eagerly_and_unwraps_proxy(
        self,
    ) -> None:
        async def make_prefix() -> str:
            await asyncio.sleep(0)
            return "hello"

        async def greet(
            name: str,
            prefix: str = FunctionInject(token="prefix"),
        ) -> str:
            self.assertNotIsInstance(prefix, DependencyProxy)
            return f"{prefix}, {name}"

        self.container.add_factory(make_prefix, token="prefix")
        self.container.add_dependency(greet)

        async def run() -> None:
            async with self.container.async_scope():
                bound = await self.container.aget_value(greet)
            # Resolved eagerly inside the async_scope, works even after scope exits.
            self.assertEqual(await bound("world"), "hello, world")

            async with self.container.async_scope(overrides={"prefix": "hi"}):
                bound_override = await self.container.aget_value(greet)
            self.assertEqual(await bound_override("world"), "hi, world")

        asyncio.run(run())

    def test_sync_get_value_on_async_function_with_sync_deps_still_works(self) -> None:
        self.container.add_dependency("sync-prefix", token="prefix")

        async def greet(
            name: str,
            prefix: str = FunctionInject(token="prefix"),
        ) -> str:
            return f"{prefix}:{name}"

        self.container.add_dependency(greet)
        bound = self.container.get_value(greet)
        self.assertEqual(asyncio.run(bound("pydit")), "sync-prefix:pydit")

    def test_dependency_proxy_forwards_async_dunders_and_is_not_awaitable(self) -> None:
        events: list[str] = []
        cm_proxy = DependencyProxy(_DummyAsyncCM(events))
        iter_proxy = DependencyProxy(_DummyAsyncIter([1, 2, 3]))

        self.assertFalse(inspect.isawaitable(cm_proxy))
        self.assertFalse(inspect.isawaitable(iter_proxy))

        async def run() -> None:
            async with cm_proxy as val:
                self.assertEqual(val, "entered")
            self.assertEqual(events, ["aenter", "aexit"])

            collected: list[int] = []
            async for item in iter_proxy:
                collected.append(item)
            self.assertEqual(collected, [1, 2, 3])

            single_iter = DependencyProxy(_DummyAsyncIter([99]))
            self.assertEqual(await anext(cast(Any, single_iter)), 99)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
