from copy import copy, deepcopy
from pickle import HIGHEST_PROTOCOL, dumps, loads

import pytest

from chanfig import Config, FlatDict


class CustomGetState(FlatDict):
    def __getstate__(self):
        return {"label": "custom state"}


class CustomSetState(FlatDict):
    def __setstate__(self, state):
        self.__dict__.update(state)


class CustomBothStates(FlatDict):
    def __getstate__(self):
        return {"label": "custom state"}

    def __setstate__(self, state):
        self.__dict__.update(state)


@pytest.mark.parametrize("cls", [CustomGetState, CustomSetState, CustomBothStates])
@pytest.mark.parametrize("protocol", range(HIGHEST_PROTOCOL + 1))
def test_pickle_preserves_mapping_with_custom_state_hooks(cls, protocol):
    original = cls(value=1)
    original.setattr("label", "original state")
    original.self = original

    result = loads(dumps(original, protocol=protocol))

    assert result["value"] == 1
    assert result.self is result
    expected = "original state" if cls is CustomSetState else "custom state"
    assert result.getattr("label") == expected


@pytest.mark.parametrize("copier", [copy, deepcopy, lambda obj: loads(dumps(obj))])
def test_snapshot_preserves_metadata_named_like_internal_method(copier):
    original = FlatDict(value=1)
    original.setattr("_instance_attrs", "metadata")
    result = copier(original)
    assert result["value"] == 1
    assert result.getattr("_instance_attrs") == "metadata"


@pytest.mark.parametrize("copier", [copy, deepcopy, lambda obj: loads(dumps(obj))])
def test_snapshot_separates_metadata_namespace(copier):
    original = Config(value=1)
    original.setattr("note", ["before"])
    result = copier(original)
    result.setattr("other", 2)
    assert original.getattr("other", None) is None
    assert result.getattr("note") == ["before"]


def test_snapshot_preserves_aliases_between_values_and_metadata():
    shared = []
    original = FlatDict()
    original["a"] = shared
    original["b"] = shared
    original.setattr("meta", shared)
    original["self"] = original

    shallow = copy(original)
    assert shallow.a is shallow.b is shallow.getattr("meta") is shared
    assert shallow.self is original

    deep = deepcopy(original)
    assert deep.a is deep.b is deep.getattr("meta")
    assert deep.a is not shared
    assert deep.self is deep


@pytest.mark.parametrize("protocol", range(HIGHEST_PROTOCOL + 1))
def test_pickle_frozen_config_preserves_raw_values(protocol):
    original = Config(convert_mapping=False)
    original["raw"] = {"value": 1}
    original["self"] = original
    original.freeze(recursive=False)
    result = loads(dumps(original, protocol=protocol))
    assert type(result["raw"]) is dict
    assert result["raw"] == {"value": 1}
    assert result["self"] is result
    assert result.getattr("frozen") is True


class VarsState(FlatDict):
    def __getstate__(self):
        return vars(self)

    def __setstate__(self, state):
        vars(self).update(state)


@pytest.mark.parametrize("protocol", range(HIGHEST_PROTOCOL + 1))
def test_pickle_custom_vars_state_preserves_shared_frozen_config(protocol):
    child = Config(value=1).freeze()
    original = VarsState(first=child, second=child)
    original.setattr("metadata", child)
    result = loads(dumps(original, protocol=protocol))
    assert result.first is result.second is result.getattr("metadata")
    assert result.first is not child
    assert result.first.getattr("frozen") is True


class CollidingState(FlatDict):
    def __getstate__(self):
        return {"value": "metadata"}


def test_pickle_custom_state_can_collide_with_mapping_key():
    result = loads(dumps(CollidingState(value=1)))
    assert result["value"] == 1
    assert result.getattr("value") == "metadata"


class StaticGetState(FlatDict):
    @staticmethod
    def __getstate__():
        return {"label": "static state"}


class SlottedSetState(FlatDict):
    __slots__ = ("tag",)

    def __setstate__(self, state):
        attrs, slots = state
        self.__dict__.update(attrs)
        for name, value in slots.items():
            object.__setattr__(self, name, value)


class ParentSlot(FlatDict):
    __slots__ = ("tag",)


class ChildSlot(ParentSlot):
    __slots__ = ("tag",)


def test_pickle_static_getstate():
    result = loads(dumps(StaticGetState(value=1)))
    assert result["value"] == 1
    assert result.getattr("label") == "static state"


def test_pickle_custom_setstate_receives_standard_slot_names():
    original = SlottedSetState(value=1)
    object.__setattr__(original, "tag", "slot")
    result = loads(dumps(original))
    assert result["value"] == 1
    assert result.tag == "slot"


def test_pickle_preserves_same_named_slots_in_parent_and_child():
    original = ChildSlot(value=1)
    ParentSlot.tag.__set__(original, "parent")
    ChildSlot.tag.__set__(original, "child")
    result = loads(dumps(original))
    assert ParentSlot.tag.__get__(result) == "parent"
    assert ChildSlot.tag.__get__(result) == "child"


class DelegateGetter(FlatDict):
    def __getstate__(self):
        state = super().__getstate__()
        attrs = state[0] if isinstance(state, tuple) else state
        attrs["getter_added"] = "getter value"
        return state


class DelegateSetter(FlatDict):
    def __setstate__(self, state):
        assert dict.get(self, "value") == 1
        assert not self.hasattr("setter_added")
        super().__setstate__(state)
        self.setattr("setter_added", "setter value")


class DelegateBoth(DelegateGetter, DelegateSetter):
    pass


class DelegatingChildSlot(ChildSlot, DelegateBoth):
    pass


@pytest.mark.parametrize("cls", [FlatDict, DelegateGetter, DelegateSetter, DelegateBoth])
@pytest.mark.parametrize("protocol", [0, HIGHEST_PROTOCOL])
def test_pickle_state_hooks_delegate_and_preserve_metadata(cls, protocol):
    original = cls(value=1)
    original.setattr("note", "metadata")
    with pytest.warns(RuntimeWarning):
        original.setattr("value", "colliding metadata")
    original.self = original

    result = loads(dumps(original, protocol=protocol))

    assert result["value"] == 1
    assert result.self is result
    assert result.getattr("note") == "metadata"
    assert result.getattr("value") == "colliding metadata"
    if cls in (DelegateGetter, DelegateBoth):
        assert result.getattr("getter_added") == "getter value"
    if cls in (DelegateSetter, DelegateBoth):
        assert result.getattr("setter_added") == "setter value"


@pytest.mark.parametrize("cls", [ChildSlot, DelegatingChildSlot])
@pytest.mark.parametrize("which", ["parent", "child", "both", "neither"])
@pytest.mark.parametrize("protocol", [0, HIGHEST_PROTOCOL])
def test_pickle_preserves_each_same_named_slot_independently(cls, which, protocol):
    original = cls(value=1, tag="mapping entry")
    original.setattr("note", "stored metadata")
    if which in ("parent", "both"):
        ParentSlot.tag.__set__(original, "parent")
    if which in ("child", "both"):
        ChildSlot.tag.__set__(original, "child")

    result = loads(dumps(original, protocol=protocol))

    assert result["value"] == 1
    assert result["tag"] == "mapping entry"
    assert result.getattr("note") == "stored metadata"
    if cls is DelegatingChildSlot:
        assert result.getattr("getter_added") == "getter value"
        assert result.getattr("setter_added") == "setter value"
    if which in ("parent", "both"):
        assert ParentSlot.tag.__get__(result) == "parent"
    else:
        with pytest.raises(AttributeError):
            ParentSlot.tag.__get__(result)
    if which in ("child", "both"):
        assert ChildSlot.tag.__get__(result) == "child"
    else:
        with pytest.raises(AttributeError):
            ChildSlot.tag.__get__(result)


def test_getstate_uses_string_names_for_unambiguous_slots():
    original = SlottedSetState(value=1)
    object.__setattr__(original, "tag", "slot")
    attrs, slots = original.__getstate__()
    assert isinstance(attrs, dict)
    assert slots == {"tag": "slot"}


def test_getstate_distinguishes_same_named_parent_and_child_slots():
    original = ChildSlot(value=1)
    ParentSlot.tag.__set__(original, "parent")
    ChildSlot.tag.__set__(original, "child")
    attrs, slots = original.__getstate__()
    assert isinstance(attrs, dict)
    assert slots[(ParentSlot, "tag")] == "parent"
    assert slots[(ChildSlot, "tag")] == "child"


class PropertyOverSlot(ParentSlot):
    @property
    def tag(self):
        return "property"


def test_pickle_restores_a_slot_shadowed_by_a_property():
    original = PropertyOverSlot(value=1)
    ParentSlot.tag.__set__(original, "parent slot")
    result = loads(dumps(original))

    assert result.tag == "property"
    assert ParentSlot.tag.__get__(result) == "parent slot"


class NoInstanceState(FlatDict):
    def __getstate__(self):
        return None

    def __setstate__(self, state):
        raise AssertionError("a None state must skip the setter")


def test_pickle_restores_mapping_without_calling_setter_for_none_state():
    original = NoInstanceState(value=1)
    result = loads(dumps(original))

    assert result["value"] == 1
