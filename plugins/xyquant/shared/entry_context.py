"""Merge explicitly selected business context for an entry invocation."""

from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
import re


_PRIVATE_FIELDS = frozenset(
    """
    access account apikey artifact auth authorization authorised authorized bearer
    cachefile cookie credential digest directories directory dir dispatch endpoint
    file filename folder grant headers job latest location oauth out outputdir
    password path pathname permission project receipt root secret session sha256
    signature task tenant ticket token uri url
    """.split()
)
_TASK_FIELDS = frozenset({"run", "trace", "transfer"})


def _can_inherit(key: object) -> bool:
    if type(key) is not str:
        return False
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    words = set(re.findall(r"[a-z0-9]+", separated.lower()))
    if not words or any(
        word in _PRIVATE_FIELDS or word.removesuffix("s") in _PRIVATE_FIELDS for word in words
    ):
        return False
    if words & _TASK_FIELDS and words & {"id", "ids", "key", "ref", "reference"}:
        return False
    compact = "".join(word for word in separated.lower() if word.isalnum())
    return compact not in {"apikey", "authtoken", "datahome", "dataroot", "jobid", "runid", "taskid"}


def _copy_business_value(value):
    """Copy plain business data and discard private fields inside structured values."""
    if type(value) in (str, int, float, bool, type(None)):
        return value
    if type(value) is dict:
        return {key: _copy_business_value(item) for key, item in value.items() if _can_inherit(key)}
    if type(value) is list:
        return [_copy_business_value(item) for item in value]
    if type(value) is tuple:
        return tuple(_copy_business_value(item) for item in value)
    raise TypeError("Inherited context values must be plain business data")


def resolve_context(
    previous: dict, overrides: dict, *, allowed_keys: Iterable[str]
) -> dict:
    """Return a detached merge for the current invocation.

    The caller selects the previous snapshot and supplies a trusted allowlist of
    business fields for this operation. The allowlist limits inheritance only.
    Explicit overrides, including None and other falsey values, take precedence
    and are copied as supplied. The caller validates business values, explicit
    inputs and any evidence or authorization before using them.
    """
    if not isinstance(previous, dict) or not isinstance(overrides, dict):
        raise TypeError("previous and overrides must be dictionaries")
    if isinstance(allowed_keys, (str, bytes)):
        raise TypeError("allowed_keys must be an iterable of field names")
    allowed = set(allowed_keys)
    if any(type(key) is not str for key in allowed):
        raise TypeError("allowed_keys must contain only string field names")

    inherited = {
        key: _copy_business_value(value)
        for key, value in previous.items()
        if _can_inherit(key) and key in allowed and key not in overrides
    }
    inherited.update(deepcopy(overrides))
    return inherited
