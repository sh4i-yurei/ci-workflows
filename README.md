# Shared CI workflows

These public reusable GitHub Actions workflows run the checks in the testing standard. Caller repositories own their test suites and coverage floor.

## Workflows

| Workflow | Checks |
| --- | --- |
| `python.yml` | pytest branch coverage, changed lines, floor, and mutation of the changed functions |
| `python-mutation.yml` | Mutation baseline of named Python functions at a named commit, started by hand |
| `javascript.yml` | Node test runner branch coverage, changed lines, and floor |
| `shell.yml` | Bats under kcov, changed lines, and floor |
| `powershell.yml` | Pester 5.7.1 tests on Windows PowerShell 5.1; changed lines and floor on Linux |
| `molecule.yml` | Caller Molecule scenarios under rootless Podman |
| `prometheus.yml` | promtool tests and every alert's firing and quiet cases |
| `tailscale.yml` | Tailscale validate tests of the policy and three mutations per grant or ACL |

## Inputs

On a push to a branch other than the default branch, the changed-line and floor steps compare with the merge base of that branch and the default branch.
The Python workflow mutates the functions a push changes, as the Python mutation section describes. The JavaScript workflow does not mutate; a caller runs `scripts/workflow-glue.sh mutate-javascript` locally before pushing. A caller can also run Python mutation locally with `scripts/workflow-glue.sh mutate-python`, which uses the same selection and survivors gate as CI.

Each language workflow accepts the caller's required numeric `coverage_floor` from 0 to 100. The Python workflow also requires `install_command` (how to install the caller's code and tests) and `caller_workflow` (the path to the caller's workflow for the floor comparison). It reads `[tool.mutmut].source_paths` from the caller's `pyproject.toml` to measure coverage over every declared path and to scope its changed-line step and local mutation command. A pull request must keep its floor at or above the base branch's value. The Python, JavaScript, shell, and PowerShell workflows require coverage reports produced by their test steps. The Molecule workflow runs the caller's `molecule/` scenarios. The Prometheus and Tailscale workflows take paths to caller rule tests and policy files.

The Python workflow also accepts `system_packages`, a JSON list of apt packages such as `["podman"]`, which defaults to `[]`. Its tests and mutate jobs install them in a step of their own before the caller's `install_command` runs, so an install command never needs `apt-get`.

Every language workflow also requires `caller_job`, the job ID in the caller workflow that invokes it. The floor ratchet checks that job in the working-tree caller workflow and reads its base floor, so different jobs may use different floors. When a pull request adds the job for the first time, the missing base job has no prior floor; the new job's requested floor and reported coverage are still checked.

The JavaScript workflow requires `install_command`, `caller_workflow`, and `mutation_sources`, a JSON list of source directories such as `["src"]`. The caller installs StrykerJS and configures its command runner to execute `node --test` for local mutation. The workflow writes Node's LCov report; local Stryker runs write the default JSON report at `reports/mutation/mutation.json`.

A TypeScript caller installs `typescript` in its `install_command` and keeps a `tsconfig.json` at the repository root, which turns on the strict type check. Its tests run with `node --test` on Node 22.18 or later with no build step. `.ts`, `.mts` and `.cts` files are sources for the changed-lines check and local mutation, following the same test-file rule as `.js`. Declaration files (`.d.ts`, `.d.mts` and `.d.cts`) are left out of both gates.

The shell workflow requires `caller_workflow`, `source_paths` (a JSON list of shell source folders, such as `["hooks", "skills/buildlog/scripts"]`), and `tests_path` (a Bats test file or directory). kcov measures each listed folder and writes Cobertura XML to `.coverage-shell/cov.xml`. The output folder is given to kcov as an absolute path, so a script that a test runs after changing directory is still measured. The changed-lines step treats a file ending in `.sh` or `.bash`, or an extensionless file whose `#!` line names `bash` or `sh`, as shell source.

The PowerShell workflow requires `caller_workflow`, `source_paths` (a JSON list of source folders, such as `["scripts/admin", "scripts/monitoring"]`), and `tests_path` (a Pester test file or directory). Its Windows job runs the tests under Windows PowerShell 5.1 with Pester 5.7.1, measures every listed folder, and uploads `coverage-jacoco.xml`. The dependent Linux job downloads that report and runs the floor and changed-line gates there, where the shared shell and Python checks are tested. Pester writes repository-relative JaCoCo paths with forward slashes, so the gates can read the Windows report on Linux.

The Molecule workflow requires `scenarios`, a JSON list of caller scenario names such as `["default"]`. It runs each scenario with `molecule test` on an Ubuntu runner using rootless Podman; the caller scenario defines its container images and verify assertions. Each caller scenario must read `PODMAN_EXECUTABLE` for the Podman command, because the workflow sets that variable to the runner's executable.

The Prometheus workflow requires `test_files`, a JSON list of promtool rule-test paths such as `["rules/test.yml"]`. One job passes all listed files to `promtool test rules` and checks their combined evidence for every referenced alert's firing and quiet cases. It resolves `rule_files` globs relative to each test file. Recording rules do not need these cases.

The Tailscale workflow requires `policy_file` and the caller's `TS_OAUTH_ID`, `TS_AUDIENCE` and `TS_TAILNET` secrets. GitHub issues an identity token, which the check exchanges for a short-lived Tailscale access token. The federated identity needs `policy_file:read` and its required read-only device scopes. The check sends the original HuJSON policy and each grant or legacy ACL mutation to Tailscale's validate endpoint. It never applies a policy. A surviving mutation needs a reason in the caller's `.mutation-survivors.yml`.

The caller must grant `id-token: write` in its workflow permissions so GitHub can issue the identity token.

## Python mutation

The Python workflow runs four jobs. `tests` runs the caller's tests with branch coverage, then the floor and changed-line checks. `plan` selects the functions the push changed and divides their mutants evenly into shards of at most 200. `mutate` runs one job for each shard, at most 10 at a time, and each shard adds its setup time and its speed to the run's summary. `checks` merges the shards' results and runs the survivors gate.

Require the `checks` job in the caller's ruleset. It runs even after another job fails, and passes only when every job before it passed or was skipped for a reason it prints, because GitHub counts a skipped job as a pass.

Mutation is skipped on a push to the default branch, because the branch's own push already ran it, when no Python function changed, and in a private repository. A newer push to the same branch cancels the older run, except on the default branch, where a newer run waits for the running one instead of cancelling it.

A mutation baseline measures functions that no push changed, such as before a fix, at any commit. `python-mutation.yml` runs the same `plan`, `mutate` and `checks` jobs as `python.yml`, at the commit in its `commit` input and on the functions in its `functions` input, without the `tests` job. `commit` is a full 40-character SHA. `functions` is a JSON list of mutmut function names, such as `["sample.x_add", "sample.other.xǁBoxǁsize"]`, each in one of the caller's `source_paths`; a name that is not, or that has no mutants, fails the plan. Its other inputs are `install_command`, `caller_job` and `system_packages`, as in `python.yml`. A caller starts it from a workflow that runs on `workflow_dispatch`, which GitHub offers only for a workflow file on the default branch, and passes its inputs through:

```yaml
on:
  workflow_dispatch:
    inputs:
      commit: {required: true, type: string}
      functions: {required: true, type: string}
jobs:
  baseline:
    uses: sh4i-yurei/ci-workflows/.github/workflows/python-mutation.yml@<sha>
    with:
      install_command: python -m pip install -e '.[test]'
      caller_job: baseline
      commit: ${{ inputs.commit }}
      functions: ${{ inputs.functions }}
```

The `checks` job's verdict is the baseline: the survivors gate's message for those functions at that commit. A private repository runs its baselines locally; there the plan is skipped and `checks` fails with a configuration error.

## Pinning a caller

Run `bash scripts/rehearse` from a caller's worktree, or pass `--caller <path>`, to rehearse that caller's push CI on the laptop. It runs every `run:` step of each job that uses `python.yml` or `shell.yml`, checks runner-package steps without installing anything, skips what the plan skips, and lists every other job as not rehearsed. The summary names runner packages the machine lacks. The script uses its own ci-workflows checkout as the shared repository; that checkout must hold the commit pinned by the caller. It removes its scratch folder unless given `--keep`.

Trigger the caller workflow on push only. A push run's checks on a pull request's head commit count toward the pull request's required checks, so a pull_request trigger would run the same checks a second time.

Call a workflow with a full commit SHA, then update the pin deliberately after reviewing changes:

```yaml
jobs:
  tests:
    uses: sh4i-yurei/ci-workflows/.github/workflows/python.yml@0123456789abcdef0123456789abcdef01234567
    with:
      coverage_floor: 80
      install_command: python -m pip install -e '.[test]'
      caller_workflow: .github/workflows/ci.yml
      caller_job: tests
```

The example SHA is a placeholder. Replace it with a real commit SHA from this repository. Python local mutation needs the shared checks' `mutation` extra, which pins mutmut 3.8.0. A caller's local installation must preserve that version; installing a different mutmut version makes function selection fail. The workflow's mutate job installs that extra before the caller's install command, so the install command must not install another mutmut version. The shared check dependencies are pinned in `pyproject.toml` and its transitive dependency constraints are pinned in `requirements/ci-lock.txt`.

### Updates open by themselves

`shared-updates.yml` runs here once a day. When the checks that a repository in its list uses have changed on `main`, it gets a pull request titled "Use the latest shared CI checks", on a branch of its own for that version. A change that it wouldn't notice, such as one in the documentation here, opens nothing. The line on top says what the repository's stored mutation results show under the new checks. Nothing merges by itself, and a pull request that was closed stays closed for that version. A newer version closes the older open pull request and opens its own.

A GitHub App opens them, with a key that only `main` of this repository can use. To add a repository, install the App on it and add its name to the list.

## Mutation survivors

A caller can justify equivalent or unkillable mutants in `.mutation-survivors.yml`. Entries form a list. Each entry names the exact mutant and gives a non-empty reason:

```yaml
- mutant: pkg.f.x__mutmut_3
  reason: Equivalent transformation
```

For StrykerJS, use the stable file, mutator, source location and replacement fingerprint key reported by the gate, such as `src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786`.

For a tailnet policy survivor, copy the `tailscale:` key printed by the policy check. The key uses the entry's content hash and mutation kind, so moving an entry keeps its reason valid and editing it requires a new reason.

Every survivor in the selected scope must be listed. A mutmut entry is stale when its mutant ran and did not survive, or when its mutant is missing from a file the run mutated or from a file that no longer exists. CI mutates only the changed files, so it keeps an entry for a file that exists but wasn't mutated, because the run can't judge it. A Stryker entry outside the selected files is retained while its source file exists; entries for deleted files or mutants that ran and did not survive are stale. Blank reasons fail regardless of scope.

The gate names everything it finds in one run, one line for each kind: mutants that ran without tests, stale entries, unexplained survivors and unexplained timeouts. A blank reason, or a selected function or file with no results, stops it before that.

## Mutation tool gaps

Shell and PowerShell have no mutation tool. Their workflows enforce tests and changed-line coverage.
Mutmut does not generate mutants for some Python functions, including functions with route decorators. The Python selector names each such function as a mutation tool gap in the local mutation output.
