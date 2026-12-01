"""Tiny dataclass <-> plain-dict helpers (no third-party dependency).

Used for the TOML configuration (strict: unknown keys are errors, so a typo
fails loudly at start-up) and for bus messages (lenient: unknown keys are
ignored so modules of slightly different versions can still talk).
"""

from __future__ import annotations

import dataclasses
import types
import typing
from typing import Any, get_args, get_origin, get_type_hints


def to_dict(obj: Any) -> dict:
    return dataclasses.asdict(obj)


def from_dict(cls: type, data: Any, strict: bool = False, _path: str = ""):
    label = _path or cls.__name__
    if not isinstance(data, dict):
        raise TypeError(f"{label}: expected a table, got {type(data).__name__}")
    hints = get_type_hints(cls)
    names = {f.name for f in dataclasses.fields(cls)}
    unknown = set(data) - names
    if strict and unknown:
        raise ValueError(f"{label}: unknown key(s): {', '.join(sorted(unknown))}")
    kwargs = {}
    for f in dataclasses.fields(cls):
        if f.name in data:
            sub = f"{_path}.{f.name}" if _path else f.name
            kwargs[f.name] = _convert(hints[f.name], data[f.name], strict, sub)
    return cls(**kwargs)


def _convert(tp: Any, val: Any, strict: bool, path: str) -> Any:
    origin = get_origin(tp)
    if tp is Any:
        return val
    if origin is typing.Union or origin is types.UnionType:
        args = [a for a in get_args(tp) if a is not type(None)]
        if val is None:
            return None
        if len(args) == 1:
            return _convert(args[0], val, strict, path)
        return val
    if dataclasses.is_dataclass(tp):
        return from_dict(tp, val, strict, path)
    if origin in (list, tuple):
        if not isinstance(val, (list, tuple)):
            raise TypeError(f"{path}: expected a list, got {type(val).__name__}")
        args = get_args(tp)
        item_tp = args[0] if args else Any
        return [_convert(item_tp, v, strict, f"{path}[{i}]") for i, v in enumerate(val)]
    if origin is dict:
        if not isinstance(val, dict):
            raise TypeError(f"{path}: expected a table, got {type(val).__name__}")
        args = get_args(tp)
        vt = args[1] if len(args) == 2 else Any
        return {k: _convert(vt, v, strict, f"{path}.{k}") for k, v in val.items()}
    if tp is float:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise TypeError(f"{path}: expected a number, got {val!r}")
        return float(val)
    if tp is int:
        if isinstance(val, bool) or not isinstance(val, (int, float)) or int(val) != val:
            raise TypeError(f"{path}: expected an integer, got {val!r}")
        return int(val)
    if tp is bool:
        if not isinstance(val, bool):
            raise TypeError(f"{path}: expected true/false, got {val!r}")
        return val
    if tp is str:
        if not isinstance(val, str):
            raise TypeError(f"{path}: expected a string, got {val!r}")
        return val
    return val
