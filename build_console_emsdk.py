"""Install the pinned official Emscripten SDK for the HTML console."""

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile


VERSION = "4.0.23"
SDK_DIR = f"emsdk-{VERSION}"
SDK_URL = f"https://codeload.github.com/emscripten-core/emsdk/zip/refs/tags/{VERSION}"
SDK_SHA256 = "0e18169a4dfe3e25f0e864c43480e10772f7736e00b50b7b4cffe2a375212961"


def _installed(sdk: Path) -> bool:
    upstream = sdk / "upstream"
    compiler = upstream / "emscripten"
    suffix = ".exe" if os.name == "nt" else ""
    required = (
        sdk / ".emscripten",
        compiler / "emcc.py",
        compiler / "em++.py",
        upstream / "bin" / f"clang{suffix}",
        upstream / "bin" / f"wasm-opt{suffix}",
    )
    if not all(path.is_file() for path in required):
        return False
    try:
        version = (compiler / "emscripten-version.txt").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return version.strip().strip('"') == VERSION


def _unpack_launcher(staging: Path) -> Path:
    print(f"Downloading the Emscripten {VERSION} installer", flush=True)
    try:
        with urlopen(SDK_URL, timeout=60) as response:
            archive = response.read(1024 * 1024)
    except OSError as error:
        raise SystemExit(f"Could not download the Emscripten installer from {SDK_URL}: {error}") from error
    if sha256(archive).hexdigest() != SDK_SHA256:
        raise SystemExit(f"Emscripten {VERSION} installer SHA-256 mismatch.")
    with ZipFile(BytesIO(archive)) as package:
        package.extractall(staging)
    return staging / SDK_DIR


def ensure_emsdk(toolchain: Path) -> Path:
    """Reuse the SDK or install it in a temporary directory before publishing it."""
    toolchain = toolchain.expanduser().resolve()
    sdk = toolchain / SDK_DIR
    if sdk.exists():
        if _installed(sdk):
            return sdk
        raise SystemExit(f"Incomplete Emscripten {VERSION} SDK at {sdk}. Move it aside and retry.")

    toolchain.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="emsdk-install-", dir=toolchain) as temporary:
        staged_sdk = _unpack_launcher(Path(temporary))
        launcher = [sys.executable, "-B", "-E", str(staged_sdk / "emsdk.py")]
        for action in ("install", "activate"):
            try:
                subprocess.run([*launcher, action, VERSION], cwd=staged_sdk, check=True)
            except subprocess.CalledProcessError as error:
                raise SystemExit(f"Emscripten {VERSION} {action} failed (exit {error.returncode}).") from error
        if not _installed(staged_sdk):
            raise SystemExit(f"The Emscripten {VERSION} installer produced an incomplete SDK.")
        try:
            staged_sdk.rename(sdk)
        except OSError:
            if not _installed(sdk):
                raise
    return sdk
