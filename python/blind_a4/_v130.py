"""ctypes fallback wrappers for Blind-A4 v1.3.0 (Waves 28-31) exact surfaces."""

from __future__ import annotations

import json
from typing import Iterable

from ._bridge import Limits, _check_int
from ._native import get_native

_DEFAULT_LIMITS = Limits()


def prove_never(
    pid: int,
    initial: Iterable[int],
    stop_variable: int,
    *,
    limits: Limits | None = None,
    lean4: bool = False,
    smt2: bool = False,
) -> dict | None:
    pid_i = _check_int(pid, "pid", 1)
    sv = _check_int(stop_variable, "stop_variable", 0)
    lim = _DEFAULT_LIMITS if limits is None else limits
    if not isinstance(lim, Limits):
        raise TypeError("limits must be Limits or None")
    vals = [str(_check_int(v, "initial value", 0)) for v in initial]
    flags = (1 if lean4 else 0) | (2 if smt2 else 0)
    nat = get_native()
    ptr = nat.lib.blind_prove_never_json(
        str(pid_i).encode("ascii"),
        json.dumps(vals).encode("utf-8"),
        sv,
        lim.to_json_bytes(),
        flags,
    )
    data = nat.take_json(ptr)
    if not data.get("proven"):
        return None
    return {
        "certificate": data["certificate"],
        "lean4": data.get("lean4"),
        "smt2": data.get("smt2"),
    }


def synthesize_sequence(
    sequence: Iterable[int],
    *,
    max_order: int = 5,
    max_ops: int | None = None,
) -> dict | None:
    terms = [str(_check_int(v, "sequence term", 0)) for v in sequence]
    mo = _check_int(max_order, "max_order", 1)
    mops = -1 if max_ops is None else _check_int(max_ops, "max_ops", 1)
    nat = get_native()
    ptr = nat.lib.blind_synthesize_sequence_json(json.dumps(terms).encode("utf-8"), mo, mops)
    return nat.take_json(ptr).get("program")


def cone_densities(
    pid: int,
    *,
    stop_variable: int | None = None,
    limits: Limits | None = None,
) -> dict | None:
    pid_i = _check_int(pid, "pid", 1)
    sv = -1 if stop_variable is None else _check_int(stop_variable, "stop_variable", 0)
    lim = _DEFAULT_LIMITS if limits is None else limits
    if not isinstance(lim, Limits):
        raise TypeError("limits must be Limits or None")
    nat = get_native()
    ptr = nat.lib.blind_cone_densities_json(str(pid_i).encode("ascii"), sv, lim.to_json_bytes())
    return nat.take_json(ptr).get("report")


def simd_census_l0(
    start: int,
    count: int,
    *,
    threads: int | None = None,
    collect_frontier: bool = False,
) -> dict:
    st = _check_int(start, "start", 1)
    cnt = _check_int(count, "count", 0)
    th = 0 if threads is None else _check_int(threads, "threads", 1)
    nat = get_native()
    ptr = nat.lib.blind_simd_census_l0_json(st, cnt, th, 1 if collect_frontier else 0)
    return nat.take_json(ptr)["summary"]
