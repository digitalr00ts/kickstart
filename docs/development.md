# Development Guide

Change the minimal Fedora base here; keep applications,
machine roles and site-specific configuration in [`drts.casc`](https://github.com/drts01/ansible-collection).
Read the [ownership boundary](https://github.com/digitalr00ts/kickstart/blob/trunk/README.md#ownership)
before adding packages or services.

## Setup

Install [mise](https://mise.jdx.dev/getting-started.html), then run from the repository root:

```bash
mise install
mise run setup:dev
```

Use `mise.toml` for task definitions and tool version declarations; commit `mise.lock` for resolved tool pins.
Run `mise install` to install the pinned `uv`, `prek`, Node.js, Ruff, `jactionlint`, `tombi`, `rumdl`,
`aqua:owenlamont/ryl`, `aqua:ewhauser/shuck`, `zizmor` and `aqua:crate-ci/typos` tools,
plus `aqua:takumin/qemu-bin` on Linux and Lima on macOS only.
Keep Python management in `uv`: `.python-version` selects the interpreter and `uv.lock` locks Python dependencies.
Run `setup:dev` immediately after `mise install` to install contributor test dependencies and Git hooks.
The task runs `uv sync --group test --frozen`, then `prek install`.
Build and VM-test tasks sync their own Python dependency groups; neither requires `setup:dev`.
Replace the former `mise run setup` command with `mise run setup:dev`.
Tasks do not auto-install missing tools; run `mise install` explicitly before task execution.
Support Linux `x86_64`/`aarch64` and Apple Silicon macOS with prebuilt tool binaries.
Intel macOS is outside the current support scope; no Rust toolchain or Cargo fallback is required.

Complete and check tool locking with `mise lock` and `mise lock --check` after changing pins.
The lockfile includes Node download URLs and checksums through a corporate mirror.
Check mirror accessibility on the intended host before enforcing `mise install --locked`;
metadata completeness does not establish network access or portable installation.

No built image, QEMU or Lima guest is needed for helper regressions.
Install the [host build/test dependencies](building.md#prerequisites) only when running image workflows.
Full hook runs include KIWI description validation, which requires Java/Jing; CI installs `jing`.

## Choose Validation by Change

| Change or goal                       | Run                                                           | Limits and side effects                                                    |
| ------------------------------------ | ------------------------------------------------------------- | -------------------------------------------------------------------------- |
| Routine helper development           | `mise run check:fast`                                         | No images or VMs; excludes local Ansible integration                       |
| Comprehensive helper acceptance      | `mise run check`                                              | Includes local Ansible integration; excludes hooks and docs                |
| Formatting and active hooks          | `mise run lint`                                               | Can rewrite files; KIWI validation requires Java/Jing                      |
| Ansible playbooks                    | `mise run check` and `mise run lint:ansible`                  | Ansible lint is not part of normal `lint`                                  |
| Documentation                        | `mise run docs:build` and `mise run lint`                     | Strict site build plus formatting; review edits                            |
| Image descriptions or package policy | `mise run check:kiwi`, then build and test                    | Validate both releases/profiles; build and boot natively                   |
| Build/export or guest lifecycle      | Helper regressions, then `mise run build` and `mise run test` | Report build and guest evidence separately                                 |

Keep responsibilities distinct: use `check` for repository regressions, `lint` for formatting and static-analysis hooks,
and `test` to boot and verify a built image.
Run dedicated Ansible lint and documentation checks separately.

Replace the removed `mise run validate` aggregate with this explicit sequence for complete source acceptance:

```sh
mise run check &&
mise run lint &&
mise run lint:ansible &&
mise run docs:build
```

Stop on the first failure.
Expect the hook phase to modify files and fail when fixes need review; inspect the diff before rerunning.
These commands do not build images or boot guests.

## Daily Workflow

1. Create a branch.
2. Make focused changes and add helper regressions for error paths before using privileged builds or guests.
3. Run `mise run check:fast` for routine feedback; run `mise run check` for comprehensive acceptance,
   then run hooks and review formatting changes.
4. Build and boot an image when changing image contents, assembly or guest runtime behavior.
5. Report helper tests, builds and guest boots separately in the pull request;
   VM tests do not validate physical hardware.

## Local Validation Commands

```bash
mise run check
mise run lint
```

Run `mise run check:fast` during routine development.
It runs `check:python:fast`, `check:artifacts`, then `check:workflows` sequentially, stopping on a failure.
Run `check` for comprehensive acceptance: it runs `check:fast`, then `check:ansible`, sequentially and stops on failure.
Keep comprehensive CI on `mise run check`; the fast path does not replace integration coverage.
Treat a fast-path duration under 60 seconds as a target, not a guarantee until measured on the host.
Do not infer a total CI speedup from the split; comprehensive CI still runs both partitions.
Keep `check:kiwi` separate: it requires build dependencies and Java/Jing.
Run `mise run lint` for `prek run --all-files`, using `.pre-commit-config.yaml`.
Keep hooks separate from helper regressions: they may initialize isolated environments,
validate KIWI descriptions and apply formatting fixes; review the diff.
Run mise-managed tool hooks as system hooks through `mise exec` to share `mise.toml`/`mise.lock` pins without duplicate
hook-local tool installs.
Run the KIWI system hook through `mise run check:kiwi` to share the `uv.lock`-pinned build dependency group.
This task validates both architecture profiles for Fedora 44 and 45 and may synchronize `.venv`;
Java/Jing remains a host prerequisite.
Run Ansible lint through `mise run lint:ansible` using the frozen uv `lint` dependency group.
Keep this task check-only by default; pass `--fix` to apply changes.
Keep the manual `ansible-lint` hook check-only; it scans the whole repository, even when no files match.
Run `mise run lint:ansible --fix` explicitly to apply fixes, then review the diff.
Both invocations use the same `uv.lock`-pinned version and may synchronize `.venv`.
Keep the current stages explicit:

| Source             | Active commit hooks                                             | Separate validation                |
| ------------------ | --------------------------------------------------------------- | ---------------------------------- |
| Text and source    | Integrity checks; whitespace and smartquote fixes; typos checks | None                               |
| Shell              | Shuck lint and formatting                                       | None                               |
| GitHub Actions     | jactionlint; Shuck lint; pedantic offline zizmor security audit | Trusted online security audit      |
| TOML               | Tombi lint and formatting                                       | None                               |
| YAML and KIWI YAML | YAML checks; ryl lint and formatting; KIWI validation           | None                               |
| Markdown           | rumdl lint with fixes; shared text hooks                        | None                               |
| Python             | Ruff lint with fixes; Ruff formatting                           | `check:python` regressions         |
| Ansible            | Shared YAML checks                                              | Manual `ansible-lint` hook         |
| JavaScript         | Shared text hooks; no dedicated JavaScript linter or formatter  | `check:artifacts` Node regressions |

Run fast lint checks and deterministic formatters before committing.
Expect whitespace, smartquote, Shuck, Tombi, Ruff, ryl formatting and rumdl hooks to modify files.
Keep spelling and security hooks non-fixing; review their findings manually.
Review hook-applied changes, stage the intended files again, then retry the commit.
Keep image builds, VM boots and other expensive checks outside commit hooks.
Run the same pinned hooks over all tracked files in CI.
Let the hook runner fail when a hook modifies tracked files or reports an unresolved issue; never commit CI fixes.

Run the active offline security audit with `mise exec -- prek run zizmor --all-files`.
Audit all workflows when any workflow YAML or `actions.lock` changes, including lockfile-only commits.
Keep other generated lockfiles excluded from hooks.
Use the [trusted online audit](github-actions.md#workflow-security) for network-dependent security checks.

Run individual active hooks for narrower feedback:

```bash
mise exec -- prek run ryl --all-files
mise exec -- prek run rumdl --all-files
mise exec -- prek run zizmor --all-files
```

Run the separate manual Ansible lint hook explicitly:

```bash
mise exec -- prek run ansible-lint --all-files --hook-stage manual
```

Keep `ansible-lint` as the only manual hook; `mise run lint` does not run it.
Configure Ruff through `pyproject.toml` and `.config/ruff.toml`; retain the supplied `.config/ryl.toml`,
`.config/rumdl.toml` and `.config/tombi.toml` policies.
Include `*.kiwi` in ryl's YAML globs.
Run spelling checks with `mise exec -- prek run typos --all-files`.
Use `.config/typos.toml` for narrow spelling exceptions and generated lockfile/image exclusions;
run the CLI with `mise exec -- typos --config .config/typos.toml --force-exclude <paths>` without auto-fix flags.
Shuck replaces ShellCheck for standalone and workflow shell; jactionlint uses Ruff for embedded Python.
Use `.github/jactionlint.yaml` to keep its correctness profile aligned with the previous actionlint gate.
Use these tasks for narrower feedback:

| Task                         | Scope                                                    |
| ---------------------------- | -------------------------------------------------------- |
| `mise run check:fast`        | Fast Python, Node artifact and separate workflow suites  |
| `mise run check:python:fast` | Python regressions in `tests/` excluding `ansible`       |
| `mise run check:ansible`     | Actual local Ansible integration functions in `tests/`   |
| `mise run check:python`      | Complete `tests/` Python suite: fast and integration     |
| `mise run check:artifacts`   | Node artifact-cleanup and artifact-selection regressions |
| `mise run check:workflows`   | Python workflow helper regressions                       |
| `mise run check:kiwi`        | KIWI descriptions for both architecture profiles         |
| `mise run lint:ansible`      | Repository-wide Ansible lint without fixes               |

Retain `check:python` as the complete Python-only `tests/` entry point for compatibility;
it excludes Node and the separate `.github/workflows` suite.
For direct execution, select the same partitions explicitly:

```bash
uv run --group test --frozen python -m pytest tests -m 'not ansible'
uv run --group test --frozen python -m pytest tests -m ansible
uv run --group test --frozen python -m pytest tests
uv run --group test --frozen python -m pytest .github/workflows
```

Keep `check:artifacts` on its unchanged native Node runner and `check:workflows` on its separate Python location.
Register `ansible` in `pyproject.toml` and apply `@pytest.mark.ansible` explicitly to actual integration functions
that execute local Ansible, not entire mixed modules.
Keep static assertions, schema checks and mocked-runner tests in the fast partition.
Do not move files, add external pytest plugins or dependencies, or change skip behavior for this split.
Use pytest functions, plain assertions, narrow fixtures and named parameters for independent cases.
Keep batched Ansible inputs together rather than launching a play for every parameter.
Import shared helpers directly from `tests/`; pytest configures this import path for both test locations.
Keep strict configuration/marker validation and skip reporting enabled through `pyproject.toml`.
Schema checks still require Molecule from the test group even without a VM.

Select cases and report slow tests with:

```bash
uv run --group test --frozen python -m pytest tests/test_vm_test.py -m 'not ansible' -k uncertain_customization
uv run --group test --frozen python -m pytest tests -m 'not ansible' --durations=20
uv run --group test --frozen python -m pytest tests -m ansible --durations=20
uv run --group test --frozen python -m pytest tests --collect-only -q
uv run --group test --frozen python -m pytest tests -m 'not ansible' --collect-only -q
uv run --group test --frozen python -m pytest tests -m ansible --collect-only -q
uv run --group test --frozen python -m pytest .github/workflows --collect-only -q
```

Compare collected node IDs: the two `tests/` partitions must be disjoint and their union must match the complete suite.
Collect `.github/workflows` separately; marker deselection is not a skip.
Measure end-to-end `check:fast` wall time as well as pytest durations before reporting the under-60-second target
as met.
Reconcile named scenarios rather than comparing pre-migration method totals with parametrized case counts.
Report skips with their reasons; duration measurements alone do not establish a framework speedup.
These helper checks do not build or boot an image.
Compatibility runner mocks and Molecule schema checks likewise do not prove real role convergence.

## Measure Fast Feedback

Run the timing wrapper without changing the sequential fast-check contract:

```bash
mise run check:benchmark --label first --json
mise run check:benchmark --label warm --json
```

Read each suite's streamed failures and skip reasons, per-task time and end-to-end total.
Find timestamped JSON under `output/benchmarks/`, or pass `--json PATH` to select a destination.
Without `--json`, the wrapper only prints results.
Use labels as operator observations: `first` is not a verified cold-cache run, and `warm` is only a repeat run.
Do not clear shared caches to manufacture a cold baseline; record installation/cache conditions with measurements.
The wrapper runs the existing Python, Node and workflow tasks sequentially and stops on failure.
Use the existing `--durations=20` commands to diagnose slow pytest cases.
Do not infer comprehensive CI speed or VM performance from these measurements.

## Documentation Site

Use [Zensical](https://zensical.org/) to render the existing `docs/` Markdown without maintaining separate site content.
Keep documentation dependencies in the `docs` group, separate from image-build and test dependencies.
Run from the repository root:

```bash
mise run docs:build
mise run docs:serve
```

Build with the frozen `uv.lock` into ignored `site/`; `docs:build` fails on Zensical warnings.
Preview at <http://127.0.0.1:8000>; stop the preview with Ctrl+C.
Both tasks sync the docs dependency group automatically; neither requires `mise run setup:dev`.
Configure site metadata and navigation in `zensical.toml`; retain `docs/README.md` as the homepage.
Keep relative links between documentation pages and use GitHub URLs for files outside `docs/`.
Use the separate [documentation workflow](github-actions.md#documentation-publishing) to check pull requests
and publish `trunk` to GitHub Pages.
Set `project.site_url` to `https://digitalr00ts.github.io/kickstart/` for the project-site base path.
Enable GitHub Actions as the Pages source before the first deployment.

## Host Prerequisite Diagnostics

Run the read-only doctor before image work:

```bash
mise run doctor
mise run doctor --scope build
mise run doctor --scope test
mise run doctor --scope dev
```

Use `--scope dev` after contributor setup to check tool availability, Python pin compatibility,
executable Git-hook installation (including worktrees and `core.hooksPath`), Java/Jing, and lock download metadata.
Install missing pinned tools with `mise install`, install contributor dependencies/hooks with `mise run setup:dev`,
and install Java/Jing through the host package manager for full KIWI hooks.
The contributor scope does not import guest helpers, synchronize dependencies or verify every installed tool version.
Treat unavailable metadata or unsupported Python constraints as diagnostic failures, not permission to repair files.

Use the default `all` scope to check both build and test prerequisites.
Fix reported failures, then rerun the doctor.
The checker reports supported OS/CPU, executable availability, macOS checkout/image path constraints,
EFI firmware lookup, valid acceleration selection and Linux KVM permissions.
On macOS, the test scope queries QEMU's accelerator list with a bounded `-accel help` command; it does not boot a guest.
No built image is required.

The doctor does not install packages, invoke sudo, start Lima, run guest commands or change image/runtime files.
The doctor task uses `uv run --no-project`, avoiding project dependency synchronization.
Other tasks using `uv run --frozen` can still synchronize the Python environment. uv can acquire the interpreter
selected by `.python-version` if it is not already available.
Keep the Python 3.15 pin aligned with `pyproject.toml`;
the lockfile uses Ansible Core 2.22 for controller compatibility.
Passing diagnostics does not prove complete KIWI system dependencies, matching firmware contents, Lima guest readiness,
usable acceleration or a successful build/boot.
Follow the build/test guides for runtime proof.

## Image Validation

For a full native build and VM test pass:

```bash
mise run build
mise run test
```

For explicit Molecule lifecycle commands,
use `uv run --group test --frozen molecule test -s qemu` and `uv run --group test --frozen molecule destroy -s qemu`.
See the [Testing Guide](testing.md) for image selection and acceleration.

Run `mise run test:compat` explicitly for pinned collection compatibility on a fresh overlay.
The wrapper uses the frozen test dependency group, installs private collection pins with `--no-deps`,
and enables outbound NAT only for this separate scenario; base testing and automatic CI remain unchanged.
Follow [Collection Compatibility](testing.md#collection-compatibility) for role inputs, security/idempotence gates,
persistent sanitized reports and retained-work recovery.
Prefer a disposable runner without secrets: outbound traffic can reach host-accessible networks.
Report helper/schema checks, real builds, VM boots and role convergence as separate evidence;
the implemented compatibility workflow has not yet been runtime-validated.

## Code Areas

- `kiwi/`: image descriptions and in-image configuration script
- `scripts/`: build wrapper, filtered image export, read-only host doctor, disposable QEMU runtime and artifact helpers
- `tests/`: helper and lifecycle regression tests
- `molecule/`: scenario lifecycle and verification playbooks
- `docs/`: operator and contributor documentation

## Quality Expectations

- keep shell scripts strict with `set -euo pipefail`
- keep docs aligned with executable commands
- avoid committing generated artifacts under `output/`
- keep base verification non-repairing and collection compatibility separate;
  use the [collection compatibility contract](testing.md#collection-compatibility)
- review optional KIWI `*.packages` manifests when changing image packages; justify growth against the base purpose
