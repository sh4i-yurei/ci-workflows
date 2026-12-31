"""Shared coverage and Stryker gates for phase 1.3."""

import io
import json
import shutil
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from ci_workflows.checks import main


def invoke(*args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main([*map(str, args)])
    return code, stdout.getvalue(), stderr.getvalue()


def patch(tmp_path, name, line=2):
    path = tmp_path / "change.patch"
    path.write_text(
        f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
        f"@@ -{line - 1},0 +{line},1 @@\n+changed\n"
    )
    return path


def lcov(tmp_path, hits=1, branches=(1, 1)):
    path = tmp_path / "coverage.lcov"
    path.write_text(
        "TN:\nSF:src/app.js\n"
        f"DA:2,{hits}\nBRDA:2,0,0,{branches[0]}\nBRDA:2,0,1,{branches[1]}\n"
        f"LF:1\nLH:{int(hits > 0)}\nBRF:2\nBRH:{sum(hit > 0 for hit in branches)}\nend_of_record\n"
    )
    return path


def cobertura(tmp_path, hits=1, rate="1.0"):
    path = tmp_path / "coverage.xml"
    path.write_text(
        f'<coverage line-rate="{rate}" branch-rate="1.0"><packages><package>'
        f'<classes><class filename="scripts/task.sh"><lines><line number="2" hits="{hits}"/>'
        "</lines></class></classes></package></packages></coverage>"
    )
    return path


def jacoco(tmp_path, covered=1, missed=0, package="scripts"):
    path = tmp_path / "coverage.xml"
    path.write_text(
        f'<report name="Pester"><package name="{package}"><sourcefile name="health.ps1">'
        f'<line nr="2" mi="{missed}" ci="{covered}" mb="0" cb="0"/>'
        "</sourcefile></package>"
        f'<counter type="LINE" missed="{missed}" covered="{covered}"/></report>'
    )
    return path


@pytest.mark.parametrize(
    ("report_name", "untested"),
    [
        ("first-only", "second/second.sh"),
        ("second-only", "first/first.sh"),
    ],
)
def test_real_kcov_report_refuses_absent_changed_source(
    tmp_path, report_name, untested
):
    base = "tests/fixtures/shell/two-folders"
    fixture = (
        Path(__file__).parent
        / "fixtures/shell/two-folders/reports"
        / f"{report_name}.xml"
    )
    report = tmp_path / "coverage.xml"
    report.write_bytes(fixture.read_bytes())
    diff = Path(__file__).parent / "fixtures/shell/two-folders/both-scripts.patch"
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        report,
        "--diff-file",
        diff,
        "--source-roots-json",
        f'["{base}/first", "{base}/second"]',
    ) == (
        2,
        f"configuration error: changed source absent from coverage: {base}/{untested}\n",
        "",
    )


def test_real_kcov_report_names_only_uncovered_second_script_lines(tmp_path):
    base = "tests/fixtures/shell/two-folders"
    fixture = Path(__file__).parent / "fixtures/shell/two-folders/reports/partial.xml"
    report = tmp_path / "coverage.xml"
    report.write_bytes(fixture.read_bytes())
    diff = Path(__file__).parent / "fixtures/shell/two-folders/both-scripts.patch"
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        report,
        "--diff-file",
        diff,
        "--source-roots-json",
        f'["{base}/first", "{base}/second"]',
    ) == (1, f"uncovered changed lines: {base}/second/second.sh:6\n", "")


@pytest.mark.parametrize(
    ("report_name", "expected"),
    [
        ("first-only", (2, "configuration error: changed source absent from coverage")),
        ("tool-partial", (1, "uncovered changed lines")),
        ("tool-full", (0, "all changed lines covered")),
    ],
)
def test_extensionless_shell_source_uses_real_kcov_reports(
    tmp_path, report_name, expected
):
    base = "tests/fixtures/shell/two-folders"
    source = f"{base}/second/second-tool"
    fixture = (
        Path(__file__).parent / f"fixtures/shell/two-folders/reports/{report_name}.xml"
    )
    report = tmp_path / "coverage.xml"
    report.write_bytes(fixture.read_bytes())
    diff = Path(__file__).parent / "fixtures/shell/two-folders/second-tool.patch"
    message = expected[1]
    if report_name == "first-only":
        message += f": {source}"
    elif report_name == "tool-partial":
        message += f": {source}:3"
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        report,
        "--diff-file",
        diff,
        "--source-roots-json",
        f'["{base}/first", "{base}/second"]',
    ) == (expected[0], message + "\n", "")


def shell_repository(tmp_path, sources):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "base",
        ],
        check=True,
    )
    for name, content in sources.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            shutil.copyfile(shutil.which("bash"), path)
        else:
            path.write_text(content)
        subprocess.run(["git", "-C", str(root), "add", "-N", name], check=True)
    diff = tmp_path / "source.patch"
    diff.write_bytes(
        subprocess.run(
            ["git", "-C", str(root), "diff", "--unified=0"],
            check=True,
            capture_output=True,
        ).stdout
    )
    return root, diff


@pytest.mark.parametrize(
    "shebang",
    [
        "#!/bin/bash",
        "#!/usr/bin/env bash",
        "#!/bin/sh",
        "#!/usr/bin/env sh",
        "#!/bin/bash -e",
        "#!/usr/bin/env -S bash -e",
        "#!/usr/bin/env MODE=fast bash",
        "#!bash",
    ],
)
def test_extensionless_shell_interpreters_are_counted(tmp_path, monkeypatch, shebang):
    root, diff = shell_repository(
        tmp_path, {"scripts/runner": shebang + "\nprintf 'x\\n'\n"}
    )
    monkeypatch.chdir(root)
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        cobertura(tmp_path),
        "--diff-file",
        diff,
        "--source-roots-json",
        '["scripts"]',
    ) == (
        2,
        "configuration error: changed source absent from coverage: scripts/runner\n",
        "",
    )


@pytest.mark.parametrize(
    ("name", "first_line"),
    [
        ("runner", "#!/usr/bin/env python3"),
        ("runner", "#!/usr/bin/env zsh"),
        ("runner", "printf 'x\\n'"),
        ("runner", "#!"),
        ("runner", "#!/usr/bin/env -S"),
        ("Makefile", "all:"),
        ("helper.py", "#!/usr/bin/env bash"),
    ],
)
def test_other_interpreters_and_extensions_are_not_shell(
    tmp_path, monkeypatch, name, first_line
):
    root, diff = shell_repository(
        tmp_path, {f"scripts/{name}": first_line + "\nprintf 'x\\n'\n"}
    )
    monkeypatch.chdir(root)
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        cobertura(tmp_path),
        "--diff-file",
        diff,
        "--source-roots-json",
        '["scripts"]',
    ) == (0, "no changed shell lines to check\n", "")


def test_extensionless_shell_outside_declared_source_is_named(tmp_path, monkeypatch):
    root, diff = shell_repository(
        tmp_path,
        {
            "scripts/task.sh": "#!/bin/sh\nprintf 'x\\n'\n",
            "vendor/runner": "#!/usr/bin/env bash\nprintf 'x\\n'\n",
        },
    )
    monkeypatch.chdir(root)
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        cobertura(tmp_path),
        "--diff-file",
        diff,
        "--source-roots-json",
        '["scripts"]',
    ) == (
        0,
        "all changed lines covered; skipped changed source outside declared paths: vendor/runner\n",
        "",
    )


def test_extensionless_binary_has_no_shell_lines(tmp_path, monkeypatch):
    root, diff = shell_repository(tmp_path, {"scripts/runner": None})
    monkeypatch.chdir(root)
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        cobertura(tmp_path),
        "--diff-file",
        diff,
        "--source-roots-json",
        '["scripts"]',
    ) == (0, "no changed shell lines to check\n", "")


def test_extensionless_source_missing_from_worktree_has_no_shell_lines(
    tmp_path, monkeypatch
):
    root, diff = shell_repository(
        tmp_path, {"scripts/runner": "#!/bin/bash\nprintf 'x\\n'\n"}
    )
    (root / "scripts/runner").unlink()
    monkeypatch.chdir(root)
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        cobertura(tmp_path),
        "--diff-file",
        diff,
        "--source-roots-json",
        '["scripts"]',
    ) == (0, "no changed shell lines to check\n", "")


def test_changed_lines_rejects_removed_single_source_root(tmp_path):
    stderr = io.StringIO()
    with redirect_stderr(stderr), pytest.raises(SystemExit) as error:
        main(
            [
                "changed-lines",
                "--kind",
                "shell",
                "--report",
                str(tmp_path / "coverage.xml"),
                "--diff-file",
                str(tmp_path / "change.patch"),
                "--source-root",
                "scripts",
            ]
        )
    assert error.value.code == 2
    assert "unrecognized arguments: --source-root scripts" in stderr.getvalue()


@pytest.mark.parametrize("roots", ["[]", '"hooks"', '["hooks", 1]', '[""]'])
def test_changed_lines_rejects_invalid_json_sources(tmp_path, roots):
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        cobertura(tmp_path),
        "--diff-file",
        patch(tmp_path, "scripts/task.sh"),
        "--source-roots-json",
        roots,
    ) == (2, "configuration error: source paths must be a non-empty list\n", "")


def test_changed_shell_line_outside_both_roots_is_named(tmp_path):
    source = patch(tmp_path, "scripts/task.sh").read_text()
    excluded = patch(tmp_path, "vendor/task.sh").read_text()
    combined = tmp_path / "combined.patch"
    combined.write_text(source + excluded)
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        cobertura(tmp_path),
        "--diff-file",
        combined,
        "--source-roots-json",
        '["scripts", "hooks"]',
    ) == (
        0,
        "all changed lines covered; skipped changed source outside declared paths: vendor/task.sh\n",
        "",
    )


@pytest.mark.parametrize(
    ("hits", "branches", "expected"),
    [
        (1, (1, 1), (0, "all changed lines covered\n", "")),
        (0, (0, 0), (1, "uncovered changed lines: src/app.js:2\n", "")),
        (1, (1, 0), (1, "uncovered changed lines: src/app.js:2\n", "")),
    ],
)
def test_javascript_changed_lines(tmp_path, hits, branches, expected):
    assert (
        invoke(
            "changed-lines",
            "--kind",
            "javascript",
            "--report",
            lcov(tmp_path, hits, branches),
            "--diff-file",
            patch(tmp_path, "src/app.js"),
        )
        == expected
    )


@pytest.mark.parametrize("source", ["src/app.ts", "src/app.mts", "src/app.cts"])
@pytest.mark.parametrize(
    ("hits", "branches", "code", "message"),
    [
        (1, (1, 1), 0, "all changed lines covered\n"),
        (0, (0, 0), 1, "uncovered changed lines: {source}:2\n"),
        (1, (1, 0), 1, "uncovered changed lines: {source}:2\n"),
    ],
)
def test_typescript_changed_lines(tmp_path, source, hits, branches, code, message):
    report = lcov(tmp_path, hits, branches)
    report.write_text(report.read_text().replace("SF:src/app.js", f"SF:{source}"))
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, source),
    ) == (code, message.format(source=source), "")


@pytest.mark.parametrize(
    "test_file", ["src/app.test.ts", "src/app.spec.mts", "src/test/helper.cts"]
)
def test_typescript_changed_test_is_skipped(tmp_path, test_file):
    report = lcov(tmp_path)
    report.write_text(report.read_text().replace("SF:src/app.js", "SF:src/app.ts"))
    source_patch = patch(tmp_path, "src/app.ts").read_text()
    test_patch = patch(tmp_path, test_file).read_text()
    combined = tmp_path / "combined.patch"
    combined.write_text(source_patch + test_patch)
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        combined,
    ) == (
        0,
        f"all changed lines covered; skipped changed source outside declared paths: {test_file}\n",
        "",
    )


def test_typescript_declarations_are_not_changed_sources(tmp_path):
    report = lcov(tmp_path)
    report.write_text(report.read_text().replace("SF:src/app.js", "SF:src/app.ts"))
    combined = tmp_path / "combined.patch"
    combined.write_text(
        "".join(
            patch(tmp_path, name).read_text()
            for name in (
                "src/app.ts",
                "src/types.d.ts",
                "src/more.d.mts",
                "src/old.d.cts",
            )
        )
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--source-roots-json",
        '["src"]',
        "--diff-file",
        combined,
    ) == (0, "all changed lines covered\n", "")


def test_javascript_floor_uses_reported_branch_denominator(tmp_path):
    report = lcov(tmp_path, branches=(1, 0))
    assert invoke(
        "floor", "--kind", "javascript", "--report", report, "--head-floor", "80"
    ) == (1, "coverage 50.0% is below floor 80%\n", "")


def test_javascript_floor_sums_multiple_branch_records(tmp_path):
    report = lcov(tmp_path)
    report.write_text("TN:\nSF:src/app.js\nBRF:1\nBRH:1\nBRF:1\nBRH:0\nend_of_record\n")
    assert invoke(
        "floor", "--kind", "javascript", "--report", report, "--head-floor", "100"
    ) == (1, "coverage 50.0% is below floor 100%\n", "")


@pytest.mark.parametrize("malformed", ["BRF:2:1", "BRH:1:x"])
def test_javascript_floor_rejects_malformed_branch_count(tmp_path, malformed):
    report = lcov(tmp_path)
    tag = malformed.partition(":")[0]
    report.write_text(report.read_text().replace(f"{tag}:2", malformed))
    assert invoke(
        "floor", "--kind", "javascript", "--report", report, "--head-floor", "80"
    ) == (
        2,
        f"configuration error: invalid literal for int() with base 10: '{malformed.partition(':')[2]}'\n",
        "",
    )


def test_javascript_unmeasured_branch_is_uncovered(tmp_path):
    report = lcov(tmp_path)
    report.write_text(report.read_text().replace("BRDA:2,0,1,1", "BRDA:2,0,1,-"))
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "src/app.js"),
    ) == (1, "uncovered changed lines: src/app.js:2\n", "")


def test_javascript_line_without_branch_records_is_covered(tmp_path):
    report = lcov(tmp_path)
    report.write_text("TN:\nSF:src/app.js\nDA:2,1\nLF:1\nLH:1\nend_of_record\n")
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "src/app.js"),
    ) == (0, "all changed lines covered\n", "")


@pytest.mark.parametrize(
    ("hits", "expected"),
    [
        (1, (0, "all changed lines covered\n", "")),
        (0, (1, "uncovered changed lines: src/app.js:2\n", "")),
    ],
)
def test_javascript_function_metadata_precedes_line_records(tmp_path, hits, expected):
    report = lcov(tmp_path)
    report.write_text(
        f"TN:\nSF:src/app.js\nFN:2,work\nFNDA:1,work\nDA:2,{hits}\n"
        "BRDA:2,0,0,1\nBRDA:2,0,1,1\nLF:1\nLH:1\nBRF:2\nBRH:2\nend_of_record\n"
    )
    assert (
        invoke(
            "changed-lines",
            "--kind",
            "javascript",
            "--report",
            report,
            "--diff-file",
            patch(tmp_path, "src/app.js"),
        )
        == expected
    )


@pytest.mark.parametrize(
    ("kind", "filename", "extension"),
    [
        ("javascript", "src/app.js", ".cjs"),
        ("shell", "scripts/task.sh", ".bash"),
        ("powershell", "scripts/health.ps1", ".psm1"),
    ],
)
def test_changed_lines_accepts_each_supported_source_suffix(
    tmp_path, kind, filename, extension
):
    source = str(Path(filename).with_suffix(extension))
    report = {"javascript": lcov, "shell": cobertura, "powershell": jacoco}[kind](
        tmp_path
    )
    report.write_text(
        report.read_text()
        .replace(filename, source)
        .replace(Path(filename).name, Path(source).name)
    )
    options = ["--source-roots-json", '["scripts"]'] if kind != "javascript" else []
    assert invoke(
        "changed-lines",
        "--kind",
        kind,
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, source),
        *options,
    ) == (0, "all changed lines covered\n", "")


def test_powershell_report_without_package_name_uses_root_source(tmp_path):
    report = jacoco(tmp_path)
    report.write_text(report.read_text().replace(' name="scripts"', ""))
    assert invoke(
        "changed-lines",
        "--kind",
        "powershell",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "health.ps1"),
    ) == (0, "all changed lines covered\n", "")
    assert ET.parse(report).find(".//package").attrib["name"] == "."


def test_javascript_filter_excludes_colocated_cjs_test(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("src/app.cjs\nsrc/app.test.cjs\n"))
    assert invoke(
        "filter-sources", "--roots-json", '["src"]', "--extension", ".cjs"
    ) == (0, "src/app.cjs\n", "")


def test_typescript_filter_excludes_tests_and_declarations(monkeypatch):
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            "src/app.ts\nsrc/app.test.ts\nsrc/b.mts\nsrc/c.cts\n"
            "src/types.d.ts\nsrc/test/x.ts\nlib/d.ts\n"
        ),
    )
    assert invoke(
        "filter-sources",
        "--roots-json",
        '["src"]',
        "--extension",
        ".ts",
        "--extension",
        ".mts",
        "--extension",
        ".cts",
    ) == (0, "src/app.ts\nsrc/b.mts\nsrc/c.cts\n", "")


def test_javascript_multiple_changed_sources_keep_lcov_records(tmp_path):
    report = lcov(tmp_path)
    original = report.read_text()
    second = original.replace("src/app.js", "src/other.js")
    report.write_text(original + second)
    combined = tmp_path / "combined.patch"
    combined.write_text(
        patch(tmp_path, "src/app.js").read_text()
        + patch(tmp_path, "src/other.js").read_text()
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        combined,
    ) == (0, "all changed lines covered\n", "")
    assert report.read_text() == original + second


@pytest.mark.parametrize("position", ["before", "after"])
def test_javascript_stray_record_end_keeps_valid_record(tmp_path, position):
    report = lcov(tmp_path)
    valid = report.read_text()
    report.write_text(
        "end_of_record\n" + valid if position == "before" else valid + "end_of_record\n"
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "src/app.js"),
    ) == (0, "all changed lines covered\n", "")


def test_javascript_second_changed_source_is_uncovered(tmp_path):
    report = lcov(tmp_path)
    first = report.read_text()
    second = first.replace("src/app.js", "src/other.js").replace("DA:2,1", "DA:2,0")
    report.write_text(first + second)
    combined = tmp_path / "combined.patch"
    combined.write_text(
        patch(tmp_path, "src/app.js").read_text()
        + patch(tmp_path, "src/other.js").read_text()
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        combined,
    ) == (1, "uncovered changed lines: src/other.js:2\n", "")


def test_javascript_changed_test_source_is_skipped(tmp_path):
    report = lcov(tmp_path)
    combined = tmp_path / "combined.patch"
    combined.write_text(
        patch(tmp_path, "src/app.js").read_text()
        + patch(tmp_path, "src/app.test.js").read_text()
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        combined,
    ) == (
        0,
        "all changed lines covered; skipped changed source outside declared paths: src/app.test.js\n",
        "",
    )


def test_two_changed_sources_absent_from_coverage_are_named(tmp_path):
    report = lcov(tmp_path)
    combined = tmp_path / "combined.patch"
    combined.write_text(
        patch(tmp_path, "src/first.js").read_text()
        + patch(tmp_path, "src/second.js").read_text()
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        combined,
    ) == (
        2,
        "configuration error: changed source absent from coverage: src/first.js, src/second.js\n",
        "",
    )


def test_two_changed_sources_outside_declared_root_are_named(tmp_path):
    report = lcov(tmp_path)
    combined = tmp_path / "combined.patch"
    combined.write_text(
        "".join(
            patch(tmp_path, name).read_text()
            for name in ("src/app.js", "vendor/first.js", "vendor/second.js")
        )
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        combined,
        "--source-roots-json",
        '["src"]',
    ) == (
        0,
        "all changed lines covered; skipped changed source outside declared paths: vendor/first.js, vendor/second.js\n",
        "",
    )


def test_javascript_floor_without_branches(tmp_path):
    report = lcov(tmp_path)
    report.write_text(report.read_text().replace("BRF:2\nBRH:2", "BRF:0\nBRH:0"))
    assert invoke(
        "floor", "--kind", "javascript", "--report", report, "--head-floor", "100"
    ) == (0, "coverage 100.0% meets floor 100%\n", "")


def test_javascript_lcov_source_path_with_colon(tmp_path):
    report = lcov(tmp_path, hits=0)
    report.write_text(report.read_text().replace("SF:src/app.js", "SF:src:app.js"))
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "src:app.js"),
    ) == (1, "uncovered changed lines: src:app.js:2\n", "")


def test_javascript_no_changed_lines(tmp_path):
    report = lcov(tmp_path)
    empty = tmp_path / "empty.patch"
    empty.write_text("")
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        empty,
    ) == (0, "no changed JavaScript lines to check\n", "")


def test_javascript_partial_branch_without_line_record_is_uncovered(tmp_path):
    report = lcov(tmp_path)
    report.write_text(
        "TN:\nSF:src/app.js\nBRDA:2,0,0,1\nBRDA:2,0,1,0\nBRF:2\nBRH:1\nend_of_record\n"
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "src/app.js"),
    ) == (1, "uncovered changed lines: src/app.js:2\n", "")
    assert "BRDA:2,0,1,0\n" in report.read_text()


def test_javascript_complete_branch_remains_covered(tmp_path):
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        lcov(tmp_path),
        "--diff-file",
        patch(tmp_path, "src/app.js"),
    ) == (0, "all changed lines covered\n", "")


def test_javascript_partial_branch_preserves_checksum(tmp_path):
    report = lcov(tmp_path, hits=1, branches=(1, 0))
    report.write_text(report.read_text().replace("DA:2,1\n", "DA:2,1,checksum\n"))
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "src/app.js"),
    ) == (1, "uncovered changed lines: src/app.js:2\n", "")
    assert "DA:2,1,checksum\n" in report.read_text()
    assert "BRDA:2,0,1,0\n" in report.read_text()
    assert invoke(
        "floor", "--kind", "javascript", "--report", report, "--head-floor", "100"
    ) == (1, "coverage 50.0% is below floor 100%\n", "")


def test_javascript_complete_branch_without_line_record_stays_covered(tmp_path):
    report = lcov(tmp_path)
    report.write_text(
        "TN:\nSF:src/app.js\nBRDA:2,0,0,1\nBRDA:2,0,1,1\nBRF:2\nBRH:2\nend_of_record\n"
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "src/app.js"),
    ) == (0, "all changed lines covered\n", "")
    assert "DA:2,0\n" not in report.read_text()


def test_coverage_gutters_nested_jacoco_paths_are_exact(tmp_path):
    report = jacoco(tmp_path, covered=0, missed=1, package="scripts/lib")
    report.write_text(report.read_text().replace('name="health.ps1"', 'name="b.ps1"'))
    assert invoke(
        "changed-lines",
        "--kind",
        "powershell",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "scripts/lib/b.ps1"),
        "--source-roots-json",
        '["scripts"]',
    ) == (1, "uncovered changed lines: scripts/lib/b.ps1:2\n", "")
    assert ET.parse(report).find(".//package").attrib["name"] == "scripts/lib"


@pytest.mark.parametrize(
    ("kind", "filename", "source_arg", "excluded"),
    [
        (
            "javascript",
            "src/app.js",
            ("--source-roots-json", '["src"]'),
            "stryker.config.mjs",
        ),
        (
            "javascript",
            "site/js/app.js",
            ("--source-roots-json", '["site/js/app.js"]'),
            "site/js/altcha.js",
        ),
        (
            "shell",
            "scripts/task.sh",
            ("--source-roots-json", '["scripts"]'),
            "vendor/task.sh",
        ),
        (
            "powershell",
            "scripts/health.ps1",
            ("--source-roots-json", '["scripts"]'),
            "tests/Health.Tests.ps1",
        ),
    ],
)
def test_changed_lines_skip_outside_declared_sources(
    tmp_path, kind, filename, source_arg, excluded
):
    report = {"javascript": lcov, "shell": cobertura, "powershell": jacoco}[kind](
        tmp_path
    )
    if filename == "site/js/app.js":
        report.write_text(
            report.read_text().replace("SF:src/app.js", "SF:site/js/app.js")
        )
    first = patch(tmp_path, filename).read_text()
    second = patch(tmp_path, excluded).read_text()
    combined = tmp_path / "combined.patch"
    combined.write_text(first + second)
    assert invoke(
        "changed-lines",
        "--kind",
        kind,
        "--report",
        report,
        "--diff-file",
        combined,
        *source_arg,
    ) == (
        0,
        f"all changed lines covered; skipped changed source outside declared paths: {excluded}\n",
        "",
    )


def test_changed_lines_skip_colocated_javascript_test(tmp_path):
    source = patch(tmp_path, "src/app.js").read_text()
    test = patch(tmp_path, "src/app.test.js").read_text()
    combined = tmp_path / "combined.patch"
    combined.write_text(source + test)
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        lcov(tmp_path),
        "--diff-file",
        combined,
        "--source-roots-json",
        '["src"]',
    ) == (
        0,
        "all changed lines covered; skipped changed source outside declared paths: src/app.test.js\n",
        "",
    )


def test_lcov_absolute_path_is_normalized_in_report(tmp_path):
    coverage = lcov(tmp_path, hits=0)
    coverage.write_text(
        coverage.read_text().replace("SF:src/app.js", f"SF:{Path.cwd() / 'src/app.js'}")
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "javascript",
        "--report",
        coverage,
        "--diff-file",
        patch(tmp_path, "src/app.js"),
        "--source-roots-json",
        '["src"]',
    ) == (1, "uncovered changed lines: src/app.js:2\n", "")
    assert [
        row for row in coverage.read_text().splitlines() if row.startswith("SF:")
    ] == ["SF:src/app.js"]


def test_jacoco_prefixed_path_is_normalized_in_report(tmp_path):
    coverage = jacoco(tmp_path, covered=0, missed=1, package="project/src")
    assert invoke(
        "changed-lines",
        "--kind",
        "powershell",
        "--report",
        coverage,
        "--diff-file",
        patch(tmp_path, "project/src/health.ps1"),
        "--source-roots-json",
        '["project/src"]',
    ) == (1, "uncovered changed lines: project/src/health.ps1:2\n", "")
    assert ET.parse(coverage).find(".//package").attrib["name"] == "project/src"


def test_stryker_no_coverage_status_fails(tmp_path):
    assert invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        stryker(tmp_path, {0: "NoCoverage"}),
        "--survivors-file",
        tmp_path / "missing-survivors.yml",
        "--selected-file",
        "src/app.js",
    ) == (
        1,
        "mutant ran without tests: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
        "",
    )


@pytest.mark.parametrize(
    ("hits", "expected"),
    [
        (1, (0, "all changed lines covered\n", "")),
        (0, (1, "uncovered changed lines: scripts/task.sh:2\n", "")),
    ],
)
def test_shell_changed_lines(tmp_path, hits, expected):
    assert (
        invoke(
            "changed-lines",
            "--kind",
            "shell",
            "--report",
            cobertura(tmp_path, hits),
            "--diff-file",
            patch(tmp_path, "scripts/task.sh"),
        )
        == expected
    )


@pytest.mark.parametrize(
    ("kind", "report_factory", "message"),
    [
        ("shell", cobertura, "no changed shell lines to check\n"),
        ("powershell", "jacoco", "no changed PowerShell lines to check\n"),
    ],
)
def test_language_no_changed_lines(tmp_path, kind, report_factory, message):
    empty = tmp_path / "empty.patch"
    empty.write_text("")
    if report_factory == "jacoco":
        report_factory = jacoco
    assert invoke(
        "changed-lines",
        "--kind",
        kind,
        "--report",
        report_factory(tmp_path),
        "--diff-file",
        empty,
    ) == (0, message, "")


def test_kcov_absolute_source_path_names_uncovered_line(tmp_path):
    report = tmp_path / "coverage.xml"
    filename = Path.cwd() / "scripts/task.sh"
    report.write_text(
        f'<coverage line-rate="0.0"><packages><package><classes>'
        f'<class filename="{filename}"><lines><line number="2" hits="0"/>'
        "</lines></class></classes></package></packages></coverage>"
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "shell",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "scripts/task.sh"),
    ) == (1, "uncovered changed lines: scripts/task.sh:2\n", "")
    assert 'filename="scripts/task.sh"' in report.read_text()


@pytest.mark.parametrize(
    ("covered", "missed", "expected"),
    [
        (1, 0, (0, "all changed lines covered\n", "")),
        (0, 1, (1, "uncovered changed lines: scripts/health.ps1:2\n", "")),
    ],
)
def test_powershell_changed_lines(tmp_path, covered, missed, expected):
    assert (
        invoke(
            "changed-lines",
            "--kind",
            "powershell",
            "--report",
            jacoco(tmp_path, covered, missed),
            "--diff-file",
            patch(tmp_path, "scripts/health.ps1"),
        )
        == expected
    )


def test_powershell_zero_instructions_is_not_covered(tmp_path):
    assert invoke(
        "changed-lines",
        "--kind",
        "powershell",
        "--report",
        jacoco(tmp_path, covered=0, missed=0),
        "--diff-file",
        patch(tmp_path, "scripts/health.ps1"),
    ) == (1, "uncovered changed lines: scripts/health.ps1:2\n", "")


def test_pester_absolute_package_path_is_normalized(tmp_path):
    report = jacoco(
        tmp_path, covered=0, missed=1, package=str(Path.cwd() / "project/src")
    )
    assert invoke(
        "changed-lines",
        "--kind",
        "powershell",
        "--report",
        report,
        "--diff-file",
        patch(tmp_path, "project/src/health.ps1"),
        "--source-roots-json",
        '["project/src"]',
    ) == (1, "uncovered changed lines: project/src/health.ps1:2\n", "")
    assert ET.parse(report).find(".//package").attrib["name"] == "project/src"


@pytest.mark.parametrize(
    ("kind", "rate", "report_factory", "expected"),
    [
        ("javascript", "1.0", lcov, (0, "coverage 100.0% meets floor 80%\n", "")),
        ("shell", "0.8", cobertura, (0, "coverage 80.0% meets floor 80%\n", "")),
        ("powershell", None, jacoco, (1, "coverage 50.0% is below floor 80%\n", "")),
    ],
)
def test_language_floor(tmp_path, kind, rate, report_factory, expected):
    if kind == "javascript":
        report = report_factory(tmp_path)
    elif kind == "shell":
        report = report_factory(tmp_path, rate=rate)
    else:
        report = report_factory(tmp_path, covered=1, missed=1)
    assert (
        invoke("floor", "--kind", kind, "--report", report, "--head-floor", "80")
        == expected
    )


def test_pester_single_source_file_path_is_used_directly(tmp_path):
    assert invoke(
        "changed-lines",
        "--kind",
        "powershell",
        "--report",
        jacoco(tmp_path, covered=0, missed=1, package="src"),
        "--diff-file",
        patch(tmp_path, "src/health.ps1"),
        "--source-roots-json",
        '["src/health.ps1"]',
    ) == (1, "uncovered changed lines: src/health.ps1:2\n", "")


def test_powershell_source_root_excludes_changed_test_file(tmp_path):
    assert invoke(
        "changed-lines",
        "--kind",
        "powershell",
        "--report",
        jacoco(tmp_path),
        "--diff-file",
        patch(tmp_path, "tests/Health.Tests.ps1"),
        "--source-roots-json",
        '["scripts"]',
    ) == (
        0,
        "no changed PowerShell lines to check; skipped changed source outside declared paths: tests/Health.Tests.ps1\n",
        "",
    )


def test_powershell_floor_rejects_report_without_line_counter(tmp_path):
    report = tmp_path / "coverage.xml"
    report.write_text(
        '<report name="Pester"><counter type="METHOD" missed="0" covered="1"/></report>'
    )
    assert invoke(
        "floor", "--kind", "powershell", "--report", report, "--head-floor", "80"
    ) == (2, "configuration error: JaCoCo report has no LINE counter\n", "")


def test_powershell_floor_without_lines(tmp_path):
    assert invoke(
        "floor",
        "--kind",
        "powershell",
        "--report",
        jacoco(tmp_path, covered=0, missed=0),
        "--head-floor",
        "100",
    ) == (0, "coverage 100.0% meets floor 100%\n", "")


def stryker(tmp_path, survivors):
    path = tmp_path / "mutation.json"
    path.write_text(
        json.dumps(
            {
                "schemaVersion": "1",
                "files": {
                    "src/app.js": {
                        "language": "javascript",
                        "mutants": [
                            {
                                "id": str(number),
                                "mutatorName": "ArithmeticOperator",
                                "replacement": "a + b",
                                "status": status,
                                "location": {
                                    "start": {"line": 2, "column": 0},
                                    "end": {"line": 2, "column": 1},
                                },
                            }
                            for number, status in survivors.items()
                        ],
                    }
                },
            }
        )
    )
    return path


def explanations(tmp_path, content):
    path = tmp_path / ".mutation-survivors.yml"
    path.write_text(content)
    return path


@pytest.mark.parametrize(
    ("mutants", "entries", "expected"),
    [
        ({0: "Killed"}, "[]\n", (0, "mutation survivors accepted\n", "")),
        (
            {0: "Survived"},
            "[]\n",
            (
                1,
                "unexplained mutant: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
                "",
            ),
        ),
        (
            {0: "Survived"},
            "- mutant: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n  reason: Equivalent\n",
            (0, "mutation survivors accepted\n", ""),
        ),
        (
            {0: "Survived"},
            "- mutant: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n  reason: '   '\n",
            (
                1,
                "blank reason: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
                "",
            ),
        ),
        (
            {0: "Killed"},
            "- mutant: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n  reason: Equivalent\n",
            (
                1,
                "stale mutant: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
                "",
            ),
        ),
        (
            {0: "NoCoverage"},
            "- mutant: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n  reason: Equivalent\n",
            (
                1,
                "mutant ran without tests: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
                "",
            ),
        ),
        (
            {0: "Survived"},
            "- mutant: src/app.js#ArithmeticOperator@9:0-9:1~cb23f6635a581786\n  reason: Equivalent\n",
            (
                1,
                "stale mutant: src/app.js#ArithmeticOperator@9:0-9:1~cb23f6635a581786\n"
                "unexplained mutant: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
                "",
            ),
        ),
    ],
)
def test_stryker_survivors(tmp_path, mutants, entries, expected):
    assert (
        invoke(
            "survivors",
            "--format",
            "stryker",
            "--results",
            stryker(tmp_path, mutants),
            "--survivors-file",
            explanations(tmp_path, entries),
        )
        == expected
    )


TIMEOUT_FIXTURES = Path(__file__).parent / "fixtures" / "mutation-timeout"
ACCEPTED = (0, "mutation survivors accepted\n", "")
LOOP_BLOCK = "src/lib.js#BlockStatement@3:17-5:4~44136fa355b3678a"
LOOP_UPDATE = "src/lib.js#UpdateOperator@4:5-4:8~ed8688c690933851"
MEMO_SET = "src/lib.js#CallExpression@14:3-14:22~41b805ea7ac014e2"
MEMO_HAS = "src/lib.js#ConditionalExpression@12:7-12:18~fcbcf165908dd18a"
MEMO_HAS_KILLED = "src/lib.js#ConditionalExpression@12:7-12:18~b5bea41b6c623f7c"
TIMED_OUT_STRYKER = (LOOP_BLOCK, MEMO_SET, MEMO_HAS, LOOP_UPDATE)


def timeout_survivors(tmp_path, *names):
    return explanations(
        tmp_path,
        "".join(f"- mutant: {name}\n  reason: Equivalent\n" for name in names)
        or "[]\n",
    )


def timeout_stryker(tmp_path, report, *names):
    return invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        TIMEOUT_FIXTURES / report,
        "--survivors-file",
        timeout_survivors(tmp_path, *names),
    )


def test_stryker_timeout_fixture_keys_are_the_gates_keys():
    import hashlib

    keys = set()
    document = json.loads((TIMEOUT_FIXTURES / "stryker-tight.json").read_text())
    for mutant in document["files"]["src/lib.js"]["mutants"]:
        start, end = mutant["location"]["start"], mutant["location"]["end"]
        digest = hashlib.sha256(mutant["replacement"].encode()).hexdigest()[:16]
        keys.add(
            f"src/lib.js#{mutant['mutatorName']}@{start['line']}:{start['column']}"
            f"-{end['line']}:{end['column']}~{digest}"
        )
    assert {*TIMED_OUT_STRYKER, MEMO_HAS_KILLED} <= keys


def test_stryker_unexplained_timeouts_fail(tmp_path):
    assert timeout_stryker(tmp_path, "stryker-tight.json") == (
        1,
        "unexplained timeout: " + ", ".join(TIMED_OUT_STRYKER) + "\n",
        "",
    )


def test_stryker_explained_timeouts_are_valid(tmp_path):
    assert (
        timeout_stryker(tmp_path, "stryker-tight.json", *TIMED_OUT_STRYKER)
        == ACCEPTED
    )


def test_stryker_one_unexplained_timeout_in_the_middle_is_named(tmp_path):
    assert timeout_stryker(
        tmp_path, "stryker-tight.json", MEMO_HAS, LOOP_BLOCK, LOOP_UPDATE
    ) == (1, f"unexplained timeout: {MEMO_SET}\n", "")


def test_stryker_explanations_still_accept_the_run_where_the_mutants_survived(
    tmp_path,
):
    assert (
        timeout_stryker(tmp_path, "stryker-generous.json", MEMO_SET, MEMO_HAS)
        == ACCEPTED
    )


def test_stryker_unexplained_survivors_are_reported_before_timeouts(tmp_path):
    assert timeout_stryker(tmp_path, "stryker-merged.json") == (
        1,
        f"unexplained mutant: {MEMO_SET}, {MEMO_HAS}\n"
        f"unexplained timeout: {LOOP_BLOCK}, {LOOP_UPDATE}\n",
        "",
    )


def test_stryker_timeouts_are_reported_once_survivors_are_explained(tmp_path):
    assert timeout_stryker(tmp_path, "stryker-merged.json", MEMO_SET, MEMO_HAS) == (
        1,
        f"unexplained timeout: {LOOP_BLOCK}, {LOOP_UPDATE}\n",
        "",
    )


def test_stryker_explained_killed_mutant_is_still_stale_beside_timeouts(tmp_path):
    assert timeout_stryker(
        tmp_path, "stryker-tight.json", MEMO_HAS_KILLED, *TIMED_OUT_STRYKER
    ) == (1, f"stale mutant: {MEMO_HAS_KILLED}\n", "")


def test_stryker_gate_ignores_the_mutmut_version(tmp_path, monkeypatch):
    monkeypatch.setattr("importlib.metadata.version", lambda name: "3.9.0")
    assert (
        timeout_stryker(tmp_path, "stryker-generous.json", MEMO_SET, MEMO_HAS)
        == ACCEPTED
    )


def test_stryker_scope_preserves_unchanged_file_explanations(tmp_path):
    assert invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        stryker(tmp_path, {0: "Survived"}),
        "--survivors-file",
        explanations(
            tmp_path,
            "- mutant: src/old.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n  reason: Unchanged file\n"
            "- mutant: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n  reason: Equivalent\n",
        ),
        "--selected-file",
        "src/app.js",
    ) == (
        1,
        "stale mutant: src/old.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
        "",
    )


def test_stryker_unselected_file_with_hash_in_name_is_stale(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "src" / "app#part.js"
    source.parent.mkdir()
    source.write_text("export const value = 1;\n")
    key = "src/app#part.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786"
    assert invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        stryker(tmp_path, {0: "Killed"}),
        "--survivors-file",
        explanations(tmp_path, f"- mutant: {key}\n  reason: Unchanged file\n"),
        "--selected-file",
        "src/app.js",
    ) == (1, f"stale mutant: {key}\n", "")


def test_explanation_for_existing_unselected_stryker_file_is_retained(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    old = tmp_path / "src" / "old.js"
    old.parent.mkdir()
    old.write_text("export const value = 1;\n")
    result = invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        stryker(tmp_path, {0: "Killed"}),
        "--survivors-file",
        explanations(
            tmp_path,
            "- mutant: src/old.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n  reason: Previously explained\n",
        ),
        "--selected-file",
        "src/app.js",
    )
    assert result == (0, "mutation survivors accepted\n", "")


def test_stryker_survivor_key_is_stable_across_file_sets(tmp_path):
    path = stryker(tmp_path, {7: "Survived"})
    first = invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        path,
        "--survivors-file",
        explanations(tmp_path, "[]\n"),
        "--selected-file",
        "src/app.js",
    )
    data = json.loads(path.read_text())
    data["files"]["src/other.js"] = {"language": "javascript", "mutants": []}
    data["files"]["src/app.js"]["mutants"][0]["id"] = "41"
    path.write_text(json.dumps(data))
    second = invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        path,
        "--survivors-file",
        explanations(tmp_path, "[]\n"),
        "--selected-file",
        "src/app.js",
    )
    expected = (
        1,
        "unexplained mutant: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
        "",
    )
    assert first == second == expected


def test_stryker_same_location_with_different_replacements_has_distinct_keys(tmp_path):
    path = stryker(tmp_path, {1: "Survived"})
    data = json.loads(path.read_text())
    other = dict(data["files"]["src/app.js"]["mutants"][0])
    other["id"] = "2"
    other["replacement"] = "a - b"
    data["files"]["src/app.js"]["mutants"].append(other)
    path.write_text(json.dumps(data))
    result = invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        path,
        "--survivors-file",
        explanations(tmp_path, "[]\n"),
    )
    assert result == (
        1,
        "unexplained mutant: src/app.js#ArithmeticOperator@2:0-2:1~5a079debdfff12da, "
        "src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
        "",
    )


def test_stryker_duplicate_stable_key_is_configuration_error(tmp_path):
    path = stryker(tmp_path, {1: "Survived"})
    data = json.loads(path.read_text())
    duplicate = dict(data["files"]["src/app.js"]["mutants"][0])
    duplicate["id"] = "2"
    data["files"]["src/app.js"]["mutants"].append(duplicate)
    path.write_text(json.dumps(data))
    assert invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        path,
        "--survivors-file",
        explanations(tmp_path, "[]\n"),
    ) == (
        2,
        "configuration error: duplicate Stryker survivor key: src/app.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
        "",
    )


def test_selected_stryker_file_without_results_fails(tmp_path):
    assert invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        stryker(tmp_path, {0: "Killed"}),
        "--survivors-file",
        explanations(tmp_path, "[]\n"),
        "--selected-file",
        "src/missing.js",
    ) == (1, "selected files have no mutation results: src/missing.js\n", "")


def test_each_selected_stryker_file_needs_results(tmp_path):
    assert invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        stryker(tmp_path, {0: "Killed"}),
        "--survivors-file",
        explanations(tmp_path, "[]\n"),
        "--selected-file",
        "src/app.js",
        "--selected-file",
        "src/missing.js",
    ) == (1, "selected files have no mutation results: src/missing.js\n", "")


def test_stryker_unselected_file_survivor_is_out_of_scope(tmp_path):
    path = stryker(tmp_path, {0: "Killed"})
    data = json.loads(path.read_text())
    data["files"]["src/other.js"] = {
        "language": "javascript",
        "mutants": [
            {
                **data["files"]["src/app.js"]["mutants"][0],
                "id": "1",
                "status": "Survived",
            }
        ],
    }
    path.write_text(json.dumps(data))
    assert invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        path,
        "--survivors-file",
        explanations(tmp_path, "[]\n"),
        "--selected-file",
        "src/app.js",
    ) == (
        0,
        "mutation survivors accepted\n",
        "",
    )


def test_stryker_blank_reason_outside_scope_fails(tmp_path):
    assert invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        stryker(tmp_path, {0: "Killed"}),
        "--survivors-file",
        explanations(
            tmp_path,
            "- mutant: src/old.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n  reason: '  '\n",
        ),
        "--selected-file",
        "src/app.js",
    ) == (
        1,
        "blank reason: src/old.js#ArithmeticOperator@2:0-2:1~cb23f6635a581786\n",
        "",
    )


KEY_S = "src/a.ts#EqualityOperator@1:1-1:2~c10987bd7cf853f6"
NAME_M = "pkg.f.x__mutmut_1"
BOTH_MARKERS = "src/a__mutmut_1.js#EqualityOperator@1:1-1:2~abc"
ACCEPTED = (0, "mutation survivors accepted\n", "")


def key_kind_gate(tmp_path, gate, entries):
    """Run one survivors gate with exactly one surviving mutant of its own kind."""
    if gate == "stryker":
        results = tmp_path / "mutation.json"
        results.write_text(
            json.dumps(
                {
                    "schemaVersion": "1",
                    "files": {
                        "src/a.ts": {
                            "language": "typescript",
                            "mutants": [
                                {
                                    "id": "0",
                                    "mutatorName": "EqualityOperator",
                                    "replacement": "!=",
                                    "status": "Survived",
                                    "location": {
                                        "start": {"line": 1, "column": 1},
                                        "end": {"line": 1, "column": 2},
                                    },
                                }
                            ],
                        }
                    },
                }
            )
        )
    else:
        results = tmp_path / "results"
        results.mkdir()
        (results / "f.py.meta").write_text(
            json.dumps({"exit_code_by_key": {NAME_M: 0}})
        )
    survivors = explanations(
        tmp_path,
        "".join(f"- mutant: {name}\n  reason: {reason}\n" for name, reason in entries),
    )
    return invoke(
        "survivors",
        "--format",
        gate,
        "--results",
        results,
        "--survivors-file",
        survivors,
    )


@pytest.mark.parametrize("gate", ["stryker", "mutmut"])
def test_survivors_gate_skips_the_other_kind_of_key(tmp_path, gate):
    assert key_kind_gate(tmp_path, gate, [(KEY_S, "r"), (NAME_M, "r")]) == ACCEPTED


@pytest.mark.parametrize(
    ("gate", "own"), [("stryker", KEY_S), ("mutmut", NAME_M)]
)
def test_survivors_gate_keeps_a_name_of_neither_kind_stale(tmp_path, gate, own):
    assert key_kind_gate(tmp_path, gate, [(own, "r"), ("pkg.f.x", "r")]) == (
        1,
        "stale mutant: pkg.f.x\n",
        "",
    )


def test_survivors_mutmut_gate_treats_a_name_with_a_hash_as_a_stryker_key(tmp_path):
    assert (
        key_kind_gate(tmp_path, "mutmut", [(NAME_M, "r"), (BOTH_MARKERS, "r")])
        == ACCEPTED
    )


def test_survivors_stryker_gate_still_judges_a_stryker_key_with_a_mutmut_marker(
    tmp_path,
):
    assert key_kind_gate(tmp_path, "stryker", [(KEY_S, "r"), (BOTH_MARKERS, "r")]) == (
        1,
        f"stale mutant: {BOTH_MARKERS}\n",
        "",
    )


@pytest.mark.parametrize(
    ("gate", "own"), [("stryker", KEY_S), ("mutmut", NAME_M)]
)
def test_survivors_gate_judges_its_own_kind_as_before(tmp_path, gate, own):
    assert key_kind_gate(tmp_path, gate, [(own, "r")]) == ACCEPTED


@pytest.mark.parametrize(
    ("gate", "other", "survivor"),
    [("stryker", NAME_M, KEY_S), ("mutmut", KEY_S, NAME_M)],
)
def test_survivors_entry_of_the_other_kind_does_not_explain_a_survivor(
    tmp_path, gate, other, survivor
):
    assert key_kind_gate(tmp_path, gate, [(other, "r")]) == (
        1,
        f"unexplained mutant: {survivor}\n",
        "",
    )


@pytest.mark.parametrize("gate", ["stryker", "mutmut"])
def test_survivors_gate_ignores_tailscale_names_as_before(tmp_path, gate):
    own = KEY_S if gate == "stryker" else NAME_M
    other = NAME_M if gate == "stryker" else KEY_S
    entries = [(own, "r"), (other, "r"), ("tailscale:acl#x__mutmut_1", "r")]
    assert key_kind_gate(tmp_path, gate, entries) == ACCEPTED


@pytest.mark.parametrize("gate", ["stryker", "mutmut"])
def test_survivors_gate_keeps_a_blank_reason_on_a_tailscale_name(tmp_path, gate):
    own = KEY_S if gate == "stryker" else NAME_M
    assert key_kind_gate(
        tmp_path, gate, [(own, "r"), ("tailscale:acl#x__mutmut_1", "'   '")]
    ) == (1, "blank reason: tailscale:acl#x__mutmut_1\n", "")


@pytest.mark.parametrize(
    ("gate", "own", "other"), [("stryker", KEY_S, NAME_M), ("mutmut", NAME_M, KEY_S)]
)
def test_survivors_gate_skips_a_blank_reason_of_the_other_kind(
    tmp_path, gate, own, other
):
    assert key_kind_gate(tmp_path, gate, [(own, "r"), (other, "'   '")]) == ACCEPTED
