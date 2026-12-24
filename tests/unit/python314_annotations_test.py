import asyncio
import importlib.util
from pathlib import Path
import sys
import tempfile
import textwrap
from types import ModuleType
from typing import Any, Protocol, Union
import unittest
from uuid import uuid4

from pydit import PyDit
from pydit.core import _UNRESOLVED_TYPE
from pydit.core.signature import are_method_signatures_compatible
from pydit.exceptions.missing_property_type import MissingPropertyTypeException


class Python314AnnotationsTest(unittest.TestCase):
    def _load_temp_module(self, source: str, *, prefix: str = "_pydit_ann_test_") -> ModuleType:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)

        module_name = f"{prefix}{uuid4().hex}"
        module_path = Path(temp_dir.name) / f"{module_name}.py"
        module_path.write_text(textwrap.dedent(source), encoding="utf-8")

        spec = importlib.util.spec_from_file_location(module_name, module_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        self.addCleanup(sys.modules.pop, module_name, None)
        spec.loader.exec_module(module)
        return module

    def _assert_type_checking_scenarios(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        source = f"""
            {future_header}
            from typing import TYPE_CHECKING, Protocol
            from pydit import FunctionInject, PyDit

            if TYPE_CHECKING:
                class Request:
                    value: str

                class Config:
                    label: str

            class IGreeter(Protocol):
                def greet(self, name: str) -> str: ...

            class Greeter:
                def greet(self, name: str) -> str:
                    return f"hello:{{name}}"

            class OverrideGreeter:
                def greet(self, name: str) -> str:
                    return f"override:{{name}}"

            class Worker:
                def __init__(
                    self,
                    greeter: IGreeter = FunctionInject(),
                    cfg: Config | None = None,
                ) -> None:
                    self.greeter = greeter
                    self.cfg = cfg

            def make_greeter(
                cfg: Config | None = None,
            ) -> IGreeter:
                return Greeter()

            def sync_handler(
                req: Request,
                greeter: IGreeter = FunctionInject(),
            ) -> str:
                return greeter.greet(str(req))

            async def async_handler(
                req: Request,
                greeter: IGreeter = FunctionInject(),
            ) -> str:
                return greeter.greet(str(req))

            container = PyDit()
            container.add_dependency(Greeter)
            container.add_dependency(Worker)
            container.add_dependency(sync_handler, token="sync_handler")
            container.add_dependency(async_handler, token="async_handler")

            factory_container = PyDit()
            factory_container.add_factory(make_greeter)
        """
        mod = self._load_temp_module(source)
        container: PyDit = mod.container
        factory_container: PyDit = mod.factory_container

        worker: Any = container.get_value(mod.Worker)
        self.assertEqual(worker.greeter.greet("alice"), "hello:alice")
        self.assertEqual(worker.cfg, None)

        factory_greeter: Any = factory_container.get_value(mod.IGreeter)
        self.assertEqual(factory_greeter.greet("factory"), "hello:factory")

        sync_fn: Any = container.get_value(token="sync_handler")
        self.assertEqual(sync_fn("pos"), "hello:pos")
        self.assertEqual(sync_fn(req="kw"), "hello:kw")
        self.assertEqual(sync_fn(req="kw", greeter=mod.OverrideGreeter()), "override:kw")

        async_fn: Any = container.get_value(token="async_handler")
        self.assertEqual(asyncio.run(async_fn("pos")), "hello:pos")
        self.assertEqual(asyncio.run(async_fn(req="kw")), "hello:kw")
        self.assertEqual(
            asyncio.run(async_fn(req="kw", greeter=mod.OverrideGreeter())),
            "override:kw",
        )

    def test_type_checking_annotations_with_future_annotations(self) -> None:
        self._assert_type_checking_scenarios(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_type_checking_annotations_with_native_pep649(self) -> None:
        self._assert_type_checking_scenarios(use_future_annotations=False)

    def test_quoted_annotations_with_future_annotations(self) -> None:
        mod = self._load_temp_module(
            """
            from __future__ import annotations
            from pydit import FunctionInject, PyDit

            class Repo:
                name = "quoted-repo"

            def make_repo() -> "Repo":
                return Repo()

            class Consumer:
                def __init__(self, repo: "Repo" = FunctionInject()) -> None:
                    self.repo = repo

            container = PyDit()

            class PropConsumer:
                @container.inject()
                def repo(self) -> "Repo":
                    raise NotImplementedError
            """
        )
        container = PyDit()
        container.add_factory(mod.make_repo)
        container.add_dependency(mod.Consumer)

        self.assertEqual(container.get_value(mod.Repo).name, "quoted-repo")
        self.assertEqual(container.get_value(mod.Consumer).repo.name, "quoted-repo")

        mod.container.add_factory(mod.make_repo)
        desc: Any = mod.PropConsumer.__dict__["repo"]
        self.assertIs(desc._inject_type, mod.Repo)
        self.assertEqual(mod.PropConsumer().repo.name, "quoted-repo")

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_pep649_nested_forward_ref_in_inject_and_constructor(self) -> None:
        mod = self._load_temp_module(
            """
            from typing import Annotated, Optional
            from pydit import FunctionInject, PyDit

            container = PyDit()

            class PropService:
                @container.inject()
                def repo(self) -> Annotated[LateRepo, "meta"]:
                    raise NotImplementedError

            class CtorService:
                def __init__(self, repo: Annotated[LateRepo, "meta"] = FunctionInject()) -> None:
                    self.repo = repo

            class OptionalService:
                def __init__(self, opt: Optional[LateRepo] = None) -> None:
                    self.opt = opt

            class LateRepo:
                label = "late-pep649"
            """
        )
        mod.container.add_dependency(mod.LateRepo)
        mod.container.add_dependency(mod.CtorService)
        mod.container.add_dependency(mod.OptionalService)

        self.assertEqual(mod.PropService().repo.label, "late-pep649")
        self.assertEqual(mod.container.get_value(mod.CtorService).repo.label, "late-pep649")
        self.assertEqual(mod.container.get_value(mod.OptionalService).opt, None)

    def test_inject_decorator_resolves_quoted_forward_ref_lazily_isolated(self) -> None:
        mod = self._load_temp_module(
            """
            from typing import Protocol
            from pydit import PyDit

            container = PyDit()

            class ForwardService:
                @container.inject()
                def repo(self) -> "LateRepoProtocol":
                    raise NotImplementedError

            class LateRepoProtocol(Protocol):
                def get_name(self) -> str: ...

            class LateRepoImpl:
                def get_name(self) -> str:
                    return "late-repo"
            """
        )
        descriptor: Any = mod.ForwardService.__dict__["repo"]
        self.assertIs(descriptor._inject_type, _UNRESOLVED_TYPE)

        mod.container.add_dependency(mod.LateRepoImpl)
        service = mod.ForwardService()
        resolved_repo: Any = service.repo
        self.assertIsInstance(resolved_repo, mod.LateRepoImpl)
        self.assertEqual(resolved_repo.get_name(), "late-repo")
        self.assertIs(descriptor._inject_type, mod.LateRepoProtocol)

    def _assert_inject_token_with_type_checking(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        mod = self._load_temp_module(
            f"""
            {future_header}
            from typing import TYPE_CHECKING
            import types
            from pydit import PyDit

            fake_mod = types.SimpleNamespace()

            if TYPE_CHECKING:
                class HiddenService:
                    def ping(self) -> str: ...

            container = PyDit()

            class Client:
                @container.inject(token="hidden")
                def svc(self) -> HiddenService:
                    raise NotImplementedError

                @container.inject(token="hidden_attr")
                def attr_svc(self) -> fake_mod.HiddenService:
                    raise NotImplementedError

                @container.inject(token="union_str")
                def union_svc(self) -> int | "HiddenService":
                    raise NotImplementedError
            """
        )
        mod.container.add_dependency({"ok": True}, token="hidden")
        mod.container.add_dependency({"attr": True}, token="hidden_attr")
        mod.container.add_dependency({"union": True}, token="union_str")

        for name in ("svc", "attr_svc", "union_svc"):
            self.assertIsNone(mod.Client.__dict__[name]._inject_type)

        client1 = mod.Client()
        client2 = mod.Client()
        self.assertEqual(client1.svc, {"ok": True})
        self.assertEqual(client2.svc, {"ok": True})
        self.assertEqual(client1.attr_svc, {"attr": True})
        self.assertEqual(client1.union_svc, {"union": True})
        self.assertIsNone(mod.Client.__dict__["svc"]._inject_type)

    def test_inject_token_type_checking_and_attr_error_with_future(self) -> None:
        self._assert_inject_token_with_type_checking(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_inject_token_type_checking_and_attr_error_with_pep649(self) -> None:
        self._assert_inject_token_with_type_checking(use_future_annotations=False)

    def _assert_inject_with_type_checking_self(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        mod = self._load_temp_module(
            f"""
            {future_header}
            from typing import TYPE_CHECKING, Protocol
            from pydit import PyDit

            if TYPE_CHECKING:
                class SelfProto(Protocol):
                    pass

            class IRepo(Protocol):
                def name(self) -> str: ...

            class Repo:
                def name(self) -> str:
                    return "repo-ok"

            container = PyDit()
            container.add_dependency(Repo)

            class Service:
                @container.inject()
                def repo(self: SelfProto) -> IRepo:
                    raise NotImplementedError
            """
        )
        self.assertEqual(mod.Service().repo.name(), "repo-ok")

    def test_inject_decorator_with_type_checking_self_with_future(self) -> None:
        self._assert_inject_with_type_checking_self(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_inject_decorator_with_type_checking_self_with_pep649(self) -> None:
        self._assert_inject_with_type_checking_self(use_future_annotations=False)

    def test_inject_decorator_empty_token_raises_name_error_on_access(self) -> None:
        container = PyDit()

        class EmptyTokenClient:
            @container.inject(token="")
            def dep(self) -> "DoesNotExistAtRuntime":  # type: ignore[name-defined]  # noqa: F821
                raise NotImplementedError

        with self.assertRaises(NameError):
            _ = EmptyTokenClient().dep

    def test_inject_decorator_raises_eagerly_without_return_annotation(self) -> None:
        container = PyDit()
        with self.assertRaises(MissingPropertyTypeException):

            class InvalidClient:
                @container.inject()
                def dep(self):  # type: ignore[no-untyped-def]
                    raise NotImplementedError

    def test_inject_decorator_raises_name_error_on_access_for_missing_type(self) -> None:
        container = PyDit()

        class BrokenClient:
            @container.inject()
            def dep(self) -> "DoesNotExistAtRuntime":  # type: ignore[name-defined]  # noqa: F821
                raise NotImplementedError

        with self.assertRaises(NameError):
            _ = BrokenClient().dep

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_inject_decorator_propagates_annotate_type_error_on_pep649(self) -> None:
        with self.assertRaises(TypeError):
            self._load_temp_module(
                """
                from pydit import PyDit

                container = PyDit()

                class BrokenClient:
                    @container.inject()
                    def dep(self) -> 1 + "a":
                        raise NotImplementedError
                """
            )

    def _assert_protocol_lookup_resilience(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        mod = self._load_temp_module(
            f"""
            {future_header}
            from typing import TYPE_CHECKING, Protocol
            import types
            from pydit import PyDit

            fake_mod = types.SimpleNamespace()

            if TYPE_CHECKING:
                class HiddenParam:
                    pass

                class HiddenResult:
                    pass

                class HiddenCfg:
                    pass

                class SelfProto(Protocol):
                    pass

            class IRunner(Protocol):
                def run(self: SelfProto, x: int) -> str: ...

            class GoodRunner:
                _cfg: HiddenCfg | None = None

                def run(
                    self: SelfProto,
                    x: int,
                    _extra: HiddenCfg | None = None,
                ) -> str:
                    return f"run:{{x}}"

            class BadMethodParamRunner:
                def run(self, x: HiddenParam) -> str:
                    return str(x)

            class BadMethodReturnRunner:
                def run(self, x: int) -> HiddenResult:
                    raise NotImplementedError

            class BadPublicAttrClass:
                broken: fake_mod.HiddenAttr

                def run(self, x: int) -> str:
                    return "bad"

            class BadNestedGenericAttrClass:
                _cfg: HiddenCfg
                broken: list[HiddenParam]

                def run(self, x: int) -> str:
                    return "bad-nested"

            class BadTypeErrorAttrClass:
                broken: 1 + "a"

                def run(self, x: int) -> str:
                    return "bad-type"

            class DictSubclassWithPrivateHidden(dict):
                _cfg: HiddenCfg
                pub: "int"

                def run(self, x: int) -> str:
                    return "dict-sub"

            container = PyDit()
            container.add_dependency(GoodRunner)
            container.add_dependency(BadMethodParamRunner)
            container.add_dependency(BadMethodReturnRunner)
            container.add_dependency(BadPublicAttrClass)
            container.add_dependency(BadNestedGenericAttrClass)
            container.add_dependency(DictSubclassWithPrivateHidden)
            if not {use_future_annotations}:
                container.add_dependency(BadTypeErrorAttrClass)
            """
        )
        runner = mod.container.get_value(mod.IRunner)
        self.assertIsInstance(runner, mod.GoodRunner)
        self.assertEqual(runner.run(7), "run:7")

    def test_protocol_lookup_ignores_bad_candidates_with_future(self) -> None:
        self._assert_protocol_lookup_resilience(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_protocol_lookup_ignores_bad_candidates_with_pep649(self) -> None:
        self._assert_protocol_lookup_resilience(use_future_annotations=False)

    def test_protocol_annotated_matches_consistently_across_fast_and_fallback_paths(self) -> None:
        mod = self._load_temp_module(
            """
            from __future__ import annotations
            from typing import TYPE_CHECKING, Annotated, Protocol
            from pydit import PyDit

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class Item:
                pass

            class IAnnotatedProto(Protocol):
                tagged: Annotated[Item, "meta"]

                def ping(self) -> str: ...

            class IPlainProto(Protocol):
                tagged: Item

                def ping(self) -> str: ...

            class AnnotatedImplWithHidden:
                _cfg: HiddenCfg | None
                tagged: Annotated[Item, "meta"]

                def ping(self) -> str:
                    return "ann-hidden"

            class PlainImplWithHidden:
                _cfg: HiddenCfg | None
                tagged: Item

                def ping(self) -> str:
                    return "plain-hidden"

            c_ann = PyDit()
            c_ann.add_dependency(AnnotatedImplWithHidden)

            c_plain = PyDit()
            c_plain.add_dependency(PlainImplWithHidden)
            """
        )
        self.assertEqual(mod.c_ann.get_value(mod.IAnnotatedProto).ping(), "ann-hidden")
        self.assertEqual(mod.c_ann.get_value(mod.IPlainProto).ping(), "ann-hidden")
        self.assertEqual(mod.c_plain.get_value(mod.IAnnotatedProto).ping(), "plain-hidden")

    def test_protocol_and_subclass_with_private_hidden_none_and_nested_generics(self) -> None:
        mod_a = self._load_temp_module(
            """
            class BaseDep:
                def __init__(self, x: int = 0) -> None:
                    self.x = x
            """,
            prefix="_pydit_proto_a_",
        )
        mod_b = self._load_temp_module(
            f"""
            from __future__ import annotations
            from typing import TYPE_CHECKING, Protocol
            from pydit import PyDit
            from {mod_a.__name__} import BaseDep

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class Item:
                pass

            class IService(Protocol):
                _proto_cfg: HiddenCfg | None
                nothing: None
                items: list[Item]

                def ping(self) -> str: ...

            class ServiceImpl(BaseDep):
                _impl_cfg: HiddenCfg | None
                nothing: None
                items: list["Item"]

                def ping(self) -> str:
                    return "pong"

            container = PyDit()
            container.add_dependency(ServiceImpl)
            """,
            prefix="_pydit_proto_b_",
        )
        resolved = mod_b.container.get_value(mod_b.IService)
        self.assertIsInstance(resolved, mod_b.ServiceImpl)
        self.assertEqual(resolved.ping(), "pong")

    def _assert_factories_with_type_checking(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        mod = self._load_temp_module(
            f"""
            {future_header}
            import functools
            from typing import TYPE_CHECKING, Protocol
            import types
            from pydit import FunctionInject, PyDit

            fake_mod = types.SimpleNamespace()

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class IDep(Protocol):
                def tag(self) -> str: ...

            class Dep:
                def tag(self) -> str:
                    return "dep"

            class ProductA:
                def __init__(self, label: str) -> None:
                    self.label = label

            class ProductB:
                def __init__(self, label: str) -> None:
                    self.label = label

            class ProductC:
                def __init__(self, label: str) -> None:
                    self.label = label

            class ProductD:
                def __init__(self, label: str) -> None:
                    self.label = label

            class ProductE:
                def __init__(self, label: str) -> None:
                    self.label = label

            def make_product_a(
                dep: IDep = FunctionInject(),
                cfg: HiddenCfg | None = None,
                mod_cfg: fake_mod.Hidden | None = None,
            ) -> ProductA:
                return ProductA(dep.tag())

            class CallableFactory:
                def __call__(
                    self,
                    dep: IDep = FunctionInject(),
                    cfg: HiddenCfg | None = None,
                ) -> ProductB:
                    return ProductB(f"call:{{dep.tag()}}")

            def _partial_target(
                prefix: str,
                dep: IDep = FunctionInject(),
                cfg: HiddenCfg | None = None,
            ) -> ProductC:
                return ProductC(f"{{prefix}}:{{dep.tag()}}")

            partial_factory = functools.partial(_partial_target, "part")

            class FactoryHolder:
                @classmethod
                def make_d(
                    cls,
                    dep: IDep = FunctionInject(),
                    cfg: HiddenCfg | None = None,
                ) -> ProductD:
                    return ProductD(f"cls:{{dep.tag()}}")

            def _wrapped_impl(
                dep: IDep = FunctionInject(),
                cfg: HiddenCfg | None = None,
            ) -> ProductE:
                return ProductE(f"wrap:{{dep.tag()}}")

            @functools.wraps(_wrapped_impl)
            def wrapped_factory(*args, **kwargs):
                return _wrapped_impl(*args, **kwargs)

            container = PyDit()
            container.add_dependency(Dep)
            container.add_factory(make_product_a)
            container.add_factory(CallableFactory())
            container.add_factory(partial_factory)
            container.add_factory(FactoryHolder.make_d)
            container.add_factory(wrapped_factory)
            """
        )
        c: PyDit = mod.container
        self.assertEqual(c.get_value(mod.ProductA).label, "dep")
        self.assertEqual(c.get_value(mod.ProductB).label, "call:dep")
        self.assertEqual(c.get_value(mod.ProductC).label, "part:dep")
        self.assertEqual(c.get_value(mod.ProductD).label, "cls:dep")
        self.assertEqual(c.get_value(mod.ProductE).label, "wrap:dep")

    def test_factories_with_type_checking_and_injected_params_future(self) -> None:
        self._assert_factories_with_type_checking(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_factories_with_type_checking_and_injected_params_pep649(self) -> None:
        self._assert_factories_with_type_checking(use_future_annotations=False)

    def test_cross_module_class_decorator_update_wrapper(self) -> None:
        mod_dec = self._load_temp_module(
            """
            import functools

            class ClassDecorator:
                def __init__(self, fn):
                    functools.update_wrapper(self, fn)

                def __call__(self, *args, **kwargs):
                    return self.__wrapped__(*args, **kwargs)
            """,
            prefix="_pydit_cdec_",
        )
        mod_fn = self._load_temp_module(
            f"""
            from __future__ import annotations
            from pydit import FunctionInject
            from {mod_dec.__name__} import ClassDecorator

            class LocalDep:
                value = "from-fn-module"

            class Product:
                def __init__(self, label: str) -> None:
                    self.label = label

            @ClassDecorator
            def make_product(dep: "LocalDep" = FunctionInject()) -> Product:
                return Product(dep.value)
            """,
            prefix="_pydit_cfn_",
        )
        container = PyDit()
        container.add_dependency(mod_fn.LocalDep)
        container.add_factory(mod_fn.make_product)
        self.assertEqual(container.get_value(mod_fn.Product).label, "from-fn-module")

    def _assert_function_inject_token_type_checking(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        mod = self._load_temp_module(
            f"""
            {future_header}
            from typing import TYPE_CHECKING
            from pydit import FunctionInject, PyDit

            if TYPE_CHECKING:
                class HiddenDep:
                    pass

            class Consumer:
                def __init__(self, dep: HiddenDep = FunctionInject(token="hidden_dep")) -> None:
                    self.dep = dep

            container = PyDit()
            container.add_dependency("secret-value", token="hidden_dep")
            container.add_dependency(Consumer)
            """
        )
        consumer = mod.container.get_value(mod.Consumer)
        self.assertEqual(consumer.dep, "secret-value")

    def test_function_inject_explicit_token_with_type_checking_future(self) -> None:
        self._assert_function_inject_token_type_checking(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_function_inject_explicit_token_with_type_checking_pep649(self) -> None:
        self._assert_function_inject_token_type_checking(use_future_annotations=False)

    def test_cross_module_new_init_metaclass_and_partialmethod(self) -> None:
        mod_a = self._load_temp_module(
            """
            from __future__ import annotations
            from pydit import FunctionInject

            class DepA:
                value = "from-a"

            def _init_impl(self, prefix: str, dep: DepA = FunctionInject()) -> None:
                self.prefix = prefix
                self.dep = dep

            class BaseWithNew:
                def __new__(cls, dep: DepA = FunctionInject()):
                    instance = super().__new__(cls)
                    instance.dep = dep
                    return instance

            class BaseWithInit:
                def __init__(self, x: int = 0) -> None:
                    self.x = x

            class MetaWithCall(type):
                def __call__(cls, dep: DepA = FunctionInject()):
                    instance = super().__call__()
                    instance.dep = dep
                    return instance
            """,
            prefix="_pydit_xmod_a_",
        )
        mod_b = self._load_temp_module(
            f"""
            from __future__ import annotations
            import functools
            from pydit import FunctionInject, PyDit
            from {mod_a.__name__} import (
                BaseWithInit,
                BaseWithNew,
                MetaWithCall,
                _init_impl,
            )

            class DepB:
                value = "from-b"

            class PartialInitService:
                __init__ = functools.partialmethod(_init_impl, "p")

            class SubNewService(BaseWithNew):
                pass

            class MetaService(metaclass=MetaWithCall):
                pass

            class ChildNewOverridingBaseInit(BaseWithInit):
                def __new__(cls, dep: DepB = FunctionInject()):
                    instance = super().__new__(cls)
                    instance.dep = dep
                    return instance

            class ChildInitOverridingBaseNew(BaseWithNew):
                def __init__(self, dep: DepB = FunctionInject()) -> None:
                    self.dep = dep

            container = PyDit()
            container.add_dependency(DepB)
            container.add_dependency(PartialInitService)
            container.add_dependency(SubNewService)
            container.add_dependency(MetaService)
            container.add_dependency(ChildNewOverridingBaseInit)
            container.add_dependency(ChildInitOverridingBaseNew)
            """,
            prefix="_pydit_xmod_b_",
        )
        c: PyDit = mod_b.container
        c.add_dependency(mod_a.DepA)
        partial_svc = c.get_value(mod_b.PartialInitService)
        self.assertEqual(partial_svc.prefix, "p")
        self.assertEqual(partial_svc.dep.value, "from-a")
        self.assertEqual(c.get_value(mod_b.SubNewService).dep.value, "from-a")
        self.assertEqual(c.get_value(mod_b.MetaService).dep.value, "from-a")
        self.assertEqual(c.get_value(mod_b.ChildNewOverridingBaseInit).dep.value, "from-b")
        self.assertEqual(c.get_value(mod_b.ChildInitOverridingBaseNew).dep.value, "from-b")

    def test_union_and_pipe_protocol_compatibility(self) -> None:
        class UnionProtocol(Protocol):
            def transform(self, value: Union[int, str]) -> int | str: ...

        class PipeImpl:
            def transform(self, value: int | str) -> Union[int, str]:
                return value

        container = PyDit()
        container.add_dependency(PipeImpl)
        resolved = container.get_value(UnionProtocol)
        self.assertIsInstance(resolved, PipeImpl)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_native_pep649_unquoted_forward_ref_property_and_circular_deps(self) -> None:
        source = """
            from typing import Protocol
            from pydit import FunctionInject, PyDit

            container = PyDit()

            class PropService:
                @container.inject()
                def repo(self) -> DeferredRepo:
                    raise NotImplementedError

            class DeferredRepo(Protocol):
                def fetch(self) -> str: ...

            class RealDeferredRepo:
                def fetch(self) -> str:
                    return "pep649-ok"

            class NodeA:
                def __init__(self, b: NodeB = FunctionInject()) -> None:
                    self.b = b

            class NodeB:
                def __init__(self, a: NodeA = FunctionInject()) -> None:
                    self.a = a
        """
        mod = self._load_temp_module(source)
        mod.container.add_dependency(mod.RealDeferredRepo)
        mod.container.add_dependency(mod.NodeA)
        mod.container.add_dependency(mod.NodeB)

        prop_service = mod.PropService()
        self.assertEqual(prop_service.repo.fetch(), "pep649-ok")

        node_a = mod.container.get_value(mod.NodeA)
        self.assertIsInstance(node_a, mod.NodeA)
        self.assertIsInstance(node_a.b, mod.NodeB)
        self.assertEqual(node_a.b.a, node_a)

    def _assert_method_attribute_error_handling(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        mod = self._load_temp_module(
            f"""
            {future_header}
            import types
            from typing import Protocol
            from pydit import PyDit

            fake_mod = types.SimpleNamespace()

            class IUntypedProto(Protocol):
                def run(self, x) -> None: ...

            class IRunner(Protocol):
                def run(self, x: int) -> str: ...

            class IncompatibleAttrErrorImpl:
                def run(self, x: fake_mod.Hidden) -> int:
                    return 1

            class CompatibleExtraAttrErrorImpl:
                def run(
                    self,
                    x: int,
                    _extra: fake_mod.Hidden | None = None,
                ) -> str:
                    return f"ok:{{x}}"

            container = PyDit()
            container.add_dependency(CompatibleExtraAttrErrorImpl)
            container.add_dependency(IncompatibleAttrErrorImpl)
            """
        )
        self.assertFalse(
            are_method_signatures_compatible(
                mod.IUntypedProto.run, mod.IncompatibleAttrErrorImpl.run
            )
        )
        self.assertTrue(
            are_method_signatures_compatible(
                mod.IRunner.run, mod.CompatibleExtraAttrErrorImpl.run
            )
        )
        runner = mod.container.get_value(mod.IRunner)
        self.assertIsInstance(runner, mod.CompatibleExtraAttrErrorImpl)
        self.assertEqual(runner.run(5), "ok:5")

    def test_method_attribute_error_handling_with_future(self) -> None:
        self._assert_method_attribute_error_handling(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_method_attribute_error_handling_with_pep649(self) -> None:
        self._assert_method_attribute_error_handling(use_future_annotations=False)

    def _assert_protocol_generic_none_parity(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        mod = self._load_temp_module(
            f"""
            {future_header}
            import collections.abc
            from typing import TYPE_CHECKING, Protocol
            from pydit import PyDit

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class ICallbackHolder(Protocol):
                on_done: collections.abc.Callable[[], None]
                items: list[None]

                def ping(self) -> str: ...

            class CallbackHolderImpl:
                _cfg: HiddenCfg | None
                on_done: collections.abc.Callable[[], None]
                items: list[None]

                def ping(self) -> str:
                    return "none-ok"

            container = PyDit()
            container.add_dependency(CallbackHolderImpl)
            """
        )
        resolved = mod.container.get_value(mod.ICallbackHolder)
        self.assertIsInstance(resolved, mod.CallbackHolderImpl)
        self.assertEqual(resolved.ping(), "none-ok")

    def test_protocol_generic_none_parity_with_future(self) -> None:
        self._assert_protocol_generic_none_parity(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_protocol_generic_none_parity_with_pep649(self) -> None:
        self._assert_protocol_generic_none_parity(use_future_annotations=False)

    def _assert_method_with_unused_varkwargs(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        mod = self._load_temp_module(
            f"""
            {future_header}
            from typing import TYPE_CHECKING, Protocol

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class INoKwargs(Protocol):
                def run(self, x: int) -> str: ...

            class IWithKwargs(Protocol):
                def run(self, x: int, **kwargs: int) -> str: ...

            class ImplWithHiddenKwargs:
                def run(self, x: int, **kwargs: HiddenCfg) -> str:
                    return str(x)
            """
        )
        self.assertTrue(
            are_method_signatures_compatible(
                mod.INoKwargs.run, mod.ImplWithHiddenKwargs.run
            )
        )
        self.assertFalse(
            are_method_signatures_compatible(
                mod.IWithKwargs.run, mod.ImplWithHiddenKwargs.run
            )
        )

    def test_method_with_unused_varkwargs_with_future(self) -> None:
        self._assert_method_with_unused_varkwargs(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_method_with_unused_varkwargs_with_pep649(self) -> None:
        self._assert_method_with_unused_varkwargs(use_future_annotations=False)

    def test_protocol_matching_with_nested_class_and_private_hidden_attr(self) -> None:
        mod = self._load_temp_module(
            """
            from __future__ import annotations
            from typing import TYPE_CHECKING, Protocol
            from pydit import PyDit

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class ServiceImpl:
                class Inner:
                    pass

                _cfg: HiddenCfg
                x: Inner

                def ping(self) -> str:
                    return "nested-ok"

            class IService(Protocol):
                x: ServiceImpl.Inner

                def ping(self) -> str: ...

            container = PyDit()
            container.add_dependency(ServiceImpl)
            """
        )
        resolved = mod.container.get_value(mod.IService)
        self.assertIsInstance(resolved, mod.ServiceImpl)
        self.assertEqual(resolved.ping(), "nested-ok")
