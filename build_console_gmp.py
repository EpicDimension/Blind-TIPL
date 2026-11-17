"""Build GNU GMP for the HTML console's wasm32 target."""

from collections import deque
import ctypes
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from typing import BinaryIO
from urllib.request import urlopen


GMP_VERSION = "6.3.0"
GMP_PREFIX = f"gmp-{GMP_VERSION}-wasm32"
GMP_ARCHIVE = f"gmp-{GMP_VERSION}.tar.xz"
GMP_SOURCE_SHA256 = "a3c2b80201b89e68616f4ad30bc66aee4927c3ce50e33929ca819d5c43538898"
MSYS_PACKAGES = (
    ("make.exe", "make-4.4.1-2-x86_64.pkg.tar.zst",
     "2408af61717dae87b00c855b132769a125c708907fc94a46bb16dae076113e5c"),
    ("m4.exe", "m4-1.4.19-2-x86_64.pkg.tar.zst",
     "4a1d296571afa7b8837fd5e227e16c9cb7e26c0f31f03b364e11c1ae8ee2a913"),
)


def _is_wasm_archive(library: BinaryIO) -> bool:
    if library.read(8) != b"!<arch>\n":
        return False
    while entry := library.read(60):
        if len(entry) != 60 or entry[58:] != b"\x60\n":
            return False
        name = entry[:16].strip()
        size_field = entry[48:58].strip()
        if not size_field.isdigit():
            return False
        size = int(size_field)
        start = library.tell()
        if name.startswith(b"#1/"):
            length_field = name[3:]
            if not length_field.isdigit():
                return False
            length = int(length_field)
            if length > min(4096, size):
                return False
            name = library.read(length).rstrip(b"\0")
        if name not in (b"/", b"//", b"/SYM64/") and not name.startswith(b"__.SYMDEF"):
            return start + size - library.tell() >= 8 and library.read(8) == b"\0asm\1\0\0\0"
        library.seek(start + size + size % 2)
    return False


def has_gmp(prefix: Path) -> bool:
    try:
        header = (prefix / "include" / "gmp.h").read_text(encoding="ascii")
        with (prefix / "lib" / "libgmp.a").open("rb") as library:
            if not _is_wasm_archive(library):
                return False
    except (OSError, UnicodeError):
        return False
    major, minor, patch = GMP_VERSION.split(".")
    expected = {"__GNU_MP_VERSION": major, "__GNU_MP_VERSION_MINOR": minor,
                "__GNU_MP_VERSION_PATCHLEVEL": patch, "GMP_LIMB_BITS": "32", "GMP_NAIL_BITS": "0"}
    return all(re.search(rf"^#define\s+{key}\s+{value}\b", header, re.MULTILINE)
               for key, value in expected.items())


def _archive(directory: Path, url: str, checksum: str) -> Path:
    target = directory / url.rsplit("/", 1)[-1]
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == checksum:
        return target
    directory.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {target.name}", flush=True)
    with TemporaryDirectory(dir=directory) as temporary:
        pending = Path(temporary) / target.name
        limit = 8 * 1024 * 1024
        with urlopen(url, timeout=60) as response:
            data = response.read(limit + 1)
        if len(data) > limit or hashlib.sha256(data).hexdigest() != checksum:
            raise RuntimeError(f"Unexpected SHA-256 for {target.name}")
        pending.write_bytes(data)
        try:
            pending.replace(target)
        except OSError:
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != checksum:
                raise
    return target


def _windows_git() -> tuple[Path, Path]:
    roots = [Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git"]
    git = shutil.which("git")
    if git:
        roots.extend(Path(git).resolve().parents[:3])
    for root in roots:
        shell = root / "usr" / "bin" / "bash.exe"
        zstd = root / "mingw64" / "bin" / "libzstd.dll"
        if shell.is_file() and zstd.is_file():
            return shell, zstd
    raise RuntimeError("Building GMP on Windows requires the x64 Git for Windows distribution.")


def _msys_binary(archive: Path, name: str, zstd: Path) -> bytes:
    # Python 3.11 Windows has no stdlib Zstandard decoder. Git for Windows ships one.
    with os.add_dll_directory(str(zstd.parent)):
        lib = ctypes.CDLL(str(zstd))
    lib.ZSTD_decompressBound.argtypes = (ctypes.c_char_p, ctypes.c_size_t)
    lib.ZSTD_decompressBound.restype = ctypes.c_ulonglong
    lib.ZSTD_decompress.argtypes = (ctypes.c_void_p, ctypes.c_size_t,
                                    ctypes.c_char_p, ctypes.c_size_t)
    lib.ZSTD_decompress.restype = ctypes.c_size_t
    compressed = archive.read_bytes()
    bound = lib.ZSTD_decompressBound(compressed, len(compressed))
    if not 0 < bound <= (32 << 20):
        raise RuntimeError(f"Unexpected expanded size for {archive.name}")
    data = ctypes.create_string_buffer(bound)
    size = lib.ZSTD_decompress(data, bound, compressed, len(compressed))
    if not 0 < size <= bound:
        raise RuntimeError(f"Cannot decompress {archive.name}")
    with tarfile.open(fileobj=BytesIO(data.raw[:size])) as bundle:
        binary = bundle.extractfile("usr/bin/" + name)
        if binary is None:
            raise RuntimeError(f"{archive.name} does not contain {name}")
        return binary.read()


def _windows_linker(env: dict[str, str]) -> str:
    if not env.get("INCLUDE") or not env.get("LIB"):
        locator = (Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
                   / "Microsoft Visual Studio" / "Installer" / "vswhere.exe")
        if not locator.is_file():
            raise RuntimeError("Building GMP on Windows requires the Visual Studio x64 C++ tools.")
        installation = subprocess.check_output(
            [str(locator), "-latest", "-products", "*", "-requires",
             "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property",
             "installationPath", "-utf8"], encoding="utf-8").strip()
        setup = Path(installation) / "VC/Auxiliary/Build/vcvars64.bat"
        if not installation or not setup.is_file():
            raise RuntimeError("The Visual Studio x64 C++ environment was not found.")
        shell = env.get("COMSPEC", "cmd.exe")
        if re.search(r'[%"\n\r]', str(setup)):
            raise RuntimeError("Unsupported character in the Visual Studio path.")
        command = f'"{shell}" /d /v:off /s /c "call "{setup}" >nul && "{shell}" /d /u /v:off /c set"'
        values = subprocess.check_output(command, executable=shell, encoding="utf-16le")
        for row in values.splitlines():
            key, separator, value = row.partition("=")
            if key and separator:
                env[key.upper()] = value
    vc_tools = env.get("VCTOOLSINSTALLDIR")
    linker = (str(Path(vc_tools) / "bin/Hostx64/x64/link.exe") if vc_tools
              else shutil.which("link.exe", path=env.get("PATH")))
    if not linker or not Path(linker).is_file():
        raise RuntimeError("The Visual Studio x64 linker was not found.")
    return linker


def _build_gmp(source: Path, workspace: Path, emsdk: Path, jobs: int,
               downloads: Path, cache: Path) -> None:
    tools = workspace / "tools"
    tools.mkdir()
    env = os.environ.copy()
    # Configure embeds srcdir in C includes. A relative path works for both Bash and native Clang.
    env.update(PID_GMP_EMSDK=str(emsdk), PID_GMP_PYTHON=sys.executable,
               PID_GMP_TOOLS=str(tools), PID_GMP_SOURCE="../" + source.name,
               EM_CONFIG=str(emsdk / ".emscripten"), EM_CACHE=str(cache),
               PYTHONDONTWRITEBYTECODE="1")
    configure_args = []
    paths = ""
    if os.name == "nt":
        shell, zstd = _windows_git()
        env["PID_GMP_LINKER"] = _windows_linker(env)
        node_options = env.get("NODE_OPTIONS", "")
        env["NODE_OPTIONS"] = f"{node_options} --preserve-symlinks --preserve-symlinks-main".strip()
        for name, package, checksum in MSYS_PACKAGES:
            archive = _archive(downloads, f"https://repo.msys2.org/msys/x86_64/{package}", checksum)
            (tools / name).write_bytes(_msys_binary(archive, name, zstd))
        configure_args.append("--build=x86_64-pc-msys")
        paths = """export PATH="/usr/bin:$PATH"
export PID_GMP_EMSDK="$(cygpath -u "$PID_GMP_EMSDK")"
export PID_GMP_PYTHON="$(cygpath -u "$PID_GMP_PYTHON")"
export PID_GMP_TOOLS="$(cygpath -u "$PID_GMP_TOOLS")"
export PID_GMP_CLANG="$PID_GMP_EMSDK/upstream/bin/clang.exe"
"""
        host_cc = tools / "host-cc"
        host_cc.write_text('#!/usr/bin/env bash\n'
                           'exec "$PID_GMP_CLANG" "--ld-path=$PID_GMP_LINKER" "$@"\n',
                           encoding="utf-8", newline="\n")
        host_cc.chmod(0o755)
        env["CC_FOR_BUILD"] = "host-cc"
    else:
        shell = shutil.which("bash")
        if not shell or any(shutil.which(tool) is None for tool in ("make", "m4", "cc")):
            raise RuntimeError("Building GMP from source requires bash, GNU make, m4 and a C compiler.")
        env["CC_FOR_BUILD"] = "cc"
    wrapper = tools / "emcc"
    wrapper.write_text('#!/usr/bin/env bash\nexec "$PID_GMP_PYTHON" -B -E '
                       '"$PID_GMP_EMSDK/upstream/emscripten/emcc.py" "$@"\n',
                       encoding="utf-8", newline="\n")
    wrapper.chmod(0o755)
    recipe = "set -eu\n" + paths + """jobs=$1
shift
export PATH="$PID_GMP_TOOLS:$PID_GMP_EMSDK/upstream/bin:$PATH"
export CC=emcc AR=llvm-ar LD=wasm-ld NM=llvm-nm RANLIB=llvm-ranlib CFLAGS=-O2
export CONFIG_SITE=/dev/null
bash "$PID_GMP_SOURCE/configure" "$@" --host=wasm32-unknown-emscripten \
    --disable-assembly --disable-shared --enable-static
make -j"$jobs"
"""
    log = workspace / "build.log"
    with log.open("wb") as output:
        result = subprocess.run([str(shell), "--noprofile", "--norc", "-c", recipe, "gmp-build",
                                 str(jobs), *configure_args], cwd=workspace, env=env,
                                stdout=output, stderr=subprocess.STDOUT)
    if result.returncode:
        with log.open(encoding="utf-8", errors="replace") as output:
            diagnostics = "".join(deque(output, maxlen=40)).rstrip()
        raise RuntimeError(f"GMP configuration or compilation failed ({result.returncode}).\n{diagnostics}")


def ensure_gmp(build_dir: Path, emsdk: Path, jobs: int, *, downloads: Path) -> Path:
    build_dir = build_dir.resolve()
    prefix = build_dir / GMP_PREFIX
    if has_gmp(prefix):
        return prefix

    archive = Path(__file__).resolve().with_name(GMP_ARCHIVE)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != GMP_SOURCE_SHA256:
        raise RuntimeError(f"Unexpected SHA-256 for {archive.name}")

    build_dir.mkdir(parents=True, exist_ok=True)
    print(f"Building GMP {GMP_VERSION} for WebAssembly", flush=True)
    with TemporaryDirectory(prefix="gmp-build-", dir=build_dir) as temporary:
        stage = Path(temporary)
        with tarfile.open(archive, "r:xz") as bundle:
            # Older Python 3.10 lacks filters. The exact upstream archive was verified above.
            if hasattr(tarfile, "data_filter"):
                bundle.extractall(stage, filter="data")
            else:
                bundle.extractall(stage)
        workspace = stage / "obj"
        workspace.mkdir()
        _build_gmp(stage / f"gmp-{GMP_VERSION}", workspace, emsdk.resolve(), jobs,
                   downloads, build_dir / "emscripten-cache")
        ready = stage / GMP_PREFIX
        (ready / "include").mkdir(parents=True)
        (ready / "lib").mkdir()
        shutil.copyfile(workspace / "gmp.h", ready / "include" / "gmp.h")
        shutil.copyfile(workspace / ".libs" / "libgmp.a", ready / "lib" / "libgmp.a")
        if not has_gmp(ready):
            raise RuntimeError("GMP did not produce the expected wasm32 library.")
        try:
            ready.rename(prefix)
        except OSError:
            if has_gmp(prefix):
                return prefix
            if not prefix.is_dir() or prefix.resolve() != prefix:
                raise
            prefix.rename(stage / "incomplete")
            ready.rename(prefix)
    return prefix
