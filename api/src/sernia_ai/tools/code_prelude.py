"""Compatibility helpers loaded as source into each fresh Monty session."""

import json as _json
import math as _math
import re as _re
from datetime import datetime as _datetime
from datetime import timedelta as _timedelta


def now_iso() -> str:
    return _datetime.now().isoformat()


def parse_date(s: str) -> str:
    return _datetime.fromisoformat(s).isoformat()


def format_date(iso: str, fmt: str) -> str:
    return _datetime.fromisoformat(iso).strftime(fmt)


def days_between(iso_a: str, iso_b: str) -> str:
    return str((_datetime.fromisoformat(iso_b) - _datetime.fromisoformat(iso_a)).days)


def hours_between(iso_a: str, iso_b: str) -> str:
    delta = _datetime.fromisoformat(iso_b) - _datetime.fromisoformat(iso_a)
    return str(round(delta.total_seconds() / 3600, 2))


def add_days(iso: str, days: str) -> str:
    return (_datetime.fromisoformat(iso) + _timedelta(days=int(days))).isoformat()


def epoch_to_iso(epoch_ms: str) -> str:
    return _datetime.fromtimestamp(int(epoch_ms) / 1000).isoformat()


def iso_to_epoch(iso: str) -> str:
    return str(int(_datetime.fromisoformat(iso).timestamp() * 1000))


def json_loads(s: str) -> str:
    return repr(_json.loads(s))


def json_dumps(s):
    # Legacy callers pass Python literal text. Other objects were returned
    # unchanged and need never cross the worker boundary.
    if not isinstance(s, str):
        return s
    if len(s) > 65536:
        raise ValueError("json_dumps input exceeds 64 KiB")
    return _literal_json(s)  # noqa: F821 - provided by the Monty host


def re_findall(pattern: str, string: str) -> str:
    return repr(_re.findall(pattern, string))


def re_sub(pattern: str, repl: str, string: str) -> str:
    return _re.sub(pattern, repl, string)


def math_fn(fn_name: str, *args: str) -> str:
    fn = getattr(_math, fn_name, None)
    if fn is None:
        return f"Unknown math function: {fn_name}"
    return str(fn(*(float(a) for a in args)))
