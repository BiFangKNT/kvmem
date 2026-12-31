#!/usr/bin/env bash
# Run inside a fresh, verified test tree. Share compiler outputs, never a CMake build.
set -euo pipefail
umask 077

cd -P .
inputs=(polystrata.json backends/versions.json backends/personal/manifest.json)
for file in "${inputs[@]}" polystrata/engine/CMakeLists.txt kvmem/CMakeLists.txt; do
    [[ -f $file ]] || {
        echo "Missing $PWD/$file" >&2
        exit 1
    }
done
for path in build BUILD.sha256 target.json; do
    [[ ! -e $path && ! -L $path ]] || {
        echo "Refusing to reuse $PWD/$path" >&2
        exit 1
    }
done

export CC=${CC:-/home/linuxbrew/.linuxbrew/bin/gcc-15}
export CXX=${CXX:-/home/linuxbrew/.linuxbrew/bin/g++-15}
export CUDACXX=${CUDACXX:-/usr/local/cuda/bin/nvcc}
export CUDAHOSTCXX="$CXX"
launcher=$(type -P ccache) || {
    echo "ccache must be on PATH" >&2
    exit 1
}
launcher=$(realpath "$launcher")
export CCACHE_DIR=${CCACHE_DIR:-"${XDG_CACHE_HOME:-$HOME/.cache}/kvmem/polystrata-ccache"}
[[ $CCACHE_DIR == /* ]] || {
    echo "Use an absolute CCACHE_DIR shared by both builds" >&2
    exit 1
}
# Normalize only this test tree. Keep the compiler, flags and target architecture in the key.
export CCACHE_BASEDIR="$PWD"
export CCACHE_COMPILERCHECK=content
export CCACHE_STATSLOG="$PWD/build/ccache.stats"
mkdir build

cmake -S polystrata/engine -B build -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_CUDA_ARCHITECTURES="${CUDA_ARCH:-89}" \
    -DCMAKE_CUDA_HOST_COMPILER="$CXX" -DSTRATA_KVMEM_SOURCE_DIR="$PWD/kvmem" \
    -DCMAKE_C_COMPILER_LAUNCHER="$launcher" -DCMAKE_CXX_COMPILER_LAUNCHER="$launcher" \
    -DCMAKE_CUDA_COMPILER_LAUNCHER="$launcher" \
    -DSTRATA_BUILD_POLY=ON -DSTRATA_BUILD_HY4=OFF -DSTRATA_BUILD_TESTS=OFF \
    -DSTRATA_BUILD_SPLIT=OFF -DSTRATA_ENABLE_CUDA=ON -DSTRATA_Q6K_EXPERTS=ON
time cmake --build build --parallel "${JOBS:-4}" --target strata-poly
ccache --show-log-stats
sha256sum build/strata-poly "${inputs[@]}" >BUILD.sha256
