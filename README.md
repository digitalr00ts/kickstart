# Fedora Image Builder

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)

Build a minimal Fedora 45 base with KIWI NG: boot, networking and Ansible prerequisites plus a secure baseline.
Keep applications, machine roles and site-specific configuration in
[`drts.casc`](https://github.com/drts01/ansible-collection).
Validate QCOW2 images with QEMU before deployment.

## Supported hosts

Use native Linux `x86_64`/`aarch64` or Apple Silicon macOS; cross-architecture builds are rejected.
On macOS, keep the checkout and test images under your home directory for Lima's shared mount.

## Build an image

Build Fedora 45 for your host CPU; no version or architecture arguments are needed.
For a complete walkthrough, follow [Build your first image](docs/building.md#build-your-first-image).

1. Clone this repository and open a terminal in its root directory.

2. Install the tools for your host:

   **Apple Silicon macOS** (requires Homebrew):

   ```bash
   brew install mise qemu
   ```

   **Fedora Linux**: install [mise](https://mise.jdx.dev/getting-started.html), then install KIWI system dependencies:

   ```bash
   sudo dnf install kiwi-systemdeps
   ```

3. Install pinned tools and check build prerequisites:

   ```bash
   mise install
   mise run doctor --scope build
   ```

   Fix any reported failures before continuing.
   Doctor does not install missing dependencies or prove a successful build.

4. Build the image:

   ```bash
   mise run build
   ```

   Allow `sudo` when prompted.
   On macOS, this command creates or starts the Fedora Lima builder and exports the image automatically.
   No manual Lima setup is needed.
   The wrapper syncs its locked Python build dependencies automatically.

5. Find the `.qcow2` image in `output/aarch64/` on Apple Silicon or ARM Linux, or `output/x86_64/` on x86 Linux.
   On macOS, the target architecture directory must be empty before a build;
   move existing artifacts aside before rebuilding.

### Test the built image

Install the [VM test prerequisites](docs/building.md#vm-test-prerequisites), then run from the repository root:

```bash
mise run doctor --scope test
mise run test
```

The test task syncs its locked Python test dependencies automatically; no contributor setup is required.
Testing boots a disposable overlay; it does not install or deploy the image.

Run `mise run test:compat` separately to test pinned `drts.casc.fedora_minimal` compatibility.
Read the [compatibility contract](docs/testing.md#collection-compatibility) first:
this opt-in task enables outbound NAT, which can reach host-accessible networks.
Prefer a disposable runner without secrets; base testing and automatic CI remain unchanged.
Find persistent sanitized results under `output/compatibility/<arch>-<random>/`.
Only helper/schema evidence is available so far; implementation does not establish a real build, boot or role converge.

## No-VM contributor quickstart

Install [mise](https://mise.jdx.dev/getting-started.html),
then run helper regressions without building an image or launching a guest:

```bash
mise install
mise run setup:dev
mise run check
```

`setup:dev` installs contributor test dependencies and Git hooks; run it after installing the toolchain.
Run `mise run doctor --scope dev` to diagnose contributor setup without repairs.
Run `mise run check:fast` for routine feedback or `mise run check` for all helper regressions.
Run `lint`, `lint:ansible` and `docs:build` separately for formatting, Ansible lint and strict documentation checks.
Choose checks with the [validation table](docs/development.md#choose-validation-by-change).
`check` aggregates the existing Python, Node artifact and workflow test suites; it does not run hooks.
See the [Development Guide](docs/development.md#local-validation-commands) for individual checks and hooks,
and [setup](docs/development.md#setup) for toolchain and Java/Jing prerequisites.

## Ownership

| Concern                                                                      | Owner                                                       |
| ---------------------------------------------------------------------------- | ----------------------------------------------------------- |
| Boot, EFI/Btrfs layout, networking and Ansible prerequisites                 | This repository                                             |
| Secure base policy: locked passwords, SSH restrictions, SELinux and firewall | This repository                                             |
| Image assembly, QCOW2 export and non-repairing base verification             | This repository                                             |
| Applications, machine roles and site-specific configuration                  | [`drts.casc`](https://github.com/drts01/ansible-collection) |
| Deployment identity and access provisioning                                  | Operator-owned prerequisite; not implemented here           |
| Collection compatibility validation                                          | Separate opt-in `mise run test:compat` task                 |

Use `mise run build:named` for repeated builds into unique output roots and an exact printed test command.
Use `mise run test:report` explicitly for persistent base-test results and diagnostic log snapshots;
keep ordinary `build` and `test` commands unchanged.

## Outputs and limitations

Find QCOW2 images in host `output/<arch>/` by default.
See the [Building Guide](docs/building.md#build-outputs) for output overrides, export behavior and cleanup.
See the [Testing Guide](docs/testing.md#host-runtime-and-overrides) for image selection,
firmware and acceleration options.

Keep these deployment boundaries in mind:

- Provision deployment access separately: shipped `admin` and `root` passwords are locked and password SSH is disabled.
  No deployment provisioner or cloud-init is configured;
  follow the [handoff contract](docs/building.md#handoff-to-drtscasc).
- Never deploy test overlays: they contain transient credentials and test-only sudo policy.
- Treat VM validation as VM evidence only:
  physical installation requires a future raw/installer workflow and hardware validation.

## Documentation

Use these guides for detailed procedures and references:

- [Docs Start Here](docs/README.md)
- [Building Guide](docs/building.md)
- [Testing Guide](docs/testing.md)
- [Troubleshooting Guide](docs/troubleshooting.md)
- [Development Guide](docs/development.md),
  including [documentation-site builds and preview](docs/development.md#documentation-site)
- [CI and Automation](docs/github-actions.md)

## License

This project is licensed under the Apache License 2.0.
See [LICENSE](LICENSE) for details.
