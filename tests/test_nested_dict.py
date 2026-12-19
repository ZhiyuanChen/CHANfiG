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

from typing import Dict

import pytest

from chanfig import Config, NestedDict, Variable


def build_dict_test():
    return NestedDict({"i.d": 1016, "f.n": "chang"})


def test_dict():
    dict_test = build_dict_test()
    assert dict_test == NestedDict({"i.d": 1016, "f.n": "chang"})
    assert dict_test == NestedDict(**{"i.d": 1016, "f.n": "chang"})


def test_list():
    dict_test = build_dict_test()
    assert dict_test == NestedDict([("i.d", 1016), ("f.n", "chang")])
    assert dict_test == NestedDict(*[("i.d", 1016), ("f.n", "chang")])


def test_contains():
    dict_test = build_dict_test()
    assert "f" in dict_test
    assert "f.n" in dict_test
    assert "n.f" not in dict_test
    assert "f.n.a" not in dict_test


def test_sub_dict():
    dict_test = build_dict_test()
    dict_test["n"] = {}
    dict_test["n.l"] = "liu"
    assert dict_test["n.l"] == "liu"


def test_interpolate():
    d = NestedDict({"i.d": 1016, "i.i.d": "${i.d}"})
    d.interpolate()
    assert d.i.d == d.i.i.d


def test_merge():
    d = NestedDict()
    d["a.b.c"] = {"d": 3, "e": {"f": 4}}
    assert d.merge(NestedDict({"a.b.c.d": 3, "a.b.c.e.f": 4})).dict() == {"a": {"b": {"c": {"d": 3, "e": {"f": 4}}}}}
    d = NestedDict({"a": 1, "b.c": 2, "b.d": 3, "c.d.e": 4, "c.d.f": 5, "c.e": 6})
    m = {"b": {"c": 3, "d": 5}, "c.d.e": 4, "c.d": {"f": 5}, "d": 0}
    assert d.merge(m).dict() == {"a": 1, "b": {"c": 3, "d": 5}, "c": {"d": {"e": 4, "f": 5}, "e": 6}, "d": 0}
    assert NestedDict(a=1, b=1, c=1).union(NestedDict(b="b", c="c", d="d")).dict() == {
        "a": 1,
        "b": "b",
        "c": "c",
        "d": "d",
    }
    n = {"b": 2, "c.d.e": 4, "c.d": {"f": 5}, "d": 0}
    assert d.merge(n).dict() == {"a": 1, "b": 2, "c": {"d": {"e": 4, "f": 5}, "e": 6}, "d": 0}
    d = NestedDict()
    d.c = {"b": {"d": 3, "e": {"f": 4}}}
    assert d.merge(m).dict() == {"c": {"b": {"d": 3, "e": {"f": 4}}, "d": {"f": 5}}, "b": {"c": 3, "d": 5}, "d": 0}
    d = NestedDict()
    assert d.merge(a={1: 1}, b={2: 2}, c={3: 3}).dict() == {"a": {1: 1}, "b": {2: 2}, "c": {3: 3}}
    assert d.merge(d.clone()).dict() == {"a": {1: 1}, "b": {2: 2}, "c": {3: 3}}
    d = NestedDict()
    d["a.b.c"] = {"d": 3, "e": {"f": 4}}
    assert d.merge(NestedDict({"a.b.c.d": 5, "a.b.c.h": 6}), overwrite=False).dict() == {
        "a": {"b": {"c": {"d": 3, "e": {"f": 4}, "h": 6}}}
    }


@pytest.mark.parametrize("overwrite, expected", [(True, 2), (False, 1)])
def test_merge_inherited_mapping_annotation(overwrite, expected):
    class Base(Config):
        data: Dict[int, Dict[str, int]]

    class Child(Base):
        pass

    config = Child(data={"1": {"updated": "1", "untouched": "3"}})
    data = config.data
    entry = data[1]

    config.merge(data={"1": {"updated": "2", "added": "4"}, "2": {"added": "5"}}, overwrite=overwrite)

    assert config.data is data
    assert data[1] is entry
    assert data == {1: {"updated": expected, "untouched": 3, "added": 4}, 2: {"added": 5}}
    config.validate()


@pytest.mark.parametrize("overwrite, expected", [(True, 5), (False, 1)])
@pytest.mark.parametrize("separator", [".", "/"])
def test_merge_dotted_inherited_mapping_annotation(overwrite, expected, separator):
    class Base(Config):
        data: Dict[int, Dict[str, int]]

    class Child(Base):
        pass

    config = Child(data={"1": {"updated": "1"}})
    config.setattr("separator", separator)
    data = config.data
    entry = data[1]
    config.merge(
        [
            (separator.join(("data", "1", "updated")), "3"),
            ("data", {"1": {"updated": "4", "literal.key": "6"}}),
            (separator.join(("data", "1")), {"updated": "5", "added": "7"}),
            (separator.join(("data", "2", "added")), "8"),
        ],
        overwrite=overwrite,
    )

    assert config.data is data
    assert data[1] is entry
    assert data == {1: {"updated": expected, "literal.key": 6, "added": 7}, 2: {"added": 8}}
    config.validate()


def test_merge_dotted_missing_mapping_field():
    class Base(Config):
        data: Dict[str, int]

    class Child(Base):
        pass

    config = Child().merge({"data.added": "2"})
    assert config.data == {"added": 2}
    config.validate()


@pytest.mark.parametrize("frozen_owner", ["group", "section"])
def test_merge_dotted_mapping_checks_owner_mutability(frozen_owner):
    class Section(Config):
        data: Dict[str, int]

    section = Section(data={"updated": 1})
    config = Config(group=Config(section=section))
    patch = {"group.section.data.updated": "2"}

    config.merge(patch)
    assert section.data == {"updated": 2}
    owner = config.group if frozen_owner == "group" else section
    owner.freeze(recursive=False)
    with pytest.raises(ValueError, match="frozen"):
        config.merge(patch)


@pytest.mark.parametrize("overwrite, expected", [(True, 2), (False, 1)])
def test_merge_dotted_property_uses_target_mapping_annotation(overwrite, expected):
    reads = []

    class Section(Config):
        data: Dict[int, int]

    class Settings(Config):
        @property
        def alias(self):
            reads.append("alias")
            return self.section

    config = Settings(section=Section(data={1: 1}))
    data = config.section.data
    config.merge({"alias.data.01": "2", "alias.data.02": "3"}, overwrite=overwrite)

    assert reads == ["alias", "alias"]
    assert config.section.data is data
    assert data == {1: expected, 2: 3}
    config.validate()

    config.section.freeze()
    with pytest.raises(ValueError, match="frozen"):
        config.merge({"alias.data.02": "4"})
    assert reads == ["alias", "alias", "alias"]
    assert data == {1: expected, 2: 3}


@pytest.mark.parametrize("wrapped", [False, True])
def test_merge_dotted_property_aliases_declared_mapping(wrapped):
    class Settings(Config):
        data: Dict[str, int]

        @property
        def alias(self):
            return self.data

    settings = Settings(data={"updated": 1})
    config = Config(section=Variable(settings)) if wrapped else settings
    key = "section.alias.updated" if wrapped else "alias.updated"
    data = settings.data
    config.merge({key: "2"})

    assert settings.data is data
    assert data == {"updated": 2}
    config.validate()


def test_merge_untyped_dotted_property_calls_getter_once():
    calls = []

    class Settings(Config):
        @property
        def alias(self):
            calls.append("alias")
            return self.section

        def set(self, name, value, convert_mapping=None):
            if name == "alias.updated":
                calls.append("set")
                value += 1
            return super().set(name, value, convert_mapping)

    config = Settings(section={"updated": 1})
    config.merge({"alias.updated": 2}, overwrite=False)

    assert calls == ["set", "alias"]
    assert config.section.updated == 3


def test_merge_boolean_mapping():
    class Base(Config):
        enabled: bool = False
        flags: Dict[str, bool] = {}

    class Child(Base):
        pass

    config = Child().merge(flags={"cache": "false", "log": "0", "run": "${enabled}", "save": "yes"}).boot()
    assert config.flags == {"cache": False, "log": False, "run": False, "save": True}


def test_merge_annotated_mapping_with_config_children():
    class Settings(Config):
        class Section(Config):
            updated: int = 1
            untouched: int = 2

        data: Dict[str, Section]

    config = Settings(data={"section": {"updated": "3", "untouched": "4"}})
    section = config.data["section"]

    config.merge(data={"section": {"updated": "5"}})

    assert config.data["section"] is section
    assert section.dict() == {"updated": 5, "untouched": 4}
    section.freeze()
    with pytest.raises(ValueError, match="frozen"):
        config.merge(data={"section": {"updated": "6"}})
    assert section.updated == 5


def test_dropnull():
    from chanfig.utils import Null

    d = NestedDict({"a.b": Null, "b.c.d": Null, "b.c.e.f": Null, "c.d.e.f": Null, "h.j": 1})
    assert d.dict() == {
        "a": {"b": Null},
        "b": {"c": {"d": Null, "e": {"f": Null}}},
        "c": {"d": {"e": {"f": Null}}},
        "h": {"j": 1},
    }
    assert d.dropnull().dict() == {"h": {"j": 1}}


def test_fallback():
    d = NestedDict({"n.d": 0.5, "n.a.d": 0.1, "n.b.l": 6})
    assert d.get("n.a.d", fallback=True) == 0.1
    assert d.get("n.b.d", fallback=True) == 0.5


def test_to_dict():
    d = NestedDict({"i.d": 1016, "f.n": "chang"})
    assert d.dict() == {"i": {"d": 1016}, "f": {"n": "chang"}}
    assert d.dict(flatten=True) == {"i.d": 1016, "f.n": "chang"}


class ConfigDict(NestedDict):
    def __init__(self):
        super().__init__()
        self.a = NestedDict()
        self.b = NestedDict({"a": self.a})
        self.c = Variable(NestedDict({"a": self.a}))
        self.d = NestedDict(a=self.a)


def test_affinty():
    config_dict = ConfigDict()
    assert id(config_dict.a) == id(config_dict.b.a) == id(config_dict.c.a) == id(config_dict.d.a)


def test_converting_context_manager():
    d = NestedDict(convert_mapping=False)
    with d.converting():
        d["a.b"] = {"c": 1}
    assert isinstance(d.a, NestedDict)
    assert d.a.b.c == 1


def test_setdefault_convert_mapping():
    d = NestedDict(convert_mapping=False)
    d.setdefault("x.y", {"z": 2}, convert_mapping=True)
    assert isinstance(d.x, NestedDict)
    assert d.x.y.z == 2


def test_pop_with_default_and_missing():
    d = NestedDict({"a.b": 1})
    assert d.pop("a.b") == 1
    assert d.pop("a.b", default=99) == 99
    with pytest.raises(KeyError):
        d.pop("a.b")


def test_delete_plain_dict_branch():
    d = NestedDict()
    d["plain"] = {"k": 1}
    del d["plain.k"]
    assert d.plain == {}
    del d["plain"]
    assert "plain" not in d


def test_pop_plain_dict_branch():
    d = NestedDict()
    d["plain"] = {"k": 1}
    assert d.pop("plain.k") == 1
    assert d.plain == {}


def test_contains_nested_path():
    d = NestedDict({"a.b": 1})
    assert "a.b" in d
    assert "a.c" not in d
    assert "a" in d


def test_difference_recursive_flag():
    d = NestedDict({"a.b": 1, "a.c": 2})
    other = {"a": {"b": 1, "c": 3}}
    assert d.difference(other).dict() == {"a": {"c": 3}}
    assert d.difference(other, recursive=False).dict() == {"a": {"b": 1, "c": 3}}


def test_intersect_recursive_flag():
    d = NestedDict({"a.b": 1, "a.c": 2})
    other = {"a": {"b": 1, "c": 3}}
    assert d.intersect(other).dict() == {"a": {"b": 1}}
    assert d.intersect(other, recursive=False).dict() == {}


def test_get_fallback_behavior():
    d = NestedDict({"n.d": 0.5, "n.a.d": 0.1})
    assert d.get("n.b.d", fallback=True) == 0.5
    # fallback only returns when a sibling exists on current level
    assert d.get("n.a.x", fallback=True) is None


def test_all_keys_values_items_nested():
    d = NestedDict({"a.b": 1, "a.c": 2})
    assert set(d.all_keys()) == {"a.b", "a.c"}
    assert sorted(d.all_values()) == [1, 2]
    assert ("a.b", 1) in set(d.all_items())


def test_set_errors_on_conflict():
    d = NestedDict({"f.n": "chang"})
    with pytest.raises(ValueError):
        d["f.n.e"] = "error"
    with pytest.raises(KeyError):
        d["f.n.e.a"] = "error"


def test_set_convert_mapping_true_flag():
    d = NestedDict(convert_mapping=False)
    d.set("x.y", {"z": 1}, convert_mapping=True)
    assert isinstance(d.x, NestedDict)
    assert d.x.y.z == 1


def test_set_error_on_non_mapping_parent():
    d = NestedDict({"a": "str"})
    with pytest.raises(ValueError):
        d.set("a.b", 1)
    with pytest.raises(KeyError):
        d.delete("a.b.c")


def test_pop_returns_default_when_missing_nested():
    d = NestedDict({"a.b": 1})
    default = NestedDict()
    assert d.pop("a.c", default=default) is default


def test_delete_missing_raises_on_intermediate():
    d = NestedDict({"a.b": 1})
    with pytest.raises(KeyError):
        d.delete("a.c.d")
