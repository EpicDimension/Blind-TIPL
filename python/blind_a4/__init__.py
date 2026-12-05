"""Blind-A4 Python API backed directly by the Rust native engine via C ABI."""

from __future__ import annotations

import ctypes
import json
from dataclasses import dataclass
from operator import index as op_index
from pathlib import Path

from ._native import BlindLimitsC, BlindProgramMetaC, get_native

FORMAT_ID = "pid-tree-v1"
DEFAULT_MAX_INSTRUCTIONS = 100_000
_U64_MAX = (1 << 64) - 1
_I64_MAX = (1 << 63) - 1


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


_DEFAULT_LIMITS = Limits()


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
    threads: int | None = None,
    quotient: bool = False,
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
    if threads is None:
        threads_u32 = 0
    else:
        if isinstance(threads, bool):
            raise TypeError("threads must be an integer")
        threads_i = op_index(threads)
        if threads_i < 1:
            raise ValueError("threads must be >= 1")
        if threads_i > 0xFFFFFFFF:
            raise ValueError("threads must fit in u32")
        threads_u32 = threads_i

    lim = _resolve_limits(limits, max_depth, max_deltas, max_variables, max_children)
    nat = get_native()
    ptr = nat.lib.blind_census_json_ext(
        str(start_i).encode("ascii"),
        count_i,
        lim.to_json_bytes(),
        samples_i,
        threads_u32,
        1 if quotient else 0,
    )
    d = nat.take_json(ptr)
    d.pop("ok", None)
    return d


def _take_out_json(nat, rc: int, out_ptr: ctypes.c_void_p) -> dict:
    if out_ptr.value:
        d = nat.take_json(out_ptr.value)
        d.pop("ok", None)
        return d
    raise RuntimeError(f"native FFI call failed (code {rc})")


def synthesize_matrix(matrix, shortest: bool = False) -> dict:
    rows = list(matrix)
    n = len(rows)
    if n == 0:
        raise ValueError("matrix must be nonempty")
    payload = []
    for r_idx, row in enumerate(rows):
        row_list = list(row)
        if len(row_list) != n:
            raise ValueError(f"matrix must be square ({n}x{n}), row {r_idx} has len {len(row_list)}")
        encoded_row = []
        for entry in row_list:
            if isinstance(entry, bool):
                raise TypeError("matrix entries must be integers")
            iv = op_index(entry)
            if iv < 0:
                raise ValueError("matrix entries must be nonnegative")
            encoded_row.append(str(iv))
        payload.append(encoded_row)

    nat = get_native()
    out_ptr = ctypes.c_void_p(0)
    rc = nat.lib.blind_synth_matrix_json(
        json.dumps(payload).encode("utf-8"),
        1 if shortest else 0,
        ctypes.byref(out_ptr),
    )
    d = _take_out_json(nat, rc, out_ptr)
    d["pid"] = int(d["pid"])
    return d


def leaf_matrix(
    pid: int,
    limits: Limits | None = None,
    resynth: bool = False,
) -> dict:
    if isinstance(pid, bool):
        raise TypeError("pid must be an integer")
    pid_i = op_index(pid)
    if pid_i < 1:
        raise ValueError("pid must be >= 1")
    if limits is not None and not isinstance(limits, Limits):
        raise TypeError("limits must be Limits or None")

    lim_ptr = None
    if limits is not None:
        lim_c = BlindLimitsC(
            -1 if limits.max_depth is None else limits.max_depth,
            -1 if limits.max_deltas is None else limits.max_deltas,
            -1 if limits.max_variables is None else limits.max_variables,
            -1 if limits.max_children is None else limits.max_children,
        )
        lim_ptr = ctypes.byref(lim_c)

    nat = get_native()
    out_ptr = ctypes.c_void_p(0)
    rc = nat.lib.blind_leaf_matrix_json(
        str(pid_i).encode("ascii"),
        lim_ptr,
        1 if resynth else 0,
        ctypes.byref(out_ptr),
    )
    d = _take_out_json(nat, rc, out_ptr)
    if "synthesis" in d:
        d["synthesis"]["pid"] = int(d["synthesis"]["pid"])
    return d


def synthesize_leaf_matrix(expr: str) -> dict:
    if not isinstance(expr, str):
        raise TypeError("expr must be a string")
    nat = get_native()
    out_ptr = ctypes.c_void_p(0)
    rc = nat.lib.blind_synth_leaf_matrix_json(
        expr.encode("utf-8"),
        ctypes.byref(out_ptr),
    )
    d = _take_out_json(nat, rc, out_ptr)
    d["pid"] = int(d["pid"])
    return d


class AnalyzedProgram:
    __slots__ = (
        "_pool",
        "program_id",
        "_ir_hash_lo",
        "_ir_hash_hi",
        "_ir_hash_str",
        "width",
        "depth",
        "has_deltas",
        "has_guards",
        "has_calls",
    )

    def __init__(self, pool: Pool, meta: dict) -> None:
        self._pool = pool
        self.program_id: int = meta["program_id"]
        self._ir_hash_lo = 0
        self._ir_hash_hi = 0
        self._ir_hash_str: str | None = meta["ir_hash"]
        self.width: int = meta["width"]
        self.depth: int = meta["depth"]
        self.has_deltas: bool = meta["has_deltas"]
        self.has_guards: bool = meta["has_guards"]
        self.has_calls: bool = meta["has_calls"]

    @classmethod
    def _from_meta_c(cls, pool: Pool, meta: BlindProgramMetaC) -> AnalyzedProgram:
        obj = cls.__new__(cls)
        obj._pool = pool
        obj.program_id = int(meta.program_id)
        obj._ir_hash_lo = int(meta.ir_hash_lo)
        obj._ir_hash_hi = int(meta.ir_hash_hi)
        obj._ir_hash_str = None
        obj.width = int(meta.width)
        obj.depth = int(meta.depth)
        flags = int(meta.flags)
        obj.has_deltas = bool(flags & 1)
        obj.has_guards = bool(flags & 2)
        obj.has_calls = bool(flags & 4)
        return obj

    @property
    def ir_hash(self) -> str:
        if self._ir_hash_str is None:
            self._ir_hash_str = (
                self._ir_hash_lo.to_bytes(8, "little") + self._ir_hash_hi.to_bytes(8, "little")
            ).hex()
        return self._ir_hash_str

    def _eval_impl(self, values, steps, stop_variable, want_result: bool):
        sv = (
            -1
            if stop_variable is None
            else (stop_variable if type(stop_variable) is int else op_index(stop_variable))
        )
        if stop_variable is not None and not (0 <= sv < self.width):
            raise ValueError("stop_variable out of range")

        n = self.width
        pool = self._pool
        ptr = pool._ptr
        overflowed = False

        if ptr and n <= 64 and len(values) == n:
            in_buf = pool._in_buf
            fits = True
            for i, raw_v in enumerate(values):
                v = raw_v if type(raw_v) is int else op_index(raw_v)
                if v < 0:
                    raise ValueError("state values must be nonnegative")
                if v > _U64_MAX:
                    fits = False
                    break
                in_buf[i] = v
            if fits:
                steps_i = steps if type(steps) is int else op_index(steps)
                if steps_i < 0:
                    raise ValueError("steps must be >= 0")
                if steps_i <= _U64_MAX:
                    out_buf = pool._out_buf
                    rc = pool._eval_u64_fn(
                        ptr,
                        self.program_id,
                        in_buf,
                        n,
                        steps_i,
                        sv,
                        out_buf,
                        pool._ref_steps,
                        pool._ref_status,
                        pool._ref_fz,
                    )
                    if rc == 0:
                        out_vals = tuple(out_buf[:n])
                        if not want_result:
                            return out_vals
                        st = int(pool._out_status.value)
                        fz_val = int(pool._out_fz.value)
                        if st == 0:
                            fz = StopResult("found", fz_val)
                        elif st == 1:
                            fz = StopResult("up_to", fz_val)
                        else:
                            fz = StopResult("never", None)
                        return EvalResult(
                            values=out_vals,
                            steps=int(pool._out_steps.value),
                            first_zero=fz,
                            terminated=(st == 0 and fz_val <= steps_i),
                        )
                    if rc == 1:
                        overflowed = True

        vals = tuple(op_index(v) for v in values)
        if len(vals) != n:
            raise ValueError(f"expected {n} values, got {len(vals)}")
        for v in vals:
            if v < 0:
                raise ValueError("state values must be nonnegative")
        steps_i = op_index(steps)
        if steps_i < 0:
            raise ValueError("steps must be >= 0")

        nat = get_native()
        # Zero-JSON fast path when width > 64 and everything fits in u64.
        if not overflowed and steps_i <= _U64_MAX and all(v <= _U64_MAX for v in vals):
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
                out_vals = tuple(int(out_arr[i]) for i in range(n))
                if not want_result:
                    return out_vals
                st = out_status.value
                if st == 0:
                    fz = StopResult("found", int(out_fz.value))
                elif st == 1:
                    fz = StopResult("up_to", int(out_fz.value))
                else:
                    fz = StopResult("never", None)
                return EvalResult(
                    values=out_vals,
                    steps=int(out_steps.value),
                    first_zero=fz,
                    terminated=(st == 0 and int(out_fz.value) <= steps_i),
                )

        in_json = json.dumps([str(v) for v in vals]).encode("utf-8")
        ptr_json = nat.lib.blind_pool_evaluate_json(
            self._pool._ptr,
            self.program_id,
            in_json,
            str(steps_i).encode("ascii"),
            sv,
        )
        resp = nat.take_json(ptr_json)
        out_vals = tuple(int(v) for v in resp["values"])
        if not want_result:
            return out_vals
        fz_raw = resp["first_zero"]
        fz = StopResult(
            resp["first_zero_kind"],
            None if fz_raw is None else int(fz_raw),
        )
        return EvalResult(
            values=out_vals,
            steps=int(resp["steps"]),
            first_zero=fz,
            terminated=bool(resp["terminated"]),
        )

    def evaluate(
        self,
        values,
        steps: int = 1,
        stop_variable: int | None = None,
    ) -> EvalResult:
        return self._eval_impl(values, steps, stop_variable, True)

    def apply(self, values, steps: int = 1) -> tuple[int, ...]:
        return self._eval_impl(values, steps, None, False)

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
        self._analyze_u64_fn = nat.lib.blind_pool_analyze_u64
        self._eval_u64_fn = nat.lib.blind_pool_evaluate_u64
        self._in_buf = (ctypes.c_uint64 * 64)()
        self._out_buf = (ctypes.c_uint64 * 64)()
        self._out_steps = ctypes.c_uint64(0)
        self._out_status = ctypes.c_int32(0)
        self._out_fz = ctypes.c_uint64(0)
        self._ref_steps = ctypes.byref(self._out_steps)
        self._ref_status = ctypes.byref(self._out_status)
        self._ref_fz = ctypes.byref(self._out_fz)
        self._meta_buf = BlindProgramMetaC()
        self._ref_meta = ctypes.byref(self._meta_buf)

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
        pid_i = pid if type(pid) is int else op_index(pid)
        if pid_i < 1:
            raise ValueError("pid must be >= 1")
        lim = _DEFAULT_LIMITS if limits is None else limits
        mi = -1 if max_instructions is None else (
            max_instructions if type(max_instructions) is int else op_index(max_instructions)
        )
        if pid_i <= _U64_MAX and mi <= _I64_MAX:
            md = -1 if lim.max_depth is None else lim.max_depth
            mdl = -1 if lim.max_deltas is None else lim.max_deltas
            mv = -1 if lim.max_variables is None else lim.max_variables
            mc = -1 if lim.max_children is None else lim.max_children
            if md <= _I64_MAX and mdl <= _I64_MAX and mv <= _I64_MAX and mc <= _I64_MAX:
                rc = self._analyze_u64_fn(
                    self._ptr,
                    pid_i,
                    md,
                    mdl,
                    mv,
                    mc,
                    mi,
                    self._ref_meta,
                )
                if rc == 0:
                    return AnalyzedProgram._from_meta_c(self, self._meta_buf)

        ptr = self._nat.lib.blind_pool_analyze(
            self._ptr,
            str(pid_i).encode("ascii"),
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

    def attach_disk(self, path: str | Path) -> int:
        if not self._ptr:
            raise RuntimeError("Pool is closed")
        out_loaded = ctypes.c_uint64(0)
        rc = self._nat.lib.blind_pool_attach_disk(
            self._ptr,
            str(path).encode("utf-8"),
            ctypes.byref(out_loaded),
        )
        if rc != 0:
            raise RuntimeError(f"failed to attach disk store '{path}' (code {rc})")
        return int(out_loaded.value)

    def flush_disk(self) -> int:
        if not self._ptr:
            raise RuntimeError("Pool is closed")
        out_written = ctypes.c_uint64(0)
        rc = self._nat.lib.blind_pool_flush_disk(
            self._ptr,
            ctypes.byref(out_written),
        )
        if rc == -2:
            raise RuntimeError("no disk store attached to Pool")
        if rc != 0:
            raise RuntimeError(f"failed to flush attached disk store (code {rc})")
        return int(out_written.value)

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

    def _lookup_reverse_pid(self, kind: int, hash_hex: str) -> int | None:
        if not self._ptr:
            raise RuntimeError("Pool is closed")
        if not isinstance(hash_hex, str):
            raise TypeError("hash_hex must be a string")
        out_ptr = ctypes.c_void_p(0)
        rc = self._nat.lib.blind_pool_lookup_reverse_pid(
            self._ptr,
            kind,
            hash_hex.encode("ascii"),
            ctypes.byref(out_ptr),
        )
        if rc == 1:
            return int(self._nat.take_cstr(out_ptr.value))
        if rc == 0:
            return None
        raise ValueError(f"invalid reverse PID lookup (kind={kind}, hash_hex={hash_hex!r})")

    def lookup_matrix_pid(self, hash_hex: str) -> int | None:
        return self._lookup_reverse_pid(1, hash_hex)

    def lookup_leaf_matrix_pid(self, hash_hex: str) -> int | None:
        return self._lookup_reverse_pid(2, hash_hex)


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
    "leaf_matrix",
    "synthesize_leaf_matrix",
    "synthesize_matrix",
    "translate",
]
