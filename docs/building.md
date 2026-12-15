# Building Images

Build a Fedora 45 QCOW2 image for your host CPU with `mise run build`.
On Linux, KIWI runs natively; on Apple Silicon macOS, the command manages a Fedora Lima builder and exports the image.
Building produces an image file, not a running test guest or an installed machine.
Keep release and updates repositories at equal priority
so DNF5 selects newer security fixes instead of preferring older release packages.

## Build your first image

Follow these steps in order:

1. [Clone the repository and install your host prerequisites](#prerequisites).
2. [Run the build command](#build-image); use the defaults for Fedora 45 and your native architecture.
3. [Find the QCOW2 image](#build-outputs) in host `output/aarch64/` or `output/x86_64/`.
4. [Install VM test prerequisites](#vm-test-prerequisites) and follow the [Testing Guide](testing.md) before deployment.

## Prerequisites

Use an `x86_64` or `aarch64` Linux host, or an Apple Silicon macOS host.
Prefer Fedora Linux for native builds;
other Linux distributions need equivalent KIWI system dependencies and are not validated by these instructions.
Install [mise](https://mise.jdx.dev/getting-started.html) for pinned tools, including `uv`;
retain `.python-version` and `uv.lock` for Python management.
`uv` manages Python and the Python KIWI package, not host disk, mount or virtualization tools.
Allow `sudo` for privileged KIWI operations.

Clone the repository under your home directory and enter it before running project commands:

```bash
git clone https://github.com/digitalr00ts/kickstart.git ~/kickstart
cd ~/kickstart
```

Choose the setup below for your host.
If the repository is already cloned, use that checkout; on macOS it must be under home for Lima's shared mount.

### Fedora Linux

Install build dependencies and pinned tools:

```bash
sudo dnf install kiwi-systemdeps policycoreutils-python-utils util-linux
mise install
```

Install `policycoreutils-python-utils` for persistent SELinux staging labels and `util-linux` for `unshare`.
Let `mise install` provide pinned QEMU binaries on Linux; do not change host tool pins for staging.
Install additional [VM test prerequisites](#vm-test-prerequisites) only when you are ready to boot the image.

### Apple Silicon macOS

Install host tools with Homebrew and install the pinned toolchain:

```bash
brew install mise qemu
mise install
```

Let `mise install` install Lima on macOS; keep QEMU and EFI firmware as system prerequisites.
The mise QEMU package supports Linux only; retain Homebrew QEMU on macOS.
Keep the checkout and test images under your home directory, which the builder shares writable.
KIWI runs inside Fedora, not on the macOS host.
Run `mise run build`; the wrapper automatically creates or starts the default `kiwi-builder`.
No additional disk or cache setup is required.
KIWI retains downloaded RPMs under `/var/cache/kiwi/fedora-<image-version>/<arch>/` inside the builder.
Reuse that instance for warm builds; replacing it starts with an empty cache.
Ordinary builder DNF operations use Fedora's default configuration.
Retain normal metadata freshness checks; package caching does not make builds exactly reproducible.

Use `LIMA_INSTANCE=kiwi-builder-new mise run build` with an unused name to create a separate builder.
Use the same `LIMA_INSTANCE` for subsequent builds and tests.
Changing the repository template does not update an existing instance's configuration.
Existing builders may retain the former cache-disk attachment and DNF drop-in;
choose a new instance to use the current template without modifying retained state.
Leave any existing named cache disk intact; builds no longer require or manage it.
Keep host `output/aarch64/` absent or empty before building; move existing artifacts aside rather than overwrite them.

### Check build prerequisites

Run the read-only host check after completing your host's setup:

```bash
mise run doctor --scope build
```

Fix reported failures, then continue to [Build Image](#build-image).
Use `--scope test` for test prerequisites or omit `--scope` for the default `all` scope.
Doctor is read-only: it does not install tools or create, start or launch guests, including the Lima builder.
A successful diagnostic is not evidence of a successful build or VM boot.

## Build Image

Run from the repository root to build Fedora 45 for the detected host architecture:

```bash
mise run build
```

Allow `sudo` when prompted; the wrapper synchronizes locked Python build dependencies automatically.
On macOS, wait for builder provisioning, image assembly and export to finish.
On success, the wrapper prints `Artifacts:` followed by the host output directory.
Find the resulting `.qcow2` there; the build does not boot a test guest.

### Opt into a named build report

Run the named-build task to reserve a unique output root without changing `mise run build`:

```bash
mise run build:named 45
```

Omit the release for Fedora 45; optionally append the native architecture after the release.
Find `result.json` under `output/runs/fedora-<release>-<short-commit-or-unknown>-<random>/` and the image under
that run's `<arch>/` directory.
The wrapper overrides inherited `OUTPUT_DIR`.
Run the printed shell-quoted `IMAGE_PATH=... mise run test` command only after a successful build;
replace `test` with [`test:report`](testing.md#opt-in-base-test-reports) to collect a base test report.

Retain an interactive terminal for the first `sudo` prompt.
Reports describe the build command, not individual assembly/export/cleanup phases; cleanup remains `unknown`.
Follow the shared [reporting-wrapper interruption rules](testing.md#reporting-wrapper-interruptions)
and preserve retained stages for [recovery](troubleshooting.md).

### Override version or architecture

Use the default command above unless you need explicit arguments.
Build with explicit version and architecture, choosing only the command that matches the host CPU:

```bash
# On an x86_64 host:
mise run build 45 x86_64
# On an aarch64/Apple Silicon host:
mise run build 45 aarch64
```

The wrapper normalizes `amd64` to `x86_64` and `arm64` to `aarch64`, and rejects cross-architecture requests.
Use Fedora 45 by default, or select the supplied Fedora 44 description explicitly:

```bash
mise run build 44
```

Use `OUTPUT_DIR=output/fedora-44 mise run build 44` to keep Fedora 44 artifacts separate from Fedora 45.
The wrapper appends the native architecture to that output root.
Both descriptions use the same minimal package set, EFI/Btrfs layout and shared `kiwi/config.sh` policy.
Select any other version only after adding a matching image description, not just a version argument.

Both image descriptions explicitly enable RPM signature verification and per-repository package GPG checks,
use release-specific Fedora primary keys checked into `kiwi/keys/`, and request HTTPS-only mirrors through metalinks.

Do not bypass verification to work around a key or repository failure.
Live repository metadata and updates still change independently of the locked Python toolchain.

Run assembly through `scripts/build.sh`, not the privileged helper directly.
`scripts/build-linux.sh` invokes the build environment's Python
and `kiwi-ng` directly through `unshare --mount --propagation private`, with Python bytecode writes disabled.
Treat distro image assembly as trusted, privileged work; on macOS it runs inside the Fedora VM.
The private mount namespace isolates mount propagation, not device access.
Retain `os-prober`, which Fedora GRUB requires as a hard dependency.
`kiwi/post_bootstrap.sh` sets `GRUB_DISABLE_OS_PROBER=true` in `/etc/default/grub` before system package installation,
so the `grub2-common` post-transaction hook's `grub2-mkconfig` invocation respects the policy.
`kiwi/config.sh` reinforces that setting; do not rely on late configuration alone to prevent package-hook probing.
The helper also exports `GRUB_DISABLE_OS_PROBER=true`.
Before image configuration, `kiwi/config.sh` requires a successful `findmnt`
and rejects the known `/var/lib/os-prober/mount` target and its descendants.
This is a targeted check, not a generic mount sandbox or a guard before every KIWI relabel.
Do not disable SELinux to force a build through.

## Build Outputs

Artifacts are written to:

- `output/x86_64/` on x86 hosts
- `output/aarch64/` on ARM hosts

On both hosts, assemble privately as root under `/var/lib/kiwi-build/build.*` on Linux
(the Fedora guest on macOS), not directly into the checkout or final output directory.
The root helper creates `/var/lib/kiwi-build` with mode `0700`.
With SELinux enabled, it establishes a persistent `rpm_var_lib_t` file-context rule using `semanage fcontext`
and applies it with `restorecon`; it does not replace conflicting local policy.
Both native Linux and Lima use `/var/cache/kiwi/fedora-<image-version>/<arch>/` on the Linux builder for RPM caching.
The cache survives individual builds, not deletion of that builder's storage.

Export exactly one QCOW2 and optional `*.packages` manifests through `scripts/export-image.sh` on both hosts.
Do not export the KIWI build root or intermediate disks.
On macOS, keep the Python environment under `/opt/kiwi-build` on the guest filesystem.
Invoke the same privileged assembly helper through Lima and export directly from `/var/lib/kiwi-build` to host staging;
do not recursively invoke the build wrapper or publish an intermediate guest export.
Require the final host architecture directory to be absent or empty and not a symlink on both hosts;
preserve or move existing artifacts before retrying.
On macOS, occupied output is rejected before starting Lima.
Extract exports into private host staging beside the architecture directory and publish only
after the complete transfer succeeds.
On failure, the wrapper removes its temporary host export staging,
while failed root assembly stages and failed-export source staging are retained and reported for recovery.
A failed source cleanup still reports failure even if publication succeeded.
Inspect retained paths before retrying; never recursively remove a root stage while mounts remain.
Follow the [recovery guidance](troubleshooting.md#ci-build-fails-on-loop-devices-or-mounts) before manual cleanup.

Keep sparse-export changes measurement-driven: compare logical size,
allocated size and archive bytes in the Fedora builder,
then verify GNU tar sparse archives extract correctly with macOS tar before changing export options.
No existing QCOW2 was available during the export-safety review, so sparse export remains unvalidated and unchanged.

Inspect the output directory directly.
Preview explicit image removal only after destroying test guests:

```bash
uv run --group test --frozen molecule destroy -s qemu
mise run clean --image output/aarch64/base.qcow2
# After independently confirming all local/remote consumers are stopped:
mise run clean --image output/aarch64/base.qcow2 --apply --confirm-unused
```

Replace the example with the exact published image path and architecture.
Run `mise run clean` without selections to make no changes; repeat `--image PATH` to select multiple images.
Select only QCOW2 files directly under `output/<arch>/` or a named run's `<arch>/` directory.
The task preserves manifests, reports, logs, containing directories, build stages and caches;
it no longer recursively removes `output/`, `build/` or `.kiwi-*`.
Custom output roots and top-level images require separate manual handling.

Expect refusal for retained VM/customization/compatibility state, nonempty Molecule caches,
visible potential image consumers, unavailable process/mount evidence, or unsafe file paths.
Empty Molecule caches are allowed, but stale nonempty state requires inspection, not automatic deletion.
Checks are conservative snapshots, not locks or proof about external/remote consumers.
Prevent concurrent builds/tests and explicitly confirm unused images before `--apply`.
The task never stops guests, deletes private state, detaches mounts or removes Lima disks.
Multiple image deletions are not transactional; an earlier deletion remains if a later check fails.
Recover any retained compatibility work using the [separate recovery procedure](testing.md#results-and-recovery)
before deleting backing images; destroying `qemu` does not destroy `compat`.

## VM test prerequisites

Install these additional prerequisites after building, before running `mise run test`.
They are not required merely to produce the image file.

On Fedora, install EFI firmware, libguestfs and SSH clients:

```bash
sudo dnf install edk2-ovmf libguestfs-tools-c openssh-clients
```

On `aarch64`, use `edk2-aarch64` instead of `edk2-ovmf`.
Confirm package availability for your Fedora release and enabled repositories; names can vary.
Enable read/write access to `/dev/kvm` for the testing user, or explicitly request `QEMU_ACCEL=tcg`.

On macOS, keep Homebrew QEMU installed and the Fedora Lima builder running for offline customization.
New builders install libguestfs during provisioning.
For an existing running builder that lacks it, run:

```bash
mise exec -- limactl shell kiwi-builder sudo dnf install -y libguestfs-tools-c
```

Replace `kiwi-builder` if using another `LIMA_INSTANCE`.
Continue with the [Testing Guide](testing.md) for firmware detection, setup and VM validation.

## Environment Overrides

Useful environment variables:

- `OUTPUT_DIR`: override the host output root using a relative or absolute path; the wrapper appends `<arch>/`
- `LIMA_INSTANCE`: select the macOS builder name, default `kiwi-builder`; use the same value for builds and tests

For example, run `OUTPUT_DIR=images mise run build` to export to `images/<arch>/`.
Quote paths containing spaces, such as `OUTPUT_DIR="images for testing" mise run build`.
Set an absolute `IMAGE_PATH` when testing images outside default `output/<arch>/`.

## Handoff to drts.casc

Build only the minimal Fedora base: boot, networking and Ansible prerequisites plus a secure baseline.
Keep EFI/Btrfs layout, Python, SSH, sudo and base security policy in this repository;
justify package and service additions against those responsibilities.
Keep applications, machine roles and site-specific configuration in
[`drts.casc`](https://github.com/drts01/ansible-collection).

Treat the handoff as a contract, not an implemented deployment workflow:

1. Build and verify the unchanged base through disposable-overlay tests;
   fail on missing base prerequisites without repair.
2. Arrange deployment identity, public-key access and intended privilege policy through a separately controlled process.
   This repository does not implement that provisioning; test-overlay access is not deployment access.
3. Apply collection-owned customization only after access is available.
   Run `mise run test:compat` separately for the implemented, pinned `fedora_minimal` compatibility scenario;
   follow the [collection compatibility contract](testing.md#collection-compatibility) for explicit outbound NAT,
   private dependency installation, acceptance gates, reports and recovery.
   This disposable-overlay test does not implement deployment provisioning or establish runtime convergence evidence.

Do not publish or deploy test overlays.
Publish only the original base artifact, without transient keys or test-only sudo.
No cloud-init or physical installer is provided; the boundaries below still apply.

## Platform and Deployment Boundaries

Retain KIWI for image assembly, Lima for the Linux build environment on macOS, QEMU for guest validation,
mise for pinned tools and task orchestration, `uv` for Python dependencies, and Molecule for test orchestration.
Build and test natively to avoid cross-architecture emulation costs and mismatched platform assumptions.
This supports both Linux and macOS infrastructure workflows; it does not select a desktop environment.
Choose the CPU architecture independently of GUI package composition.

Ship locked `admin` and `root` passwords with password SSH disabled.
Before deploying an image, inject your actual public key and provision the intended account,
SSH and sudo policies through a controlled offline or deployment process.
The repository does not configure cloud-init or implement a deployment provisioner.
Test-only keys and passwordless sudo exist only in disposable test overlays;
they do not make the shipped image accessible.

Use QCOW2 for QEMU VM validation.
Deploying to a physical laptop or server requires a future raw/installer artifact, a safe installation process,
and validation of firmware, storage, networking and hardware-specific drivers.
Do not write a QCOW2 file directly to a physical disk or treat VM success as hardware validation.
No install-to-physical workflow or hardware compatibility guarantee is implemented.
