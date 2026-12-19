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

from copy import copy, deepcopy
from functools import partial
from io import StringIO
from typing import ClassVar

from pytest import mark, raises

from chanfig import Config, NestedDict, Variable


class DataConfig(Config):
    __test__ = False
    name: str
    max_length: int = 1024

    def post(self):
        self.name = self.name.lower()


class TestConfig(Config):
    __test__ = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        num_classes = Variable(10)
        self.name = "CHANfiG"
        self.seed = Variable(1016, help="random seed")
        data_factory = partial(DataConfig, name="CIFAR10")
        self.datasets = Config(default_factory=data_factory)
        self.datas = Config(default_factory=data_factory)
        self.datasets.a.num_classes = num_classes
        self.datasets.b.num_classes = num_classes
        self.network.name = "ResNet18"
        self.network.num_classes = num_classes
        self.checkpoint = None

    def post(self):
        self.name = self.name.lower()
        self.id = f"{self.name}_{self.seed}"

    @property
    def data(self):
        return next(iter(self.datas.values())) if self.datas else self.datas["default"]


def test_value():
    config = TestConfig()
    assert config.name == "CHANfiG"


def test_post():
    config = TestConfig()
    config.boot()
    assert config.name == "chanfig"
    assert config.id == "chanfig_1016"
    assert config.datasets.a.name == "cifar10"


def test_parse():
    config = TestConfig()
    config.parse(
        [
            "--name",
            "Test",
            "--seed",
            "1014",
            "--datas.a.root",
            "dataset/a",
            "--datas.a.feature_cols",
            "a",
            "b",
            "c",
            "--datas.b.root",
            "dataset/b",
            "--datas.b.label_cols",
            "d",
            "e",
            "f",
            "--checkpoint",
            "path/to/checkpoint.pth",
        ]
    )
    assert config.name == "test"
    assert config.id == "test_1014"
    assert config.checkpoint == "path/to/checkpoint.pth"
    assert config.data.name == "cifar10"
    assert config.datas.a.feature_cols == ["a", "b", "c"]
    assert config.datas.b.label_cols == ["d", "e", "f"]
    assert config.data.max_length == 1024


def test_nested():
    config = TestConfig()
    assert config.network.name == "ResNet18"
    config.network.nested.value = 1


def test_convert_mapping_default():
    config = Config()
    config["a"] = {"b": 1}
    assert isinstance(config.a, Config)
    assert config.a.b == 1


def test_convert_mapping_false():
    config = Config(convert_mapping=False)
    config["a"] = {"b": 1}
    assert isinstance(config.a, dict)
    with raises(AttributeError):
        _ = config.a.b


def test_convert_mapping_sequences():
    config = Config()
    config["seq"] = [{"x": 1}, {"y": 2}]
    assert all(isinstance(item, Config) for item in config.seq)
    assert config.seq[0].x == 1 and config.seq[1].y == 2

    config["tuple_seq"] = ({"a": 3}, {"b": 4})
    assert isinstance(config.tuple_seq, tuple)
    assert all(isinstance(item, Config) for item in config.tuple_seq)
    assert config.tuple_seq[0].a == 3 and config.tuple_seq[1].b == 4


def test_parse_boot_flag():
    class BootConfig(Config):
        def __init__(self):
            super().__init__()
            self.boot_called = 0

        def boot(self):
            self.boot_called += 1
            return super().boot()

    cfg = BootConfig()
    cfg.parse(["--a", "1"], boot=False)
    assert cfg.boot_called == 0
    cfg.parse(["--a", "2"])
    assert cfg.boot_called == 1


def test_locked_unlocked_restore_state():
    cfg = Config()
    with cfg.locked(), raises(ValueError):
        cfg["x"] = 1
    assert cfg.getattr("frozen") is False

    cfg.freeze()
    with cfg.unlocked():
        cfg["x"] = 1
        assert cfg.x == 1
    assert cfg.getattr("frozen") is True


def test_get_fallback_and_default_on_frozen():
    cfg = Config({"b": 0.5})
    cfg.freeze()
    assert cfg.get("missing.b", fallback=True) == 0.5
    assert cfg.get("missing", default=42) == 42


def test_contains():
    config = TestConfig()
    assert "name" in config
    assert "seed" in config
    assert "a.b.c" not in config
    assert "a.b" not in config


def test_variable():
    config = TestConfig()
    assert config.network.num_classes == 10
    config.network.num_classes += 1
    assert config.datasets.a.num_classes == 11


def test_fstring():
    config = TestConfig()
    assert f"seed{config.seed}" == "seed1016"


def test_load():
    config = TestConfig()
    config.name = "Test"
    config.datasets.a.num_classes = 12
    buffer = StringIO()
    config.dump(buffer, method="json")
    assert config == Config.load(buffer, method="json")
    assert config.name == "Test"
    assert config.network.name == "ResNet18"
    assert config.network.num_classes == 12
    assert config.datasets.a.num_classes == 12


def test_copy():
    config = TestConfig()
    assert config.copy() == copy(config)
    assert config.deepcopy() == deepcopy(config)


@mark.parametrize("copier", [copy, lambda config: config.copy()])
def test_copy_frozen_config_preserves_shared_values(copier):
    original = Config(value=1, payload=[1], child={"value": 2}).freeze()
    original.setattr("metadata", ["note"])

    result = copier(original)

    assert result is not original
    assert result.value == 1
    assert result.payload is original.payload
    assert result.child is original.child
    assert result.getattr("metadata") is original.getattr("metadata")
    assert result.getattr("frozen") is True
    with raises(ValueError):
        result.value = 2
    assert original.value == 1


@mark.parametrize("copier", [deepcopy, lambda config: config.deepcopy(), lambda config: config.clone()])
def test_deepcopy_frozen_config_preserves_aliases_and_cycles(copier):
    shared = [1]
    original = Config(convert_mapping=False)
    original.a = original.b = shared
    original.child = Config(value=2).freeze()
    original.self = original
    original.setattr("metadata", shared)
    original.freeze(recursive=False)

    result = copier(original)

    assert result is not original
    assert result.self is result
    assert result.a is result.b is result.getattr("metadata")
    assert result.a == [1]
    assert result.a is not shared
    assert result.child is not original.child
    assert result.child.getattr("frozen") is True
    assert result.getattr("frozen") is True
    with raises(ValueError):
        result.child.value = 3
    assert original.child.value == 2


def test_deepcopy_frozen_config_respects_supplied_memo():
    shared = [1]
    original = Config(convert_mapping=False)
    original.a = original.b = shared
    original.freeze()
    replacement = [2]
    result = original.deepcopy(memo={id(shared): replacement})
    assert result.a is result.b is replacement
    assert result.getattr("frozen") is True


@mark.parametrize("copier", [copy, deepcopy])
def test_copy_frozen_config_with_frozen_key(copier):
    original = Config({"frozen": "data", "value": 1}).freeze()
    result = copier(original)
    assert result["frozen"] == "data"
    assert result.getattr("frozen") is True
    with raises(ValueError):
        result.value = 2


@mark.parametrize(
    "operation",
    [
        lambda config: config.update({"value": 2}),
        lambda config: config.__ior__({"value": 2}),
        lambda config: config.popitem(),
        lambda config: config.clear(),
        lambda config: config.setdefault("new", 2),
    ],
)
def test_frozen_config_rejects_dict_mutations(operation):
    config = Config(value=1).freeze()
    with raises(ValueError):
        operation(config)
    assert dict(config) == {"value": 1}
    assert config.value == 1


@mark.parametrize(
    "operation",
    [
        lambda config: config.set("child.value", 2),
        lambda config: config.delete("child.value"),
        lambda config: config.pop("child.value"),
    ],
)
def test_nested_mutation_respects_child_freeze(operation):
    config = Config(child={"value": 1})
    config.child.freeze()
    with raises(ValueError):
        operation(config)
    assert config.child.value == 1


def test_class_attribute():
    config = TestConfig()
    config.datas.a.name = "CIFAR100"
    config.datas.b.name = "MNIST"
    assert config.datas.a.max_length == config.datas.b.max_length == 1024
    with raises(AttributeError):
        config.datas.a.getattr("max_length")


class Ancestor(Config):
    ancestor = 1


class Parent(Ancestor):
    parent = 2


class ConfigDict(Parent):
    child = 3

    def __init__(self):
        super().__init__()
        self.a = Config()
        self.b = Config({"a": self.a})
        self.c = Variable(Config({"a": self.a}))
        self.d = Config(a=self.a)


# Variable moved from TestConfigDict class to module level
config_dict = ConfigDict()


def test_affinty():
    assert id(config_dict.a) == id(config_dict.b.a) == id(config_dict.c.a) == id(config_dict.d.a)


def test_get_local_key_uses_current_separator():
    config = Config({"section": {"value": "nested"}})
    config.update({"section.value": "literal"})
    assert config["section.value"] == "nested"

    config.setattr("separator", "/")
    config[3] = "integer"
    config.freeze()
    assert config["section.value"] == "literal"
    assert config["section/value"] == "nested"
    assert config[3] == "integer"
    assert config.get(4, "default") == "default"


def test_get_local_key_keeps_subclass_lookup_hooks():
    class Custom(Config):
        def get(self, name, default=None, fallback=None):
            if name == "virtual":
                return "getter"
            return super().get(name, default, fallback)

        def __contains__(self, name):
            return name != "hidden" and super().__contains__(name)

    config = Custom(value=1)
    config.update({"hidden": "stored"})
    assert config["value"] == 1
    assert config["virtual"] == "getter"
    assert config.get("hidden", "default") == "default"
    config.freeze()
    with raises(KeyError):
        config["hidden"]
    assert dict.__getitem__(config, "hidden") == "stored"


def test_frozen_path_lookup_keeps_default_and_fallback():
    config = Config(leaf=3).freeze()
    config.setattr("separator", "/")
    assert config.get("missing/leaf", fallback=True) == 3
    assert config.get("missing/leaf", "default", fallback=False) == "default"
    with raises(KeyError):
        config["missing"]
    assert "missing" not in config


def test_local_key_keeps_get_hook_in_config_mro():
    class LocalLookup(NestedDict):
        def get(self, name, default=None, fallback=None):
            if name == "value":
                return "mixin"
            return super().get(name, default, fallback)

    class Custom(Config, LocalLookup):
        pass

    config = Custom(value=1)
    assert config["value"] == "mixin"
    assert config.get("value") == "mixin"


def test_frozen_nested_read_does_not_create_missing_value():
    config = Config(child={"value": 1})
    child = config.child.freeze()
    with raises(KeyError):
        config["child.missing"]
    assert "missing" not in child


def test_frozen_missing_does_not_call_default_factory():
    calls = []
    config = Config()
    config.setattr("default_factory", lambda: calls.append(True))
    config.freeze()
    with raises(KeyError):
        config.__missing__("missing")
    assert calls == []
    assert "missing" not in config


@mark.parametrize("kind", [Config, NestedDict])
def test_plain_lookup_preserves_values_matching_private_sentinels(kind):
    from chanfig.flat_dict import _MISSING
    from chanfig.nested_dict import _NOT_PLAIN

    config = kind()
    config["missing_sentinel"] = _MISSING
    config["path_sentinel"] = _NOT_PLAIN
    assert config["missing_sentinel"] is _MISSING
    assert config["path_sentinel"] is _NOT_PLAIN


@mark.parametrize("operation", [lambda c: c.set("value", 2), lambda c: c.delete("value"), lambda c: c.pop("value")])
def test_frozen_decorator_uses_mutation_hook(operation):
    class Guarded(Config):
        def _check_mutable(self):
            raise ValueError("custom guard")

    config = Guarded()
    dict.__setitem__(config, "value", 1)
    with raises(ValueError, match="custom guard"):
        operation(config)


class TestInheritedFields:
    def test_class_variables_are_shared_and_excluded_from_fields(self):
        class Base(Config):
            labels: ClassVar[list] = []
            marker: ClassVar = 42

        class Child(Base):
            count: int = 1

        config = Child()
        assert config.labels is Base.labels
        assert config.getattr("labels") is Base.labels
        assert config.marker == 42
        assert config.dict() == {"count": 1}

    def test_class_variable_can_override_an_inherited_field(self):
        class Base(Config):
            value: int = 1

        class ClassSetting(Base):
            value: ClassVar[str] = "2"

        class FieldAgain(ClassSetting):
            value: int

        assert Base().dict() == {"value": 1}
        assert ClassSetting().dict() == {}
        assert ClassSetting().value == "2"
        assert FieldAgain().dict() == {"value": 2}

    def test_nested_mapping(self):
        class Base(Config):
            data: DataConfig = DataConfig()

        class Child(Base):
            seed: int = 0

        config = Child(data={"max_length": "32"})
        assert isinstance(config.data, DataConfig)
        assert config.data.max_length == 32
        config.data = {"max_length": "64"}
        assert isinstance(config.data, DataConfig)
        assert config.data.max_length == 64

    def test_wrapped_field_validation(self):
        class Child(DataConfig):
            pass

        child = Child()
        child.max_length = "invalid"
        with raises(TypeError, match="max_length"):
            Config(data=Variable(child))

    def test_override_order(self):
        class Left(Config):
            value: int

        class Right(Config):
            value: str

        class Child(Left, Right):
            pass

        class Override(Child):
            value: float

        assert Child(value="3").value == 3
        assert Override(value="3.5").value == 3.5
        with raises(TypeError, match="value"):
            Child(value="invalid")

    def test_diamond_prefers_first_class_that_declares_field(self):
        class Root(Config):
            value: int

        class Left(Root):
            pass

        class Right(Root):
            value: str

        class Diamond(Left, Right):
            marker: int = 0

        assert Diamond(value=5).value == "5"

    def test_inherited_field_uses_declaring_namespace(self):
        class Base(Config):
            ValueType = int
            value: ValueType

        class Child(Base):
            ValueType = str

        assert Child(value="5").value == 5
