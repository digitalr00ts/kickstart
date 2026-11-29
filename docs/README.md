# Documentation Hub

Build and test a minimal Fedora base on native Linux or macOS hosts: boot,
networking and Ansible prerequisites plus a secure baseline.
Keep applications, machine roles and site-specific configuration in
[`drts.casc`](https://github.com/drts01/ansible-collection).
Distinguish VM validation from deployment: access provisioning, cloud-init and a physical installer are not implemented.

## Operators

Use this path if you need to build, validate, and troubleshoot images.

1. [Build your first image](building.md#build-your-first-image): install host tools, run `mise run build`,
   and find the QCOW2 output.
2. [Test the built image](testing.md): boot and verify a disposable overlay.
3. [Troubleshoot a failure](troubleshooting.md): inspect build or guest failures without deleting live state.

## Contributors

Use this path if you are changing code, scripts, or automation.
Start without a VM:

```bash
mise install
mise run setup:dev
mise run check
```

Install [mise](https://mise.jdx.dev/getting-started.html) first; `mise install` supplies the pinned toolchain.
Use `setup:dev` to install contributor test dependencies and Git hooks, not to prepare an image build.
Use `mise run lint` for hooks.

`check` runs Python, Node artifact and workflow tests, not hooks; `mise run check:python` runs Python-only regressions.
Follow the Development Guide for aggregate and hook details.

1. [Development Guide](development.md)
2. [Testing Guide](testing.md)
3. [CI and Automation](github-actions.md)

## Quick Navigation

- Base ownership and contributor/operator quickstarts:
  [Project README](https://github.com/digitalr00ts/kickstart/blob/trunk/README.md)
- Build outputs and collection handoff: [Building Guide](building.md#handoff-to-drtscasc)
- Proposed collection compatibility acceptance criteria
  (not implemented): [Testing Guide](testing.md#proposed-collection-compatibility-stage-not-implemented)
- Architectural constraints and trade-offs: [Architecture Decisions](decisions/README.md)
- Local quality checks: [Development Guide](development.md)
- Non-repairing base validation and runtime evidence: [Testing Guide](testing.md)
- Read-only host prerequisites: `mise run doctor [--scope build|test|all]`
  (default `all`); no tool installation or guest launch/start, and no runtime proof
- CI pipeline layout: [CI and Automation](github-actions.md)
- Common failure recovery: [Troubleshooting Guide](troubleshooting.md)
