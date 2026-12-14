#!/usr/bin/env bash
# Detect the native architecture and use Linux directly or a Lima builder on macOS.
set -euo pipefail

err() {
  echo "Error: $*" >&2
  exit 1
}

# Accept host aliases without allowing unsupported build targets.
# Arguments: Architecture name.
# Outputs: x86_64 or aarch64 on stdout.
normalize_arch() {
  case "$1" in
    arm64 | aarch64)
      echo aarch64
      ;;
    amd64 | x86_64)
      echo x86_64
      ;;
    *)
      err "Unsupported architecture '$1'. Use x86_64 or aarch64."
      ;;
  esac
}

# Refuse to replace existing artifacts, including through symlinks.
# Globals: Toggle nullglob and dotglob to include hidden directory entries.
# Arguments: Destination directory.
# Outputs: Error on stderr if the destination is not absent or empty.
require_empty_output() {
  local destination=$1
  [[ ! -L $destination ]] || err "Output is a symlink: $destination."
  if [[ -e $destination ]]; then
    [[ -d $destination ]] || err "Output is not a directory: $destination."
    local entries
    shopt -s nullglob dotglob
    entries=("$destination"/*)
    shopt -u nullglob dotglob
    ((${#entries[@]} == 0)) || err "Output is not empty: $destination."
  fi
}

# Keep EXIT cleanup in the subshell so main's local staging paths remain in scope.
# Globals: Read OUTPUT_DIR, LIMA_INSTANCE, UV_PROJECT_ENVIRONMENT, HOME and EUID.
# Outputs: Build logs and artifact directory on stdout; failures on stderr.
main() (
  local root version arch native_arch output_dir lima_instance
  root=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  version=${1:-45}
  arch=$(normalize_arch "${2:-$(uname -m)}")
  native_arch=$(normalize_arch "$(uname -m)")
  output_dir=${OUTPUT_DIR:-"$root/output"}
  lima_instance=${LIMA_INSTANCE:-kiwi-builder}
  [[ $arch == "$native_arch" ]] || err "Cross-architecture builds are not supported; use a native $arch host."
  [[ $version =~ ^[0-9]+$ ]] || err 'Version must be numeric.'
  [[ -f "$root/kiwi/fedora-$version.kiwi" ]] || err "Missing: kiwi/fedora-$version.kiwi"
  mkdir -p -- "$output_dir"
  output_dir=$(CDPATH='' cd -- "$output_dir" && pwd)

  local final_output="$output_dir/$arch" export_staging build_stage=''
  require_empty_output "$final_output"
  export_staging=$(mktemp -d "$output_dir/.$arch.XXXXXXXX")
  cleanup() {
    local status=$?
    trap - EXIT
    rm -rf -- "$export_staging"
    if ((status != 0)) && [[ -n $build_stage ]]; then
      printf 'Build staging retained on builder at %s\n' "$build_stage" >&2
    fi
    exit "$status"
  }
  trap cleanup EXIT
  mkdir -- "$export_staging/$arch"

  # Empty command prefixes run locally; Lima prefixes run the same operations in Fedora.
  local on_builder=() as_builder_root=() build_venv
  case "$(uname -s)" in
    Linux)
      cd -- "$root"
      command -v uv > /dev/null || err 'uv not found.'
      build_venv=${UV_PROJECT_ENVIRONMENT:-"$root/.venv"}
      [[ $build_venv == /* ]] || build_venv="$root/$build_venv"
      if [[ ${EUID:-$(id -u)} != 0 ]]; then as_builder_root=(sudo --); fi
      ;;
    Darwin)
      command -v limactl > /dev/null || err 'limactl not found; install Lima.'
      # The guest must see source paths at the same absolute location.
      case "$root/" in "$HOME/"*) ;; *) err 'Place the repository under home for the Lima shared mount.' ;; esac
      local listing status='' name state
      listing=$(limactl list --format '{{.Name}} {{.Status}}')
      while read -r name state; do
        if [[ $name == "$lima_instance" ]]; then status=$state; fi
      done <<< "$listing"
      case "$status" in
        '') limactl start --tty=false --name "$lima_instance" "$root/lima/kiwi-builder.yaml" ;;
        Stopped) limactl start --tty=false "$lima_instance" ;;
        Running) ;;
        *) err "Builder has unsupported status '$status'." ;;
      esac
      on_builder=(limactl shell --workdir "$root" "$lima_instance")
      as_builder_root=("${on_builder[@]}" sudo --)
      build_venv=/opt/kiwi-build/.venv
      ;;
    *) err 'Only Linux and macOS build hosts are supported.' ;;
  esac

  "${on_builder[@]}" env "UV_PROJECT_ENVIRONMENT=$build_venv" uv sync --group build --frozen

  build_stage=$("${as_builder_root[@]}" bash "$root/scripts/build-linux.sh" \
    "$root" "$version" "$arch" "$build_venv/bin/python" "$build_venv/bin/kiwi-ng")
  [[ $build_stage == /var/lib/kiwi-build/build.* && $build_stage != *$'\n'* && $build_stage != */../* ]] ||
    err 'Build helper returned an invalid staging path.'

  "${as_builder_root[@]}" bash "$root/scripts/export-image.sh" "$build_stage" \
    | tar -xf - -C "$export_staging/$arch"

  require_empty_output "$final_output"
  if [[ -d $final_output ]]; then rmdir -- "$final_output"; fi
  # Move into the parent so a competing destination is never treated as a container.
  mv -n -- "$export_staging/$arch" "$output_dir/"
  [[ ! -d $export_staging/$arch ]] || err "Output was not published: $final_output."

  "${as_builder_root[@]}" rm -rf -- "$build_stage"
  build_stage=
  printf 'Artifacts: %s/%s\n' "$output_dir" "$arch"
)

main "$@"
