import importlib
from pathlib import Path
import sys
import tempfile
import threading
from typing import Any
import unittest

from pydit import PyDit, default_container, injectable, injectable_factory
from pydit.core.metadata import (
    PYDIT_METADATA_ATTR,
    get_metadata,
    is_default_registration_suppressed,
    suppress_default_registration,
)
from pydit.exceptions.dependency_not_found import PyDitDependencyNotFoundException
from pydit.exceptions.scan_error import ScanImportException


class _TempPackageWorkspace:
    """Helper to generate temporary Python packages on disk and clean sys.modules."""

    def __init__(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self._temp_dir.name)
        self._root_packages: set[str] = set()
        sys.path.insert(0, str(self.root))

    def write_module(self, dotted_name: str, source: str, is_package: bool = False) -> Path:
        parts = dotted_name.split(".")
        self._root_packages.add(parts[0])
        if is_package:
            target = self.root.joinpath(*parts, "__init__.py")
        else:
            target = self.root.joinpath(*parts[:-1], f"{parts[-1]}.py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
        importlib.invalidate_caches()
        return target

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


class ScanTest(unittest.TestCase):
    def setUp(self) -> None:
        default_container.clear()
        self.workspace = _TempPackageWorkspace()

    def tearDown(self) -> None:
        self.workspace.cleanup()
        default_container.clear()

    def test_decorators_preserve_targets_and_attach_metadata(self) -> None:
        @injectable
        class PlainService:
            pass

        @injectable(token="custom_svc", tags=["prod", "api"])
        class TaggedService:
            pass

        @injectable_factory(token="cfg_factory", tags="dev")
        def make_config() -> dict[str, str]:
            return {"env": "dev"}

        self.assertTrue(hasattr(PlainService, PYDIT_METADATA_ATTR))
        plain_meta = get_metadata(PlainService)
        self.assertIsNotNone(plain_meta)
        assert plain_meta is not None
        self.assertIsNone(plain_meta.token)
        self.assertFalse(plain_meta.is_factory)
        self.assertEqual(plain_meta.tags, frozenset())

        tagged_meta = get_metadata(TaggedService)
        self.assertIsNotNone(tagged_meta)
        assert tagged_meta is not None
        self.assertEqual(tagged_meta.token, "custom_svc")
        self.assertFalse(tagged_meta.is_factory)
        self.assertEqual(tagged_meta.tags, frozenset({"prod", "api"}))

        factory_meta = get_metadata(make_config)
        self.assertIsNotNone(factory_meta)
        assert factory_meta is not None
        self.assertEqual(factory_meta.token, "cfg_factory")
        self.assertTrue(factory_meta.is_factory)
        self.assertEqual(factory_meta.tags, frozenset({"dev"}))

        # Imperative calls on literals and None must still work without raising.
        returned_dict = injectable({"env": "imperative"}, token="dict_cfg")
        returned_none = injectable(None, token="none_cfg")
        self.assertEqual(returned_dict, {"env": "imperative"})
        self.assertIsNone(returned_none)
        self.assertEqual(default_container.get_value(token="dict_cfg"), {"env": "imperative"})
        self.assertIsNone(default_container.get_value(token="none_cfg"))

    def test_scan_nested_packages_classes_and_factories(self) -> None:
        self.workspace.write_module("app_pkg", "", is_package=True)
        self.workspace.write_module("app_pkg.domain", "", is_package=True)
        self.workspace.write_module(
            "app_pkg.domain.ports",
            """
from abc import ABC, abstractmethod

class UserRepo(ABC):
    @abstractmethod
    def get_user(self) -> str:
        pass
""",
        )
        self.workspace.write_module("app_pkg.infra", "", is_package=True)
        self.workspace.write_module(
            "app_pkg.infra.repo",
            """
from pydit import FunctionInject, injectable, injectable_factory
from app_pkg.domain.ports import UserRepo

class DbClient:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

@injectable_factory
def make_db_client() -> DbClient:
    return DbClient(dsn="postgres://local")

@injectable
class SqlUserRepo(UserRepo):
    def __init__(self, client: DbClient = FunctionInject()) -> None:
        self.client = client

    def get_user(self) -> str:
        return f"user@{self.client.dsn}"
""",
        )
        self.workspace.write_module(
            "app_pkg.services",
            """
from pydit import FunctionInject, injectable
from app_pkg.domain.ports import UserRepo

@injectable(token="user_service")
class UserService:
    def __init__(self, repo: UserRepo = FunctionInject()) -> None:
        self.repo = repo
""",
        )

        container = PyDit()
        registered = container.scan("app_pkg")

        self.assertEqual(len(registered), 3)
        service = container.get_value(token="user_service")
        self.assertEqual(service.repo.get_user(), "user@postgres://local")

    def test_scan_supports_module_objects_and_multiple_targets(self) -> None:
        self.workspace.write_module(
            "mod_alpha",
            """
from pydit import injectable

@injectable(token="alpha")
class AlphaService:
    pass
""",
        )
        self.workspace.write_module(
            "mod_beta",
            """
from pydit import injectable

@injectable(token="beta")
class BetaService:
    pass
""",
        )

        mod_alpha = importlib.import_module("mod_alpha")
        container = PyDit()
        registered = container.scan(mod_alpha, "mod_beta")

        self.assertEqual(len(registered), 2)
        self.assertIsInstance(container.get_value(token="alpha"), mod_alpha.AlphaService)
        self.assertEqual(type(container.get_value(token="beta")).__name__, "BetaService")

    def test_scan_exclude_skips_import_of_excluded_modules_and_packages(self) -> None:
        self.workspace.write_module("excl_pkg", "", is_package=True)
        self.workspace.write_module(
            "excl_pkg.service",
            """
from pydit import injectable

@injectable(token="ok_service")
class OkService:
    pass
""",
        )
        self.workspace.write_module(
            "excl_pkg.tests",
            "raise RuntimeError('excluded package must not be imported')\n",
            is_package=True,
        )
        self.workspace.write_module(
            "excl_pkg.tests.test_service",
            "raise RuntimeError('excluded submodule must not be imported')\n",
        )
        self.workspace.write_module(
            "excl_pkg.migrations_001",
            "raise RuntimeError('excluded migration must not be imported')\n",
        )

        container = PyDit()
        registered = container.scan(
            "excl_pkg",
            exclude=["*.tests*", "*migrations*"],
        )

        self.assertEqual(len(registered), 1)
        self.assertEqual(registered[0].token, "ok_service")
        self.assertNotIn("excl_pkg.tests", sys.modules)
        self.assertNotIn("excl_pkg.migrations_001", sys.modules)

    def test_scan_tag_filtering_includes_untagged_and_matching_tagged(self) -> None:
        self.workspace.write_module("tag_pkg", "", is_package=True)
        self.workspace.write_module(
            "tag_pkg.common",
            """
from pydit import injectable

@injectable(token="shared")
class SharedService:
    pass
""",
        )
        self.workspace.write_module(
            "tag_pkg.prod_impl",
            """
from pydit import injectable, injectable_factory

@injectable(token="repo", tags=["prod", "cloud"])
class ProdRepo:
    name = "prod"

@injectable_factory(token="url", tags="prod")
def make_prod_url() -> str:
    return "https://prod.example.com"
""",
        )
        self.workspace.write_module(
            "tag_pkg.test_impl",
            """
from pydit import injectable, injectable_factory

@injectable(token="repo", tags=["test"])
class TestRepo:
    name = "test"

@injectable_factory(token="url", tags=["test"])
def make_test_url() -> str:
    return "http://localhost"
""",
        )

        prod_container = PyDit()
        prod_registered = prod_container.scan("tag_pkg", tags=["prod"])
        self.assertEqual(len(prod_registered), 3)
        self.assertEqual(prod_container.get_value(token="repo").name, "prod")
        self.assertEqual(prod_container.get_value(token="url"), "https://prod.example.com")
        self.assertEqual(type(prod_container.get_value(token="shared")).__name__, "SharedService")

        test_container = PyDit()
        test_registered = test_container.scan("tag_pkg", tags="test")
        self.assertEqual(len(test_registered), 3)
        self.assertEqual(test_container.get_value(token="repo").name, "test")
        self.assertEqual(test_container.get_value(token="url"), "http://localhost")
        self.assertEqual(type(test_container.get_value(token="shared")).__name__, "SharedService")

    def test_scan_deduplicates_reexports_and_ignores_cross_package_imports(self) -> None:
        self.workspace.write_module(
            "external_pkg",
            """
from pydit import injectable

@injectable(token="external_dep")
class ExternalDep:
    pass
""",
        )
        self.workspace.write_module("dedup_pkg", "", is_package=True)
        self.workspace.write_module(
            "dedup_pkg.services",
            """
from pydit import injectable
from external_pkg import ExternalDep

@injectable(token="primary")
class PrimaryService:
    def __init__(self) -> None:
        self.external_cls = ExternalDep

AliasPrimary = PrimaryService
""",
        )
        self.workspace.write_module(
            "dedup_pkg",
            """
from dedup_pkg.services import PrimaryService
""",
            is_package=True,
        )

        container = PyDit()
        registered = container.scan("dedup_pkg")

        self.assertEqual(len(registered), 1)
        self.assertEqual(registered[0].token, "primary")
        with self.assertRaises(PyDitDependencyNotFoundException):
            container.get_value(token="external_dep")

    def test_scan_does_not_leak_metadata_via_class_inheritance(self) -> None:
        self.workspace.write_module(
            "inherit_pkg",
            """
from pydit import injectable

@injectable(token="base_service")
class BaseService:
    pass

class UndecoratedSubclass(BaseService):
    pass
""",
        )

        container = PyDit()
        registered = container.scan("inherit_pkg")

        self.assertEqual(len(registered), 1)
        self.assertEqual(registered[0].token, "base_service")
        self.assertIsNone(get_metadata(importlib.import_module("inherit_pkg").UndecoratedSubclass))

    def test_scan_isolates_multiple_containers_and_default_container(self) -> None:
        self.workspace.write_module("iso_pkg", "", is_package=True)
        self.workspace.write_module(
            "iso_pkg.impls",
            """
from pydit import injectable

@injectable(token="worker", tags=["worker"])
class WorkerImpl:
    kind = "worker"

@injectable(token="api", tags=["api"])
class ApiImpl:
    kind = "api"
""",
        )

        # Scanning into default_container with tags must NOT leak filtered-out items.
        default_registered = default_container.scan("iso_pkg", tags=["api"])
        self.assertEqual(len(default_registered), 1)
        self.assertEqual(default_container.get_value(token="api").kind, "api")
        with self.assertRaises(PyDitDependencyNotFoundException):
            default_container.get_value(token="worker")

        # Separate isolated container scanning the same already-imported package.
        worker_container = PyDit()
        worker_registered = worker_container.scan("iso_pkg", tags=["worker"])
        self.assertEqual(len(worker_registered), 1)
        self.assertEqual(worker_container.get_value(token="worker").kind, "worker")
        with self.assertRaises(PyDitDependencyNotFoundException):
            worker_container.get_value(token="api")

    def test_scan_raises_actionable_errors_on_import_failure_or_invalid_target(self) -> None:
        self.workspace.write_module("broken_pkg", "", is_package=True)
        self.workspace.write_module(
            "broken_pkg.bad_module",
            "1 / 0\n",
        )

        container = PyDit()

        with self.assertRaises(ScanImportException) as ctx:
            container.scan("broken_pkg")
        self.assertEqual(ctx.exception.module_name, "broken_pkg.bad_module")
        self.assertIsInstance(ctx.exception.original_error, ZeroDivisionError)
        self.assertIsInstance(ctx.exception.__cause__, ZeroDivisionError)

        with self.assertRaises(ScanImportException) as missing_ctx:
            container.scan("non_existent_package_xyz_123")
        self.assertEqual(missing_ctx.exception.module_name, "non_existent_package_xyz_123")
        self.assertIsInstance(missing_ctx.exception.original_error, ModuleNotFoundError)

        with self.assertRaises(TypeError):
            container.scan(123)  # type: ignore[arg-type]

    def test_standalone_injectable_outside_scan_still_registers_default_container(self) -> None:
        @injectable(token="standalone_cls")
        class Standalone:
            pass

        @injectable_factory(token="standalone_fn")
        def make_value() -> dict[str, Any]:
            return {"ok": True}

        self.assertIsInstance(default_container.get_value(token="standalone_cls"), Standalone)
        self.assertEqual(default_container.get_value(token="standalone_fn"), {"ok": True})

    def test_isolated_container_scan_does_not_pollute_default_container(self) -> None:
        self.workspace.write_module("fresh_iso_pkg", "", is_package=True)
        self.workspace.write_module(
            "fresh_iso_pkg.deps",
            """
from pydit import injectable, injectable_factory

@injectable(token="iso_prod", tags=["prod"])
class ProdDep:
    pass

@injectable(token="iso_dev", tags=["dev"])
class DevDep:
    pass

@injectable_factory(token="iso_fac")
def make_item() -> dict[str, str]:
    return {"item": "ok"}
""",
        )

        isolated = PyDit()
        registered = isolated.scan("fresh_iso_pkg", tags=["prod"])

        self.assertEqual(len(registered), 2)
        self.assertEqual(type(isolated.get_value(token="iso_prod")).__name__, "ProdDep")
        self.assertEqual(isolated.get_value(token="iso_fac"), {"item": "ok"})
        with self.assertRaises(PyDitDependencyNotFoundException):
            isolated.get_value(token="iso_dev")

        # default_container must remain completely untouched by isolated container scans.
        for token in ("iso_prod", "iso_dev", "iso_fac"):
            with self.assertRaises(PyDitDependencyNotFoundException):
                default_container.get_value(token=token)

    def test_scan_handles_empty_tags_list_and_empty_tag_strings(self) -> None:
        self.workspace.write_module(
            "empty_tags_mod",
            """
from pydit import injectable

@injectable(token="untagged")
class UntaggedService:
    pass

@injectable(token="empty_str_tag", tags="")
class EmptyStrTagService:
    pass

@injectable(token="empty_list_tag", tags=["", ""])
class EmptyListTagService:
    pass

@injectable(token="prod_only", tags=["prod"])
class ProdOnlyService:
    pass
""",
        )

        container = PyDit()
        registered = container.scan("empty_tags_mod", tags=[])

        tokens = {dep.token for dep in registered}
        self.assertEqual(tokens, {"untagged", "empty_str_tag", "empty_list_tag"})
        with self.assertRaises(PyDitDependencyNotFoundException):
            container.get_value(token="prod_only")

    def test_scan_exclude_single_string_and_root_package_exclusion(self) -> None:
        self.workspace.write_module("root_excl_pkg", "", is_package=True)
        self.workspace.write_module(
            "root_excl_pkg.keep",
            """
from pydit import injectable

@injectable(token="kept")
class Kept:
    pass
""",
        )
        self.workspace.write_module(
            "root_excl_pkg.skip_me",
            "raise RuntimeError('should not be imported when excluded as str')\n",
        )

        container = PyDit()
        registered = container.scan("root_excl_pkg", exclude="root_excl_pkg.skip*")
        self.assertEqual([dep.token for dep in registered], ["kept"])

        root_excluded_container = PyDit()
        self.assertEqual(
            root_excluded_container.scan("root_excl_pkg", exclude="root_excl_pkg"),
            [],
        )

    def test_scan_deduplicates_duplicate_targets_and_supports_namespace_packages(self) -> None:
        # PEP 420 namespace package: directory without __init__.py
        ns_dir = self.workspace.root / "ns_pkg_demo"
        ns_dir.mkdir(parents=True, exist_ok=True)
        self.workspace._root_packages.add("ns_pkg_demo")
        self.workspace.write_module(
            "ns_pkg_demo.service",
            """
from pydit import injectable

@injectable(token="ns_svc")
class NsService:
    value = 42
""",
        )

        container = PyDit()
        registered = container.scan("ns_pkg_demo", "ns_pkg_demo")

        self.assertEqual(len(registered), 1)
        self.assertEqual(container.get_value(token="ns_svc").value, 42)

    def test_scan_discovers_functools_partial_and_callable_instance_factories(self) -> None:
        self.workspace.write_module(
            "callable_base_pkg",
            """
class ConfigurableFactory:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    def __call__(self) -> str:
        return f"{self.prefix}:ready"
""",
        )
        self.workspace.write_module(
            "partial_pkg",
            """
from functools import partial
from pydit import injectable_factory
from callable_base_pkg import ConfigurableFactory

def build_dsn(host: str, port: int) -> str:
    return f"{host}:{port}"

make_pg_dsn = injectable_factory(
    partial(build_dsn, "db.internal", 5432),
    token="pg_dsn",
)
make_worker_status = injectable_factory(
    ConfigurableFactory("worker"),
    token="worker_status",
)
""",
        )
        self.workspace.write_module(
            "consumer_pkg",
            """
from partial_pkg import make_pg_dsn, make_worker_status
""",
        )

        container = PyDit()
        registered = container.scan("partial_pkg")

        self.assertEqual({dep.token for dep in registered}, {"pg_dsn", "worker_status"})
        self.assertEqual(container.get_value(token="pg_dsn"), "db.internal:5432")
        self.assertEqual(container.get_value(token="worker_status"), "worker:ready")

        # Re-exporting those factories in another package must NOT register them there.
        consumer_container = PyDit()
        self.assertEqual(consumer_container.scan("consumer_pkg"), [])

    def test_rescan_invalidates_cached_singletons(self) -> None:
        self.workspace.write_module(
            "rescan_pkg",
            """
from uuid import uuid4
from pydit import injectable

@injectable(token="rescan_svc")
class RescanService:
    def __init__(self) -> None:
        self.id = uuid4()
""",
        )

        container = PyDit()
        container.scan("rescan_pkg")
        first = container.get_value(token="rescan_svc", singleton=True)
        self.assertIs(container.get_value(token="rescan_svc", singleton=True), first)

        container.scan("rescan_pkg")
        second = container.get_value(token="rescan_svc", singleton=True)
        self.assertIsNot(first, second)

    def test_suppression_recovers_after_scan_import_exception(self) -> None:
        self.workspace.write_module("failing_sup_pkg", "", is_package=True)
        self.workspace.write_module("failing_sup_pkg.broken", "1 / 0\n")

        container = PyDit()
        with self.assertRaises(ScanImportException):
            container.scan("failing_sup_pkg")

        self.assertFalse(is_default_registration_suppressed())

        @injectable(token="after_failure")
        class AfterFailureService:
            pass

        self.assertIsInstance(
            default_container.get_value(token="after_failure"),
            AfterFailureService,
        )

    def test_suppression_supports_nested_calls_and_thread_isolation(self) -> None:
        self.assertFalse(is_default_registration_suppressed())

        with suppress_default_registration():
            self.assertTrue(is_default_registration_suppressed())
            with suppress_default_registration():
                self.assertTrue(is_default_registration_suppressed())
            # Outer context must remain active after inner exits.
            self.assertTrue(is_default_registration_suppressed())

            thread_suppressed: list[bool] = []

            def worker() -> None:
                thread_suppressed.append(is_default_registration_suppressed())

                @injectable(token="other_thread_svc")
                class OtherThreadService:
                    pass

            thread = threading.Thread(target=worker)
            thread.start()
            thread.join()

            self.assertEqual(thread_suppressed, [False])
            self.assertEqual(
                type(default_container.get_value(token="other_thread_svc")).__name__,
                "OtherThreadService",
            )

        self.assertFalse(is_default_registration_suppressed())

    def test_scan_with_empty_string_tags_registers_only_untagged(self) -> None:
        self.workspace.write_module(
            "empty_str_scan_mod",
            """
from pydit import injectable

@injectable(token="common_svc")
class CommonService:
    pass

@injectable(token="prod_svc", tags=["prod"])
class ProdService:
    pass
""",
        )

        container = PyDit()
        registered = container.scan("empty_str_scan_mod", tags="")

        self.assertEqual([dep.token for dep in registered], ["common_svc"])
        with self.assertRaises(PyDitDependencyNotFoundException):
            container.get_value(token="prod_svc")
