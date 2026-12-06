from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
import importlib
from pathlib import Path
import sys
import tempfile
import time
from typing import Protocol, cast
import unittest

from pydit import FunctionInject, PyDit


class _BenchmarkPackageWorkspace:
    def __init__(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self._temp_dir.name)
        self._root_packages: set[str] = set()
        sys.path.insert(0, str(self.root))

    def write_module(self, dotted_name: str, source: str, is_package: bool = False) -> None:
        parts = dotted_name.split(".")
        self._root_packages.add(parts[0])
        if is_package:
            target = self.root.joinpath(*parts, "__init__.py")
        else:
            target = self.root.joinpath(*parts[:-1], f"{parts[-1]}.py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")

    def cleanup(self) -> None:
        root_str = str(self.root)
        if root_str in sys.path:
            sys.path.remove(root_str)

        for module_name in list(sys.modules):
            for pkg in self._root_packages:
                if module_name == pkg or module_name.startswith(f"{pkg}."):
                    sys.modules.pop(module_name, None)
                    break

        self._temp_dir.cleanup()


def _build_chain_types(depth: int) -> list[type]:
    """Generate a chain of `depth` classes connected through FunctionInject."""

    class BaseRepo(ABC):
        @abstractmethod
        def ping(self) -> int:
            pass

    class LeafRepo(BaseRepo):
        def ping(self) -> int:
            return 1

    types_list: list[type] = [LeafRepo]
    prev_type: type = BaseRepo

    for idx in range(1, depth):
        dep_type = prev_type

        def make_init(expected_type: type):
            def __init__(self, dep: object = FunctionInject()) -> None:
                self.dep = dep

            __init__.__annotations__["dep"] = expected_type
            return __init__

        cls = type(
            f"LayerService_{idx}",
            (),
            {"__init__": make_init(dep_type)},
        )
        types_list.append(cls)
        prev_type = cls

    return types_list


def _populate_background_dependencies(container: PyDit, count: int) -> None:
    """Populate container with background classes and factories to simulate a large registry."""
    for idx in range(count):
        if idx % 4 == 0:
            def _make_factory(value: int):
                def _factory() -> dict[str, int]:
                    return {"bg": value}

                return _factory

            container.add_factory(_make_factory(idx), token=f"bg_factory_{idx}")
        else:
            bg_cls = type(f"BackgroundDep_{idx}", (), {"value": idx})
            container.add_dependency(bg_cls)


class PerformanceBenchmarkTest(unittest.TestCase):
    def test_bulk_registration_performance(self) -> None:
        container = PyDit()
        container.disable_logging()

        count = 500
        classes = [type(f"BulkDep_{i}", (), {}) for i in range(count)]

        start = time.perf_counter()
        for idx, cls in enumerate(classes):
            container.add_dependency(cls, token=f"bulk_{idx}")
        elapsed = time.perf_counter() - start

        print(f"\n[perf] bulk register {count} dependencies: {elapsed:.4f}s")
        self.assertLess(elapsed, 2.0)

    def test_realistic_application_dag_and_protocol_resolution(self) -> None:
        container = PyDit()
        container.disable_logging()

        bg_count = 350
        _populate_background_dependencies(container, bg_count)

        class AppConfig:
            def __init__(self, dsn: str, redis_url: str) -> None:
                self.dsn = dsn
                self.redis_url = redis_url

        class DbClient:
            def __init__(self, dsn: str) -> None:
                self.dsn = dsn

            def query_user(self, user_id: int) -> str:
                return f"user-{user_id}@{self.dsn}"

        class CacheClient:
            def __init__(self, url: str) -> None:
                self.url = url

            def get(self, key: str) -> str:
                return f"cached:{key}@{self.url}"

        class UserRepoProtocol(Protocol):
            def find_user(self, user_id: int) -> str:
                pass

        class AuditRepoBase(ABC):
            @abstractmethod
            def record(self, event: str) -> str:
                pass

        def make_config() -> AppConfig:
            return AppConfig(dsn="postgres://prod-db", redis_url="redis://cache")

        def make_db_client(cfg: AppConfig = FunctionInject(singleton=True)) -> DbClient:
            return DbClient(dsn=cfg.dsn)

        def make_cache_client(cfg: AppConfig = FunctionInject(singleton=True)) -> CacheClient:
            return CacheClient(url=cfg.redis_url)

        class PostgresUserRepository:
            def __init__(self, db: DbClient = FunctionInject(singleton=True)) -> None:
                self.db = db

            def find_user(self, user_id: int) -> str:
                return self.db.query_user(user_id)

        class AuditRepository(AuditRepoBase):
            def __init__(self, db: DbClient = FunctionInject(singleton=True)) -> None:
                self.db = db

            def record(self, event: str) -> str:
                return f"audit:{event}@{self.db.dsn}"

        class BillingService:
            def __init__(
                self,
                user_repo: UserRepoProtocol = FunctionInject(),
                cache: CacheClient = FunctionInject(singleton=True),
            ) -> None:
                self.user_repo = user_repo
                self.cache = cache

        class OrderService:
            def __init__(
                self,
                user_repo: UserRepoProtocol = FunctionInject(),
                audit_repo: AuditRepoBase = FunctionInject(),
                billing: BillingService = FunctionInject(),
            ) -> None:
                self.user_repo = user_repo
                self.audit_repo = audit_repo
                self.billing = billing

            @container.inject(singleton=True)
            def config(self) -> AppConfig:
                return cast(AppConfig, None)

        class AppController:
            def __init__(
                self,
                orders: OrderService = FunctionInject(),
                billing: BillingService = FunctionInject(),
            ) -> None:
                self.orders = orders
                self.billing = billing

            @container.inject(singleton=True)
            def cache(self) -> CacheClient:
                return cast(CacheClient, None)

        container.add_factory(make_config)
        container.add_factory(make_db_client)
        container.add_factory(make_cache_client)
        container.add_dependency(PostgresUserRepository)
        container.add_dependency(AuditRepository)
        container.add_dependency(BillingService)
        container.add_dependency(OrderService)
        container.add_dependency(AppController)

        # 1. Realistic DAG build across factories, ABC, Protocol, and FunctionInject.
        dag_start = time.perf_counter()
        controller = container.get_value(AppController)
        dag_elapsed = time.perf_counter() - dag_start

        # 2. Protocol lookup in a 350+ dependency container.
        proto_start = time.perf_counter()
        resolved_repo = container.get_value(UserRepoProtocol)
        proto_elapsed = time.perf_counter() - proto_start

        # 3. @inject property lazy resolution (cold vs cached on instance).
        prop_cold_start = time.perf_counter()
        _ = controller.orders.config
        _ = controller.cache
        prop_cold_elapsed = time.perf_counter() - prop_cold_start

        prop_warm_start = time.perf_counter()
        for _ in range(1000):
            _ = controller.orders.config
        prop_warm_elapsed = time.perf_counter() - prop_warm_start

        # 4. Deep chain (150 levels) + cached singleton fast-path benchmark.
        depth = 150
        chain_classes = _build_chain_types(depth)
        for cls in chain_classes:
            container.add_dependency(cls)
        root_cls = chain_classes[-1]

        cold_chain_start = time.perf_counter()
        cold_chain_instance = container.get_value(root_cls)
        cold_chain_elapsed = time.perf_counter() - cold_chain_start

        singleton_cold_start = time.perf_counter()
        singleton_instance = container.get_value(root_cls, singleton=True)
        singleton_cold_elapsed = time.perf_counter() - singleton_cold_start

        warm_iterations = 200
        warm_start = time.perf_counter()
        for _ in range(warm_iterations):
            cached = container.get_value(root_cls, singleton=True)
            self.assertIs(cached, singleton_instance)
        warm_elapsed = time.perf_counter() - warm_start

        print(
            f"\n[perf] realistic DAG ({bg_count}+ deps): {dag_elapsed:.4f}s | "
            f"protocol lookup: {proto_elapsed:.4f}s | "
            f"@inject cold: {prop_cold_elapsed:.4f}s | @inject cached x1000: {prop_warm_elapsed:.4f}s | "
            f"{depth}-deep cold: {cold_chain_elapsed:.4f}s | "
            f"singleton cold: {singleton_cold_elapsed:.4f}s | "
            f"singleton warm x{warm_iterations}: {warm_elapsed:.4f}s"
        )

        self.assertEqual(controller.orders.user_repo.find_user(7), "user-7@postgres://prod-db")
        self.assertEqual(controller.orders.audit_repo.record("checkout"), "audit:checkout@postgres://prod-db")
        self.assertIsInstance(resolved_repo, PostgresUserRepository)
        self.assertIsInstance(cold_chain_instance, root_cls)
        self.assertLess(dag_elapsed, 1.0)
        self.assertLess(proto_elapsed, 1.0)
        self.assertLess(prop_warm_elapsed, 0.2)
        self.assertLess(cold_chain_elapsed, 2.0)
        self.assertLess(warm_elapsed, 0.2)

    def test_concurrent_singleton_resolution_performance(self) -> None:
        container = PyDit()
        container.disable_logging()

        depth = 150
        chain_classes = _build_chain_types(depth)
        for cls in chain_classes:
            container.add_dependency(cls)
        root_cls = chain_classes[-1]

        workers = 8
        calls_per_worker = 200

        def worker() -> list[object]:
            return [container.get_value(root_cls, singleton=True) for _ in range(calls_per_worker)]

        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as executor:
            batches = list(executor.map(lambda _: worker(), range(workers)))
        elapsed = time.perf_counter() - start

        expected = batches[0][0]
        for batch in batches:
            for item in batch:
                self.assertIs(item, expected)

        total_calls = workers * calls_per_worker
        print(
            f"\n[perf] concurrent singleton ({workers} threads x {calls_per_worker} = "
            f"{total_calls} calls, {depth}-deep): {elapsed:.4f}s"
        )
        self.assertLess(elapsed, 0.5)

    def test_realistic_noisy_package_scan_performance(self) -> None:
        workspace = _BenchmarkPackageWorkspace()
        self.addCleanup(workspace.cleanup)

        layer_count = 15
        workspace.write_module("noisy_app", "", is_package=True)
        workspace.write_module("noisy_app.domain", "", is_package=True)
        workspace.write_module("noisy_app.infra", "", is_package=True)
        workspace.write_module("noisy_app.services", "", is_package=True)
        workspace.write_module("noisy_app.factories", "", is_package=True)
        workspace.write_module("noisy_app.tests", "", is_package=True)
        workspace.write_module("noisy_app.migrations", "", is_package=True)

        reexports: list[str] = []
        for idx in range(layer_count):
            workspace.write_module(
                f"noisy_app.domain.model_{idx}",
                f"""
from dataclasses import dataclass
from typing import Any

DEFAULT_TIMEOUT_{idx} = 30

@dataclass
class DomainRecord_{idx}:
    id: int
    payload: dict[str, Any]

def helper_format_{idx}(val: str) -> str:
    return val.strip()
""",
            )
            workspace.write_module(
                f"noisy_app.infra.repo_{idx}",
                f"""
from typing import Any
from pydit import injectable
from noisy_app.domain.model_{idx} import DomainRecord_{idx}, helper_format_{idx}

class PlainMapper_{idx}:
    def map(self, raw: dict[str, Any]) -> DomainRecord_{idx}:
        return DomainRecord_{idx}(id={idx}, payload=raw)

@injectable(token="repo_{idx}", tags=["prod"] if {idx % 2 == 0} else ["dev"])
class RepoImpl_{idx}:
    index = {idx}
    def format_name(self, name: str) -> str:
        return helper_format_{idx}(name)
""",
            )
            workspace.write_module(
                f"noisy_app.services.svc_{idx}",
                f"""
from pydit import FunctionInject, injectable
from noisy_app.domain.model_{idx} import DEFAULT_TIMEOUT_{idx}
from noisy_app.infra.repo_{idx} import PlainMapper_{idx}

def local_utility_{idx}() -> int:
    return DEFAULT_TIMEOUT_{idx}

@injectable(token="svc_{idx}")
class ServiceImpl_{idx}:
    timeout = DEFAULT_TIMEOUT_{idx}
    mapper_cls = PlainMapper_{idx}
""",
            )
            workspace.write_module(
                f"noisy_app.factories.fac_{idx}",
                f"""
from typing import Any
from pydit import injectable_factory
from noisy_app.domain.model_{idx} import DomainRecord_{idx}

def _private_builder_{idx}() -> int:
    return {idx}

@injectable_factory(token="fac_{idx}")
def make_record_{idx}() -> DomainRecord_{idx}:
    return DomainRecord_{idx}(id=_private_builder_{idx}(), payload={{"source": "factory"}})
""",
            )
            reexports.append(f"from noisy_app.services.svc_{idx} import ServiceImpl_{idx}")

        # Re-export services in package __init__.py to exercise deduplication at scale.
        workspace.write_module("noisy_app", "\n".join(reexports) + "\n", is_package=True)
        workspace.write_module(
            "noisy_app.tests.test_ignored",
            "raise RuntimeError('excluded test module should not run')\n",
        )
        workspace.write_module(
            "noisy_app.migrations.m001",
            "raise RuntimeError('excluded migration module should not run')\n",
        )
        importlib.invalidate_caches()

        total_modules = layer_count * 4
        cold_container = PyDit()
        cold_container.disable_logging()
        cold_start = time.perf_counter()
        cold_registered = cold_container.scan(
            "noisy_app", exclude=["*.tests*", "*.migrations*"]
        )
        cold_elapsed = time.perf_counter() - cold_start

        warm_container = PyDit()
        warm_container.disable_logging()
        warm_start = time.perf_counter()
        warm_registered = warm_container.scan(
            "noisy_app", exclude=["*.tests*", "*.migrations*"], tags=["prod"]
        )
        warm_elapsed = time.perf_counter() - warm_start

        expected_prod_repos = (layer_count + 1) // 2
        expected_warm_count = (layer_count * 2) + expected_prod_repos

        print(
            f"\n[perf] noisy scan ({total_modules} modules, 45 injectables + reexports): "
            f"cold={cold_elapsed:.4f}s | warm+tags={warm_elapsed:.4f}s"
        )

        self.assertEqual(len(cold_registered), layer_count * 3)
        self.assertEqual(len(warm_registered), expected_warm_count)
        self.assertEqual(cold_container.get_value(token="repo_0").index, 0)
        self.assertEqual(warm_container.get_value(token="fac_14").id, 14)
        self.assertLess(cold_elapsed, 3.0)
        self.assertLess(warm_elapsed, 1.0)
