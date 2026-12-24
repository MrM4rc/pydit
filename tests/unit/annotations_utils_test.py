import collections.abc
import importlib.util
import inspect
from pathlib import Path
import sys
import tempfile
import textwrap
from types import ModuleType
from typing import Annotated, Any, ForwardRef, Optional, get_args
import unittest
from uuid import uuid4

from pydit.utils.annotations import (
    get_raw_annotations,
    get_signature_safe,
    resolve_annotation,
    resolve_public_class_annotations,
    resolve_return_annotation,
)
from pydit.utils.remove_private_protected import is_private_or_protected


class _SampleDep:
    pass


class AnnotationsUtilsTest(unittest.TestCase):
    def _load_temp_module(self, source: str, *, prefix: str = "_pydit_ann_util_") -> ModuleType:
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

    def test_get_raw_annotations_handles_non_annotatable_and_instances_symmetrically(self) -> None:
        def sample(x: int) -> str:
            return str(x)

        class AnnotatedClass:
            value: int

        class AnnotatedSub(AnnotatedClass):
            pass

        class AnnotatedCallable:
            value: int

            def __call__(self) -> int:
                return 1

        self.assertIn("x", get_raw_annotations(sample))
        self.assertIn("return", get_raw_annotations(sample))
        self.assertIn("value", get_raw_annotations(AnnotatedClass))
        self.assertEqual(get_raw_annotations(AnnotatedClass()), {})
        self.assertEqual(get_raw_annotations(AnnotatedSub), {})
        self.assertEqual(get_raw_annotations(AnnotatedCallable()), {})
        self.assertEqual(get_raw_annotations(123), {})
        self.assertEqual(get_raw_annotations(None), {})

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_get_raw_annotations_does_not_swallow_annotate_type_error(self) -> None:
        mod = self._load_temp_module(
            """
            class BadClass:
                broken: 1 + "a"
            """
        )
        with self.assertRaises(TypeError):
            get_raw_annotations(mod.BadClass)

    def test_get_signature_safe_skips_type_checking_eval_with_future(self) -> None:
        mod = self._load_temp_module(
            """
            from __future__ import annotations
            from typing import TYPE_CHECKING

            if TYPE_CHECKING:
                class MissingParam:
                    pass

            def target(a: MissingParam, b: int = 1) -> MissingParam:
                raise NotImplementedError
            """
        )
        sig = get_signature_safe(mod.target)
        self.assertEqual(list(sig.parameters.keys()), ["a", "b"])

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_get_signature_safe_skips_type_checking_eval_with_pep649(self) -> None:
        mod = self._load_temp_module(
            """
            from typing import TYPE_CHECKING

            if TYPE_CHECKING:
                class MissingParam:
                    pass

            def target(a: MissingParam, b: int = 1) -> MissingParam:
                raise NotImplementedError
            """
        )
        sig = get_signature_safe(mod.target)
        self.assertEqual(list(sig.parameters.keys()), ["a", "b"])
        self.assertIsInstance(sig.parameters["a"].annotation, ForwardRef)

    def test_resolve_annotation_handles_empty_concrete_str_and_forward_ref_module(self) -> None:
        mod = self._load_temp_module(
            """
            class TargetType:
                pass
            """
        )
        self.assertIs(resolve_annotation(inspect.Parameter.empty, mod.TargetType), inspect.Parameter.empty)
        self.assertIs(resolve_annotation(_SampleDep, mod.TargetType), _SampleDep)
        self.assertIs(resolve_annotation("TargetType", mod.TargetType), mod.TargetType)
        self.assertIs(resolve_annotation("'TargetType'", mod.TargetType), mod.TargetType)

        explicit_ref = ForwardRef("TargetType", module=mod.__name__)
        self.assertIs(resolve_annotation(explicit_ref, _SampleDep), mod.TargetType)

        target_ref = ForwardRef("TargetType")
        self.assertEqual(
            resolve_annotation(list[target_ref], mod.TargetType),
            list[mod.TargetType],
        )
        self.assertEqual(
            resolve_annotation(Optional[target_ref], mod.TargetType),
            Optional[mod.TargetType],
        )

    def test_resolve_annotation_guards_indirect_string_cycles(self) -> None:
        mod = self._load_temp_module(
            """
            A = "B"
            B = "A"
            X = "'X'"

            class Holder:
                pass
            """
        )
        self.assertIn(resolve_annotation("A", mod.Holder), ("A", "B"))
        self.assertIn(resolve_annotation("X", mod.Holder), ("X", "'X'"))

    def test_forward_ref_alias_chain_preserves_forward_module(self) -> None:
        mod_a = self._load_temp_module(
            """
            class RealType:
                pass

            Alias = "RealType"
            AliasList = 'list["RealType"]'
            """,
            prefix="_pydit_fref_a_",
        )
        ref_alias = ForwardRef("Alias", module=mod_a.__name__)
        ref_list = ForwardRef("AliasList", module=mod_a.__name__)
        self.assertIs(resolve_annotation(ref_alias, _SampleDep), mod_a.RealType)
        self.assertEqual(resolve_annotation(ref_list, _SampleDep), list[mod_a.RealType])

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_pep649_forward_ref_alias_chain_preserves_owner_globals(self) -> None:
        mod_a = self._load_temp_module(
            """
            from pydit.utils.annotations import get_raw_annotations

            class RealType:
                pass

            def fn(x: Alias, y: AliasList) -> None:
                pass

            class Holder:
                x: Alias
                y: AliasList

            # Capture PEP 649 ForwardRefs before Alias/AliasList exist.
            fn_raw = get_raw_annotations(fn)
            cls_raw = get_raw_annotations(Holder)

            Alias = "RealType"
            AliasList = 'list["RealType"]'
            """,
            prefix="_pydit_p649_owner_",
        )
        self.assertIsInstance(mod_a.fn_raw["x"], ForwardRef)
        self.assertIsInstance(mod_a.cls_raw["x"], ForwardRef)
        self.assertIs(resolve_annotation(mod_a.fn_raw["x"], _SampleDep), mod_a.RealType)
        self.assertEqual(resolve_annotation(mod_a.fn_raw["y"], _SampleDep), list[mod_a.RealType])
        self.assertIs(resolve_annotation(mod_a.cls_raw["x"], _SampleDep), mod_a.RealType)
        self.assertEqual(resolve_annotation(mod_a.cls_raw["y"], _SampleDep), list[mod_a.RealType])

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_pep649_module_owner_and_exec_globals_forward_ref(self) -> None:
        mod_a = self._load_temp_module(
            """
            from pydit.utils.annotations import get_raw_annotations
            import sys

            class RealType:
                pass

            mod_alias: LateAlias
            mod_raw = get_raw_annotations(sys.modules[__name__])
            LateAlias = "RealType"
            """,
            prefix="_pydit_p649_mod_",
        )
        self.assertIsInstance(mod_a.mod_raw["mod_alias"], ForwardRef)
        self.assertIs(resolve_annotation(mod_a.mod_raw["mod_alias"], _SampleDep), mod_a.RealType)

        ns: dict[str, Any] = {}
        exec(
            textwrap.dedent(
                """
                from pydit.utils.annotations import get_raw_annotations

                class ExecReal:
                    pass

                def fn(x: ExecAlias) -> None:
                    pass

                raw = get_raw_annotations(fn)
                ExecAlias = "ExecReal"
                """
            ),
            ns,
        )
        self.assertIsInstance(ns["raw"]["x"], ForwardRef)
        self.assertIs(resolve_annotation(ns["raw"]["x"], _SampleDep), ns["ExecReal"])

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_union_type_all_branches_resolving_to_none(self) -> None:
        mod = self._load_temp_module(
            """
            AliasA = None
            AliasB = None

            class Holder:
                pass
            """
        )
        ref_a = ForwardRef("AliasA", module=mod.__name__)
        ref_b = ForwardRef("AliasB", module=mod.__name__)
        self.assertIs(resolve_annotation(ref_a | ref_b, mod.Holder), type(None))

    def test_resolve_public_class_annotations_uses_class_localns(self) -> None:
        mod = self._load_temp_module(
            """
            from __future__ import annotations
            from typing import TYPE_CHECKING

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class Service:
                class Inner:
                    pass

                _cfg: HiddenCfg
                x: Inner
            """
        )
        hints = resolve_public_class_annotations(mod.Service, is_private_or_protected)
        self.assertEqual(hints, {"x": mod.Service.Inner})

    @unittest.skipIf(sys.version_info < (3, 12), "PEP 695 requires Python 3.12+")
    def test_pep695_type_params_in_class_and_function_annotations(self) -> None:
        mod = self._load_temp_module(
            """
            from __future__ import annotations
            from typing import TYPE_CHECKING

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class Repo[T]:
                _cfg: HiddenCfg
                items: list[T]

            def identity[T](x: T) -> T:
                return x
            """
        )
        hints = resolve_public_class_annotations(mod.Repo, is_private_or_protected)
        repo_t = mod.Repo.__type_params__[0]
        self.assertEqual(hints, {"items": list[repo_t]})

        fn_raw = get_raw_annotations(mod.identity)
        fn_t = mod.identity.__type_params__[0]
        self.assertIs(resolve_annotation(fn_raw["x"], mod.identity), fn_t)
        self.assertIs(resolve_annotation(fn_raw["return"], mod.identity), fn_t)

    def test_resolve_public_class_annotations_keeps_none_inside_generic_alias(self) -> None:
        mod = self._load_temp_module(
            """
            from __future__ import annotations
            import collections.abc
            from typing import TYPE_CHECKING

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class Holder:
                _cfg: HiddenCfg
                nothing: None
                on_done: collections.abc.Callable[[], None]
                items: list[None]
            """
        )
        hints = resolve_public_class_annotations(mod.Holder, is_private_or_protected)
        self.assertIs(hints["nothing"], type(None))
        self.assertEqual(hints["on_done"].__args__, (None,))
        self.assertEqual(hints["items"].__args__, (None,))

    def test_resolve_annotation_does_not_recurse_on_c_callables_or_builtins(self) -> None:
        self.assertIs(resolve_annotation("int", len), int)
        self.assertIs(resolve_annotation("int", dict), int)
        self.assertIs(resolve_annotation("int", int), int)
        self.assertIs(resolve_annotation("int", list.append), int)

    def test_resolve_annotation_preserves_collections_abc_callable_shape(self) -> None:
        mod = self._load_temp_module(
            """
            class Item:
                pass
            """
        )
        res = resolve_annotation(
            collections.abc.Callable[[int, "Item"], "Item"], mod.Item
        )
        self.assertEqual(get_args(res), ([int, mod.Item], mod.Item))

        res_ellipsis = resolve_annotation(
            collections.abc.Callable[..., "Item"], mod.Item
        )
        self.assertEqual(get_args(res_ellipsis), (Ellipsis, mod.Item))

    def test_resolve_annotation_cross_module_partialmethod_new_meta_and_callable(self) -> None:
        mod_a = self._load_temp_module(
            """
            from __future__ import annotations

            class DepA:
                pass

            def _init_impl(self, prefix: str, dep: DepA) -> None:
                self.prefix = prefix
                self.dep = dep

            class BaseNew:
                def __new__(cls, dep: DepA):
                    obj = super().__new__(cls)
                    obj.dep = dep
                    return obj

            class MetaCall(type):
                def __call__(cls, dep: DepA):
                    obj = super().__call__()
                    obj.dep = dep
                    return obj

            def _raw_call(x: int, dep: DepA) -> int:
                return x

            class RealCallable:
                def __call__(self, dep: DepA) -> int:
                    return 1

            real_callable = RealCallable()
            """,
            prefix="_pydit_mod_a_",
        )
        mod_dec = self._load_temp_module(
            """
            import functools

            class CallableDecorator:
                def __init__(self, fn):
                    functools.update_wrapper(self, fn)

                def __call__(self, *args, **kwargs):
                    return self.__wrapped__(*args, **kwargs)
            """,
            prefix="_pydit_mod_dec_",
        )
        mod_b = self._load_temp_module(
            f"""
            from __future__ import annotations
            import functools
            from {mod_a.__name__} import BaseNew, MetaCall, _init_impl, _raw_call, real_callable
            from {mod_dec.__name__} import CallableDecorator

            class PartialInit:
                __init__ = functools.partialmethod(_init_impl, "ok")

            class SubNew(BaseNew):
                pass

            class MetaUser(metaclass=MetaCall):
                pass

            class InnerCallable:
                __call__ = functools.partial(_raw_call, 1)

            class OuterCallable:
                __call__ = InnerCallable()

            @functools.wraps(real_callable)
            def wrapped_callable_obj(*args, **kwargs):
                return real_callable(*args, **kwargs)

            decorated_by_class = CallableDecorator(_raw_call)
            """,
            prefix="_pydit_mod_b_",
        )

        self.assertIs(resolve_annotation("DepA", mod_b.PartialInit), mod_a.DepA)
        self.assertIs(resolve_annotation("DepA", mod_b.SubNew), mod_a.DepA)
        self.assertIs(resolve_annotation("DepA", mod_b.MetaUser), mod_a.DepA)
        self.assertIs(resolve_annotation("DepA", mod_b.InnerCallable()), mod_a.DepA)
        self.assertIs(resolve_annotation("DepA", mod_b.OuterCallable()), mod_a.DepA)
        self.assertIs(resolve_annotation("DepA", mod_b.wrapped_callable_obj), mod_a.DepA)
        self.assertIs(resolve_annotation("DepA", mod_b.decorated_by_class), mod_a.DepA)

    def test_resolve_annotation_ignores_instance_call_shadowing(self) -> None:
        mod_a = self._load_temp_module(
            """
            class Marker:
                tag = "from-class"

            class RealCallable:
                def __call__(self) -> str:
                    return "ok"
            """,
            prefix="_pydit_shadow_a_",
        )
        mod_b = self._load_temp_module(
            """
            class Marker:
                tag = "from-instance-shadow"

            def other_fn() -> str:
                return "shadow"
            """,
            prefix="_pydit_shadow_b_",
        )
        instance = mod_a.RealCallable()
        instance.__call__ = mod_b.other_fn
        self.assertIs(resolve_annotation("Marker", instance), mod_a.Marker)

    def test_resolve_annotation_new_vs_init_mro_precedence(self) -> None:
        mod_a = self._load_temp_module(
            """
            class BaseInit:
                def __init__(self, x: int) -> None:
                    self.x = x

            class BaseNew:
                def __new__(cls, x: int):
                    return super().__new__(cls)
            """,
            prefix="_pydit_mro_a_",
        )
        mod_b = self._load_temp_module(
            f"""
            from {mod_a.__name__} import BaseInit, BaseNew

            class DepB:
                pass

            class ChildNew(BaseInit):
                def __new__(cls, dep: DepB):
                    return super().__new__(cls)

            class ChildInit(BaseNew):
                def __init__(self, dep: DepB) -> None:
                    self.dep = dep
            """,
            prefix="_pydit_mro_b_",
        )
        self.assertIs(resolve_annotation("DepB", mod_b.ChildNew), mod_b.DepB)
        self.assertIs(resolve_annotation("DepB", mod_b.ChildInit), mod_b.DepB)

    def test_resolve_public_class_annotations_uses_base_module_and_annotated_flag(self) -> None:
        mod_a = self._load_temp_module(
            """
            from __future__ import annotations

            class BaseItem:
                pass

            class Base:
                base_item: BaseItem

                def __init__(self, x: int = 0) -> None:
                    self.x = x
            """,
            prefix="_pydit_cls_a_",
        )
        mod_b = self._load_temp_module(
            f"""
            from __future__ import annotations
            from typing import TYPE_CHECKING, Annotated, Optional, Protocol
            from {mod_a.__name__} import Base

            if TYPE_CHECKING:
                class HiddenCfg:
                    pass

            class Item:
                pass

            class SubNoOwn(Base):
                pass

            class Child(Base):
                _cfg: HiddenCfg | None
                nothing: None
                items: list[Item]
                opt: Optional[Item]
                union: int | Item
                tagged: Annotated[Item, "meta"]

            class DictSub(dict):
                _priv: HiddenCfg
                pub: int

            class ProtoSub(Protocol):
                _priv: HiddenCfg
                label: str
            """,
            prefix="_pydit_cls_b_",
        )
        sub_hints = resolve_public_class_annotations(mod_b.SubNoOwn, is_private_or_protected)
        self.assertIs(sub_hints["base_item"], mod_a.BaseItem)

        hints = resolve_public_class_annotations(mod_b.Child, is_private_or_protected)
        self.assertIs(hints["base_item"], mod_a.BaseItem)
        self.assertIs(hints["nothing"], type(None))
        self.assertEqual(hints["items"], list[mod_b.Item])
        self.assertEqual(hints["opt"], mod_b.Item | None)
        self.assertEqual(hints["union"], int | mod_b.Item)
        self.assertIs(hints["tagged"], mod_b.Item)
        self.assertNotIn("_cfg", hints)

        extras_hints = resolve_public_class_annotations(
            mod_b.Child, is_private_or_protected, include_extras=True
        )
        self.assertEqual(extras_hints["tagged"], Annotated[mod_b.Item, "meta"])

        dict_hints: dict[str, Any] = resolve_public_class_annotations(
            mod_b.DictSub, is_private_or_protected
        )
        self.assertEqual(dict_hints, {"pub": int})

        proto_hints = resolve_public_class_annotations(
            mod_b.ProtoSub, is_private_or_protected
        )
        self.assertEqual(proto_hints, {"label": str})

    def _assert_resolve_return_annotation(self, *, use_future_annotations: bool) -> None:
        future_header = "from __future__ import annotations\n" if use_future_annotations else ""
        mod = self._load_temp_module(
            f"""
            {future_header}
            from typing import TYPE_CHECKING
            import types

            fake_mod = types.SimpleNamespace()

            if TYPE_CHECKING:
                class MissingType:
                    pass

            class Result:
                pass

            def no_return(x: int):
                return x

            def missing_return(x: int) -> MissingType:
                raise NotImplementedError

            def attr_error_return(x: int) -> fake_mod.MissingAttr:
                raise NotImplementedError

            def type_error_return(x: int) -> 1 + "a":
                raise NotImplementedError

            def ok_with_bad_param(x: MissingType, y: fake_mod.MissingAttr) -> Result:
                return Result()
            """
        )

        self.assertIsNone(resolve_return_annotation(mod.no_return))
        self.assertIsNone(resolve_return_annotation(mod.missing_return))
        self.assertIsNone(resolve_return_annotation(mod.attr_error_return))
        self.assertIsNone(resolve_return_annotation(mod.type_error_return))
        self.assertIs(resolve_return_annotation(mod.ok_with_bad_param), mod.Result)

    def test_resolve_return_annotation_with_future(self) -> None:
        self._assert_resolve_return_annotation(use_future_annotations=True)

    @unittest.skipIf(sys.version_info < (3, 14), "PEP 649 requires Python 3.14+")
    def test_resolve_return_annotation_with_pep649(self) -> None:
        self._assert_resolve_return_annotation(use_future_annotations=False)
