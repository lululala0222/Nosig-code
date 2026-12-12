#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SEQ_DIR="$ROOT/third_party/SeQUeNCe-Parallel"
ENV_DIR="$ROOT/third_party/sequence-venv"
EIGEN_SRC="$ROOT/third_party/eigen-src"
EIGEN_PREFIX="$ROOT/third_party/eigen-install"
SEQ_URL="https://github.com/sequence-toolbox/SeQUeNCe-Parallel.git"
SEQ_COMMIT="c976ce809b46b045e747ace68e8bca96783088db"
PYTHON_VERSION=${SEQUENCE_PYTHON:-3.12}
export UV_PYTHON_INSTALL_DIR="$ROOT/third_party/uv-python"

for command in git uv; do
    command -v "$command" >/dev/null || {
        printf 'required command not found: %s\n' "$command" >&2
        exit 1
    }
done

if [[ ! -d "$SEQ_DIR/.git" ]]; then
    if [[ -e "$SEQ_DIR" ]]; then
        printf 'refusing to use non-git path: %s\n' "$SEQ_DIR" >&2
        exit 1
    fi
    git clone --filter=blob:none "$SEQ_URL" "$SEQ_DIR"
fi

if ! git -C "$SEQ_DIR" cat-file -e "$SEQ_COMMIT^{commit}" 2>/dev/null; then
    git -C "$SEQ_DIR" fetch --depth=1 origin "$SEQ_COMMIT"
fi
git -C "$SEQ_DIR" checkout --detach "$SEQ_COMMIT"
actual_commit=$(git -C "$SEQ_DIR" rev-parse HEAD)
if [[ "$actual_commit" != "$SEQ_COMMIT" ]]; then
    printf 'SeQUeNCe-Parallel checkout mismatch: expected %s, got %s\n' \
        "$SEQ_COMMIT" "$actual_commit" >&2
    exit 1
fi

if [[ -x "$ENV_DIR/bin/python" ]]; then
    actual_python=$($ENV_DIR/bin/python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
    if [[ "$actual_python" != "$PYTHON_VERSION" ]]; then
        printf 'existing sequence venv uses Python %s; requested %s\n' \
            "$actual_python" "$PYTHON_VERSION" >&2
        exit 1
    fi
else
    uv venv --python "$PYTHON_VERSION" "$ENV_DIR"
fi
python="$ENV_DIR/bin/python"

# PyPI wheels provide a user-local MPICH runtime and mpi4py, without system MPI.
uv pip install --python "$python" mpi4py mpich

# This repository snapshot has migrated its base SeQUeNCe package to QuTiP 5,
# while parallel/requirements.txt still pins the older QuTiP 4.7.5. Install the
# base package's current quantum runtime dependencies and keep the wheel-backed MPI.
uv pip install --python "$python" \
    'numpy<2' 'scipy<1.15' pandas matplotlib 'qutip>=5.0.4' 'qutip-qip>=0.4' \
    'tqdm>=4.54.0' 'pytest-mpi' networkx gmpy2
uv pip install --python "$python" --no-deps "$SEQ_DIR"
uv pip install --python "$python" --no-deps "$SEQ_DIR/parallel"

# The C++ manager is preferred when a local C++17 compiler and CMake are present.
# Fetch Eigen headers, configure its package files under third_party, then build
# only the manager executable. If any part fails, the run script uses Python QM.
server_kind=python
if command -v cmake >/dev/null && command -v c++ >/dev/null; then
    eigen_ready=true
    if [[ ! -d "$EIGEN_SRC/.git" ]]; then
        if [[ -e "$EIGEN_SRC" ]]; then
            printf 'Eigen source path exists but is not a git checkout: %s\n' "$EIGEN_SRC" >&2
            eigen_ready=false
        else
            git clone --depth=1 --branch 3.4.0 https://gitlab.com/libeigen/eigen.git \
                "$EIGEN_SRC" || eigen_ready=false
        fi
    fi
    if [[ "$eigen_ready" == true ]] &&
       cmake -S "$EIGEN_SRC" -B "$ROOT/third_party/eigen-build" \
            -DCMAKE_INSTALL_PREFIX="$EIGEN_PREFIX" -DBUILD_TESTING=OFF \
            -DCMAKE_EXPORT_NO_PACKAGE_REGISTRY=ON \
            >"$ENV_DIR/eigen-cmake.log" 2>&1 &&
       cmake --install "$ROOT/third_party/eigen-build" \
            >"$ENV_DIR/eigen-install.log" 2>&1 &&
       cmake -S "$SEQ_DIR/parallel/cpp_server" \
            -B "$ROOT/third_party/sequence-cpp-build" \
            -DCMAKE_BUILD_TYPE=Release \
            -DCMAKE_PREFIX_PATH="$EIGEN_PREFIX" \
            >"$ENV_DIR/cpp-configure.log" 2>&1 &&
       cmake --build "$ROOT/third_party/sequence-cpp-build" \
            --target quantum_server_cpp -j2 \
            >"$ENV_DIR/cpp-build.log" 2>&1; then
        server_kind=cpp
    else
        printf 'C++ quantum-manager build failed; see %s/cpp-*.log; using Python QM.\n' "$ENV_DIR" >&2
    fi
else
    printf 'cmake or a C++ compiler is unavailable; using Python QM.\n' >&2
fi

printf '%s\n' "$server_kind" > "$ENV_DIR/quantum-manager-kind"
printf 'SeQUeNCe-Parallel: %s\n' "$actual_commit"
printf 'Python: %s\n' "$($python --version)"
printf 'MPI launcher: %s\n' "$ENV_DIR/bin/mpiexec"
printf 'Quantum manager: %s\n' "$server_kind"
