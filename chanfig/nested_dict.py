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

from collections import deque
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial, wraps
from os import PathLike
from typing import Any

from typing_extensions import Self, get_args, get_origin

try:
    from functools import cached_property  # pylint: disable=C0412
except ImportError:
    try:
        from backports.cached_property import cached_property  # type: ignore[no-redef]
    except ImportError:
        cached_property = property  # type: ignore[misc, assignment] # pylint: disable=C0103

from .default_dict import DefaultDict
from .flat_dict import _MISSING, FlatDict, _set_item, class_annotations
from .io import PathStr
from .utils import NULL, Null, apply, apply_, honor_annotation, suggest_key
from .variable import Variable

_NOT_PLAIN = object()


@dataclass
class _DottedMerge:
    target: Mapping | None
    key: str
    overwrite: bool


_DOTTED_MERGE: ContextVar[_DottedMerge | None] = ContextVar("_DOTTED_MERGE", default=None)


def _plain_lookup(obj: NestedDict, name: Any, separator: str) -> Any:
    """Return a plain-key value or a sentinel for absence or the general path."""
    if type(name) is str and separator not in name and type(obj).__contains__ is NestedDict.__contains__:
        return dict.get(obj, name, _MISSING)
    return _NOT_PLAIN


def _mapping_types(annotation: Any) -> tuple[Any, Any] | None:
    if annotation is not Any:
        origin = get_origin(annotation)
        if isinstance(origin, type) and issubclass(origin, Mapping):
            args = get_args(annotation)
            if len(args) == 2:
                return args
    return None


def _mapping_annotation_for_alias(owner: FlatDict, child: Mapping) -> Any:
    """Find the annotation if the alias returns a mapping stored in a declared field."""
    annotation = Any
    mapping_types = None
    for name, candidate in class_annotations(type(owner)).items():
        if dict.get(owner, name, _MISSING) is not child:
            continue
        candidate_types = _mapping_types(candidate)
        if candidate_types is None:
            continue
        if mapping_types is not None and mapping_types != candidate_types:
            return Any
        annotation, mapping_types = candidate, candidate_types
    return annotation


def _merge_annotated_path(
    current: Mapping,
    path: list[str],
    value: Any,
    overwrite: bool,
    property_values: dict[tuple[int, str], deque[Any]] | None = None,
) -> bool | None:
    """Merge a typed path, or return None to defer property resolution to the setter."""
    root = current
    owner_id = id(current)
    owners: list[FlatDict] = []
    annotation: Any = Any
    mapping_types = None
    typed_path = False
    for index, part in enumerate(path[:-1]):
        key_type, value_type = mapping_types or (Any, Any)
        key = honor_annotation(part, key_type) if key_type is not Any else part
        field_type = value_type
        if isinstance(current, FlatDict):
            field_type = class_annotations(type(current)).get(key, value_type)
        field_mapping_types = _mapping_types(field_type)
        typed_path = typed_path or field_mapping_types is not None
        if isinstance(key, str) and isinstance(getattr(type(current), key, None), (property, cached_property)):
            if property_values is None:
                return None
            child = getattr(current, key)
            property_values.setdefault((owner_id, key), deque()).append(child)
            if (
                field_mapping_types is None
                and isinstance(current, FlatDict)
                and not isinstance(current, Variable)
                and isinstance(child, Mapping)
            ):
                field_type = _mapping_annotation_for_alias(current, child)
                field_mapping_types = _mapping_types(field_type)
                typed_path = typed_path or field_mapping_types is not None
        elif key in current:
            child = current[key]
        elif typed_path:
            start = index + 1
            for remaining in reversed(path[start:]):
                value = {remaining: value}
            leaf = part
            break
        else:
            return False
        owner_id = id(child)
        if isinstance(child, Variable) and child.wrap_type:
            if property_values is None:
                return None
            child = child.value
        if not isinstance(child, Mapping):
            return False
        current, annotation, mapping_types = child, field_type, field_mapping_types
        if isinstance(current, FlatDict) and current is not root:
            owners.append(current)
    else:
        if not typed_path:
            return False
        leaf = path[-1]
    for owner in owners:
        if owner is not current:
            owner._check_mutable()
    NestedDict._merge(current, ((leaf, value),), overwrite, annotation)
    return True


def _set_dotted_merge_item(obj: Mapping, key: str, value: Any, *, overwrite: bool) -> None:
    # Keep subclass setters in the call chain before resolving any descriptors.
    merge = _DottedMerge(obj, key, overwrite)
    token = _DOTTED_MERGE.set(merge)
    try:
        _set_item(obj, key, value)
    finally:
        merge.target = None
        _DOTTED_MERGE.reset(token)


class NestedDict(DefaultDict):  # pylint: disable=E1136
    r"""
    `NestedDict` further extends `DefaultDict` object by introducing a nested structure with `separator`.
    By default, `separator` is `.`, but it could be modified in subclass or by calling `dict.setattr('separator', S)`.

    `d = NestedDict({"a.b.c": 1})` is equivalent to `d = NestedDict({"a": {"b": {"c": 1}}})`,
    and you can access members either by `d["a.b.c"]` or more simply by `d.a.b.c`.

    This behaviour allows you to pass keyword arguments to other functions as easy as `func1(**d.func1)`.

    Since `NestedDict` inherits from `DefaultDict`, it also supports `default_factory`.
    With `default_factory`, you can assign `d.a.b.c = 1` without assign `d.a = NestedDict()` in the first place.
    Note that the constructor of `NestedDict` is different from `DefaultDict`, `default_factory` is not a positional
    argument, and must be set in a keyword argument.

    `NestedDict` also introduce `all_keys`, `all_values`, `all_items` methods to get all keys, values, items
    respectively in the nested structure.

    Attributes:
        convert_mapping: bool = False
            If `True`, all new values with type of `Mapping` will be converted to `default_factory`.
            If `default_factory` is `Null`, will create an empty instance via `self.empty` as `default_factory`.
        separator: str = "."
            separator for nested structure.

    Notes:
        When `convert_mapping` specified, all new values with type of `Mapping` will be converted to `default_factory`.
        If `default_factory` is `Null`, will create an empty instance via `self.empty` as `default_factory`.

        `convert_mapping` is automatically applied to arguments during initialisation.

    Examples:
        >>> NestedDict({"f.n": "chang"})
        NestedDict(
          ('f'): NestedDict(
            ('n'): 'chang'
          )
        )
        >>> NestedDict({"i.d": [{'c': 1016}, {'k': 1031}]})
        NestedDict(
          ('i'): NestedDict(
            ('d'): [NestedDict(
              ('c'): 1016
            ), NestedDict(
              ('k'): 1031
            )]
          )
        )
        >>> d = NestedDict({"f.n": "chang"}, default_factory=NestedDict)
        >>> d.i.d = 1016
        >>> d['i.d']
        1016
        >>> d.i.d
        1016
        >>> d.dict()
        {'f': {'n': 'chang'}, 'i': {'d': 1016}}
    """

    convert_mapping = False
    separator = "."
    fallback = False

    def __init__(
        self,
        *args: Any,
        default_factory: Callable | NULL = Null,
        convert_mapping: bool | None = None,
        fallback: bool | None = None,
        **kwargs: Any,
    ) -> None:
        # Set these BEFORE super().__init__() so that merge() can
        # propagate them to child dicts created during construction.
        if convert_mapping is not None:
            self.setattr("convert_mapping", convert_mapping)
        if fallback is not None:
            self.setattr("fallback", fallback)
        super().__init__(default_factory, *args, **kwargs)

    def _suggest_key(self, name: Any, cutoff: float = 0.75) -> str | None:
        with suppress(Exception):
            return suggest_key(name, self.all_keys(), cutoff=cutoff)
        return super()._suggest_key(name, cutoff=cutoff)

    def all_keys(self) -> Generator:
        r"""
        Get all keys of `NestedDict`.

        Examples:
            >>> d = NestedDict({'a': 1, 'b': {'c': 2, 'd': 3}})
            >>> list(d.all_keys())
            ['a', 'b.c', 'b.d']
        """

        separator = self.getattr("separator", ".")

        @wraps(self.all_keys)
        def all_keys(self, prefix=Null):
            for key, value in self.items():
                if prefix is not Null:
                    key = str(prefix) + str(separator) + str(key)
                if isinstance(value, NestedDict):
                    yield from all_keys(value, key)
                else:
                    yield key

        return all_keys(self)

    def all_values(self) -> Generator:
        r"""
        Get all values of `NestedDict`.

        Examples:
            >>> d = NestedDict({'a': 1, 'b': {'c': 2, 'd': 3}})
            >>> list(d.all_values())
            [1, 2, 3]
        """

        for value in self.values():
            if isinstance(value, NestedDict):
                yield from value.all_values()
            else:
                yield value

    def all_items(self) -> Generator:
        r"""
        Get all items of `NestedDict`.

        Examples:
            >>> d = NestedDict({'a': 1, 'b': {'c': 2, 'd': 3}})
            >>> list(d.all_items())
            [('a', 1), ('b.c', 2), ('b.d', 3)]
        """

        separator = self.getattr("separator", ".")

        @wraps(self.all_items)
        def all_items(self, prefix=Null):
            for key, value in self.items():
                if prefix is not Null:
                    key = str(prefix) + str(separator) + str(key)
                if isinstance(value, NestedDict):
                    yield from all_items(value, key)
                else:
                    yield key, value

        return all_items(self)

    def apply(self, func: Callable, *args: Any, **kwargs: Any) -> Self:
        r"""
        Recursively apply a function to `NestedDict` and its children.

        Note:
            This method is meant for non-in-place modification of `obj`, for example, [`to`][chanfig.NestedDict.to].

        Args:
            func (Callable):

        See Also:
            [`apply_`][chanfig.NestedDict.apply_]: Apply an in-place operation.
            [`apply`][chanfig.utils.apply.apply]: Implementation of `apply`.

        Examples:
            >>> def func(d):
            ...     if isinstance(d, NestedDict):
            ...         d.t = 1
            >>> d = NestedDict()
            >>> d.a = NestedDict()
            >>> d.b = [NestedDict(),]
            >>> d.c = (NestedDict(),)
            >>> d.d = {NestedDict(),}
            >>> d.apply(func).dict()
            {'a': {}, 'b': [{}], 'c': ({},), 'd': ({},)}
        """

        return apply(self, func, *args, **kwargs)

    def apply_(self, func: Callable, *args: Any, **kwargs: Any) -> Self:
        r"""
        Recursively apply a function to `NestedDict` and its children.

        Note:
            This method is meant for in-place modification of `obj`, for example, [`freeze`][chanfig.Config.freeze].

        Args:
            func (Callable):

        See Also:
            [`apply`][chanfig.NestedDict.apply]: Apply a non-in-place operation.
            [`apply_`][chanfig.utils.apply.apply_]: Implementation of `apply_` method.

        Examples:
            >>> def func(d):
            ...     if isinstance(d, NestedDict):
            ...         d.t = 1
            >>> d = NestedDict()
            >>> d.a = NestedDict()
            >>> d.b = [NestedDict(),]
            >>> d.c = (NestedDict(),)
            >>> d.d = {NestedDict(),}
            >>> d.apply_(func).dict()
            {'a': {'t': 1}, 'b': [{'t': 1}], 'c': ({'t': 1},), 'd': ({'t': 1},), 't': 1}
        """

        apply_(self, func, *args, **kwargs)
        return self

    def _split_path(self, name: Any) -> tuple[list[str] | None, Any]:
        separator = self.getattr("separator", ".")
        parts = name.split(separator) if isinstance(name, str) else None
        if parts and len(parts) > 1:
            return parts, parts[-1]
        if parts:
            return parts, parts[0]
        return None, name

    def _resolve_target(
        self,
        name: Any,
        *,
        create_missing: bool = False,
        resolve_properties: bool = False,
        track_fallback: bool = False,
        strict_existing: bool = False,
        property_values: dict[tuple[int, str], deque[Any]] | None = None,
    ) -> tuple[Any, Any, Any, Any]:
        parts, leaf = NestedDict._split_path(self, name)
        if not parts or len(parts) <= 1:
            return self, leaf, Null, Null

        current: Any = self
        fallback_value: Any = Null
        default_factory = (self.getattr("default_factory", None) or self.empty) if create_missing else None
        for part in parts[:-1]:
            if track_fallback and isinstance(current, Mapping) and leaf in current:
                try:
                    fallback_value = current.get(leaf)
                except Exception:  # pragma: no cover - defensive
                    fallback_value = current[leaf]

            if resolve_properties and isinstance(getattr(current.__class__, part, None), (property, cached_property)):
                resolved = property_values.get((id(current), part)) if property_values is not None else None
                current = resolved.popleft() if resolved else getattr(current, part)
            elif strict_existing:
                if not isinstance(current, Mapping) or part not in current:
                    return current, leaf, part, fallback_value
                current = current[part]
            elif create_missing and isinstance(current, Mapping) and part not in current:
                assert default_factory is not None
                if isinstance(current, FlatDict):
                    current._check_mutable()
                current = (
                    current.__missing__(part, default_factory())  # type: ignore[attr-defined]
                    if hasattr(current, "__missing__")
                    else default_factory()
                )
            else:
                try:
                    current = current[part]
                except (KeyError, AttributeError, TypeError):
                    return current, leaf, part, fallback_value

            if create_missing and isinstance(current, NestedDict):
                default_factory = current.__dict__.get("default_factory") or self.empty
        return current, leaf, Null, fallback_value

    def get(self, name: Any, default: Any = None, fallback: bool | None = None) -> Any:
        r"""
        Get value from `NestedDict`.

        Note that `default` has higher priority than `default_factory`.

        Raises:
            KeyError: If `NestedDict` does not contain `name` and `default`/`default_factory` is not specified.
            TypeError: If `name` is not hashable.

        Examples:
            >>> d = NestedDict({"i.d": 1016}, default_factory=NestedDict)
            >>> d.get('i.d')
            1016
            >>> d['i.d']
            1016
            >>> d.i.d
            1016
            >>> d.get('i.d', None)
            1016
            >>> d.get('f', 2)
            2
            >>> d.get('a.b', None)
            >>> d.f
            NestedDict(<class 'chanfig.nested_dict.NestedDict'>, )
            >>> del d.f
            >>> d = NestedDict({"i.d": 1016})
            >>> d.e
            Traceback (most recent call last):
            AttributeError: 'NestedDict' object has no attribute 'e'
            >>> d.e = {}
            >>> d.get('e.f', Null)
            Traceback (most recent call last):
            KeyError: 'f'
            >>> d.get('e.f')
            >>> d.get('e.f', 1)
            1
            >>> d.e.f
            Traceback (most recent call last):
            AttributeError: 'dict' object has no attribute 'f'
        """

        setting = self.getattr
        separator = setting("separator", ".")
        value = _plain_lookup(self, name, separator)
        if value is not _NOT_PLAIN:
            if value is not _MISSING or dict.__contains__(self, name):
                return value
            if default is not Null:
                return default
            return self.__missing__(name)

        if fallback is None:
            fallback = setting("fallback", False)
        if not fallback and isinstance(name, str) and separator not in name:
            return FlatDict.get(self, name, default)

        target, key, missing_part, fallback_value = NestedDict._resolve_target(self, name, track_fallback=fallback)
        if missing_part is not Null:
            if fallback and fallback_value is not Null:
                return fallback_value
            if default is not Null:
                return default
            raise KeyError(missing_part) from None

        if (fallback and fallback_value is not Null) and (not isinstance(target, Iterable) or key not in target):
            return fallback_value

        if not isinstance(target, NestedDict):
            if isinstance(target, Mapping):
                if key not in target and default is not Null:
                    return default
                return target[key]
            raise KeyError(key)
        return FlatDict.get(target, key, default)

    def set(  # pylint: disable=W0221
        self,
        name: Any,
        value: Any,
        convert_mapping: bool | None = None,
    ) -> None:
        r"""
        Set value of `NestedDict`.

        Args:
            name:
            value:
            convert_mapping: Whether to convert `Mapping` to `NestedDict`.
                Defaults to self.convert_mapping.

        Examples:
            >>> d = NestedDict(default_factory=NestedDict)
            >>> d.set('i.d', 1016)
            >>> d.get('i.d')
            1016
            >>> d.dict()
            {'i': {'d': 1016}}
            >>> d['f.n'] = 'chang'
            >>> d.f.n
            'chang'
            >>> d.n.l = 'liu'
            >>> d['n.l']
            'liu'
            >>> d['f.n.e'] = "error"
            Traceback (most recent call last):
            ValueError: Cannot set `f.n.e` to `error`, as `f.n=chang`.
            >>> d['f.n.e.a'] = "error"
            Traceback (most recent call last):
            KeyError: 'e'
            >>> d.f.n.e.a = "error"
            Traceback (most recent call last):
            AttributeError: 'str' object has no attribute 'e'
            >>> d.setattr('convert_mapping', True)
            >>> d.a.b = {'c': {'d': 1}, 'e.f' : 2}
            >>> d.a.b.c.d
            1
            >>> d['c.d'] = {'c': {'d': 1}, 'e.f' : 2}
            >>> d.c.d['e.f']
            2
            >>> d.setattr('convert_mapping', False)
            >>> d.set('e.f', {'c': {'d': 1}, 'e.f' : 2}, convert_mapping=True)
            >>> d['e.f']['c.d']
            1
        """
        full_name = name
        separator = self.getattr("separator", ".")
        if convert_mapping is None:
            convert_mapping = self.getattr("convert_mapping", False)

        # Fast path: simple key (no separator) — skip _resolve_target entirely.
        # Safe when no convert_mapping, or when value is not a container type
        # that could hold Mappings needing conversion.
        if (
            isinstance(name, str)
            and separator not in name
            and (not convert_mapping or not isinstance(value, (Mapping, list, tuple, set)))
        ):
            return FlatDict.set(self, name, value)

        property_values: dict[tuple[int, str], deque[Any]] | None = None
        merge = _DOTTED_MERGE.get()
        if merge is not None and merge.target is self and merge.key == name:
            property_values = {}
            if _merge_annotated_path(self, merge.key.split(separator), value, merge.overwrite, property_values):
                return
        target, key, missing_part, _ = NestedDict._resolve_target(
            self, name, create_missing=True, resolve_properties=True, property_values=property_values
        )
        if missing_part is not Null:
            raise KeyError(missing_part) from None

        if isinstance(target, FlatDict):
            target._check_mutable()
        default_factory = self.getattr("default_factory", None) or self.empty
        if isinstance(target, NestedDict):
            default_factory = target.getattr("default_factory", None) or self.empty

        if (
            convert_mapping
            and not isinstance(value, default_factory if isinstance(default_factory, type) else type(target))
            and not isinstance(value, Variable)
        ):
            if isinstance(value, Mapping):
                try:
                    value = default_factory(**value)
                except TypeError:
                    value = default_factory(value)
            if isinstance(value, list):
                value = [default_factory(v) if isinstance(v, Mapping) else v for v in value]
            if isinstance(value, tuple):
                value = tuple(default_factory(v) if isinstance(v, Mapping) else v for v in value)
            if isinstance(value, set):
                value = {default_factory(v) if isinstance(v, Mapping) else v for v in list(value)}
        if isinstance(target, NestedDict):
            FlatDict.set(target, key, value)
        elif isinstance(target, dict):
            dict.__setitem__(target, key, value)
        else:
            path = separator.join(full_name.split(separator)[:-1]) if isinstance(full_name, str) else full_name
            raise ValueError(f"Cannot set `{full_name}` to `{value}`, as `{path}={target}`.")

    def delete(self, name: Any) -> None:
        r"""
        Delete value from `NestedDict`.

        Args:
            name:

        Examples:
            >>> d = NestedDict({"i.d": 1016, "f.n": "chang"})
            >>> d.i.d
            1016
            >>> d.f.n
            'chang'
            >>> d.delete('i.d')
            >>> d.dict()
            {'i': {}, 'f': {'n': 'chang'}}
            >>> d.i.d
            Traceback (most recent call last):
            AttributeError: 'NestedDict' object has no attribute 'd'
            >>> del d.f.n
            >>> d.dict()
            {'i': {}, 'f': {}}
            >>> d.f.n
            Traceback (most recent call last):
            AttributeError: 'NestedDict' object has no attribute 'n'
            >>> del d.e
            Traceback (most recent call last):
            AttributeError: 'NestedDict' object has no attribute 'e'
            >>> del d['f.n']
            Traceback (most recent call last):
            KeyError: 'n'
            >>> d.e = {'a': {'b': 1}}
            >>> del d['e.a.b']
        """

        # Fast path: simple key (no separator)
        separator = self.getattr("separator", ".")
        if isinstance(name, str) and separator not in name:
            return FlatDict.delete(self, name)

        target, key, missing_part, _ = NestedDict._resolve_target(self, name, strict_existing=True)
        if missing_part is not Null:
            raise KeyError(missing_part) from None

        if not isinstance(target, NestedDict):
            del target[key]
            return
        target._check_mutable()
        dict.__delitem__(target, key)

    def pop(self, name: Any, default: Any = Null) -> Any:
        r"""
        Pop value from `NestedDict`.

        Examples:
            >>> d = NestedDict({"i.d": 1016, "f.n": "chang", "n.a.b.c": 1}, default_factory=NestedDict)
            >>> d.pop('i.d')
            1016
            >>> d.pop('i.d', True)
            True
            >>> d.pop('i.d')
            Traceback (most recent call last):
            KeyError: 'd'
            >>> d.pop('e')
            Traceback (most recent call last):
            KeyError: 'e'
            >>> d.pop('e.f')
            Traceback (most recent call last):
            KeyError: 'f'
        """

        # Fast path: simple key (no separator)
        separator = self.getattr("separator", ".")
        if isinstance(name, str) and separator not in name:
            key: Any = name
            return dict.pop(self, key) if default is Null else dict.pop(self, key, default)

        target, key, missing_part, _ = NestedDict._resolve_target(self, name)
        if missing_part is not Null:
            raise KeyError(missing_part) from None
        if not isinstance(target, dict) or key not in target:
            if default is not Null:
                return default
            raise KeyError(key)
        if isinstance(target, FlatDict):
            target._check_mutable()
        return dict.pop(target, key)

    def setdefault(  # type: ignore[override]  # pylint: disable=R0912,W0221
        self,
        name: Any,
        value: Any,
        convert_mapping: bool | None = None,
    ) -> Any:
        r"""
        Set default value for `NestedDict`.

        Args:
            name:
            value:
            convert_mapping: Whether to convert `Mapping` to `NestedDict`.
                Defaults to `self.getattr("convert_mapping", False)`.

        Examples:
            >>> d = NestedDict({"i.d": 1016, "f.n": "chang", "n.a.b.c": 1})
            >>> d.setdefault("d.i", 1031)
            1031
            >>> d.setdefault("i.d", "chang")
            1016
            >>> d.setdefault("f.n", 1016)
            'chang'
            >>> d.setdefault("n.a.b.d", 2)
            2
        """
        full_name = name
        separator = self.getattr("separator", ".")
        if convert_mapping is None:
            convert_mapping = self.getattr("convert_mapping", False)
        target, key, missing_part, _ = NestedDict._resolve_target(
            self, name, create_missing=True, resolve_properties=True
        )
        if missing_part is not Null:
            raise KeyError(missing_part) from None

        if isinstance(target, NestedDict) and key in target:
            return FlatDict.get(target, key)
        if isinstance(target, Mapping) and key in target:
            return target[key]

        if isinstance(target, FlatDict):
            target._check_mutable()
        default_factory = self.getattr("default_factory", None) or self.empty
        if isinstance(target, NestedDict):
            default_factory = target.getattr("default_factory", None) or self.empty

        if (
            convert_mapping
            and isinstance(value, Mapping)
            and not isinstance(value, default_factory if isinstance(default_factory, type) else type(target))
            and not isinstance(value, Variable)
        ):
            try:
                value = default_factory(**value)
            except TypeError:
                value = default_factory(value)
        if isinstance(target, NestedDict):
            FlatDict.set(target, key, value)
        elif isinstance(target, dict):
            dict.__setitem__(target, key, value)
        else:
            path = separator.join(full_name.split(separator)[:-1]) if isinstance(full_name, str) else full_name
            raise ValueError(f"Cannot set `{full_name}` to `{value}`, as `{path}={target}`.")
        return value

    def validate(self) -> None:
        r"""
        Validate `NestedDict`.

        Raises:
            TypeError: If `Variable` has invalid type.
            ValueError: If `Variable` has invalid value.

        Examples:
            >>> d = NestedDict({"i.d": Variable(1016, type=int, validator=lambda x: x > 0)})
            >>> d = NestedDict({"i.d": Variable(1016, type=str, validator=lambda x: x > 0)})
            Traceback (most recent call last):
            TypeError: 'd' has invalid type. Value 1016 is not of type <class 'str'>.
            >>> d = NestedDict({"i.d": Variable(-1, type=int, validator=lambda x: x > 0)})
            Traceback (most recent call last):
            ValueError: 'd' has invalid value. Value -1 is not valid.
        """

        self.apply_(self._validate)

    def sort(self, key: Callable | None = None, reverse: bool = False, recursive: bool = True) -> Self:
        r"""
        Sort `NestedDict`.

        Args:
            recursive (bool): Whether to apply `sort` recursively.

        Examples:
            >>> l = [1]
            >>> d = NestedDict({"a": 1, "b": {"c": 2, "d": 3}, "b.e.f": l})
            >>> d.sort().dict()
            {'a': 1, 'b': {'c': 2, 'd': 3, 'e': {'f': [1]}}}
            >>> d = NestedDict({"b.e.f": l, "b.d": 3, "a": 1, "b.c": 2})
            >>> d.sort().dict()
            {'a': 1, 'b': {'c': 2, 'd': 3, 'e': {'f': [1]}}}
            >>> d = NestedDict({"b.e.f": l, "b.d": 3, "a": 1, "b.c": 2})
            >>> d.sort(recursive=False).dict()
            {'a': 1, 'b': {'e': {'f': [1]}, 'd': 3, 'c': 2}}
            >>> l.append(2)
            >>> d.b.e.f
            [1]
        """

        if recursive:
            for value in self.values():
                if isinstance(value, FlatDict):
                    value.sort(key=key, reverse=reverse)
        return super().sort(key=key, reverse=reverse)

    @staticmethod
    def _merge(this: Mapping, that: Iterable, overwrite: bool = True, annotation: Any = Any) -> Mapping:
        """Merge into existing mappings and carry their declared types to individual entries."""
        if not that:
            return this
        if isinstance(this, FlatDict):
            this._check_mutable()
        if isinstance(that, Mapping):
            that = that.items()
        key_type, value_type = _mapping_types(annotation) or (Any, Any)
        annotations = {}
        is_nested = isinstance(this, NestedDict)
        with this.converting() if is_nested else nullcontext():  # type: ignore[attr-defined]
            # Pre-compute per-merge constants to avoid repeated lookups
            if is_nested:
                separator = this.__dict__.get("separator", ".")
                convert_mapping = this.__dict__.get("convert_mapping", False)
                annotations = class_annotations(type(this))
            for key, value in that:
                if key_type is not Any:
                    key = honor_annotation(key, key_type)
                set_item = _set_item
                if is_nested and isinstance(key, str) and separator in key:
                    merged = _merge_annotated_path(this, key.split(separator), value, overwrite)
                    if merged:
                        continue
                    if merged is None:
                        set_item = partial(_set_dotted_merge_item, overwrite=overwrite)
                existing = this[key] if key in this else _MISSING
                if isinstance(existing, Mapping):
                    if isinstance(value, Mapping):
                        # Converting a partial Config here would also add its defaults.
                        NestedDict._merge(existing, value, overwrite, annotations.get(key, value_type))
                    elif overwrite:
                        if value_type is not Any and key not in annotations:
                            value = honor_annotation(value, value_type)
                        set_item(this, key, value)
                    continue
                elif isinstance(key, str) and isinstance(
                    getattr(this.__class__, key, None), (property, cached_property)
                ):
                    if isinstance(getattr(this, key, None), FlatDict):
                        getattr(this, key).merge(value, overwrite=overwrite)
                    else:
                        set_item(this, key, value)
                    continue
                elif not overwrite and existing is not _MISSING:
                    continue
                # Inline FlatDict.set for simple keys and values that don't need mapping conversion.
                if (
                    is_nested
                    and isinstance(key, str)
                    and separator not in key
                    and (not convert_mapping or not isinstance(value, (Mapping, list, tuple, set)))
                ):
                    existing = dict.get(this, key, _MISSING)  # type: ignore[call-overload]
                    if isinstance(existing, Variable):
                        existing.set(value)
                        continue
                    field_type = annotations.get(key, value_type)
                    if field_type is not Any:
                        value = honor_annotation(value, field_type)
                    dict.__setitem__(this, key, value)  # type: ignore[index]
                else:
                    if value_type is not Any and key not in annotations:
                        value = honor_annotation(value, value_type)
                    set_item(this, key, value)
        return this

    def intersect(self, other: Mapping | Iterable | PathStr, recursive: bool = True) -> Self:  # pylint: disable=W0221
        r"""
        Intersection of `NestedDict` and `other`.

        Args:
            other (Mapping | Iterable | PathStr):
            recursive (bool):

        Examples:
            >>> d = NestedDict({'a': 1, 'b.c': 2, 'b.d': 3, 'c.d.e': 4, 'c.d.f': 5, 'c.e': 6})
            >>> n = {'b': {'c': 3, 'd': 5}, 'c.d.e': 4, 'c.d': {'f': 5}, 'd': 0}
            >>> d.intersect(n).dict()
            {'c': {'d': {'e': 4, 'f': 5}}}
            >>> d.intersect("tests/test.yaml").dict()
            {'a': 1}
            >>> d.intersect(n, recursive=False).dict()
            {}
            >>> l = [('a', 1), ('d', 4)]
            >>> d.intersect(l).dict()
            {'a': 1}
            >>> d.intersect(1)
            Traceback (most recent call last):
            TypeError: `other=1` should be of type Mapping, Iterable or PathStr, but got <class 'int'>.
        """

        if isinstance(other, (PathLike, str, bytes)):
            other = self.load(other)
        if isinstance(other, (Mapping,)):
            other = self.empty(other).items()
        if not isinstance(other, Iterable):
            raise TypeError(f"`other={other}` should be of type Mapping, Iterable or PathStr, but got {type(other)}.")
        return self.empty(self._intersect(self, other, recursive))

    @staticmethod
    def _intersect(this: NestedDict, that: Iterable, recursive: bool = True) -> Mapping:
        result: NestedDict = NestedDict()
        for key, value in that:
            if key in this:
                if isinstance(this[key], NestedDict) and isinstance(value, Mapping) and recursive:
                    intersects = this[key].intersect(value)
                    if intersects:
                        result[key] = intersects
                elif this[key] == value:
                    result[key] = value
        return result

    def difference(  # pylint: disable=W0221, C0103
        self, other: Mapping | Iterable | PathStr, recursive: bool = True
    ) -> Self:
        r"""
        Difference between `NestedDict` and `other`.

        Args:
            other (Mapping | Iterable | PathStr):
            recursive (bool):

        Examples:
            >>> d = NestedDict({'a': 1, 'b.c': 2, 'b.d': 3, 'c.d.e': 4, 'c.d.f': 5, 'c.e': 6})
            >>> n = {'b': {'c': 3, 'd': 5}, 'c.d.e': 4, 'c.d': {'f': 5}, 'd': 0}
            >>> d.difference(n).dict()
            {'b': {'c': 3, 'd': 5}, 'd': 0}
            >>> d.difference("tests/test.yaml").dict()
            {'b': 2, 'c': 3}
            >>> d.difference(n, recursive=False).dict()
            {'b': {'c': 3, 'd': 5}, 'c': {'d': {'e': 4, 'f': 5}}, 'd': 0}
            >>> l = [('a', 1), ('d', 4)]
            >>> d.difference(l).dict()
            {'d': 4}
            >>> d.difference(1)
            Traceback (most recent call last):
            TypeError: `other=1` should be of type Mapping, Iterable or PathStr, but got <class 'int'>.
        """

        if isinstance(other, (PathLike, str, bytes)):
            other = self.load(other)
        if isinstance(other, (Mapping,)):
            other = self.empty(other).items()
        if not isinstance(other, Iterable):
            raise TypeError(f"`other={other}` should be of type Mapping, Iterable or PathStr, but got {type(other)}.")
        return self.empty(self._difference(self, other, recursive))

    @staticmethod
    def _difference(this: NestedDict, that: Iterable, recursive: bool = True) -> Mapping:
        result: NestedDict = NestedDict()
        for key, value in that:
            if key not in this:
                result[key] = value
            elif isinstance(this[key], NestedDict) and isinstance(value, Mapping) and recursive:
                differences = this[key].difference(value)
                if differences:
                    result[key] = differences
            elif this[key] != value:
                result[key] = value
        return result

    @contextmanager
    def converting(self):
        convert_mapping = self.getattr("convert_mapping", False)
        if convert_mapping:
            yield  # already converting, skip save/restore overhead
        else:
            try:
                self.setattr("convert_mapping", True)
                yield
            finally:
                self.setattr("convert_mapping", False)

    def __contains__(self, name: Any) -> bool:
        # Fast path: simple key (no separator) — direct dict check
        separator = self.getattr("separator", ".")
        if isinstance(name, str) and separator not in name:
            return dict.__contains__(self, name)

        target, key, missing_part, _ = NestedDict._resolve_target(self, name, strict_existing=True)
        if missing_part is not Null:
            return False
        try:
            if isinstance(target, NestedDict):
                return dict.__contains__(target, key)
            if isinstance(target, Mapping):
                return key in target
            return False
        except (TypeError, KeyError):
            return False
