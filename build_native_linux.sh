#!/bin/sh
# Build a blind_tipl wheel in the PyPA image matching the requested policy.
set -eu

if [ "$#" -ne 2 ]; then
    echo "usage: sh build_native_linux.sh OUTPUT WHEEL_POLICY" >&2
    exit 2
fi

output=$1
policy=$2
case $policy in
    manylinux_2_28_x86_64) libc=gnu ;;
    musllinux_1_2_x86_64) libc=musl ;;
    *) echo "unsupported Linux wheel policy: $policy" >&2; exit 2 ;;
esac

python=${PYTHON:-python3}
auditwheel=${AUDITWHEEL:-auditwheel}
cc=${CC:-cc}
cxx=${CXX:-c++}
jobs=${JOBS:-2}
if ! "$python" -c 'import setuptools, wheel'; then
    echo "Install the pyproject.toml build requirements for $python before this build." >&2
    exit 1
fi
if ! command -v "$auditwheel" >/dev/null; then
    echo "Cannot find auditwheel executable $auditwheel." >&2
    exit 1
fi
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
mkdir -p "$output"
output=$(CDPATH='' cd -- "$output" && pwd)
scratch=$(mktemp -d "$output/.build-XXXXXXXX")
cleanup() {
    if [ "$?" -eq 0 ]; then
        rm -rf -- "$scratch"
    else
        printf 'Native build files retained for diagnosis at %s\n' "$scratch" >&2
    fi
}
trap cleanup EXIT
prefix=$scratch/dependencies
runtime=$scratch/runtime
mkdir -p "$runtime" "$scratch/raw" "$scratch/repaired"

gmp_version=6.3.0
gmp_hash=a3c2b80201b89e68616f4ad30bc66aee4927c3ce50e33929ca819d5c43538898
gmp_archive=$root/gmp-$gmp_version.tar.xz
printf '%s  %s\n' "$gmp_hash" "$gmp_archive" | sha256sum -c -
tar -xJf "$gmp_archive" -C "$scratch"
gmp_source=$scratch/gmp-$gmp_version
cpu_flags='-march=x86-64 -mtune=generic'
(
    cd "$gmp_source"
    CC="$cc" CFLAGS="-std=gnu17 -O2 $cpu_flags" ./configure \
        --build="x86_64-pc-linux-$libc" --prefix="$prefix" --libdir="$prefix/lib" \
        --enable-fat --enable-shared --disable-static
    make -j"$jobs"
    make install
)

cd "$root"
"$cc" -O2 $cpu_flags -fPIC -shared -Wl,-soname,libsqlite3.so.0 \
    -DSQLITE_THREADSAFE=1 -DSQLITE_DEFAULT_SYNCHRONOUS=2 \
    -DSQLITE_DEFAULT_WAL_SYNCHRONOUS=2 -DSQLITE_ENABLE_COLUMN_METADATA \
    Codepp/sqlite3.c -pthread -ldl -lm -o "$prefix/lib/libsqlite3.so.0"
ln -s libsqlite3.so.0 "$prefix/lib/libsqlite3.so"
make -B -j"$jobs" build/d0 SQLITE=1 CC="$cc" CXX="$cxx" \
    CFLAGS="-std=c99 -Os -Wall -Wextra -Wpedantic $cpu_flags" \
    CXXFLAGS="-std=c++17 -O2 -Wall -Wextra -Wpedantic $cpu_flags" \
    CPPFLAGS="-I'$prefix/include'" LDLIBS="-L'$prefix/lib' -lgmp" \
    SQLITE_CFLAGS='-ICodepp' SQLITE_LIBS="-L'$prefix/lib' -lsqlite3"
install -m 755 build/d0 "$runtime/d0"
strip --strip-unneeded "$runtime/d0"
for license in COPYINGv2 COPYINGv3 COPYING.LESSERv3; do
    cp "$gmp_source/$license" "$runtime/GMP-$license"
done
printf 'GMP %s\nhttps://ftp.gnu.org/gnu/gmp/gmp-%s.tar.xz\nSHA-256 %s\n' \
    "$gmp_version" "$gmp_version" "$gmp_hash" >"$runtime/GMP-SOURCE.txt"

BLIND_TIPL_NATIVE_DIR="$runtime" BLIND_TIPL_WHEEL_PLATFORM=linux_x86_64 \
    "$python" -m pip wheel --no-build-isolation --no-deps --wheel-dir "$scratch/raw" .
export LD_LIBRARY_PATH="$prefix/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
"$auditwheel" show "$scratch"/raw/*.whl
"$auditwheel" repair --plat "$policy" --wheel-dir "$scratch/repaired" "$scratch"/raw/*.whl
for wheel in "$scratch"/repaired/*.whl; do
    "$auditwheel" show "$wheel"
    cp "$wheel" "$output/"
done
