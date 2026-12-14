#!/usr/bin/env bash
# Keep privileged assembly off user/shared filesystems; export from the caller.
set -euo pipefail

# Reserve stdout for the staging path captured by build.sh.
# Globals: Set PYTHONDONTWRITEBYTECODE and GRUB_DISABLE_OS_PROBER for KIWI.
# Arguments: Repository, Fedora version, architecture, Python and KIWI.
# Outputs: Staging path on stdout; KIWI and recovery logs on stderr.
main() {
  local root=${1:?Repository root required} version=${2:?Fedora version required} arch=${3:?Architecture required}
  local python=${4:?Build Python required} kiwi=${5:?KIWI executable required}
  local cache build_root stage
  [[ $(id -u) == 0 ]] || {
    echo 'Run through scripts/build.sh with sudo.' >&2
    exit 1
  }

  cache="/var/cache/kiwi/fedora-$version/$arch"
  install -d -m 0755 "$cache"
  exec 9> "$cache/.build.lock"
  flock -n 9 || {
    echo 'Another build is using this package cache.' >&2
    exit 1
  }

  build_root=/var/lib/kiwi-build
  install -d -m 0700 "$build_root"
  if command -v selinuxenabled > /dev/null && selinuxenabled; then
    if [[ $(matchpathcon -n "$build_root") != *:rpm_var_lib_t:* ]]; then
      semanage fcontext -a -t rpm_var_lib_t '/var/lib/kiwi-build(/.*)?'
    fi
    restorecon "$build_root"
  fi
  stage=$(mktemp -d "$build_root/build.XXXXXXXX")
  trap 'printf "Build staging retained at %s\n" "$stage" >&2' ERR

  export PYTHONDONTWRITEBYTECODE=1 GRUB_DISABLE_OS_PROBER=true
  unshare --mount --propagation private "$python" -B "$kiwi" \
    --shared-cache-dir "$cache" --type oem --profile "$arch" \
    --kiwi-file "fedora-$version.kiwi" system build \
    --description "$root/kiwi" --target-dir "$stage" >&2
  printf '%s\n' "$stage"
}

main "$@"
