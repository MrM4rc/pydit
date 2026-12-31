from abc import ABC, abstractmethod
import asyncio
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
import sys
import threading
import types
from typing import Any, Generator as TypingGenerator, Iterator as TypingIterator, Protocol, cast
import unittest
from uuid import uuid4

from pydit import (
    CaptiveDependencyException,
    FunctionInject,
    Lifetime,
    LifetimeConflictException,
    NoActiveScopeException,
    PyDit,
    Scope,
    ScopeClosedException,
    default_container,
    injectable,
    injectable_factory,
)
from pydit.exceptions.circular_factory_dependency import (
    CircularFactoryDependencyException,
)
from pydit.exceptions.custom import CustomException
from pydit.exceptions.invalid_factory import InvalidFactoryException
from pydit.types.dependency_proxy import DependencyProxy


def _unwrap(value: Any) -> Any:
    while isinstance(value, DependencyProxy):
        value = object.__getattribute__(value, "_pydit_value")
    return value


class _CycSingleton:
    def __init__(self, a: "_CycScoped" = FunctionInject()) -> None:
        self.a = a


class _CycScoped:
    def __init__(self, s: _CycSingleton = FunctionInject()) -> None:
        self.s = s


# --- Module-level helpers for forward references / circular graphs / factories ---


class _ScopedCycleA:
    def __init__(self, b: "_ScopedCycleB" = FunctionInject()) -> None:
        self.b = b
        self.id = uuid4()


class _ScopedCycleB:
    def __init__(self, a: _ScopedCycleA = FunctionInject()) -> None:
        self.a = a
        self.id = uuid4()


class _ScopedGenCycleTarget:
    def __init__(self, owner: "_ScopedGenCycleOwner") -> None:
        self.owner = owner
        self.id = uuid4()
        self.closed = False


class _ScopedGenCycleOwner:
    def __init__(
        self, target: _ScopedGenCycleTarget = FunctionInject()
    ) -> None:
        self.target = target
        self.id = uuid4()


def _make_scoped_gen_cycle_target(
    owner: _ScopedGenCycleOwner = FunctionInject(),
) -> Iterator[_ScopedGenCycleTarget]:
    target = _ScopedGenCycleTarget(owner=owner)
    try:
        yield target
    finally:
        target.closed = True


class _ContextManagerResource:
    def __init__(self) -> None:
        self.entered = False
        self.exited = False
        self.exc_seen: type[BaseException] | None = None

    def __enter__(self) -> "_ContextManagerResource":
        self.entered = True
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> bool:
        self.exited = True
        self.exc_seen = exc_type
        return False


class _ProxyHolder:
    def __init__(
        self, resource: _ContextManagerResource = FunctionInject()
    ) -> None:
        self.resource = resource


def _make_cm_resource(
    holder: _ProxyHolder = FunctionInject(),
) -> _ContextManagerResource:
    _ = holder
    return _ContextManagerResource()


class LifetimeEnumAndMatrixTest(unittest.TestCase):
    def test_lifetime_enum_values_and_str_representation(self) -> None:
        self.assertEqual(str(Lifetime.TRANSIENT), "transient")
        self.assertEqual(str(Lifetime.SCOPED), "scoped")
        self.assertEqual(str(Lifetime.SINGLETON), "singleton")
        self.assertEqual(Lifetime("scoped"), Lifetime.SCOPED)
        self.assertIsInstance(Lifetime.SCOPED, str)

        class Dummy:
            pass

        with self.assertRaises(ValueError):
            container = PyDit()
            container.add_dependency(Dummy, lifetime="invalid")  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            FunctionInject(token="x", lifetime="invalid")  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            container = PyDit()
            container.get_value(token="x", lifetime="invalid")  # type: ignore[arg-type]

    def test_new_exceptions_inherit_from_custom_exception(self) -> None:
        for exc_cls in (
            NoActiveScopeException,
            ScopeClosedException,
            CaptiveDependencyException,
            LifetimeConflictException,
        ):
            self.assertTrue(issubclass(exc_cls, CustomException))

    def test_rejects_non_callable_scoped_at_registration_time(self) -> None:
        container = PyDit()
        with self.assertRaises(LifetimeConflictException):
            container.add_dependency({"k": "v"}, token="cfg", lifetime="scoped")

        with self.assertRaises(LifetimeConflictException):
            container.add_dependency("plain", token="str", lifetime=Lifetime.SCOPED)

        with self.assertRaises(LifetimeConflictException):
            injectable({"k": "v"}, token="bad_scoped_cfg", lifetime="scoped")

    def test_same_call_site_conflict_matrix(self) -> None:
        class Service:
            pass

        container = PyDit()
        container.add_dependency(Service)

        with self.assertRaises(LifetimeConflictException):
            FunctionInject(Service, singleton=True, lifetime="transient")

        with self.assertRaises(LifetimeConflictException):
            FunctionInject(Service, singleton=True, lifetime="scoped")

        with self.assertRaises(LifetimeConflictException):
            container.get_value(Service, singleton=True, lifetime="transient")

        with self.assertRaises(LifetimeConflictException):
            container.get_value(Service, singleton=True, lifetime="scoped")

        with self.assertRaises(LifetimeConflictException):
            container.inject(singleton=True, lifetime="scoped")

        with self.assertRaises(LifetimeConflictException):
            container.inject(singleton=True, lifetime="transient")

        # Matching singleton=True with lifetime="singleton" is allowed.
        self.assertIsNotNone(
            container.get_value(Service, singleton=True, lifetime="singleton")
        )

    def test_registered_vs_lookup_lifetime_precedence_matrix(self) -> None:
        class TransientSvc:
            def __init__(self) -> None:
                self.id = uuid4()

        class ScopedSvc:
            def __init__(self) -> None:
                self.id = uuid4()

        class SingletonSvc:
            def __init__(self) -> None:
                self.id = uuid4()

        container = PyDit()
        container.add_dependency(TransientSvc, lifetime="transient")
        container.add_dependency(ScopedSvc, lifetime="scoped")
        container.add_dependency(SingletonSvc, lifetime="singleton")

        # Transient + lookup singleton -> singleton (v1.2.0 backward compatibility).
        s1 = container.get_value(TransientSvc, singleton=True)
        s2 = container.get_value(TransientSvc, lifetime="singleton")
        self.assertIs(s1, s2)

        # Transient + lookup scoped -> scoped within active scope.
        with self.assertRaises(NoActiveScopeException):
            container.get_value(TransientSvc, lifetime="scoped")

        with container.scope():
            t_sc_1 = container.get_value(TransientSvc, lifetime="scoped")
            t_sc_2 = container.get_value(TransientSvc, lifetime="scoped")
            self.assertIs(t_sc_1, t_sc_2)
            self.assertIsNot(t_sc_1, s1)

            # Scoped + explicit singleton or transient -> LifetimeConflictException.
            with self.assertRaises(LifetimeConflictException):
                container.get_value(ScopedSvc, singleton=True)
            with self.assertRaises(LifetimeConflictException):
                container.get_value(ScopedSvc, lifetime="singleton")
            with self.assertRaises(LifetimeConflictException):
                container.get_value(ScopedSvc, lifetime="transient")

            # Singleton + explicit scoped or transient -> LifetimeConflictException.
            with self.assertRaises(LifetimeConflictException):
                container.get_value(SingletonSvc, lifetime="scoped")
            with self.assertRaises(LifetimeConflictException):
                container.get_value(SingletonSvc, lifetime="transient")

            # Inherit registered lifetime (lifetime=None) works cleanly.
            self.assertIs(
                container.get_value(ScopedSvc),
                container.get_value(ScopedSvc),
            )
            self.assertIs(
                container.get_value(SingletonSvc),
                container.get_value(SingletonSvc),
            )

    def test_decorator_factory_and_injectable_factory_lifetimes(self) -> None:
        class Product:
            def __init__(self) -> None:
                self.id = uuid4()

        container = PyDit()

        @container.factory(lifetime="scoped")
        def make_product() -> Product:
            return Product()

        with container.scope():
            p1 = container.get_value(Product)
            p2 = container.get_value(Product)
            self.assertIs(p1, p2)

        with container.scope():
            p3 = container.get_value(Product)
            self.assertIsNot(p1, p3)

        # Verify default_container decorators preserve lifetime.
        token_cls = f"test_default_scoped_cls_{uuid4().hex}"
        token_fn = f"test_default_scoped_fn_{uuid4().hex}"
        try:
            @injectable(token=token_cls, lifetime="scoped")
            class DefaultScopedCls:
                def __init__(self) -> None:
                    self.id = uuid4()

            @injectable_factory(token=token_fn, lifetime="scoped")
            def make_default_scoped() -> DefaultScopedCls:
                return DefaultScopedCls()

            with default_container.scope():
                a1 = default_container.get_value(token=token_cls)
                a2 = default_container.get_value(token=token_cls)
                b1 = default_container.get_value(token=token_fn)
                b2 = default_container.get_value(token=token_fn)
                self.assertIs(a1, a2)
                self.assertIs(b1, b2)
        finally:
            default_container.clear()

    def test_scan_preserves_registered_lifetimes(self) -> None:
        mod_name = f"_pydit_scan_lifetime_test_{uuid4().hex}"
        mod = types.ModuleType(mod_name)
        mod.__file__ = __file__
        sys.modules[mod_name] = mod

        class ScannedUoW:
            def __init__(self) -> None:
                self.id = uuid4()

        class ScannedProduct:
            def __init__(self) -> None:
                self.id = uuid4()

        class ScannedConfig:
            def __init__(self) -> None:
                self.id = uuid4()

        for cls in (ScannedUoW, ScannedProduct, ScannedConfig):
            cls.__module__ = mod_name

        try:
            injectable(lifetime="scoped")(ScannedUoW)
            injectable(lifetime="singleton")(ScannedConfig)

            def make_scanned_product() -> ScannedProduct:
                return ScannedProduct()

            make_scanned_product.__module__ = mod_name
            injectable_factory(lifetime="scoped")(make_scanned_product)

            mod.ScannedUoW = ScannedUoW  # type: ignore[attr-defined]
            mod.ScannedConfig = ScannedConfig  # type: ignore[attr-defined]
            mod.make_scanned_product = make_scanned_product  # type: ignore[attr-defined]

            container = PyDit()
            registered = container.scan(mod)
            self.assertEqual(len(registered), 3)

            with self.assertRaises(NoActiveScopeException):
                container.get_value(ScannedUoW)

            with container.scope():
                u1 = container.get_value(ScannedUoW)
                u2 = container.get_value(ScannedUoW)
                p1 = container.get_value(ScannedProduct)
                p2 = container.get_value(ScannedProduct)
                c1 = container.get_value(ScannedConfig)
                self.assertIs(u1, u2)
                self.assertIs(p1, p2)

            with container.scope():
                u3 = container.get_value(ScannedUoW)
                p3 = container.get_value(ScannedProduct)
                c2 = container.get_value(ScannedConfig)
                self.assertIsNot(u1, u3)
                self.assertIsNot(p1, p3)
                self.assertIs(c1, c2)
        finally:
            sys.modules.pop(mod_name, None)
            default_container.clear()

    def test_function_inject_lifetime_propagates_in_constructor_and_function(self) -> None:
        class UnitOfWork:
            def __init__(self) -> None:
                self.id = uuid4()

        class RepoA:
            def __init__(
                self, uow: UnitOfWork = FunctionInject(lifetime="scoped")
            ) -> None:
                self.uow = uow

        class RepoB:
            def __init__(
                self, uow: UnitOfWork = FunctionInject(lifetime="scoped")
            ) -> None:
                self.uow = uow

        class Service:
            def __init__(
                self,
                repo_a: RepoA = FunctionInject(),
                repo_b: RepoB = FunctionInject(),
            ) -> None:
                self.repo_a = repo_a
                self.repo_b = repo_b

        def handler(
            uow: UnitOfWork = FunctionInject(lifetime="scoped"),
        ) -> UnitOfWork:
            return uow

        container = PyDit()
        container.add_dependency(UnitOfWork)
        container.add_dependency(RepoA)
        container.add_dependency(RepoB)
        container.add_dependency(Service)
        container.add_dependency(handler, token="handler")

        with container.scope():
            svc = container.get_value(Service)
            fn = container.get_value(token="handler")
            self.assertIs(_unwrap(svc.repo_a.uow), _unwrap(svc.repo_b.uow))
            self.assertIs(_unwrap(svc.repo_a.uow), _unwrap(fn()))


class ScopeIsolationAndNestingTest(unittest.TestCase):
    def test_shared_scoped_instance_across_graph_and_isolated_per_scope(self) -> None:
        class UnitOfWork:
            def __init__(self) -> None:
                self.id = uuid4()

        class UserRepo:
            def __init__(self, uow: UnitOfWork = FunctionInject()) -> None:
                self.uow = uow

        class OrderRepo:
            def __init__(self, uow: UnitOfWork = FunctionInject()) -> None:
                self.uow = uow

        class CheckoutService:
            def __init__(
                self,
                users: UserRepo = FunctionInject(),
                orders: OrderRepo = FunctionInject(),
            ) -> None:
                self.users = users
                self.orders = orders

        container = PyDit()
        container.add_dependency(UnitOfWork, lifetime="scoped")
        container.add_dependency(UserRepo)
        container.add_dependency(OrderRepo)
        container.add_dependency(CheckoutService)

        with self.assertRaises(NoActiveScopeException):
            container.get_value(CheckoutService)

        with container.scope():
            svc1 = container.get_value(CheckoutService)
            self.assertIs(_unwrap(svc1.users.uow), _unwrap(svc1.orders.uow))

        with container.scope():
            svc2 = container.get_value(CheckoutService)
            self.assertIs(_unwrap(svc2.users.uow), _unwrap(svc2.orders.uow))
            self.assertIsNot(
                _unwrap(svc1.users.uow), _unwrap(svc2.users.uow)
            )

    def test_scoped_isolation_across_threads(self) -> None:
        class RequestCtx:
            def __init__(self) -> None:
                self.id = uuid4()

        container = PyDit()
        container.add_dependency(RequestCtx, lifetime="scoped")

        barrier = threading.Barrier(4)
        results: dict[int, tuple[Any, Any]] = {}
        lock = threading.Lock()
        errors: list[BaseException] = []

        def worker(idx: int) -> None:
            try:
                with container.scope(overrides={"tenant": f"t-{idx}"}):
                    first = container.get_value(RequestCtx)
                    barrier.wait(timeout=5)
                    second = container.get_value(RequestCtx)
                    tenant = container.get_value(token="tenant")
                    with lock:
                        results[idx] = ((first, second), tenant)
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 4)
        seen_ids: set[Any] = set()
        for idx in range(4):
            (first, second), tenant = results[idx]
            self.assertIs(first, second)
            self.assertEqual(tenant, f"t-{idx}")
            seen_ids.add(first.id)
        self.assertEqual(len(seen_ids), 4)

    def test_scoped_isolation_across_asyncio_tasks(self) -> None:
        class TaskCtx:
            def __init__(self) -> None:
                self.id = uuid4()

        container = PyDit()
        container.add_dependency(TaskCtx, lifetime="scoped")

        async def run_task(idx: int) -> tuple[Any, Any, str]:
            with container.scope(overrides={"tenant": f"async-{idx}"}):
                first = container.get_value(TaskCtx)
                await asyncio.sleep(0.01 * (3 - idx))
                second = container.get_value(TaskCtx)
                tenant = container.get_value(token="tenant")
                return first, second, tenant

        async def main() -> list[tuple[Any, Any, str]]:
            return await asyncio.gather(*(run_task(i) for i in range(4)))

        outputs = asyncio.run(main())
        ids = set()
        for idx, (first, second, tenant) in enumerate(outputs):
            self.assertIs(first, second)
            self.assertEqual(tenant, f"async-{idx}")
            ids.add(first.id)
        self.assertEqual(len(ids), 4)

    def test_per_container_contextvar_isolation(self) -> None:
        class SharedType:
            def __init__(self) -> None:
                self.id = uuid4()

        c1 = PyDit()
        c2 = PyDit()
        c1.add_dependency(SharedType, lifetime="scoped")
        c2.add_dependency(SharedType, lifetime="scoped")

        with c1.scope(overrides={"env": "c1"}):
            with self.assertRaises(NoActiveScopeException):
                c2.get_value(SharedType)

            with c2.scope(overrides={"env": "c2"}):
                s1 = c1.get_value(SharedType)
                s2 = c2.get_value(SharedType)
                self.assertIsNot(s1, s2)
                self.assertEqual(c1.get_value(token="env"), "c1")
                self.assertEqual(c2.get_value(token="env"), "c2")

            self.assertEqual(c1.get_value(token="env"), "c1")
            with self.assertRaises(NoActiveScopeException):
                c2.get_value(SharedType)

    def test_nested_scopes_isolate_caches_and_inherit_overrides(self) -> None:
        events: list[str] = []

        class JobResource:
            def __init__(self) -> None:
                self.id = uuid4()

        container = PyDit()
        counter = 0

        def make_job_resource() -> Iterator[JobResource]:
            nonlocal counter
            counter += 1
            seq = counter
            res = JobResource()
            events.append(f"enter-{seq}")
            try:
                yield res
            finally:
                events.append(f"exit-{seq}")

        container.add_factory(make_job_resource, lifetime="scoped")

        with container.scope(
            overrides={"job_id": "job-1", "stage": "outer"}
        ) as outer:
            outer_res = container.get_value(JobResource)
            self.assertEqual(container.get_value(token="job_id"), "job-1")
            self.assertEqual(container.get_value(token="stage"), "outer")

            with container.scope(overrides={"stage": "inner"}) as inner:
                self.assertIsInstance(inner, Scope)
                inner_res = container.get_value(JobResource)
                self.assertIsNot(outer_res, inner_res)
                self.assertEqual(container.get_value(token="job_id"), "job-1")
                self.assertEqual(container.get_value(token="stage"), "inner")

                # Explicit outer.get_value targets outer even while inner is active.
                self.assertIs(outer.get_value(JobResource), outer_res)
                self.assertEqual(outer.get_value(token="stage"), "outer")

                # After explicit outer call returns, inner remains active.
                self.assertIs(container.get_value(JobResource), inner_res)
                self.assertEqual(container.get_value(token="stage"), "inner")

            # Exiting inner tears down only inner and restores outer.
            self.assertEqual(events, ["enter-1", "enter-2", "exit-2"])
            self.assertTrue(inner.is_closed)
            self.assertFalse(outer.is_closed)
            self.assertIs(container.get_value(JobResource), outer_res)
            self.assertEqual(container.get_value(token="stage"), "outer")

            with self.assertRaises(ScopeClosedException):
                inner.get_value(JobResource)

        self.assertEqual(events, ["enter-1", "enter-2", "exit-2", "exit-1"])
        self.assertTrue(outer.is_closed)

        with self.assertRaises(ScopeClosedException):
            with outer:
                pass

        with self.assertRaises(ScopeClosedException):
            outer.get_value(JobResource)

    def test_distinct_tokens_for_same_class_isolated_in_scope(self) -> None:
        class Connection:
            def __init__(self) -> None:
                self.id = uuid4()

        container = PyDit()
        container.add_dependency(Connection, token="primary", lifetime="scoped")
        container.add_dependency(Connection, token="replica", lifetime="scoped")

        with container.scope():
            p1 = container.get_value(token="primary")
            p2 = container.get_value(token="primary")
            r1 = container.get_value(token="replica")
            r2 = container.get_value(token="replica")
            self.assertIs(p1, p2)
            self.assertIs(r1, r2)
            self.assertIsNot(p1, r1)


class OverridesContractTest(unittest.TestCase):
    def test_overrides_unregistered_callable_none_abc_and_protocol(self) -> None:
        @dataclass(frozen=True)
        class TenantId:
            value: str

        class BaseMailer(ABC):
            @abstractmethod
            def send(self) -> str:
                pass

        class ConcreteMailer(BaseMailer):
            def send(self) -> str:
                return "real"

        class IClock(Protocol):
            def now(self) -> str:
                ...

        class FixedClock:
            def now(self) -> str:
                return "2026-01-01"

        class Consumer:
            def __init__(
                self,
                tenant: TenantId = FunctionInject(),
                mailer: BaseMailer = FunctionInject(),
                clock: IClock = FunctionInject(),
                fn: Any = FunctionInject(token="cb"),
                nothing: Any = FunctionInject(token="nothing"),
            ) -> None:
                self.tenant = tenant
                self.mailer = mailer
                self.clock = clock
                self.fn = fn
                self.nothing = nothing

        def raw_callable() -> str:
            return "not-invoked"

        fake_mailer = ConcreteMailer()
        fixed_clock = FixedClock()
        container = PyDit()
        container.add_dependency(Consumer)

        with container.scope(
            overrides={
                TenantId: TenantId("acme"),
                ConcreteMailer: fake_mailer,
                FixedClock: fixed_clock,
                "cb": raw_callable,
                "nothing": None,
            }
        ):
            consumer = container.get_value(Consumer)
            self.assertEqual(consumer.tenant, TenantId("acme"))
            self.assertIs(_unwrap(consumer.mailer), fake_mailer)
            self.assertIs(_unwrap(consumer.clock), fixed_clock)
            # Callables in overrides must be returned as-is, never invoked.
            self.assertIs(_unwrap(consumer.fn), raw_callable)
            self.assertIsNone(_unwrap(consumer.nothing))

    def test_singletons_ignore_global_overrides_and_reject_override_only_keys(
        self,
    ) -> None:
        @dataclass(frozen=True)
        class TenantId:
            value: str

        class Config:
            def __init__(self, name: str = "global") -> None:
                self.name = name

        class GlobalService:
            def __init__(self, cfg: Config = FunctionInject()) -> None:
                self.cfg = cfg

        class BadSingleton:
            def __init__(self, tenant: TenantId = FunctionInject()) -> None:
                self.tenant = tenant

        class TransientBridge:
            def __init__(self, tenant: TenantId = FunctionInject()) -> None:
                self.tenant = tenant

        class TransitiveBadSingleton:
            def __init__(
                self, bridge: TransientBridge = FunctionInject()
            ) -> None:
                self.bridge = bridge

        container = PyDit()
        container.add_dependency(Config)
        container.add_dependency(GlobalService, lifetime="singleton")
        container.add_dependency(BadSingleton, lifetime="singleton")
        container.add_dependency(TransientBridge)
        container.add_dependency(TransitiveBadSingleton, lifetime="singleton")

        with container.scope(
            overrides={
                Config: Config("request-override"),
                TenantId: TenantId("t-1"),
            }
        ):
            svc = container.get_value(GlobalService)
            self.assertEqual(svc.cfg.name, "global")

            with self.assertRaises(CaptiveDependencyException):
                container.get_value(BadSingleton)

            with self.assertRaises(CaptiveDependencyException):
                container.get_value(TransitiveBadSingleton)


class DependencyPropertyCompatibilityTest(unittest.TestCase):
    def test_direct_and_transitive_scoped_properties_do_not_leak_instance_cache(
        self,
    ) -> None:
        class Session:
            def __init__(self) -> None:
                self.id = uuid4()

        class TransientRepo:
            def __init__(self, session: Session = FunctionInject()) -> None:
                self.session = session

        container = PyDit()
        container.add_dependency(Session, lifetime="scoped")
        container.add_dependency(TransientRepo)

        class Service:
            @container.inject()
            def session(self) -> Session:
                return cast(Session, None)

            @container.inject()
            def repo(self) -> TransientRepo:
                return cast(TransientRepo, None)

        svc = Service()
        with container.scope():
            s1_a = svc.session
            s1_b = svc.session
            r1 = svc.repo
            self.assertIs(s1_a, s1_b)
            self.assertIs(_unwrap(r1.session), s1_a)
            self.assertNotIn("session", svc.__dict__)
            self.assertNotIn("repo", svc.__dict__)

        with container.scope():
            s2 = svc.session
            r2 = svc.repo
            self.assertIsNot(s1_a, s2)
            self.assertIs(_unwrap(r2.session), s2)

    def test_property_cached_outside_scope_not_shadowed_by_later_override(
        self,
    ) -> None:
        class Clock:
            def __init__(self, label: str = "real") -> None:
                self.label = label

        container = PyDit()
        container.add_dependency(Clock)

        class BoundService:
            @container.inject()
            def clock(self) -> Clock:
                return cast(Clock, None)

        svc = BoundService()
        real_clock = svc.clock
        self.assertEqual(real_clock.label, "real")
        self.assertIn("clock", svc.__dict__)

        fake_clock = Clock("fake")
        with container.scope(overrides={Clock: fake_clock}):
            self.assertIs(svc.clock, fake_clock)

        # Original cached instance remains after scope exits.
        self.assertIs(svc.clock, real_clock)

    def test_property_with_transitive_override_and_transient_yield_skips_cache(
        self,
    ) -> None:
        class Cfg:
            def __init__(self, val: str = "default") -> None:
                self.val = val

        class RepoWithCfg:
            def __init__(self, cfg: Cfg = FunctionInject()) -> None:
                self.cfg = cfg

        class TempHandle:
            def __init__(self) -> None:
                self.closed = False

        class RepoWithHandle:
            def __init__(self, handle: TempHandle = FunctionInject()) -> None:
                self.handle = handle

        handles: list[TempHandle] = []

        def make_handle() -> Iterator[TempHandle]:
            h = TempHandle()
            handles.append(h)
            try:
                yield h
            finally:
                h.closed = True

        container = PyDit()
        container.add_dependency(Cfg)
        container.add_dependency(RepoWithCfg)
        container.add_factory(make_handle, lifetime="transient")
        container.add_dependency(RepoWithHandle)

        class Service:
            @container.inject()
            def repo_cfg(self) -> RepoWithCfg:
                return cast(RepoWithCfg, None)

            @container.inject()
            def repo_handle(self) -> RepoWithHandle:
                return cast(RepoWithHandle, None)

        svc = Service()
        with container.scope(overrides={Cfg: Cfg("scoped-1")}):
            self.assertEqual(svc.repo_cfg.cfg.val, "scoped-1")
            self.assertNotIn("repo_cfg", svc.__dict__)
            first_handle = svc.repo_handle.handle
            self.assertNotIn("repo_handle", svc.__dict__)

        self.assertTrue(first_handle.closed)
        with container.scope(overrides={Cfg: Cfg("scoped-2")}):
            self.assertEqual(svc.repo_cfg.cfg.val, "scoped-2")
            second_handle = svc.repo_handle.handle
            self.assertIsNot(first_handle, second_handle)
        self.assertTrue(second_handle.closed)


class GeneratorFactoryTeardownTest(unittest.TestCase):
    def test_lifo_teardown_and_exception_propagation_commit_rollback(
        self,
    ) -> None:
        events: list[str] = []

        class DbConn:
            pass

        class UnitOfWork:
            def __init__(self, conn: DbConn) -> None:
                self.conn = conn

        def make_conn() -> Iterator[DbConn]:
            events.append("conn:open")
            try:
                yield DbConn()
            finally:
                events.append("conn:close")

        def make_uow(conn: DbConn = FunctionInject()) -> Generator[UnitOfWork, None, None]:
            events.append("uow:open")
            uow = UnitOfWork(conn)
            try:
                yield uow
                events.append("uow:commit")
            except Exception:
                events.append("uow:rollback")
                raise
            finally:
                events.append("uow:close")

        container = PyDit()
        container.add_factory(make_conn, lifetime="scoped")
        container.add_factory(make_uow, lifetime="scoped")

        with container.scope():
            uow = container.get_value(UnitOfWork)
            self.assertIsInstance(uow.conn, DbConn)

        self.assertEqual(
            events,
            ["conn:open", "uow:open", "uow:commit", "uow:close", "conn:close"],
        )

        events.clear()
        with self.assertRaises(RuntimeError):
            with container.scope():
                container.get_value(UnitOfWork)
                raise RuntimeError("boom")

        self.assertEqual(
            events,
            ["conn:open", "uow:open", "uow:rollback", "uow:close", "conn:close"],
        )

    def test_stop_iteration_from_scope_body_is_not_swallowed(self) -> None:
        events: list[str] = []

        def make_resource() -> Iterator[str]:
            events.append("open")
            try:
                yield "res"
            finally:
                events.append("close")

        container = PyDit()
        container.add_factory(make_resource, token="res", lifetime="scoped")

        with self.assertRaises(StopIteration):
            with container.scope():
                self.assertEqual(container.get_value(token="res"), "res")
                raise StopIteration("sentinel")

        self.assertEqual(events, ["open", "close"])

    def test_single_yield_validation_zero_and_multiple_yields(self) -> None:
        def zero_yield() -> Iterator[str]:
            if False:
                yield "never"

        def two_yields() -> Iterator[str]:
            yield "first"
            yield "second"

        def yield_on_except() -> Iterator[str]:
            try:
                yield "first"
            except ValueError:
                yield "bad-second"

        container = PyDit()
        container.add_factory(zero_yield, token="zero", lifetime="scoped")
        container.add_factory(two_yields, token="two", lifetime="scoped")
        container.add_factory(
            yield_on_except, token="two_exc", lifetime="scoped"
        )

        with container.scope():
            with self.assertRaises(InvalidFactoryException):
                container.get_value(token="zero")

        with self.assertRaises(InvalidFactoryException):
            with container.scope():
                self.assertEqual(container.get_value(token="two"), "first")

        with self.assertRaises(InvalidFactoryException):
            with container.scope():
                self.assertEqual(container.get_value(token="two_exc"), "first")
                raise ValueError("trigger")

    def test_typing_iterator_generator_partial_callable_and_token_only(
        self,
    ) -> None:
        class Alpha:
            pass

        class Beta:
            pass

        class Gamma:
            def __init__(self, prefix: str) -> None:
                self.prefix = prefix

        class Delta:
            pass

        def make_alpha() -> TypingIterator[Alpha]:
            yield Alpha()

        def make_beta() -> TypingGenerator[Beta, None, None]:
            yield Beta()

        def make_gamma(prefix: str) -> Iterator[Gamma]:
            yield Gamma(prefix)

        class DeltaFactory:
            def __call__(self) -> Iterator[Delta]:
                yield Delta()

        def token_only_gen():
            yield {"ok": True}

        container = PyDit()
        container.add_factory(make_alpha, lifetime="scoped")
        container.add_factory(make_beta, lifetime="scoped")
        container.add_factory(partial(make_gamma, "hi"), lifetime="scoped")
        container.add_factory(DeltaFactory(), lifetime="scoped")
        container.add_factory(token_only_gen, token="tok_gen", lifetime="scoped")

        with container.scope():
            self.assertIsInstance(container.get_value(Alpha), Alpha)
            self.assertIsInstance(container.get_value(Beta), Beta)
            gamma = container.get_value(Gamma)
            self.assertIsInstance(gamma, Gamma)
            self.assertEqual(gamma.prefix, "hi")
            self.assertIsInstance(container.get_value(Delta), Delta)
            self.assertEqual(container.get_value(token="tok_gen"), {"ok": True})

    def test_non_generator_iterator_and_contextmanager_not_misclassified(
        self,
    ) -> None:
        class Item:
            pass

        def return_iterator() -> Iterator[Item]:
            return iter([Item()])

        @contextmanager
        def cm_factory() -> Iterator[Item]:
            yield Item()

        container = PyDit()
        # Non-generator returning Iterator[Item] is NOT unwrapped, so without token it fails.
        with self.assertRaises(InvalidFactoryException):
            container.add_factory(return_iterator)

        # @contextmanager wrapper must NOT be unwrapped or treated as generator factory.
        with self.assertRaises(InvalidFactoryException):
            container.add_factory(cm_factory)

        container.add_factory(return_iterator, token="iter_fn")
        container.add_factory(cm_factory, token="cm_fn")

        # Neither requires an active scope because neither is a generator factory.
        it = container.get_value(token="iter_fn")
        self.assertIsInstance(next(it), Item)
        cm = container.get_value(token="cm_fn")
        with cm as val:
            self.assertIsInstance(val, Item)

    def test_transient_generator_ownership_scope_vs_singleton_container(
        self,
    ) -> None:
        events: list[str] = []

        class TempRes:
            def __init__(self, tag: str) -> None:
                self.tag = tag

        class HolderSingleton:
            def __init__(self, res: TempRes = FunctionInject()) -> None:
                self.res = res

        seq = 0

        def make_temp() -> Iterator[TempRes]:
            nonlocal seq
            seq += 1
            tag = f"res-{seq}"
            events.append(f"open:{tag}")
            try:
                yield TempRes(tag)
            finally:
                events.append(f"close:{tag}")

        container = PyDit()
        container.add_factory(make_temp, lifetime="transient")
        container.add_dependency(HolderSingleton, lifetime="singleton")

        # Transient generator outside scope raises NoActiveScopeException.
        with self.assertRaises(NoActiveScopeException):
            container.get_value(TempRes)

        # Transient generator inside scope belongs to scope stack.
        with container.scope():
            r1 = container.get_value(TempRes)
            r2 = container.get_value(TempRes)
            self.assertIsNot(r1, r2)
            # Singleton created during active scope owns its transient yield resource.
            holder = container.get_value(HolderSingleton)
            self.assertEqual(holder.res.tag, "res-3")

        # Only scope-owned transient resources closed on scope exit; res-3 stays open.
        self.assertEqual(
            events,
            [
                "open:res-1",
                "open:res-2",
                "open:res-3",
                "close:res-2",
                "close:res-1",
            ],
        )

        # container.close() closes singleton-owned resources and keeps registry intact.
        container.close()
        self.assertEqual(events[-1], "close:res-3")

        rebuilt = container.get_value(HolderSingleton)
        self.assertIsNot(rebuilt, holder)
        self.assertEqual(rebuilt.res.tag, "res-4")

        # container.clear() closes pending teardowns before clearing registry.
        container.clear()
        self.assertEqual(events[-1], "close:res-4")

    def test_container_context_manager_lifo_teardown(self) -> None:
        events: list[str] = []

        class Pool:
            pass

        class Client:
            def __init__(self, pool: Pool) -> None:
                self.pool = pool

        def make_pool() -> Iterator[Pool]:
            events.append("pool:open")
            try:
                yield Pool()
            finally:
                events.append("pool:close")

        def make_client(pool: Pool = FunctionInject()) -> Iterator[Client]:
            events.append("client:open")
            try:
                yield Client(pool)
            finally:
                events.append("client:close")

        with PyDit() as container:
            container.add_factory(make_pool, lifetime="singleton")
            container.add_factory(make_client, lifetime="singleton")
            client = container.get_value(Client)
            self.assertIsInstance(client.pool, Pool)

        self.assertEqual(
            events,
            ["pool:open", "client:open", "client:close", "pool:close"],
        )


class CaptiveDependencyAndCircularScopeTest(unittest.TestCase):
    def test_direct_transitive_and_cyclic_captive_dependencies(self) -> None:
        class ScopedC:
            pass

        class TransientB:
            def __init__(self, c: ScopedC = FunctionInject()) -> None:
                self.c = c

        class SingletonDirect:
            def __init__(self, c: ScopedC = FunctionInject()) -> None:
                self.c = c

        class SingletonTransitive:
            def __init__(self, b: TransientB = FunctionInject()) -> None:
                self.b = b

        container = PyDit()
        container.add_dependency(ScopedC, lifetime="scoped")
        container.add_dependency(TransientB)
        container.add_dependency(SingletonDirect, lifetime="singleton")
        container.add_dependency(SingletonTransitive, lifetime="singleton")

        # Captive checks trigger both outside and inside an active scope.
        with self.assertRaises(CaptiveDependencyException):
            container.get_value(SingletonDirect)
        with self.assertRaises(CaptiveDependencyException):
            container.get_value(SingletonTransitive)

        with container.scope():
            # Even after TransientB was validly resolved in scope first,
            # SingletonTransitive must still detect the captive dependency.
            _ = container.get_value(TransientB)
            with self.assertRaises(CaptiveDependencyException):
                container.get_value(SingletonDirect)
            with self.assertRaises(CaptiveDependencyException):
                container.get_value(SingletonTransitive)

        # Cyclic captive dependency: ScopedA -> SingletonB -> ScopedA.
        cyc_container = PyDit()
        cyc_container.add_dependency(_CycSingleton, lifetime="singleton")
        cyc_container.add_dependency(_CycScoped, lifetime="scoped")

        with cyc_container.scope():
            with self.assertRaises(CaptiveDependencyException):
                cyc_container.get_value(_CycScoped)

    def test_circular_dependencies_and_generator_cycles_inside_scopes(
        self,
    ) -> None:
        container = PyDit()
        container.add_dependency(_ScopedCycleA, lifetime="scoped")
        container.add_dependency(_ScopedCycleB, lifetime="scoped")

        with container.scope():
            a1 = container.get_value(_ScopedCycleA)
            b1 = container.get_value(_ScopedCycleB)
            self.assertIs(a1.b.a.id, a1.id)
            self.assertIs(b1.a.id, a1.id)

        with container.scope():
            a2 = container.get_value(_ScopedCycleA)
            self.assertIsNot(a1.id, a2.id)

        gen_container = PyDit()
        gen_container.add_dependency(_ScopedGenCycleOwner, lifetime="scoped")
        gen_container.add_factory(
            _make_scoped_gen_cycle_target, lifetime="scoped"
        )

        with gen_container.scope():
            owner1 = gen_container.get_value(_ScopedGenCycleOwner)
            target1 = gen_container.get_value(_ScopedGenCycleTarget)
            self.assertIs(owner1.target.owner, owner1)
            self.assertIs(target1.owner, owner1)
            self.assertFalse(target1.closed)

        self.assertTrue(target1.closed)

        with gen_container.scope():
            target2 = gen_container.get_value(_ScopedGenCycleTarget)
            self.assertIsNot(target1.id, target2.id)
            self.assertFalse(target2.closed)

        self.assertTrue(target2.closed)

    def test_dependency_proxy_forwards_context_manager_protocol(self) -> None:
        container = PyDit()
        container.add_dependency(_ProxyHolder)
        container.add_factory(_make_cm_resource)

        holder = container.get_value(_ProxyHolder)
        with self.assertRaises(RuntimeError):
            with holder.resource as res:
                self.assertTrue(res.entered)
                raise RuntimeError("ctx-error")

        self.assertTrue(holder.resource.exited)
        self.assertIs(holder.resource.exc_seen, RuntimeError)

    def test_self_returning_generator_factory_closes_on_proxy_cycle(
        self,
    ) -> None:
        closed = False

        class SelfBox:
            pass

        def make_self(b: SelfBox = FunctionInject()) -> Iterator[SelfBox]:
            nonlocal closed
            try:
                yield b
            finally:
                closed = True

        container = PyDit()
        container.add_factory(make_self, lifetime="scoped")

        with container.scope():
            with self.assertRaises(CircularFactoryDependencyException):
                container.get_value(SelfBox)

        self.assertTrue(closed)

    def test_get_value_inside_teardown_and_closing_scope_during_setup(
        self,
    ) -> None:
        class Helper:
            pass

        events: list[str] = []
        container = PyDit()
        container.add_dependency(Helper, lifetime="scoped")

        # H2: resolving during scope teardown must raise ScopeClosedException.
        def teardown_resolves() -> Iterator[str]:
            try:
                yield "ok"
            finally:
                try:
                    container.get_value(Helper)
                except ScopeClosedException:
                    events.append("teardown:scope_closed")

        container.add_factory(
            teardown_resolves, token="td_res", lifetime="scoped"
        )
        with container.scope():
            self.assertEqual(container.get_value(token="td_res"), "ok")
        self.assertEqual(events, ["teardown:scope_closed"])

        # H1: generator closing the active scope before yield must raise and clean up.
        holder: dict[str, Scope] = {}
        gen_events: list[str] = []

        def closes_scope_before_yield() -> Iterator[str]:
            holder["scope"].close()
            try:
                yield "should-not-leak"
            finally:
                gen_events.append("cleaned-up")

        container.add_factory(
            closes_scope_before_yield, token="early_close", lifetime="scoped"
        )
        with container.scope() as scope:
            holder["scope"] = scope
            with self.assertRaises(ScopeClosedException):
                container.get_value(token="early_close")
        self.assertEqual(gen_events, ["cleaned-up"])

    def test_override_validates_explicit_conflicting_lifetime(self) -> None:
        class MySingleton:
            pass

        container = PyDit()
        container.add_dependency(MySingleton, lifetime="singleton")

        class Consumer:
            @container.inject(lifetime="transient")
            def svc(self) -> MySingleton:
                return cast(MySingleton, None)

        fake = MySingleton()
        with container.scope(overrides={MySingleton: fake}):
            # Compatible or inherited lookup returns the override.
            self.assertIs(container.get_value(MySingleton), fake)
            self.assertIs(container.get_value(MySingleton, singleton=True), fake)
            # Explicit conflicting lifetime raises LifetimeConflictException.
            with self.assertRaises(LifetimeConflictException):
                container.get_value(MySingleton, lifetime="transient")
            with self.assertRaises(LifetimeConflictException):
                _ = Consumer().svc

    def test_failed_singleton_rolls_back_only_its_own_transient_generators(
        self,
    ) -> None:
        events: list[str] = []

        class ChildRes:
            pass

        class DirectRes:
            pass

        class CachedChildSingleton:
            def __init__(self, res: ChildRes = FunctionInject()) -> None:
                self.res = res

        class FailingRootSingleton:
            pass

        def make_child_res() -> Iterator[ChildRes]:
            events.append("child_res:open")
            try:
                yield ChildRes()
            finally:
                events.append("child_res:close")

        def make_direct_res() -> Iterator[DirectRes]:
            events.append("direct_res:open")
            try:
                yield DirectRes()
            finally:
                events.append("direct_res:close")

        def make_failing_root(
            child: CachedChildSingleton = FunctionInject(),
            direct: DirectRes = FunctionInject(),
        ) -> FailingRootSingleton:
            _ = child, direct
            raise RuntimeError("root failed")

        container = PyDit()
        container.add_factory(make_child_res, lifetime="transient")
        container.add_factory(make_direct_res, lifetime="transient")
        container.add_dependency(CachedChildSingleton, lifetime="singleton")
        container.add_factory(make_failing_root, lifetime="singleton")

        with self.assertRaises(RuntimeError):
            container.get_value(FailingRootSingleton)

        # DirectRes must close immediately; ChildRes stays alive for CachedChildSingleton.
        self.assertEqual(
            events,
            ["child_res:open", "direct_res:open", "direct_res:close"],
        )

        container.close()
        self.assertEqual(events[-1], "child_res:close")

    def test_concurrent_scope_close_runs_teardown_once(self) -> None:
        closed_count = 0
        count_lock = threading.Lock()

        def make_res() -> Iterator[str]:
            nonlocal closed_count
            try:
                yield "val"
            finally:
                with count_lock:
                    closed_count += 1

        container = PyDit()
        container.add_factory(make_res, token="res", lifetime="scoped")

        scope = container.scope()
        with scope:
            self.assertEqual(scope.get_value(token="res"), "val")
            barrier = threading.Barrier(4)
            threads = [
                threading.Thread(
                    target=lambda: (barrier.wait(timeout=5), scope.close())
                )
                for _ in range(4)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)

        self.assertEqual(closed_count, 1)
        self.assertIsNone(container._current_scope.get())

    def test_callable_instance_with_slots_allowed_as_scoped(self) -> None:
        class SlottedCallable:
            __slots__ = ("tag",)

            def __init__(self) -> None:
                self.tag = "ok"

            def __call__(self) -> str:
                return self.tag

        container = PyDit()
        container.add_dependency(
            SlottedCallable(), token="slotted", lifetime="scoped"
        )
        with container.scope():
            w1 = container.get_value(token="slotted")
            w2 = container.get_value(token="slotted")
            self.assertIs(w1, w2)
            self.assertEqual(w1(), "ok")

    def test_non_generator_generic_alias_and_contextmanager_return_type(
        self,
    ) -> None:
        def return_iter_list() -> Iterator[list[int]]:
            return iter([[1, 2]])

        @contextmanager
        def cm_wrapped() -> Iterator[dict[str, int]]:
            yield {"a": 1}

        container = PyDit()
        with self.assertRaises(InvalidFactoryException):
            container.add_factory(return_iter_list)
        with self.assertRaises(InvalidFactoryException):
            container.add_factory(cm_wrapped)

        container.add_factory(return_iter_list, token="iter_list")
        container.add_factory(cm_wrapped, token="cm_wrapped")
        dep_cm = container._registry.get_by_token("cm_wrapped")
        self.assertIsNotNone(dep_cm)
        assert dep_cm is not None
        self.assertFalse(dep_cm.is_generator)
        with container.get_value(token="cm_wrapped") as val:
            self.assertEqual(val, {"a": 1})

    def test_container_close_clears_singletons_even_when_teardown_raises(
        self,
    ) -> None:
        calls = 0

        def failing_singleton() -> Iterator[dict[str, int]]:
            nonlocal calls
            calls += 1
            current = calls
            try:
                yield {"n": current}
            finally:
                if current == 1:
                    raise RuntimeError("close error")

        container = PyDit()
        container.add_factory(
            failing_singleton, token="fail_s", lifetime="singleton"
        )

        first = container.get_value(token="fail_s")
        self.assertEqual(first, {"n": 1})

        with self.assertRaises(RuntimeError):
            container.close()

        # Registry remains intact and singleton cache was cleared despite error.
        second = container.get_value(token="fail_s")
        self.assertEqual(second, {"n": 2})
        self.assertIsNot(first, second)
        container.close()

    def test_generator_exit_is_not_suppressed_by_generator_factory(
        self,
    ) -> None:
        events: list[str] = []

        def make_uow() -> Iterator[str]:
            try:
                yield "uow"
                events.append("uow:commit")
            except BaseException:
                events.append("uow:rollback")
                raise
            finally:
                events.append("uow:close")

        def make_res2() -> Iterator[str]:
            try:
                yield "res2"
            finally:
                events.append("res2:close")

        container = PyDit()
        container.add_factory(make_uow, token="uow", lifetime="scoped")
        container.add_factory(make_res2, token="res2", lifetime="scoped")

        def user_gen() -> Iterator[str]:
            with container.scope():
                container.get_value(token="uow")
                container.get_value(token="res2")
                yield "suspended"
            events.append("AFTER_WITH_SHOULD_NOT_RUN")

        g = user_gen()
        self.assertEqual(next(g), "suspended")
        g.close()

        self.assertNotIn("uow:commit", events)
        self.assertNotIn("AFTER_WITH_SHOULD_NOT_RUN", events)
        self.assertEqual(events, ["res2:close", "uow:rollback", "uow:close"])

    def test_cross_thread_scope_close_restores_entering_thread_context(
        self,
    ) -> None:
        class Service:
            pass

        container = PyDit()
        container.add_dependency(Service, lifetime="scoped")

        # Top-level scope closed from another thread.
        top_scope = container.scope()
        with top_scope:
            _ = container.get_value(Service)
            t = threading.Thread(target=top_scope.close)
            t.start()
            t.join(timeout=5)
        self.assertIsNone(container._current_scope.get())
        with container.scope():
            self.assertIsInstance(container.get_value(Service), Service)

        # Nested scope closed from another thread restores outer scope.
        with container.scope(overrides={"stage": "outer"}) as outer:
            inner = container.scope(overrides={"stage": "inner"})
            with inner:
                t = threading.Thread(target=inner.close)
                t.start()
                t.join(timeout=5)
            self.assertIs(container._current_scope.get(), outer)
            self.assertEqual(container.get_value(token="stage"), "outer")
        self.assertIsNone(container._current_scope.get())

    def test_function_inject_and_non_callable_validate_override_lifetime(
        self,
    ) -> None:
        class MySingleton:
            pass

        class TokenConsumer:
            def __init__(
                self,
                s: MySingleton = FunctionInject(
                    token="s", lifetime="transient"
                ),
            ) -> None:
                self.s = s

        class TypeConsumer:
            def __init__(
                self,
                s: MySingleton = FunctionInject(lifetime="transient"),
            ) -> None:
                self.s = s

        container = PyDit()
        container.add_dependency(MySingleton, lifetime="singleton")
        container.add_dependency(MySingleton, token="s", lifetime="singleton")
        container.add_dependency({"k": "v"}, token="cfg", lifetime="transient")
        container.add_dependency(TokenConsumer, token="tok_consumer")
        container.add_dependency(TypeConsumer, token="type_consumer")

        with container.scope(
            overrides={
                "s": MySingleton(),
                MySingleton: MySingleton(),
                "cfg": {"k": "override"},
            }
        ):
            with self.assertRaises(LifetimeConflictException):
                container.get_value(token="tok_consumer")
            with self.assertRaises(LifetimeConflictException):
                container.get_value(token="type_consumer")
            with self.assertRaises(LifetimeConflictException):
                container.get_value(token="cfg", lifetime="scoped")

    def test_rollback_exception_propagates_with_original_context(self) -> None:
        events: list[str] = []

        class ResA:
            pass

        class ResB:
            pass

        class FailingRoot:
            pass

        def make_res_a() -> Iterator[ResA]:
            events.append("a:open")
            try:
                yield ResA()
            finally:
                events.append("a:close")

        def make_res_b() -> Iterator[ResB]:
            events.append("b:open")
            try:
                yield ResB()
            finally:
                events.append("b:close")
                raise ValueError("cleanup boom")

        def make_root(
            a: ResA = FunctionInject(),
            b: ResB = FunctionInject(),
        ) -> FailingRoot:
            _ = a, b
            raise RuntimeError("root boom")

        container = PyDit()
        container.add_factory(make_res_a, lifetime="transient")
        container.add_factory(make_res_b, lifetime="transient")
        container.add_factory(make_root, lifetime="singleton")

        with self.assertRaises(ValueError) as ctx:
            container.get_value(FailingRoot)

        self.assertEqual(str(ctx.exception), "cleanup boom")
        self.assertIsInstance(ctx.exception.__context__, RuntimeError)
        self.assertEqual(str(ctx.exception.__context__), "root boom")
        self.assertEqual(events, ["a:open", "b:open", "b:close", "a:close"])

    def test_non_generator_closing_scope_during_build_raises_scope_closed(
        self,
    ) -> None:
        holder: dict[str, Scope] = {}

        class SelfClosingDep:
            def __init__(self) -> None:
                holder["scope"].close()

        container = PyDit()
        container.add_dependency(SelfClosingDep, lifetime="scoped")

        with container.scope() as scope:
            holder["scope"] = scope
            with self.assertRaises(ScopeClosedException):
                container.get_value(SelfClosingDep)

        self.assertEqual(scope._scoped_instances, {})

    def test_closing_outer_scope_inside_inner_restores_context_on_exit(
        self,
    ) -> None:
        container = PyDit()
        with container.scope(overrides={"stage": "outer"}) as outer:
            with container.scope(overrides={"stage": "inner"}) as inner:
                outer.close()
                self.assertTrue(outer.is_closed)
                self.assertIs(container._current_scope.get(), inner)
            # After inner exits, outer is still current until outer's __exit__ runs.
            self.assertIs(container._current_scope.get(), outer)
        self.assertIsNone(container._current_scope.get())


if __name__ == "__main__":
    unittest.main()
