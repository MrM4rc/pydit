from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from functools import partial
import threading
import time
from typing import Any, Generic, Protocol, TypeVar, cast
from typing_extensions import override
import unittest
from uuid import uuid4

from pydit import (
    AsyncDependencyInSyncContextException,
    FunctionInject,
    PyDit,
    default_container,
    injectable_factory,
)
from pydit.exceptions.circular_factory_dependency import (
    CircularFactoryDependencyException,
)
from pydit.exceptions.dependency_not_found import PyDitDependencyNotFoundException
from pydit.exceptions.invalid_factory import InvalidFactoryException
from pydit.exceptions.missing_default_value import MissingDefaultValueException


# --- Module-level types and factories for circular dependency tests ---


class FactoryCycleTarget:
    def __init__(self, collaborator: "FactoryCycleClass") -> None:
        self.collaborator = collaborator
        self.id = uuid4()


class FactoryCycleClass:
    def __init__(self, target: FactoryCycleTarget = FunctionInject()) -> None:
        self.target = target
        self.id = uuid4()


def make_cycle_target(
    collaborator: FactoryCycleClass = FunctionInject(),
) -> FactoryCycleTarget:
    return FactoryCycleTarget(collaborator=collaborator)


class ClassCycleEntry:
    def __init__(self, dep: "ClassCycleProduced" = FunctionInject()) -> None:
        self.dep = dep
        self.id = uuid4()


class ClassCycleProduced:
    def __init__(self, entry: ClassCycleEntry) -> None:
        self.entry = entry
        self.id = uuid4()


def make_class_cycle_produced(
    entry: ClassCycleEntry = FunctionInject(),
) -> ClassCycleProduced:
    return ClassCycleProduced(entry=entry)


class FactoryOnlyA:
    def __init__(self, b: "FactoryOnlyB") -> None:
        self.b = b
        self.id = uuid4()


class FactoryOnlyB:
    def __init__(self, a: FactoryOnlyA) -> None:
        self.a = a
        self.id = uuid4()


def make_factory_only_a(b: FactoryOnlyB = FunctionInject()) -> FactoryOnlyA:
    return FactoryOnlyA(b=b)


def make_factory_only_b(a: FactoryOnlyA = FunctionInject()) -> FactoryOnlyB:
    return FactoryOnlyB(a=a)


class EagerClassTarget:
    def __init__(self, collaborator: "EagerCycleClass") -> None:
        self.collaborator = collaborator


class EagerCycleClass:
    def __init__(self, target: EagerClassTarget = FunctionInject()) -> None:
        self.target = target
        self.label = "cycle-class"


def make_eager_cycle_target(
    collaborator: EagerCycleClass = FunctionInject(),
) -> EagerClassTarget:
    _ = collaborator.target.collaborator
    return EagerClassTarget(collaborator=collaborator)


class EagerEntryClass:
    def __init__(self, produced: "EagerProduced" = FunctionInject()) -> None:
        self.produced = produced


class EagerProduced:
    def __init__(self, entry: EagerEntryClass) -> None:
        self.entry = entry


def make_eager_produced(
    entry: EagerEntryClass = FunctionInject(),
) -> EagerProduced:
    _ = entry.produced.entry
    return EagerProduced(entry=entry)


class EagerFactoryA:
    def __init__(self, b: "EagerFactoryB") -> None:
        self.b = b


class EagerFactoryB:
    def __init__(self, a: EagerFactoryA) -> None:
        self.a = a


def make_eager_factory_a(b: EagerFactoryB = FunctionInject()) -> EagerFactoryA:
    return EagerFactoryA(b=b)


def make_eager_factory_b(a: EagerFactoryA = FunctionInject()) -> EagerFactoryB:
    _ = a.b
    return EagerFactoryB(a=a)


class IndirectCycleA:
    def __init__(self, b: "IndirectCycleB" = FunctionInject()) -> None:
        self.b = b
        self.id = uuid4()


class IndirectCycleB:
    def __init__(self, c: "IndirectCycleC" = FunctionInject()) -> None:
        self.c = c
        self.id = uuid4()


class IndirectCycleC:
    def __init__(self, a: IndirectCycleA) -> None:
        self.a = a
        self.id = uuid4()


def make_indirect_cycle_c(
    a: IndirectCycleA = FunctionInject(),
) -> IndirectCycleC:
    return IndirectCycleC(a=a)


def make_eager_indirect_cycle_c(
    a: IndirectCycleA = FunctionInject(),
) -> IndirectCycleC:
    _ = a.b.c
    return IndirectCycleC(a=a)


class SelfCircularFactoryValue:
    pass


def make_self_circular(
    self_ref: SelfCircularFactoryValue = FunctionInject(),
) -> SelfCircularFactoryValue:
    return self_ref


class ProxyCycleClassA:
    def __init__(self, b: "ProxyCycleReturnedB" = FunctionInject()) -> None:
        self.b = b


class ProxyCycleReturnedB:
    pass


def make_proxy_cycle_b(
    a: ProxyCycleClassA = FunctionInject(),
) -> ProxyCycleReturnedB:
    return a.b


class ThreeHopProxyA:
    pass


class ThreeHopProxyB:
    def __init__(self, c: "ThreeHopProxyC" = FunctionInject()) -> None:
        self.c = c


class ThreeHopProxyC:
    pass


def make_three_hop_a(
    b: ThreeHopProxyB = FunctionInject(),
) -> ThreeHopProxyA:
    return cast(ThreeHopProxyA, b.c)


def make_three_hop_c(
    a: ThreeHopProxyA = FunctionInject(),
) -> ThreeHopProxyC:
    return cast(ThreeHopProxyC, a)


class FactoryTest(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.container = PyDit()

    def test_should_resolve_factory_by_concrete_return_type(self) -> None:
        class Client:
            def __init__(self, dsn: str) -> None:
                self.dsn = dsn

        def make_client() -> Client:
            return Client(dsn="postgres://localhost/app")

        self.container.add_factory(make_client)

        client = self.container.get_value(Client)
        self.assertIsInstance(client, Client)
        self.assertEqual(client.dsn, "postgres://localhost/app")

    def test_should_resolve_factory_by_abc_and_inherited_protocol(self) -> None:
        class AbstractRepo(ABC):
            @abstractmethod
            def save(self, name: str) -> str:
                pass

        class MemoryRepo(AbstractRepo):
            def save(self, name: str) -> str:
                return f"abc:{name}"

        def make_memory_repo() -> MemoryRepo:
            return MemoryRepo()

        self.container.add_factory(make_memory_repo)
        resolved_abc = self.container.get_value(AbstractRepo)
        self.assertIsInstance(resolved_abc, MemoryRepo)
        self.assertEqual(resolved_abc.save("alice"), "abc:alice")

        class RepoProtocol(Protocol):
            def save(self, name: str) -> str:
                pass

        class ProtocolRepo(RepoProtocol):
            def save(self, name: str) -> str:
                return f"proto:{name}"

        def make_protocol_repo() -> RepoProtocol:
            return ProtocolRepo()

        self.container.add_factory(make_protocol_repo)
        resolved_proto = self.container.get_value(RepoProtocol)
        self.assertEqual(resolved_proto.save("bob"), "proto:bob")

    def test_should_resolve_factory_by_structural_protocol_without_inheritance(
        self,
    ) -> None:
        class GreeterProtocol(Protocol):
            def greet(self, name: str) -> str:
                pass

        class ConcreteGreeter:
            def greet(self, name: str) -> str:
                return f"Hello, {name}!"

        def make_greeter() -> ConcreteGreeter:
            return ConcreteGreeter()

        self.container.add_factory(make_greeter)

        greeter = self.container.get_value(GreeterProtocol)
        self.assertIsInstance(greeter, ConcreteGreeter)
        self.assertEqual(greeter.greet("PyDIT"), "Hello, PyDIT!")

    def test_should_resolve_factory_by_token_with_and_without_return_type(
        self,
    ) -> None:
        class Service:
            def __init__(self, tag: str) -> None:
                self.tag = tag

        def untyped_factory():
            return {"mode": "dev"}

        def typed_factory() -> Service:
            return Service(tag="v1")

        self.container.add_factory(untyped_factory, token="settings")
        self.container.add_factory(typed_factory, token="service_token")

        self.assertEqual(self.container.get_value(token="settings"), {"mode": "dev"})
        self.assertEqual(self.container.get_value(Service).tag, "v1")
        self.assertEqual(self.container.get_value(token="service_token").tag, "v1")

    def test_should_reject_invalid_factory_registrations(self) -> None:
        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(cast(Any, "not_callable"), token="bad")

        async def async_factory() -> dict[str, str]:
            return {"ok": "no"}

        self.container.add_factory(async_factory, token="async_bad")
        with self.assertRaises(AsyncDependencyInSyncContextException):
            self.container.get_value(token="async_bad")

        def missing_return():
            return 42

        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(missing_return)

        def none_return() -> None:
            return None

        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(none_return)

        def any_return() -> Any:
            return 123

        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(any_return)

    def test_should_inject_dependencies_and_parameters_into_factory(self) -> None:
        class Config:
            def __init__(self, host: str) -> None:
                self.host = host

        class ConnectionPool:
            def __init__(self, dsn: str) -> None:
                self.dsn = dsn
                self.id = uuid4()

        class Repository:
            def __init__(self, pool: ConnectionPool, timeout: int) -> None:
                self.pool = pool
                self.timeout = timeout

        def make_config() -> Config:
            return Config(host="db.internal")

        def make_pool(
            cfg: Config = FunctionInject(),
            port: int = 5432,
        ) -> ConnectionPool:
            return ConnectionPool(dsn=f"{cfg.host}:{port}")

        def make_repository(
            pool: ConnectionPool = FunctionInject(singleton=True),
            *,
            timeout: int = 30,
        ) -> Repository:
            return Repository(pool=pool, timeout=timeout)

        self.container.add_factory(make_config)
        self.container.add_factory(make_pool)
        self.container.add_factory(make_repository)

        repo_a = self.container.get_value(Repository)
        repo_b = self.container.get_value(Repository)

        self.assertEqual(repo_a.pool.dsn, "db.internal:5432")
        self.assertEqual(repo_a.timeout, 30)
        self.assertIsNot(repo_a, repo_b)
        self.assertEqual(repo_a.pool.id, repo_b.pool.id)
        self.assertIs(repo_a.pool, repo_b.pool)

    def test_should_raise_missing_default_value_for_unannotated_factory_param(
        self,
    ) -> None:
        class Box:
            def __init__(self, size: int) -> None:
                self.size = size

        def make_box(size: int) -> Box:
            return Box(size=size)

        self.container.add_factory(make_box)

        with self.assertRaises(MissingDefaultValueException) as ctx:
            self.container.get_value(Box)

        self.assertEqual(ctx.exception.parameter_name, "size")

    def test_should_support_callable_object_and_partial_as_factories(self) -> None:
        class TokenValue:
            def __init__(self, label: str) -> None:
                self.label = label

        class CallableFactory:
            def __init__(self, prefix: str) -> None:
                self.prefix = prefix

            def __call__(
                self, suffix: str = FunctionInject(token="suffix")
            ) -> TokenValue:
                return TokenValue(label=f"{self.prefix}:{suffix}")

        def build_tag(prefix: str, suffix: str = FunctionInject(token="suffix")) -> str:
            return f"{prefix}-{suffix}"

        self.container.add_dependency("prod", token="suffix")
        self.container.add_factory(CallableFactory("svc"))
        self.container.add_factory(partial(build_tag, "api"), token="tag")

        resolved = self.container.get_value(TokenValue)
        self.assertEqual(resolved.label, "svc:prod")
        self.assertEqual(self.container.get_value(token="tag"), "api-prod")

    def test_should_cache_and_invalidate_factory_singletons(self) -> None:
        calls = 0

        class Client:
            def __init__(self) -> None:
                self.id = uuid4()

        def make_client() -> Client:
            nonlocal calls
            calls += 1
            return Client()

        self.container.add_factory(make_client, token="client")

        first = self.container.get_value(Client, singleton=True)
        second = self.container.get_value(Client, singleton=True)
        transient = self.container.get_value(Client, singleton=False)

        self.assertIs(first, second)
        self.assertIsNot(first, transient)
        self.assertEqual(calls, 2)

        class Consumer:
            @self.container.inject(singleton=True)
            def client(self) -> Client:
                return cast(Any, None)

        self.assertIs(Consumer().client, first)
        self.assertEqual(calls, 2)

        # Re-registering with the same token invalidates the cached singleton.
        self.container.add_factory(make_client, token="client")
        recreated = self.container.get_value(Client, singleton=True)
        self.assertIsNot(first, recreated)
        self.assertEqual(calls, 3)

        # Clearing the container removes both registry entries and cached singletons.
        self.container.clear()
        with self.assertRaises(PyDitDependencyNotFoundException):
            self.container.get_value(Client, singleton=True)

    def test_should_isolate_factory_singletons_and_injectable_factory_across_containers(
        self,
    ) -> None:
        self.addCleanup(default_container.clear)
        default_container.clear()

        class EnvConfig:
            def __init__(self, env: str) -> None:
                self.env = env

        def make_default_cfg() -> EnvConfig:
            return EnvConfig(env="default")

        def make_isolated_cfg() -> EnvConfig:
            return EnvConfig(env="isolated")

        injectable_factory(make_default_cfg)
        isolated = PyDit()
        isolated.add_factory(make_isolated_cfg)

        self.assertEqual(default_container.get_value(EnvConfig).env, "default")
        self.assertEqual(isolated.get_value(EnvConfig).env, "isolated")

        other = PyDit()
        with self.assertRaises(PyDitDependencyNotFoundException):
            other.get_value(EnvConfig)

    def test_should_resolve_circular_factory_class_factory_lazily(self) -> None:
        self.container.add_factory(make_cycle_target)
        self.container.add_dependency(FactoryCycleClass)

        target = self.container.get_value(FactoryCycleTarget)
        self.assertIsInstance(target, FactoryCycleTarget)
        self.assertIsInstance(target.collaborator, FactoryCycleClass)
        self.assertIsInstance(target.collaborator.target, FactoryCycleTarget)
        self.assertEqual(target.id, target.collaborator.target.id)

    def test_should_resolve_circular_class_factory_class_lazily(self) -> None:
        self.container.add_dependency(ClassCycleEntry)
        self.container.add_factory(make_class_cycle_produced)

        entry = self.container.get_value(ClassCycleEntry)
        self.assertIsInstance(entry, ClassCycleEntry)
        self.assertIsInstance(entry.dep, ClassCycleProduced)
        self.assertIsInstance(entry.dep.entry, ClassCycleEntry)
        self.assertEqual(entry.id, entry.dep.entry.id)

    def test_should_resolve_circular_factory_to_factory_lazily(self) -> None:
        self.container.add_factory(make_factory_only_a)
        self.container.add_factory(make_factory_only_b)

        a_instance = self.container.get_value(FactoryOnlyA)
        self.assertIsInstance(a_instance, FactoryOnlyA)
        self.assertIsInstance(a_instance.b, FactoryOnlyB)
        self.assertIsInstance(a_instance.b.a, FactoryOnlyA)
        self.assertEqual(a_instance.id, a_instance.b.a.id)

    def test_should_cache_singleton_for_circular_factory_once(self) -> None:
        calls = 0

        class CircularSingletonA:
            def __init__(self, b: Any) -> None:
                self.b = b
                self.id = uuid4()

        class CircularSingletonB:
            def __init__(
                self, a: CircularSingletonA = FunctionInject(token="circ_a")
            ) -> None:
                self.a = a
                self.id = uuid4()

        def make_a(b: CircularSingletonB = FunctionInject()) -> CircularSingletonA:
            nonlocal calls
            calls += 1
            return CircularSingletonA(b=b)

        self.container.add_factory(make_a, token="circ_a")
        self.container.add_dependency(CircularSingletonB)

        first = self.container.get_value(token="circ_a", singleton=True)
        second = self.container.get_value(token="circ_a", singleton=True)

        self.assertIs(first, second)
        self.assertEqual(calls, 1)
        self.assertEqual(first.id, first.b.a.id)

    def test_should_raise_clear_error_on_eager_access_to_unresolved_circular_proxy(
        self,
    ) -> None:
        container_1 = PyDit()
        container_1.add_factory(make_eager_cycle_target)
        container_1.add_dependency(EagerCycleClass)
        with self.assertRaises(CircularFactoryDependencyException):
            container_1.get_value(EagerClassTarget, singleton=True)
        # Failing factory must not leave a broken singleton in cache.
        with self.assertRaises(CircularFactoryDependencyException):
            container_1.get_value(EagerClassTarget, singleton=True)

        container_2 = PyDit()
        container_2.add_dependency(EagerEntryClass)
        container_2.add_factory(make_eager_produced)
        with self.assertRaises(CircularFactoryDependencyException):
            container_2.get_value(EagerEntryClass)

        container_3 = PyDit()
        container_3.add_factory(make_eager_factory_a)
        container_3.add_factory(make_eager_factory_b)
        with self.assertRaises(CircularFactoryDependencyException):
            container_3.get_value(EagerFactoryA)

    def test_should_integrate_factories_with_property_decorator_and_injected_functions(
        self,
    ) -> None:
        class FormatterProtocol(Protocol):
            def format_msg(self, text: str) -> str:
                pass

        class UpperFormatter:
            def __init__(self, prefix: str) -> None:
                self.prefix = prefix

            def format_msg(self, text: str) -> str:
                return f"{self.prefix}:{text.upper()}"

        def make_formatter(
            prefix: str = FunctionInject(token="prefix"),
        ) -> UpperFormatter:
            return UpperFormatter(prefix=prefix)

        def publish_message(
            text: str, formatter: FormatterProtocol = FunctionInject()
        ) -> str:
            return formatter.format_msg(text)

        class Service:
            @self.container.inject()
            def formatter(self) -> FormatterProtocol:
                return cast(Any, None)

        self.container.add_dependency("LOG", token="prefix")
        self.container.add_factory(make_formatter)
        self.container.add_dependency(publish_message, token="publish")

        self.assertEqual(Service().formatter.format_msg("ok"), "LOG:OK")
        publish_fn = self.container.get_value(token="publish")
        self.assertEqual(publish_fn("hello"), "LOG:HELLO")

    def test_should_support_injectable_factory_as_decorator_and_preserve_function(
        self,
    ) -> None:
        self.addCleanup(default_container.clear)
        default_container.clear()

        class ConfigA:
            def __init__(self, name: str) -> None:
                self.name = name

        class ConfigB:
            def __init__(self, name: str) -> None:
                self.name = name

        @injectable_factory
        def make_config_a() -> ConfigA:
            return ConfigA(name="bare")

        @injectable_factory()
        def make_config_b() -> ConfigB:
            return ConfigB(name="parens")

        @injectable_factory(token="token_cfg")
        def make_token_cfg() -> dict[str, str]:
            return {"mode": "decorated"}

        self.assertIsNotNone(make_config_a)
        self.assertIsNotNone(make_config_b)
        self.assertIsNotNone(make_token_cfg)
        self.assertEqual(make_config_a().name, "bare")
        self.assertEqual(make_config_b().name, "parens")
        self.assertEqual(make_token_cfg(), {"mode": "decorated"})

        self.assertEqual(default_container.get_value(ConfigA).name, "bare")
        self.assertEqual(default_container.get_value(ConfigB).name, "parens")
        self.assertEqual(
            default_container.get_value(token="token_cfg"), {"mode": "decorated"}
        )

        with self.assertRaises(InvalidFactoryException):
            injectable_factory(cast(Any, None), token="bad_none")

    def test_should_support_container_factory_decorator_isolated_per_instance(
        self,
    ) -> None:
        container_a = PyDit()
        container_b = PyDit()

        class ClientA:
            def __init__(self, label: str) -> None:
                self.label = label

        class ClientB:
            def __init__(self, label: str) -> None:
                self.label = label

        @container_a.factory
        def make_client_a() -> ClientA:
            return ClientA(label="a")

        @container_a.factory()
        def make_client_b() -> ClientB:
            return ClientB(label="b")

        @container_a.factory(token="custom_client")
        def make_custom() -> str:
            return "custom-a"

        self.assertEqual(make_client_a().label, "a")
        self.assertEqual(make_client_b().label, "b")
        self.assertEqual(make_custom(), "custom-a")

        self.assertEqual(container_a.get_value(ClientA).label, "a")
        self.assertEqual(container_a.get_value(ClientB).label, "b")
        self.assertEqual(container_a.get_value(token="custom_client"), "custom-a")

        with self.assertRaises(PyDitDependencyNotFoundException):
            container_b.get_value(ClientA)
        with self.assertRaises(PyDitDependencyNotFoundException):
            container_b.get_value(token="custom_client")

    def test_should_clean_stale_subclass_entries_when_reregistering_same_token(
        self,
    ) -> None:
        class ServiceA:
            def __init__(self) -> None:
                self.kind = "A"

        class ServiceB:
            def __init__(self) -> None:
                self.kind = "B"

        def make_a() -> ServiceA:
            return ServiceA()

        def make_b() -> ServiceB:
            return ServiceB()

        self.container.add_factory(make_a, token="svc")
        self.container.add_factory(make_b, token="svc")

        with self.assertRaises(PyDitDependencyNotFoundException):
            self.container.get_value(ServiceA, singleton=True)

        resolved_by_token = self.container.get_value(token="svc", singleton=True)
        resolved_by_type = self.container.get_value(ServiceB, singleton=True)
        self.assertIsInstance(resolved_by_token, ServiceB)
        self.assertIs(resolved_by_token, resolved_by_type)

        # Also verify standard add_dependency cleanup on token override.
        self.container.add_dependency(ServiceA, token="dep_tok")
        self.container.add_dependency(ServiceB, token="dep_tok")
        with self.assertRaises(PyDitDependencyNotFoundException):
            self.container.get_value(ServiceA)
        self.assertIsInstance(self.container.get_value(token="dep_tok"), ServiceB)

    def test_should_not_poison_singleton_cache_on_class_factory_cycle_failure(
        self,
    ) -> None:
        self.container.add_dependency(EagerEntryClass)
        self.container.add_factory(make_eager_produced)

        with self.assertRaises(CircularFactoryDependencyException):
            self.container.get_value(EagerEntryClass, singleton=True)
        with self.assertRaises(CircularFactoryDependencyException):
            self.container.get_value(EagerEntryClass, singleton=True)

    def test_should_handle_indirect_three_node_cycle_lazily_and_fail_cleanly_on_eager(
        self,
    ) -> None:
        lazy_container = PyDit()
        lazy_container.add_dependency(IndirectCycleA)
        lazy_container.add_dependency(IndirectCycleB)
        lazy_container.add_factory(make_indirect_cycle_c)

        a = lazy_container.get_value(IndirectCycleA)
        self.assertIsInstance(a, IndirectCycleA)
        self.assertIsInstance(a.b, IndirectCycleB)
        self.assertIsInstance(a.b.c, IndirectCycleC)
        self.assertEqual(a.id, a.b.c.a.id)

        eager_container = PyDit()
        eager_container.add_dependency(IndirectCycleA)
        eager_container.add_dependency(IndirectCycleB)
        eager_container.add_factory(make_eager_indirect_cycle_c)

        with self.assertRaises(CircularFactoryDependencyException):
            eager_container.get_value(IndirectCycleA)

    def test_should_reject_self_circular_factory_returning_placeholder(self) -> None:
        self.container.add_factory(make_self_circular)

        with self.assertRaises(CircularFactoryDependencyException):
            self.container.get_value(SelfCircularFactoryValue)

    def test_should_support_unhashable_dataclass_callable_as_factory(self) -> None:
        class Product:
            def __init__(self, label: str) -> None:
                self.label = label

        @dataclass
        class UnhashableFactory:
            prefix: str

            def __call__(
                self, suffix: str = FunctionInject(token="suffix")
            ) -> Product:
                return Product(label=f"{self.prefix}:{suffix}")

        self.container.add_dependency("v1", token="suffix")
        self.container.add_factory(UnhashableFactory(prefix="item"))

        product = self.container.get_value(Product)
        self.assertEqual(product.label, "item:v1")

    def test_should_register_async_callable_objects_partials_and_generators(
        self,
    ) -> None:
        class AsyncCallableFactory:
            async def __call__(self) -> dict[str, str]:
                return {"ok": "yes"}

        async def async_fn(prefix: str) -> dict[str, str]:
            return {"prefix": prefix}

        async def async_gen() -> AsyncIterator[int]:
            yield 1

        self.container.add_factory(AsyncCallableFactory(), token="async_obj")
        self.container.add_factory(partial(async_fn, "p"), token="async_partial")
        self.container.add_factory(
            partial(AsyncCallableFactory()), token="async_obj_partial"
        )
        self.container.add_factory(async_gen, token="async_gen")

        for tok in ("async_obj", "async_partial", "async_obj_partial", "async_gen"):
            with self.assertRaises(AsyncDependencyInSyncContextException):
                self.container.get_value(token=tok)

    def test_should_reject_unindexable_builtin_or_typing_bases_without_token(
        self,
    ) -> None:
        T = TypeVar("T")

        def make_object() -> object:
            return object()

        def make_protocol() -> Protocol:
            return cast(Protocol, object())

        def make_generic() -> Generic[T]:  # type: ignore[type-arg]
            return cast(Any, object())

        def make_bare_generic() -> Generic:  # type: ignore[type-arg]
            return cast(Any, object())

        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(make_object)
        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(make_protocol)
        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(cast(Any, make_generic))
        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(cast(Any, make_bare_generic))

    def test_should_cache_none_result_when_singleton_is_true(self) -> None:
        calls = 0

        def make_nothing() -> None:
            nonlocal calls
            calls += 1
            return None

        self.container.add_factory(make_nothing, token="nothing")

        self.assertIsNone(self.container.get_value(token="nothing", singleton=True))
        self.assertIsNone(self.container.get_value(token="nothing", singleton=True))
        self.assertEqual(calls, 1)

    def test_should_support_factory_returning_callable_injected_into_class(
        self,
    ) -> None:
        class CallableHandler:
            def __init__(self, tag: str) -> None:
                self.tag = tag

            def __call__(self, payload: str) -> str:
                return f"{self.tag}:{payload}"

        class Consumer:
            def __init__(self, handler: CallableHandler = FunctionInject()) -> None:
                self.handler = handler

        def make_handler() -> CallableHandler:
            return CallableHandler(tag="evt")

        self.container.add_factory(make_handler)
        self.container.add_dependency(Consumer)

        consumer = self.container.get_value(Consumer)
        self.assertEqual(consumer.handler.tag, "evt")
        self.assertEqual(consumer.handler("created"), "evt:created")

    def test_should_bind_posonly_varargs_and_partial_kwargs_in_factory(self) -> None:
        class Report:
            def __init__(self, text: str) -> None:
                self.text = text

        def build_posonly(
            env: str = FunctionInject(token="env"),
            /,
            *extra: Any,
            **kwargs: Any,
        ) -> Report:
            return Report(text=f"env={env}")

        def build_with_kw(
            prefix: str, suffix: str = FunctionInject(token="suffix")
        ) -> str:
            return f"{prefix}:{suffix}"

        self.container.add_dependency("prod", token="env")
        self.container.add_dependency("ok", token="suffix")
        self.container.add_factory(build_posonly)
        self.container.add_factory(partial(build_with_kw, prefix="api"), token="kw_tag")

        self.assertEqual(self.container.get_value(Report).text, "env=prod")
        self.assertEqual(self.container.get_value(token="kw_tag"), "api:ok")

    def test_should_synchronize_concurrent_factory_singleton_initialization(
        self,
    ) -> None:
        calls = 0

        class SlowClient:
            def __init__(self) -> None:
                self.id = uuid4()

        def make_slow_client() -> SlowClient:
            nonlocal calls
            time.sleep(0.02)
            calls += 1
            return SlowClient()

        self.container.add_factory(make_slow_client)

        barrier = threading.Barrier(3, timeout=2.0)
        results: list[SlowClient] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                barrier.wait()
                results.append(self.container.get_value(SlowClient, singleton=True))
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 3)
        self.assertEqual(calls, 1)
        self.assertIs(results[0], results[1])
        self.assertIs(results[1], results[2])

    def test_should_reject_indirect_proxy_cycles_without_recursion_error(
        self,
    ) -> None:
        two_hop_container = PyDit()
        two_hop_container.add_dependency(ProxyCycleClassA)
        two_hop_container.add_factory(make_proxy_cycle_b)
        with self.assertRaises(CircularFactoryDependencyException):
            two_hop_container.get_value(ProxyCycleClassA)

        three_hop_container = PyDit()
        three_hop_container.add_factory(make_three_hop_a)
        three_hop_container.add_dependency(ThreeHopProxyB)
        three_hop_container.add_factory(make_three_hop_c)
        with self.assertRaises(CircularFactoryDependencyException):
            three_hop_container.get_value(ThreeHopProxyA)

    def test_should_preserve_cached_singleton_when_invalid_add_factory_fails(
        self,
    ) -> None:
        class Service:
            def __init__(self) -> None:
                self.id = uuid4()

        def make_service() -> Service:
            return Service()

        def missing_return_factory():
            return Service()

        self.container.add_factory(make_service, token="svc")
        cached = self.container.get_value(token="svc", singleton=True)

        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(missing_return_factory)
        with self.assertRaises(InvalidFactoryException):
            self.container.add_factory(cast(Any, "not_callable"), token="svc")

        after_failed_override = self.container.get_value(token="svc", singleton=True)
        self.assertIs(cached, after_failed_override)
