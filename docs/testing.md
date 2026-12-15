# Testing Guide

Validate a built Fedora QCOW2 image with Molecule and native QEMU on Linux or macOS.
Install the [host dependencies](building.md#prerequisites) first.
These checks validate a VM, not physical hardware.
Run `mise run doctor --scope test` for read-only host prerequisite diagnostics;
use `--scope build` for build prerequisites or omit `--scope` for the default `all` scope.
Doctor does not install tools or create, start or launch guests, including the Lima builder.
Diagnostics are not runtime proof.

## Image Validation Scenario

Build an image, then run the Molecule scenario:

```bash
mise run build
mise run test
```

Run the equivalent explicit command when controlling Molecule directly:

```bash
uv run --group test --frozen molecule test -s qemu
```

What it does:

- Select exactly one `output/<nativearch>/*.qcow2`, or use an absolute `IMAGE_PATH`.
- Create a private temporary `~/.molecule-vm-*` directory and a QCOW2 overlay backed by the source image.
- Check locked root/admin passwords and absence of standard authorized-key files in all local account homes offline;
  fail before injecting access if either check fails, without printing password fields or key contents.
- Inject only a transient `admin` SSH key
  and test-only passwordless sudo into the overlay using offline `virt-customize`; do not lock accounts,
  delete baked keys or inject SSH policy to repair the base.
- Boot native QEMU with EFI, then wait for SSH and sudo readiness on loopback.
- Check EFI boot, Fedora, Btrfs root, required packages, running services and absence of failed services.
- Read `/sys/fs/selinux/enforce` and require `1` for effective SELinux enforcing mode; fail on permissive, disabled,
  missing or unreadable state without changing configuration.
- Recheck root/admin password locks without disclosing shadow fields; require `sshd -t` to pass.
- Require the systemd-managed SSH listener to run `/usr/sbin/sshd -D` without configuration overrides;
  reject alternate `-f` files, `-o` settings
  and unknown listener invocation formats rather than inspect a different policy.
- Check `sshd -T -C` for both admin and root using the guest-visible SSH peer/local addresses and local port,
  including forward-confirmed reverse DNS when `UseDNS` is enabled; require `passwordauthentication no`,
  `kbdinteractiveauthentication no`, `permitrootlogin no`
  and `pubkeyauthentication yes` in each effective configuration.
- Stop the owned guest, then remove the overlay and temporary credentials.

Select `-s qemu` for explicit base lifecycle commands; use the separate wrapper below for collection compatibility.
Keep shared playbooks under `molecule/default/`; that directory no longer defines a default scenario.
Bound the completed-boot check to 240 seconds; a guest that remains activating fails verification.
Gather only distribution facts through setup; gather packages and services separately.

Converge checks readiness rather than installing missing packages or repairing the image.
The source image remains unchanged; test credentials are never exported into it.
SSH host-key checking is disabled only for the disposable loopback guest with its private transient identity.
Do not reuse that SSH configuration for deployments.

## Opt-in Base Test Reports

Run the reporting task explicitly when persistent command results and log snapshots are needed:

```bash
mise run test:report
# For a named build or another non-default source image:
IMAGE_PATH=/absolute/path/image.qcow2 mise run test:report
```

Keep using `mise run test` for the unchanged base command and its existing `VM_LOG_DIR` behavior.
The opt-in task accepts no arguments and invokes `molecule test -s qemu` without adding another destroy.
Find `result.json` in a unique `output/reports/qemu-<random>/` directory.
Only this reporting wrapper overrides inherited `VM_LOG_DIR` with `<report>/logs/`;
it does not also copy snapshots to the original log destination.
Record only existing regular, non-symlink `console.log` and `supervisor.log` snapshots there;
logs may be absent if the runtime never reached log archival.
Review these unredacted logs before sharing.
Never upload private runtime directories, transient keys or overlays.

Read the JSON as command-level evidence, not proof of individual Molecule phases or guest shutdown.
Cleanup remains `unknown`, even when the command succeeds.
Retained-state discovery inspects only an explicit `MOLECULE_EPHEMERAL_DIRECTORY/vm-state` pointer;
an empty pointer list does not prove that no workers or private state remain.
Expect unknown release/image fields to remain unset.
Use `mise run clean --image PATH` to preview image removal while preserving reports and logs;
follow the [cleanup safeguards](building.md#build-outputs) before deletion.

### Reporting-wrapper interruptions

Keep an interactive terminal when using `build:named` or `test:report`; both inherit the terminal, session,
process group and standard streams so `sudo` can prompt.
The wrappers forward the first SIGINT/SIGTERM only to the direct child PID, never the shared process group,
then wait without timeout, forced kill, extra destroy or state deletion.
Terminal signals may also reach children directly; command exit does not prove descendant or local/Lima worker shutdown.
Preserve retained state and follow the [recovery guide](troubleshooting.md) when shutdown is unconfirmed.
Ordinary command exits are preserved; signal exits use `128 + signal`.
Report-write failures preserve an existing command failure, but unavailable storage prevents report persistence.

## Host Runtime and Overrides

On Linux, install pinned QEMU with `mise install`, run `virt-customize` on the host and use QEMU KVM by default.
Keep firmware, libguestfs and KVM permissions as host prerequisites; use Homebrew QEMU on macOS.
The pinned `takumin/qemu-bin` release supports glibc Linux hosts (minimum glibc 2.27).
Upstream does not test its ARM64 binary.
Require native Linux `x86_64` and `aarch64` KVM image boots before treating this toolchain as runtime-validated;
helper regressions and successful installation alone do not establish compatibility.
On macOS, run QEMU on the host with HVF;
run offline customization via `sudo virt-customize` in the running Fedora Lima VM selected by `LIMA_INSTANCE`
(default `kiwi-builder`), matching the build wrapper.
Keep source images under your home directory so the builder can access both the backing image
and the temporary overlay through its writable home share.

Use the native `qemu-system-x86_64` or `qemu-system-aarch64` binary.
Cross-architecture testing is not provided.
Set `QEMU_ACCEL=tcg` explicitly to use slower software emulation when native acceleration is unavailable;
there is no silent local fallback:

```bash
QEMU_ACCEL=tcg mise run test
```

Configure runtime inputs as needed:

| Variable        | Behavior                                                                                                                         |
| --------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `IMAGE_PATH`    | Absolute path to a standalone QCOW2 image; required for custom output roots or multiple images                                   |
| `LIMA_INSTANCE` | macOS builder used for offline customization, default `kiwi-builder`; use the same value for builds and tests                    |
| `VM_SSH_PORT`   | Loopback SSH forwarding port, default `2222`; allowed range `1024`–`65535`                                                       |
| `QEMU_ACCEL`    | Linux `kvm` or macOS `hvf`; explicitly choose `tcg` for software emulation                                                       |
| `VM_LOG_DIR`    | Optional directory for teardown snapshots of only `console.log` and `supervisor.log`; CI sets this outside private runtime state |
| `QEMU_EFI_CODE` | EFI code firmware file; set together with `QEMU_EFI_VARS`                                                                        |
| `QEMU_EFI_VARS` | Matching EFI variables template; copied into private state before boot                                                           |

EFI firmware pairs are autodetected from common system and QEMU/Homebrew locations.
If detection fails, set both firmware overrides to existing,
architecture-matched files from the same firmware distribution.
Use an image matching the native CPU; `IMAGE_PATH` does not enable cross-architecture testing.

## Inspect and Clean Up a Test Guest

Run lifecycle phases separately to retain a guest while investigating:

```bash
uv run --group test --frozen molecule create -s qemu
uv run --group test --frozen molecule converge -s qemu
uv run --group test --frozen molecule verify -s qemu
uv run --group test --frozen molecule destroy -s qemu
```

Inspect `console.log` and `supervisor.log` in the private state directory reported by the runtime on failure.
Do not delete overlays or source images while a guest is running.
If cleanup cannot confirm shutdown, the runtime retains private state rather than risk deleting a live disk;
preserve that state while investigating.
Before customization, record the recovery pointer and a `customization-pending` marker in private state.
If customization fails or is interrupted, retain both even when QEMU has not launched:
local or Lima disk workers may remain active.
Start and destroy refuse marked state;
follow the [customization recovery procedure](troubleshooting.md#interrupted-overlay-customization) rather than retrying
cleanup or deleting the marker.
Never deploy a test overlay: it contains temporary access credentials and test-only sudo policy.
Set `VM_LOG_DIR` before creation and destruction to preserve logs even when startup failure triggers cleanup.
Snapshot logs after attempting supervisor-confirmed shutdown, including when shutdown fails;
retain live state on unconfirmed shutdown.
Do not upload the private state directory, overlays or keys.
Log snapshots are not redacted; review their contents
before sharing outside the repository's normal artifact access boundary.

## Collection Compatibility

Run the implemented, opt-in local task against a built native QCOW2 image:

```bash
mise run test:compat
```

Use `scripts/test-compat.py` through this task, not a bare `molecule test -s compat`:
the wrapper installs isolated pins, creates private work, records results and gates cleanup.
Use the same host prerequisites, native architecture, `IMAGE_PATH`, firmware and acceleration overrides as base tests.
Keep `mise run test` independent: the `qemu` scenario remains non-repairing and does not apply the collection.
No automatic CI compatibility stage is added.

### Pins and role inputs

Install [`drts.casc`](https://github.com/drts01/ansible-collection) at immutable commit
`5592311a54ea7c7782db8a258f1e53b3edeae73c` (manifest version `1.0.0`), `ansible.posix` `2.2.2` and `ansible.utils`
`6.1.1`.
The wrapper installs with `ansible-galaxy collection install --no-deps` into private work,
disables system collection scanning and validates the resolved versions and manifest identities.
Keep Galaxy dependency installation disabled in Molecule; do not substitute a floating branch or ambient collections.

Apply only `drts.casc.fedora_minimal` with these explicit inputs:

| Input                                         | Value                                                  |
| --------------------------------------------- | ------------------------------------------------------ |
| `fedora_minimal_packages_install`             | `[]` (no additional packages beyond the role baseline) |
| `fedora_minimal_ssh_port`                     | `22`                                                   |
| `fedora_minimal_ssh_permit_root_login`        | `false`                                                |
| `fedora_minimal_ssh_password_authentication`  | `false`                                                |
| `fedora_minimal_ssh_allowed_groups`           | `[]`                                                   |
| `fedora_minimal_services_enabled`             | `[chronyd, rsyslog]`                                   |
| `fedora_minimal_security_aide_init`           | `true`                                                 |
| `fedora_minimal_security_apply_kernel_sysctl` | `true`                                                 |

Retain loopback host-port forwarding to guest port `22` and the collection's fail-closed SSH guard.
Do not disable the guard, change the guest SSH port or add an `nc` relay.

### Network and verification contract

The compatibility create playbook explicitly invokes runtime `start --allow-network` for outbound QEMU user-mode NAT.
Allow host collection downloads and guest package-repository access.
Outbound access can reach host-accessible networks; prefer a disposable CI runner and provide no secrets.
This is a local opt-in recommendation, not an automatic CI workflow change.
Keep SSH forwarding bound to `127.0.0.1`; do not weaken the base scenario's restricted networking.

Require the following sequence and acceptance gates:

1. Create a fresh disposable overlay backed by the unchanged source image.
   Inject only transient test identity and test-only sudo; keep deployment credentials outside published artifacts.
2. Run shared non-repairing base verification before any role converge.
   Fail on missing base prerequisites; never let collection tasks repair an invalid base.
3. Converge only the selected role, require AIDE to read the active database successfully, then snapshot its SHA256.
   Use the shared `aide --list` task (AIDE 0.19+) to parse the database without scanning the filesystem.
   Discard the listing, retain error diagnostics and require exit status `0`.
   Converge again through Molecule idempotence and require zero changes.
4. Reset the cached connection and rerun shared base verification after converge.
   Check locked passwords and connection-specific effective SSH policy for admin and root, including `Match` behavior:
   password and keyboard-interactive authentication and root login disabled, public-key authentication retained.
5. Require fresh independent, non-multiplexed admin SSH with noninteractive umask `0027`,
   test-only sudo and an actual SFTP file transfer.
   Assert role packages, enabled/running chronyd and rsyslog, live core-dump sysctl policy, persisted hardening,
   protected ownership/modes and private host-key permissions.
   Parse sudoers and its includes with `cvtsudoers` from Fedora's existing `sudo` package,
   using JSON output and an isolated converter configuration; fail if the tool is missing or conversion fails.
   Require the three global sudo hardening settings and reject conflicting values or scoped overrides.
   Keep lifecycle playbooks at the scenario root and included task fragments under `molecule/compat/tasks/verify/`.
   Decode and validate that structured policy with native Ansible tasks in `sudo.yml`.
   Use `persisted.yml` to validate ordered sysctl assignments and read all PAM core-limit records;
   require the final core pattern and an explicit wildcard hard-zero limit.
   Match PAM's case-insensitive limit items/types and reject malformed records,
   conflicting values and no-limit exemptions.
   Use `getent`, command argument loops and assertions in `shells.yml` to check effective login/non-login Bash umasks
   for admin and root and the admin hard core limit, preserving PAM through `runuser`.
   Use `find`, `stat` and assertions in `hostkeys.yml` to check discovered and configured private host-key paths;
   reject skipped discovery paths, symlinked keys or parent directories and require root ownership and mode `0600`.
   Inspect protected paths without following links or reading file contents;
   require `/etc/ssh` to be a directory and `/etc/shadow` and `/etc/sudoers` to be regular files.
   Require a successful active AIDE database read again,
   then require its checksum to match the pre-idempotence snapshot.
6. Stop the guest with supervisor-confirmed shutdown before removing private state.
   Rehash the complete source image in the wrapper's finalization path, including failures;
   require unchanged SHA256 and successful cleanup as well as base, role and test success for an overall pass.

Keep collection-specific assertions separate from base verification.
The task and helper/schema regressions are implemented; a real image build,
VM boot and role convergence have not yet been validated for this compatibility workflow.
Report those runtime results separately when available.
VM compatibility evidence does not establish deployment provisioning or physical-hardware support.

### Results and recovery

Find persistent results in a unique `output/compatibility/<arch>-<random>/result.json`.
Set `COMPAT_REPORT_DIR` to override the parent directory, not the per-run directory.
The sanitized JSON records separate base validation, compatibility, test, cleanup,
source-unchanged and overall statuses, source image identity and before/after SHA256,
collection commit/resolved versions, Fedora release and native architecture.
Unavailable evidence remains failed or unset;
a collection failure cannot become a successful base-plus-collection result.
Only `console.log` and `supervisor.log` snapshots belong in the report's `logs/` directory.
Logs are not redacted; review them before sharing.
Never upload private work, runtime state, transient keys or disks, and never publish or deploy a test overlay.

Keep private controller work in `~/.molecule-compat-*`, outside operating-system temporary directories.
On unconfirmed cleanup, read the retained private work path printed by the wrapper.
On timeout or interruption, the wrapper cannot confirm that detached Molecule/Ansible workers stopped:
it skips automatic teardown, fails cleanup and retains private work and the Molecule pointer.
First inspect and stop any remaining owned Molecule/Ansible operations;
ensure no customization is still accessing the disk before attempting destruction.
Do not delete runtime state or the pointer while a guest or worker may remain alive.

After confirming worker shutdown, restore the printed work path and the report path in your shell,
then request supervisor-confirmed destruction from the repository root:

```bash
export MOLECULE_EPHEMERAL_DIRECTORY="<work>/molecule"
export COMPAT_COLLECTIONS_PATH="<work>/collections"
export VM_LOG_DIR="<report>/logs"
uv run --group test --frozen molecule destroy -s compat
```

Replace `<work>` and `<report>` with the retained private work and persistent report directories for that run.
If destruction cannot confirm guest shutdown, retain all private state and the pointer;
follow the [recovery guide](troubleshooting.md) rather than deleting a potentially live disk.

## Helper Regression Tests

Use `tests/ansible_helpers.py` for isolated local Ansible execution and expected fixture outcomes;
do not import runners from another test module.
Batch shell, host-key, AIDE, live core-policy
and SELinux fixtures into bounded local plays to reduce process startup overhead.
Keep fixture state isolated, reject unexpected success or unrelated failures,
and retain the real finder/stat and Bash startup checks.
These shims do not establish real guest PAM, SELinux or SSH behavior.

Run checks that do not require a built image or a running guest:

```bash
mise run check
```

Use `mise run check:fast` for routine feedback: run `check:python:fast`, `check:artifacts`,
then `check:workflows` sequentially, stopping on failure.
Use `check` for comprehensive acceptance: run `check:fast`, then `check:ansible`, sequentially and stop on failure.
Neither aggregate runs hooks; install pinned tools with `mise install` first.
Treat completion of the fast path in under 60 seconds as a target until measured, not a guarantee.
Keep comprehensive CI on `check`; do not promise a reduction in total CI time.
For contributor onboarding, follow it with `mise run setup:dev` to sync test dependencies and install Git hooks.
The Python check tasks also sync their locked test dependencies automatically.
Retain `mise run check:python` for the complete Python-only `tests/` suite, including fast and integration cases,
with the required Molecule test dependencies even for no-VM schema checks.
Keep `check:artifacts` on the unchanged native Node runner and `check:workflows` separate in `.github/workflows`.
Register the `ansible` pytest marker in `pyproject.toml` and mark actual local Ansible integration functions explicitly.
Keep static/schema assertions and mocked runners fast; do not mark an entire mixed module.
Keep file locations, dependencies, external-plugin usage and skip behavior unchanged.
See the [Development Guide](development.md) for aggregate checks and hooks.
Run the partitions directly, or omit `-m` for the complete `tests/` Python suite:

```bash
uv run --group test --frozen python -m pytest tests -m 'not ansible'
uv run --group test --frozen python -m pytest tests -m ansible
uv run --group test --frozen python -m pytest tests
uv run --group test --frozen python -m pytest .github/workflows
```

Select paths, node IDs or `-k` cases within a partition; for example,
run `uv run --group test --frozen python -m pytest tests/test_vm_test.py -m 'not ansible'`.
Add `--durations=20` to either partition to report the slowest tests.
Add `--collect-only -q` to each partition and the complete `tests/` command;
compare node IDs to confirm disjoint partitions whose union matches the complete suite.
Collect workflow helpers separately; distinguish marker deselection from skips.
Measure aggregate wall time separately from individual test durations;
see the [Development Guide](development.md#local-validation-commands) for commands.
Keep independent scenarios parametrized, but retain bounded Ansible batches and per-case outcome checks.
Report pytest skips with their reasons; do not substitute helper results for unavailable native-tool evidence.
CI runs these helper regressions on native Linux and macOS hosts; those jobs do not build or boot images.
Run archive-content cases with GNU tar and zstd on `PATH`; they execute the complete Linux workflow packaging step.
On macOS with BSD tar, those success cases are skipped;
missing and ambiguous image cases still run when zstd is available.

Run boot-state cases through local Ansible with a stub-only module `PATH`; no real systemctl command or guest is used.
Use `test_image_security.py` to check the declared locked admin password,
required image packages and the shared offline/runtime security checker with synthetic shadow entries,
temporary key files and mocked SSH settings.
Use `test_vm_test.py` to check pre-injection ordering and absence of security repairs;
use `test_molecule.py` to check non-repairing verification wiring.
These helper checks do not execute `kiwi/config.sh` or prove effective account or SSH state in a built image;
run the image validation scenario for that evidence.
Use the [CI and Automation guide](github-actions.md) to retrieve and test a Build artifact.
Passing helper tests does not establish that a build, KVM/HVF boot or physical deployment works.
