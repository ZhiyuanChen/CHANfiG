# CHANfiG
# Copyright (C) 2022-Present, DanLing Team

# This file is part of CHANfiG.

# CHANfiG is free software: you can redistribute it and/or modify
# it under the terms of the following licenses:
# - The Unlicense
# - GNU Affero General Public License v3.0 or later
# - GNU General Public License v2.0 or later
# - BSD 4-Clause "Original" or "Old" License
# - MIT License
# - Apache License 2.0

# CHANfiG is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the LICENSE file for more details.


from __future__ import annotations

import sys
from argparse import ArgumentParser
from builtins import PendingDeprecationWarning
from copy import copy, deepcopy
from io import StringIO
from pathlib import Path
from pickle import dumps, loads
from typing import Dict, List, Literal, Optional, Tuple, Union

import pytest

from chanfig import FlatDict, Variable
from chanfig.io import YamlLoader
from chanfig.utils import Null

TESTS_DIR = Path(__file__).resolve().parent


def _toml_writer_available():
    try:
        import tomli_w  # noqa: F401
    except ImportError:
        try:
            import toml  # noqa: F401
        except ImportError:
            return False
    return True


# Variables moved from Test class to module level
dict_test = FlatDict()
dict_test[1] = 2
dict_test[3] = 4


def test_dict():
    assert dict_test == FlatDict({1: 2, 3: 4})


def test_list():
    assert dict_test == FlatDict([(1, 2), (3, 4)])


def test_args():
    dict = FlatDict([("1", 2), ("3", 4)])
    assert dict["1"] == 2
    assert dict["3"] == 4


def test_kwargs():
    dict = FlatDict(**{"1": 2, "3": 4})
    assert dict["1"] == 2
    assert dict["3"] == 4


def test_copy():
    assert copy(dict_test) == dict_test.copy()
    assert deepcopy(dict_test) == dict_test.deepcopy()


def test_deepcopy_self_reference():
    d = FlatDict()
    d.self = d
    cloned = deepcopy(d)
    assert cloned is not d
    assert cloned.self is cloned


class ConfigDict(FlatDict):
    int_value: int
    str_value: str
    float_value: float
    list_int: List[int]
    tuple_str: Tuple[str]
    dict_float: Dict[str, float]
    int_float: Union[int, float]
    optional_str: Optional[str]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.a = FlatDict()
        self.b = FlatDict({"a": self.a})
        self.c = Variable(FlatDict({"a": self.a}))
        self.d = FlatDict(a=self.a)


def test_affinty():
    config = ConfigDict()
    assert id(config.a) == id(config.b.a) == id(config.c.a) == id(config.d.a)


def test_validate():
    config = ConfigDict(int_value="1", str_value=1.0, float_value=1)
    assert isinstance(config.int_value, int)
    assert isinstance(config.str_value, str)
    assert isinstance(config.float_value, float)
    config.int_value = "1"
    assert isinstance(config.int_value, int)
    config = ConfigDict(list_int=[1, "2", 3])
    assert all(isinstance(i, int) for i in config.list_int)
    config = ConfigDict(tuple_str=("1", "2", 3))
    assert all(isinstance(i, str) for i in config.tuple_str)
    config = ConfigDict(dict_float={"1": 1.0, "2": 2, "3": "3.0"})
    assert all(isinstance(i, float) for i in config.dict_float.values())
    ConfigDict(int_float=1)
    ConfigDict(int_float=0.5)
    config = ConfigDict(int_float="inf")
    assert config.int_float > 2**32
    ConfigDict(optional_str="1")
    ConfigDict(optional_str=None)
    config = ConfigDict(optional_str=1)
    assert config.optional_str == "1"


def test_construct_file():
    d = FlatDict(TESTS_DIR / "test.json")
    assert d == FlatDict({"a": 1, "b": 2, "c": 3})


def test_construct_namespace():
    parser = ArgumentParser()
    parser.add_argument("--name", type=str)
    parser.add_argument("--seed", type=int)
    d = FlatDict(parser.parse_args(["--name", "chang", "--seed", "1016"]))
    assert d.name == "chang"
    assert d.seed == 1016


def test_conflicts():
    d = FlatDict(keys=0, values=1, items=2)
    p = {"keys": 0, "values": 1, "items": 2}
    assert d["keys"] == 0
    assert d["values"] == 1
    assert d["items"] == 2
    assert d.keys() == p.keys()
    assert list(d.values()) == list(p.values())  # dict_values can't be compared directly
    assert d.items() == p.items()


def test_merge_plain_mapping_respects_overwrite():
    d = FlatDict({"a": {"b": 1}})
    d.merge({"a": {"b": 2, "c": 3}}, overwrite=False)
    assert d.a == {"b": 1, "c": 3}

    d = FlatDict({"a": {"b": 1}})
    d.merge({"a": {"b": 2, "c": 3}}, overwrite=True)
    assert d.a == {"b": 2, "c": 3}


def test_merge_flatdict_child_respects_overwrite():
    child = FlatDict({"b": 1})
    d = FlatDict({"a": child})
    d.merge({"a": {"b": 2, "c": 3}}, overwrite=False)
    assert d.a.b == 1
    assert d.a.c == 3

    d = FlatDict({"a": FlatDict({"b": 1})})
    d.merge({"a": {"b": 2}}, overwrite=True)
    assert d.a.b == 2


def test_copy_class_attributes_and_property_resolution():
    class WithAnno(FlatDict):
        foo: int
        bar: int = 1

        def prop(self):
            return "prop"

    obj = WithAnno()
    assert obj.bar == 1
    obj["prop"] = "shadow"
    assert callable(obj.prop)
    assert obj.prop() == "prop"


def test_mutable_class_defaults_are_isolated_per_instance():
    class MutableDefaults(FlatDict):
        tags: List[str] = []
        metadata: Dict[str, List[int]] = {"ids": []}

    left = MutableDefaults()
    right = MutableDefaults()

    left.tags.append("left")
    left.metadata["ids"].append(1)

    assert left.tags == ["left"]
    assert right.tags == []
    assert left.tags is not right.tags
    assert left.metadata == {"ids": [1]}
    assert right.metadata == {"ids": []}
    assert left.metadata is not right.metadata
    assert left.metadata["ids"] is not right.metadata["ids"]


def test_set_null_name_raises():
    with pytest.raises(ValueError):
        FlatDict().set(Null, 1)


def test_delattr_missing_raises():
    d = FlatDict()
    with pytest.raises(AttributeError):
        d.delattr("nonexistent")


def test_to_dict_alias():
    d = FlatDict(a=1)
    assert d.to_dict() == {"a": 1}


def test_interpolate_mapping():
    d = FlatDict({"cfg": {"name": "${foo}"}, "foo": "bar"})
    d.interpolate()
    assert isinstance(d.foo, Variable)
    assert d.cfg["name"] == d.foo


def test_interpolate_with_external_mapping():
    d = FlatDict(a="${x}")
    d.interpolate({"x": 1})
    assert isinstance(d.a, Variable)
    assert d.a.value == 1


def test_interpolate_mixed_placeholders_in_containers():
    d = FlatDict(a=1, b=2, list_values=["${a}", "${b}"], dict_values={"x": "${a}", "y": "${b}"})
    d.interpolate()

    assert d.list_values[0] == 1
    assert d.list_values[1] == 2
    assert d.dict_values["x"] == 1
    assert d.dict_values["y"] == 2

    d.a += 1
    d.b += 1
    assert d.list_values[0] == 2
    assert d.list_values[1] == 3
    assert d.dict_values["x"] == 2
    assert d.dict_values["y"] == 3


def test_interpolate_relative_placeholder_non_string_key():
    d = FlatDict({1: "${.b}", "b": 2})
    with pytest.raises(ValueError, match="relative placeholder"):
        d.interpolate()


def test_merge_from_path_emits_warning():
    d = FlatDict()
    with pytest.warns(PendingDeprecationWarning):
        d.merge(TESTS_DIR / "test.yaml")
    assert d.a == 1


def test_deepcopy_with_existing_memo():
    d = FlatDict(a=1)
    memo = {id(d): "sentinel"}
    assert deepcopy(d, memo) == "sentinel"


def test_from_yaml_with_io():
    stream = StringIO("a: 1\nb: 2\n")
    loaded = FlatDict.from_yaml(stream, Loader=YamlLoader)
    assert loaded.a == 1 and loaded.b == 2


def test_from_json_with_io_resets_cursor():
    stream = StringIO('{"a": 1, "b": 2}')
    stream.read()
    loaded = FlatDict.from_json(stream)
    assert loaded.a == 1 and loaded.b == 2


def test_from_json_with_file_handle(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"a": 1, "b": 2}')
    with path.open() as handle:
        loaded = FlatDict.from_json(handle)
    assert loaded.a == 1 and loaded.b == 2


def test_from_yaml_with_file_handle(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("a: 1\nb: 2\n")
    with path.open() as handle:
        loaded = FlatDict.from_yaml(handle)
    assert loaded.a == 1 and loaded.b == 2


def test_from_toml_with_file_handle(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("a = 1\nb = 2\n")
    with path.open() as handle:
        loaded = FlatDict.from_toml(handle)
    assert loaded.a == 1 and loaded.b == 2


def test_from_toml_with_binary_handle(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("a = 1\nb = 2\n")
    with path.open("rb") as handle:
        loaded = FlatDict.from_toml(handle)
    assert loaded.a == 1 and loaded.b == 2


def test_load_toml_extension(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("a = 1\nb = 2\n")
    loaded = FlatDict.load(path)
    assert loaded.a == 1 and loaded.b == 2


def test_save_toml_extension(tmp_path):
    path = tmp_path / "config.toml"
    config = FlatDict(a=1, b=2)
    if _toml_writer_available():
        config.save(path)
        loaded = FlatDict.load(path)
        assert loaded.a == 1 and loaded.b == 2
    else:
        with pytest.raises(TypeError, match="TOML"):
            config.save(path)


class AnnoDict(FlatDict):
    int_value: int
    str_value: str
    float_value: float
    list_int: list[int]
    tuple_str: tuple[str]
    dict_float: dict[str, float]
    union_int_float: Union[int, float]
    mode: Literal["train", "eval"] = "train"
    optional_str: Optional[str] = None
    nested: list[tuple[int, int]]


@pytest.mark.skipif(sys.version_info < (3, 9), reason="requires python3.9")
def test_anno_validate():
    anno_dict = AnnoDict()
    anno_dict.int_value = "1"
    assert isinstance(anno_dict.int_value, int)
    anno_dict.str_value = 1
    assert isinstance(anno_dict.str_value, str)
    anno_dict.float_value = 1
    assert isinstance(anno_dict.float_value, float)
    anno_dict.list_int = ("1", "2", "3")
    assert isinstance(anno_dict.list_int, list)
    assert isinstance(anno_dict.list_int[0], int)
    anno_dict.tuple_str = [1, 2, 3]
    assert isinstance(anno_dict.tuple_str, tuple)
    assert isinstance(anno_dict.tuple_str[0], str)
    anno_dict.dict_float = [("a", 1), ("b", 2)]
    assert isinstance(anno_dict.dict_float, dict)
    assert isinstance(anno_dict.dict_float["a"], float)
    anno_dict.union_int_float = "1"
    assert isinstance(anno_dict.union_int_float, int)
    anno_dict.mode = "eval"
    assert anno_dict.mode == "eval"
    assert anno_dict.optional_str is None
    anno_dict.optional_str = 1
    assert isinstance(anno_dict.optional_str, str)
    anno_dict.nested = [["1", "2"]]
    assert isinstance(anno_dict.nested, list)
    assert isinstance(anno_dict.nested[0], tuple)
    assert isinstance(anno_dict.nested[0][0], int)
    anno_dict.validate()
    anno_dict.mode = "invalid"
    with pytest.raises(TypeError, match="'mode' has invalid type"):
        anno_dict.validate()


def test_attribute_is_item():
    config = FlatDict(a=1)
    assert "a" not in vars(config)
    config.update(a=2)
    assert config.a == config["a"] == 2
    config |= {"a": 3}
    assert config.a == config["a"] == 3
    assert config.popitem() == ("a", 3)
    with pytest.raises(AttributeError):
        _ = config.a


def test_class_attribute_priority():
    class Custom(FlatDict):
        label = "class label"

        @property
        def status(self):
            return "property"

    config = Custom(label="mapping label", status="mapping status", keys="mapping keys")
    assert config.label == "mapping label"
    assert config.status == "property"
    assert config["status"] == "mapping status"
    assert callable(config.keys)
    assert config["keys"] == "mapping keys"
    with pytest.raises(AttributeError):
        config.keys = 1
    del config["label"]
    assert config.label == "class label"


def test_class_change():
    class Parent(FlatDict):
        pass

    class Child(Parent):
        pass

    config = Child(value=1)
    assert config.value == 1
    Parent.value = property(lambda self: self.getattr("stored", 2), lambda self, value: self.setattr("stored", value))
    assert config.value == 2
    config.value = 3
    assert config.value == 3
    assert config["value"] == 1
    del Parent.value
    assert config.value == 1


def test_metadata():
    config = FlatDict(items=1)
    with pytest.warns(RuntimeWarning):
        config.setattr("items", "metadata")
    config.setattr("get", "getter")
    assert list(config.items()) == [("items", 1)]
    assert config.get("items") == 1
    assert config.getattr("items") == "metadata"
    assert config.popattr("get") == "getter"
    assert callable(config.get)


@pytest.mark.parametrize("copier", [copy, deepcopy, lambda obj: loads(dumps(obj))])
def test_copy_state(copier):
    shared = []
    config = FlatDict(a=shared, b=shared)
    config.setattr("meta", shared)
    config.self = config
    result = copier(config)
    assert result.a is result.b is result.getattr("meta")
    assert result.self is (config if copier is copy else result)
    result.setattr("other", 1)
    assert not config.hasattr("other")


class StateHooks(FlatDict):
    def __getstate__(self):
        state = super().__getstate__().copy()
        state["added"] = "getter"
        return state

    def __setstate__(self, state):
        assert dict.get(self, "value") == 1
        super().__setstate__(state)


def test_pickle_state_hooks():
    result = loads(dumps(StateHooks(value=1)))
    assert result.value == 1
    assert result.getattr("added") == "getter"
