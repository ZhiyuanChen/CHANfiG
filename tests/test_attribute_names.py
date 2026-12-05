# Copyright (C) 2022-Present, DanLing Team
# SPDX-License-Identifier: Unlicense OR AGPL-3.0-or-later OR GPL-2.0-or-later OR BSD-4-Clause OR MIT OR Apache-2.0

import gc
import weakref

from chanfig import Config
from chanfig.flat_dict import method_names


def test_live_plain_mixin_descriptor_changes_take_effect():
    class Mixin:
        pass

    class Custom(Mixin, Config):
        pass

    config = Custom(value="mapping")
    assert config.value == "mapping"

    def get_value(self):
        return self.getattr("descriptor_value", "property")

    def set_value(self, value):
        self.setattr("descriptor_value", value)

    def delete_value(self):
        self.delattr("descriptor_value")

    Mixin.value = property(get_value, set_value, delete_value)
    assert config.value == "property"
    config.value = "changed"
    assert config.value == "changed"
    assert config["value"] == "mapping"
    del config.value
    assert config.value == "property"
    del Mixin.value
    assert config.value == "mapping"


def test_cache_keeps_live_classes_over_previous_capacity():
    classes = [type(f"Custom{i}", (Config,), {}) for i in range(300)]
    first = method_names(classes[0])
    for cls in classes:
        method_names(cls)
    assert method_names(classes[0]) is first


def test_attribute_cache_does_not_keep_temporary_class_alive():
    def create():
        cls = type("TemporaryConfig", (Config,), {})
        method_names(cls)
        return weakref.ref(cls)

    ref = create()
    gc.collect()
    assert ref() is None


def test_unhashable_class_uses_identity_for_cache():
    from chanfig.base import DictMeta

    class UnhashableMeta(DictMeta):
        __hash__ = None

        def __eq__(cls, other):
            return cls is other

    class Custom(Config, metaclass=UnhashableMeta):
        pass

    # Allocate directly: ABC instance checks elsewhere require hashable classes.
    config = dict.__new__(Custom)
    dict.__setitem__(config, "value", 1)
    assert config.value == 1
    Custom.value = property(lambda self: 2)
    assert config.value == 2
