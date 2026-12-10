#!/usr/bin/env bash
# Install atlascc and the tools it runs into .atlascc beside this file (or into $ATLASCC_PREFIX).
# Needs Linux x86-64, bash, git, and conda, mamba, or micromamba on PATH.
set -euo pipefail

TORCH_INDEX=https://download.pytorch.org/whl/cpu

HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
L=$HERE/locks
SOURCES=$HERE/sources
P=${ATLASCC_PREFIX:-$HERE/.atlascc}
no_space() {  # the conda-forge compilers cannot run from a prefix whose path contains whitespace
  case "$1" in *[[:space:]]*)
    echo "atlascc setup: the install prefix $1 contains whitespace, which the conda-forge compilers cannot run from; set ATLASCC_PREFIX to a path without spaces" >&2
    exit 1;;
  esac
}
no_space "$P"
mkdir -p "$P"
P=$(cd -- "$P" && pwd -P)
no_space "$P"
base=$P
LOG=/dev/null
source "$HERE/scripts/pins.sh"
step() { echo "atlascc setup: $*" | tee -a "$LOG"; }
die() { echo "atlascc setup: $*" | tee -a "$LOG" >&2; exit 1; }
q() { printf '%q' "$1"; }  # shell-quote one path

test "$(uname -s)-$(uname -m)" = Linux-x86_64 || die "only Linux x86-64 is supported"
command -v git > /dev/null || die "git is required"
CONDA=${ATLASCC_CONDA:-}
if test -z "$CONDA"; then
  for candidate in micromamba mamba conda; do
    if command -v "$candidate" > /dev/null; then CONDA=$(command -v "$candidate"); break; fi
  done
fi
test -n "$CONDA" || die "conda, mamba, or micromamba is required (Miniforge provides conda and mamba)"
# Publish only completed installs. Each build owns a new directory, so a retry
# or a changed revision can leave the prior install and unrelated files intact.
exec {prefix_lock}< "$base"
flock "$prefix_lock"
manifest=$base/.atlascc-manifest
previous=
if [[ -L $manifest || -e $manifest ]]; then
  previous=$(readlink -- "$manifest") || die "unrecognized install manifest at $manifest"
  [[ $previous =~ ^install\.[[:alnum:]]{8}/manifest$ && ! -L $base/${previous%/*} &&
     ! -L $base/$previous && -f $base/$previous &&
     -f $base/${previous%/*}/.done-setup ]] || die "unrecognized install manifest at $manifest"
fi

source_pin() { git -C "$SOURCES/$1" rev-parse HEAD; }
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV CONDA_PREFIX ATLAS_MODEL_CHECKER
revision=$(git -C "$HERE" rev-parse HEAD)
conda_pins=$(conda_fingerprint "$HERE")
pins=$(recorded_pins "$HERE")
build_pins=$(build_fingerprint "$HERE" /dev/stdin <<< "$pins")
install_record=$(printf '%s\n' "$HERE" "$revision" "$conda_pins" "$build_pins")
if [[ -n $previous && $(cat "$base/$previous") = "$install_record" &&
      $(checkout_pins "$HERE") = "$pins" ]]; then
  step "already installed at $base/${previous%/*}"
  exit 0
fi

P=$(mktemp -d "$base/install.XXXXXXXX")
LOG=$P/setup.log
step "prefix $P, package manager $CONDA"
printf '%s\n' "$install_record" > "$P/manifest"
printf '%s\n' "$conda_pins" > "$P/.pins-conda"
printf '%s\n' "$build_pins" > "$P/.pins-build"
export PYTHONNOUSERSITE=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
export CONDA_PKGS_DIRS=$P/conda-pkgs MAMBA_ROOT_PREFIX=$P/mamba-root
export PIP_CACHE_DIR=$P/cache/pip XDG_CACHE_HOME=$P/cache TMPDIR=$P/tmp
mkdir -p "$TMPDIR" "$P/bin" "$P/wheels"
"$HERE/scripts/submodules.sh" >> "$LOG" 2>&1 || die "initializing submodules failed; see $LOG"
[[ $(checkout_pins "$HERE") = "$pins" ]] || die "submodule revisions differ"

# Conda environments come from explicit lock files: exact package files, each checked against its MD5 digest.
env_create() {  # env_create NAME
  step "creating the $1 environment"
  "$CONDA" create -y -q -p "$P/envs/$1" --file "$L/conda-$1.txt" >> "$LOG" 2>&1 \
    || die "creating the $1 environment failed; see $LOG"
}
pip_locked() {  # pip_locked PYTHON LOCK: exact versions, each wheel checked against its SHA-256
  "$1" -m pip install -q --require-hashes --no-deps --only-binary :all: --extra-index-url "$TORCH_INDEX" -r "$L/$2"
}

# 1. Toolchains: CMake, Ninja, and a C++ compiler to build LLVM and atlas-opt; the RISC-V tools; Python 3.14 and the
#    C compiler the exactness checker is qualified with.
env_create build
env_create riscv
env_create checker
B=$P/envs/build C=$P/envs/checker R=$P/envs/riscv
for tool in gcc ar ld objcopy; do
  test -x "$R/riscv-tools/bin/riscv64-unknown-elf-$tool" || die "riscv64-unknown-elf-$tool is missing from $R/riscv-tools/bin"
  ! ldd "$R/riscv-tools/bin/riscv64-unknown-elf-$tool" | grep -q 'not found' || die "riscv64-unknown-elf-$tool cannot load its libraries"
done
for tool in cmake make ninja dtc; do ln -sfn "$B/bin/$tool" "$P/bin/$tool"; done
# Deployment compiles native host C with gcc and the Spike plugin with g++.
ln -sfn "$B/bin/x86_64-conda-linux-gnu-gcc" "$P/bin/gcc"
ln -sfn "$B/bin/x86_64-conda-linux-gnu-g++" "$P/bin/g++"
# Authored applications compile their native host code with ATLAS_AUTHORED_HOST_CC.
ln -sfn "$C/bin/x86_64-conda-linux-gnu-gcc" "$P/bin/cc"

# Merlin's pinned LLVM and MLIR, built by Merlin's tools/build-llvm.sh once per LLVM commit and shared by the installs
# under this prefix. Its tools use the cache's own locked build environment for runtime libraries.
llvm_pin=$(git -C "$SOURCES/merlin" rev-parse HEAD:third_party/llvm-project)
llvm_cache=$base/llvm/$llvm_pin
llvm=$llvm_cache/install
if [[ ! -f $llvm/.done-llvm ]]; then
  step "building LLVM $llvm_pin with Merlin's tools/build-llvm.sh (see $LOG)"
  E=$llvm_cache/env
  { rm -rf -- "$E" &&
    "$CONDA" create -y -q -p "$E" --file "$L/conda-build.txt" &&
    "$HERE/scripts/submodules.sh" llvm &&
    ( export PATH=$E/bin:$PATH CC=$E/bin/x86_64-conda-linux-gnu-cc CXX=$E/bin/x86_64-conda-linux-gnu-c++
      nice -n 10 "$SOURCES/merlin/tools/build-llvm.sh" "$llvm" ); } >> "$LOG" 2>&1 || die "building LLVM failed; see $LOG"
  touch "$llvm/.done-llvm"
fi
if [[ -d $llvm_cache/llvm-build ]]; then
  find "$llvm_cache/llvm-build" \( -iname '*hammer*' -o -iname '*vlsi*' -o -iname '*tstech16c*' -o -iname '*tstech16i*' \) \
    -prune -o -print0 | sort -zr | xargs -0r rm -d --
fi

# Build the compiler wheel against that LLVM.
atlas_source=$P/atlas-source
step "building the atlas-mlir wheel and atlas-opt (see $LOG)"
( export PATH=$P/bin:$B/bin:$PATH CC=$B/bin/x86_64-conda-linux-gnu-cc CXX=$B/bin/x86_64-conda-linux-gnu-c++
  stage=$atlas_source
  mkdir "$stage"
  revision=$(source_pin atlas-mlir)
  git -C "$SOURCES/atlas-mlir" archive "$revision" -- . "${git_excludes[@]}" | tar -xf - -C "$stage"
  printf '%s\n' "$revision" > "$stage/SOURCE_REVISION"
  export CMAKE_ARGS="-DMLIR_DIR=$(q "$llvm/lib/cmake/mlir") -DLLVM_DIR=$(q "$llvm/lib/cmake/llvm")"
  export CMAKE_BUILD_PARALLEL_LEVEL=${CMAKE_BUILD_PARALLEL_LEVEL:-4}
  pip_locked "$B/bin/python" pip-build.txt
  "$B/bin/python" -m pip wheel -q --no-deps --no-build-isolation -w "$P/wheels" "$stage"
) >> "$LOG" 2>&1
WHEEL=$(ls "$P"/wheels/atlas_mlir-*.whl)

# 3a. Spike, which `atlascc run --simulate` runs the host program on. The locked riscv-tools package has none, so it is
#     built from its pinned checkout with the build environment's compiler, linked against that environment's C++
#     runtime, outside the source checkout.
S=$P/spike
step "building Spike from riscv-isa-sim $(source_pin riscv-isa-sim)"
mkdir -p "$P/build/spike"
( cd "$P/build/spike"
  export PATH=$P/bin:$B/bin:$PATH CC=$B/bin/x86_64-conda-linux-gnu-cc CXX=$B/bin/x86_64-conda-linux-gnu-c++
  export LDFLAGS="-Wl,-rpath,$B/lib"
  "$SOURCES/riscv-isa-sim/configure" --prefix="$S" --without-boost --without-boost-asio --without-boost-regex &&
    make -j"${CMAKE_BUILD_PARALLEL_LEVEL:-4}" && make install ) >> "$LOG" 2>&1 || die "building Spike failed; see $LOG"
test -x "$S/bin/spike" && test -f "$S/include/riscv/extension.h" || die "Spike is missing from $S"
! ldd "$S/bin/spike" | grep -q 'not found' || die "Spike cannot load its libraries"

# 4. Install the submodule capture stack without resolving upstream Git URLs.
step "installing atlascc and its capture stack"
exporter_source=$TMPDIR/atlas-torchao
mkdir "$exporter_source"
git -C "$SOURCES/atlas-torchao" archive "$(source_pin atlas-torchao)" -- . "${git_excludes[@]}" |
  tar -xf - -C "$exporter_source"
"$B/bin/python" -m venv "$P/venv"
{ pip_locked "$P/venv/bin/python" pip-compiler.txt &&
  "$P/venv/bin/python" -m pip install -q --no-deps --no-build-isolation -e "$SOURCES/merlin" -e "$SOURCES/model2MLIR" &&
  "$P/venv/bin/python" -m pip install -q --no-deps --no-build-isolation "$exporter_source" &&
  "$P/venv/bin/python" -m pip install -q --no-deps "$WHEEL[oot]" &&
  "$P/venv/bin/python" -m pip install -q --no-deps --no-build-isolation "$HERE"; } >> "$LOG" 2>&1 \
  || die "installing atlascc failed; see $LOG"

# 5. The checker environment runs the pinned numerical model on Python 3.14.
step "installing the exactness checker environment"
{ pip_locked "$C/bin/python" pip-checker.txt &&
  "$C/bin/python" -m pip install -q --no-deps "$WHEEL[oot]" &&
  "$C/bin/python" -m pip install -q --no-deps --no-build-isolation "$HERE" &&
  "$C/bin/python" -m pip install -q --no-deps --no-build-isolation -e "$SOURCES/merlin"; } >> "$LOG" 2>&1 \
  || die "installing the checker failed; see $LOG"

# Environment file and the atlascc front door.
atlas_bin=$(env -u ATLAS_OOT_BIN_DIR "$P/venv/bin/python" -I -c 'from atlas_mlir.toolchain import bin_dir; print(bin_dir())')
cat > "$P/env.sh" <<EOF
# Written by setup.sh. Source ./activate beside setup.sh, which sources this file.
export ATLASCC_PREFIX=$(q "$base")
export ATLASCC_INSTALL_ROOT=$(q "$P")
export ATLASCC_INSTALLED_REVISION=$(q "$revision")
export ATLASCC_SOURCE_ROOT=$(q "$HERE")
export PATH=$(q "$P/bin"):$(q "$P/venv/bin"):$(q "$R/riscv-tools/bin")\${PATH:+:\$PATH}
export ATLAS_PENGUIN_ROOT=$(q "$SOURCES/penguin-perfmodel")
export ATLAS_BAREMETAL_IDE=$(q "$SOURCES/Baremetal-IDE") ATLAS_TORCHAO_ROOT=$(q "$SOURCES/atlas-torchao")
export ATLAS_MODEL_CHECKER_PYTHON=$(q "$C/bin/python")
export ATLAS_AUTHORED_HOST_CC=$(q "$P/bin/cc")
export COMPOSED_MODEL_PYTHON=$(q "$C/bin/python")
export SPIKE=$(q "$S/bin/spike") SPIKE_INCLUDE=$(q "$S/include")
export ATLAS_ROOT=$(q "$atlas_source") ATLAS_OOT_BIN_DIR=$(q "$atlas_bin")
export MERLIN_OOT_DESIGN=$(q "$SOURCES/merlin/examples/designs/atlas/spec") MERLIN_MLIR_INSTALL=$(q "$llvm")
export MERLIN_CLANG=$(q "$llvm/bin/clang") MERLIN_MLIR_OPT=$(q "$llvm/bin/mlir-opt") MERLIN_MLIR_TRANSLATE=$(q "$llvm/bin/mlir-translate")
export ATEN_CPU_CAPABILITY=default
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
EOF
for name in "${source_names[@]}"; do
  cat >> "$P/env.sh" <<EOF
_atlascc_git=\${GIT_CONFIG_COUNT:-0}
export GIT_CONFIG_KEY_\$_atlascc_git=safe.directory GIT_CONFIG_VALUE_\$_atlascc_git=$(q "$SOURCES/$name") GIT_CONFIG_COUNT=\$((_atlascc_git + 1))
EOF
done
cat >> "$P/env.sh" <<'EOF'
unset _atlascc_git ATLAS_MODEL_CHECKER MERLIN_NATIVE_SNAPSHOT
EOF
# Build the reference model: penguin-perfmodel at its pin, with the RTL's numerics (the default build uses PyTorch's),
# in the checkout's own ignored target folder, where atlas-mlir's penguin_model looks for it.
# Rust comes from the build environment's locked conda-forge toolchain and links with that environment's compiler.
# Its build downloads the matching CPU LibTorch into the target directory unless LIBTORCH names one.
# The checkers call penguin-perfmodel's rtl-math through a C ABI library, built here too so nothing needs cargo later.
step "building the penguin-perfmodel reference model and its numerics library"
( export PATH=$B/bin:$PATH CC=$B/bin/x86_64-conda-linux-gnu-cc CXX=$B/bin/x86_64-conda-linux-gnu-c++
  export CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER=$B/bin/x86_64-conda-linux-gnu-cc CARGO_HOME=${CARGO_HOME:-$P/cargo}
  export ATLAS_PENGUIN_ROOT=$SOURCES/penguin-perfmodel
  seed=$("$C/bin/python" -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); from penguin_model import REGISTER_SEED; print(REGISTER_SEED)' \
    "$atlas_source/python/atlas_mlir/exactness") &&
  "$B/bin/cargo" build --release --locked --features rtl-numerics --target-dir "$ATLAS_PENGUIN_ROOT/target" \
    --manifest-path "$ATLAS_PENGUIN_ROOT/Cargo.toml" &&
  mkdir -p "$P/build" &&
  "$ATLAS_PENGUIN_ROOT/target/release/npu-model-rs" --seed "$seed" --json "$P/build/penguin-probe.json" &&
  grep -q '"numerics": "rtl"' "$P/build/penguin-probe.json" &&
  "$C/bin/python" -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import penguin_numerics; penguin_numerics.library()' \
    "$atlas_source/python/atlas_mlir/exactness" ) >> "$LOG" 2>&1 \
  || die "building penguin-perfmodel with rtl-numerics or its numerics library failed; see $LOG"

# Validate the exporter already present in the submodules.
source "$P/env.sh"
python -I "$HERE/scripts/verify_install.py" >> "$LOG" 2>&1 || die "installation validation failed; see $LOG"
touch "$P/.done-setup"
chmod --reference="$base" "$P"
if [[ -n $previous ]]; then
  ln -s "${P##*/}/manifest" "$P/active-manifest"
  [[ $(readlink -- "$manifest") = "$previous" ]] || die "install manifest changed during setup"
  mv -T "$P/active-manifest" "$manifest"
else
  ln -sT "${P##*/}/manifest" "$manifest"
fi
step "done. In each new shell, run: source $HERE/activate"
