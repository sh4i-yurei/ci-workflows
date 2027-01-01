"""The line an update of the shared checks carries about a caller's stored results."""

import io
import json
import shutil
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from ci_workflows.checks import main

REAL = Path(__file__).parent / "fixtures" / "mutation-timeout" / "mutmut"
REST = "Coverage and the other languages show only in this pull request's own CI."
NONE_STORED = f"There are no stored mutation results to judge. {REST}\n"
ALL_PASS = f"Nothing in the stored mutation results turns red. {REST}\n"
NOT_JUDGED = f"Some stored mutation results could not be judged. {REST}\n"
TURNS_RED = (
    "These functions will need a test or an explanation the next time they change: "
)
TIMEOUTS = ("pkg.loop.x_count_to__mutmut_4", "pkg.loop.x_count_to__mutmut_5")


def preview(runs):
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            code = main(["preview", "--runs", str(runs)])
        except SystemExit as stopped:
            code = stopped.code
    return code, stdout.getvalue(), stderr.getvalue()


def stored_run(runs, name, explained=(), statuses=None):
    """Lay out one stored run: real results of a loop, or the statuses given."""
    run = runs / name
    module = run / "tree/pkg/loop.py"
    module.parent.mkdir(parents=True)
    module.write_text("def count_to(n):\n    return n\n")
    (run / "tree/pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["pkg"]\n')
    (run / "tree/.mutation-survivors.yml").write_text(
        json.dumps(
            [{"mutant": name, "reason": "No test sees it."} for name in explained]
        )
    )
    meta = run / "shards/0/pkg/loop.py.meta"
    if statuses is None:
        shutil.copytree(REAL, run / "shards/0")
        meta.with_name("loop.py.meta.txt").rename(meta)
    else:
        meta.parent.mkdir(parents=True)
        meta.write_text(json.dumps({"exit_code_by_key": statuses}))
    names = json.loads(meta.read_text())["exit_code_by_key"]
    functions = sorted({name.partition("__mutmut_")[0] for name in names})
    (run / "plan.json").write_text(
        json.dumps({"functions": functions, "shards": [sorted(names)]})
    )
    return run


def test_no_stored_run(tmp_path):
    (tmp_path / "notes.txt").write_text("not a run")
    assert preview(tmp_path) == (0, NONE_STORED, "")


def test_the_folder_has_to_be_named(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["preview"])
    assert stopped.value.code == 2
    assert "the following arguments are required: --runs" in capsys.readouterr().err


def test_missing_folder_is_a_configuration_error(tmp_path):
    runs = tmp_path / "gone"
    assert preview(runs) == (
        2,
        "",
        f"configuration error: stored runs not found: {runs}\n",
    )


def test_explained_mutants_turn_nothing_red(tmp_path):
    stored_run(tmp_path, "1", explained=TIMEOUTS)
    stored_run(tmp_path, "2", explained=TIMEOUTS)
    assert preview(tmp_path) == (0, ALL_PASS, "")


def test_unexplained_mutants_name_their_function_once(tmp_path):
    stored_run(tmp_path, "1", explained=TIMEOUTS)
    stored_run(tmp_path, "2")
    stored_run(tmp_path, "3", explained=TIMEOUTS)
    assert preview(tmp_path) == (0, f"{TURNS_RED}`pkg.loop.count_to`. {REST}\n", "")


def test_functions_of_every_run_are_named_in_order(tmp_path):
    stored_run(tmp_path, "1", statuses={"pkg.loop.x_last__mutmut_1": 0})
    stored_run(tmp_path, "2", statuses={"pkg.loop.xǁLoopǁfirst__mutmut_12": 0})
    assert preview(tmp_path) == (
        0,
        f"{TURNS_RED}`pkg.loop.Loop.first`, `pkg.loop.last`. {REST}\n",
        "",
    )


@pytest.mark.parametrize("count,more", [(10, ""), (12, ", and 2 more")])
def test_at_most_ten_functions_are_named(tmp_path, count, more):
    names = [f"f{number:02}" for number in range(count)]
    stored_run(tmp_path, "1", statuses={f"pkg.loop.x_{n}__mutmut_1": 0 for n in names})
    shown = ", ".join(f"`pkg.loop.{name}`" for name in names[:10])
    assert preview(tmp_path) == (0, f"{TURNS_RED}{shown}{more}. {REST}\n", "")


def test_a_name_that_is_not_plain_is_only_counted(tmp_path):
    stored_run(
        tmp_path,
        "1",
        statuses={"pkg.loop.x_größe__mutmut_1": 0, "pkg.loop.x_size__mutmut_1": 0},
    )
    assert preview(tmp_path) == (
        0,
        f"{TURNS_RED}`pkg.loop.size`, and 1 more. {REST}\n",
        "",
    )


def test_hyphenated_modules_and_folders_keep_whole_function_names(tmp_path):
    stored_run(
        tmp_path,
        "1",
        statuses={
            "hooks.research-log.x_main__mutmut_1": 0,
            "hooks.research-gate.x_main__mutmut_1": 0,
            "skills.tools-on-demand.hooks.rewrite.x_run__mutmut_1": 0,
        },
    )
    assert preview(tmp_path) == (
        0,
        f"{TURNS_RED}`hooks.research-gate.main`, `hooks.research-log.main`, "
        f"`skills.tools-on-demand.hooks.rewrite.run`. {REST}\n",
        "",
    )


def test_results_that_are_missing_are_not_judged(tmp_path):
    shutil.rmtree(stored_run(tmp_path, "1") / "shards")
    stored_run(tmp_path, "2", explained=TIMEOUTS)
    assert preview(tmp_path) == (0, NOT_JUDGED, "")


def test_a_failure_that_names_no_mutant_is_not_judged(tmp_path):
    run = stored_run(tmp_path, "1", explained=TIMEOUTS)
    plan = json.loads((run / "plan.json").read_text())
    plan["functions"].append("pkg.loop.x_never_run")
    (run / "plan.json").write_text(json.dumps(plan))
    assert preview(tmp_path) == (0, NOT_JUDGED, "")


def test_red_functions_and_an_unjudged_run_are_both_said(tmp_path):
    (stored_run(tmp_path, "1") / "plan.json").unlink()
    stored_run(tmp_path, "2")
    assert preview(tmp_path) == (
        0,
        f"{TURNS_RED}`pkg.loop.count_to`. {NOT_JUDGED}",
        "",
    )


def test_code_in_the_judged_files_is_not_run(tmp_path):
    run = stored_run(tmp_path, "1", explained=TIMEOUTS)
    (run / "tree/yaml.py").write_text("raise SystemExit(9)\n")
    assert preview(tmp_path) == (0, ALL_PASS, "")


@pytest.mark.parametrize(
    "error", [subprocess.TimeoutExpired("python", 300), OSError("no such program")]
)
def test_a_check_that_hangs_or_cannot_start_is_not_judged(tmp_path, monkeypatch, error):
    stored_run(tmp_path, "1", explained=TIMEOUTS)
    limits = []

    def run(command, **options):
        limits.append(options["timeout"])
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    assert preview(tmp_path) == (0, NOT_JUDGED, "")
    assert limits == [300]


def test_runs_can_be_named_from_another_folder(tmp_path, monkeypatch):
    stored_run(tmp_path / "runs", "1", explained=TIMEOUTS)
    monkeypatch.chdir(tmp_path)
    assert preview("runs") == (0, ALL_PASS, "")
