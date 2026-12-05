"""Blind-A4 Python API backed directly by the Rust native engine via C ABI."""

from __future__ import annotations

import ctypes
import json
from dataclasses import dataclass
from operator import index as op_index
from pathlib import Path

from ._native import get_native

FORMAT_ID = "pid-tree-v1"
DEFAULT_MAX_INSTRUCTIONS = 100_000
_U64_MAX = (1 << 64) - 1


@dataclass(frozen=True, slots=True)
class Call:
    header: tuple
    body: tuple


@dataclass(frozen=True, slots=True)
class Limits:
    max_depth: int | None = None
    max_deltas: int | None = None
    max_variables: int | None = None
    max_children: int | None = None

    def __post_init__(self) -> None:
        for name in ("max_depth", "max_deltas", "max_variables", "max_children"):
            val = getattr(self, name)
            if val is not None:
                if isinstance(val, bool):
                    raise TypeError(f"{name} must be an integer")
                iv = op_index(val)
                min_val = 1 if name == "max_variables" else 0
                if iv < min_val:
                    raise ValueError(f"{name} must be >= {min_val}")
                object.__setattr__(self, name, iv)

    def to_json_bytes(self) -> bytes:
        return json.dumps(
            {
                "max_depth": self.max_depth,
                "max_deltas": self.max_deltas,
                "max_variables": self.max_variables,
                "max_children": self.max_children,
            }
        ).encode("utf-8")


@dataclass(frozen=True, slots=True)
class StopResult:
    kind: str  # "found" | "up_to" | "never"
    step: int | None


@dataclass(frozen=True, slots=True)
class EvalResult:
    values: tuple[int, ...]
    steps: int
    first_zero: StopResult
    terminated: bool


def _resolve_limits(limits, max_depth, max_deltas, max_variables, max_children) -> Limits:
    bounds = (max_depth, max_deltas, max_variables, max_children)
    if limits is not None:
        if not isinstance(limits, Limits):
            raise TypeError("limits must be Limits or None")
        if any(v is not None for v in bounds):
            raise TypeError("use limits or individual bounds, not both")
        return limits
    return Limits(*bounds)


def _json_to_ast(items: list) -> tuple:
    out = []
    for item in items:
        if isinstance(item, list):
            out.append(tuple(tuple(g) for g in item))
        else:
            hdr = tuple(tuple(g) for g in item["header"])
            out.append(Call(hdr, _json_to_ast(item["body"])))
    return tuple(out)


def _ast_to_json(nodes) -> list:
    out = []
    for node in nodes:
        if isinstance(node, Call):
            out.append(
                {
                    "header": [list(g) for g in node.header],
                    "body": _ast_to_json(node.body),
                }
            )
        else:
            out.append([list(g) for g in node])
    return out


def decode(
    pid: int,
    *,
    limits: Limits | None = None,
    max_depth: int | None = None,
    max_deltas: int | None = None,
    max_variables: int | None = None,
    max_children: int | None = None,
    max_instructions: int | None = None,
) -> tuple:
    if isinstance(pid, bool):
        raise TypeError("pid must be an integer")
    pid = op_index(pid)
    if pid < 1:
        raise ValueError("pid must be >= 1")
    lim = _resolve_limits(limits, max_depth, max_deltas, max_variables, max_children)
    mi = -1 if max_instructions is None else op_index(max_instructions)
    if max_instructions is not None and mi < 0:
        raise ValueError("max_instructions must be >= 0")

    nat = get_native()
    ptr = nat.lib.blind_decode_json(
        str(pid).encode("ascii"),
        lim.to_json_bytes(),
        mi,
    )
    resp = nat.take_json(ptr)
    return _json_to_ast(resp["tree"])


def encode(
    program,
    *,
    limits: Limits | None = None,
    max_depth: int | None = None,
    max_deltas: int | None = None,
    max_variables: int | None = None,
    max_children: int | None = None,
    index_to_name: bool = False,
) -> tuple[int, dict | tuple]:
    lim = _resolve_limits(limits, max_depth, max_deltas, max_variables, max_children)
    nat = get_native()
    payload = json.dumps(_ast_to_json(program)).encode("utf-8")
    ptr = nat.lib.blind_encode_json(payload, lim.to_json_bytes())
    resp = nat.take_json(ptr)
    pid = int(resp["pid"])
    order = tuple(resp["index_to_name"])
    if index_to_name:
        return pid, order
    return pid, {label: idx for idx, label in enumerate(order)}


def translate(pid: int, source: Limits | None = None, target: Limits | None = None) -> int:
    if isinstance(pid, bool):
        raise TypeError("pid must be an integer")
    pid = op_index(pid)
    if pid < 1:
        raise ValueError("pid must be >= 1")
    src = Limits() if source is None else source
    dst = Limits() if target is None else target
    nat = get_native()
    ptr = nat.lib.blind_translate_decimal(
        str(pid).encode("ascii"),
        src.to_json_bytes(),
        dst.to_json_bytes(),
    )
    resp = nat.take_json(ptr)
    return int(resp["pid"])


def census(
    start: int = 1,
    count: int = 10_000,
    limits: Limits | None = None,
    samples: int = 5,
    *,
    max_depth: int | None = None,
    max_deltas: int | None = None,
    max_variables: int | None = None,
    max_children: int | None = None,
) -> dict:
    if isinstance(start, bool):
        raise TypeError("start must be an integer")
    start_i = op_index(start)
    if start_i < 1:
        raise ValueError("start must be >= 1")
    if isinstance(count, bool):
        raise TypeError("count must be an integer")
    count_i = op_index(count)
    if count_i < 0:
        raise ValueError("count must be >= 0")
    if isinstance(samples, bool):
        raise TypeError("samples must be an integer")
    samples_i = op_index(samples)
    if samples_i < 0:
        raise ValueError("samples must be >= 0")

    lim = _resolve_limits(limits, max_depth, max_deltas, max_variables, max_children)
    nat = get_native()
    ptr = nat.lib.blind_census_json(
        str(start_i).encode("ascii"),
        count_i,
        lim.to_json_bytes(),
        samples_i,
    )
    d = nat.take_json(ptr)
    d.pop("ok", None)
    return d


class AnalyzedProgram:
    def __init__(self, pool: Pool, meta: dict) -> None:
        self._pool = pool
        self.program_id: int = meta["program_id"]
        self.ir_hash: str = meta["ir_hash"]
        self.width: int = meta["width"]
        self.depth: int = meta["depth"]
        self.has_deltas: bool = meta["has_deltas"]
        self.has_guards: bool = meta["has_guards"]
        self.has_calls: bool = meta["has_calls"]

    def evaluate(
        self,
        values,
        steps: int = 1,
        stop_variable: int | None = None,
    ) -> EvalResult:
        vals = tuple(op_index(v) for v in values)
        if len(vals) != self.width:
            raise ValueError(f"expected {self.width} values, got {len(vals)}")
        for v in vals:
            if v < 0:
                raise ValueError("state values must be nonnegative")
        steps_i = op_index(steps)
        if steps_i < 0:
            raise ValueError("steps must be >= 0")
        sv = -1 if stop_variable is None else op_index(stop_variable)
        if stop_variable is not None and not (0 <= sv < self.width):
            raise ValueError("stop_variable out of range")

        nat = get_native()
        # Zero-JSON fast path when everything fits in u64!
        if steps_i <= _U64_MAX and all(v <= _U64_MAX for v in vals):
            n = self.width
            in_arr = (ctypes.c_uint64 * max(n, 1))(*vals) if n > 0 else (ctypes.c_uint64 * 1)(0)
            out_arr = (ctypes.c_uint64 * max(n, 1))()
            out_steps = ctypes.c_uint64(0)
            out_status = ctypes.c_int32(0)
            out_fz = ctypes.c_uint64(0)
            rc = nat.lib.blind_pool_evaluate_u64(
                self._pool._ptr,
                self.program_id,
                in_arr,
                n,
                steps_i,
                sv,
                out_arr,
                ctypes.byref(out_steps),
                ctypes.byref(out_status),
                ctypes.byref(out_fz),
            )
            if rc == 0:
                st = out_status.value
                if st == 0:
                    fz = StopResult("found", int(out_fz.value))
                elif st == 1:
                    fz = StopResult("up_to", int(out_fz.value))
                else:
                    fz = StopResult("never", None)
                s_val = int(out_steps.value)
                return EvalResult(
                    values=tuple(int(out_arr[i]) for i in range(n)),
                    steps=s_val,
                    first_zero=fz,
                    terminated=(st == 0 and int(out_fz.value) <= steps_i),
                )
            # rc == 1 means bigint overflow -> fall through to JSON path!

        in_json = json.dumps([str(v) for v in vals]).encode("utf-8")
        ptr = nat.lib.blind_pool_evaluate_json(
            self._pool._ptr,
            self.program_id,
            in_json,
            str(steps_i).encode("ascii"),
            sv,
        )
        resp = nat.take_json(ptr)
        fz_raw = resp["first_zero"]
        fz = StopResult(
            resp["first_zero_kind"],
            None if fz_raw is None else int(fz_raw),
        )
        return EvalResult(
            values=tuple(int(v) for v in resp["values"]),
            steps=int(resp["steps"]),
            first_zero=fz,
            terminated=bool(resp["terminated"]),
        )

    def apply(self, values, steps: int = 1) -> tuple[int, ...]:
        return self.evaluate(values, steps=steps, stop_variable=None).values

    def first_zero_until(self, values, steps: int, stop_variable: int) -> StopResult:
        return self.evaluate(values, steps=steps, stop_variable=stop_variable).first_zero


class Pool:
    def __init__(
        self,
        *,
        max_ram_bytes: int | None = None,
        max_value_bits: int | None = 1 << 20,
    ) -> None:
        nat = get_native()
        ram = 0 if max_ram_bytes is None else int(max_ram_bytes)
        bits = 0 if max_value_bits is None else int(max_value_bits)
        ptr = nat.lib.blind_pool_new(ram, bits)
        if not ptr:
            raise RuntimeError("failed to allocate native BlindPool")
        self._ptr: int | None = ptr
        self._nat = nat

    def close(self) -> None:
        if self._ptr:
            self._nat.lib.blind_pool_free(self._ptr)
            self._ptr = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def __enter__(self) -> Pool:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def analyze(
        self,
        pid: int,
        *,
        limits: Limits | None = None,
        max_instructions: int | None = None,
    ) -> AnalyzedProgram:
        if not self._ptr:
            raise RuntimeError("Pool is closed")
        pid = op_index(pid)
        if pid < 1:
            raise ValueError("pid must be >= 1")
        lim = Limits() if limits is None else limits
        mi = -1 if max_instructions is None else op_index(max_instructions)
        ptr = self._nat.lib.blind_pool_analyze(
            self._ptr,
            str(pid).encode("ascii"),
            lim.to_json_bytes(),
            mi,
        )
        return AnalyzedProgram(self, self._nat.take_json(ptr))

    def stats(self) -> dict:
        if not self._ptr:
            raise RuntimeError("Pool is closed")
        ptr = self._nat.lib.blind_pool_stats_json(self._ptr)
        d = self._nat.take_json(ptr)
        d.pop("ok", None)
        return d

    def save(self, path: str | Path) -> dict:
        if not self._ptr:
            raise RuntimeError("Pool is closed")
        ptr = self._nat.lib.blind_pool_save_disk(
            self._ptr, str(path).encode("utf-8")
        )
        d = self._nat.take_json(ptr)
        d.pop("ok", None)
        return d

    def load(self, path: str | Path) -> dict:
        if not self._ptr:
            raise RuntimeError("Pool is closed")
        ptr = self._nat.lib.blind_pool_load_disk(
            self._ptr, str(path).encode("utf-8")
        )
        d = self._nat.take_json(ptr)
        d.pop("ok", None)
        return d

    def prune_disk(self, path: str | Path, max_bytes: int) -> int:
        if not self._ptr:
            raise RuntimeError("Pool is closed")
        if isinstance(max_bytes, bool):
            raise TypeError("max_bytes must be an integer")
        mb = op_index(max_bytes)
        if mb < 0:
            raise ValueError("max_bytes must be >= 0")
        ptr = self._nat.lib.blind_pool_prune_disk(
            str(path).encode("utf-8"),
            mb,
        )
        d = self._nat.take_json(ptr)
        return int(d["deleted"])


__all__ = [
    "AnalyzedProgram",
    "Call",
    "DEFAULT_MAX_INSTRUCTIONS",
    "EvalResult",
    "FORMAT_ID",
    "Limits",
    "Pool",
    "StopResult",
    "census",
    "decode",
    "encode",
    "translate",
]
