# ADR-0002: Build natively with a Linux Lima builder on macOS

Assemble images on native Linux or inside a native-architecture Fedora Lima VM on Apple Silicon macOS.
Accept separate host execution paths to retain a Linux build environment without supporting cross-architecture builds.

## Status

Accepted; retrospective.
Recorded on 2026-11-28; the original decision date is not established here.

## Context

KIWI image assembly needs Linux system dependencies and privileged disk and mount operations.
Supported development hosts are Linux `x86_64` and `aarch64`,
and Apple Silicon macOS. macOS needs a Linux assembly environment,
but the build artifact must remain available to the host for testing.

## Decision

Dispatch native Linux builds directly to KIWI through the build wrapper.
On macOS, create or reuse a Fedora Lima builder with the host's native architecture.
Normalize architecture aliases and reject build requests that differ from the host architecture.

Keep macOS image assembly and its Python build environment on the builder's Linux filesystem, not the shared home mount.
Export exactly one QCOW2 image and optional package manifests to the host output architecture directory.
Use the default host artifact contract `output/<arch>/`, with an override for the output root.

Use Lima as the macOS Linux builder and offline-customization environment, not as the finished image's test runtime.
Run test guests through the shared QEMU runtime on the host.
Explicit QEMU TCG selection is a slower runtime option, not cross-build support.

## Alternatives and trade-offs

Compare the execution model with these alternatives; this is retrospective analysis,
not a claim about the original selection process:

- Cross-architecture emulated builds: broaden target selection from one host,
  but introduce emulation costs and additional platform assumptions.
- A Linux-only contributor workflow: remove macOS dispatch and export complexity,
  but exclude a supported development host.
- A container-only build model: package Linux userspace,
  but still depend on the host or a Linux VM for privileged disk and mount operations.
  The existing CI build uses a privileged Fedora container; it is not a substitute for the macOS Lima environment.

## Consequences

Require a native host or runner for each target architecture.
Maintain both Linux execution and macOS builder/export paths.
Keep the macOS checkout and test images under home for access through Lima's writable share.

Accept builder lifecycle and artifact-transfer overhead to keep privileged assembly on a Linux filesystem.
Treat successful helper tests or tool installation as insufficient evidence of a real image build or guest boot.
Hosted-runner loop and mount compatibility remains unverified by these instructions.

## Evidence

Consult the implementation and operational contracts:

- [Native build dispatch and macOS export](https://github.com/digitalr00ts/kickstart/blob/trunk/scripts/build.sh)
- [Fedora Lima builder configuration](https://github.com/digitalr00ts/kickstart/blob/trunk/lima/kiwi-builder.yaml)
- [Filtered image export](https://github.com/digitalr00ts/kickstart/blob/trunk/scripts/export-image.sh)
- [Build prerequisites](../building.md#prerequisites)
- [Build output contract](../building.md#build-outputs)
- [CI build environment and limits](../github-actions.md#native-image-builds)
