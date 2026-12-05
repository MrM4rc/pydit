from abc import abstractmethod
from functools import partial, wraps
import inspect
from types import GenericAlias
from typing import Annotated, Any, Callable, Literal, Optional, Protocol, Union
import unittest

from pydit.core.resolver import _is_staticmethod
from pydit.core.signature import (
    _resolve_nested_forward_refs,
    are_method_signatures_compatible,
    extract_method_signature,
    get_hints_fast,
)


class ForwardRefModel:
    pass


def _passthrough_decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)

    return wrapper


class SignatureCompatibilityTest(unittest.TestCase):
    def test_untyped_arity_mismatches(self):
        class Proto(Protocol):
            def send(self, name, count): ...

        class TooFew:
            def send(self, name): ...

        class TooManyRequired:
            def send(self, name, count, extra): ...

        class ExtraWithDefault:
            def send(self, name, count, extra=1): ...

        class ExactMatch:
            def send(self, name, count): ...

        self.assertFalse(are_method_signatures_compatible(Proto.send, TooFew.send))
        self.assertFalse(
            are_method_signatures_compatible(Proto.send, TooManyRequired.send)
        )
        self.assertTrue(
            are_method_signatures_compatible(Proto.send, ExtraWithDefault.send)
        )
        self.assertTrue(are_method_signatures_compatible(Proto.send, ExactMatch.send))

    def test_untyped_parameter_name_mismatch(self):
        class Proto(Protocol):
            def send(self, name): ...

        class WrongName:
            def send(self, n): ...

        self.assertFalse(are_method_signatures_compatible(Proto.send, WrongName.send))

    def test_varargs_and_varkwargs_flexibility(self):
        class PosOnlyProto(Protocol):
            def call(self, a: int, b: str, /): ...

        class PosOrKwProto(Protocol):
            def call(self, a: int, b: str): ...

        class KwOnlyProto(Protocol):
            def call(self, *, a: int, b: str): ...

        class FullVariadic:
            def call(self, *args: Any, **kwargs: Any): ...

        class OnlyVarPos:
            def call(self, *args: Any): ...

        class OnlyVarKw:
            def call(self, **kwargs: Any): ...

        self.assertTrue(
            are_method_signatures_compatible(PosOnlyProto.call, FullVariadic.call)
        )
        self.assertTrue(
            are_method_signatures_compatible(PosOrKwProto.call, FullVariadic.call)
        )
        self.assertTrue(
            are_method_signatures_compatible(KwOnlyProto.call, FullVariadic.call)
        )

        self.assertTrue(
            are_method_signatures_compatible(PosOnlyProto.call, OnlyVarPos.call)
        )
        self.assertFalse(
            are_method_signatures_compatible(PosOrKwProto.call, OnlyVarPos.call)
        )

        self.assertTrue(
            are_method_signatures_compatible(KwOnlyProto.call, OnlyVarKw.call)
        )
        self.assertFalse(
            are_method_signatures_compatible(PosOnlyProto.call, OnlyVarKw.call)
        )
        self.assertFalse(
            are_method_signatures_compatible(PosOrKwProto.call, OnlyVarKw.call)
        )

    def test_typed_variadic_compatibility(self):
        class IntPosProto(Protocol):
            def compute(self, a: int, b: int, /): ...

        class IntKwProto(Protocol):
            def compute(self, *, a: int, b: int): ...

        class VarArgsProto(Protocol):
            def compute(self, *args: int): ...

        class VarKwProto(Protocol):
            def compute(self, **kwargs: str): ...

        class MatchingVarPos:
            def compute(self, *args: int): ...

        class MismatchVarPos:
            def compute(self, *args: str): ...

        class MatchingVarKw:
            def compute(self, **kwargs: int): ...

        class MismatchVarKw:
            def compute(self, **kwargs: str): ...

        class UntypedVarPos:
            def compute(self, *args): ...

        class TypedVarPosRestrictingUntypedProto:
            def compute(self, *args: int): ...

        class UntypedVarArgsProto(Protocol):
            def compute(self, *args): ...

        self.assertTrue(
            are_method_signatures_compatible(IntPosProto.compute, MatchingVarPos.compute)
        )
        self.assertFalse(
            are_method_signatures_compatible(IntPosProto.compute, MismatchVarPos.compute)
        )
        self.assertTrue(
            are_method_signatures_compatible(IntKwProto.compute, MatchingVarKw.compute)
        )
        self.assertFalse(
            are_method_signatures_compatible(IntKwProto.compute, MismatchVarKw.compute)
        )
        self.assertTrue(
            are_method_signatures_compatible(
                VarArgsProto.compute, UntypedVarPos.compute
            )
        )
        self.assertFalse(
            are_method_signatures_compatible(
                UntypedVarArgsProto.compute,
                TypedVarPosRestrictingUntypedProto.compute,
            )
        )
        self.assertFalse(
            are_method_signatures_compatible(VarKwProto.compute, MatchingVarKw.compute)
        )
        self.assertTrue(
            are_method_signatures_compatible(VarKwProto.compute, MismatchVarKw.compute)
        )

    def test_parameter_kind_compatibility(self):
        class PosOnlyProto(Protocol):
            def fn(self, a: int, /): ...

        class PosOrKwProto(Protocol):
            def fn(self, a: int): ...

        class KwOnlyProto(Protocol):
            def fn(self, *, a: int): ...

        class PosOnlyRenamed:
            def fn(self, x: int, /): ...

        class PosOrKwRenamed:
            def fn(self, x: int): ...

        class PosOnlySameName:
            def fn(self, a: int, /): ...

        class PosOrKwSameName:
            def fn(self, a: int): ...

        class KwOnlySameName:
            def fn(self, *, a: int): ...

        class ExtraReqKwOnly:
            def fn(self, a: int, *, b: str): ...

        class ExtraOptKwOnly:
            def fn(self, a: int, *, b: str = "ok"): ...

        self.assertTrue(
            are_method_signatures_compatible(PosOnlyProto.fn, PosOnlyRenamed.fn)
        )
        self.assertTrue(
            are_method_signatures_compatible(PosOnlyProto.fn, PosOrKwRenamed.fn)
        )
        self.assertFalse(
            are_method_signatures_compatible(PosOrKwProto.fn, PosOnlySameName.fn)
        )
        self.assertTrue(
            are_method_signatures_compatible(KwOnlyProto.fn, PosOrKwSameName.fn)
        )
        self.assertFalse(
            are_method_signatures_compatible(PosOrKwProto.fn, KwOnlySameName.fn)
        )
        self.assertFalse(
            are_method_signatures_compatible(PosOrKwProto.fn, ExtraReqKwOnly.fn)
        )
        self.assertTrue(
            are_method_signatures_compatible(PosOrKwProto.fn, ExtraOptKwOnly.fn)
        )

    def test_default_value_compatibility(self):
        class OptionalProto(Protocol):
            def run(self, x: int = 1, *, flag: bool = False): ...

        class RequiredProto(Protocol):
            def run(self, x: int, *, flag: bool): ...

        class CandidateRequiredPos:
            def run(self, x: int, *, flag: bool = False): ...

        class CandidateRequiredKw:
            def run(self, x: int = 1, *, flag: bool): ...

        class CandidateAllOptional:
            def run(self, x: int = 0, *, flag: bool = True): ...

        self.assertFalse(
            are_method_signatures_compatible(
                OptionalProto.run, CandidateRequiredPos.run
            )
        )
        self.assertFalse(
            are_method_signatures_compatible(
                OptionalProto.run, CandidateRequiredKw.run
            )
        )
        self.assertTrue(
            are_method_signatures_compatible(
                RequiredProto.run, CandidateAllOptional.run
            )
        )

    def test_forward_references_and_nested_generics(self):
        class Proto(Protocol):
            @abstractmethod
            def save(
                self, item: "ForwardRefModel", batch: list["ForwardRefModel"]
            ) -> None: ...

        class MatchingDep:
            def save(
                self, item: ForwardRefModel, batch: list[ForwardRefModel]
            ) -> None:
                pass

        class MismatchDep:
            def save(self, item: str, batch: list[str]) -> None:
                pass

        self.assertTrue(are_method_signatures_compatible(Proto.save, MatchingDep.save))
        self.assertFalse(are_method_signatures_compatible(Proto.save, MismatchDep.save))

    def test_resolve_nested_pep585_forward_refs(self):
        flat_alias = GenericAlias(list, ("ForwardRefModel",))
        nested_alias = GenericAlias(
            dict, (str, GenericAlias(list, ("ForwardRefModel",)))
        )

        self.assertEqual(
            _resolve_nested_forward_refs(flat_alias, globals()),
            list[ForwardRefModel],
        )
        self.assertEqual(
            _resolve_nested_forward_refs(nested_alias, globals()),
            dict[str, list[ForwardRefModel]],
        )

    def test_decorated_methods_with_functools_wraps(self):
        class Proto(Protocol):
            def execute(self, user_id: int) -> str: ...

        class DecoratedValid:
            @_passthrough_decorator
            def execute(self, user_id: int) -> str:
                return str(user_id)

        class DecoratedInvalid:
            @_passthrough_decorator
            def execute(self, account_id: int) -> str:
                return str(account_id)

        self.assertTrue(
            are_method_signatures_compatible(Proto.execute, DecoratedValid.execute)
        )
        self.assertFalse(
            are_method_signatures_compatible(Proto.execute, DecoratedInvalid.execute)
        )

    def test_static_methods(self):
        class Proto(Protocol):
            @staticmethod
            def parse(raw: str) -> int: ...

        class ValidStatic:
            @staticmethod
            def parse(raw: str) -> int:
                return int(raw)

        class WrongNameStatic:
            @staticmethod
            def parse(text: str) -> int:
                return int(text)

        class WrongTypeStatic:
            @staticmethod
            def parse(raw: bytes) -> int:
                return len(raw)

        self.assertTrue(
            are_method_signatures_compatible(
                Proto.parse,
                ValidStatic.parse,
                is_proto_static=True,
                is_dep_static=True,
            )
        )
        self.assertFalse(
            are_method_signatures_compatible(
                Proto.parse,
                WrongNameStatic.parse,
                is_proto_static=True,
                is_dep_static=True,
            )
        )
        self.assertFalse(
            are_method_signatures_compatible(
                Proto.parse,
                WrongTypeStatic.parse,
                is_proto_static=True,
                is_dep_static=True,
            )
        )

    def test_inspect_signature_fallback_and_return_none_normalization(self):
        def base(self: Any, a: int, b: str = "x") -> None:
            pass

        bound_partial = partial(base, None)
        sig = extract_method_signature(bound_partial, skip_first_param=False)
        self.assertEqual(sig.pos_or_kw_params, ("a", "b"))
        self.assertEqual(sig.pos_defaults_count, 1)

        def return_none_explicit(self, x: int) -> None:
            pass

        def return_omitted(self, x: int):
            pass

        self.assertEqual(
            get_hints_fast(return_none_explicit)["x"],
            int,
        )
        self.assertTrue(
            are_method_signatures_compatible(return_none_explicit, return_omitted)
        )

    def test_bug1_required_kwonly_cannot_be_satisfied_by_pos_or_kw(self):
        class Proto(Protocol):
            def fn(self, a: int, b: int): ...

        class DepRequiredKwOnly:
            def fn(self, a: int, *args: int, b: int): ...

        class DepOptionalKwOnly:
            def fn(self, a: int, *args: int, b: int = 0): ...

        self.assertFalse(
            are_method_signatures_compatible(Proto.fn, DepRequiredKwOnly.fn)
        )
        self.assertTrue(
            are_method_signatures_compatible(Proto.fn, DepOptionalKwOnly.fn)
        )

    def test_bug2_extra_positional_params_with_proto_varargs(self):
        class KwCollisionProto(Protocol):
            def fn(self, a: int, *args: int, b: str): ...

        class DepCollidesWithKw(object):
            def fn(self, a: int, b: str = "x", *args: int): ...

        class ExtraTypeProto(Protocol):
            def fn(self, a: int, *args: int): ...

        class DepExtraWrongType:
            def fn(self, a: int, extra: str = "x", *args: int): ...

        class DepExtraRightType:
            def fn(self, a: int, extra: int = 0, *args: int): ...

        self.assertFalse(
            are_method_signatures_compatible(KwCollisionProto.fn, DepCollidesWithKw.fn)
        )
        self.assertFalse(
            are_method_signatures_compatible(ExtraTypeProto.fn, DepExtraWrongType.fn)
        )
        self.assertTrue(
            are_method_signatures_compatible(ExtraTypeProto.fn, DepExtraRightType.fn)
        )

    def test_bug3_annotated_consistency_between_fast_and_slow_path(self):
        class Proto(Protocol):
            def fn(
                self, x: Annotated[int, "meta"], ref: "ForwardRefModel"
            ) -> None: ...

        class Dep:
            def fn(
                self, x: Annotated[int, "meta"], ref: ForwardRefModel
            ) -> None: ...

        self.assertTrue(are_method_signatures_compatible(Proto.fn, Dep.fn))

    def test_bug4_extra_named_params_with_proto_varkwargs(self):
        class Proto(Protocol):
            def fn(self, **kwargs: int): ...

        class DepWrongExtraType:
            def fn(self, *, flag: str = "x", **kwargs: int): ...

        class DepRightExtraType:
            def fn(self, *, flag: int = 0, **kwargs: int): ...

        self.assertFalse(
            are_method_signatures_compatible(Proto.fn, DepWrongExtraType.fn)
        )
        self.assertTrue(
            are_method_signatures_compatible(Proto.fn, DepRightExtraType.fn)
        )

    def test_warning1_posonly_and_varkwargs_collision(self):
        class Proto(Protocol):
            def fn(self, a: int, /, **kwargs: str): ...

        class DepPosOrKw:
            def fn(self, a: int, **kwargs: str): ...

        class DepPosOnly:
            def fn(self, a: int, /, **kwargs: str): ...

        self.assertFalse(are_method_signatures_compatible(Proto.fn, DepPosOrKw.fn))
        self.assertTrue(are_method_signatures_compatible(Proto.fn, DepPosOnly.fn))

    def test_warning3_explicit_signature_override(self):
        def proto_fn(self, x: int) -> None: ...

        def dep_fn(self, *args: Any, **kwargs: Any) -> None: ...

        dep_fn.__signature__ = inspect.Signature(
            parameters=[
                inspect.Parameter("self", inspect.Parameter.POSITIONAL_OR_KEYWORD),
                inspect.Parameter("y", inspect.Parameter.POSITIONAL_OR_KEYWORD),
            ]
        )
        self.assertFalse(are_method_signatures_compatible(proto_fn, dep_fn))

        dep_fn.__signature__ = inspect.Signature(
            parameters=[
                inspect.Parameter("self", inspect.Parameter.POSITIONAL_OR_KEYWORD),
                inspect.Parameter(
                    "x", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=int
                ),
            ]
        )
        self.assertTrue(are_method_signatures_compatible(proto_fn, dep_fn))

        dep_fn.__signature__ = inspect.Signature(
            parameters=[
                inspect.Parameter("self", inspect.Parameter.POSITIONAL_OR_KEYWORD),
                inspect.Parameter(
                    "x", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=str
                ),
            ]
        )
        self.assertFalse(are_method_signatures_compatible(proto_fn, dep_fn))

    def test_additional_type_and_staticmethod_edge_cases(self):
        def literal_fn(self) -> Literal["World"]:
            return "World"

        self.assertEqual(get_hints_fast(literal_fn)["return"], Literal["World"])

        class UnionProto(Protocol):
            def fn(self, a: Union[int, str], b: Optional[int]): ...

        class PipeDep:
            def fn(self, a: int | str, b: int | None): ...

        self.assertTrue(are_method_signatures_compatible(UnionProto.fn, PipeDep.fn))

        class StaticProto(Protocol):
            @staticmethod
            def run(x: int) -> str: ...

        class InstanceDep:
            def run(self, x: int) -> str:
                return str(x)

        class InstanceProto(Protocol):
            def run(self, x: int) -> str: ...

        class StaticDep:
            @staticmethod
            def run(x: int) -> str:
                return str(x)

        self.assertTrue(
            are_method_signatures_compatible(
                StaticProto.run,
                InstanceDep.run,
                is_proto_static=True,
                is_dep_static=False,
            )
        )
        self.assertTrue(
            are_method_signatures_compatible(
                InstanceProto.run,
                StaticDep.run,
                is_proto_static=False,
                is_dep_static=True,
            )
        )

        class CallableHolder:
            @staticmethod
            def compute(x: int) -> int:
                return x

            def __call__(self) -> None:
                pass

        holder = CallableHolder()
        self.assertTrue(_is_staticmethod(holder, "compute"))
        self.assertFalse(_is_staticmethod(holder, "__call__"))
