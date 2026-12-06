from abc import ABC, abstractmethod
import importlib
from pathlib import Path
import sys
import tempfile
import time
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

    def test_large_dependency_graph_build_and_resolution_performance(self) -> None:
        container = PyDit()
        container.disable_logging()

        depth = 150
        chain_classes = _build_chain_types(depth)

        reg_start = time.perf_counter()
        for cls in chain_classes:
            container.add_dependency(cls)

        extra_count = 60
        for idx in range(extra_count):
            def _make_factory(value: int):
                def _factory() -> dict[str, int]:
                    return {"id": value}

                return _factory

            container.add_factory(_make_factory(idx), token=f"extra_factory_{idx}")
        reg_elapsed = time.perf_counter() - reg_start

        root_cls = chain_classes[-1]

        cold_start = time.perf_counter()
        root_instance = container.get_value(root_cls)
        cold_elapsed = time.perf_counter() - cold_start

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
            f"\n[perf] graph register ({depth} classes + {extra_count} factories): {reg_elapsed:.4f}s | "
            f"cold build ({depth}-deep): {cold_elapsed:.4f}s | "
            f"singleton cold: {singleton_cold_elapsed:.4f}s | "
            f"singleton warm x{warm_iterations}: {warm_elapsed:.4f}s"
        )

        self.assertIsInstance(root_instance, root_cls)
        self.assertLess(reg_elapsed, 2.0)
        self.assertLess(cold_elapsed, 2.0)
        self.assertLess(warm_elapsed, 5.0)

    def test_package_scan_performance_across_many_modules(self) -> None:
        workspace = _BenchmarkPackageWorkspace()
        self.addCleanup(workspace.cleanup)

        module_count = 50
        workspace.write_module("perf_app", "", is_package=True)
        workspace.write_module("perf_app.services", "", is_package=True)
        workspace.write_module("perf_app.factories", "", is_package=True)
        workspace.write_module("perf_app.tests", "", is_package=True)

        for idx in range(module_count):
            workspace.write_module(
                f"perf_app.services.mod_{idx}",
                f"""
from pydit import injectable

@injectable(token="svc_{idx}", tags=["prod"] if {idx % 2 == 0} else ["dev"])
class Service_{idx}:
    index = {idx}
""",
            )
            workspace.write_module(
                f"perf_app.factories.fac_{idx}",
                f"""
from pydit import injectable_factory

@injectable_factory(token="fac_{idx}")
def make_item_{idx}() -> dict[str, int]:
    return {{"index": {idx}}}
""",
            )

        workspace.write_module(
            "perf_app.tests.test_ignored",
            "raise RuntimeError('excluded test module should not run')\n",
        )
        importlib.invalidate_caches()

        cold_container = PyDit()
        cold_container.disable_logging()
        cold_start = time.perf_counter()
        cold_registered = cold_container.scan("perf_app", exclude=["*.tests*"])
        cold_elapsed = time.perf_counter() - cold_start

        warm_container = PyDit()
        warm_container.disable_logging()
        warm_start = time.perf_counter()
        warm_registered = warm_container.scan(
            "perf_app", exclude=["*.tests*"], tags=["prod"]
        )
        warm_elapsed = time.perf_counter() - warm_start

        print(
            f"\n[perf] scan {module_count * 2} modules (100 injectables): "
            f"cold={cold_elapsed:.4f}s | warm+tags={warm_elapsed:.4f}s"
        )

        self.assertEqual(len(cold_registered), module_count * 2)
        self.assertEqual(len(warm_registered), module_count + (module_count // 2))
        self.assertEqual(cold_container.get_value(token="svc_0").index, 0)
        self.assertEqual(warm_container.get_value(token="fac_49"), {"index": 49})
        self.assertLess(cold_elapsed, 3.0)
        self.assertLess(warm_elapsed, 1.0)
