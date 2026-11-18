"""Build the standalone HTML console with Emscripten, Wasm GMP and SQLite 3.54.1."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from build_console_emsdk import ensure_emsdk
from build_console_gmp import ensure_gmp


ROOT = Path(__file__).resolve().parent
CODEPP = ROOT / "Codepp"
BUILD = ROOT / "build" / "console-html"
TOOLCHAIN = ROOT / "toolchain"
EXPORTS = [
    "_malloc", "_free",
    "_pid_cache_open", "_pid_cache_close", "_pid_cache_select",
    "_pid_cache_evaluate", "_pid_cache_next", "_pid_cache_leave",
]


def require(path):
    path = path.expanduser().resolve()
    if not path.is_file():
        raise SystemExit(f"Missing build input: {path}")
    return path


def compiler(name, emsdk):
    driver = require(emsdk / "upstream" / "emscripten" / f"{name}.py")
    return [sys.executable, "-B", "-E", str(driver)]


def build(args, stage):
    env = os.environ.copy()
    env["EM_CACHE"] = str(BUILD / "emscripten-cache")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    toolchain = args.toolchain.expanduser().resolve()
    emsdk = args.emsdk or ensure_emsdk(toolchain)
    env["EM_CONFIG"] = str(require(emsdk / ".emscripten"))
    cc, cxx = compiler("emcc", emsdk), compiler("em++", emsdk)

    gmp_prefix = args.gmp or ensure_gmp(BUILD, emsdk, args.jobs, downloads=toolchain / "downloads")
    gmp = require(gmp_prefix / "lib" / "libgmp.a")
    gmp_header = require(gmp_prefix / "include" / "gmp.h")
    require(CODEPP / "sqlite3.h")
    sqlite = require(CODEPP / "sqlite3.c")

    cpp_flags = ["-std=c++17", "-fwasm-exceptions"]
    console_flags = cpp_flags + ([f"-DPID_CONSOLE_{args.mode}"] if args.mode else [])
    build_inputs = [
        (CODEPP / "pid.c", cc, ["-std=c99"]),
        (CODEPP / "console_opfs.c", cc, ["-std=c99"]),
        (sqlite, cc, ["-DSQLITE_THREADSAFE=0", "-DSQLITE_TEMP_STORE=3",
                      "-DSQLITE_OMIT_LOAD_EXTENSION"]),
        *((CODEPP / f"{name}.cpp", cxx, cpp_flags)
          for name in ("d0", "l0_control", "l0_topology", "l0_generic")),
        (CODEPP / "console_web.cpp", cxx, console_flags),
    ]
    common = ["-O2", "-DD0_SQLITE", "-DD0_WEB", "-I", str(CODEPP),
              "-I", str(gmp_header.parent)]

    def compile_source(task):
        source, tool, flags = task
        obj = stage / (source.stem + ".o")
        print(f"Compiling {source.name}", flush=True)
        subprocess.run([*tool, *flags, *common, "-c", str(source), "-o", str(obj)],
                       cwd=ROOT, env=env, check=True)
        return str(obj)

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        objects = list(pool.map(compile_source, build_inputs))

    js = stage / "engine.js"
    print("Linking WebAssembly", flush=True)
    if os.name == "nt":
        # A Windows sandbox can allow the SDK files but deny Node's realpath on a parent directory.
        node_options = env.get("NODE_OPTIONS", "")
        env["NODE_OPTIONS"] = f"{node_options} --preserve-symlinks --preserve-symlinks-main".strip()
    subprocess.run([
        *cxx, *objects, str(gmp), "-O2", "--no-entry", "-fwasm-exceptions",
        "-sMODULARIZE=1", "-sEXPORT_NAME=createPidModule", "-sENVIRONMENT=worker",
        "-sALLOW_MEMORY_GROWTH=1", "-sINITIAL_MEMORY=33554432", "-sMAXIMUM_MEMORY=536870912",
        "-sSTACK_SIZE=4194304", "-sWASM_BIGINT=1", "-sINVOKE_RUN=0", "-sDYNAMIC_EXECUTION=0",
        "-sEXPORTED_FUNCTIONS=" + ",".join(EXPORTS),
        "-sEXPORTED_RUNTIME_METHODS=ccall,stringToUTF8", "-o", str(js),
    ], cwd=ROOT, env=env, check=True)

    template = (ROOT / "console.template.html").read_text(encoding="utf-8")
    worker = js.read_bytes() + b"\n" + (ROOT / "console_worker.js").read_bytes()
    wasm = js.with_suffix(".wasm").read_bytes()
    if not wasm.startswith(b"\0asm"):
        raise SystemExit("The linker did not return WebAssembly.")
    for marker, data in (("__PID_WORKER_B64__", worker), ("__PID_WASM_B64__", wasm)):
        if template.count(marker) != 1:
            raise SystemExit(f"Expected exactly one {marker} in the template.")
        template = template.replace(marker, base64.b64encode(data).decode("ascii"))

    pending = stage / "console.html"
    pending.write_text(template, encoding="utf-8", newline="\n")
    output = BUILD.parent / (f"console-{args.mode.lower()}.html" if args.mode else "console.html")
    pending.replace(output)
    print(f"{output}: {output.stat().st_size:,} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("-D0", dest="mode", action="store_const", const="D0",
                       help="use D0 enumeration (build/console-d0.html)")
    modes.add_argument("-L0", dest="mode", action="store_const", const="L0",
                       help="use L0 enumeration (build/console-l0.html)")
    parser.add_argument("--toolchain", type=Path, default=TOOLCHAIN,
                        help="Emscripten and download cache directory (default: toolchain/)")
    parser.add_argument("--emsdk", type=Path, help="configured Emscripten SDK directory")
    parser.add_argument("--gmp", type=Path, help="use an existing Wasm GMP installation prefix")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")

    BUILD.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=BUILD) as stage:
        try:
            build(args, Path(stage))
        except subprocess.CalledProcessError as error:
            raise SystemExit(f"WebAssembly build failed (exit code {error.returncode}).") from error
        except (OSError, RuntimeError) as error:
            raise SystemExit(f"WebAssembly build failed: {error}") from error


if __name__ == "__main__":
    main()
