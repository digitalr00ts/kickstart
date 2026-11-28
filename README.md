# Fedora Image Builder

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)

Build a minimal Fedora 44 base with KIWI NG: boot, networking and Ansible prerequisites plus a secure baseline.
Keep applications, machine roles and site-specific configuration in
[`drts.casc`](https://github.com/drts01/ansible-collection).
Validate QCOW2 images with QEMU before deployment.

## Supported hosts

Use native Linux `x86_64`/`aarch64` or Apple Silicon macOS; cross-architecture builds are rejected.
On macOS, keep the checkout and test images under your home directory for Lima's shared mount.

## Build and test quickstart

Run from the repository root.
On Apple Silicon macOS, install host tools and build and test an image:

```bash
brew install mise qemu
mise install
mise run setup
mise run doctor
mise run build
mise run test
```

On Fedora Linux, install the [build and test dependencies](docs/building.md#prerequisites),
then run the commands above starting with `mise install`.
Doctor checks host prerequisites without installing tools or starting guests;
it does not prove a successful build or boot.

## No-VM contributor quickstart

Install [mise](https://mise.jdx.dev/getting-started.html),
then run helper regressions without building an image or launching a guest:

```bash
mise install
mise run setup
mise run check
```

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
| Collection compatibility validation                                          | Proposed separate stage; not implemented here               |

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
