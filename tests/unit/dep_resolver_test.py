from abc import abstractmethod
from typing import Any, Literal, Protocol
from typing_extensions import override
import unittest
from unittest import mock

from pydit import PyDit, default_container, injectable
from pydit.core.dependencies import Dependency
from pydit.core.inject import FunctionInject
from pydit.core.registry import DependencyRegistry
from pydit.core.resolver import DependencyResolver
from pydit.exceptions.dependency_not_found import PyDitDependencyNotFoundException
from pydit.exceptions.missing_default_value import MissingDefaultValueException
from pydit.utils.get_class_token import get_class_token


class CircularA:
    def __init__(self, b: "CircularB" = FunctionInject()):
        self.b = b


class CircularB:
    def __init__(self, a: CircularA = FunctionInject()):
        self.a = a


class CircularC:
    def __init__(self, d: "CircularD" = FunctionInject()):
        self.d = d


class CircularD:
    def __init__(self, e: "CircularE" = FunctionInject()):
        self.e = e


class CircularE:
    def __init__(self, c: CircularC = FunctionInject()):
        self.c = c


class ResolverTest(unittest.TestCase):
    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.maxDiff = None

    @override
    def setUp(self):
        self.registry = DependencyRegistry()
        self.resolver = DependencyResolver(self.registry)

    def test_should_resolve_dependencies_by_token(self):
        self.registry.register(
            {"host": "localhost", "port": 1234, "user": "user", "password": "teste"},
            token="db_credentials",
        )

        dep = self.resolver.resolve(None, token="db_credentials")

        self.assertEqual(
            dep,
            [
                (
                    Dependency(
                        {
                            "host": "localhost",
                            "port": 1234,
                            "user": "user",
                            "password": "teste",
                        },
                        "db_credentials",
                        singleton=False,
                    ),
                    [],
                    False,
                )
            ],
        )

    def test_should_resolve_dependency_by_subclass(self):
        class Test:
            def hello(self):
                return "World"

            def meow(self):
                return "🐱"

        class Subclass(Test):
            """
            This class should be compatible with parent class by inheritance
            """

            def ops(self):
                pass

        self.registry.register(Subclass)

        dep = self.resolver.resolve(Test)

        self.assertEqual(
            dep,
            [
                (
                    Dependency(Subclass, get_class_token(Subclass), singleton=False),
                    [],
                    False,
                )
            ],
        )

    def test_should_resolve_dependency_by_protocol(self):
        """
        Should resolve dependencies by annotations/protocol typing
        """

        class Test(Protocol):
            @abstractmethod
            def hello(self) -> Literal["World"]:
                pass

            @abstractmethod
            def meow(self) -> Literal["🐱"]:
                pass

        class Subclass:
            """
            This class should be compatible with parent class by inheritance
            """

            def hello(self) -> Literal["World"]:
                return "World"

            def meow(self) -> Literal["🐱"]:
                return "🐱"

        self.registry.register(Subclass)

        dep = self.resolver.resolve(Test)

        self.assertEqual(
            dep,
            [
                (
                    Dependency(Subclass, get_class_token(Subclass), singleton=False),
                    [],
                    False,
                )
            ],
        )

    def test_should_not_resolve_incompatible_dependency_by_protocol(self):
        """
        Should not resolve dependencies by annotations/protocol typing
        """

        class Test(Protocol):
            @abstractmethod
            def hello(self) -> Literal["World"]:
                pass

            @abstractmethod
            def meow(self) -> Literal["🐱"]:
                pass

        class IncompatibleSubclass:
            """
            This class should be compatible with parent class by inheritance
            """

            def hello(self) -> Literal["World"]:
                return "World"

        self.registry.register(IncompatibleSubclass)

        with self.assertRaises(PyDitDependencyNotFoundException):
            self.resolver.resolve(Test)

    def test_should_not_resolve_by_protocol_when_method_return_type_is_incompatible(
        self,
    ):
        """
        Should not resolve when candidate method return type does not match protocol
        """

        class Test(Protocol):
            @abstractmethod
            def hello(self) -> Literal["World"]:
                pass

        class IncompatibleReturnSubclass:
            def hello(self) -> str:
                return "World"

        self.registry.register(IncompatibleReturnSubclass)

        with self.assertRaises(PyDitDependencyNotFoundException):
            self.resolver.resolve(Test)

    def test_should_not_resolve_by_protocol_when_method_param_type_is_incompatible(
        self,
    ):
        """
        Should not resolve when candidate method parameter types do not match protocol
        """

        class Test(Protocol):
            @abstractmethod
            def calculate(self, x: int) -> int:
                pass

        class IncompatibleParamSubclass:
            def calculate(self, x: str) -> int:
                return len(x)

        self.registry.register(IncompatibleParamSubclass)

        with self.assertRaises(PyDitDependencyNotFoundException):
            self.resolver.resolve(Test)

    def test_should_not_resolve_by_protocol_when_class_has_no_methods(self):
        """
        Should not resolve dependencies by annotations/protocol typing
        """

        class Test(Protocol):
            @abstractmethod
            def hello(self) -> Literal["World"]:
                pass

            @abstractmethod
            def meow(self) -> Literal["🐱"]:
                pass

        class IncompatibleSubclass:
            """
            This class should be compatible with parent class by inheritance
            """

            pass

        self.registry.register(12, token="some_number")
        self.registry.register(IncompatibleSubclass)

        with self.assertRaises(PyDitDependencyNotFoundException):
            self.resolver.resolve(Test)

    def test_should_throw_missing_default_value(self):
        class Test:
            def __init__(self, value: int):
                self.value = value

        self.registry.register(Test)

        with self.assertRaises(MissingDefaultValueException) as context:
            self.resolver.resolve(Test)

        self.assertEqual("value", context.exception.parameter_name)

        class TestWithMultipleParams:
            def __init__(self, value: int, name: str = "default"):
                self.value = value
                self.name = name

        self.registry.register(TestWithMultipleParams)

        with self.assertRaises(MissingDefaultValueException) as context:
            self.resolver.resolve(TestWithMultipleParams)

        self.assertEqual("value", context.exception.parameter_name)

    def test_should_resolve_dependency_with_constructor_params(self):
        self.registry.register(30, token="refresh_time")
        self.registry.register(
            {"host": "localhost", "port": 1234, "user": "user", "password": "teste"},
            token="db_credentials",
        )

        class Test:
            def __init__(
                self,
                refresh_time: int = FunctionInject(token="refresh_time"),
                db_credentials: dict[str, Any] = FunctionInject(token="db_credentials"),
            ):
                self.refresh_time = refresh_time
                self.db_credentials = db_credentials

        self.registry.register(Test)

        dep = self.resolver.resolve(Test)

        self.assertEqual(
            dep,
            [
                (
                    Dependency(
                        Test,
                        get_class_token(Test),
                        singleton=False,
                    ),
                    [
                        (Dependency(30, "refresh_time", singleton=False), [], False),
                        (
                            Dependency(
                                {
                                    "host": "localhost",
                                    "port": 1234,
                                    "user": "user",
                                    "password": "teste",
                                },
                                "db_credentials",
                                singleton=False,
                            ),
                            [],
                            False,
                        ),
                    ],
                    False,
                )
            ],
        )

    def test_should_resolve_circular_dependencies_with_one_level(self):
        self.registry.register(CircularA)
        self.registry.register(CircularB)

        dep = self.resolver.resolve(CircularA)

        self.assertEqual(
            dep,
            [
                (
                    Dependency(
                        CircularA,
                        get_class_token(CircularA),
                        singleton=False,
                    ),
                    [
                        (
                            Dependency(
                                CircularB,
                                get_class_token(CircularB),
                                singleton=False,
                            ),
                            [
                                (
                                    Dependency(
                                        CircularA,
                                        get_class_token(CircularA),
                                        singleton=False,
                                    ),
                                    mock.ANY,
                                    False,
                                )
                            ],
                            False,
                        )
                    ],
                    False,
                )
            ],
        )

    def test_should_resolve_circular_dependencies_with_multiple_levels(self):
        self.registry.register(CircularC)
        self.registry.register(CircularD)
        self.registry.register(CircularE)

        dep = self.resolver.resolve(CircularC)

        self.assertEqual(
            dep,
            [
                (
                    Dependency(
                        CircularC,
                        get_class_token(CircularC),
                        singleton=False,
                    ),
                    [
                        (
                            Dependency(
                                CircularD,
                                get_class_token(CircularD),
                                singleton=False,
                            ),
                            [
                                (
                                    Dependency(
                                        CircularE,
                                        get_class_token(CircularE),
                                        singleton=False,
                                    ),
                                    [
                                        (
                                            Dependency(
                                                CircularC,
                                                get_class_token(CircularC),
                                                singleton=False,
                                            ),
                                            mock.ANY,
                                            False,
                                        )
                                    ],
                                    False,
                                )
                            ],
                            False,
                        )
                    ],
                    False,
                )
            ],
        )

    def test_should_register_into_default_container_via_injectable_without_leak(self):
        self.addCleanup(default_container.clear)
        default_container.clear()

        injectable({"env": "legacy"}, token="legacy_cfg")
        isolated = PyDit()

        self.assertEqual(
            default_container.get_value(token="legacy_cfg"), {"env": "legacy"}
        )
        with self.assertRaises(PyDitDependencyNotFoundException):
            isolated.get_value(token="legacy_cfg")
