# Architecture

How the pieces of this repository fit together, and which piece owns each shared thing. When a
change doesn't fit this, change this file first, on purpose, in the same commit.

## The shape

Callers use one reusable workflow per kind of code. Each workflow runs the caller's own tests and
coverage tool, then hands the results to one Python command-line tool, `ci_workflows`, which makes
every pass or fail decision. Shell logic the workflows share lives in one script. Nothing in a
workflow file decides a verdict on its own.

The PowerShell workflow runs Pester 5.7.1 under Windows PowerShell 5.1 on a Windows runner,
matching the caller's runtime. It uploads its JaCoCo report for a dependent Ubuntu job to run
the existing floor and changed-line gates. Those shared shell and Python gates are tested on Linux.

```
caller repository
  └─ .github/workflows/*.yml  (workflow_call, pinned by commit SHA)
       ├─ runs the caller's tests and coverage tool
       ├─ scripts/workflow-glue.sh   base commit, diffs, source filtering
       └─ python -m ci_workflows <command>   every verdict
```

## The pieces

| Piece | Owns | Must not |
|---|---|---|
| `.github/workflows/<kind>.yml` | One reusable workflow per kind: `python`, `javascript`, `shell`, `powershell`, `molecule`, `prometheus`, `tailscale`. Each installs pinned tools, runs the caller's tests, and calls the CLI. | Decide a verdict in shell; every pass or fail comes from the CLI |
| `.github/workflows/python-mutation.yml` | A mutation baseline: `python.yml`'s `plan`, `mutate` and `checks` jobs, without `tests`, at the commit and on the mutmut function names a caller passes in. | Differ from `python.yml`'s mutation jobs in anything but the checkout's commit, the plan's inputs and the missing `tests` job |
| `.github/workflows/mutation-baseline.yml` | This repository's own baseline, started by hand with `workflow_dispatch`, calling `python-mutation.yml` on this package. | Run on push |
| `.github/workflows/shared-updates.yml` | Starting `shared-update.yml` for each repository that calls these workflows, once a day and by hand. It holds the list of those repositories. | Hold a key or decide anything about an update |
| `.github/workflows/shared-update.yml` | One caller's update, in three jobs: `fetch` sees whether its checks change at all and lays out its stored results, `judge` gets the line from `preview`, and `open` runs Renovate. Only `fetch` and `open` may use the App's key, each for a token that reaches that one repository. | Let `judge` see a key or token, run anything from the caller's files in `open`, or merge |
| `renovate/shared-updates.js` | Renovate's settings: which pins it reads, the branch and title of an update, and that it never merges. | Apply to anything but these shared workflows |
| `.github/workflows/ci.yml` | This repository's own CI runs on push only: actionlint, and the Python workflow run on this package. | Test anything but this repository |
| `scripts/workflow-glue.sh` | The shell steps the workflows share: resolving the base commit, producing diffs, filtering to the caller's declared source paths, and running Python tests with coverage over those paths through `test-python`. Its `mutate-python` and `mutate-javascript` mutation commands are run locally. `plan-python`, `shard-python` and `checks-python` prepare the inputs of the Python workflow's `plan`, `mutate` and `checks` jobs. `plan-python-baseline` and `checks-python-baseline` do the same for the baseline workflow's `plan` and `checks` jobs. It is the only place this logic lives. | Judge results; it only prepares inputs |
| `scripts/stored-runs.sh` | Laying out a caller's two newest green runs that still have mutation results, in the folders `preview` reads. It takes only runs of the repository's own branches. | Judge results, or run anything it downloaded |
| `scripts/update-needed.sh` | Whether a caller's checks would change with the newest commit: it compares the workflow files the caller names, and the files they all use, between its pin and `HEAD`. Its list of shared files is the only one. | Guess: a pin it can't read is an error, and the update opens |
| `scripts/rehearse` | Starts the `rehearse` command from the lock file with an isolated uv run and passes its own checkout as the shared repository. | Plan or run a rehearsal itself |
| `ci_workflows/checks.py` | The CLI entry point and the code-coverage gates: `changed-lines`, `floor`, `select-functions`, `survivors`, `filter-sources` and `source-paths`; it also parses `rehearse`, `mutation-plan`, `baseline-plan`, `mutation-merge`, `mutation-config`, `mutation-checks`, `stryker-plan`, `stryker-merge` and `preview`, hands them to their owning modules, and runs the survivors gate on the results `mutation-checks` merges. | Grow another kind of check; a new kind gets its own module, as `rules.py`, `tailnet.py`, `mutation.py` and `stryker.py` did |
| `ci_workflows/mutation.py` | Loading mutmut 3.8.0 for every command that needs it, listing a file's mutant names, planning a run's shards (`mutation-plan`) and a baseline's shards from mutmut function names (`baseline-plan`), merging shards' results (`mutation-merge`), writing `only_mutate` (`mutation-config`), and judging the merging job's needed jobs before its survivors are checked (`mutation-checks`). | Judge survivors; the survivors gate in `checks.py` does |
| `ci_workflows/stryker.py` | Planning a JavaScript mutation run's shards, one changed file each (`stryker-plan`), and merging the shards' Stryker reports by file, naming each planned file that has no mutants (`stryker-merge`, and the merge `mutation-checks --format stryker` runs). | Run Stryker or judge survivors; the shards run Stryker, and the survivors gate in `checks.py` judges |
| `ci_workflows/preview.py` | The line that an update of these checks carries about a caller's stored mutation results (`preview`): which functions the new checks would turn red. It starts `mutation-checks` on each stored run and reads its answer. | Judge results itself, or run anything from the stored files |
| `ci_workflows/rehearsal.py` | The CI rehearsal's plan: reading a caller's workflows, finding each job that calls `python.yml` or `shell.yml`, reading that workflow at the job's pin, and turning each of its steps into a checkout, a Python setup, a package step, a skipped step or a step to run with its shell and environment; every other job is listed with the reason it isn't rehearsed | Run anything but `git rev-parse --abbrev-ref HEAD` and `git show`, write a file, or plan a step, key, action or expression it doesn't know; it refuses with a `ConfigurationError` that names it |
| `ci_workflows/rehearse.py` | Running a rehearsal plan: a snapshot of the caller's worktree as a commit per job, the pinned shared checks, a Python environment, each run step under a clean environment with only its own and a runner's variables, packages checked and never installed, every step run, a summary, and the scratch folder removed unless kept | Write into the caller, install a runner package, or carry `GITHUB_ENV` |
| `ci_workflows/rules.py` | The alert-rule check: every alert has a firing case and a quiet case in the caller's promtool tests. | Run promtool's logic itself; promtool runs the tests |
| `ci_workflows/tailnet.py` | The tailnet policy check: mutates each grant and legacy ACL entry and asks Tailscale's validate endpoint to run the policy's tests on each copy. | Evaluate policy rules itself, or reach any Tailscale endpoint but validate |
| `ci_workflows/survivors.py` | The one loader for `.mutation-survivors.yml`. | Judge whether an explanation is stale; each gate judges its own keys |
| `ci_workflows/errors.py` | `ConfigurationError`, the error every command reports as exit 2. | Hold anything but the shared error types |
| `pyproject.toml`, `requirements/` | Pinned direct dependencies, and lock files for transitive ones. | Allow a version range |
| `tests/` | One test module per area, with real sample inputs under `tests/fixtures/`. | Use an input invented for the test where a real one exists |

## Rules every piece follows

- **Exit codes mean one thing everywhere.** 0 is pass. 1 is a check that ran and failed. 2 is a
  configuration or infrastructure error. An infrastructure error, such as a timeout, a refused
  connection or an unexpected response, is never counted as a pass or as a killed mutant.
- **Call the authoritative tool; don't copy it.** diff-cover decides which changed lines are
  covered. promtool runs alert tests. Tailscale's validate endpoint decides whether a policy's
  tests pass. This package prepares inputs for those tools and reads their results. It never
  reimplements what they decide.
- **Paths are normalised once, at the source.** Every coverage report is rewritten to
  repository-relative paths before any gate reads it.
- **Scope is the caller's declared source paths.** A changed file outside them is skipped and
  named as skipped. It is never a configuration error.
- **One owner per shared file.** `.mutation-survivors.yml` is read only through
  `survivors.py`. Each gate judges only its own kind of key: mutmut names, Stryker keys or
  `tailscale:` keys. A key of another kind is not stale to it.
- **A timeout is not a kill.** A survivors gate treats a timed-out mutant as not caught by a test, so
  it needs an explanation like a survivor, and the mutmut gate reads which exit codes mean a timeout
  from the pinned mutmut.
- **Mutation evidence must be complete and current.** A mutation result counts only if the run
  finished every mutant and reflects the current code and tests. In a public repository, CI mutates the changed Python functions on every push except to the default branch, in shards whose results the Python workflow's `checks` job merges before judging them; JavaScript mutation runs only locally. A public repository can also start a baseline of named functions at a named commit by hand, through `python-mutation.yml`.
  Locally, mutmut's own cache invalidation reruns every mutant a source or test change affects.
  Freshness is never judged by comparing file timestamps. A survivor may be explained only when
  no test could kill it. The repository's local mutation command in `AGENTS.md` calls the
  changed-function selector and survivors gate, using the pull request's merge base. A
  first pull request that changes every function therefore selects the whole package locally.
- **Temporary files never live inside the repository,** because mutmut copies the repository, and
  parallel mutmut workers never share a temporary directory.
- **Everything is pinned.** Actions by full commit SHA, tools and Python packages by exact version.
  Callers pin this repository by commit SHA.
- **Tests use real inputs.** Fixtures are real tool output, such as `git diff --unified=0`, real
  coverage reports and real policy files, never shapes invented for the test.

## Adding a kind of code

A new language joins by adding a workflow file, the CLI's report handling for its coverage format,
and its mutation results to the survivors gate under its own key kind. Then add its row to the
pieces table above.
