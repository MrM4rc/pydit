from abc import ABC, abstractmethod
import asyncio
import functools
import inspect
from pathlib import Path
from typing import Any, Callable, Protocol, cast
from typing_extensions import override
import unittest
from uuid import UUID, uuid4
import pydit
from pydit.core.inject import FunctionInject
from pydit.exceptions.cant_set_dependency_property import (
    CantSetDependencyPropertyException,
)
from pydit.exceptions.missing_default_value import MissingDefaultValueException
from pydit.types.dependency_proxy import DependencyProxy

UserType = dict[str, Any]


class CircularDependencyA:
    def __init__(self, b: "CircularDependencyB" = FunctionInject()):
        self.b = b
        self.id = uuid4()


class CircularDependencyB:
    def __init__(self, a: CircularDependencyA = FunctionInject()):
        self.a = a
        self.id = uuid4()


class CircularDependencyC:
    def __init__(self, d: "CircularDependencyD" = FunctionInject()):
        self.d = d
        self.id = uuid4()


class CircularDependencyD:
    def __init__(self, e: "CircularDependencyE" = FunctionInject()):
        self.e = e
        self.id = uuid4()


class CircularDependencyE:
    def __init__(self, c: CircularDependencyC = FunctionInject()):
        self.c = c
        self.id = uuid4()


class InjectionTest(unittest.TestCase):
    @override
    def setUp(self):
        self.pydit = pydit.PyDit()

    def test_should_inject_by_token(self):
        self.pydit.add_dependency(
            {
                "host": "localhost",
                "port": 1234,
                "user": "user",
                "password": "teste",
            },
            token="db_credentials",
        )

        class MyDBService:
            @self.pydit.inject(token="db_credentials")
            def credentials(self) -> dict[str, Any]:
                return cast(Any, None)

        db_service = MyDBService()

        self.assertEqual(
            db_service.credentials,
            {
                "host": "localhost",
                "port": 1234,
                "user": "user",
                "password": "teste",
            },
        )

    def test_should_inject_by_subclass(self):

        class IUserRepository(ABC):
            @abstractmethod
            def create(self, data: UserType) -> None:
                pass

            @abstractmethod
            def get_by_id(self, id_: UUID) -> UserType:
                pass

            @abstractmethod
            def list_(self) -> list[UserType]:
                pass

        class UserRepository(IUserRepository):
            def __init__(self):
                print("Credentiaals ==>", self.credentials)

                self._users: list[dict[str, Any]] = []

            @self.pydit.inject(token="db_credentials")
            def credentials(self) -> dict[str, Any]:
                return cast(Any, None)

            @override
            def create(self, data: dict[str, Any]):
                self._users.append(data)

            @override
            def get_by_id(self, id_: UUID) -> dict[str, Any]:
                for user in self._users:
                    if user.get("id") != id_:
                        continue

                    return user

                raise ValueError("NotFound")

            @override
            def list_(self) -> list[UserType]:
                return self._users

        self.pydit.add_dependency(
            {
                "host": "localhost",
                "port": 1234,
                "user": "user",
                "password": "teste",
            },
            token="db_credentials",
        )
        self.pydit.add_dependency(UserRepository)

        class UserService:
            @self.pydit.inject()
            def repository(self) -> IUserRepository:
                return cast(Any, None)

            def create(self, user: dict[str, Any]):
                self.repository.create(user)

            def get_by_id(self, id_: UUID):
                return self.repository.get_by_id(id_)

            def list_(self):
                return self.repository.list_()

        service = UserService()

        self._create_users(service.repository)

        self._total_users_is_equal_to(service.repository, 3)

        self._users_equal_to(
            service.repository,
            [
                {"id": "uuid1", "name": "MrM4rc"},
                {"id": "uuid2", "name": "Foo"},
                {"id": "uuid3", "name": "Bar"},
            ],
        )

        self._user_equal_to(
            service.repository, "uuid1", {"id": "uuid1", "name": "MrM4rc"}
        )

    def test_should_inject_by_protocol_with_inheritance(self):

        class IUserRepository(Protocol):
            @abstractmethod
            def create(self, data: UserType) -> None:
                pass

            @abstractmethod
            def get_by_id(self, id_: UUID) -> UserType:
                pass

            @abstractmethod
            def list_(self) -> list[UserType]:
                pass

        class UserRepository(IUserRepository):
            def __init__(self):
                print("Credentiaals ==>", self.credentials)

                self._users: list[dict[str, Any]] = []

            @self.pydit.inject(token="db_credentials")
            def credentials(self) -> dict[str, Any]:
                return cast(Any, None)

            @override
            def create(self, data: UserType):
                self._users.append(data)

            @override
            def get_by_id(self, id_: UUID) -> UserType:
                for user in self._users:
                    if user.get("id") != id_:
                        continue

                    return user

                raise ValueError("NotFound")

            @override
            def list_(self) -> list[UserType]:
                return self._users

        self.pydit.add_dependency(
            {
                "host": "localhost",
                "port": 1234,
                "user": "user",
                "password": "teste",
            },
            token="db_credentials",
        )
        self.pydit.add_dependency(UserRepository)

        class UserService:
            @self.pydit.inject()
            def repository(self) -> IUserRepository:
                return cast(Any, None)

            def create(self, user: dict[str, Any]):
                self.repository.create(user)

            def get_by_id(self, id_: UUID):
                return self.repository.get_by_id(id_)

            def list_(self):
                return self.repository.list_()

        service = UserService()

        self._create_users(service)
        self._total_users_is_equal_to(service.repository, 3)
        self._users_equal_to(
            service,
            [
                {"id": "uuid1", "name": "MrM4rc"},
                {"id": "uuid2", "name": "Foo"},
                {"id": "uuid3", "name": "Bar"},
            ],
        )

        self._user_equal_to(service, "uuid1", {"id": "uuid1", "name": "MrM4rc"})

    def test_should_inject_by_protocol_without_inheritance(self):

        class IUserRepository(Protocol):
            @abstractmethod
            def create(self, data: UserType) -> None:
                pass

            @abstractmethod
            def get_by_id(self, id_: UUID) -> UserType:
                pass

            @abstractmethod
            def list_(self) -> list[UserType]:
                pass

        class UserRepository:
            def __init__(self):
                print("Credentiaals ==>", self.credentials)

                self._users: list[dict[str, Any]] = []

            @self.pydit.inject(token="db_credentials")
            def credentials(self) -> dict[str, Any]:
                return cast(Any, None)

            def create(self, data: UserType):
                self._users.append(data)

            def get_by_id(self, id_: UUID) -> UserType:
                for user in self._users:
                    if user.get("id") != id_:
                        continue

                    return user

                raise ValueError("NotFound")

            def list_(self) -> list[UserType]:
                return self._users

        self.pydit.add_dependency(
            {
                "host": "localhost",
                "port": 1234,
                "user": "user",
                "password": "teste",
            },
            token="db_credentials",
        )
        self.pydit.add_dependency(UserRepository)

        class UserService:
            @self.pydit.inject()
            def repository(self) -> IUserRepository:
                return cast(Any, None)

            def create(self, user: dict[str, Any]):
                self.repository.create(user)

            def get_by_id(self, id_: UUID):
                return self.repository.get_by_id(id_)

            def list_(self):
                return self.repository.list_()

        service = UserService()

        self._create_users(service)

        self._total_users_is_equal_to(service.repository, 3)
        self._users_equal_to(
            service,
            [
                {"id": "uuid1", "name": "MrM4rc"},
                {"id": "uuid2", "name": "Foo"},
                {"id": "uuid3", "name": "Bar"},
            ],
        )

        self._user_equal_to(service, "uuid1", {"id": "uuid1", "name": "MrM4rc"})

    def test_should_inject_a_callable_value(self):
        self.pydit.add_dependency(lambda: {"hello": "world"}, "callable")

        class MyService:
            @self.pydit.inject(token="callable")
            def some_prop(self) -> Callable[[], dict[str, Any]]:
                return cast(Any, None)

        self.assertEqual(MyService().some_prop(), {"hello": "world"})

    def test_should_inject_singleton_instance(self):
        class MyService:
            def __init__(self):
                self.id = uuid4()

        self.pydit.add_dependency(MyService)

        class Consumer:
            @self.pydit.inject(singleton=True)
            def service_a(self) -> MyService:
                return cast(Any, None)

            @self.pydit.inject(singleton=True)
            def service_b(self) -> MyService:
                return cast(Any, None)

            @self.pydit.inject()
            def service_c(self) -> MyService:
                return cast(Any, None)

        consumer = Consumer()

        self.assertEqual(consumer.service_a.id, consumer.service_b.id)

        self.assertIs(consumer.service_a, consumer.service_b)

        self.assertNotEqual(consumer.service_a.id, consumer.service_c.id)

        self.assertIsNot(consumer.service_a, consumer.service_c)

    def test_should_inject_value_by_constructor_inject(self):
        class MyService:
            def __init__(
                self, config: dict[str, Any] = FunctionInject(token="service_config")
            ):
                self.config = config

        self.pydit.add_dependency({"key": "value"}, token="service_config")
        self.pydit.add_dependency(MyService)

        service = self.pydit.get_value(MyService)

        self.assertEqual(service.config, {"key": "value"})

    def test_should_inject_value_by_constructor_inject_with_no_token_or_type(self):
        class MyDependency:
            def say_hello(self) -> str:
                return "Hello!"

        class MyService:
            def __init__(self, dependency: MyDependency = FunctionInject()):
                self.dependency = dependency

        self.pydit.add_dependency(MyDependency)
        self.pydit.add_dependency(MyService)

        service = self.pydit.get_value(MyService)

        self.assertEqual(service.dependency.say_hello(), "Hello!")

    def test_should_inject_value_by_constructor_and_handle_default_value(self):
        class DependencyKlass:
            def say_hello(self) -> str:
                return "Hello!"

        class MyService:
            def __init__(
                self,
                test: int = 17,
                dep: DependencyKlass = FunctionInject(),
                name: str = "default_name",
            ):
                self.dep = dep
                self.name = name
                self.test = test

        self.pydit.add_dependency(DependencyKlass)
        self.pydit.add_dependency(MyService)

        service = self.pydit.get_value(MyService)

        self.assertEqual(service.dep.say_hello(), "Hello!")
        self.assertEqual(service.name, "default_name")
        self.assertEqual(service.test, 17)

    def test_should_throw_no_default_value_exception_when_no_default_value_is_provided(
        self,
    ):
        class MyService:
            def __init__(self, test: int, name: str = "default_name"):
                self.name = name
                self.test = test

        self.pydit.add_dependency(MyService)

        with self.assertRaises(MissingDefaultValueException):
            self.pydit.get_value(MyService)

    def test_should_resolve_circular_dependencies_with_one_level(self):
        self.pydit.add_dependency(CircularDependencyA)
        self.pydit.add_dependency(CircularDependencyB)

        a_instance = self.pydit.get_value(CircularDependencyA)

        self.assertIsInstance(a_instance, CircularDependencyA)
        self.assertIsInstance(a_instance.b, CircularDependencyB)
        self.assertTrue(a_instance.b.__is_proxy__())  # type: ignore
        self.assertEqual(a_instance.id, a_instance.b.a.id)

    def test_should_resolve_circular_dependencies_with_multiple_levels(self):
        self.pydit.add_dependency(CircularDependencyC)
        self.pydit.add_dependency(CircularDependencyD)
        self.pydit.add_dependency(CircularDependencyE)

        c_instance = self.pydit.get_value(CircularDependencyC)

        self.assertIsInstance(c_instance, CircularDependencyC)
        self.assertIsInstance(c_instance.d, CircularDependencyD)
        self.assertTrue(c_instance.d.__is_proxy__())  # type: ignore
        self.assertIsInstance(c_instance.d.e, CircularDependencyE)
        self.assertTrue(c_instance.d.e.__is_proxy__())  # type: ignore
        self.assertEqual(c_instance.id, c_instance.d.e.c.id)

    def test_should_resolve_circular_dependencies_using_inject_decorator(self):
        class ServiceA:
            @self.pydit.inject()
            def service_a(self) -> "CircularDependencyA":
                return cast(Any, None)

        self.pydit.add_dependency(CircularDependencyA)
        self.pydit.add_dependency(CircularDependencyB)

        service = ServiceA()

        self.assertIsInstance(service.service_a, CircularDependencyA)
        self.assertIsInstance(service.service_a.b, CircularDependencyB)
        self.assertTrue(service.service_a.b.__is_proxy__())  # type: ignore
        self.assertEqual(service.service_a.id, service.service_a.b.a.id)

    def test_should_inject_value_inside_function(self):
        self.pydit.add_dependency(
            {"host": "localhost", "port": 1234, "user": "user", "password": "teste"},
            token="db_config",
        )

        class UrlParser(Protocol):
            @abstractmethod
            def parse(self, url: str) -> str:
                pass

        class RawUrlParser:
            def parse(self, url: str) -> str:
                return f"{url}-parsed"

        self.pydit.add_dependency(RawUrlParser)

        def test(db_config: dict[str, Any] = FunctionInject(token="db_config")):
            url = f"{db_config['host']}:{db_config['port']}"

            return url

        def test_2(
            test_fn: Callable[[], str] = FunctionInject(test),
            parser: UrlParser = FunctionInject(),
        ):
            url = test_fn()

            return parser.parse(url)

        self.pydit.add_dependency(test, token="test_fn")
        self.pydit.add_dependency(test_2, token="test_2")

        fn = self.pydit.get_value(type_=test, token="test_fn")
        fn2 = self.pydit.get_value(test_2)

        self.assertEqual(fn(), "localhost:1234")
        self.assertEqual(fn2(), "localhost:1234-parsed")

    def test_should_inject_value_inside_function_and_return_partial_function(self):
        self.pydit.add_dependency(
            {"host": "localhost", "port": 1234, "user": "user", "password": "teste"},
            "db_config",
        )

        def test(
            max_retry: int,
            db_config: dict[str, Any] = FunctionInject(token="db_config"),
        ):
            url = f"{db_config['host']}:{db_config['port']}-{max_retry}"

            return url

        self.pydit.add_dependency(test, token="test_fn")

        fn = self.pydit.get_value(type_=test, token="test_fn")

        self.assertEqual(fn(1), "localhost:1234-1")
        self.assertEqual(fn(17), "localhost:1234-17")

    def test_should_inject_singleton_instance_in_function(self):
        class User:
            def __init__(self):
                self.id = uuid4()

        def test(value: User = FunctionInject(singleton=True)):
            return value

        self.pydit.add_dependency(User)
        self.pydit.add_dependency(test, token="test_fn")

        fn = self.pydit.get_value(type_=test, token="test_fn")
        fn2 = self.pydit.get_value(type_=test, token="test_fn")

        self.assertEqual(fn(), fn2())
        self.assertEqual(fn().id, fn2().id)

    def test_should_not_share_injected_property_across_instances_when_singleton_is_false(
        self,
    ):
        init_calls = 0

        class Service:
            def __init__(self):
                nonlocal init_calls
                init_calls += 1
                self.id = uuid4()

        class Consumer:
            @self.pydit.inject()
            def service(self) -> Service:
                return cast(Any, None)

        self.pydit.add_dependency(Service)

        consumer_a = Consumer()
        consumer_b = Consumer()

        service_a = consumer_a.service
        service_b = consumer_b.service

        self.assertIsNot(service_a, service_b)
        self.assertNotEqual(service_a.id, service_b.id)
        self.assertEqual(init_calls, 2)
        self.assertIs(consumer_a.service, service_a)
        self.assertEqual(init_calls, 2)

    def test_should_share_injected_property_across_instances_when_singleton_is_true(
        self,
    ):
        init_calls = 0

        class Service:
            def __init__(self):
                nonlocal init_calls
                init_calls += 1
                self.id = uuid4()

        class Consumer:
            @self.pydit.inject(singleton=True)
            def service(self) -> Service:
                return cast(Any, None)

        self.pydit.add_dependency(Service)

        consumer_a = Consumer()
        consumer_b = Consumer()

        self.assertIs(consumer_a.service, consumer_b.service)
        self.assertEqual(init_calls, 1)

    def test_should_prevent_overwriting_dependency_property_even_after_caching(self):
        class Service:
            def __init__(self):
                self.id = uuid4()

        class Consumer:
            @self.pydit.inject()
            def service(self) -> Service:
                return cast(Any, None)

        self.pydit.add_dependency(Service)

        consumer = Consumer()
        _ = consumer.service

        with self.assertRaises(CantSetDependencyPropertyException):
            consumer.service = Service()  # type: ignore[misc]

    def test_should_return_descriptor_when_accessed_on_class(self):
        init_calls = 0

        class Service:
            def __init__(self):
                nonlocal init_calls
                init_calls += 1

        class Consumer:
            @self.pydit.inject()
            def service(self) -> Service:
                return cast(Any, None)

        self.pydit.add_dependency(Service)

        self.assertIsInstance(Consumer.service, pydit.PyDit.DependencyProperty)
        self.assertEqual(init_calls, 0)

    def test_should_forward_keyword_arguments_in_async_injected_function(self):
        self.pydit.add_dependency(
            {"host": "localhost", "port": 5432},
            token="db_config",
        )

        async def fetch_user(
            user_id: str,
            db_config: dict[str, Any] = FunctionInject(token="db_config"),
            **metadata: Any,
        ) -> dict[str, Any]:
            return {
                "user_id": user_id,
                "endpoint": f"{db_config['host']}:{db_config['port']}",
                "metadata": metadata,
            }

        self.pydit.add_dependency(fetch_user, token="fetch_user")
        fn = self.pydit.get_value(type_=fetch_user, token="fetch_user")

        result = asyncio.run(fn("user-1", request_id="req-42", active=True))

        self.assertEqual(
            result,
            {
                "user_id": "user-1",
                "endpoint": "localhost:5432",
                "metadata": {"request_id": "req-42", "active": True},
            },
        )

    def test_should_forward_keyword_only_arguments_in_async_injected_function(self):
        self.pydit.add_dependency(
            {"host": "localhost", "port": 5432},
            token="db_config",
        )

        async def list_users(
            db_config: dict[str, Any] = FunctionInject(token="db_config"),
            *,
            limit: int,
        ) -> str:
            return f"{db_config['host']}:{db_config['port']}?limit={limit}"

        self.pydit.add_dependency(list_users, token="list_users")
        fn = self.pydit.get_value(type_=list_users, token="list_users")

        result = asyncio.run(fn(limit=25))

        self.assertEqual(result, "localhost:5432?limit=25")

    def test_should_support_kwargs_for_regular_params_in_injected_functions(self):
        class Repo:
            def save(self, payload: dict[str, Any]) -> str:
                return f"saved:{payload['name']}"

        def create_user(
            user_data: dict[str, Any],
            repo: Repo = FunctionInject(),
        ) -> str:
            return repo.save(user_data)

        async def create_user_async(
            user_data: dict[str, Any],
            repo: Repo = FunctionInject(),
        ) -> str:
            return repo.save(user_data)

        self.pydit.add_dependency(Repo)
        self.pydit.add_dependency(create_user, token="create_user")
        self.pydit.add_dependency(create_user_async, token="create_user_async")

        sync_fn = self.pydit.get_value(token="create_user")
        async_fn = self.pydit.get_value(token="create_user_async")

        self.assertEqual(sync_fn(user_data={"name": "Alice"}), "saved:Alice")
        self.assertEqual(
            asyncio.run(async_fn(user_data={"name": "Bob"})), "saved:Bob"
        )

    def test_should_support_keyword_only_injected_parameters(self):
        class Repo:
            def query(self, data: str, limit: int, offset: int) -> str:
                return f"{data}:{limit}:{offset}"

        def search(
            term: str,
            *,
            repo: Repo = FunctionInject(),
            limit: int,
            offset: int = 0,
        ) -> str:
            return repo.query(term, limit, offset)

        async def search_async(
            term: str,
            *,
            repo: Repo = FunctionInject(),
            limit: int,
            offset: int = 0,
        ) -> str:
            return repo.query(term, limit, offset)

        self.pydit.add_dependency(Repo)
        self.pydit.add_dependency(search, token="search")
        self.pydit.add_dependency(search_async, token="search_async")

        sync_fn = self.pydit.get_value(token="search")
        async_fn = self.pydit.get_value(token="search_async")

        self.assertEqual(sync_fn("users", limit=10), "users:10:0")
        self.assertEqual(sync_fn(term="orders", limit=5, offset=20), "orders:5:20")
        self.assertEqual(
            asyncio.run(async_fn("users", limit=15)), "users:15:0"
        )
        self.assertEqual(
            asyncio.run(async_fn(term="orders", limit=8, offset=4)),
            "orders:8:4",
        )

    def test_should_allow_overriding_injected_dependencies_at_call_time(self):
        class PrimaryRepo:
            def label(self) -> str:
                return "primary"

        class CustomRepo(PrimaryRepo):
            @override
            def label(self) -> str:
                return "custom"

        class Logger:
            def tag(self) -> str:
                return "log"

        def process(
            item: str,
            repo: PrimaryRepo = FunctionInject(),
            logger: Logger = FunctionInject(),
        ) -> str:
            return f"{item}:{repo.label()}:{logger.tag()}"

        async def process_async(
            item: str,
            repo: PrimaryRepo = FunctionInject(),
            logger: Logger = FunctionInject(),
        ) -> str:
            return f"{item}:{repo.label()}:{logger.tag()}"

        self.pydit.add_dependency(PrimaryRepo)
        self.pydit.add_dependency(Logger)
        self.pydit.add_dependency(process, token="process")
        self.pydit.add_dependency(process_async, token="process_async")

        sync_fn = self.pydit.get_value(token="process")
        async_fn = self.pydit.get_value(token="process_async")
        custom_repo = CustomRepo()

        self.assertEqual(sync_fn("a", repo=custom_repo), "a:custom:log")
        self.assertEqual(sync_fn("a", custom_repo), "a:custom:log")
        self.assertEqual(sync_fn("a"), "a:primary:log")
        self.assertEqual(
            asyncio.run(async_fn("b", repo=custom_repo)), "b:custom:log"
        )
        self.assertEqual(
            asyncio.run(async_fn("b", custom_repo)), "b:custom:log"
        )

    def test_should_preserve_regular_optional_and_callable_defaults(self):
        class Repo:
            def prefix(self) -> str:
                return "repo"

        def format_item(
            item: str,
            timeout: int = 30,
            repo: Repo = FunctionInject(),
            retries: int = 3,
            transform: Callable[[str], str] = str.upper,
        ) -> str:
            return f"{repo.prefix()}:{transform(item)}:{timeout}:{retries}"

        async def format_item_async(
            item: str,
            timeout: int = 30,
            repo: Repo = FunctionInject(),
            retries: int = 3,
            transform: Callable[[str], str] = str.upper,
        ) -> str:
            return f"{repo.prefix()}:{transform(item)}:{timeout}:{retries}"

        self.pydit.add_dependency(Repo)
        self.pydit.add_dependency(format_item, token="format_item")
        self.pydit.add_dependency(format_item_async, token="format_item_async")

        sync_fn = self.pydit.get_value(token="format_item")
        async_fn = self.pydit.get_value(token="format_item_async")

        self.assertEqual(sync_fn("ok"), "repo:OK:30:3")
        self.assertEqual(sync_fn("ok", retries=5), "repo:OK:30:5")
        self.assertEqual(sync_fn("ok", 60), "repo:OK:60:3")
        self.assertEqual(
            sync_fn(item="ok", timeout=10, retries=1, transform=str.lower),
            "repo:ok:10:1",
        )
        self.assertEqual(
            asyncio.run(async_fn("ok", retries=2)), "repo:OK:30:2"
        )

    def test_should_support_positional_only_varargs_and_varkwargs_in_functions(self):
        class Repo:
            def name(self) -> str:
                return "main"

        class CustomRepo(Repo):
            @override
            def name(self) -> str:
                return "override"

        def with_posonly_req(
            a: int, /, b: str, repo: Repo = FunctionInject()
        ) -> str:
            return f"{a}:{b}:{repo.name()}"

        def with_posonly_defaults(
            a: int = 10, repo: Repo = FunctionInject(), /
        ) -> str:
            return f"{a}:{repo.name()}"

        def with_varargs(
            a: int, *extras: int, repo: Repo = FunctionInject()
        ) -> tuple[int, tuple[int, ...], str]:
            return (a, extras, repo.name())

        def with_varkwargs(
            a: int, repo: Repo = FunctionInject(), **meta: Any
        ) -> tuple[int, str, dict[str, Any]]:
            return (a, repo.name(), meta)

        self.pydit.add_dependency(Repo)
        self.pydit.add_dependency(with_posonly_req, token="posonly_req")
        self.pydit.add_dependency(with_posonly_defaults, token="posonly_def")
        self.pydit.add_dependency(with_varargs, token="varargs")
        self.pydit.add_dependency(with_varkwargs, token="varkwargs")

        fn_pos_req = self.pydit.get_value(token="posonly_req")
        fn_pos_def = self.pydit.get_value(token="posonly_def")
        fn_varargs = self.pydit.get_value(token="varargs")
        fn_varkwargs = self.pydit.get_value(token="varkwargs")

        self.assertEqual(fn_pos_req(1, b="x"), "1:x:main")
        self.assertEqual(fn_pos_def(), "10:main")
        self.assertEqual(fn_pos_def(99), "99:main")
        self.assertEqual(fn_pos_def(99, CustomRepo()), "99:override")
        self.assertEqual(fn_varargs(1, 2, 3), (1, (2, 3), "main"))
        self.assertEqual(
            fn_varargs(1, 2, repo=CustomRepo()), (1, (2,), "override")
        )
        self.assertEqual(
            fn_varkwargs(a=7, trace="id-1"),
            (7, "main", {"trace": "id-1"}),
        )
        self.assertEqual(
            fn_varkwargs(7, repo=CustomRepo(), trace="id-2"),
            (7, "override", {"trace": "id-2"}),
        )

    def test_should_unwrap_circular_proxies_for_sync_and_async_functions(self):
        class Holder:
            def __init__(
                self,
                sync_fn: Callable[..., Any] = FunctionInject(token="circ_sync"),
                async_fn: Callable[..., Any] = FunctionInject(token="circ_async"),
            ) -> None:
                self.sync_fn = sync_fn
                self.async_fn = async_fn
                self.value = "holder-ok"

        def circ_sync(
            prefix: str, *, holder: Holder = FunctionInject()
        ) -> tuple[str, bool]:
            return (f"{prefix}:{holder.value}", isinstance(holder, DependencyProxy))

        async def circ_async(
            prefix: str, *, holder: Holder = FunctionInject()
        ) -> tuple[str, bool]:
            return (f"{prefix}:{holder.value}", isinstance(holder, DependencyProxy))

        self.pydit.add_dependency(Holder)
        self.pydit.add_dependency(circ_sync, token="circ_sync")
        self.pydit.add_dependency(circ_async, token="circ_async")

        resolved_holder = self.pydit.get_value(Holder)
        self.assertEqual(
            resolved_holder.sync_fn(prefix="sync"), ("sync:holder-ok", False)
        )
        self.assertEqual(
            asyncio.run(resolved_holder.async_fn(prefix="async")),
            ("async:holder-ok", False),
        )

    def test_should_raise_type_error_on_invalid_injected_function_calls(self):
        class Repo:
            pass

        def target(
            a: int,
            /,
            b: str,
            repo: Repo = FunctionInject(),
            *,
            limit: int,
        ) -> str:
            return f"{a}:{b}:{limit}"

        def posonly_injected(
            a: int, repo: Repo = FunctionInject(), /
        ) -> int:
            return a

        self.pydit.add_dependency(Repo)
        self.pydit.add_dependency(target, token="target")
        self.pydit.add_dependency(posonly_injected, token="posonly_injected")

        fn = self.pydit.get_value(token="target")
        fn_pos = self.pydit.get_value(token="posonly_injected")

        with self.assertRaises(TypeError):
            fn(1, "ok")  # missing required kw-only 'limit'
        with self.assertRaises(TypeError):
            fn(1, "ok", limit=10, unknown=True)
        with self.assertRaises(TypeError):
            fn(1, "ok", b="dup", limit=10)
        with self.assertRaises(TypeError):
            fn_pos()  # missing required positional-only 'a'
        with self.assertRaises(TypeError):
            fn_pos(1, repo=Repo())  # posonly injected passed as kwarg
        with self.assertRaises(TypeError):
            fn(1, "ok", Repo(), repo=Repo(), limit=10)

    def test_should_override_kwonly_none_circular_and_posonly_varkwargs(self):
        class Repo:
            def label(self) -> str:
                return "default"

        class CustomRepo(Repo):
            @override
            def label(self) -> str:
                return "custom"

        def kwonly_fn(
            term: str, *, repo: Repo = FunctionInject()
        ) -> str:
            return f"{term}:{repo.label() if repo is not None else 'none'}"

        async def kwonly_async(
            term: str, *, repo: Repo = FunctionInject()
        ) -> str:
            return f"{term}:{repo.label() if repo is not None else 'none'}"

        def posonly_with_varkwargs(
            a: int, repo: Repo = FunctionInject(), /, **meta: Any
        ) -> tuple[int, str, dict[str, Any]]:
            return (a, repo.label(), meta)

        self.pydit.add_dependency(Repo)
        self.pydit.add_dependency(kwonly_fn, token="kwonly_fn")
        self.pydit.add_dependency(kwonly_async, token="kwonly_async")
        self.pydit.add_dependency(posonly_with_varkwargs, token="pos_varkw")

        sync_kw = self.pydit.get_value(token="kwonly_fn")
        async_kw = self.pydit.get_value(token="kwonly_async")
        pos_varkw = self.pydit.get_value(token="pos_varkw")

        self.assertEqual(
            sync_kw("q", repo=CustomRepo()), "q:custom"
        )
        self.assertEqual(sync_kw("q", repo=cast(Any, None)), "q:none")
        self.assertEqual(
            asyncio.run(async_kw("q", repo=CustomRepo())), "q:custom"
        )
        self.assertEqual(
            asyncio.run(async_kw("q", repo=cast(Any, None))), "q:none"
        )
        self.assertEqual(
            pos_varkw(1, repo="meta-val"),
            (1, "default", {"repo": "meta-val"}),
        )

    def test_should_override_circular_dependency_in_injected_function(self):
        class Holder:
            def __init__(
                self,
                fn: Callable[..., Any] = FunctionInject(token="circ_override"),
            ) -> None:
                self.fn = fn
                self.value = "real-holder"

        class OverrideHolder:
            def __init__(self) -> None:
                self.value = "override-holder"

        def circ_fn(*, holder: Any = FunctionInject(type_=Holder)) -> str:
            return str(holder.value)

        self.pydit.add_dependency(Holder)
        self.pydit.add_dependency(circ_fn, token="circ_override")

        resolved_holder = self.pydit.get_value(Holder)
        self.assertEqual(resolved_holder.fn(), "real-holder")
        self.assertEqual(
            resolved_holder.fn(holder=OverrideHolder()), "override-holder"
        )

    def test_should_preserve_coroutine_protocol_for_async_callables(self):
        class Repo:
            def name(self) -> str:
                return "async-repo"

        class CustomRepo(Repo):
            @override
            def name(self) -> str:
                return "custom-async"

        class AsyncHandler:
            async def __call__(
                self, x: int, *, repo: Repo = FunctionInject()
            ) -> str:
                return f"{x}:{repo.name()}"

        async def async_base(
            prefix: str, x: int, *, repo: Repo = FunctionInject()
        ) -> str:
            return f"{prefix}:{x}:{repo.name()}"

        self.pydit.add_dependency(Repo)
        self.pydit.add_dependency(AsyncHandler(), token="async_handler")
        self.pydit.add_dependency(
            functools.partial(async_base, "p"), token="async_partial"
        )

        handler_fn = self.pydit.get_value(token="async_handler")
        partial_fn = self.pydit.get_value(token="async_partial")

        self.assertTrue(inspect.iscoroutinefunction(handler_fn))
        self.assertTrue(inspect.iscoroutinefunction(partial_fn))
        self.assertEqual(
            asyncio.run(handler_fn(x=42)), "42:async-repo"
        )
        self.assertEqual(
            asyncio.run(handler_fn(42, repo=CustomRepo())), "42:custom-async"
        )
        self.assertEqual(
            asyncio.run(partial_fn(x=7)), "p:7:async-repo"
        )
        self.assertEqual(
            asyncio.run(partial_fn(7, repo=CustomRepo())), "p:7:custom-async"
        )

        coro = handler_fn()
        self.assertTrue(inspect.iscoroutine(coro))
        with self.assertRaises(TypeError):
            asyncio.run(coro)

    def test_should_include_pep561_py_typed_marker(self):
        py_typed = Path(pydit.__file__).parent / "py.typed"
        self.assertTrue(py_typed.is_file())

    def _create_users(self, user_service: Any) -> list[dict[str, Any]]:
        users = [
            {
                "id": "uuid1",
                "name": "MrM4rc",
            },
            {
                "id": "uuid2",
                "name": "Foo",
            },
            {
                "id": "uuid3",
                "name": "Bar",
            },
        ]

        for user in users:
            user_service.create(user)

        return users

    def _total_users_is_equal_to(self, user_service: Any, expected_total: int) -> None:
        users = user_service.list_()

        self.assertEqual(len(users), expected_total)

    def _users_equal_to(
        self, user_service: Any, expected_users: list[dict[str, Any]]
    ) -> None:
        users = user_service.list_()

        self.assertEqual(users, expected_users)

    def _user_equal_to(
        self, user_service: Any, user_id: Any, expected_user: dict[str, Any]
    ) -> None:
        user = user_service.get_by_id(user_id)

        self.assertEqual(user, expected_user)
