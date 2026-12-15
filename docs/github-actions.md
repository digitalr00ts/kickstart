# CI and Automation

Use the repository workflows to check source, build native images,
test downloaded artifacts and clean expired artifacts.
Workflow definitions are not evidence of a successful end-to-end image build or boot.

## Workflow Layout

| Workflow                | Trigger                                                               | Responsibility                                                                       |
| ----------------------- | --------------------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| `ci.yaml`               | Push and pull request                                                 | Native Linux/macOS no-VM regressions; separate Linux pre-commit hooks through `prek` |
| `docs.yml`              | Selected changes on `trunk` pushes and pull requests; manual dispatch | Strict documentation build; publish trusted `trunk` builds to GitHub Pages           |
| `build.yml`             | Selected source changes; manual dispatch                              | Native Fedora image build and artifact upload                                        |
| `test-image.yml`        | Successful trusted `trunk` push build; manual dispatch                | Artifact retrieval, integrity checks and real Molecule VM validation                 |
| `cleanup-artifacts.yml` | Weekly schedule; manual dispatch                                      | Expiry-aware artifact cleanup or preview                                             |

Use `security.yml` for authenticated workflow-security audits on trusted `trunk` pushes,
weekly schedules and manual dispatch.

## Source Checks

```bash
mise install
mise run setup:dev
mise run lint
```

Install mise first; use `mise run lint` for `prek run --all-files`.
Run the same formatting and lint hooks locally and in CI;
hook-applied edits fail the CI run rather than being committed.
Review and stage local fixes before retrying a commit.
Install system Java/Jing for KIWI description validation.
Share tool pins from `mise.toml` and `mise.lock` between local checks and CI through `mise exec` system hooks.
Run the manual Ansible lint hook through `mise run lint:ansible` using the frozen uv lint dependency group.
Run the KIWI hook through `mise run check:kiwi` using the frozen uv build dependency group.
See [Development](development.md#local-validation-commands) for manual-stage checks and hook side effects.
Run comprehensive helper acceptance, matching the existing CI invocation, with:

```bash
mise run check
```

Keep the production workflow unchanged: CI continues to invoke `mise run check`.
Run `check:fast`, then `check:ansible` sequentially and stop on failure through that aggregate.
Run `mise run check:fast` locally for routine feedback; it runs `check:python:fast`, `check:artifacts`,
then `check:workflows` sequentially, stopping on failure, without hooks; `mise install` supplies Node.js.
Keep `check:artifacts` on the unchanged native Node runner and workflow helpers in their separate Python suite.
Select `tests/` with `-m 'not ansible'` for `check:python:fast` and `-m ansible` for `check:ansible`.
Use the registered `ansible` marker only on actual local Ansible integration functions;
keep static/schema checks and mocks fast without changing files, dependencies, plugins or skips.
Retain `mise run check:python` for the complete `tests/` Python-only suite, including both partitions;
it installs the test dependency group with the frozen lockfile.
Treat under 60 seconds for local `check:fast` as a target until measured, not a guarantee or a total CI speedup claim.

For direct execution, run `uv run --group test --frozen python -m pytest tests`.
Run archive helpers with `uv run --group test --frozen python -m pytest .github/workflows`.
Keep these locations separate in the aggregate task; Node tests retain their native runner.
Report parametrized scenario counts and platform/tool skip reasons separately for each host.
CI runs helper regressions on `ubuntu-24.04` and `macos-latest`;
these mocked/schema checks do not validate image assembly, KVM/HVF boot or physical hardware.
The pre-commit job runs separately on Linux with a 15-minute timeout.

## Workflow Security

Run authenticated zizmor audits through `security.yml` on pushes to `trunk`, weekly on Monday at 04:17 UTC,
or by manual dispatch from `trunk`.
Keep `trunk` as the default branch so GitHub delivers scheduled events.
Scan the exact trusted triggering commit; do not trigger authenticated scans from pull requests.
Use only the read-only built-in GitHub token, exposed to the scanner step alone.
Online audits include checks unavailable in offline mode, such as known vulnerable actions.
Run `mise exec -- prek run zizmor --all-files` for the offline audit used by normal commits and CI lint.
Audit the full workflows directory when workflow YAML or `actions.lock` changes, even for lockfile-only commits.

Retain `.github/workflows/actions.lock` to pin direct and transitive action dependencies.
Run `gh actions-lock` after changing action references or adding workflows;
review the generated commit pins before committing the lockfile with the workflow change.
Do not hand-edit the lockfile or duplicate its pins inline solely to satisfy scanners.

Retain the scoped `dangerous-triggers` exception in `test-image.yml` only
while its job guard requires a successful same-repository `trunk` push and its token remains read-only.
Protect `trunk` against untrusted pushes; reevaluate the exception if those trust conditions change.

## Documentation Publishing

Run `mise run docs:build` to build the Zensical site with frozen docs dependencies and fail on warnings.
Use `docs.yml` to check selected pull-request changes and publish successful builds from `trunk`,
without building images or launching VMs.
Trigger automatic runs only for changes under `docs/`, `zensical.toml`, Python dependency/configuration files
(`pyproject.toml`, `uv.lock`, `.python-version`),
mise configuration/lockfiles, the documentation workflow, or the action lockfile; retain manual dispatch for any ref.
Do not require the path-filtered documentation check in branch protection:
unrelated changes skip the workflow and can leave that required check pending.
Keep unconditional CI checks as merge gates.
Manual dispatch also publishes only when the selected ref is `trunk`;
pull requests never upload or deploy Pages artifacts.
Upload only generated `site/` output as the Pages artifact with one-day retention; keep it untracked.
Grant `pages: write` and `id-token: write` only to the deploy job, after the read-only build succeeds.
Cancel superseded documentation build jobs for the same pull request or source ref.
Keep cancellation at build-job scope so it cannot interrupt a running deployment.
Serialize deployments in the `github-pages` concurrency group without cancelling an active deployment.

Enable the site once under **Settings → Pages → Build and deployment → Source → GitHub Actions**.
Configure the `github-pages` environment to permit deployments only from `trunk`.
Push the workflow to `trunk`, or dispatch **Documentation** from `trunk`, then check the deployment URL:
<https://digitalr00ts.github.io/kickstart/>.
The URL becomes available only after a successful deployment.
Treat published documentation as public; do not include credentials or private operational data in `docs/`.
To roll back, revert the documentation change on `trunk` and let the workflow redeploy.
See [Documentation Site](development.md#documentation-site) for local preview and configuration.

## Native Image Builds

Build selected source changes on pushes to `trunk` and `develop`, and pull requests targeting `trunk`.
Dispatch **Build** with Fedora version `45` (default) or `44` and architecture `x86_64` or `aarch64`.
The workflow chooses a native Ubuntu runner
(`ubuntu-26.04` for `x86_64` or `ubuntu-26.04-arm` for `aarch64`)
and runs KIWI inside a privileged `fedora:44` container.
Build automatic runs as a native `x86_64`/`aarch64` matrix with Fedora 45;
keep manual runs limited to the selected architecture and Fedora version.
Keep both matrix jobs running if either fails; there is no cross-build mode.
Keep the pinned Fedora 44 builder container independent of the selected image release.
Cancel superseded automatic build matrices only within the same event, source ref, architecture set and Fedora version.
Keep each manual dispatch in its own concurrency group so another dispatch cannot replace it.

Privileged containers share the runner kernel.
Loop-device allocation and mounts must work on that kernel; hosted-runner compatibility is unverified.
Do not describe this as Fedora VM isolation or a validated build environment.
The workflow checks native architecture and available loop support before building;
runtime validation is still required.

Package exactly one QCOW2 from `output/<arch>/`, plus optional package manifests, as a `.tar.zst` archive.
Image artifacts use `fedora-<version>-<arch>-<short-sha>` names and 30-day retention.
Build metadata is uploaded separately with 90-day retention.

## Artifact Retrieval and VM Validation

Run image tests automatically after a successful **Build** triggered by a same-repository push to `trunk`.
Exclude pull-request builds, fork builds, unsuccessful builds and other branches.
Test both `x86_64` and `aarch64` artifacts from that exact completed build run as a native matrix,
using `ubuntu-26.04` and `ubuntu-26.04-arm` respectively, and check out its source commit.
Keep both matrix jobs running if either fails; keep manual tests limited to the selected architecture.
This adds two VM-test jobs per qualifying build; it is a post-build check,
not a prerequisite for uploading the build artifact.
Keep token permissions read-only.
The workflow must exist on the default branch for GitHub to deliver completion events.

Dispatch **Test Kiwi NG Image** manually with the native image architecture.
Optionally provide a successful Build `run_id` and exact `artifact_name` for reproducible selection.
Without a run ID, search successful same-repository Build runs for the latest matching unexpired image artifact.
Reject ambiguous matches and expired or wrong-architecture artifacts.
Download from the selected run using its run ID, not from the current Test workflow run.

Serialize tests with the same source identity, architecture set and artifact request without cancelling an active run;
allow guest teardown to finish.
Use the upstream Build run ID for automatic tests or the requested Build run ID for explicit manual selection.
Keep distinct upstream build runs in separate groups so their pending tests do not replace each other.
Group manual latest-artifact requests by the selected source ref when no Build run ID is supplied.
Do not treat concurrency as a durable FIFO queue: newer equivalent requests can replace pending requests.

Extract exactly one image with the workflow's safe archive helper.
Check that it is standalone QCOW2 without external backing/data files, then run `qemu-img check`.
Install pinned QEMU and `uv` through mise; install native EFI firmware
(`ovmf` for `x86_64`, `qemu-efi-aarch64` for `aarch64`)
and libguestfs through the system package manager, then sync project test dependencies;
run the real Molecule `qemu` scenario, not a placeholder validation command.
Use KVM when accessible; the workflow explicitly requests TCG otherwise.
TCG can be substantially slower.

Run the same scenario locally with:

```bash
mise run test
```

The workflow attempts Molecule destruction after tests and reports actual integrity, test and cleanup outcomes.
On failure, upload only `console.log` and `supervisor.log` after the cleanup attempt, with seven-day retention.
The runtime snapshots these logs outside private state before deleting it, including on startup failure;
missing logs are ignored.
Never upload overlays, keys or the full runtime directory.
Logs are not redacted; treat them as diagnostic artifacts subject to repository artifact access controls.
Artifact integrity alone does not establish guest boot success.
See [Testing](testing.md) for overlay isolation and logs.

## Local Collection Compatibility

Keep the existing base CI unchanged: no workflow automatically runs `mise run test:compat`.
Helper/schema regressions can check the compatibility wrapper and scenario without booting a guest;
they are not runtime compatibility evidence.
Run the task explicitly against a native image using the
[collection compatibility contract](testing.md#collection-compatibility).
Prefer a disposable CI runner without secrets when choosing a host for this opt-in local task:
its explicit `start --allow-network` permits outbound NAT to host-accessible networks.
Do not weaken base guest networking or imply that real image build/role convergence has been validated.

Keep compatibility reports separate from base CI outcomes.
The wrapper persists a sanitized `result.json`
and only console/supervisor log snapshots in a unique `output/compatibility/<arch>-<random>/` directory;
`COMPAT_REPORT_DIR` overrides its parent.
No automatic compatibility upload is configured.
If sharing results manually, review unredacted logs and upload only the result and those log snapshots,
never private work, runtime directories, transient keys or disks.
Follow [retained-work recovery](testing.md#results-and-recovery) before manual teardown after a timeout or interruption.

## Artifact Cleanup

Run scheduled cleanup weekly on Sunday at 02:00 UTC.
Scheduled runs delete eligible expired artifacts; manual dispatch defaults to preview with `dry_run: true`.

Honor each artifact's declared expiry by default,
with fallback retention of 30 days for images and 90 days for metadata.
Use manual `retention_days` only for an intentional global override from 1 to 365 days;
leave it empty to preserve normal artifact-specific retention.
Preview the candidates before disabling dry-run.
Grant `actions: write` only to the cleanup job for artifact deletion;
keep workflow-level permissions read-only so future jobs do not inherit deletion access.
Use `actions: read` for artifact retrieval.

## Dependency Caching

Reuse mise-action's existing tool cache; do not add a second tool cache.
Cache uv downloads under `.cache/uv` in the checkout for host regressions, lint, documentation and image assembly;
set `UV_CACHE_DIR` explicitly so both hosts and the builder container use that path.
Keep image tests without a dedicated uv cache:
automatic `workflow_run` jobs have read-only cache access and cannot populate an image-test-only key.
Defer that cache until a trusted push-triggered producer is justified; do not expand cache-write permissions.
Cache prek hook environments separately under `.cache/prek`, selected through `PREK_HOME` in the lint job.
Keep cache keys separate by job purpose, runner OS and architecture.
Invalidate uv caches when Python dependency/configuration files or mise configuration/lockfiles change;
invalidate prek environments when the hook configuration, Python version or mise configuration/lockfiles change.
Use exact keys without fallback restore keys; rerun frozen dependency synchronization and all checks on cache hits.
Treat caches as disposable acceleration, never validation evidence.
Do not store secrets in caches; fork pull requests can read accessible base-branch caches,
while pull-request cache writes remain scoped to their merge ref.
Never cache `.venv`, generated images, overlays, test keys or private runtime state.
Retain the existing artifact packaging, retention and upload rules independently of caches.

## Optimization Next Steps

- [ ] Complete `mise run check` with sufficient time for local Ansible integration before merging.
  Keep fast/helper results separate from comprehensive acceptance; rerun `mise run lint` and `mise run docs:build`.
- [ ] Measure at least three comparable cold-cache and warm-cache Actions runs per host/architecture.
  Record queue time, mise setup, cache restore/save, dependency installation, checks, and total job duration;
  compare runner execution time separately from end-to-end elapsed time.
- [ ] Confirm cache hits after an unchanged lockfile run, misses after dependency/configuration changes,
  and successful execution with caches unavailable.
  Remove caches whose transfer overhead exceeds their benefit.
- [ ] Confirm documentation builds run for each filtered input and manual dispatch, but not unrelated source changes.
  Check branch protection/rulesets before requiring or renaming checks;
  use an always-reporting gate if documentation validation must become required.
- [ ] Review branch-protection requirements before deduplicating branch-push and pull-request CI runs.
  Preserve protected-branch push checks, fork-PR coverage and `mise run check` on Linux and macOS.
  Do not change image-build triggers as part of that optimization.
- [ ] Run real native image builds and VM tests on both architectures.
  Record KVM versus TCG, firmware resolution, boot, verification and confirmed teardown separately from helper tests;
  do not infer runtime success from mocked firmware package-selection checks.
- [ ] Reassess the lint timeout against observed cold-cache duration and check for cancellations or cache churn.
  Report measured improvements and regressions before claiming a speedup.

## Failure Triage Order

1. Read pre-commit output first.
2. Check runner architecture, container loop/mount support and KIWI build logs.
3. Check artifact selection, download, extraction and QCOW2 integrity output.
4. Check Molecule create/converge/verify and cleanup logs.
5. Reproduce locally with the same image and runtime overrides.
