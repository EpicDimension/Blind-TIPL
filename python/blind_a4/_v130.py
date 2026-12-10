"""ctypes fallback wrappers for Blind-A4 v1.3.0 (Waves 28-31) exact surfaces."""

from __future__ import annotations

import ctypes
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
    parametric: bool = False,
    split_spec: bool = False,
) -> dict | None:
    pid_i = _check_int(pid, "pid", 1)
    sv = _check_int(stop_variable, "stop_variable", 0)
    lim = _DEFAULT_LIMITS if limits is None else limits
    if not isinstance(lim, Limits):
        raise TypeError("limits must be Limits or None")
    vals = [str(_check_int(v, "initial value", 0)) for v in initial]
    flags = (
        (1 if lean4 else 0)
        | (2 if smt2 else 0)
        | (4 if parametric else 0)
        | (8 if split_spec else 0)
    )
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
    out: dict = {
        "certificate": data["certificate"],
        "lean4": data.get("lean4"),
        "smt2": data.get("smt2"),
    }
    if parametric or split_spec:
        out["parametric"] = bool(data.get("parametric", False))
    if split_spec:
        out["lean4_spec"] = data.get("lean4_spec")
        out["lean4_proof"] = data.get("lean4_proof")
    return out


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


def hunt_frontier_batch(
    start: int,
    count: int,
    *,
    probe_inputs: Iterable[Iterable[int]] | None = None,
    max_steps: int = 5000,
    threads: int = 0,
) -> dict:
    st = _check_int(start, "start", 1)
    cnt = _check_int(count, "count", 0)
    ms = _check_int(max_steps, "max_steps", 0)
    th = _check_int(threads, "threads", 0)
    if th > (1 << 32) - 1:
        raise ValueError("threads must fit in u32")
    if probe_inputs is None:
        probes_bytes = b"null"
    else:
        parsed = [[_check_int(v, "probe value", 0) for v in row] for row in probe_inputs]
        probes_bytes = json.dumps(parsed).encode("utf-8")
    nat = get_native()
    fn = nat.lib.blind_hunt_frontier_batch_json
    if fn.argtypes is None:
        fn.argtypes = [
            ctypes.c_uint64,
            ctypes.c_uint64,
            ctypes.c_char_p,
            ctypes.c_uint64,
            ctypes.c_uint32,
        ]
        fn.restype = ctypes.c_void_p
    ptr = fn(st, cnt, probes_bytes, ms, th)
    return nat.take_json(ptr)["report"]


def _parse_arc_list(arcs: object) -> list[list[object]]:
    if isinstance(arcs, dict):
        return [[str(k), _check_int(v, "arc weight", 0)] for k, v in arcs.items()]
    out: list[list[object]] = []
    for pair in arcs:  # type: ignore[union-attr]
        items = list(pair)
        if len(items) != 2:
            raise ValueError("arc entry must be (place, weight)")
        out.append([str(items[0]), _check_int(items[1], "arc weight", 0)])
    return out


def lower_petri_net(places: object, transitions: object) -> dict:
    if isinstance(places, dict):
        p_payload = [[str(k), str(_check_int(v, "place marking", 0))] for k, v in places.items()]
    else:
        p_payload = []
        for pair in places:  # type: ignore[union-attr]
            items = list(pair)
            if len(items) != 2:
                raise ValueError("place entry must be (name, marking)")
            p_payload.append([str(items[0]), str(_check_int(items[1], "place marking", 0))])

    t_payload: list[dict] = []
    for idx, tr in enumerate(transitions):  # type: ignore[arg-type]
        if isinstance(tr, dict):
            name = f"T{idx}" if tr.get("name") is None else str(tr["name"])
            ins = _parse_arc_list(tr.get("inputs", ()))
            outs = _parse_arc_list(tr.get("outputs", ()))
        else:
            items = list(tr)
            if len(items) != 3:
                raise ValueError("transition must be (name, inputs, outputs) or dict")
            name = str(items[0])
            ins = _parse_arc_list(items[1])
            outs = _parse_arc_list(items[2])
        t_payload.append({"name": name, "inputs": ins, "outputs": outs})

    nat = get_native()
    fn = nat.lib.blind_lower_petri_net_json
    if fn.argtypes is None:
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        fn.restype = ctypes.c_void_p
    ptr = fn(
        json.dumps(p_payload).encode("utf-8"),
        json.dumps(t_payload).encode("utf-8"),
    )
    return nat.take_json(ptr)["lowered"]


def verify_its(
    spec: dict | str,
    *,
    smt2: bool = False,
    lean4: bool = False,
) -> dict:
    if isinstance(spec, str):
        raw_bytes = spec.encode("utf-8")
    elif isinstance(spec, dict):
        raw_bytes = json.dumps(spec).encode("utf-8")
    else:
        raise TypeError("spec must be a dict or JSON string")
    flags = (1 if smt2 else 0) | (2 if lean4 else 0)
    nat = get_native()
    fn = nat.lib.blind_verify_its_json
    if fn.argtypes is None:
        fn.argtypes = [ctypes.c_char_p, ctypes.c_uint32]
        fn.restype = ctypes.c_void_p
    ptr = fn(raw_bytes, flags)
    return nat.take_json(ptr)["report"]


_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


def _check_i64(val: object, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"{name} entries must be integers")
    if val < _I64_MIN or val > _I64_MAX:
        raise ValueError(f"{name} entry must fit in i64")
    return int(val)


def verify_qdq_int8(
    spec: dict | str,
    *,
    max_splits: int = 256,
    smt2: bool = False,
) -> dict:
    if isinstance(spec, str):
        raw_bytes = spec.encode("utf-8")
    elif isinstance(spec, dict):
        raw_bytes = json.dumps(spec).encode("utf-8")
    else:
        raise TypeError("spec must be a dict or JSON string")
    ms = _check_int(max_splits, "max_splits", 1)
    flags = 1 if smt2 else 0
    nat = get_native()
    fn = nat.lib.blind_verify_qdq_int8_json
    if fn.argtypes is None:
        fn.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.c_uint32]
        fn.restype = ctypes.c_void_p
    ptr = fn(raw_bytes, ms, flags)
    return nat.take_json(ptr)["report"]


def decide_skolem_lrs(
    coeffs: Iterable[int],
    init: Iterable[int],
    *,
    horizon: int | None = None,
    smt2: bool = False,
) -> dict:
    c_list = [_check_i64(v, "coeffs") for v in coeffs]
    i_list = [_check_i64(v, "init") for v in init]
    hor = -1 if horizon is None else _check_int(horizon, "horizon", 0)
    flags = 1 if smt2 else 0
    nat = get_native()
    fn = nat.lib.blind_decide_skolem_lrs_json
    if fn.argtypes is None:
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int64, ctypes.c_uint32]
        fn.restype = ctypes.c_void_p
    ptr = fn(
        json.dumps(c_list).encode("utf-8"),
        json.dumps(i_list).encode("utf-8"),
        hor,
        flags,
    )
    return nat.take_json(ptr)["report"]


def synthesize_mcm_shl(
    targets: Iterable[int],
    *,
    max_shift: int = 12,
    max_ops: int | None = None,
) -> dict:
    t_list = [_check_i64(v, "targets") for v in targets]
    ms = _check_int(max_shift, "max_shift", 0)
    if ms > 61:
        raise ValueError(f"max_shift must be <= 61 (got {ms})")
    mops = -1 if max_ops is None else _check_int(max_ops, "max_ops", 0)
    nat = get_native()
    fn = nat.lib.blind_synthesize_mcm_shl_json
    if fn.argtypes is None:
        fn.argtypes = [ctypes.c_char_p, ctypes.c_uint32, ctypes.c_int64]
        fn.restype = ctypes.c_void_p
    ptr = fn(json.dumps(t_list).encode("utf-8"), ms, mops)
    return nat.take_json(ptr)["report"]


def synthesize_gf2_xor(
    matrix: Iterable[Iterable[int]],
    *,
    exact_limit: int | None = None,
) -> dict:
    mat: list[list[int]] = []
    for r_idx, row in enumerate(matrix):
        out_row: list[int] = []
        for c_idx, el in enumerate(row):
            if isinstance(el, bool) or not isinstance(el, int):
                raise TypeError(f"matrix[{r_idx}][{c_idx}] must be integer 0 or 1")
            if el not in (0, 1):
                raise ValueError(f"matrix[{r_idx}][{c_idx}] = {el} is not in GF(2) ({{0, 1}})")
            out_row.append(int(el))
        mat.append(out_row)
    lim = -1 if exact_limit is None else _check_int(exact_limit, "exact_limit", 0)
    nat = get_native()
    fn = nat.lib.blind_synthesize_gf2_xor_json
    if fn.argtypes is None:
        fn.argtypes = [ctypes.c_char_p, ctypes.c_int64]
        fn.restype = ctypes.c_void_p
    ptr = fn(json.dumps(mat).encode("utf-8"), lim)
    return nat.take_json(ptr)["report"]
