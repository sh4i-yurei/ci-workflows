"""Exercise the shell commands used by the reusable workflows."""

import os
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
GLUE = ROOT / "scripts/workflow-glue.sh"
STRYKER_SHARDS = ROOT / "tests/fixtures/javascript/stryker-shards"


def test_rehearse_script_passes_locked_command(tmp_path):
    caller = tmp_path / "caller"
    caller.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "uv-args.txt"
    uv = bin_dir / "uv"
    uv.write_text('#!/bin/sh\nprintf \'%s\\n\' "$@" > "$RECORD"\nexit 7\n')
    uv.chmod(0o755)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/rehearse"), "--keep"],
        cwd=caller,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "RECORD": str(record)},
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 7
    assert record.read_text().splitlines() == [
        "run",
        "--isolated",
        "--no-project",
        "--python",
        "3.12",
        "--with-requirements",
        str(ROOT / "requirements/ci-lock.txt"),
        "--",
        "env",
        f"PYTHONPATH={ROOT}",
        "python",
        "-m",
        "ci_workflows",
        "rehearse",
        "--shared-repo",
        str(ROOT),
        "--keep",
    ]


def run(repo, *args, base_sha="", input_text="", extra_env=None):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(repo),
        "BASE_SHA": base_sha,
        "PYTHONPATH": str(ROOT),
        "PYTHON": sys.executable,
        **(extra_env or {}),
    }
    return subprocess.run(
        ["bash", str(GLUE), *args],
        cwd=repo,
        env=env,
        input=input_text,
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        (
            '["hooks", "skills/buildlog/scripts"]',
            (0, "hooks,skills/buildlog/scripts\n", ""),
        ),
        (
            '["hooks", "odd,name"]',
            (2, "", "kcov source path contains a comma: odd,name\n"),
        ),
        ("[]", (2, "", "configuration error: source paths must be a non-empty list\n")),
        (
            '"hooks"',
            (2, "", "configuration error: source paths must be a non-empty list\n"),
        ),
        (
            '["hooks", 1]',
            (2, "", "configuration error: source paths must be a non-empty list\n"),
        ),
        (
            '[""]',
            (2, "", "configuration error: source paths must be a non-empty list\n"),
        ),
    ],
)
def test_kcov_paths_uses_validated_json_list(tmp_path, sources, expected):
    result = run(tmp_path, "kcov-paths", extra_env={"SOURCE_PATHS": sources})
    assert (result.returncode, result.stdout, result.stderr) == expected


def test_python_coverage_arguments_follow_two_declared_sources(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.mutmut]\nsource_paths = ["hooks", "scripts"]\n'
    )
    invocation = tmp_path / "invocation.txt"
    wrapper = tmp_path / "python-wrapper"
    wrapper.write_text(
        f"#!{sys.executable}\n"
        "import os, subprocess, sys\n"
        "from pathlib import Path\n"
        "if sys.argv[1:4] == ['-m', 'ci_workflows', 'source-paths']:\n"
        "    raise SystemExit(subprocess.call([sys.executable, *sys.argv[1:]]))\n"
        "Path(os.environ['INVOCATION']).write_text('\\n'.join(sys.argv[1:]) + '\\n')\n"
    )
    wrapper.chmod(0o755)
    result = run(
        tmp_path,
        "test-python",
        extra_env={"PYTHON": str(wrapper), "INVOCATION": str(invocation)},
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert invocation.is_file()
    assert invocation.read_text() == (
        "-m\npytest\n--cov=hooks\n--cov=scripts\n--cov-branch\n--cov-report=xml\n"
    )


def test_python_coverage_stops_before_pytest_on_invalid_sources(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.mutmut]\n")
    result = run(tmp_path, "test-python")
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "",
        "configuration error: source paths must be a non-empty list\n",
    )
    assert not (tmp_path / "coverage.xml").exists()


def test_python_coverage_reports_unimported_files_in_both_folders(tmp_path):
    fixtures = ROOT / "tests/fixtures/python"
    # Codex-config files copied from commit 09a0775 without changes.
    for relative in ("hooks/session_start.py", "scripts/merge_config.py"):
        target = tmp_path / relative
        target.parent.mkdir(parents=True)
        target.write_bytes((fixtures / relative).read_bytes())
    (tmp_path / "pyproject.toml").write_text(
        '[tool.mutmut]\nsource_paths = ["hooks", "scripts"]\n'
    )
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_only.py").write_text(
        "def test_nothing_imported():\n    assert True\n"
    )
    result = run(tmp_path, "test-python")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / "coverage.xml").is_file()
    report = ET.parse(tmp_path / "coverage.xml")
    sources = [Path(node.text) for node in report.findall("./sources/source")]
    classes = {}
    for node in report.findall(".//class"):
        matches = [
            source / node.attrib["filename"]
            for source in sources
            if (source / node.attrib["filename"]).is_file()
        ]
        assert len(matches) == 1
        classes[str(matches[0].relative_to(tmp_path))] = node.attrib["line-rate"]
    assert classes == {
        "hooks/session_start.py": "0",
        "scripts/merge_config.py": "0",
    }


@pytest.fixture
def commits(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n")
    (tmp_path / "src/app.js").write_text("export const x = 1;\n")
    (tmp_path / "ci.yml").write_text("jobs: {}\n")
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["src"]\n')
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "src/app.py").write_text("x = 2\n")
    (tmp_path / "src/app.js").write_text("export const x = 2;\n")
    git("add", ".")
    git("commit", "-qm", "head")
    return tmp_path, base


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def feature_branch(repo, base):
    git(repo, "branch", "-M", "feature")
    git(repo, "update-ref", "refs/remotes/origin/main", base)


@pytest.mark.parametrize("base_sha", ["", "0" * 40])
def test_feature_push_uses_merge_base_for_diff(commits, base_sha):
    repo, base = commits
    feature_branch(repo, base)
    result = run(
        repo,
        "diff",
        "names",
        base_sha=base_sha,
        extra_env={"DEFAULT_BRANCH": "main", "PUSHED_REF": "feature"},
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "src/app.js\nsrc/app.py\n",
        f"base {base} is the merge base of HEAD and origin/main\n",
    )


def test_second_feature_push_still_compares_whole_branch(commits):
    repo, base = commits
    feature_branch(repo, base)
    previous = git(repo, "rev-parse", "HEAD")
    (repo / "src/first.py").write_text("first = True\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "third")
    result = run(
        repo,
        "diff",
        "names",
        base_sha=previous,
        extra_env={"DEFAULT_BRANCH": "main", "PUSHED_REF": "feature"},
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "src/app.js\nsrc/app.py\nsrc/first.py\n",
        f"base {base} is the merge base of HEAD and origin/main\n",
    )


def test_feature_push_reads_default_branch_workflow(commits):
    repo, base = commits
    git(repo, "reset", "--hard", base)
    feature_branch(repo, base)
    (repo / "ci.yml").write_text("jobs: {a: {}}\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "first feature")
    previous = git(repo, "rev-parse", "HEAD")
    (repo / "src/app.py").write_text("x = 3\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "second feature")
    result = run(
        repo,
        "base-workflow",
        "ci.yml",
        base_sha=previous,
        extra_env={"DEFAULT_BRANCH": "main", "PUSHED_REF": "feature"},
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "jobs: {}\n",
        f"base {base} is the merge base of HEAD and origin/main\n",
    )


@pytest.mark.parametrize(
    "base_sha, expected",
    [
        ("0" * 40, "ci.yml\npyproject.toml\nsrc/app.js\nsrc/app.py\n"),
        ("commit", "src/app.js\nsrc/app.py\n"),
    ],
)
def test_default_branch_push_keeps_before(commits, base_sha, expected):
    repo, base = commits
    result = run(
        repo,
        "diff",
        "names",
        base_sha=base if base_sha == "commit" else base_sha,
        extra_env={"DEFAULT_BRANCH": "main", "PUSHED_REF": "main"},
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, expected, "")


def test_pull_request_keeps_base_sha(commits):
    repo, base = commits
    result = run(
        repo,
        "diff",
        "names",
        base_sha=base,
        extra_env={"DEFAULT_BRANCH": "main", "PUSHED_REF": ""},
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "src/app.js\nsrc/app.py\n",
        "",
    )


def test_feature_push_requires_default_ref_for_diff_and_floor(commits, tmp_path):
    repo, base = commits
    git(repo, "branch", "-M", "feature")
    vars = {"DEFAULT_BRANCH": "main", "PUSHED_REF": "feature"}
    diff = run(repo, "diff", "names", base_sha=base, extra_env=vars)
    assert (diff.returncode, diff.stdout, diff.stderr) == (
        2,
        "",
        "default branch is not an available ref: origin/main\n",
    )
    wrapper = tmp_path / "python"
    wrapper.write_text("#!/usr/bin/env bash\nexit 0\n")
    wrapper.chmod(0o755)
    floor = run(
        repo,
        "floor",
        "python",
        "coverage.xml",
        base_sha=base,
        extra_env={
            **vars,
            "PYTHON": str(wrapper),
            "COVERAGE_FLOOR": "90",
            "CALLER_WORKFLOW": "ci.yml",
            "CALLER_JOB": "checks",
        },
    )
    assert (floor.returncode, floor.stdout, floor.stderr) == (
        2,
        "",
        "default branch is not an available ref: origin/main\n",
    )


def test_run_does_not_inherit_runner_branch_variables(commits, monkeypatch):
    repo, base = commits
    monkeypatch.setenv("PUSHED_REF", "feature")
    monkeypatch.setenv("DEFAULT_BRANCH", "main")
    result = run(repo, "diff", "names", base_sha=base)
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "src/app.js\nsrc/app.py\n",
        "",
    )


@pytest.mark.parametrize("base_kind", ["empty", "zero", "commit"])
def test_diff_and_source_selection_have_exact_output(commits, base_kind):
    repo, base = commits
    sha = {"empty": "", "zero": "0" * 40, "commit": base}[base_kind]
    expected = (
        ["src/app.js", "src/app.py"]
        if base_kind == "commit"
        else ["ci.yml", "pyproject.toml", "src/app.js", "src/app.py"]
    )
    result = run(repo, "diff", "names", base_sha=sha)
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "".join(f"{name}\n" for name in expected),
        "",
    )
    result = run(repo, "diff", "patch", base_sha=sha)
    assert result.returncode == 0
    assert "+++ b/src/app.py\n" in result.stdout
    result = run(
        repo,
        "sources",
        "python",
        base_sha=sha,
        input_text="src/app.py\nsrc/app.js\ntests/test_app.py\n",
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "src/app.py\n", "")


def test_base_workflow_is_read_only_when_present(commits):
    repo, base = commits
    present = run(repo, "base-workflow", "ci.yml", base_sha=base)
    absent = run(repo, "base-workflow", "missing.yml", base_sha=base)
    assert (present.returncode, present.stdout, present.stderr) == (0, "jobs: {}\n", "")
    assert (absent.returncode, absent.stdout, absent.stderr) == (1, "", "")


def test_missing_base_includes_every_commit(commits):
    repo, _ = commits
    (repo / "src/first.py").write_text("first = True\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "third"], cwd=repo, check=True)
    names = run(repo, "diff", "names")
    assert (names.returncode, names.stdout, names.stderr) == (
        0,
        "ci.yml\npyproject.toml\nsrc/app.js\nsrc/app.py\nsrc/first.py\n",
        "",
    )


def test_unreachable_base_fails_floor_and_diff(commits, tmp_path):
    repo, _ = commits
    bad_sha = "a" * 40
    diff = run(repo, "diff", "names", base_sha=bad_sha)
    assert diff.returncode != 0
    assert "base SHA" in diff.stderr
    wrapper = tmp_path / "python"
    wrapper.write_text("#!/usr/bin/env bash\nexit 0\n")
    wrapper.chmod(0o755)
    floor = run(
        repo,
        "floor",
        "python",
        "coverage.xml",
        base_sha=bad_sha,
        extra_env={
            "PYTHON": str(wrapper),
            "COVERAGE_FLOOR": "90",
            "CALLER_WORKFLOW": "ci.yml",
            "CALLER_JOB": "checks",
        },
    )
    assert floor.returncode != 0
    assert "base SHA" in floor.stderr


@pytest.mark.parametrize("kind", ["shell", "powershell"])
def test_changed_glue_passes_source_list_for_both_workflows(commits, tmp_path, kind):
    repo, base = commits
    wrapper = tmp_path / "python"
    wrapper.write_text(
        '#!/usr/bin/env bash\nprintf \'%s\\n\' "$@" > "$CALL_LOG"\ncat >/dev/null\n'
    )
    wrapper.chmod(0o755)
    call_log = tmp_path / "calls"
    result = run(
        repo,
        "changed",
        kind,
        "coverage.xml",
        base_sha=base,
        extra_env={
            "PYTHON": str(wrapper),
            "CALL_LOG": str(call_log),
            "SOURCE_PATHS": '["hooks", "skills/buildlog/scripts"]',
        },
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert call_log.read_text().splitlines() == [
        "-m",
        "ci_workflows",
        "changed-lines",
        "--kind",
        kind,
        "--report",
        "coverage.xml",
        "--diff-file",
        "/dev/stdin",
        "--source-roots-json",
        '["hooks", "skills/buildlog/scripts"]',
    ]


def test_floor_and_changed_gates_pass_base_and_exact_diff(commits, tmp_path):
    repo, base = commits
    wrapper = tmp_path / "python"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$@" >> "$CALL_LOG"\n'
        "if [[ $3 == floor ]]; then\n"
        "  while (( $# )); do\n"
        '    if [[ $1 == --base-workflow || $1 == --head-workflow ]]; then cat "$2" >> "$CALL_LOG"; fi\n'
        "    shift\n"
        "  done\n"
        'elif [[ $3 == changed-lines ]]; then cat >> "$DIFF_LOG"; fi\n'
    )
    wrapper.chmod(0o755)
    call_log = tmp_path / "calls"
    diff_log = tmp_path / "diff"
    env = {
        "PYTHON": str(wrapper),
        "CALL_LOG": str(call_log),
        "DIFF_LOG": str(diff_log),
        "COVERAGE_FLOOR": "90",
        "CALLER_WORKFLOW": "ci.yml",
        "CALLER_JOB": "checks",
    }
    floor = run(repo, "floor", "python", "coverage.xml", base_sha=base, extra_env=env)
    assert (floor.returncode, floor.stdout, floor.stderr) == (0, "", "")
    assert call_log.read_text() == (
        "-m\nci_workflows\nfloor\n--kind\npython\n--report\ncoverage.xml\n"
        "--head-floor\n90\n--head-workflow\nci.yml\n--caller-job\nchecks\n"
        "--base-workflow\n/dev/stdin\njobs: {}\njobs: {}\n"
    )
    call_log.write_text("")
    no_base = run(repo, "floor", "python", "coverage.xml", extra_env=env)
    assert (no_base.returncode, no_base.stdout, no_base.stderr) == (0, "", "")
    assert call_log.read_text() == (
        "-m\nci_workflows\nfloor\n--kind\npython\n--report\ncoverage.xml\n"
        "--head-floor\n90\n--head-workflow\nci.yml\n--caller-job\nchecks\n"
        "jobs: {}\n"
    )
    changed = run(
        repo, "changed", "python", "coverage.xml", base_sha=base, extra_env=env
    )
    assert (changed.returncode, changed.stdout, changed.stderr) == (0, "", "")
    assert (
        "changed-lines\n--kind\npython\n--report\ncoverage.xml\n"
        in call_log.read_text()
    )
    assert "--- a/src/app.py\n+++ b/src/app.py\n" in diff_log.read_text()


def test_javascript_sources_include_typescript(commits):
    repo, base = commits
    result = run(
        repo,
        "sources",
        "javascript",
        base_sha=base,
        input_text="src/app.js\nsrc/app.ts\nsrc/b.mts\nsrc/c.cts\nsrc/app.test.ts\nsrc/types.d.ts\n",
        extra_env={"MUTATION_SOURCES": '["src"]'},
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "src/app.js\nsrc/app.ts\nsrc/b.mts\nsrc/c.cts\n",
        "",
    )


@pytest.fixture
def mutation_stubs(commits, tmp_path):
    repo, base = commits
    (repo / "src/other file.js").write_text("export const y = 2;\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "space",
        ],
        cwd=repo,
        check=True,
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls"
    for name, body in {
        "python": """case $3 in
filter-sources) cat ;;
select-functions)
  cat >/dev/null
  source_file=$5
  if [[ -n ${STUB_SELECTION:-} ]]; then
    jq -c --arg source "$source_file" '.[$source] // []' <<< "$STUB_SELECTION"
  else
    printf '["pkg.f.x_one","pkg.f.x_two"]\\n'
  fi ;;
mutation-plan)
  printf 'python ' >> "$CALL_LOG"
  printf '%s|' "$@" >> "$CALL_LOG"
  printf '\\n' >> "$CALL_LOG"
  if [[ -n ${STUB_PLAN_EXIT:-} ]]; then
    echo 'configuration error: stub plan failure' >&2
    exit "$STUB_PLAN_EXIT"
  fi
  cat "$PLAN_JSON" ;;
mutation-config|mutation-checks)
  printf 'python ' >> "$CALL_LOG"
  printf '%s|' "$@" >> "$CALL_LOG"
  printf '\\n' >> "$CALL_LOG"
  exit "${STUB_EXIT:-0}" ;;
survivors) printf 'python %s\\n' "$*" >> "$CALL_LOG" ;;
esac""",
        "mutmut": """printf 'mutmut %s\\n' "$*" >> "$CALL_LOG"
if [[ -n ${STUB_MUTMUT_SHARD:-} ]]; then
  if [[ -z ${STUB_MUTMUT_QUIET:-} ]]; then
    printf 'Running mutation testing\\n    5.00 mutations/second\\n'
  fi
  mkdir -p mutants/sample mutants/.cache
  printf 'other meta\\n' > mutants/sample/other.py.meta
  printf 'init meta\\n' > mutants/sample/__init__.py.meta
  printf 'stray meta\\n' > mutants/.cache/stray.meta
  exit "${STUB_MUTMUT_EXIT:-0}"
fi""",
        "npx": 'printf \'npx argc=%s %s\\n\' "$#" "$*" >> "$CALL_LOG"',
    }.items():
        executable = bin_dir / name
        executable.write_text("#!/usr/bin/env bash\n" + body + "\n")
        executable.chmod(0o755)
    env = {
        "PYTHON": str(bin_dir / "python"),
        "CALL_LOG": str(log),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "MUTATION_SOURCES": '["src"]',
    }
    return repo, base, env, log


PYTHON_MUTATION_CALLS = (
    "mutmut run pkg.f.x_one__mutmut_* pkg.f.x_two__mutmut_*\n"
    "python -m ci_workflows survivors --format mutmut --results mutants "
    "--survivors-file .mutation-survivors.yml --selected-function pkg.f.x_one "
    "--selected-function pkg.f.x_two\n"
)
JAVASCRIPT_MUTATION_CALLS = (
    "npx argc=7 --no-install stryker run --mutate src/app.js,src/other file.js "
    "--reporters json,clear-text\n"
    "python -m ci_workflows survivors --format stryker --results "
    "reports/mutation/mutation.json --survivors-file .mutation-survivors.yml "
    "--selected-file src/app.js --selected-file src/other file.js\n"
)


def test_mutation_selects_typescript_source(mutation_stubs):
    repo, base, env, log = mutation_stubs
    (repo / "src/app.ts").write_text("export const z: number = 3;\n")
    subprocess.run(["git", "add", "src/app.ts"], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "typescript",
        ],
        cwd=repo,
        check=True,
    )
    result = run(repo, "mutate-javascript", base_sha=base, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert log.read_text() == (
        "npx argc=7 --no-install stryker run --mutate src/app.js,src/app.ts,src/other file.js --reporters json,clear-text\n"
        "python -m ci_workflows survivors --format stryker --results reports/mutation/mutation.json --survivors-file .mutation-survivors.yml --selected-file src/app.js --selected-file src/app.ts --selected-file src/other file.js\n"
    )


def test_mutation_commands_pass_exact_selectors_and_scope(mutation_stubs):
    repo, base, env, log = mutation_stubs
    py = run(repo, "mutate-python", base_sha=base, extra_env=env)
    assert (py.returncode, py.stdout, py.stderr) == (0, "", "")
    assert log.read_text() == PYTHON_MUTATION_CALLS
    log.write_text("")
    js = run(repo, "mutate-javascript", base_sha=base, extra_env=env)
    assert (js.returncode, js.stdout, js.stderr) == (0, "", "")
    assert log.read_text() == JAVASCRIPT_MUTATION_CALLS


@pytest.mark.parametrize("command", ["mutate-python", "mutate-javascript"])
def test_mutation_default_branch_push_runs_locally(mutation_stubs, command):
    repo, base, env, log = mutation_stubs
    result = run(
        repo,
        command,
        base_sha=base,
        extra_env={**env, "DEFAULT_BRANCH": "main", "PUSHED_REF": "main"},
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert log.read_text() == (
        PYTHON_MUTATION_CALLS
        if command == "mutate-python"
        else JAVASCRIPT_MUTATION_CALLS
    )


@pytest.mark.parametrize("command", ["mutate-python", "mutate-javascript"])
def test_mutation_feature_push_runs_as_before(mutation_stubs, command):
    repo, base, env, log = mutation_stubs
    feature_branch(repo, base)
    result = run(
        repo,
        command,
        extra_env={**env, "DEFAULT_BRANCH": "main", "PUSHED_REF": "feature"},
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "",
        f"base {base} is the merge base of HEAD and origin/main\n"
        * (2 if command == "mutate-python" else 1),
    )
    assert log.read_text() == (
        PYTHON_MUTATION_CALLS
        if command == "mutate-python"
        else JAVASCRIPT_MUTATION_CALLS
    )


@pytest.mark.parametrize("command", ["mutate-python", "mutate-javascript"])
def test_mutation_pull_request_runs_as_before(mutation_stubs, command):
    repo, base, env, log = mutation_stubs
    result = run(
        repo,
        command,
        base_sha=base,
        extra_env={**env, "DEFAULT_BRANCH": "main", "PUSHED_REF": ""},
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert log.read_text() == (
        PYTHON_MUTATION_CALLS
        if command == "mutate-python"
        else JAVASCRIPT_MUTATION_CALLS
    )


def test_mutation_does_not_skip_without_default_branch(mutation_stubs):
    repo, base, env, log = mutation_stubs
    result = run(
        repo,
        "mutate-python",
        base_sha=base,
        extra_env={**env, "DEFAULT_BRANCH": "", "PUSHED_REF": "main"},
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert log.read_text() == PYTHON_MUTATION_CALLS


PLAN = {
    "functions": ["sample.other.x_twice", "sample.x_add"],
    "sources": ["sample/other.py", "sample/__init__.py"],
    "mutants": 6,
    "shards": [
        ["sample.other.x_twice__mutmut_1", "sample.other.x_twice__mutmut_2"],
        ["sample.other.x_twice__mutmut_3", "sample.other.x_twice__mutmut_4"],
        ["sample.other.x_twice__mutmut_5", "sample.x_add__mutmut_1"],
    ],
}
PLAN_CALL = "python -m|ci_workflows|mutation-plan|--source|src/app.py|--selected-function|pkg.f.x_one|--selected-function|pkg.f.x_two|\n"


def plan_setup(mutation_stubs):
    repo, base, env, log = mutation_stubs
    plan = repo / "stub-plan.json"
    plan.write_text(json.dumps(PLAN))
    output = repo / "github-output"
    output.write_text("")
    return (
        repo,
        base,
        {**env, "PLAN_JSON": str(plan), "GITHUB_OUTPUT": str(output)},
        log,
        output,
    )


def test_plan_python_default_branch_skips(mutation_stubs):
    repo, base, env, log, output = plan_setup(mutation_stubs)
    result = run(
        repo,
        "plan-python",
        base_sha=base,
        extra_env={**env, "DEFAULT_BRANCH": "main", "PUSHED_REF": "main"},
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "mutation skipped: push to the default branch main\n",
        "",
    )
    assert output.read_text() == "shards=[]\nskipped=push to the default branch main\n"
    assert not log.exists() and not (repo / "mutation-plan.json").exists()


def test_plan_python_no_functions_skips(mutation_stubs):
    repo, base, env, log, output = plan_setup(mutation_stubs)
    env["STUB_SELECTION"] = json.dumps({"src/app.py": []})
    result = run(repo, "plan-python", base_sha=base, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "mutation skipped: no Python function changed\n",
        "",
    )
    assert output.read_text() == "shards=[]\nskipped=no Python function changed\n"
    assert not log.exists() and not (repo / "mutation-plan.json").exists()


def test_plan_python_uses_selected_source_and_shard_numbers(mutation_stubs):
    repo, base, env, log, output = plan_setup(mutation_stubs)
    result = run(repo, "plan-python", base_sha=base, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "mutation plan: 6 mutants in 3 shards\n",
        "",
    )
    assert log.read_text() == PLAN_CALL
    assert (repo / "mutation-plan.json").read_text() == (
        repo / "stub-plan.json"
    ).read_text()
    assert output.read_text() == "shards=[0,1,2]\nskipped=\n"


def test_plan_python_passes_only_sources_with_functions(mutation_stubs):
    repo, base, env, log, _ = plan_setup(mutation_stubs)
    for name in ("a", "b", "c"):
        (repo / f"src/{name}.py").write_text("x = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "three files")
    env["STUB_SELECTION"] = json.dumps({"src/b.py": ["src.b.x_one"]})
    result = run(repo, "plan-python", base_sha=base, extra_env=env)
    assert result.returncode == 0
    assert (
        log.read_text()
        == "python -m|ci_workflows|mutation-plan|--source|src/b.py|--selected-function|src.b.x_one|\n"
    )


def test_plan_python_keeps_empty_plan(mutation_stubs):
    repo, base, env, _, output = plan_setup(mutation_stubs)
    empty = {"functions": [], "sources": ["src/app.py"], "mutants": 0, "shards": []}
    (repo / "stub-plan.json").write_text(json.dumps(empty))
    result = run(repo, "plan-python", base_sha=base, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "mutation plan: 0 mutants in 0 shards\n",
        "",
    )
    assert (repo / "mutation-plan.json").read_text() == json.dumps(empty)
    assert output.read_text() == "shards=[]\nskipped=\n"


@pytest.mark.parametrize(
    "branch,ref", [("feature", "feature"), (None, ""), (None, "main-fix")]
)
def test_plan_python_branch_inputs(mutation_stubs, branch, ref):
    repo, base, env, log, output = plan_setup(mutation_stubs)
    if branch or ref == "main-fix":
        feature_branch(repo, base)
    if ref == "main-fix":
        git(repo, "branch", "-M", "main-fix")
    result = run(
        repo,
        "plan-python",
        base_sha=base,
        extra_env={**env, "DEFAULT_BRANCH": "main", "PUSHED_REF": ref},
    )
    expected_stderr = (
        f"base {base} is the merge base of HEAD and origin/main\n" * 2
        if branch or ref == "main-fix"
        else ""
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "mutation plan: 6 mutants in 3 shards\n",
        expected_stderr,
    )
    assert log.read_text() == PLAN_CALL
    assert (repo / "mutation-plan.json").read_text() == (
        repo / "stub-plan.json"
    ).read_text()
    assert output.read_text() == "shards=[0,1,2]\nskipped=\n"


def test_plan_python_failure_does_not_publish_outputs(mutation_stubs):
    repo, base, env, log, output = plan_setup(mutation_stubs)
    result = run(
        repo, "plan-python", base_sha=base, extra_env={**env, "STUB_PLAN_EXIT": "2"}
    )
    assert (
        result.returncode == 2
        and "configuration error: stub plan failure" in result.stderr
    )
    assert log.read_text() == PLAN_CALL
    assert output.read_text() == ""


def test_plan_python_requires_github_output(mutation_stubs):
    repo, base, env, log, _ = plan_setup(mutation_stubs)
    del env["GITHUB_OUTPUT"]
    result = run(repo, "plan-python", base_sha=base, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "",
        "GITHUB_OUTPUT is not set\n",
    )
    assert not log.exists()


def shard_setup(mutation_stubs):
    repo, base, env, log, _ = plan_setup(mutation_stubs)
    (repo / "mutation-plan.json").write_text(json.dumps(PLAN))
    summary = repo / "summary"
    summary.write_text("")
    return (
        repo,
        base,
        {
            **env,
            "JOB_STARTED": str(int(time.time()) - 30),
            "GITHUB_STEP_SUMMARY": str(summary),
            "STUB_MUTMUT_SHARD": "1",
        },
        log,
        summary,
    )


@pytest.mark.parametrize(
    "number,names",
    [(0, PLAN["shards"][0]), (1, PLAN["shards"][1]), (2, PLAN["shards"][2])],
)
def test_shard_python_runs_exact_names_and_copies_visible_meta(
    mutation_stubs, number, names
):
    repo, base, env, log, summary = shard_setup(mutation_stubs)
    t0 = int(time.time())
    env["JOB_STARTED"] = str(t0 - 30)
    result = run(repo, "shard-python", str(number), base_sha=base, extra_env=env)
    t1 = int(time.time())
    assert result.returncode == 0
    assert (
        "Running mutation testing" in result.stdout
        and "5.00 mutations/second" in result.stdout
    )
    assert log.read_text() == (
        "python -m|ci_workflows|mutation-config|--config|pyproject.toml|--source|sample/other.py|--source|sample/__init__.py|\n"
        + "mutmut run "
        + " ".join(names)
        + "\n"
    )
    for name, content in (
        ("other.py.meta", "other meta\n"),
        ("__init__.py.meta", "init meta\n"),
    ):
        assert (
            repo / "mutation-results" / str(number) / "sample" / name
        ).read_text() == content
    assert not (repo / "mutation-results" / str(number) / ".cache").exists()
    match = re.fullmatch(
        rf"shard {number + 1} of 3: 2 mutants, setup (\d+) s, 5\.00 mutations/second\n",
        summary.read_text(),
    )
    assert match and 30 <= int(match[1]) <= t1 - t0 + 30


def test_shard_python_quiet_fallback(mutation_stubs):
    repo, base, env, _, summary = shard_setup(mutation_stubs)
    result = run(
        repo,
        "shard-python",
        "1",
        base_sha=base,
        extra_env={**env, "STUB_MUTMUT_QUIET": "1"},
    )
    assert result.returncode == 0
    assert (
        summary.read_text()
        == "shard 2 of 3: 2 mutants, setup unknown, mutations/second unknown\n"
    )


@pytest.mark.parametrize(
    "failure,expected,code",
    [("STUB_MUTMUT_EXIT", "mutmut run", 1), ("STUB_EXIT", "mutation-config", 2)],
)
def test_shard_python_stops_on_failure(mutation_stubs, failure, expected, code):
    repo, base, env, log, summary = shard_setup(mutation_stubs)
    result = run(
        repo, "shard-python", "1", base_sha=base, extra_env={**env, failure: str(code)}
    )
    assert result.returncode == code and expected in log.read_text()
    if failure == "STUB_EXIT":
        assert log.read_text() == (
            "python -m|ci_workflows|mutation-config|--config|pyproject.toml|"
            "--source|sample/other.py|--source|sample/__init__.py|\n"
        )
    assert not (repo / "mutation-results").exists() and summary.read_text() == ""


@pytest.mark.parametrize(
    "argument,missing,message",
    [
        (None, None, "shard-python needs a shard number\n"),
        ("x", None, "shard number must be a whole number: x\n"),
        ("3", None, "no shard 3 in mutation-plan.json\n"),
        ("1", "JOB_STARTED", "JOB_STARTED is not set\n"),
        ("1", "GITHUB_STEP_SUMMARY", "GITHUB_STEP_SUMMARY is not set\n"),
        ("1", "plan", "mutation-plan.json not found\n"),
    ],
)
def test_shard_python_refuses_bad_inputs(mutation_stubs, argument, missing, message):
    repo, base, env, log, _ = shard_setup(mutation_stubs)
    if missing == "plan":
        (repo / "mutation-plan.json").unlink()
    elif missing:
        del env[missing]
    args = () if argument is None else (argument,)
    result = run(repo, "shard-python", *args, base_sha=base, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (2, "", message)
    assert not log.exists()


@pytest.mark.parametrize(
    "private,reason,expected",
    [
        ("true", "no Python function changed", "--private|"),
        (
            "false",
            "push to the default branch main",
            "--skipped|push to the default branch main|",
        ),
        (
            "false",
            "",
            "--plan-file|mutation-plan.json|--shards|mutation-shards|--survivors-file|.mutation-survivors.yml|--source-config|pyproject.toml|",
        ),
    ],
)
def test_checks_python_passes_exact_mode(mutation_stubs, private, reason, expected):
    repo, base, env, log = mutation_stubs
    results = {
        "TESTS_RESULT": "success",
        "PLAN_RESULT": "skipped" if private == "true" else "success",
        "MUTATE_RESULT": "skipped" if reason else "success",
        "REPOSITORY_PRIVATE": private,
        "PLAN_SKIPPED": reason,
    }
    result = run(repo, "checks-python", base_sha=base, extra_env={**env, **results})
    assert result.returncode == 0
    assert (
        log.read_text()
        == "python -m|ci_workflows|mutation-checks|--tests|success|--plan|"
        + results["PLAN_RESULT"]
        + "|--mutate|"
        + results["MUTATE_RESULT"]
        + "|"
        + expected
        + "\n"
    )


@pytest.mark.parametrize("code", [1, 2])
def test_checks_python_propagates_exit(mutation_stubs, code):
    repo, base, env, _ = mutation_stubs
    result = run(
        repo,
        "checks-python",
        base_sha=base,
        extra_env={
            **env,
            "TESTS_RESULT": "success",
            "PLAN_RESULT": "success",
            "MUTATE_RESULT": "success",
            "STUB_EXIT": str(code),
        },
    )
    assert result.returncode == code


def test_checks_python_real_private_cli(commits):
    repo, base = commits
    result = run(
        repo,
        "checks-python",
        base_sha=base,
        extra_env={
            "TESTS_RESULT": "success",
            "PLAN_RESULT": "skipped",
            "MUTATE_RESULT": "skipped",
            "REPOSITORY_PRIVATE": "true",
        },
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "mutation skipped in a private repository\n",
        "",
    )


@pytest.mark.parametrize("missing", ["TESTS_RESULT", "PLAN_RESULT", "MUTATE_RESULT"])
def test_checks_python_requires_results(mutation_stubs, missing):
    repo, base, env, log = mutation_stubs
    results = {
        "TESTS_RESULT": "success",
        "PLAN_RESULT": "success",
        "MUTATE_RESULT": "success",
    }
    del results[missing]
    result = run(repo, "checks-python", base_sha=base, extra_env={**env, **results})
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "",
        f"{missing} is not set\n",
    )
    assert not log.exists()


def test_ci_runs_pinned_actionlint_and_shared_dependencies_are_exact():
    ci = yaml.load(
        (ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader
    )
    steps = ci["jobs"]["actionlint"]["steps"]
    assert any(
        "actionlint@v1.7.12 .github/workflows/*.yml" in step.get("run", "")
        for step in steps
    )
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert 'dependencies = ["PyYAML==' in pyproject
    assert "diff-cover==" in pyproject and "unidiff==" in pyproject


def test_readme_names_molecule_podman_and_local_mutmut_contract():
    readme = (ROOT / "README.md").read_text()
    assert "PODMAN_EXECUTABLE" in readme
    assert "mutmut" in readme and "local mutation needs" in readme


def test_tailnet_readme_names_caller_identity_permission():
    from pathlib import Path

    instructions = Path("README.md").read_text()
    assert "caller must grant `id-token: write`" in instructions


SKIP_DEFAULT = "push to the default branch main"
SKIP_NONE = "no JavaScript or TypeScript source changed"
THREE_FILES = ["src/app.js", "src/other file.ts", "src/z.mjs"]
THREE_PLAN = {"files": THREE_FILES, "shards": [[name] for name in THREE_FILES]}

# Copied from a real run of Stryker 10.0.0, saved in the slice's
# proof/stryker-real-run.out. Stryker colours its log even when piped.
STRYKER_LINES = (
    "\x1b[32m15:06:11 (1022412) INFO ProjectReader\x1b[39m Found 1 of 8 file(s) to be mutated.\n"
    "\x1b[32m15:06:12 (1022412) INFO Instrumenter\x1b[39m Instrumented 1 source file(s) with 9 mutant(s)\n"
    "\x1b[32m15:06:14 (1022412) INFO DryRunExecutor\x1b[39m Initial test run succeeded. "
    "Ran 1 tests in 1 second (net 1304 ms, overhead 2 ms).\n"
    "\x1b[32m15:06:17 (1022412) INFO JsonReporter\x1b[39m Your report can be found at: "
    "file:///work/reports/mutation/mutation.json\n"
)

MATH_KEY_ONE = "src/math.ts#EqualityOperator@6:7-6:18~1eba0e75e2ba60a9"
MATH_KEY_TWO = "src/math.ts#EqualityOperator@7:7-7:19~beb4f0c69b5c062a"
EXPLAINED = (
    f"- mutant: {MATH_KEY_ONE}\n  reason: the boundary is not observable\n"
    f"- mutant: {MATH_KEY_TWO}\n  reason: the boundary is not observable\n"
)
MERGE_LINE = "merged 3 shards: 14 mutants; no mutants in src/types.ts\n"


def write(repo, name, text="export const x = 1;\n"):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def js_repo(tmp_path):
    """A base commit, then a head commit that changes sources and non-sources."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    for name in ("src/app.js", "src/old.js", "lib/tool.js", "src/app.py"):
        write(repo, name)
    base = commit(repo, "base")
    output = tmp_path / "github-output"
    output.write_text("")
    env = {"MUTATION_SOURCES": '["src"]', "GITHUB_OUTPUT": str(output)}
    return repo, base, env, output


def noise(repo):
    """Changes that are never a JavaScript source under src."""
    write(repo, "lib/tool.js", "export const x = 2;\n")
    write(repo, "src/app.test.js")
    write(repo, "src/test/helper.ts")
    write(repo, "src/types.d.ts", "export type T = number;\n")
    write(repo, "src/app.py", "x = 2\n")
    write(repo, "README.md", "# readme\n")


def three_sources(repo):
    write(repo, "src/app.js", "export const x = 2;\n")
    write(repo, "src/other file.ts", "export const y: number = 2;\n")
    write(repo, "src/z.mjs")


def assert_planned(repo, result, output, files, stderr=""):
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        f"mutation plan: {len(files)} files in {len(files)} shards\n",
        stderr,
    )
    assert json.loads((repo / "mutation-plan.json").read_text()) == {
        "files": files,
        "shards": [[name] for name in files],
    }
    numbers = json.dumps(list(range(len(files))), separators=(",", ":"))
    assert output.read_text() == f"shards={numbers}\nskipped=\n"


def assert_skipped(repo, result, output, reason):
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        f"mutation skipped: {reason}\n",
        "",
    )
    assert output.read_text() == f"shards=[]\nskipped={reason}\n"
    assert not (repo / "mutation-plan.json").exists()


# plan-javascript


def test_plan_javascript_plans_each_changed_source_as_a_shard(js_repo):
    repo, base, env, output = js_repo
    three_sources(repo)
    noise(repo)
    commit(repo, "head")
    result = run(repo, "plan-javascript", base_sha=base, extra_env=env)
    assert_planned(repo, result, output, THREE_FILES)


def test_plan_javascript_default_branch_skips(js_repo):
    repo, base, env, output = js_repo
    three_sources(repo)
    commit(repo, "head")
    result = run(
        repo,
        "plan-javascript",
        base_sha=base,
        extra_env={**env, "DEFAULT_BRANCH": "main", "PUSHED_REF": "main"},
    )
    assert_skipped(repo, result, output, SKIP_DEFAULT)


def test_plan_javascript_no_changed_source_skips(js_repo):
    repo, base, env, output = js_repo
    noise(repo)
    commit(repo, "head")
    result = run(repo, "plan-javascript", base_sha=base, extra_env=env)
    assert_skipped(repo, result, output, SKIP_NONE)


@pytest.mark.parametrize(
    "roots,files",
    [
        ('["lib"]', ["lib/tool.js"]),
        (
            '["src", "lib"]',
            ["lib/tool.js", "src/app.js", "src/other file.ts", "src/z.mjs"],
        ),
    ],
)
def test_plan_javascript_follows_mutation_sources(js_repo, roots, files):
    repo, base, env, output = js_repo
    three_sources(repo)
    noise(repo)
    commit(repo, "head")
    result = run(
        repo,
        "plan-javascript",
        base_sha=base,
        extra_env={**env, "MUTATION_SOURCES": roots},
    )
    assert_planned(repo, result, output, files)


def test_plan_javascript_roots_without_changes_skip(js_repo):
    repo, base, env, output = js_repo
    three_sources(repo)
    commit(repo, "head")
    result = run(
        repo,
        "plan-javascript",
        base_sha=base,
        extra_env={**env, "MUTATION_SOURCES": '["web"]'},
    )
    assert_skipped(repo, result, output, SKIP_NONE)


def test_plan_javascript_leaves_out_a_deleted_source(js_repo):
    repo, base, env, output = js_repo
    (repo / "src/old.js").unlink()
    write(repo, "src/app.js", "export const x = 2;\n")
    commit(repo, "head")
    result = run(repo, "plan-javascript", base_sha=base, extra_env=env)
    assert_planned(repo, result, output, ["src/app.js"])


def test_plan_javascript_only_a_deleted_source_skips(js_repo):
    repo, base, env, output = js_repo
    (repo / "src/old.js").unlink()
    commit(repo, "head")
    result = run(repo, "plan-javascript", base_sha=base, extra_env=env)
    assert_skipped(repo, result, output, SKIP_NONE)


@pytest.mark.parametrize("ref", ["feature", "", "main-fix"])
def test_plan_javascript_branch_inputs(js_repo, ref):
    repo, base, env, output = js_repo
    three_sources(repo)
    commit(repo, "head")
    stderr = ""
    if ref:
        git(repo, "branch", "-M", ref)
        git(repo, "update-ref", "refs/remotes/origin/main", base)
        stderr = f"base {base} is the merge base of HEAD and origin/main\n"
    result = run(
        repo,
        "plan-javascript",
        base_sha="" if ref else base,
        extra_env={**env, "DEFAULT_BRANCH": "main", "PUSHED_REF": ref},
    )
    assert_planned(repo, result, output, THREE_FILES, stderr=stderr)


def test_plan_javascript_failure_does_not_publish_outputs(js_repo):
    repo, base, env, output = js_repo
    write(repo, "src/a,b.js")
    commit(repo, "head")
    result = run(repo, "plan-javascript", base_sha=base, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "",
        "configuration error: Stryker source path contains a comma: src/a,b.js\n",
    )
    assert output.read_text() == ""


def test_plan_javascript_refuses_a_bad_base(js_repo):
    repo, base, env, output = js_repo
    three_sources(repo)
    commit(repo, "head")
    missing = "0123456789abcdef0123456789abcdef01234567"
    result = run(repo, "plan-javascript", base_sha=missing, extra_env=env)
    # plan-python on f4eb6f2 prints the same first line, then git's own
    # "fatal: bad revision ''" and exits 128 (proof/bad-base-existing.out).
    # The case pins what the job relies on: a failure, the glue's own reason
    # first, and nothing published.
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.startswith(f"base SHA is not an available commit: {missing}\n")
    assert output.read_text() == ""
    assert not (repo / "mutation-plan.json").exists()


def test_plan_javascript_refuses_empty_mutation_sources(js_repo):
    repo, base, env, output = js_repo
    three_sources(repo)
    commit(repo, "head")
    result = run(
        repo,
        "plan-javascript",
        base_sha=base,
        extra_env={**env, "MUTATION_SOURCES": "[]"},
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "",
        "configuration error: source paths must be a non-empty list\n",
    )
    assert output.read_text() == ""
    assert not (repo / "mutation-plan.json").exists()


def test_plan_javascript_requires_github_output(js_repo):
    repo, base, env, _ = js_repo
    three_sources(repo)
    commit(repo, "head")
    del env["GITHUB_OUTPUT"]
    result = run(repo, "plan-javascript", base_sha=base, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "",
        "GITHUB_OUTPUT is not set\n",
    )
    assert not (repo / "mutation-plan.json").exists()


# shard-javascript


NPX = r"""#!/usr/bin/env bash
printf 'npx argc=%s %s\n' "$#" "$*" >> "$CALL_LOG"
if [[ -n ${STUB_TIMES:-} ]]; then date +%s > "$STUB_TIMES"; sleep 2; date +%s >> "$STUB_TIMES"; fi
printf '%s' "$STUB_LINES"
if [[ -z ${STUB_NO_REPORT:-} ]]; then
  mkdir -p reports/mutation
  printf '{"stub report for":"%s"}\n' "$5" > reports/mutation/mutation.json
fi
exit "${STUB_NPX_EXIT:-0}"
"""


@pytest.fixture
def shard_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mutation-plan.json").write_text(json.dumps(THREE_PLAN))
    summary = tmp_path / "summary"
    summary.write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    npx = bin_dir / "npx"
    npx.write_text(NPX)
    npx.chmod(0o755)
    log = tmp_path / "calls"
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALL_LOG": str(log),
        "JOB_STARTED": str(int(time.time()) - 30),
        "GITHUB_STEP_SUMMARY": str(summary),
        "STUB_LINES": STRYKER_LINES,
    }
    return repo, env, log, summary


def npx_call(name):
    return (
        f"npx argc=7 --no-install stryker run --mutate {name} "
        "--reporters json,clear-text\n"
    )


def assert_timed_summary(summary, number, count, entries, t0, times, t1):
    """The summary line, with setup ending and Stryker's time starting at npx."""
    match = re.fullmatch(
        rf"shard {number + 1} of {count}: {re.escape(entries)}, "
        r"setup (\d+) s, Stryker (\d+) s\n",
        summary.read_text(),
    )
    assert match, summary.read_text()
    setup, stryker = int(match[1]), int(match[2])
    npx_started, npx_ended = (int(line) for line in times.read_text().split())
    # JOB_STARTED is t0 - 30. Setup ends no later than npx starts, so a build
    # that measures setup after Stryker returns reports more than this bound.
    assert 30 <= setup <= npx_started - (t0 - 30)
    # Stryker's time covers the stub's 2-second run and nothing before it.
    assert npx_ended - npx_started <= stryker <= t1 - t0


@pytest.mark.parametrize("argument,number", [("0", 0), ("1", 1), ("2", 2), ("01", 1)])
def test_shard_javascript_runs_its_file_and_keeps_the_report(
    shard_repo, argument, number
):
    assert_shard_runs(shard_repo, argument, number)


def assert_shard_runs(shard_repo, argument, number):
    """Case 13's checks: the argument runs shard `number` of THREE_PLAN."""
    repo, env, log, summary = shard_repo
    name = THREE_FILES[number]
    t0 = int(time.time())
    env["JOB_STARTED"] = str(t0 - 30)
    times = repo.parent / "npx-times"
    env["STUB_TIMES"] = str(times)
    result = run(repo, "shard-javascript", argument, extra_env=env)
    t1 = int(time.time()) + 1
    assert (result.returncode, result.stdout, result.stderr) == (0, STRYKER_LINES, "")
    assert log.read_text() == npx_call(name)
    assert json.loads(
        (repo / "mutation-results" / str(number) / "mutation.json").read_text()
    ) == {"stub report for": name}
    assert sorted(p.name for p in (repo / "mutation-results").iterdir()) == [
        str(number)
    ]
    assert_timed_summary(summary, number, 3, name, t0, times, t1)


def test_shard_javascript_passes_every_entry_of_its_shard(shard_repo):
    repo, env, log, summary = shard_repo
    plan = {
        "files": ["src/a.js", "src/b.ts", "src/c.js"],
        "shards": [["src/c.js"], ["src/a.js", "src/b.ts"]],
    }
    (repo / "mutation-plan.json").write_text(json.dumps(plan))
    t0 = int(time.time())
    env["JOB_STARTED"] = str(t0 - 30)
    times = repo.parent / "npx-times"
    env["STUB_TIMES"] = str(times)
    result = run(repo, "shard-javascript", "1", extra_env=env)
    t1 = int(time.time()) + 1
    assert (result.returncode, result.stderr) == (0, "")
    assert log.read_text() == npx_call("src/a.js,src/b.ts")
    assert (repo / "mutation-results/1/mutation.json").exists()
    assert_timed_summary(summary, 1, 2, "src/a.js,src/b.ts", t0, times, t1)


def test_shard_javascript_stops_when_stryker_fails(shard_repo):
    repo, env, log, summary = shard_repo
    env["STUB_NPX_EXIT"] = "3"
    result = run(repo, "shard-javascript", "1", extra_env=env)
    assert result.returncode == 3
    assert log.read_text() == npx_call("src/other file.ts")
    assert not (repo / "mutation-results").exists() and summary.read_text() == ""


def test_shard_javascript_refuses_a_missing_report(shard_repo):
    repo, env, log, summary = shard_repo
    stale = repo / "reports/mutation/mutation.json"
    stale.parent.mkdir(parents=True)
    stale.write_text('{"stale": true}\n')
    env["STUB_NO_REPORT"] = "1"
    result = run(repo, "shard-javascript", "1", extra_env=env)
    assert (result.returncode, result.stderr) == (
        1,
        "Stryker wrote no report: reports/mutation/mutation.json\n",
    )
    assert not (repo / "mutation-results").exists() and summary.read_text() == ""


@pytest.mark.parametrize(
    "argument,missing,message",
    [
        (None, None, "shard-javascript needs a shard number\n"),
        ("x", None, "shard number must be a whole number: x\n"),
        ("3", None, "no shard 3 in mutation-plan.json\n"),
        ("1", "JOB_STARTED", "JOB_STARTED is not set\n"),
        ("1", "GITHUB_STEP_SUMMARY", "GITHUB_STEP_SUMMARY is not set\n"),
        ("1", "plan", "mutation-plan.json not found\n"),
    ],
)
def test_shard_javascript_refuses_bad_inputs(shard_repo, argument, missing, message):
    repo, env, log, _ = shard_repo
    if missing == "plan":
        (repo / "mutation-plan.json").unlink()
    elif missing:
        del env[missing]
    args = () if argument is None else (argument,)
    result = run(repo, "shard-javascript", *args, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (2, "", message)
    assert not log.exists()


# checks-javascript


PYTHON_STUB = r"""#!/usr/bin/env bash
printf 'python ' >> "$CALL_LOG"
printf '%s|' "$@" >> "$CALL_LOG"
printf '\n' >> "$CALL_LOG"
exit "${STUB_EXIT:-0}"
"""


@pytest.fixture
def checks_stub(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    python = tmp_path / "python"
    python.write_text(PYTHON_STUB)
    python.chmod(0o755)
    log = tmp_path / "calls"
    return repo, {"PYTHON": str(python), "CALL_LOG": str(log)}, log


@pytest.mark.parametrize(
    "private,reason,expected",
    [
        ("true", "", "--private|"),
        ("false", SKIP_NONE, f"--skipped|{SKIP_NONE}|"),
        (
            "false",
            "",
            "--plan-file|mutation-plan.json|--shards|mutation-shards|"
            "--survivors-file|.mutation-survivors.yml|",
        ),
    ],
)
def test_checks_javascript_passes_exact_mode(checks_stub, private, reason, expected):
    repo, env, log = checks_stub
    results = {
        "TESTS_RESULT": "success",
        "PLAN_RESULT": "skipped" if private == "true" else "success",
        "MUTATE_RESULT": "skipped" if private == "true" or reason else "success",
        "REPOSITORY_PRIVATE": private,
        "PLAN_SKIPPED": reason,
    }
    result = run(repo, "checks-javascript", extra_env={**env, **results})
    assert result.returncode == 0
    assert log.read_text() == (
        "python -m|ci_workflows|mutation-checks|--format|stryker|--tests|success|"
        f"--plan|{results['PLAN_RESULT']}|--mutate|{results['MUTATE_RESULT']}|"
        f"{expected}\n"
    )


@pytest.mark.parametrize("code", [1, 2])
def test_checks_javascript_propagates_exit(checks_stub, code):
    repo, env, log = checks_stub
    result = run(
        repo,
        "checks-javascript",
        extra_env={
            **env,
            "TESTS_RESULT": "success",
            "PLAN_RESULT": "success",
            "MUTATE_RESULT": "success",
            "STUB_EXIT": str(code),
        },
    )
    # The stub must have run: on the base, "unknown command" also exits 2.
    assert (result.returncode, result.stderr) == (code, "")
    assert log.read_text().startswith(
        "python -m|ci_workflows|mutation-checks|--format|stryker|"
    )


@pytest.mark.parametrize("missing", ["TESTS_RESULT", "PLAN_RESULT", "MUTATE_RESULT"])
def test_checks_javascript_requires_results(checks_stub, missing):
    repo, env, log = checks_stub
    results = {
        "TESTS_RESULT": "success",
        "PLAN_RESULT": "success",
        "MUTATE_RESULT": "success",
    }
    del results[missing]
    result = run(repo, "checks-javascript", extra_env={**env, **results})
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "",
        f"{missing} is not set\n",
    )
    assert not log.exists()


@pytest.fixture
def real_shards(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(STRYKER_SHARDS, repo / "mutation-shards")
    (repo / "mutation-shards/plan.json").rename(repo / "mutation-plan.json")
    return repo


@pytest.mark.parametrize(
    "survivors,expected",
    [
        (EXPLAINED, (0, MERGE_LINE + "mutation survivors accepted\n", "")),
        (
            "[]\n",
            (
                1,
                MERGE_LINE + f"unexplained mutant: {MATH_KEY_ONE}, {MATH_KEY_TWO}\n",
                "",
            ),
        ),
    ],
)
def test_checks_javascript_real_cli_judges_merged_shards(
    real_shards, survivors, expected
):
    repo = real_shards
    (repo / ".mutation-survivors.yml").write_text(survivors)
    result = run(
        repo,
        "checks-javascript",
        extra_env={
            "TESTS_RESULT": "success",
            "PLAN_RESULT": "success",
            "MUTATE_RESULT": "success",
            "REPOSITORY_PRIVATE": "false",
            "PLAN_SKIPPED": "",
        },
    )
    assert (result.returncode, result.stdout, result.stderr) == expected


@pytest.mark.parametrize(
    "private,reason,expected",
    [
        ("true", "", "mutation skipped in a private repository\n"),
        ("false", SKIP_NONE, f"mutation skipped: {SKIP_NONE}\n"),
    ],
)
def test_checks_javascript_real_cli_skips(tmp_path, private, reason, expected):
    result = run(
        tmp_path,
        "checks-javascript",
        extra_env={
            "TESTS_RESULT": "success",
            "PLAN_RESULT": "skipped" if private == "true" else "success",
            "MUTATE_RESULT": "skipped",
            "REPOSITORY_PRIVATE": private,
            "PLAN_SKIPPED": reason,
        },
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, expected, "")


# mutate-javascript, existing behaviour on the line 97b moves into a shared helper


def test_mutate_javascript_filters_through_the_real_source_filter(js_repo, tmp_path):
    repo, base, env, _ = js_repo
    three_sources(repo)
    noise(repo)
    commit(repo, "head")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    npx = bin_dir / "npx"
    npx.write_text(NPX)
    npx.chmod(0o755)
    log = tmp_path / "calls"
    result = run(
        repo,
        "mutate-javascript",
        base_sha=base,
        extra_env={
            **env,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "CALL_LOG": str(log),
            "STUB_LINES": "",
            "STUB_NPX_EXIT": "7",
        },
    )
    # The stub fails, so the glue stops before the survivors gate reads its report.
    assert (result.returncode, result.stdout, result.stderr) == (7, "", "")
    assert log.read_text() == npx_call(",".join(THREE_FILES))


# Issue #39: a shard argument too long for bash's 64-bit arithmetic


# 2^63 wraps to a negative number. 10^20 - 1 wraps to 7766279631452241919.
# The third is 1 written with 19 characters: the limit counts the argument as
# given, leading zeros included.
OVERFLOWING = ["9223372036854775808", "99999999999999999999", "0000000000000000001"]

PYTHON_PLAN = {
    "functions": ["sample.x_add"],
    "sources": ["sample/__init__.py"],
    "mutants": 3,
    "shards": [
        ["sample.x_add__mutmut_1"],
        ["sample.x_add__mutmut_2"],
        ["sample.x_add__mutmut_3"],
    ],
}

MUTMUT = r"""#!/usr/bin/env bash
printf 'mutmut %s\n' "$*" >> "$CALL_LOG"
"""


@pytest.fixture
def python_shard_repo(tmp_path):
    """Everything shard-python needs, so the argument is the only thing wrong."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mutation-plan.json").write_text(json.dumps(PYTHON_PLAN))
    summary = tmp_path / "summary"
    summary.write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    mutmut = bin_dir / "mutmut"
    mutmut.write_text(MUTMUT)
    mutmut.chmod(0o755)
    python = tmp_path / "python"
    python.write_text(PYTHON_STUB)
    python.chmod(0o755)
    log = tmp_path / "calls"
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "PYTHON": str(python),
        "CALL_LOG": str(log),
        "JOB_STARTED": str(int(time.time()) - 30),
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    return repo, env, log, summary


@pytest.mark.parametrize("argument", OVERFLOWING)
def test_shard_python_refuses_an_overflowing_argument(python_shard_repo, argument):
    repo, env, log, summary = python_shard_repo
    result = run(repo, "shard-python", argument, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "",
        f"no shard {argument}\n",
    )
    # Neither mutation-config nor mutmut ran, and nothing was published.
    assert not log.exists()
    assert summary.read_text() == ""
    assert not (repo / "mutation-results").exists()


@pytest.mark.parametrize("argument", OVERFLOWING)
def test_shard_javascript_refuses_an_overflowing_argument(shard_repo, argument):
    repo, env, log, summary = shard_repo
    result = run(repo, "shard-javascript", argument, extra_env=env)
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "",
        f"no shard {argument}\n",
    )
    assert not log.exists()
    assert summary.read_text() == ""
    assert not (repo / "mutation-results").exists()


def test_shard_javascript_accepts_an_eighteen_digit_argument(shard_repo):
    # 18 characters, the longest argument allowed, meaning shard 1.
    assert_shard_runs(shard_repo, "000000000000000001", 1)


from test_mutation import fixture_project, plan

NAMES_ERROR = "configuration error: --functions-json must be a JSON list of unique function names\n"


def outcome(result):
    return result.returncode, result.stdout, result.stderr


# G1-G7: plan-python-baseline checks the checkout and writes the plan and the job outputs.


@pytest.fixture
def baseline_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    fixture_project(repo)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        "first",
    )
    first = git(repo, "rev-parse", "HEAD")
    (repo / "sample/other.py").write_text((repo / "sample/other.py").read_text() + "\n")
    git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qam",
        "second",
    )
    output = tmp_path / "github-output"
    output.write_text("")
    env = {
        "GITHUB_OUTPUT": str(output),
        "MUTATION_COMMIT": git(repo, "rev-parse", "HEAD"),
        "MUTATION_FUNCTIONS": '["sample.other.x_twice", "sample.x_add"]',
        # A dispatch on the default branch: plan-python would skip mutation here.
        "DEFAULT_BRANCH": "main",
        "PUSHED_REF": "main",
    }
    return repo, first, output, env


def test_g1_plans_the_named_functions_on_the_default_branch(baseline_repo, monkeypatch):
    repo, _, output, env = baseline_repo
    result = run(repo, "plan-python-baseline", extra_env=env)
    monkeypatch.chdir(repo)
    expected = plan()
    data = json.loads(expected.stdout)
    assert outcome(result) == (
        0,
        f"mutation baseline at {env['MUTATION_COMMIT']}: {data['mutants']} mutants in 1 shards\n",
        "",
    )
    assert output.read_text() == "shards=[0]\nskipped=\n"
    assert (repo / "mutation-plan.json").read_text() == expected.stdout


@pytest.mark.parametrize("commit", ["abc123", "A" * 40, "main", "0" * 39 + "g"])
def test_g2_the_commit_must_be_a_full_sha(baseline_repo, commit):
    repo, _, output, env = baseline_repo
    result = run(
        repo, "plan-python-baseline", extra_env={**env, "MUTATION_COMMIT": commit}
    )
    assert outcome(result) == (
        2,
        "",
        f"mutation commit must be a full 40-character commit SHA: {commit}\n",
    )
    assert output.read_text() == ""
    assert not (repo / "mutation-plan.json").exists()


def test_g3_the_checkout_must_be_the_commit(baseline_repo):
    repo, first, output, env = baseline_repo
    result = run(
        repo, "plan-python-baseline", extra_env={**env, "MUTATION_COMMIT": first}
    )
    assert outcome(result) == (
        2,
        "",
        f"checkout is {env['MUTATION_COMMIT']}, not the mutation commit {first}\n",
    )
    assert output.read_text() == ""
    assert not (repo / "mutation-plan.json").exists()


@pytest.mark.parametrize(
    "functions,stderr",
    [
        ("[]", NAMES_ERROR),
        (
            '["sample.x_gone"]',
            "configuration error: selected functions have no mutants: sample.x_gone\n",
        ),
    ],
)
def test_g4_a_failed_plan_writes_no_outputs(baseline_repo, functions, stderr):
    repo, _, output, env = baseline_repo
    result = run(
        repo, "plan-python-baseline", extra_env={**env, "MUTATION_FUNCTIONS": functions}
    )
    assert outcome(result) == (2, "", stderr)
    assert output.read_text() == ""


@pytest.mark.parametrize(
    "missing", ["GITHUB_OUTPUT", "MUTATION_COMMIT", "MUTATION_FUNCTIONS"]
)
def test_g5_each_input_is_required(baseline_repo, missing):
    repo, _, output, env = baseline_repo
    del env[missing]
    result = run(repo, "plan-python-baseline", extra_env=env)
    assert outcome(result) == (2, "", f"{missing} is not set\n")
    assert output.read_text() == ""
    assert not (repo / "mutation-plan.json").exists()


# G8-G10: checks-python-baseline passes --baseline instead of a tests result.


@pytest.mark.parametrize(
    "private,expected",
    [
        ("true", "--private|"),
        (
            "false",
            "--plan-file|mutation-plan.json|--shards|mutation-shards|--survivors-file|.mutation-survivors.yml|--source-config|pyproject.toml|",
        ),
    ],
)
@pytest.mark.parametrize("tests_result", [None, "failure"])
def test_g8_checks_baseline_passes_exact_arguments(
    mutation_stubs, private, expected, tests_result
):
    repo, base, env, log = mutation_stubs
    results = {
        "PLAN_RESULT": "success",
        "MUTATE_RESULT": "success",
        "REPOSITORY_PRIVATE": private,
    }
    if tests_result:
        results["TESTS_RESULT"] = tests_result
    result = run(
        repo, "checks-python-baseline", base_sha=base, extra_env={**env, **results}
    )
    assert result.returncode == 0
    assert log.read_text() == (
        "python -m|ci_workflows|mutation-checks|--baseline|--plan|success|--mutate|success|"
        + expected
        + "\n"
    )


@pytest.mark.parametrize("missing", ["PLAN_RESULT", "MUTATE_RESULT"])
def test_g9_checks_baseline_requires_plan_and_shard_results(mutation_stubs, missing):
    repo, base, env, log = mutation_stubs
    results = {"PLAN_RESULT": "success", "MUTATE_RESULT": "success"}
    del results[missing]
    result = run(
        repo, "checks-python-baseline", base_sha=base, extra_env={**env, **results}
    )
    assert outcome(result) == (2, "", f"{missing} is not set\n")
    assert not log.exists()


@pytest.mark.parametrize("code", [1, 2])
def test_g9_checks_baseline_propagates_exit(mutation_stubs, code):
    repo, base, env, log = mutation_stubs
    results = {
        "PLAN_RESULT": "success",
        "MUTATE_RESULT": "success",
        "STUB_EXIT": str(code),
    }
    result = run(
        repo, "checks-python-baseline", base_sha=base, extra_env={**env, **results}
    )
    assert result.returncode == code
    assert log.read_text().startswith(
        "python -m|ci_workflows|mutation-checks|--baseline|"
    )


def test_g10_checks_baseline_real_private_cli(commits):
    repo, base = commits
    result = run(
        repo,
        "checks-python-baseline",
        base_sha=base,
        extra_env={
            "PLAN_RESULT": "skipped",
            "MUTATE_RESULT": "skipped",
            "REPOSITORY_PRIVATE": "true",
        },
    )
    assert outcome(result) == (
        2,
        "configuration error: a private repository runs mutation baselines locally, not on CI\n",
        "",
    )
