# ADR-0003: Validate unchanged artifacts through disposable QEMU overlays

Test the published base through disposable QCOW2 overlays rather than modifying the source image.
Accept explicit guest ownership and shutdown handling to keep test credentials out of artifacts
and avoid deleting live disks.

## Status

Accepted; retrospective.
Recorded on 2026-11-28; the original decision date is not established here.

## Context

The base ships without deployment credentials, but automated validation requires SSH access and elevated privileges.
Tests must distinguish image readiness from configuration supplied by the test harness.
A failed startup or teardown must not lead cleanup to delete a disk still used by QEMU.

## Decision

Use the shared QEMU runtime for native Linux and macOS guest validation, orchestrated through Molecule.
Create a disposable overlay backed by the unchanged standalone QCOW2 image in private runtime state.
Inject transient SSH identity and test-only passwordless sudo offline into the overlay, never into the source artifact.
Keep SSH forwarding bound to loopback and the transient client configuration scoped to that guest.

Use converge to check readiness, not install missing prerequisites or repair the base.
Keep role and application compatibility outside base verification,
as described in [ADR-0001](0001-base-image-boundary.md).
Overlay customization supplies test access,
so a successful test alone does not establish the source image's effective SSH policy.

Require the owning supervisor to confirm guest shutdown before deleting runtime state after launch.
Retain private state if shutdown cannot be confirmed rather than signal a potentially reused saved PID
or delete a live overlay.
Never publish, export or deploy a customized test overlay.

## Alternatives and trade-offs

Compare the validation model with these alternatives; this is retrospective analysis,
not a claim about the original selection process:

- Customize the source image directly: avoid overlay handling,
  but contaminate the artifact with test identity and configuration.
- Make a full disposable image copy: isolate test writes,
  but duplicate the disk instead of storing changes in an overlay.
- Repair missing prerequisites during converge: increase the chance of a passing test,
  but stop measuring whether the base supplies those prerequisites.
- Delete state unconditionally or signal a saved PID during cleanup: reduce retained files,
  but risk live-disk deletion or signaling an unrelated process.

## Consequences

Keep the original backing image available and unchanged while its overlay is in use.
Require offline customization tools in addition to QEMU; on macOS, use the Linux Lima builder for customization.
Accept supervisor, private-state and recovery complexity as part of test isolation.
Preserve retained state for investigation when teardown cannot confirm shutdown.

Report helper tests, real builds and guest boots as separate evidence.
A successful VM boot does not establish deployment provisioning, collection compatibility or physical-hardware support.
Use the guides for lifecycle and recovery procedures rather than treating this ADR as a cleanup runbook.

## Evidence

Consult the implementation and operational contracts:

- [Overlay customization, loopback networking and supervised lifecycle](https://github.com/digitalr00ts/kickstart/blob/trunk/scripts/vm-test.py)
- [Molecule scenario](https://github.com/digitalr00ts/kickstart/blob/trunk/molecule/qemu/molecule.yml)
- [Image validation behavior](../testing.md#image-validation-scenario)
- [Guest inspection and cleanup](../testing.md#inspect-and-clean-up-a-test-guest)
- [Failure recovery limits](../troubleshooting.md#molecule-validation-fails)
