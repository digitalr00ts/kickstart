# Troubleshooting

Common issues and fixes for Kiwi NG image workflows.

## Build Fails with Missing Tools

Symptom:

- command not found for `kiwi-ng`, `qemu-system-*`, or `ansible-playbook`

Fix:

- Install [host dependencies](building.md#prerequisites); Python packages do not replace KIWI system dependencies.
- Run `mise install` for pinned tools; build and test tasks sync their own locked Python dependencies.
- For contributor dependencies and Git hooks, run `mise run setup:dev` after `mise install`.
- On Fedora, install `kiwi-systemdeps`, `policycoreutils-python-utils` and `util-linux` for root assembly,
  SELinux labeling and `unshare`; add native QEMU, EFI firmware, `libguestfs-tools-c` and `openssh-clients` for tests.
- On macOS, run `brew install mise qemu`, then `mise install` for Lima; run `virt-customize` inside the builder,
  not on macOS.
- Install system Java/Jing if KIWI description validation fails in hooks.
- Re-run the failed build or test command.

## macOS Build Cannot Start Virtualized Builder

Symptom:

- Lima instance does not start
- image creation exits early

Fix:

```bash
mise exec -- limactl list
mise run lima stop kiwi-builder
mise run lima start kiwi-builder
```

Use the configured `LIMA_INSTANCE` instead of `kiwi-builder` in these commands if overriding the default builder.
Keep the same instance selection for builds and tests.
If startup still fails, inspect Lima logs and local virtualization/network requirements.
Do not delete an existing instance or cache disk, or assume that restarting applies a changed repository template.
Preserve builder-local output, logs and retained root stages before any manual recovery.
A previously recovered or renamed builder is usable only after checking its own configuration and disk attachment;
its name alone does not establish compatibility.

Run `mise run build` to create or start the default builder.
No additional cache disk or initialization is required.
KIWI reuses `/var/cache/kiwi/fedora-<image-version>/<arch>/` inside the builder across builds.
A replacement builder starts with an empty cache.

For an older instance that still expects the former cache disk, preserve its disk and configuration.
Use `LIMA_INSTANCE=kiwi-builder-new mise run build` with an unused name to use the current template;
keep that instance selection for tests too.
Do not automatically detach or delete the old disk, or remove its DNF configuration during recovery.
The current template uses ordinary Fedora DNF defaults and no additional disks.

## Test Guest Fails to Connect Over SSH

Symptom:

- timeout while waiting for SSH port

Fix:

- Inspect `console.log` and `supervisor.log` in the reported private `~/.molecule-vm-*` directory.
- Confirm the chosen port is available; the default is loopback port `2222`.
- Destroy any retained guest, then choose another port:

```bash
uv run --group test --frozen molecule destroy -s qemu
VM_SSH_PORT=2223 mise run test
```

The base image deliberately has locked `admin`/`root` passwords and password SSH disabled.
Booting it manually does not inject an SSH key.
Molecule injects a transient key and sudo policy only into its overlay.
For deployment, inject your real public key and provision access separately;
no deployment provisioner or cloud-init is provided.

## Wrong Architecture Binary

Symptom:

- runtime errors from QEMU binary mismatch

Fix:

- Build and test only the native host architecture; do not switch architectures to work around a missing binary.
- Install `qemu-system-x86_64` on x86 hosts or `qemu-system-aarch64` on ARM hosts.
- Let `mise run build` detect the host; `arm64`/`amd64` are normalized to `aarch64`/`x86_64`.
- Select an image and EFI firmware matching that native architecture; cross-builds are rejected.

## Image or EFI Firmware Not Found

Keep exactly one standalone QCOW2 in `output/<nativearch>/`,
or set `IMAGE_PATH` to the absolute path of the intended image.
Custom `OUTPUT_DIR` builds require explicit `IMAGE_PATH` for tests.
On macOS, keep that image under the shared home directory.

Install matching EFI firmware.
If autodetection fails, set both `QEMU_EFI_CODE` and `QEMU_EFI_VARS` to existing, matching firmware files;
setting only one is rejected.

## macOS Overlay Customization Fails

Keep `kiwi-builder` running and ensure it can access the image and private test state through the writable home mount:

```bash
mise run lima start kiwi-builder
mise exec -- limactl shell kiwi-builder sudo dnf install -y libguestfs-tools-c
```

Store the checkout and images under your home directory.
Check that `sudo virt-customize` can run in the Fedora builder;
Homebrew QEMU alone does not supply Linux libguestfs customization.
New builder provisioning installs libguestfs, but existing VMs need the explicit package update above.
Replace `kiwi-builder` with the configured `LIMA_INSTANCE` when using a non-default builder.

## Interrupted Overlay Customization

If startup reports unconfirmed customization shutdown,
preserve the reported private state directory and `vm-state` pointer.
The `customization-pending` marker blocks both reuse and destroy, including Molecule's automatic failure cleanup.
A timeout kills the local command but does not prove that libguestfs workers or a remote Lima customization stopped.
An ordinary customization error is also retained conservatively because remote worker shutdown is not established.

Inspect local customization processes and, on macOS, processes inside the selected `LIMA_INSTANCE`.
Confirm that all owned `virt-customize`,
libguestfs appliance and remote shell workers have stopped accessing the overlay.
Do not stop unrelated workers, delete live disks, or remove the marker to bypass the guard.
After confirming worker shutdown, preserve any needed diagnostics,
then manually remove only the reported private state and its `vm-state` pointer;
no QEMU supervisor was launched for that marked state.
Retain the source image and rerun creation with fresh state.
For `test:compat`, also retain the printed private controller work until worker shutdown is confirmed;
follow the [compatibility recovery guidance](testing.md#results-and-recovery).

## QEMU Acceleration Unavailable

On Linux, enable virtualization and grant the testing user read/write access to `/dev/kvm`.
On macOS, check HVF availability.
If hardware acceleration is unavailable, explicitly request software emulation:

```bash
QEMU_ACCEL=tcg mise run test
```

Expect slower boot and possible readiness timeouts; local tests do not silently fall back to TCG.

## Molecule Validation Fails

Symptom:

- scenario exits during create or verify phases

Fix:

- Inspect the failing phase and guest logs before removing state; retrieve the seven-day failure-log artifact in CI.
- Inspect `VM_LOG_DIR` when configured; teardown snapshots only console and supervisor logs there.
- For a completed-boot timeout, inspect the console for units that remain activating;
  do not repair the base during verification.
- Confirm packages and services are supplied by the image; converge does not repair missing packages.
- Destroy test resources, then retry without deleting the source image:

```bash
uv run --group test --frozen molecule destroy -s qemu
mise run test
```

If destruction cannot confirm shutdown, preserve the retained state and investigate the supervisor.
Do not delete a live overlay or its backing image.
`mise run clean` previews explicitly selected published images and is not VM cleanup.
Add `--image PATH` to select an image; deletion also requires `--apply --confirm-unused`.
Inspect any refusal instead of deleting retained state to bypass safety checks.

## Helper Checks Fail to Import Molecule

Run `mise run check:python:fast` for fast Python feedback, or `mise run check:python` for the complete `tests/` suite.
Use `mise run check:fast` for routine Python/Node/workflow feedback and `mise run check` for comprehensive acceptance;
`check` runs `check:fast`, then `check:ansible` sequentially and stops on failure.
Run the Python partitions directly with:

```bash
uv run --group test --frozen python -m pytest tests -m 'not ansible'
uv run --group test --frozen python -m pytest tests -m ansible
```

Omit `-m` for the complete `tests/` Python suite.
Use `uv run --group test --frozen python -m pytest .github/workflows` for archive helpers.
The pytest runner needs the test dependency group for pytest and Molecule schema validation;
plain `uv run python` can omit it in a fresh environment.
Keep schema/static checks and mocked runners in the fast partition even when they import Molecule.
If `ansible` is unknown under strict marker validation, check its registration in `pyproject.toml`;
mark only actual integration functions rather than disabling strict validation or marking mixed modules.
Add `--durations=20` to a selected path and marker command to locate slow cases.
Add `--collect-only -q` to each partition and the complete `tests/` command; compare node IDs for a disjoint,
complete partition and collect workflow helpers separately.
Preserve existing skip reasons; marker deselection is not a skip.
Treat under 60 seconds for `check:fast` as an unverified target until measured; comprehensive CI still runs `check`,
so do not infer lower total CI time.

## CI Build Fails on Loop Devices or Mounts

The Build workflow uses a privileged Fedora 44 container on an Ubuntu runner, sharing the runner kernel.
Hosted-runner loop-device and mount compatibility is unverified.
Inspect `losetup --find` and KIWI errors;
reproduce on a Fedora Linux host or the macOS Fedora Lima builder rather than assuming container privilege is
sufficient.
Do not detach unrelated host loop devices to force a build to proceed.

Use `scripts/build.sh` for native Linux and Lima assembly.
The root helper requires `unshare --mount --propagation private`
and retains failed stages under `/var/lib/kiwi-build/build.*`; do not rerun it directly in the host mount namespace.
For SELinux staging failures, install `policycoreutils-python-utils` and inspect the persistent `rpm_var_lib_t` rule
for `/var/lib/kiwi-build(/.*)?`, directory ownership and labels.
The staging parent is root-owned, mode `0700`; `semanage` and `restorecon` establish its labeling.
Preserve conflicting local policy for review rather than disabling SELinux or replacing rules blindly.

For an os-prober mount refusal, inspect build logs and mounts before retrying.
Do not exclude `os-prober`: Fedora GRUB requires it as a hard dependency.
`kiwi/post_bootstrap.sh` sets `GRUB_DISABLE_OS_PROBER=true` before the GRUB package transaction;
the build helper exports it globally and `kiwi/config.sh` reinforces the configuration.
`kiwi/config.sh` fails if `findmnt` fails or reports `/var/lib/os-prober/mount` or its descendants.
This targeted check does not guard every KIWI relabel or provide a generic mount sandbox.
`scripts/build-linux.sh` invokes the build environment's Python and `kiwi-ng` directly in the private mount namespace.
Treat distro assembly as trusted, privileged work; the namespace isolates mount propagation, not device access.
Inspect mounts in the owning process's mount namespace if assembly is still running;
a host-only `findmnt` cannot prove that private-namespace mounts are gone.
Stop the owning build and confirm its namespace has exited, then check for remaining mounts and loop-device users.
Do not run `rm -rf` on retained root staging while mounts are present, or detach unrelated devices.
Preserve the stage and investigate if shutdown or mount ownership cannot be confirmed.

For signature failures or logs reporting skipped OpenPGP/GPG/signature checks,
retain the stage and inspect repository configuration,
HTTPS metalink access and the matching Fedora primary key in `kiwi/keys/`.
Both descriptions enable `rpm-check-signatures` and per-repository `package_gpgcheck` explicitly;
do not disable verification or substitute an unverified key to obtain an artifact.

For occupied output or export failures, preserve existing images, manifests and recovery logs first.
Both native Linux and macOS require `output/<arch>/`
(or the selected output root's architecture directory) to be absent or empty and not a symlink.
Only the finished QCOW2 and optional package manifests are exported from private root staging;
failed source staging remains available at the reported path.
A cleanup failure can occur after publication: inspect both the final output and retained source before retrying.
Destroy test guests and recover retained compatibility state before using `mise run clean --image PATH`.
Preview first; add `--apply --confirm-unused` only after verifying all local/remote consumers are stopped.
Cleanup preserves reports, manifests, logs, retained root stages, builder-local package caches and Lima disks.

Use `mise run build:named` to avoid moving existing artifacts before a repeated build.
Read its per-run `result.json`, or use `mise run test:report` for a base-test result and existing log snapshots.
Treat the reported phase as command-level evidence and `cleanup: unknown` as requiring independent verification.
Preserve printed builder-stage paths from command output; reports do not parse those paths from build logs.

Keep runtime evidence scoped: the earlier Fedora 45 `aarch64` macOS Lima build completed QCOW2 export.
Its Molecule test booted and reached SSH and sudo readiness,
but failed the combined locked-account/contextual effective-SSH verification task.
`no_log` censored the exact failure; do not infer a specific insecure field or root cause.
Teardown passed, but full guest verification remains unresolved.
The current helper completed a Fedora 45 `aarch64` build and export using its builder-local RPM cache.
First-time provisioning with the disk-free Lima template has not been separately runtime-validated.
Native Linux, `x86_64`, Fedora 44 and physical hardware remain runtime-unvalidated.
Validate helper regressions, real image builds, QEMU boots and physical hardware separately.
