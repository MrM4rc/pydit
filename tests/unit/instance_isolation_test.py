from abc import ABC, abstractmethod
import logging
import threading
import time
from typing import Any, Protocol, cast
import unittest
from uuid import uuid4

from pydit import PyDit
from pydit.core.inject import FunctionInject
from pydit.exceptions.dependency_not_found import PyDitDependencyNotFoundException
import pydit.utils.logging as logging_utils


class NonRootCircularA:
    def __init__(self, b: "NonRootCircularB" = FunctionInject()):
        self.b = b
        self.id = uuid4()


class NonRootCircularB:
    def __init__(self, a: NonRootCircularA = FunctionInject()):
        self.a = a
        self.id = uuid4()


class NonRootEntryService:
    def __init__(self, a: NonRootCircularA = FunctionInject()):
        self.a = a


class ReentrantInnerSingleton:
    def __init__(self):
        self.id = uuid4()


class ReentrantOuterSingleton:
    def __init__(self, inner: ReentrantInnerSingleton = FunctionInject(singleton=True)):
        self.inner = inner
        self.id = uuid4()


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class InstanceIsolationTest(unittest.TestCase):
    def test_should_isolate_tokens_across_containers(self):
        container_a = PyDit()
        container_b = PyDit()

        container_a.add_dependency({"host": "db-a"}, token="db_config")

        self.assertEqual(
            container_a.get_value(token="db_config"),
            {"host": "db-a"},
        )
        with self.assertRaises(PyDitDependencyNotFoundException):
            container_b.get_value(token="db_config")

        container_b.add_dependency({"host": "db-b"}, token="db_config")

        self.assertEqual(
            container_a.get_value(token="db_config"),
            {"host": "db-a"},
        )
        self.assertEqual(
            container_b.get_value(token="db_config"),
            {"host": "db-b"},
        )

    def test_should_isolate_subclass_and_protocol_and_respect_override(self):
        class IUserRepo(ABC):
            @abstractmethod
            def name(self) -> str:
                pass

        class RepoA(IUserRepo):
            def name(self) -> str:
                return "repo-a"

        class RepoB(IUserRepo):
            def name(self) -> str:
                return "repo-b"

        class IGreetingProtocol(Protocol):
            def greet(self) -> str:
                pass

        class GreeterA:
            def greet(self) -> str:
                return "hello-a"

        class GreeterB:
            def greet(self) -> str:
                return "hello-b"

        container_a = PyDit()
        container_b = PyDit()

        container_a.add_dependency(RepoA)
        container_b.add_dependency(RepoB)
        container_a.add_dependency(GreeterA)
        container_b.add_dependency(GreeterB)

        resolved_a = container_a.get_value(IUserRepo)
        resolved_b = container_b.get_value(IUserRepo)
        self.assertIsInstance(resolved_a, RepoA)
        self.assertIsInstance(resolved_b, RepoB)

        proto_a = container_a.get_value(IGreetingProtocol)
        proto_b = container_b.get_value(IGreetingProtocol)
        self.assertIsInstance(proto_a, GreeterA)
        self.assertIsInstance(proto_b, GreeterB)

        # Latest registration wins on override within the same container.
        container_a.add_dependency(RepoB)
        overridden_repo = container_a.get_value(IUserRepo)
        self.assertIsInstance(overridden_repo, RepoB)

        container_a.add_dependency(GreeterB)
        overridden_proto = container_a.get_value(IGreetingProtocol)
        self.assertIsInstance(overridden_proto, GreeterB)

        # Overriding or re-registering invalidates cached singletons.
        class BoxV1:
            def __init__(self):
                self.id = uuid4()

        container_a.add_dependency(BoxV1, token="box")
        first_box = container_a.get_value(token="box", singleton=True)
        container_a.add_dependency(BoxV1, token="box")
        second_box = container_a.get_value(token="box", singleton=True)
        self.assertIsNot(first_box, second_box)

        container_a.add_dependency(BoxV1)
        class_first = container_a.get_value(BoxV1, singleton=True)
        container_a.add_dependency(BoxV1)
        class_second = container_a.get_value(BoxV1, singleton=True)
        self.assertIsNot(class_first, class_second)

    def test_should_isolate_inject_decorator_per_container(self):
        class IService(ABC):
            @abstractmethod
            def label(self) -> str:
                pass

        class ServiceA(IService):
            def label(self) -> str:
                return "A"

        class ServiceB(IService):
            def label(self) -> str:
                return "B"

        container_a = PyDit()
        container_b = PyDit()

        container_a.add_dependency(ServiceA)
        container_b.add_dependency(ServiceB)

        class ConsumerA:
            @container_a.inject()
            def service(self) -> IService:
                return cast(Any, None)

        class ConsumerB:
            @container_b.inject()
            def service(self) -> IService:
                return cast(Any, None)

        self.assertEqual(ConsumerA().service.label(), "A")
        self.assertEqual(ConsumerB().service.label(), "B")

    def test_should_isolate_singletons_and_support_unhashable_values(self):
        class TrackedService:
            def __init__(self):
                self.id = uuid4()

        container_a = PyDit()
        container_b = PyDit()

        container_a.add_dependency(TrackedService)
        container_b.add_dependency(TrackedService)

        class ConsumerA:
            @container_a.inject(singleton=True)
            def service(self) -> TrackedService:
                return cast(Any, None)

        first_a = container_a.get_value(TrackedService, singleton=True)
        second_a = container_a.get_value(TrackedService, singleton=True)
        injected_a = ConsumerA().service
        first_b = container_b.get_value(TrackedService, singleton=True)

        self.assertIs(first_a, second_a)
        self.assertIs(first_a, injected_a)
        self.assertIsNot(first_a, first_b)

        cfg_a = {"env": "prod"}
        cfg_b = {"env": "staging"}
        container_a.add_dependency(cfg_a, token="cfg")
        container_b.add_dependency(cfg_b, token="cfg")

        resolved_cfg_a = container_a.get_value(token="cfg", singleton=True)
        resolved_cfg_a_again = container_a.get_value(token="cfg", singleton=True)
        resolved_cfg_b = container_b.get_value(token="cfg", singleton=True)

        self.assertIs(resolved_cfg_a, cfg_a)
        self.assertIs(resolved_cfg_a_again, cfg_a)
        self.assertIs(resolved_cfg_b, cfg_b)
        self.assertIsNot(resolved_cfg_a, resolved_cfg_b)

    def test_should_not_cache_stale_solved_types_and_resolve_non_root_cycles(self):
        class ConfigurableService:
            def __init__(self, cfg: dict[str, Any] = FunctionInject(token="cfg")):
                self.cfg = cfg

        container = PyDit()
        container.add_dependency({"version": 1}, token="cfg")
        container.add_dependency(ConfigurableService)

        first = container.get_value(ConfigurableService)
        self.assertEqual(first.cfg, {"version": 1})

        new_cfg = {"version": 2}
        container.add_dependency(new_cfg, token="cfg")

        second = container.get_value(ConfigurableService)
        self.assertEqual(second.cfg, {"version": 2})

        cycle_container = PyDit()
        cycle_container.add_dependency(NonRootCircularA)
        cycle_container.add_dependency(NonRootCircularB)
        cycle_container.add_dependency(NonRootEntryService)

        entry = cycle_container.get_value(NonRootEntryService)
        self.assertIsInstance(entry.a, NonRootCircularA)
        self.assertIsInstance(entry.a.b, NonRootCircularB)
        self.assertTrue(entry.a.b.__is_proxy__())  # type: ignore[attr-defined]
        self.assertEqual(entry.a.id, entry.a.b.a.id)

    def test_should_synchronize_concurrent_singleton_init_and_allow_reentrancy(self):
        init_calls = 0

        class SlowSingleton:
            def __init__(self):
                nonlocal init_calls
                time.sleep(0.02)
                init_calls += 1
                self.id = uuid4()

        container = PyDit()
        container.add_dependency(SlowSingleton)

        barrier = threading.Barrier(2, timeout=2.0)
        results: list[SlowSingleton] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                barrier.wait()
                results.append(container.get_value(SlowSingleton, singleton=True))
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(init_calls, 1)
        self.assertIs(results[0], results[1])

        reentrant_container = PyDit()
        reentrant_container.add_dependency(ReentrantInnerSingleton)
        reentrant_container.add_dependency(ReentrantOuterSingleton)

        class ReentrantInjectedOuter:
            @reentrant_container.inject(singleton=True)
            def inner(self) -> ReentrantInnerSingleton:
                return cast(Any, None)

            def __init__(self):
                self.resolved_inner = self.inner

        reentrant_container.add_dependency(ReentrantInjectedOuter)

        outer_via_param = reentrant_container.get_value(
            ReentrantOuterSingleton, singleton=True
        )
        outer_via_decorator = reentrant_container.get_value(
            ReentrantInjectedOuter, singleton=True
        )
        inner_direct = reentrant_container.get_value(
            ReentrantInnerSingleton, singleton=True
        )

        self.assertEqual(outer_via_param.inner.id, inner_direct.id)
        self.assertIs(getattr(outer_via_param.inner, "_pydit_value"), inner_direct)
        self.assertIs(outer_via_decorator.resolved_inner, inner_direct)

    def test_should_isolate_clear_and_disable_logging_per_container(self):
        class IRepo(ABC):
            @abstractmethod
            def tag(self) -> str:
                pass

        class RepoA(IRepo):
            def tag(self) -> str:
                return "a"

        class RepoB(IRepo):
            def tag(self) -> str:
                return "b"

        class SingletonBox:
            def __init__(self):
                self.id = uuid4()

        stdlib_logger = logging.getLogger("pydit.core.resolver")
        orig_level = stdlib_logger.level
        orig_propagate = stdlib_logger.propagate
        handler = _ListLogHandler()
        stdlib_logger.setLevel(logging.DEBUG)
        stdlib_logger.propagate = True
        stdlib_logger.addHandler(handler)

        def restore_logger() -> None:
            stdlib_logger.removeHandler(handler)
            stdlib_logger.setLevel(orig_level)
            stdlib_logger.propagate = orig_propagate

        self.addCleanup(restore_logger)

        container_a = PyDit()
        container_b = PyDit()

        self.assertFalse(hasattr(logging_utils, "all_loggers"))

        container_a.add_dependency("val-a", token="tok")
        container_a.add_dependency(RepoA)
        container_a.add_dependency(SingletonBox)

        container_b.add_dependency("val-b", token="tok")
        container_b.add_dependency(RepoB)
        container_b.add_dependency(SingletonBox)

        singleton_b_before = container_b.get_value(SingletonBox, singleton=True)

        container_a.disable_logging()
        self.assertTrue(stdlib_logger.propagate)

        handler.messages.clear()
        self.assertEqual(container_a.get_value(token="tok"), "val-a")
        self.assertEqual(handler.messages, [])

        self.assertEqual(container_b.get_value(token="tok"), "val-b")
        self.assertGreater(len(handler.messages), 0)

        _ = container_a.get_value(SingletonBox, singleton=True)
        container_a.clear()

        with self.assertRaises(PyDitDependencyNotFoundException):
            container_a.get_value(token="tok")
        with self.assertRaises(PyDitDependencyNotFoundException):
            container_a.get_value(IRepo)
        with self.assertRaises(PyDitDependencyNotFoundException):
            container_a.get_value(SingletonBox, singleton=True)

        self.assertEqual(container_b.get_value(token="tok"), "val-b")
        self.assertIsInstance(container_b.get_value(IRepo), RepoB)
        self.assertIs(
            container_b.get_value(SingletonBox, singleton=True),
            singleton_b_before,
        )

    def test_should_keep_untokenized_instances_and_functions_distinct(self):
        class GreeterProtocol(Protocol):
            def greet(self) -> str:
                pass

        class ParserProtocol(Protocol):
            def parse(self, text: str) -> str:
                pass

        class GreeterImpl:
            def greet(self) -> str:
                return "hi"

        class ParserImpl:
            def parse(self, text: str) -> str:
                return text.upper()

        def fn_a() -> str:
            return "fn-a"

        def fn_b() -> str:
            return "fn-b"

        greeter = GreeterImpl()
        parser = ParserImpl()

        container = PyDit()
        container.add_dependency(greeter)
        container.add_dependency(parser)
        container.add_dependency(fn_a)
        container.add_dependency(fn_b)

        self.assertIs(container.get_value(GreeterProtocol), greeter)
        self.assertIs(container.get_value(ParserProtocol), parser)
        self.assertEqual(container.get_value(fn_a)(), "fn-a")
        self.assertEqual(container.get_value(fn_b)(), "fn-b")

    def test_should_distinguish_transient_and_singleton_sibling_parameters(self):
        class Svc:
            def __init__(self):
                self.id = uuid4()

        class Consumer:
            def __init__(
                self,
                transient: Svc = FunctionInject(singleton=False),
                shared: Svc = FunctionInject(singleton=True),
            ):
                self.transient = transient
                self.shared = shared

        container = PyDit()
        container.add_dependency(Svc)
        container.add_dependency(Consumer)

        consumer = container.get_value(Consumer)
        shared_direct = container.get_value(Svc, singleton=True)

        self.assertIs(getattr(consumer.shared, "_pydit_value"), shared_direct)
        self.assertIsNot(getattr(consumer.transient, "_pydit_value"), shared_direct)
        self.assertNotEqual(consumer.transient.id, consumer.shared.id)

    def test_should_short_circuit_cached_singleton_without_rewalking_graph(self):
        from unittest.mock import patch

        class Leaf:
            def __init__(self):
                self.id = uuid4()

        class Root:
            def __init__(self, leaf: Leaf = FunctionInject()):
                self.leaf = leaf
                self.id = uuid4()

        container = PyDit()
        container.add_dependency(Leaf)
        container.add_dependency(Root)

        with patch.object(
            container._dep_resolver,
            "resolve_dependency",
            wraps=container._dep_resolver.resolve_dependency,
        ) as spy_resolve_dep:
            first = container.get_value(Root, singleton=True)
            cold_calls = spy_resolve_dep.call_count
            self.assertEqual(cold_calls, 2)  # Root + Leaf

            second = container.get_value(Root, singleton=True)
            third = container.get_value(Root, singleton=True)

            self.assertIs(first, second)
            self.assertIs(second, third)
            # Cached hits must not re-walk the dependency graph.
            self.assertEqual(spy_resolve_dep.call_count, cold_calls)

            # Re-registering or clearing must invalidate the cached singleton and re-resolve.
            container.add_dependency(Root)
            rebuilt = container.get_value(Root, singleton=True)
            self.assertIsNot(rebuilt, first)
            self.assertEqual(spy_resolve_dep.call_count, cold_calls * 2)

            container.clear()
            container.add_dependency(Leaf)
            container.add_dependency(Root)
            after_clear = container.get_value(Root, singleton=True)
            self.assertIsNot(after_clear, rebuilt)
            self.assertEqual(spy_resolve_dep.call_count, cold_calls * 3)

    def test_should_short_circuit_singleton_for_none_factory_protocol_token_and_scalar(self):
        from unittest.mock import patch

        class GreeterProto(Protocol):
            def greet(self) -> str:
                pass

        class GreeterImpl:
            def __init__(self) -> None:
                self.id = uuid4()

            def greet(self) -> str:
                return "hi"

        factory_calls = 0

        def make_none() -> None:
            nonlocal factory_calls
            factory_calls += 1
            return None

        container = PyDit()
        container.add_factory(make_none, token="none_factory")
        container.add_dependency(GreeterImpl)
        container.add_dependency({"env": "prod"}, token="cfg")

        with patch.object(
            container._dep_resolver,
            "resolve_dependency",
            wraps=container._dep_resolver.resolve_dependency,
        ) as spy_resolve_dep:
            # 1. Factory returning None must cache None and avoid re-calling factory.
            self.assertIsNone(container.get_value(token="none_factory", singleton=True))
            self.assertIsNone(container.get_value(token="none_factory", singleton=True))
            self.assertEqual(factory_calls, 1)
            self.assertEqual(spy_resolve_dep.call_count, 1)

            # 2. Protocol lookup must also short-circuit after first singleton build.
            greeter_a = container.get_value(GreeterProto, singleton=True)
            greeter_b = container.get_value(GreeterProto, singleton=True)
            self.assertIs(greeter_a, greeter_b)
            self.assertEqual(spy_resolve_dep.call_count, 2)

            # 3. Token lookup and non-callable cached values short-circuit cleanly.
            cfg_a = container.get_value(token="cfg", singleton=True)
            cfg_b = container.get_value(token="cfg", singleton=True)
            self.assertEqual(cfg_a, {"env": "prod"})
            self.assertIs(cfg_a, cfg_b)
            self.assertEqual(spy_resolve_dep.call_count, 3)
