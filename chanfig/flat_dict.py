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

# pylint: disable=C0302

from __future__ import annotations

from argparse import Namespace
from collections import Counter
from collections.abc import Callable, Container, Generator, Iterable, Mapping, MutableMapping, Sequence, Set
from contextlib import contextmanager, suppress
from copy import copy, deepcopy
from inspect import getattr_static
from io import IOBase
from json import dumps as json_dumps
from json import loads as json_loads
from os import PathLike
from os.path import splitext
from types import MemberDescriptorType
from typing import IO, Any, ClassVar
from warnings import warn
from weakref import ref

from lazy_imports import try_import
from typing_extensions import Self, get_origin
from yaml import dump as yaml_dump
from yaml import load as yaml_load

try:
    from tomllib import load as toml_load
    from tomllib import loads as toml_loads
except ImportError:
    from tomli import load as toml_load  # type: ignore[no-redef]
    from tomli import loads as toml_loads  # type: ignore[no-redef]

from .base import _ATTRIBUTE_NAMES, DictMeta
from .io import (
    JSON_EXTENSIONS,
    TOML_EXTENSIONS,
    YAML_EXTENSIONS,
    File,
    JsonEncoder,
    PathStr,
    YamlDumper,
    YamlLoader,
    toml_dumps,
)
from .utils import (
    Null,
    conform_annotation,
    find_circular_reference,
    find_placeholders,
    get_cached_annotations,
    honor_annotation,
    suggest_key,
    to_chanfig,
    to_dict,
)
from .variable import Variable

with try_import() as torch_import:
    from torch import Tensor as TorchTensor
    from torch import device as TorchDevice
    from torch import dtype as TorchDType


_MISSING = object()  # private sentinel for getattr fast path (distinct from Null)

# Instance settings whose names may also appear as mapping keys.
_INTERNAL_ATTRS = frozenset(
    {
        "indent",
        "separator",
        "convert_mapping",
        "fallback",
        "frozen",
        "parser",
        "default_factory",
    }
)


_METADATA_ATTR = "__chanfig_metadata__"


def _put_metadata(obj: FlatDict, name: str, value: Any) -> None:
    attrs = object.__getattribute__(obj, "__dict__")
    if name in _INTERNAL_ATTRS:
        attrs[name] = value
    else:
        attrs.setdefault(_METADATA_ATTR, {})[name] = value


def _copy_instance_attrs(obj: FlatDict) -> dict[str, Any]:
    attrs = object.__getattribute__(obj, "__dict__").copy()
    if _METADATA_ATTR in attrs:
        attrs[_METADATA_ATTR] = attrs[_METADATA_ATTR].copy()
    return attrs


def _inherit_instance_attrs(source: FlatDict, target: FlatDict) -> None:
    parent = _copy_instance_attrs(source)
    metadata = parent.pop(_METADATA_ATTR, None)
    attrs = object.__getattribute__(target, "__dict__")
    attrs.update(parent)
    if metadata:
        attrs.setdefault(_METADATA_ATTR, {}).update(metadata)


class _DynamicAttributeNames:
    """Resolve only the requested name when an MRO has mutable foreign bases."""

    def __init__(self, cls: type) -> None:
        self._owner = ref(cls)

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        if name in _INTERNAL_ATTRS:
            return True
        owner = self._owner()
        if owner is None:
            return False
        for base in owner.__mro__:
            namespace = vars(base)
            if name in namespace:
                value = namespace[name]
                return (
                    name.startswith("__")
                    or callable(value)
                    or isinstance(value, (classmethod, staticmethod))
                    or hasattr(type(value), "__get__")
                )
        return False


def method_names(cls: type) -> Container[str]:
    """Return names whose class attributes take precedence over mapping keys."""
    entry = _ATTRIBUTE_NAMES.get(id(cls))
    if entry is not None:
        return entry[1]
    # Plain mixins can change without going through DictMeta invalidation.
    cacheable = all(type(base) is DictMeta or base is object or base is dict for base in cls.__mro__)
    if not cacheable:
        result: Container[str] = _DynamicAttributeNames(cls)
    else:
        names: set[str] = set(_INTERNAL_ATTRS)
        seen: set[str] = set()
        for base in cls.__mro__:
            for name, value in vars(base).items():
                if name in seen:
                    continue
                seen.add(name)
                if (
                    name.startswith("__")
                    or callable(value)
                    or isinstance(value, (classmethod, staticmethod))
                    or hasattr(type(value), "__get__")
                ):
                    names.add(name)
        result = frozenset(names)
    key = id(cls)

    def discard(owner_ref):
        current = _ATTRIBUTE_NAMES.get(key)
        if current is not None and current[0] is owner_ref:
            _ATTRIBUTE_NAMES.pop(key, None)

    _ATTRIBUTE_NAMES[key] = (ref(cls, discard), result)
    return result


def class_annotations(cls: type) -> dict[str, Any]:
    """Resolve instance field types in MRO order and in their declaring namespaces."""
    result = cls.__dict__.get("_class_annotations_")
    if result is None:
        annotations: dict[str, Any] = {}
        for base in reversed(cls.__mro__):
            annotations.update(get_cached_annotations(base, copy=False))
        result = {
            name: annotation
            for name, annotation in annotations.items()
            if annotation is not ClassVar and get_origin(annotation) is not ClassVar
        }
        type.__setattr__(cls, "_class_annotations_", result)
    return result


def class_defaults(cls: type) -> dict[str, Any]:
    """Pre-compute {attr_name: default_value} for annotated class attrs.

    Computed once per class and stored as ``cls.class_defaults_``.
    """
    result = cls.__dict__.get("class_defaults_")
    if result is not None:
        return result
    fields = class_annotations(cls)
    defaults: dict[str, Any] = {}
    if fields:
        for klass in cls.__mro__:
            annos = get_cached_annotations(klass, copy=False)
            for k in annos:
                if k in fields and k not in defaults and k in klass.__dict__:
                    defaults[k] = klass.__dict__[k]
    type.__setattr__(cls, "class_defaults_", defaults)
    return defaults


def _new_flat_dict(cls: type):
    """Allocate storage without running subclass initialization."""
    return dict.__new__(cls)


def _restore_snapshot(obj: FlatDict, snapshot: tuple[dict[Any, Any], Any]) -> None:
    values, state = snapshot
    dict.update(obj, values)
    if state is not None:
        obj.__setstate__(state)


def _slot_descriptors(cls: type):
    for base in cls.__mro__:
        for name, descriptor in vars(base).items():
            if isinstance(descriptor, MemberDescriptorType):
                yield name, descriptor


def _populated_slots(obj: FlatDict, descriptors: Iterable[tuple[str, MemberDescriptorType]] | None = None):
    cls = type(obj)
    if descriptors is None:
        descriptors = _slot_descriptors(cls)
    for name, descriptor in descriptors:
        try:
            value = descriptor.__get__(obj, cls)
        except AttributeError:
            continue
        yield name, descriptor, value


def _set_item(obj: Mapping, key: Any, value: Any) -> None:
    if isinstance(obj, FlatDict):
        obj.set(key, value)
    else:
        obj[key] = value  # type: ignore[index]


class FlatDict(dict, metaclass=DictMeta):
    r"""
    `FlatDict` with attribute-style access.

    `FlatDict` inherits from built-in `dict`.

    It comes with many easy to use helper methods, such as `merge`, `sort`, `difference`, `intersect`.

    It also has full support for IO operations, such as `json` and `yaml`.

    Even better, `FlatDict` has pytorch support built-in.
    You can directly call `FlatDict.cpu()` or `FlatDict.to("cpu")` to move all `torch.Tensor` objects across devices.

    `FlatDict` works best with `Variable` objects.
    Simply call `flat_dict.a = Variable(1); flat_dict.b = flat_dict.a`, and their values will be synced.

    Even better, `FlatDict` support variable interpolation.
    Just set the value of one key to another key (surrounded by braces with $ at the begin, like ${xxx}),
    and calls `flat_dict.interpolate()`, `FlatDict` will interpolate their values and create `Variable` automatically.

    Attributes:
        indent: Indentation level in printing and dumping to json or yaml.

    Notes:
        `FlatDict` keeps configuration values in the mapping and instance attributes in `__dict__`.
        All internal attributes should be set and get through `flat_dict.setattr` and `flat_dict.getattr`.

        Although it is possible to override other internal methods, it is not recommended to do so.

        `__class__`, `__dict__`, and `getattr` are reserved and cannot be overridden in any manner.

    Examples:
        >>> d = FlatDict()
        >>> d.d = 1016
        >>> d['d']
        1016
        >>> d['i'] = 1016
        >>> d.i
        1016
        >>> d.a = Variable(1)
        >>> d.b = d.a
        >>> d.a, d.b
        (1, 1)
        >>> d.a += 1
        >>> d.a, d.b
        (2, 2)
        >>> d.a = 3
        >>> d.a, d.b
        (3, 3)
        >>> d.a = Variable('hello')
        >>> f"{d.a}, world!"
        'hello, world!'
        >>> d.a = d.a + ', world!'
        >>> d.b
        'hello, world!'
    """

    # pylint: disable=R0904

    indent = 2

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if len(args) == 1:
            arg = args[0]
            if isinstance(arg, (PathLike, str, bytes)):
                arg = self.load(arg)
            elif isinstance(arg, (Namespace,)):
                arg = vars(arg)
            args = (arg,)
        self.merge(*args, **kwargs)
        self._copy_class_attributes()

    def _copy_class_attributes(self) -> Self:
        r"""
        Copy annotated class attributes to the instance.
        """

        defaults = class_defaults(self.__class__)
        if defaults:
            attrs = {}
            for k, v in defaults.items():
                with suppress(Exception):
                    attrs[k] = deepcopy(v)
                    continue
                with suppress(Exception):
                    attrs[k] = copy(v)
                    continue
                attrs[k] = v
            self.merge(attrs, overwrite=False)
        return self

    def __post_init__(self, *args, **kwargs) -> None:
        pass

    def _instance_attrs(self) -> dict[str, Any]:
        """Return an independent instance and metadata namespace with shared values."""
        return _copy_instance_attrs(self)

    def __getattribute__(self, name: str) -> Any:
        value = dict.get(self, name, _MISSING)
        if value is not _MISSING:
            cls = type(self)
            entry = _ATTRIBUTE_NAMES.get(id(cls))
            names = entry[1] if entry is not None else method_names(cls)
            if name not in names:
                return value
        return object.__getattribute__(self, name)

    def __reduce__(self):
        # Pickle memoizes the new instance before restoring its state. Keep entries
        # in the snapshot so self-references work and writes do not revalidate values.
        snapshot = dict(dict.items(self)), self.__getstate__()
        return _new_flat_dict, (type(self),), snapshot, None, None, _restore_snapshot

    def __getstate__(self):
        """Return instance attributes and, when present, slot state."""
        cls = type(self)
        descriptors = tuple(_slot_descriptors(cls))
        counts = Counter(name for name, _ in descriptors)
        slots: dict[str | tuple[type, str], Any] = {}
        for name, descriptor, value in _populated_slots(self, descriptors):
            # Qualify shared or shadowed names even when another descriptor is unset.
            if counts[name] > 1 or getattr_static(cls, name, None) is not descriptor:
                slots[descriptor.__objclass__, name] = value
            else:
                slots[name] = value
        attrs = object.__getattribute__(self, "__dict__").copy()
        return (attrs, slots) if slots else attrs

    def __setstate__(self, state):
        """Restore instance attributes and slots in the current state format."""
        attrs, slots = state if isinstance(state, tuple) else (state, None)
        if attrs is not None:
            object.__getattribute__(self, "__dict__").update(attrs)
        if slots:
            for key, value in slots.items():
                if isinstance(key, tuple):
                    owner, name = key
                    vars(owner)[name].__set__(self, value)
                else:
                    object.__setattr__(self, key, value)

    def get(self, name: Any, default: Any = None) -> Any:
        r"""
        Get value from `FlatDict`.

        Raises:
            KeyError: If `FlatDict` does not contain `name` and `default` is not specified.
            TypeError: If `name` is not hashable.

        Examples:
            >>> d = FlatDict(d=1016)
            >>> d.get('d')
            1016
            >>> d['d']
            1016
            >>> d.d
            1016
            >>> d.get('d', None)
            1016
            >>> d.get('f', 2)
            2
            >>> d.get('f')
            >>> d.get('f', Null)
            Traceback (most recent call last):
            KeyError: 'f'
        """

        if name in self:
            return dict.__getitem__(self, name)
        if default is not Null:
            return default
        return self.__missing__(name)

    def __getitem__(self, name: Any) -> Any:
        if type(self).__getattribute__ is FlatDict.__getattribute__:
            # get is a method, so ordinary attribute resolution already finds the right binding.
            getter = object.__getattribute__(self, "get")
        else:
            getter = self.get
        return getter(name, default=Null)

    def __getattr__(self, name: Any) -> Any:
        # Fall back to a mapping key if a descriptor is unset, then to normal missing-key handling.
        if dict.__contains__(self, name):
            return dict.__getitem__(self, name)
        metadata = object.__getattribute__(self, "__dict__").get(_METADATA_ATTR)
        if metadata is not None and name in metadata:
            return metadata[name]
        try:
            return self.get(name, default=Null)
        except KeyError as exc:
            raise AttributeError(f"'{self.__class__.__name__}' object has no attribute {exc}") from None

    def set(self, name: Any, value: Any) -> None:
        r"""
        Set value of `FlatDict`.

        Args:
            name:
            value:

        Examples:
            >>> d = FlatDict()
            >>> d.set('d', 1016)
            >>> d.get('d')
            1016
            >>> d['n'] = 'chang'
            >>> d.n
            'chang'
            >>> d.n = 'liu'
            >>> d['n']
            'liu'
        """

        if name is Null:
            raise ValueError("name must not be null")

        if dict.__contains__(self, name):
            existing = dict.__getitem__(self, name)
            if isinstance(existing, Variable):
                existing.set(value)
                return

        annotation = class_annotations(type(self)).get(name, Any)
        if annotation is not Any:
            value = honor_annotation(value, annotation)

        dict.__setitem__(self, name, value)

    def __setitem__(self, name: Any, value: Any) -> None:
        self.set(name, value)

    def __setattr__(self, name: str, value: Any) -> None:
        if name not in method_names(type(self)):
            self.set(name, value)
            return
        descriptor = getattr_static(type(self), name, None)
        if name in _INTERNAL_ATTRS or name.startswith("__") or not hasattr(type(descriptor), "__set__"):
            raise AttributeError(f"Use item assignment for the configuration key {name!r}")
        self._check_mutable()
        object.__setattr__(self, name, value)

    def _check_mutable(self) -> None:
        """Let subclasses reject a mutation at its destination."""

    def update(self, *args: Any, **kwargs: Any) -> None:
        self._check_mutable()
        dict.update(self, *args, **kwargs)

    def __ior__(self, other: Any) -> Self:  # type: ignore[misc]
        self.update(other)
        return self

    def popitem(self) -> tuple[Any, Any]:
        self._check_mutable()
        return dict.popitem(self)

    def delete(self, name: Any) -> None:
        r"""
        Delete value from `FlatDict`.

        Args:
            name:

        Examples:
            >>> d = FlatDict(d=1016, n='chang')
            >>> d.d
            1016
            >>> d.n
            'chang'
            >>> d.delete('d')
            >>> d.d
            Traceback (most recent call last):
            AttributeError: 'FlatDict' object has no attribute 'd'
            >>> del d.n
            >>> d.n
            Traceback (most recent call last):
            AttributeError: 'FlatDict' object has no attribute 'n'
            >>> del d.f
            Traceback (most recent call last):
            AttributeError: 'FlatDict' object has no attribute 'f'
        """

        dict.__delitem__(self, name)

    def __delitem__(self, name: Any) -> None:
        return self.delete(name)

    def __delattr__(self, name: str) -> None:
        if name in method_names(type(self)):
            descriptor = getattr_static(type(self), name, None)
            if name in _INTERNAL_ATTRS or name.startswith("__") or not hasattr(type(descriptor), "__delete__"):
                raise AttributeError(f"Use item deletion for the configuration key {name!r}")
            self._check_mutable()
            object.__delattr__(self, name)
            return
        try:
            self.delete(name)
        except KeyError:
            raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{name}'") from None

    def clear(self) -> None:
        self._check_mutable()
        dict.clear(self)

    def __missing__(self, name: Any) -> Any:  # pylint: disable=R1710
        suggestion = self._suggest_key(name)
        message = f"{name!r}. Did you mean '{suggestion}'?" if suggestion else name
        raise KeyError(message)

    def _suggest_key(self, name: Any, cutoff: float = 0.75) -> str | None:
        return suggest_key(name, self.keys(), cutoff=cutoff)

    def validate(self) -> None:
        r"""
        Validate `FlatDict`.

        Raises:
            TypeError: If value is not of the type declared in class annotations.
            TypeError: If `Variable` has invalid type.
            ValueError: If `Variable` has invalid value.

        Examples:
            >>> d = FlatDict(d=Variable(1016, type=int), n=Variable('chang', validator=lambda x: x.islower()))
            >>> d = FlatDict(d=Variable(1016, type=str), n=Variable('chang', validator=lambda x: x.islower()))
            Traceback (most recent call last):
            TypeError: 'd' has invalid type. Value 1016 is not of type <class 'str'>.
            >>> d = FlatDict(d=Variable(1016, type=int), n=Variable('chang', validator=lambda x: x.isupper()))
            Traceback (most recent call last):
            ValueError: 'n' has invalid value. Value chang is not valid.
        """

        self._validate(self)

    @staticmethod
    def _validate(obj) -> None:
        if isinstance(obj, FlatDict):
            if not obj:
                return
            annos = class_annotations(obj.__class__)
            for name, value in obj.items():
                if name in annos and not conform_annotation(value, annos[name]):
                    raise TypeError(f"'{name}' has invalid type. Value {value!r} is not of type {annos[name]!r}.")
                if isinstance(value, Variable):
                    try:
                        value.validate()
                    except TypeError as exc:
                        raise TypeError(f"'{name}' has invalid type. {exc}") from None
                    except ValueError as exc:
                        raise ValueError(f"'{name}' has invalid value. {exc}") from None

    def getattr(self, name: str, default: Any = Null) -> Any:
        r"""
        Get attribute of `FlatDict`.

        Note that it won't retrieve value in `FlatDict`,

        Args:
            name:
            default:

        Returns:
            value: If `FlatDict` does not contain `name`, return `default`.

        Raises:
            AttributeError: If `FlatDict` does not contain `name` and `default` is not specified.

        Examples:
            >>> d = FlatDict(a=1)
            >>> d.get('a')
            1
            >>> d.getattr('a')
            Traceback (most recent call last):
            AttributeError: 'FlatDict' object has no attribute 'a'
            >>> d.getattr('b', 2)
            2
            >>> d.setattr('b', 3)
            >>> d.getattr('b')
            3
        """

        attrs = object.__getattribute__(self, "__dict__")
        # Internal settings use only instance metadata.
        if name in _INTERNAL_ATTRS:
            val = attrs.get(name, _MISSING)
            if val is not _MISSING:
                return val
            if default is not Null:
                return default
            raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{name}'") from None

        metadata = attrs.get(_METADATA_ATTR)
        if metadata is not None and name in metadata:
            return metadata[name]
        if name != _METADATA_ATTR and name in attrs:
            return attrs[name]
        owner = type(self)
        for cls in owner.__mro__:
            if name in cls.__dict__ and (
                name not in get_cached_annotations(cls, copy=False) or name not in class_annotations(owner)
            ):
                return cls.__dict__[name]
        if default is not Null:
            return default
        raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{name}'") from None

    def setattr(self, name: str, value: Any) -> None:
        r"""
        Set attribute of `FlatDict`.

        Note that it won't alter values in `FlatDict`.

        Args:
            name:
            value:

        Warns:
            RuntimeWarning: If name already exists in `FlatDict`.

        Examples:
            >>> d = FlatDict()
            >>> d.setattr('attr', 'value')
            >>> d.getattr('attr')
            'value'
            >>> d.set('d', 1016)
            >>> d.setattr('d', 1031)  # RuntimeWarning: d already exists in FlatDict.
            >>> d.get('d')
            1016
            >>> d.d
            1016
            >>> d.getattr('d')
            1031
        """

        if name not in _INTERNAL_ATTRS and dict.__contains__(self, name):
            warn(
                f"{name} already exists in {self.__class__.__name__}.\n"
                f"Users must call `{self.__class__.__name__}.getattr()` to retrieve conflicting attribute value.",
                RuntimeWarning,
                stacklevel=2,
            )
        _put_metadata(self, name, value)

    def delattr(self, name: str) -> None:
        r"""
        Delete attribute of `FlatDict`.

        Note that it won't delete values in `FlatDict`.

        Args:
            name:

        Examples:
            >>> d = FlatDict()
            >>> d.setattr('name', 'chang')
            >>> d.getattr('name')
            'chang'
            >>> d.delattr('name')
            >>> d.getattr('name')
            Traceback (most recent call last):
            AttributeError: 'FlatDict' object has no attribute 'name'
        """

        self.popattr(name)

    def hasattr(self, name: str) -> bool:
        r"""
        Determine if an attribute exists in `FlatDict`.

        Examples:
            >>> d = FlatDict()
            >>> d.setattr('name', 'chang')
            >>> d.hasattr('name')
            True
            >>> d.delattr('name')
            >>> d.hasattr('name')
            False
        """

        try:
            self.getattr(name)
        except AttributeError:
            return False
        return True

    def popattr(self, name: str, default: Any = Null) -> Any:
        r"""
        Pop attribute of `FlatDict`.

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> d.popattr('a')
            Traceback (most recent call last):
            AttributeError: 'FlatDict' object has no attribute 'a'
            >>> d.setattr('a', 1)
            >>> d.popattr('a')
            1
        """

        attrs = object.__getattribute__(self, "__dict__")
        metadata = attrs.get(_METADATA_ATTR)
        if metadata is not None and name in metadata:
            return metadata.pop(name)
        if name != _METADATA_ATTR and name in attrs:
            return attrs.pop(name)
        if default is not Null:
            return default
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")

    def dict(self, flatten: bool = False) -> Mapping | Sequence | Set:
        r"""
        Convert `FlatDict` to other `Mapping`.

        Args:
            flatten: Whether to flatten [`NestedDict`][chanfig.NestedDict].

        See Also:
            [`to_dict`][chanfig.utils.conversion.to_dict]: Implementation of `dict`.

        **Alias**:

        + `to_dict`

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> d.dict()
            {'a': 1, 'b': 2, 'c': 3}
        """

        return to_dict(self, flatten)

    def to_dict(self, flatten: bool = False) -> Mapping | Sequence | Set:
        r"""
        Alias of [`dict`][chanfig.FlatDict.dict].
        """

        return self.dict(flatten)

    def resolved(self, flatten: bool = False) -> Mapping | Sequence | Set:
        r"""
        Retrieve values with interpolation applied (placeholders resolved).

        This ignores placeholder restoration and returns the current in-memory values.
        """

        return self._resolved_export(self, flatten)

    @classmethod
    def _resolved_export(cls, obj: Any, flatten: bool = False) -> Mapping | Sequence | Set:
        from .variable import Variable  # local import to avoid cycle

        if flatten and isinstance(obj, FlatDict):
            return {k: cls._resolved_export(v, flatten) for k, v in obj.all_items()}
        if isinstance(obj, Mapping):
            return {k: cls._resolved_export(v, flatten) for k, v in obj.items()}
        if isinstance(obj, list):
            return [cls._resolved_export(v, flatten) for v in obj]
        if isinstance(obj, tuple):
            return tuple(cls._resolved_export(v, flatten) for v in obj)
        if isinstance(obj, set):
            try:
                return {cls._resolved_export(v, flatten) for v in obj}
            except TypeError:
                return tuple(cls._resolved_export(v, flatten) for v in obj)
        if isinstance(obj, Variable):
            return obj.value
        if hasattr(obj, "to_dict"):
            return obj.to_dict()
        return obj

    @classmethod
    def from_dict(cls, obj: Mapping | Sequence) -> Any:  # pylint: disable=R0911
        r"""
        Convert `Mapping` or `Sequence` to `FlatDict`.

        Examples:
            >>> FlatDict.from_dict({'a': 1, 'b': 2, 'c': 3})
            FlatDict(
              ('a'): 1
              ('b'): 2
              ('c'): 3
            )
            >>> FlatDict.from_dict([('a', 1), ('b', 2), ('c', 3)])
            FlatDict(
              ('a'): 1
              ('b'): 2
              ('c'): 3
            )
            >>> FlatDict.from_dict([{'a': 1}, {'b': 2}, {'c': 3}])
            [FlatDict(('a'): 1), FlatDict(('b'): 2), FlatDict(('c'): 3)]
            >>> FlatDict.from_dict({1, 2, 3})
            {1, 2, 3}
        """

        return to_chanfig(obj, cls)

    def sort(self, key: Callable | None = None, reverse: bool = False) -> Self:
        r"""
        Sort `FlatDict`.

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> d.sort().dict()
            {'a': 1, 'b': 2, 'c': 3}
            >>> d = FlatDict(b=2, c=3, a=1)
            >>> d.sort().dict()
            {'a': 1, 'b': 2, 'c': 3}
            >>> a = [1]
            >>> d = FlatDict(z=0, a=a)
            >>> a.append(2)
            >>> d.sort().dict()
            {'a': [1, 2], 'z': 0}
        """

        items = sorted(self.items(), key=key, reverse=reverse)
        self.clear()
        for k, v in items:  # pylint: disable=C0103
            self[k] = v
        return self

    def interpolate(self, interpolators: MutableMapping | None = None) -> Self:  # pylint: disable=R0912
        r"""
        Perform Variable interpolation.

        Variable interpolation allows you to set the value of one key to be the value of another key easily.

        Args:
            interpolators: Mapping contains values for interpolation. Defaults to `self`.

        Raises:
            ValueError: If value is not interpolatable.
            ValueError: If reference to itself.
            ValueError: If has circular reference.

        See Also:
            [Variable][`chanfig.Variable`]: Mutable wrapper of immutable objects.

        Examples:
            >>> d = FlatDict(a=1, b="${a}", c="${a}.${b}")
            >>> d.dict()
            {'a': 1, 'b': '${a}', 'c': '${a}.${b}'}
            >>> d = FlatDict(a=1, b="${a}", c="${a}.${b}")
            >>> d.interpolate().dict()
            {'a': 1, 'b': '${a}', 'c': '${a}.${b}'}
            >>> dict(d.interpolate())
            {'a': 1, 'b': 1, 'c': 1.1}
            >>> isinstance(d.a, Variable)
            True
            >>> d.a += 1
            >>> dict(d)
            {'a': 2, 'b': 2, 'c': 2.2}
            >>> d.a == d.b
            True
            >>> d.b == d.c
            False
            >>> d = FlatDict(a=1, b="${a}", c="${b}")
            >>> d.dict()
            {'a': 1, 'b': '${a}', 'c': '${b}'}
            >>> dict(d.interpolate())
            {'a': 1, 'b': 1, 'c': 1}
            >>> d.a += 1
            >>> dict(d)
            {'a': 2, 'b': 2, 'c': 2}
            >>> d = FlatDict(a=1, b="${b}", c="${b}")
            >>> d.interpolate().dict()
            Traceback (most recent call last):
            ValueError: Cannot interpolate b to itself.
            >>> d = FlatDict(a="${b}", b="${c}", c="${d}", d="${a}")
            >>> d.interpolate().dict()
            Traceback (most recent call last):
            ValueError: Circular reference found: a->b->c->d->a.
            >>> d = FlatDict(a=1, b="${a}", c="${d}")
            >>> d.interpolate().dict()
            Traceback (most recent call last):
            ValueError: d is not found in FlatDict(
              ('a'): 1
              ('b'): '${a}'
              ('c'): '${d}'
            ).
        """
        # pylint: disable=C0103

        interpolators = to_chanfig(interpolators) if interpolators is not None else self
        flat_lookup = {str(k): v for k, v in interpolators.all_items()}

        def has_lookup(name: str) -> bool:
            return name in flat_lookup

        def lookup(name: str, unwrap: bool = False):
            value = flat_lookup[name]
            if unwrap and isinstance(value, Variable):
                return value.value
            return value

        def set_lookup(name: str, value: Any):
            flat_lookup[name] = value
            self.set(name, value)

        placeholders: dict[Any, list[str]] = {}
        placeholder_entries: list[tuple[Any, Any, str, list[str]]] = []

        def collect(k: Any, v: Any, item_key: Any = Null) -> None:
            if isinstance(v, str) and "$" in v:
                value_names = self.find_placeholders(k, v)
                if value_names:
                    deps = placeholders.setdefault(k, [])
                    for dep in value_names:
                        if dep not in deps:
                            deps.append(dep)
                    placeholder_entries.append((k, item_key, v, value_names))

        for key, value in self.all_items():
            if isinstance(value, list):
                for index, v in enumerate(value):
                    collect(key, v, index)
            elif isinstance(value, Mapping):
                for subkey, v in value.items():
                    collect(key, v, subkey)
            else:
                collect(key, value, Null)
        circular_references = find_circular_reference(placeholders)
        if circular_references:
            raise ValueError(f"Circular reference found: {'->'.join(circular_references)}.")

        placeholder_names = {i for j in placeholders.values() for i in j}
        for name in list(placeholder_names.difference(placeholders.keys())):
            if not has_lookup(name):
                raise ValueError(f"{name} is not found in {interpolators}.")
            if not isinstance(lookup(name), Variable):
                value = lookup(name)
                set_lookup(name, Variable(value))

        def substitute(placeholder_str, value_names):
            if len(value_names) == 1 and placeholder_str == f"${{{value_names[0]}}}":
                replacement = lookup(value_names[0], unwrap=False)
                if isinstance(replacement, Variable):
                    return replacement.share(placeholder=placeholder_str)
                return replacement
            deps = [lookup(name, unwrap=False) if name in flat_lookup else None for name in value_names]

            def resolver():
                result = placeholder_str
                for name, dep in zip(value_names, deps):
                    token = "${" + name + "}"
                    if dep is None:
                        result = result.replace(token, token)
                        continue
                    resolved = dep.value if isinstance(dep, Variable) else dep
                    result = result.replace(token, str(resolved))
                return result

            return Variable(resolver=resolver, placeholder=placeholder_str)

        for key, item_key, placeholder_str, value_names in placeholder_entries:
            replacement = substitute(placeholder_str, value_names)
            if item_key is Null:
                self[key] = replacement
            elif isinstance(self[key], (list, Mapping)):
                self[key][item_key] = replacement
            else:
                self[key] = replacement
            flat_lookup[str(key)] = self[key]
        return self

    @staticmethod
    def find_placeholders(key, value, placeholders=None):
        placeholder = find_placeholders(value)
        if placeholder:
            for index, name in enumerate(placeholder):
                if name.startswith("."):
                    if isinstance(key, str):
                        placeholder[index] = key.rsplit(".", 1)[0] + name
                    else:
                        raise ValueError(f"Cannot resolve relative placeholder {name!r} for non-string key {key!r}.")
                if key == name:
                    raise ValueError(f"Cannot interpolate {key} to itself.")
            if placeholders is not None:
                placeholders[key] = placeholder
        return placeholder

    def merge(self, *args: Any, overwrite: bool = True, **kwargs: Any) -> Self:
        r"""
        Merge `other` into `FlatDict`.

        Args:
            *args: `Mapping` or `Sequence` to be merged.
            overwrite: Whether to overwrite existing values.
            **kwargs: `Mapping` to be merged.

        **Alias**:

        + `union`

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> n = {'b': 'b', 'c': 'c', 'd': 'd'}
            >>> d.merge(n).dict()
            {'a': 1, 'b': 'b', 'c': 'c', 'd': 'd'}
            >>> l = [('c', 3), ('d', 4)]
            >>> d.merge(l).dict()
            {'a': 1, 'b': 'b', 'c': 3, 'd': 4}
            >>> FlatDict(a=1, b=1, c=1).union(FlatDict(b='b', c='c', d='d')).dict()  # alias
            {'a': 1, 'b': 'b', 'c': 'c', 'd': 'd'}
            >>> d = FlatDict()
            >>> d.merge({1: 1, 2: 2, 3:3}).dict()
            {1: 1, 2: 2, 3: 3}
            >>> d.merge(d.clone()).dict()
            {1: 1, 2: 2, 3: 3}
            >>> d.merge({1:3, 2:1, 3: 2, 4: 4, 5: 5}, overwrite=False).dict()
            {1: 1, 2: 2, 3: 3, 4: 4, 5: 5}
        """

        if len(args) == 1:
            other = args[0]
            if isinstance(other, (PathLike, str, bytes)):
                other = self.load(other)
                warn(
                    "merge file is deprecated and maybe removed in a future release. Use `merge_from_file` instead.",
                    PendingDeprecationWarning,
                    stacklevel=2,
                )
            self._merge(self, other, overwrite=overwrite)
        elif len(args) > 1:
            self._merge(self, args, overwrite=overwrite)
        if kwargs:
            self._merge(self, kwargs, overwrite=overwrite)
        return self

    @staticmethod
    def _merge(this: Mapping, that: Iterable, overwrite: bool = True) -> Mapping:
        if not that:
            return this
        if isinstance(that, Mapping):
            that = that.items()
        for key, value in that:
            if key in this and isinstance(this[key], Mapping):
                if isinstance(value, Mapping):
                    FlatDict._merge(this[key], value, overwrite=overwrite)
                elif overwrite:
                    _set_item(this, key, value)
            elif overwrite or key not in this:
                _set_item(this, key, value)
        return this

    def union(self, *args: Any, **kwargs: Any) -> Self:
        r"""
        Alias of [`merge`][chanfig.FlatDict.merge].
        """
        return self.merge(*args, **kwargs)

    def merge_from_file(self, file: File, *args: Any, **kwargs: Any) -> Self:
        r"""
        Merge content of `file` into `FlatDict`.

        Args:
            file (File):
            *args: Passed to [`load`][chanfig.FlatDict.load].
            **kwargs: Passed to [`load`][chanfig.FlatDict.load].

        Examples:
            >>> d = FlatDict(a=1, b=1)
            >>> d.merge_from_file("tests/test.yaml").dict()
            {'a': 1, 'b': 2, 'c': 3}
        """

        return self.merge(self.load(file, *args, **kwargs))

    def intersect(self, other: Mapping | Iterable | PathStr) -> Self:
        r"""
        Intersection of `FlatDict` and `other`.

        Args:
            other (Mapping | Iterable | PathStr):

        **Alias**:

        + `inter`

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> n = {'b': 'b', 'c': 'c', 'd': 'd'}
            >>> d.intersect(n).dict()
            {}
            >>> l = [('c', 3), ('d', 4)]
            >>> d.intersect(l).dict()
            {'c': 3}
            >>> d.merge(l).intersect("tests/test.yaml").dict()
            {'a': 1, 'b': 2, 'c': 3}
            >>> d.intersect(1)
            Traceback (most recent call last):
            TypeError: `other=1` should be of type Mapping, Iterable or PathStr, but got <class 'int'>.
            >>> d.inter(FlatDict(b='b', c='c', d='d')).dict()  # alias
            {}
        """

        if isinstance(other, (PathLike, str, bytes)):
            other = self.load(other)
        if isinstance(other, (Mapping,)):
            other = other.items()
        if not isinstance(other, Iterable):
            raise TypeError(f"`other={other}` should be of type Mapping, Iterable or PathStr, but got {type(other)}.")
        return self.empty(**{key: value for key, value in other if key in self and self[key] == value})  # type: ignore

    def inter(self, other: Mapping | Iterable | PathStr, *args: Any, **kwargs: Any) -> Self:
        r"""
        Alias of [`intersect`][chanfig.FlatDict.intersect].
        """
        return self.intersect(other, *args, **kwargs)

    def difference(self, other: Mapping | Iterable | PathStr) -> Self:
        r"""
        Difference between `FlatDict` and `other`.

        Args:
            other:

        **Alias**:

        + `diff`

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> n = {'b': 'b', 'c': 'c', 'd': 'd'}
            >>> d.difference(n).dict()
            {'b': 'b', 'c': 'c', 'd': 'd'}
            >>> l = [('c', 3), ('d', 4)]
            >>> d.difference(l).dict()
            {'d': 4}
            >>> d.merge(l).difference("tests/test.yaml").dict()
            {}
            >>> d.difference(1)
            Traceback (most recent call last):
            TypeError: `other=1` should be of type Mapping, Iterable or PathStr, but got <class 'int'>.
            >>> FlatDict(a=1, b=1, c=1).diff(FlatDict(b='b', c='c', d='d')).dict()  # alias
            {'b': 'b', 'c': 'c', 'd': 'd'}
        """

        if isinstance(other, (PathLike, str, bytes)):
            other = self.load(other)
        if isinstance(other, (Mapping,)):
            other = other.items()
        if not isinstance(other, Iterable):
            raise TypeError(f"`other={other}` should be of type Mapping, Iterable or PathStr, but got {type(other)}.")
        return self.empty(
            **{key: value for key, value in other if key not in self or self[key] != value}  # type: ignore[misc]
        )

    def diff(self, other: Mapping | Iterable | PathStr, *args: Any, **kwargs: Any) -> Self:
        r"""
        Alias of [`difference`][chanfig.FlatDict.difference].
        """
        return self.difference(other, *args, **kwargs)

    def to(self, dest: str | TorchDevice | TorchDType, non_blocking: bool = True) -> Self:  # pragma: no cover
        r"""
        Convert values of `FlatDict` to target `dest`.

        Args:
            dest (str | torch.device | torch.dtype):

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> d.to(int)
            Traceback (most recent call last):
            TypeError: to() only support torch.dtype and torch.device, but got <class 'int'>.
        """

        # pylint: disable=C0103

        if isinstance(dest, (str, TorchDevice, TorchDType)):
            for k, v in self.all_items():
                if isinstance(v, TorchTensor):
                    self[k] = v.to(dest, non_blocking=non_blocking)
            return self

        raise TypeError(f"to() only support torch.dtype and torch.device, but got {dest}.")

    def cpu(self) -> Self:  # pragma: no cover
        r"""
        Move all tensors to cpu.

        Examples:
            >>> import torch
            >>> d = FlatDict(a=torch.tensor(1))
            >>> d.cpu().dict()  # doctest: +SKIP
            {'a': tensor(1, device='cpu')}
        """

        torch_import.check()
        return self.to(TorchDevice("cpu"))

    def gpu(self) -> Self:  # pragma: no cover
        r"""
        Move all tensors to gpu.

        **Alias**:

        + `cuda`

        Examples:
            >>> import torch
            >>> d = FlatDict(a=torch.tensor(1))
            >>> d.gpu().dict()  # doctest: +SKIP
            {'a': tensor(1, device='cuda:0')}
            >>> d.cuda().dict()  # alias  # doctest: +SKIP
            {'a': tensor(1, device='cuda:0')}
        """

        torch_import.check()
        return self.to(TorchDevice("cuda"))

    def cuda(self) -> Self:  # pragma: no cover
        r"""
        Alias of [`gpu`][chanfig.FlatDict.gpu].
        """
        torch_import.check()
        return self.gpu()

    def tpu(self) -> Self:  # pragma: no cover
        r"""
        Move all tensors to tpu.

        **Alias**:

        + `xla`

        Examples:
            >>> import torch
            >>> d = FlatDict(a=torch.tensor(1))
            >>> d.tpu().dict()  # doctest: +SKIP
            {'a': tensor(1, device='xla:0')}
            >>> d.xla().dict()  # alias  # doctest: +SKIP
            {'a': tensor(1, device='xla:0')}
        """

        return self.to(TorchDevice("xla"))

    def xla(self) -> Self:  # pragma: no cover
        r"""
        Alias of [`tpu`][chanfig.FlatDict.tpu].
        """
        torch_import.check()
        return self.tpu()

    def __copy__(self) -> Self:
        result = _new_flat_dict(type(self))
        dict.update(result, dict.items(self))
        object.__getattribute__(result, "__dict__").update(_copy_instance_attrs(self))
        for _, descriptor, value in _populated_slots(self):
            descriptor.__set__(result, value)
        return result

    def copy(self) -> Self:
        r"""
        Copy the mapping, instance attributes and slots, sharing their values.

        Subclasses with additional construction requirements can implement `__copy__`.

        Examples:
            >>> d = FlatDict(a=[])
            >>> d.setattr("name", "Chang")
            >>> c = d.copy()
            >>> c.dict()
            {'a': []}
            >>> d.a.append(1)
            >>> c.dict()
            {'a': [1]}
            >>> c.getattr("name")
            'Chang'
        """

        return copy(self)

    def __deepcopy__(self, memo: MutableMapping | None = None) -> Self:
        if memo is None:
            memo = {}
        if id(self) in memo:
            return memo[id(self)]

        result = _new_flat_dict(type(self))
        memo[id(self)] = result
        attrs = object.__getattribute__(self, "__dict__")
        object.__getattribute__(result, "__dict__").update(deepcopy(attrs, memo))  # type: ignore[arg-type]
        for _, descriptor, value in _populated_slots(self):
            descriptor.__set__(result, deepcopy(value, memo))  # type: ignore[arg-type]
        for key, value in dict.items(self):
            dict.__setitem__(result, deepcopy(key, memo), deepcopy(value, memo))  # type: ignore[arg-type]
        return result

    def deepcopy(self, memo: Mapping | None = None) -> Self:  # pylint: disable=W0613
        r"""
        Recursively copy the mapping, instance attributes and slots using one memo.

        Subclasses with additional construction requirements can implement `__deepcopy__`.

        **Alias**:

        + `clone`

        Examples:
            >>> d = FlatDict(a=[])
            >>> d.setattr("name", "Chang")
            >>> c = d.deepcopy()
            >>> c.dict()
            {'a': []}
            >>> d.a.append(1)
            >>> c.dict()
            {'a': []}
            >>> c.getattr("name")
            'Chang'
            >>> d == d.clone()  # alias
            True
        """

        return deepcopy(self, memo)  # type: ignore[arg-type]

    def clone(self, memo: Mapping | None = None) -> Self:
        r"""
        Alias of [`deepcopy`][chanfig.FlatDict.deepcopy].
        """
        return self.deepcopy(memo=memo)

    def save(  # pylint: disable=W1113
        self, file: File, method: str = None, *args: Any, **kwargs: Any  # type: ignore[assignment]
    ) -> None:
        r"""
        Save `FlatDict` to file.

        Raises:
            ValueError: If save to `IO` and `method` is not specified.
            TypeError: If save to unsupported extension.

        **Alias**:

        + `save`

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> d.save("tests/test.yaml")
            >>> d.save("test.conf")
            Traceback (most recent call last):
            TypeError: `file='test.conf'` should be in ('json',), ('yml', 'yaml') or ('toml',), but got conf.
            >>> with open("test.yaml", "w") as f:
            ...     d.save(f)
            Traceback (most recent call last):
            ValueError: `method` must be specified when saving to IO.
        """

        if method is None:
            if isinstance(file, (IOBase, IO)):
                raise ValueError("`method` must be specified when saving to IO.")
            method = splitext(file)[-1][1:]
        extension = method.lower()
        if extension in YAML_EXTENSIONS:
            return self.yaml(file=file, *args, **kwargs)  # type: ignore[misc]  # noqa: B026
        if extension in JSON_EXTENSIONS:
            return self.json(file=file, *args, **kwargs)  # type: ignore[misc]  # noqa: B026
        if extension in TOML_EXTENSIONS:
            return self.toml(file=file, *args, **kwargs)  # type: ignore[misc]  # noqa: B026
        raise TypeError(
            f"`file={file!r}` should be in {JSON_EXTENSIONS}, {YAML_EXTENSIONS} or {TOML_EXTENSIONS}, "
            f"but got {extension}."
        )

    def dump(  # pylint: disable=W1113
        self, file: File, method: str = None, *args: Any, **kwargs: Any  # type: ignore[assignment]
    ) -> None:
        r"""
        Alias of [`save`][chanfig.FlatDict.save].
        """
        return self.save(file, method, *args, **kwargs)

    @classmethod
    def load(  # pylint: disable=W1113
        cls, file: File, method: str = None, *args: Any, **kwargs: Any  # type: ignore[assignment]
    ) -> Self:
        """
        Load `FlatDict` from file.

        Args:
            file: File to load from.
            method: File type, should be in `JSON_EXTENSIONS`, `YAML_EXTENSIONS` or `TOML_EXTENSIONS`.

        Raises:
            ValueError: If load from `IO` and `method` is not specified.
            TypeError: If dump to unsupported extension.

        Examples:
            >>> d = FlatDict.load("tests/test.yaml")
            >>> d.dict()
            {'a': 1, 'b': 2, 'c': 3}
            >>> d.load("tests/test.conf")
            Traceback (most recent call last):
            TypeError: `file='tests/test.conf'` should be in ('json',), ('yml', 'yaml') or ('toml',), but got conf.
            >>> with open("tests/test.yaml") as f:
            ...     d.load(f)
            Traceback (most recent call last):
            ValueError: `method` must be specified when loading from IO.
        """

        if method is None:
            if isinstance(file, (IOBase, IO)):
                raise ValueError("`method` must be specified when loading from IO.")
            method = splitext(file)[-1][1:]
        extension = method.lower()
        if extension in JSON_EXTENSIONS:
            return cls.from_json(file, *args, **kwargs)
        if extension in YAML_EXTENSIONS:
            return cls.from_yaml(file, *args, **kwargs)
        if extension in TOML_EXTENSIONS:
            return cls.from_toml(file, *args, **kwargs)
        raise TypeError(
            f"`file={file!r}` should be in {JSON_EXTENSIONS}, {YAML_EXTENSIONS} or {TOML_EXTENSIONS}, "
            f"but got {extension}."
        )

    def json(self, file: File, *args: Any, **kwargs: Any) -> None:
        r"""
        Dump `FlatDict` to json file.

        This method internally calls `self.jsons()` to generate json string.
        You may overwrite `jsons` in case something is not json serializable.

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> d.json("tests/test.json")
        """

        with self.open(file, mode="w") as fp:  # pylint: disable=C0103
            fp.write(self.jsons(*args, **kwargs))

    @classmethod
    def from_json(cls, file: File, *args: Any, **kwargs: Any) -> Self:
        r"""
        Construct `FlatDict` from json file.

        This method internally calls `self.from_jsons()` to construct object from json string.
        You may overwrite `from_jsons` in case something is not json serializable.

        Examples:
            >>> d = FlatDict.from_json('tests/test.json')
            >>> d.dict()
            {'a': 1, 'b': 2, 'c': 3}
        """

        with cls.open(file) as fp:  # pylint: disable=C0103
            if isinstance(file, (IOBase, IO)):
                if hasattr(fp, "seek") and fp.seekable():
                    fp.seek(0)
                return cls.from_jsons(fp.read(), *args, **kwargs)
            return cls.from_jsons(fp.read(), *args, **kwargs)

    def jsons(self, *args: Any, **kwargs: Any) -> str:
        r"""
        Dump `FlatDict` to json string.

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> d.jsons()
            '{\n  "a": 1,\n  "b": 2,\n  "c": 3\n}'
        """

        kwargs.setdefault("cls", JsonEncoder)
        kwargs.setdefault("indent", self.getattr("indent", 2))
        return json_dumps(self.dict(), *args, **kwargs)

    @classmethod
    def from_jsons(cls, string: str, *args: Any, **kwargs: Any) -> Self:
        r"""
        Construct `FlatDict` from json string.

        Examples:
            >>> FlatDict.from_jsons('{\n  "a": 1,\n  "b": 2,\n  "c": 3\n}').dict()
            {'a': 1, 'b': 2, 'c': 3}
            >>> FlatDict.from_jsons('[["a", 1], ["b", 2], ["c", 3]]').dict()
            {'a': 1, 'b': 2, 'c': 3}
            >>> FlatDict.from_jsons('[{"a": 1}, {"b": 2}, {"c": 3}]')
            [FlatDict(('a'): 1), FlatDict(('b'): 2), FlatDict(('c'): 3)]
        """

        return cls.from_dict(json_loads(string, *args, **kwargs))

    def yaml(self, file: File, *args: Any, **kwargs: Any) -> None:
        r"""
        Dump `FlatDict` to yaml file.

        This method internally calls `self.yamls()` to generate yaml string.
        You may overwrite `yamls` in case something is not yaml serializable.

        Examples:
            >>> d = FlatDict(a=1, b=2, c=3)
            >>> d.yaml("tests/test.yaml")
        """

        with self.open(file, mode="w") as fp:  # pylint: disable=C0103
            self.yamls(fp, *args, **kwargs)

    @classmethod
    def from_yaml(cls, file: File, *args: Any, **kwargs: Any) -> Self:
        r"""
        Construct `FlatDict` from yaml file.

        This method internally calls `self.from_yamls()` to construct object from yaml string.
        You may overwrite `from_yamls` in case something is not yaml serializable.

        Examples:
            >>> FlatDict.from_yaml('tests/test.yaml').dict()
            {'a': 1, 'b': 2, 'c': 3}
        """

        kwargs.setdefault("Loader", YamlLoader)
        with cls.open(file) as fp:  # pylint: disable=C0103
            if isinstance(file, (IOBase, IO)):
                if hasattr(fp, "seek") and fp.seekable():
                    fp.seek(0)
                return cls.from_yamls(fp.read(), *args, **kwargs)
            content = yaml_load(fp, *args, **kwargs)
            return cls.from_dict(content)

    @classmethod
    def from_yamls(cls, string: str, *args: Any, **kwargs: Any) -> Self:
        r"""
        Construct `FlatDict` from yaml string.

        Examples:
            >>> FlatDict.from_yamls('a: 1\nb: 2\nc: 3\n').dict()
            {'a': 1, 'b': 2, 'c': 3}
            >>> FlatDict.from_yamls('- - a\n  - 1\n- - b\n  - 2\n- - c\n  - 3\n').dict()
            {'a': 1, 'b': 2, 'c': 3}
            >>> FlatDict.from_yamls('- a: 1\n- b: 2\n- c: 3\n')
            [FlatDict(('a'): 1), FlatDict(('b'): 2), FlatDict(('c'): 3)]
        """

        kwargs.setdefault("Loader", YamlLoader)
        return cls.from_dict(yaml_load(string, *args, **kwargs))

    def yamls(self, *args: Any, **kwargs: Any) -> str:
        r"""
        Dump `FlatDict` to yaml string.

        Examples:
            >>> FlatDict(a=1, b=2, c=3).yamls()
            'a: 1\nb: 2\nc: 3\n'
        """

        kwargs.setdefault("Dumper", YamlDumper)
        kwargs.setdefault("indent", self.getattr("indent", 2))
        return yaml_dump(self.dict(), *args, **kwargs)

    def toml(self, file: File, *args: Any, **kwargs: Any) -> None:
        r"""
        Dump `FlatDict` to toml file.

        This method internally calls `self.tomls()` to generate toml string.
        You may overwrite `tomls` in case something is not toml serializable.
        """

        with self.open(file, mode="w") as fp:  # pylint: disable=C0103
            fp.write(self.tomls(*args, **kwargs))

    def tomls(self, *args: Any, **kwargs: Any) -> str:
        r"""
        Dump `FlatDict` to toml string.
        """

        return toml_dumps(self.dict(), *args, **kwargs)

    @classmethod
    def from_toml(cls, file: File, *args: Any, **kwargs: Any) -> Self:
        r"""
        Construct `FlatDict` from toml file.

        This method internally calls `self.from_tomls()` to construct object from toml string.
        You may overwrite `from_tomls` in case something is not toml serializable.

        Examples:
            >>> FlatDict.from_toml('tests/test.toml').dict()
            {'a': 1, 'b': 2, 'c': 3}
        """

        with cls.open(file, mode="rb") as fp:  # pylint: disable=C0103
            if isinstance(file, (IOBase, IO)):
                if hasattr(fp, "seek") and fp.seekable():
                    fp.seek(0)
                return cls.from_tomls(fp.read(), *args, **kwargs)
            content = toml_load(fp, *args, **kwargs)
            return cls.from_dict(content)

    @classmethod
    def from_tomls(cls, string: str, *args: Any, **kwargs: Any) -> Self:
        r"""
        Construct `FlatDict` from toml string.

        Examples:
            >>> FlatDict.from_tomls('a = 1\nb = 2\nc = 3\n').dict()
            {'a': 1, 'b': 2, 'c': 3}
        """

        if isinstance(string, bytes):
            string = string.decode()
        return cls.from_dict(toml_loads(string, *args, **kwargs))

    @staticmethod
    @contextmanager
    def open(
        file: File, mode: str = "r", encoding: str | None = None, **kwargs: Any
    ) -> Generator[IOBase | IO, Any, Any]:
        r"""
        Open file IO from file path or IO.

        This methods extends the ability of built-in `open` by allowing it to accept an `IOBase` object.

        Args:
            file: File path or IO.
            mode: File mode.
                Defaults to "r".
            encoding: File encoding.
                Defaults to None.
            **kwargs: Any
                Additional keyword arguments passed to `open`.
                Defaults to {}.

        Yields:
            (Generator[IOBase | IO, Any, Any]):

        Examples:
            >>> with FlatDict.open("tests/test.yaml") as fp:
            ...     print(fp.read())
            a: 1
            b: 2
            c: 3
            <BLANKLINE>
            >>> io = open("tests/test.yaml")
            >>> with FlatDict.open(io) as fp:
            ...     print(fp.read())
            a: 1
            b: 2
            c: 3
            <BLANKLINE>
            >>> with FlatDict.open(123, mode="w") as fp:
            ...     print(fp.read())
            Traceback (most recent call last):
            TypeError: expected str, bytes, os.PathLike, IO or IOBase, not int
        """

        if isinstance(file, (IOBase, IO)):
            yield file
        elif isinstance(file, (PathLike, str, bytes)):
            try:
                file = open(file, mode=mode, encoding=encoding, **kwargs)  # type: ignore[call-overload] # noqa: SIM115
                yield file  # type: ignore[misc]
            finally:
                with suppress(Exception):
                    file.close()  # type: ignore[union-attr]
        else:
            raise TypeError(f"expected str, bytes, os.PathLike, IO or IOBase, not {type(file).__name__}")

    @classmethod
    def empty(cls, *args: Any, **kwargs: Any) -> Self:
        r"""
        Initialise an empty `FlatDict`.

        This method is helpful when you inheriting `FlatDict` with default values defined in `__init__()`.
        As use `type(self)()` in this case would copy all the default values, which might not be desired.

        This method will preserve everything in `FlatDict.__class__.__dict__`.

        See Also:
            [`empty_like`][chanfig.FlatDict.empty_like]

        Examples:
            >>> d = FlatDict(a=[])
            >>> c = d.empty()
            >>> c.dict()
            {}
        """

        empty = cls.__new__(cls)
        empty.merge(*args, **kwargs)  # pylint: disable=W0212
        return empty

    def empty_like(self, *args: Any, **kwargs: Any) -> Self:
        r"""
        Initialise an empty copy of `FlatDict`.

        This method will preserve everything in `FlatDict.__class__.__dict__` and `FlatDict.__dict__`.

        For example, `property`s are saved in `__dict__`, they will keep their original reference after calling this
        method.

        See Also:
            [`empty`][chanfig.FlatDict.empty]

        Examples:
            >>> d = FlatDict(a=[])
            >>> d.setattr("name", "Chang")
            >>> c = d.empty_like()
            >>> c.dict()
            {}
            >>> c.getattr("name")
            'Chang'
        """

        empty = self.empty(*args, **kwargs)
        _inherit_instance_attrs(self, empty)
        return empty

    def all_keys(self) -> Generator:
        r"""
        Equivalent to `keys`.

        This method is provided solely to make methods work on both `FlatDict` and `NestedDict`.

        See Also:
            [`all_keys`][chanfig.NestedDict.all_keys]
        """
        yield from self.keys()

    def all_values(self) -> Generator:
        r"""
        Equivalent to `values`.

        This method is provided solely to make methods work on both `FlatDict` and `NestedDict`.

        See Also:
            [`all_values`][chanfig.NestedDict.all_values]
        """
        yield from self.values()

    def all_items(self) -> Generator:
        r"""
        Equivalent to `items`.

        This method is provided solely to make methods work on both `FlatDict` and `NestedDict`.

        See Also:
            [`all_items`][chanfig.NestedDict.all_items]
        """
        yield from self.items()

    def dropnull(self) -> Self:
        r"""
        Drop key-value pairs with `Null` value.

        **Alias**:

        + `dropna`

        Examples:
            >>> d = FlatDict(a=Null, b=Null, c=3)
            >>> d.dict()
            {'a': Null, 'b': Null, 'c': 3}
            >>> d.dropnull().dict()
            {'c': 3}
            >>> d.dropna().dict()  # alias
            {'c': 3}
        """

        return self.empty({k: v for k, v in self.all_items() if v is not Null})

    def dropna(self) -> Self:
        r"""
        Alias of [`dropnull`][chanfig.FlatDict.dropnull].
        """
        return self.dropnull()

    def extra_repr(self) -> str:  # pylint: disable=C0116
        return ""

    def __repr__(self) -> str:
        extra_lines = []
        extra_repr = self.extra_repr()
        # empty string will be split into list ['']
        if extra_repr:
            extra_lines = extra_repr.split("\n")
        child_lines = []
        for key, value in self.items():
            key_repr = repr(key)
            value_repr = repr(value)
            value_repr = self._add_indent(value_repr)
            child_lines.append(f"({key_repr}): {value_repr}")
            # child_lines.append(f"{key_repr}: {value_repr}")
        lines = extra_lines + child_lines

        main_repr = self.__class__.__name__ + "("
        if lines:
            # simple one-liner info, which most builtin Modules will use
            if len(extra_lines) == 1 and not child_lines:
                main_repr += extra_lines[0]
            elif len(child_lines) == 1 and not extra_lines and len(child_lines[0]) < 10:
                main_repr += child_lines[0]
            else:
                main_repr += "\n  " + "\n  ".join(lines) + "\n"

        main_repr += ")"
        return main_repr

    def _add_indent(self, text: str) -> str:
        lines = text.split("\n")
        # don't do anything for single-line stuff
        if len(lines) == 1:
            return text
        first = lines.pop(0)
        lines = [(self.getattr("indent", 2) * " ") + line for line in lines]
        text = "\n".join(lines)
        text = first + "\n" + text
        return text

    def __hash__(self):
        return hash(frozenset(self.items()))

    # ipython
    def _ipython_display_(self):  # pragma: no cover
        return repr(self)

    # ipython
    def _ipython_canary_method_should_not_exist_(self):  # pragma: no cover
        return None

    # rich
    def aihwerij235234ljsdnp34ksodfipwoe234234jlskjdf(self):  # pragma: no cover
        return None

    def __rich__(self):  # pragma: no cover
        return self.__repr__()
