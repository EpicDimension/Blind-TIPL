"""Command-line compiler and optional engine adapter."""

import argparse
import json
import sys
from pathlib import Path

from . import compile_expression, compile_programs, compile_tree, decompile, format_program, format_tree
from .decimal_io import format_decimal, parse_decimal
from .imports import read_source
from .syntax import Token


def _read(path, *, character_limit=None):
    token = Token("", 1, 1, _source_name(path))
    if path == "-":
        return read_source(sys.stdin, token, character_limit, strip_bom=True)
    with Path(path).open(encoding="utf-8-sig") as source:
        return read_source(source, token, character_limit)


def _source_name(path):
    return "<stdin>" if path == "-" else str(path)


def _json(value):
    print(json.dumps(value, separators=(",", ":")))


def _evaluator(args):
    from .backends import GmpEvaluator, PythonEvaluator

    path = args.gmp
    if args.bundled_gmp:
        from pid_system._gmp import bundled_gmp_executable

        path = bundled_gmp_executable()
    options = {"max_instructions": None, "max_bits": None} if args.unbounded else {}
    return PythonEvaluator(**options) if path is None else GmpEvaluator(path, **options)


def _evaluation_options(parser):
    backend = parser.add_mutually_exclusive_group()
    backend.add_argument("--gmp", metavar="EXE")
    backend.add_argument("--bundled-gmp", action="store_true", help="use the GMP executable from this wheel")
    parser.add_argument("--unbounded", action="store_true",
                        help="disable the execution budget for trusted scripts or programs")


def _optimization_option(parser):
    parser.add_argument("--no-optimize", dest="optimize", action="store_false",
                        help="retain the expanded expression tree")


def _argument_parser():
    parser = argparse.ArgumentParser(
        prog="compiler",
        epilog="To execute a script, use compiler FILE [--gmp EXE | --bundled-gmp] [--no-optimize] [--unbounded].",
    )
    kinds = parser.add_subparsers(dest="kind", required=True)

    tree = kinds.add_parser("tree").add_subparsers(dest="action", required=True)
    for action in ("compile", "format"):
        tree.add_parser(action).add_argument("file")
    tree.add_parser("decompile").add_argument("pid")

    program = kinds.add_parser("program").add_subparsers(dest="action", required=True)
    for action in ("compile", "format"):
        program.add_parser(action).add_argument("file")
    run = program.add_parser("run")
    run.add_argument("file")
    run.add_argument("name")
    run.add_argument("values", nargs="*", type=parse_decimal)
    _evaluation_options(run)

    expression = kinds.add_parser("expr").add_subparsers(dest="action", required=True)
    for action in ("compile", "run"):
        command = expression.add_parser(action)
        command.add_argument("file", nargs="?", help="program definitions, or - for stdin")
        command.add_argument("expression")
        _optimization_option(command)
        if action == "compile":
            command.add_argument("--name", default="$result")
            command.add_argument("--text", action="store_true", help="emit a closed program definition")
        else:
            _evaluation_options(command)
    return parser


def _interpreter_parser():
    parser = argparse.ArgumentParser(prog="compiler")
    parser.add_argument("file", help="script with definitions and expressions, or - for stdin")
    _evaluation_options(parser)
    _optimization_option(parser)
    return parser


def _run_script(args):
    from .script import DEFAULT_MAX_INSTRUCTIONS, _source_character_limit, run_script

    path = None if args.file == "-" else Path(args.file).resolve()
    character_limit = _source_character_limit(None if args.unbounded else DEFAULT_MAX_INSTRUCTIONS)
    source = _read("-" if path is None else path, character_limit=character_limit)
    evaluator = _evaluator(args)
    results = run_script(source, evaluator, optimize=args.optimize, path=path)
    with evaluator.session():
        for values in results:
            print(" ".join(map(format_decimal, values)), flush=True)


def _run(args):
    if args.kind == "tree":
        if args.action == "decompile":
            sys.stdout.write(decompile(parse_decimal(args.pid)))
        elif args.action == "compile":
            pid, _ = compile_tree(_read(args.file), source_name=_source_name(args.file))
            print(format_decimal(pid))
        else:
            sys.stdout.write(format_tree(_read(args.file), source_name=_source_name(args.file)))
        return

    if args.kind == "expr":
        programs = {} if args.file is None else compile_programs(
            _read(args.file), source_name=_source_name(args.file), allow_empty=True)
        program = compile_expression(args.expression, programs, name=getattr(args, "name", "$result"),
                                     optimize=args.optimize)
        if args.action == "run":
            with _evaluator(args).session() as evaluator:
                _json(list(map(format_decimal, program.evaluate(evaluator))))
        elif args.text:
            sys.stdout.write(format_program(program))
        else:
            _json(program.to_dict())
        return

    programs = compile_programs(_read(args.file), source_name=_source_name(args.file))
    if args.action == "compile":
        artifacts = [program.to_dict() for program in programs.values()]
        _json(artifacts[0] if len(artifacts) == 1 else artifacts)
    elif args.action == "format":
        sys.stdout.write("\n".join(map(format_program, programs.values())))
    else:
        if args.name not in programs:
            raise ValueError(f"unknown program {args.name!r}")
        with _evaluator(args).session() as evaluator:
            _json(list(map(format_decimal, programs[args.name].evaluate(evaluator, args.values))))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    interpreter = bool(argv) and argv[0] not in {"tree", "program", "expr", "-h", "--help"}
    parser = _interpreter_parser() if interpreter else _argument_parser()
    args = parser.parse_args(argv)
    try:
        (_run_script if interpreter else _run)(args)
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
