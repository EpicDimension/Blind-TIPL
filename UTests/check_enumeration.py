"""Experimento independiente de la regla de cierre; no valida el codec real.

El modelo contiene una o dos hojas, una o dos formas CALL sin operandos,
cuerpos no vacios y RETURN ultimo, disponible solo dentro de un hijo y
despues de su primera instruccion. El primer selector hijo usa n, los demas
usan n-1; cada RETURN explicito suma 1 al cociente, en cualquier profundidad.

Prueba: en un hijo con K opciones, RETURN ultimo equivale exactamente a
n = K * n_padre. Por tanto el escritor emite digito 0 de radix K para RETURN.
Las demas decisiones son las inversas habituales de divmod. Un recorrido
prefijo del arbol fija todos los estados y radices. Los RETURN terminales
aportan solo ceros altos: EOF los cierra. Un RETURN no terminal tiene una
continuacion positiva, incluso si esta comienza por otro RETURN. Esta regla
resuelve toda cascada. La primera instruccion hija es obligatoria y excluye
RETURN, asi que cursor 0 produce la hoja minima y nunca un cuerpo vacio.
Estas identidades demuestran ambas inversas, no solo los ejemplos finitos.

El decoder de referencia aplica literalmente resta/divmod/suma; el encoder
usa un acumulador de digitos y pesos, incluido digito cero para cada cierre.
No se importa ningun modulo del sistema PID ni de proyectos anteriores.
"""

from __future__ import annotations
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import argparse
from functools import lru_cache
import json
from time import perf_counter


# Hoja: entero. CALL: (tipo_de_call, cuerpo). Programa/cuerpo: tupla no vacia.
Tree = tuple


def decode(n: int, leaves: int, calls: int, limit: int | None,
           returns: list | None = None) -> Tree:
    """Decoder literal del modelo; returns recoge (profundidad, q, q+1)."""
    if n < 1:
        raise ValueError("PID positivo requerido")
    root: list = []
    stack = [root]
    first = False
    while n or first:
        depth = len(stack) - 1
        opening = calls if limit is None or depth < limit else 0
        ordinary = leaves + opening
        can_return = depth > 0 and not first
        radix = ordinary + can_return
        if not first:
            n -= 1
        n, kind = divmod(n, radix)
        first = False
        if can_return and kind == ordinary:
            before = n
            n += 1
            if returns is not None:
                returns.append((depth, before, n))
            stack.pop()
        elif kind < leaves:
            stack[-1].append(kind)
        else:
            child: list = []
            stack[-1].append((kind - leaves, child))
            stack.append(child)
            first = True

    def freeze(body: list) -> Tree:
        return tuple(item if isinstance(item, int)
                     else (item[0], freeze(item[1])) for item in body)

    return freeze(root)


def encode(tree: Tree, leaves: int, calls: int, limit: int | None) -> int:
    """Escritor independiente: acumula digitos mixtos, RETURN = digito cero."""
    value, weight = 0, 1

    def walk(body: Tree, depth: int) -> None:
        nonlocal value, weight
        if not body:
            raise ValueError("Cuerpo vacio")
        opening = calls if limit is None or depth < limit else 0
        ordinary = leaves + opening
        for index, item in enumerate(body):
            first = depth > 0 and index == 0
            radix = ordinary + (depth > 0 and not first)
            if isinstance(item, int):
                if not 0 <= item < leaves:
                    raise ValueError("Hoja fuera del alfabeto")
                kind = item
            else:
                call, child = item
                if not 0 <= call < opening:
                    raise ValueError("CALL fuera del alfabeto")
                kind = leaves + call
            value += (kind + (not first)) * weight
            weight *= radix
            if not isinstance(item, int):
                walk(child, depth + 1)
        if depth:
            # Todos los cierres se escriben. Los ceros finales no cambian value.
            weight *= ordinary + 1

    walk(tree, 0)
    return value


def small_trees(leaves: int, calls: int, limit: int | None):
    """Generador exhaustivo por numero total de hojas y nodos CALL."""
    @lru_cache(maxsize=None)
    def trees(size: int, depth: int = 0) -> tuple[Tree, ...]:
        if size == 0:
            return ((),)
        result = []
        for tail in trees(size - 1, depth):
            result.extend((leaf,) + tail for leaf in range(leaves))
        if limit is None or depth < limit:
            for child_size in range(1, size):
                for body in trees(child_size, depth + 1):
                    for tail in trees(size - child_size - 1, depth):
                        result.extend(((call, body),) + tail
                                      for call in range(calls))
        return tuple(result)

    return trees


def closure_examples() -> dict:
    """Finales abiertos, cierre seguido de hoja minima y cascadas explicitas."""
    checked = []
    for depth in range(1, 9):
        body = (0,)
        for _ in range(depth):
            body = ((0, body),)
        for continuation in (False, True):
            tree = body + ((0,) if continuation else ())
            returns: list = []
            pid = encode(tree, 2, 2, None)
            assert decode(pid, 2, 2, None, returns) == tree
            expected_depths = list(range(depth, 0, -1)) if continuation else []
            assert [item[0] for item in returns] == expected_depths
            assert all(after == quotient + 1
                       for _, quotient, after in returns)
            checked.append({"depth": depth, "continuation": continuation,
                            "returns": len(returns), "pid": pid})
    return {"cases": len(checked), "max_cascade": 8,
            "uniform_plus_one": True}


def run(count: int, max_size: int) -> dict:
    started = perf_counter()
    scans, exhaustive = [], []
    for leaves in (1, 2):
        for calls in (1, 2):
            for limit in (0, 1, 2, None):
                name = "unlimited" if limit is None else f"L{limit}"
                # Con una sola hoja L0, expandir PID 1..N cuesta N(N+1)/2.
                # El barrido grande usa dos hojas; todos los alfabetos pequenos
                # se cubren exhaustivamente por arbol y en los casos de radix 1.
                if leaves == 2:
                    seen = set()
                    for pid in range(1, count + 1):
                        tree = decode(pid, leaves, calls, limit)
                        assert tree not in seen, (leaves, calls, limit, pid)
                        assert encode(tree, leaves, calls, limit) == pid
                        seen.add(tree)
                    scans.append({"leaves": leaves, "calls": calls,
                                  "limit": name, "pids": count})

                trees = small_trees(leaves, calls, limit)
                seen_pids = set()
                checked = 0
                for size in range(1, max_size + 1):
                    bodies = trees(size)
                    assert len(set(bodies)) == len(bodies)
                    for tree in bodies:
                        pid = encode(tree, leaves, calls, limit)
                        assert pid >= 1
                        assert pid not in seen_pids, (tree, pid)
                        assert decode(pid, leaves, calls, limit) == tree
                        seen_pids.add(pid)
                        checked += 1
                exhaustive.append({"leaves": leaves, "calls": calls,
                                   "limit": name, "trees": checked})

    # Caso radix 1: sin CALL y con una hoja, cada seleccion hace n -> n-1.
    # Ademas de la identidad algebraica, se expanden tamanos modestos.
    unary_sizes = tuple(range(1, 65)) + (255, 1024)
    for size in unary_sizes:
        tree = (0,) * size
        assert decode(size, 1, 2, 0) == tree
        assert encode(tree, 1, 2, 0) == size
    return {"scope": "independent operand-free structural model only",
            "ok": True, "count_per_scan": count, "max_tree_size": max_size,
            "pid_scans": scans, "exhaustive_ast": exhaustive,
            "unary_radix_one_cases": len(unary_sizes),
            "closures": closure_examples(),
            "seconds": round(perf_counter() - started, 3)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=25000)
    parser.add_argument("--max-size", type=int, default=6)
    args = parser.parse_args()
    if args.count < 1 or args.max_size < 1:
        parser.error("--count y --max-size deben ser positivos")
    print(json.dumps(run(args.count, args.max_size), separators=(",", ":")))


if __name__ == "__main__":
    main()
