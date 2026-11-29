#!/usr/bin/env bash
# Detect the native architecture and use Linux directly or a Lima builder on macOS.
set -euo pipefail

err() {
  echo "Error: $*" >&2
  exit 1
}

# Normalize host architecture aliases and reject unsupported build targets.
# Arguments:
#   $1: Architecture name reported by the host or supplied by the caller.
# Outputs:
#   Write x86_64 or aarch64 to stdout; report unsupported names to stderr.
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

# Keep EXIT cleanup in the subshell so main's local staging paths remain in scope.
# Globals:
#   Read OUTPUT_DIR, LIMA_INSTANCE, UV_PROJECT_ENVIRONMENT, HOME and EUID.
# Outputs:
#   Write build logs and the artifact directory to stdout; failures to stderr.
main() (
  local root version arch native_arch output_dir lima_instance
  root=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  version=${1:-44}
  arch=$(normalize_arch "${2:-$(uname -m)}")
  native_arch=$(normalize_arch "$(uname -m)")
  output_dir=${OUTPUT_DIR:-"$root/output"}
  lima_instance=${LIMA_INSTANCE:-kiwi-builder}
  [[ $arch == "$native_arch" ]] || err "Cross-architecture builds are not supported; use a native $arch host."
  [[ $version =~ ^[0-9]+$ ]] || err 'Version must be numeric.'
  [[ -f "$root/kiwi/fedora-$version.kiwi" ]] || err "Missing: kiwi/fedora-$version.kiwi"
  mkdir -p -- "$output_dir"
  output_dir=$(CDPATH='' cd -- "$output_dir" && pwd)

  case "$(uname -s)" in
    Linux)
      cd -- "$root"
      command -v uv > /dev/null || err 'uv not found.'
      local UV_PROJECT_ENVIRONMENT=${UV_PROJECT_ENVIRONMENT:-"$root/.venv"}
      [[ $UV_PROJECT_ENVIRONMENT == /* ]] || UV_PROJECT_ENVIRONMENT="$root/$UV_PROJECT_ENVIRONMENT"
      export UV_PROJECT_ENVIRONMENT
      uv sync --group build --frozen
      local kiwi
      kiwi=("$UV_PROJECT_ENVIRONMENT/bin/kiwi-ng")
      if [[ ${EUID:-$(id -u)} != 0 ]]; then kiwi=(sudo -- "${kiwi[@]}"); fi
      "${kiwi[@]}" --type oem --profile "$arch" --kiwi-file "fedora-$version.kiwi" system build \
        --description "$root/kiwi" --target-dir "$output_dir/$arch"
      ;;
    Darwin)
      local final_output host_output guest_output listing status name state
      final_output="$output_dir/$arch"
      check_output() {
        [[ ! -L $final_output ]] || err "Output is a symlink: $final_output."
        if [[ -e $final_output ]]; then
          [[ -d $final_output ]] || err "Output is not a directory: $final_output."
          local entries
          shopt -s nullglob dotglob
          entries=("$final_output"/*)
          shopt -u nullglob dotglob
          ((${#entries[@]} == 0)) || err "Output is not empty: $final_output."
        fi
      }
      check_output
      host_output=$(mktemp -d "$output_dir/.$arch.XXXXXXXX")
      guest_output=
      cleanup() {
        local status=$?
        trap - EXIT
        rm -rf -- "$host_output"
        if ((status != 0)) && [[ -n $guest_output ]]; then
          printf 'Guest output retained at %s\n' "$guest_output" >&2
        fi
        exit "$status"
      }
      trap cleanup EXIT
      mkdir -- "$host_output/$arch"
      command -v limactl > /dev/null || err 'limactl not found; install Lima.'
      # The guest must see source paths at the same absolute location.
      case "$root/" in "$HOME/"*) ;; *) err 'Place the repository under home for the Lima shared mount.' ;; esac
      listing=$(limactl list --format '{{.Name}} {{.Status}}')
      status=
      while read -r name state; do
        if [[ $name == "$lima_instance" ]]; then status=$state; fi
      done <<< "$listing"
      case "$status" in
        '')
          limactl start --tty=false --name "$lima_instance" "$root/lima/kiwi-builder.yaml"
          ;;
        Stopped)
          limactl start --tty=false "$lima_instance"
          ;;
        Running) ;;
        *)
          err "Builder has unsupported status '$status'."
          ;;
      esac
      guest_output=$(limactl shell "$lima_instance" mktemp -d /opt/kiwi-build/output/build.XXXXXXXX)
      limactl shell --workdir "$root" "$lima_instance" env \
        "OUTPUT_DIR=$guest_output" UV_PROJECT_ENVIRONMENT=/opt/kiwi-build/.venv \
        bash "$root/scripts/build.sh" "$version" "$arch"
      limactl shell "$lima_instance" sudo bash "$root/scripts/export-image.sh" "$guest_output/$arch" \
        | tar -xf - -C "$host_output/$arch"
      check_output
      if [[ -d $final_output ]]; then rmdir -- "$final_output"; fi
      # Move into the parent so a competing destination is never treated as a container.
      mv -n -- "$host_output/$arch" "$output_dir/"
      [[ ! -d $host_output/$arch ]] || err "Output was not published: $final_output."
      limactl shell "$lima_instance" sudo rm -rf -- "$guest_output"
      guest_output=
      ;;
    *)
      err 'Only Linux and macOS build hosts are supported.'
      ;;
  esac
  printf 'Artifacts: %s/%s\n' "$output_dir" "$arch"
)

main "$@"
