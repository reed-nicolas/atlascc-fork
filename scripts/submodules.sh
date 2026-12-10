#!/usr/bin/env bash
# Initialize the recorded submodules, or with `llvm` only Merlin's LLVM submodule, without checking out restricted paths.
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
source "$HERE/scripts/pins.sh"
template=$(mktemp -d)
trap 'rm -rf "$template"' EXIT
mkdir -p "$template/info"
printf '[core]\n sparseCheckout = true\n sparseCheckoutCone = false\n' > "$template/config"
cat > "$template/info/sparse-checkout" <<'PATTERNS'
/*
!*[Hh][Aa][Mm][Mm][Ee][Rr]*
!*[Vv][Ll][Ss][Ii]*
!*[Tt][Ss][Tt][Ee][Cc][Hh]16[Cc]*
!*[Tt][Ss][Tt][Ee][Cc][Hh]16[Ii]*
PATTERNS
update() {
  local parent=$1 path=$2 dir
  git -C "$parent" submodule sync -- "$path"
  if test -e "$parent/$path/.git"; then
    dir=$(git -C "$parent/$path" rev-parse --absolute-git-dir)
    git -C "$parent/$path" config core.sparseCheckout true
    git -C "$parent/$path" config core.sparseCheckoutCone false
    cp "$template/info/sparse-checkout" "$dir/info/sparse-checkout"
  fi
  git -C "$parent" -c init.templateDir="$template" submodule update --init --depth 1 --filter=blob:none -- "$path"
}
if [[ ${1:-} = llvm ]]; then
  update "$HERE/sources/merlin" third_party/llvm-project
else
  for name in "${source_names[@]}"; do update "$HERE" "sources/$name"; done
fi
