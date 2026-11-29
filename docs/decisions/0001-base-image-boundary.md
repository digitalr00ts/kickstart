# ADR-0001: Separate the base image from roles and deployment identity

Keep the Fedora base reusable across personal laptops
and servers by separating base prerequisites from machine-specific configuration.
Accept a separate deployment-access step rather than embed deployment credentials
or role configuration in the published image.

## Status

Accepted; retrospective.
Recorded on 2026-11-28; the original decision date is not established here.

## Context

The image must supply boot, networking
and Ansible prerequisites plus a secure baseline without becoming a complete machine role.
Applications, roles and site configuration vary between machines,
while deployment credentials must remain separate from distributable artifacts.
The project already assigns role configuration to [`drts.casc`](https://github.com/drts01/ansible-collection).

## Decision

Keep image layout, base packages and base security policy in this repository.
Require a base-purpose justification for package and service additions.
Keep applications, machine roles and site-specific configuration in the collection.

Ship locked `admin` and `root` passwords with password and keyboard-interactive SSH authentication
and root SSH login disabled.
Keep deployment identity, public-key access
and intended privilege policy in a separately controlled provisioning process.
Do not treat transient test-overlay access as deployment provisioning.

## Alternatives and trade-offs

Compare the boundary with these alternatives; this is retrospective analysis,
not a claim about the original selection process:

- Bake roles and site configuration into the image: reduce later configuration steps,
  but couple base releases to machine-specific changes.
- Embed deployment keys or a shared login: provide immediate access,
  but distribute identity with the artifact and complicate credential rotation.
- Provision access with cloud-init here: provide a first-boot integration path,
  but add a provisioning mechanism and its configuration lifecycle.
  Cloud-init is not configured in the current image.

## Consequences

Publish the original base artifact without transient test keys or test-only sudo policy.
Arrange deployment access separately before applying collection customization;
a successful VM test does not make the shipped image accessible.

Keep collection compatibility separate from non-repairing base verification.
Collection integration and deployment provisioning remain unimplemented here;
this ADR does not approve a particular future provisioner.
Physical installation also remains outside the implemented workflow.

## Evidence

Consult the implementation and operational contracts:

- [Project ownership rules](https://github.com/digitalr00ts/kickstart/blob/trunk/AGENTS.md#ownership)
- [Base account and SSH policy](https://github.com/digitalr00ts/kickstart/blob/trunk/kiwi/config.sh)
- [Collection handoff contract](../building.md#handoff-to-drtscasc)
- [Proposed collection compatibility criteria](../testing.md#proposed-collection-compatibility-stage-not-implemented)
