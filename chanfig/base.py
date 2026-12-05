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

from typing import Any


class DictMeta(type(dict)):  # type: ignore[misc]
    def __setattr__(cls, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        _forget_attribute_names(cls)

    def __delattr__(cls, name: str) -> None:
        super().__delattr__(name)
        _forget_attribute_names(cls)

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        # if hasattr(cls, '__before_init__'):
        #     cls.__before_init__()
        instance = super().__call__(*args, **kwargs)
        instance.__post_init__()
        instance.validate()
        return instance


def _forget_attribute_names(cls: type) -> None:
    # Subclasses inherit the attribute names of cls, so their caches are stale too.
    if "_attribute_names_" in vars(cls):
        type.__delattr__(cls, "_attribute_names_")
    for subclass in type.__subclasses__(cls):
        _forget_attribute_names(subclass)
