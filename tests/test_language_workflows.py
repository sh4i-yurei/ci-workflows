from pathlib import Path
import shlex
import subprocess

import yaml


ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    return yaml.load(
        (ROOT / ".github" / "workflows" / name).read_text(), Loader=yaml.BaseLoader
    )


def test_base_sha_steps_pass_branch_context_only_to_glue():
    base = "${{ github.event.pull_request.base.sha || github.event.before }}"
    branch = "${{ github.event.repository.default_branch }}"
    pushed = "${{ github.event_name == 'push' && github.ref_name || '' }}"
    counts = {"python.yml": 3, "javascript.yml": 2, "shell.yml": 2, "powershell.yml": 2}
    for name, count in counts.items():
        steps = [
            step for job in workflow(name)["jobs"].values() for step in job["steps"]
        ]
        base_steps = [
            step for step in steps if step.get("env", {}).get("BASE_SHA") == base
        ]
        assert len(base_steps) == count
        for step in base_steps:
            assert step["env"]["DEFAULT_BRANCH"] == branch
            assert step["env"]["PUSHED_REF"] == pushed
        assert [
            step["name"] for step in steps if "DEFAULT_BRANCH" in step.get("env", {})
        ] == [step["name"] for step in base_steps]
        assert [
            step["name"] for step in steps if "PUSHED_REF" in step.get("env", {})
        ] == [step["name"] for step in base_steps]


def test_javascript_workflow_runs_branch_coverage_and_changed_lines():
    document = workflow("javascript.yml")
    assert document["on"] == {
        "workflow_call": {
            "inputs": {
                "coverage_floor": {"required": "true", "type": "number"},
                "install_command": {"required": "true", "type": "string"},
                "caller_workflow": {"required": "true", "type": "string"},
                "caller_job": {"required": "true", "type": "string"},
                "mutation_sources": {"required": "true", "type": "string"},
            }
        }
    }
    assert document["permissions"] == {"contents": "read"}
    steps = document["jobs"]["checks"]["steps"]
    assert [step["name"] for step in steps] == [
        "Check out caller",
        "Check out pinned shared checks",
        "Set up Node",
        "Set up Python",
        "Install shared checks",
        "Install caller",
        "Type-check TypeScript",
        "Run Node tests with branch coverage",
        "Check floor ratchet",
        "Check changed lines",
    ]
    assert all(
        "mutate-javascript" not in step.get("run", "")
        and "stryker" not in step.get("run", "")
        for step in steps
    )
    coverage = next(
        step for step in steps if step["name"] == "Run Node tests with branch coverage"
    )
    assert coverage["run"] == (
        "node --test --experimental-test-coverage "
        "--test-coverage-exclude='**/test/**' --test-coverage-exclude='**/tests/**' "
        "--test-coverage-exclude='**/*.test.*' --test-coverage-exclude='**/*.spec.*' "
        "--test-reporter=spec --test-reporter-destination=stdout "
        "--test-reporter=lcov --test-reporter-destination=coverage.lcov"
    )
    shared = next(
        step for step in steps if step["name"] == "Check out pinned shared checks"
    )
    assert shared["with"] == {
        "repository": "${{ job.workflow_repository }}",
        "ref": "${{ job.workflow_sha }}",
        "path": ".ci-workflows",
    }
    changed = next(step for step in steps if step["name"] == "Check changed lines")
    assert changed["env"]["MUTATION_SOURCES"] == "${{ inputs.mutation_sources }}"
    assert (
        changed["run"]
        == "bash .ci-workflows/scripts/workflow-glue.sh changed javascript coverage.lcov"
    )


def test_typescript_type_check_step(tmp_path):
    steps = workflow("javascript.yml")["jobs"]["checks"]["steps"]
    assert [step["name"] for step in steps] == [
        "Check out caller",
        "Check out pinned shared checks",
        "Set up Node",
        "Set up Python",
        "Install shared checks",
        "Install caller",
        "Type-check TypeScript",
        "Run Node tests with branch coverage",
        "Check floor ratchet",
        "Check changed lines",
    ]
    step = next(step for step in steps if step["name"] == "Type-check TypeScript")
    assert step["shell"] == "bash"
    assert "if" not in step
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "npx.log"
    stub = bin_dir / "npx"
    stub.write_text(
        '#!/bin/bash\nprintf "%s\\n" "$*" >> "'
        + str(log)
        + '"\nexit "${NPX_EXIT:-0}"\n'
    )
    stub.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    skipped = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert (skipped.returncode, skipped.stdout, skipped.stderr, log.exists()) == (
        0,
        "no tsconfig.json; type check skipped\n",
        "",
        False,
    )
    (tmp_path / "tsconfig.json").write_text("{}\n")
    failed = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={**env, "NPX_EXIT": "2"},
        capture_output=True,
        text=True,
    )
    assert (failed.returncode, failed.stdout, failed.stderr, log.read_text()) == (
        2,
        "",
        "",
        "--no-install tsc --strict --noEmit -p tsconfig.json\n",
    )
    passed = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert (passed.returncode, passed.stdout, passed.stderr) == (0, "", "")


def test_javascript_workflow_excludes_tests_and_prints_failure(tmp_path):
    steps = workflow("javascript.yml")["jobs"]["checks"]["steps"]
    command = next(
        step["run"]
        for step in steps
        if step["name"] == "Run Node tests with branch coverage"
    )
    source = tmp_path / "src"
    tests = tmp_path / "test"
    source.mkdir()
    tests.mkdir()
    (source / "app.js").write_text("export const answer = 42;\n")
    (tests / "app.test.js").write_text(
        "import { test } from 'node:test';\n"
        "import { strict as assert } from 'node:assert';\n"
        "import { answer } from '../src/app.js';\n"
        "test('visible failure detail', () => assert.equal(answer, 43));\n"
    )
    (tmp_path / "package.json").write_text('{"type":"module"}\n')
    result = subprocess.run(
        shlex.split(command), cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    assert "visible failure detail" in result.stdout
    assert "42 !== 43" in result.stdout
    report = (tmp_path / "coverage.lcov").read_text()
    assert "src/app.js" in report
    assert "test/app.test.js" not in report


def test_shell_workflow_runs_bats_under_kcov():
    document = workflow("shell.yml")
    assert document["on"] == {
        "workflow_call": {
            "inputs": {
                "coverage_floor": {"required": "true", "type": "number"},
                "caller_workflow": {"required": "true", "type": "string"},
                "caller_job": {"required": "true", "type": "string"},
                "source_paths": {"required": "true", "type": "string"},
                "tests_path": {"required": "true", "type": "string"},
            }
        }
    }
    assert document["permissions"] == {"contents": "read"}
    steps = document["jobs"]["checks"]["steps"]
    assert {step["name"] for step in steps} == {
        "Check out caller",
        "Check out pinned shared checks",
        "Set up Python",
        "Install Bats and kcov",
        "Install shared checks",
        "Run Bats under kcov",
        "Check floor ratchet",
        "Check changed lines",
    }
    coverage = next(step for step in steps if step["name"] == "Run Bats under kcov")
    assert coverage["run"] == (
        "include_paths=$(bash .ci-workflows/scripts/workflow-glue.sh kcov-paths)\n"
        'kcov --cobertura-only --include-path="$include_paths" '
        '"$PWD/.coverage-shell" /usr/bin/bats "$TESTS_PATH"\n'
        "sed -n '/<class /p' .coverage-shell/cov.xml\n"
    )
    assert coverage["env"] == {
        "SOURCE_PATHS": "${{ inputs.source_paths }}",
        "TESTS_PATH": "${{ inputs.tests_path }}",
    }
    changed = next(step for step in steps if step["name"] == "Check changed lines")
    assert changed["env"]["SOURCE_PATHS"] == "${{ inputs.source_paths }}"
    assert "SOURCE_PATH" not in changed["env"]
    assert (
        changed["run"]
        == "bash .ci-workflows/scripts/workflow-glue.sh changed shell .coverage-shell/cov.xml"
    )


def test_powershell_workflow_runs_pester_with_jacoco():
    document = workflow("powershell.yml")
    assert document["on"] == {
        "workflow_call": {
            "inputs": {
                "coverage_floor": {"required": "true", "type": "number"},
                "caller_workflow": {"required": "true", "type": "string"},
                "caller_job": {"required": "true", "type": "string"},
                "source_paths": {"required": "true", "type": "string"},
                "tests_path": {"required": "true", "type": "string"},
            }
        }
    }
    assert document["permissions"] == {"contents": "read"}
    assert set(document["jobs"]) == {"tests", "checks"}
    test_job = document["jobs"]["tests"]
    assert test_job["runs-on"] == "windows-latest"
    steps = test_job["steps"]
    assert {step["name"] for step in steps} == {
        "Check out caller",
        "Install Pester 5",
        "Run Pester with JaCoCo",
        "Upload coverage report",
    }
    assert all(step["shell"] == "powershell" for step in steps if "run" in step)
    install = next(step for step in steps if step["name"] == "Install Pester 5")
    assert install["run"] == (
        "Install-Module -Name Pester -RequiredVersion 5.7.1 "
        "-Scope CurrentUser -Force -SkipPublisherCheck"
    )
    pester = next(step for step in steps if step["name"] == "Run Pester with JaCoCo")
    assert pester["env"] == {
        "SOURCE_PATHS": "${{ inputs.source_paths }}",
        "TESTS_PATH": "${{ inputs.tests_path }}",
    }
    assert "Import-Module Pester -RequiredVersion 5.7.1" in pester["run"]
    assert "$PSVersionTable.PSEdition" in pester["run"]
    assert "$PSVersionTable.PSVersion" in pester["run"]
    assert "(Get-Module Pester).Version" in pester["run"]
    assert "$config.Run.Exit = $true" in pester["run"]
    assert "$config.CodeCoverage.OutputFormat = 'CoverageGutters'" in pester["run"]
    assert "ConvertFrom-Json" in pester["run"]
    assert "$config.CodeCoverage.Path" in pester["run"]
    assert (
        "Select-String -Path coverage-jacoco.xml -Pattern 'sourcefile'" in pester["run"]
    )
    upload = next(step for step in steps if step["name"] == "Upload coverage report")
    assert (
        upload["uses"]
        == "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
    )
    assert upload["with"] == {
        "name": "powershell-coverage",
        "path": "coverage-jacoco.xml",
        "if-no-files-found": "error",
    }

    gate_job = document["jobs"]["checks"]
    assert gate_job["runs-on"] == "ubuntu-latest"
    assert gate_job["needs"] == "tests"
    gate_steps = gate_job["steps"]
    assert {step["name"] for step in gate_steps} == {
        "Check out caller",
        "Check out pinned shared checks",
        "Set up Python",
        "Install shared checks",
        "Download coverage report",
        "Check floor ratchet",
        "Check changed lines",
    }
    download = next(
        step for step in gate_steps if step["name"] == "Download coverage report"
    )
    assert (
        download["uses"]
        == "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093"
    )
    assert download["with"] == {"name": "powershell-coverage"}
    floor = next(step for step in gate_steps if step["name"] == "Check floor ratchet")
    assert floor["env"] == {
        "BASE_SHA": "${{ github.event.pull_request.base.sha || github.event.before }}",
        "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
        "PUSHED_REF": "${{ github.event_name == 'push' && github.ref_name || '' }}",
        "COVERAGE_FLOOR": "${{ inputs.coverage_floor }}",
        "CALLER_WORKFLOW": "${{ inputs.caller_workflow }}",
        "CALLER_JOB": "${{ inputs.caller_job }}",
    }
    assert (
        floor["run"]
        == "bash .ci-workflows/scripts/workflow-glue.sh floor powershell coverage-jacoco.xml"
    )
    changed = next(step for step in gate_steps if step["name"] == "Check changed lines")
    assert (
        changed["env"]["BASE_SHA"]
        == "${{ github.event.pull_request.base.sha || github.event.before }}"
    )
    assert changed["env"]["SOURCE_PATHS"] == "${{ inputs.source_paths }}"
    assert "SOURCE_PATH" not in changed["env"]
    assert (
        changed["run"]
        == "bash .ci-workflows/scripts/workflow-glue.sh changed powershell coverage-jacoco.xml"
    )


def test_ci_runs_two_folder_samples_on_push():
    document = workflow("ci.yml")
    assert document["on"]["push"] == {}
    assert {"shell", "powershell"} <= set(document["jobs"])
    assert (
        document["jobs"]["powershell"]["uses"] == "./.github/workflows/powershell.yml"
    )
    assert document["jobs"]["powershell"]["with"] == {
        "coverage_floor": "100",
        "caller_workflow": ".github/workflows/ci.yml",
        "caller_job": "powershell",
        "source_paths": '["tests/fixtures/powershell/two-folders/first", "tests/fixtures/powershell/two-folders/second"]',
        "tests_path": "tests/fixtures/powershell/two-folders/test",
    }
    assert document["jobs"]["shell"] == {
        "uses": "./.github/workflows/shell.yml",
        "with": {
            "coverage_floor": "100",
            "caller_workflow": ".github/workflows/ci.yml",
            "caller_job": "shell",
            "source_paths": '["tests/fixtures/shell/two-folders/first", "tests/fixtures/shell/two-folders/second"]',
            "tests_path": "tests/fixtures/shell/two-folders/test",
        },
    }
