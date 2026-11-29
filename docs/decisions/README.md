# Architecture decisions

Use these architecture decision records (ADRs) to understand the constraints and trade-offs behind the current design.
Keep executable procedures in the build, test and development guides rather than duplicating them here.

## Records

Read the decisions by responsibility:

1. [ADR-0001: Separate the base image from roles and deployment identity](0001-base-image-boundary.md)
2. [ADR-0002: Build natively with a Linux Lima builder on macOS](0002-native-builds-and-lima.md)
3. [ADR-0003: Validate unchanged artifacts through disposable QEMU overlays](0003-disposable-overlay-validation.md)

## Record conventions

Treat the initial records as retrospective documentation of accepted, implemented decisions,
not proposals for new features.
Their recorded dates identify when the ADRs were written, not when the original decisions were made.
The alternatives describe present-day trade-offs;
they do not establish that the original authors evaluated those options.

Add new records with the next four-digit number and a descriptive filename.
Include status, recorded date, context, decision, alternatives, consequences and evidence where relevant.
Link source files through GitHub and operational procedures through the existing guides.
When changing an accepted decision, add a superseding record and mark the earlier record as superseded;
do not delete it.
