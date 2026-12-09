"""Public behaviour of Stryker shard planning, merging and the merged survivors gate."""

import io
import json
import shutil
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

from ci_workflows.checks import main

FIXTURE = Path(__file__).parent / "fixtures" / "javascript" / "stryker-shards"
MATH_KEY_ONE = "src/math.ts#EqualityOperator@6:7-6:18~1eba0e75e2ba60a9"
MATH_KEY_TWO = "src/math.ts#EqualityOperator@7:7-7:19~beb4f0c69b5c062a"
FIRST_MATH_KEY = "src/math.ts#ConditionalExpression@6:7-6:18~fcbcf165908dd18a"
UNEXPLAINED = f"unexplained mutant: {MATH_KEY_ONE}, {MATH_KEY_TWO}\n"
EXPLAINED = (
    f"- mutant: {MATH_KEY_ONE}\n  reason: the boundary is not observable\n"
    f"- mutant: {MATH_KEY_TWO}\n  reason: the boundary is not observable\n"
)
MERGE_LINE = "merged 3 shards: 14 mutants; no mutants in src/types.ts\n"


def invoke(*args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main([*map(str, args)])
    return SimpleNamespace(
        returncode=code, stdout=stdout.getvalue(), stderr=stderr.getvalue()
    )


def shards_copy(tmp_path):
    destination = tmp_path / "shards"
    shutil.copytree(FIXTURE, destination)
    return destination / "plan.json", destination


def report(shards, number):
    return json.loads((shards / str(number) / "mutation.json").read_text())


def write_report(shards, number, document):
    folder = shards / str(number)
    folder.mkdir(exist_ok=True)
    (folder / "mutation.json").write_text(json.dumps(document))


def write_plan(path, document):
    path.write_text(json.dumps(document))
    return path


def merge(plan, shards, into):
    return invoke("stryker-merge", "--into", into, "--plan", plan, "--shards", shards)


def checks(
    plan,
    shards,
    survivors,
    *,
    tests="success",
    job_plan="success",
    mutate="success",
    extra=(),
):
    return invoke(
        "mutation-checks",
        "--format",
        "stryker",
        "--tests",
        tests,
        "--plan",
        job_plan,
        "--mutate",
        mutate,
        "--plan-file",
        plan,
        "--shards",
        shards,
        "--survivors-file",
        survivors,
        *extra,
    )


def survivors_file(tmp_path, text):
    path = tmp_path / "survivors.yml"
    path.write_text(text)
    return path


@pytest.fixture
def sources(tmp_path, monkeypatch):
    for name in ("src/math.ts", "src/text.ts"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("export const x = 1;\n")
    monkeypatch.chdir(tmp_path)
    return tmp_path


# stryker-plan


def test_plan_prints_one_shard_per_file_in_the_order_given(sources):
    result = invoke("stryker-plan", "--file", "src/math.ts", "--file", "src/text.ts")
    assert result.returncode == 0
    assert result.stdout == (
        '{"files":["src/math.ts","src/text.ts"],'
        '"shards":[["src/math.ts"],["src/text.ts"]]}\n'
    )
    assert result.stderr == ""
    reversed_order = invoke(
        "stryker-plan", "--file", "src/text.ts", "--file", "src/math.ts"
    )
    assert reversed_order.stdout == (
        '{"files":["src/text.ts","src/math.ts"],'
        '"shards":[["src/text.ts"],["src/math.ts"]]}\n'
    )


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("src/a,b.ts", "Stryker source path contains a comma: src/a,b.ts"),
        ("src/missing.ts", "source not found: src/missing.ts"),
        ("src/missing,x.ts", "Stryker source path contains a comma: src/missing,x.ts"),
    ],
)
def test_plan_refuses_a_bad_path(sources, name, message):
    (sources / "src" / "a,b.ts").write_text("x\n")
    result = invoke("stryker-plan", "--file", name)
    assert result.returncode == 2
    assert result.stderr == f"configuration error: {message}\n"
    assert result.stdout == ""


def test_plan_refuses_a_file_given_twice(sources):
    result = invoke("stryker-plan", "--file", "src/math.ts", "--file", "src/math.ts")
    assert result.returncode == 2
    assert result.stderr == "configuration error: file given twice: src/math.ts\n"
    assert result.stdout == ""


def test_plan_checks_each_file_in_order(sources):
    result = invoke(
        "stryker-plan",
        "--file",
        "src/math.ts",
        "--file",
        "src/missing.ts",
        "--file",
        "src/math.ts",
    )
    assert result.stderr == "configuration error: source not found: src/missing.ts\n"
    result = invoke(
        "stryker-plan",
        "--file",
        "src/math.ts",
        "--file",
        "src/math.ts",
        "--file",
        "src/missing.ts",
    )
    assert result.stderr == "configuration error: file given twice: src/math.ts\n"


def test_plan_accepts_256_files_and_refuses_257(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    names = [f"f{index}.ts" for index in range(257)]
    for name in names:
        (tmp_path / name).write_text("x\n")
    arguments = (
        lambda count: [  # noqa: E731
            item for name in names[:count] for item in ("--file", name)
        ]
    )
    accepted = invoke("stryker-plan", *arguments(256))
    assert accepted.returncode == 0
    document = json.loads(accepted.stdout)
    assert document["files"] == names[:256]
    assert document["shards"] == [[name] for name in names[:256]]
    refused = invoke("stryker-plan", *arguments(257))
    assert refused.returncode == 2
    assert refused.stderr == (
        "configuration error: 257 files need 257 shards, "
        "more than the 256 jobs GitHub runs from one matrix\n"
    )
    assert refused.stdout == ""


def test_plan_takes_a_directory_for_a_missing_file(sources):
    (sources / "src" / "folder").mkdir()
    result = invoke("stryker-plan", "--file", "src/folder")
    assert result.stderr == "configuration error: source not found: src/folder\n"


def test_commands_require_their_options(capsys, tmp_path):
    with pytest.raises(SystemExit) as raised:
        main(["stryker-plan"])
    assert raised.value.code == 2
    assert "the following arguments are required: --file" in capsys.readouterr().err
    options = {"--into": "a", "--plan": "b", "--shards": "c"}
    for left_out in options:
        arguments = [
            item
            for name, value in options.items()
            if name != left_out
            for item in (name, value)
        ]
        with pytest.raises(SystemExit) as raised:
            main(["stryker-merge", *arguments])
        assert raised.value.code == 2
        assert (
            f"the following arguments are required: {left_out}"
            in capsys.readouterr().err
        )


# stryker-merge


def test_merge_combines_the_fixture_by_file(tmp_path):
    plan, shards = shards_copy(tmp_path)
    into = tmp_path / "merged.json"
    result = merge(plan, shards, into)
    assert (result.returncode, result.stdout, result.stderr) == (0, MERGE_LINE, "")
    merged = json.loads(into.read_text())
    zero, one = report(shards, 0), report(shards, 1)
    assert list(merged["files"]) == ["src/math.ts", "src/text.ts"]
    assert merged["files"]["src/math.ts"] == zero["files"]["src/math.ts"]
    assert merged["files"]["src/text.ts"] == one["files"]["src/text.ts"]
    assert merged["schemaVersion"] == zero["schemaVersion"]
    assert merged["thresholds"] == zero["thresholds"]
    assert list(merged) == ["schemaVersion", "thresholds", "files"]
    assert into.read_text() == json.dumps(merged)
    gate = invoke(
        "survivors",
        "--format",
        "stryker",
        "--results",
        into,
        "--survivors-file",
        survivors_file(tmp_path, "[]\n"),
        "--selected-file",
        "src/math.ts",
        "--selected-file",
        "src/text.ts",
    )
    assert (gate.returncode, gate.stdout) == (1, UNEXPLAINED)


def test_merge_does_not_key_mutants_on_their_ids(tmp_path):
    plan, shards = shards_copy(tmp_path)
    ids = [
        [m["id"] for f in report(shards, n)["files"].values() for m in f["mutants"]]
        for n in (0, 1)
    ]
    assert "0" in ids[0] and "0" in ids[1]
    assert merge(plan, shards, tmp_path / "merged.json").returncode == 0


def test_merge_creates_missing_parent_folders(tmp_path):
    plan, shards = shards_copy(tmp_path)
    into = tmp_path / "out" / "merged.json"
    assert merge(plan, shards, into).returncode == 0
    assert into.is_file()


def test_merge_writes_only_shard_zeros_schema_and_thresholds(tmp_path):
    plan, shards = shards_copy(tmp_path)
    other = report(shards, 1)
    other["thresholds"] = {"high": 90, "low": 70, "break": 50}
    other["schemaVersion"] = "2.0"
    write_report(shards, 1, other)
    into = tmp_path / "merged.json"
    assert merge(plan, shards, into).returncode == 0
    merged = json.loads(into.read_text())
    assert merged["schemaVersion"] == "1.0"
    assert merged["thresholds"] == {"high": 80, "low": 60, "break": None}


def test_merge_accepts_null_schema_version_and_thresholds(tmp_path):
    plan, shards = shards_copy(tmp_path)
    zero = report(shards, 0)
    zero["schemaVersion"] = None
    zero["thresholds"] = None
    write_report(shards, 0, zero)
    into = tmp_path / "merged.json"
    assert merge(plan, shards, into).returncode == 0
    merged = json.loads(into.read_text())
    assert merged["schemaVersion"] is None and merged["thresholds"] is None


def test_merge_refuses_a_missing_shard_folder(tmp_path):
    plan, shards = shards_copy(tmp_path)
    shutil.rmtree(shards / "1")
    into = tmp_path / "merged.json"
    result = merge(plan, shards, into)
    assert result.returncode == 2
    assert result.stderr == (
        f"configuration error: shard results not found: {shards / '1'}\n"
    )
    assert not into.exists()


def test_merge_refuses_a_shard_folder_that_is_a_file(tmp_path):
    plan, shards = shards_copy(tmp_path)
    shutil.rmtree(shards / "1")
    (shards / "1").write_text("x")
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.stderr == (
        f"configuration error: shard results not found: {shards / '1'}\n"
    )


def test_merge_refuses_an_empty_shard_folder(tmp_path):
    plan, shards = shards_copy(tmp_path)
    (shards / "1" / "mutation.json").unlink()
    into = tmp_path / "merged.json"
    result = merge(plan, shards, into)
    assert result.returncode == 2
    assert result.stderr == (
        "configuration error: shard report not found: "
        f"{shards / '1' / 'mutation.json'}\n"
    )
    assert not into.exists()


def test_merge_refuses_a_report_holding_a_file_outside_its_shard(tmp_path):
    plan, shards = shards_copy(tmp_path)
    shutil.copy(shards / "0" / "mutation.json", shards / "1" / "mutation.json")
    into = tmp_path / "merged.json"
    result = merge(plan, shards, into)
    assert result.returncode == 2
    assert result.stderr == (
        "configuration error: shard 1 report holds a file outside its shard: "
        "src/math.ts\n"
    )
    assert not into.exists()


def test_merge_refuses_the_same_mutant_twice(tmp_path):
    plan, shards = shards_copy(tmp_path)
    write_plan(plan, {"files": ["src/math.ts"], "shards": [["src/math.ts"]] * 2})
    shutil.copy(shards / "0" / "mutation.json", shards / "1" / "mutation.json")
    into = tmp_path / "merged.json"
    result = merge(plan, shards, into)
    assert result.returncode == 2
    assert (
        result.stderr
        == f"configuration error: duplicate Stryker mutant: {FIRST_MATH_KEY}\n"
    )
    assert not into.exists()


def test_merge_joins_a_file_that_two_shards_both_report(tmp_path):
    plan, shards = shards_copy(tmp_path)
    write_plan(plan, {"files": ["src/math.ts"], "shards": [["src/math.ts"]] * 2})
    zero = report(shards, 0)
    first, second = (
        zero["files"]["src/math.ts"]["mutants"][:3],
        zero["files"]["src/math.ts"]["mutants"][3:],
    )
    zero["files"]["src/math.ts"]["mutants"] = first
    other = json.loads(json.dumps(zero))
    other["files"]["src/math.ts"]["mutants"] = second
    other["files"]["src/math.ts"]["source"] = "ignored"
    write_report(shards, 0, zero)
    write_report(shards, 1, other)
    into = tmp_path / "merged.json"
    result = merge(plan, shards, into)
    assert result.stdout == "merged 2 shards: 11 mutants\n"
    merged = json.loads(into.read_text())
    assert merged["files"]["src/math.ts"]["mutants"] == first + second
    assert (
        merged["files"]["src/math.ts"]["source"]
        == zero["files"]["src/math.ts"]["source"]
    )


def test_merge_refuses_an_existing_target_before_reading_anything(tmp_path):
    into = tmp_path / "merged.json"
    into.write_text("keep\n")
    result = merge(tmp_path / "no-plan.json", tmp_path / "no-shards", into)
    assert result.returncode == 2
    assert (
        result.stderr == f"configuration error: merge target already exists: {into}\n"
    )
    assert into.read_text() == "keep\n"


def test_merge_refuses_a_plan_that_is_not_a_plan(tmp_path):
    plan, shards = shards_copy(tmp_path)
    into = tmp_path / "merged.json"
    write_plan(plan, {"files": ["src/math.ts"]})
    result = merge(plan, shards, into)
    assert result.returncode == 2
    assert result.stderr == f"configuration error: not a stryker-plan output: {plan}\n"
    assert not into.exists()
    write_plan(plan, {"files": [], "shards": []})
    result = merge(plan, shards, into)
    assert result.returncode == 2
    assert result.stderr == "configuration error: the plan has no shards\n"
    assert not into.exists()


@pytest.mark.parametrize(
    "document",
    [
        [],
        "text",
        {"files": "src/math.ts", "shards": [["src/math.ts"]]},
        {"files": [1], "shards": [["src/math.ts"]]},
        {"files": ["src/math.ts"], "shards": "x"},
        {"files": ["src/math.ts"], "shards": ["src/math.ts"]},
        {"files": ["src/math.ts"], "shards": [[1]]},
        {"shards": [["src/math.ts"]]},
    ],
)
def test_merge_refuses_every_wrong_plan_shape(tmp_path, document):
    plan, shards = shards_copy(tmp_path)
    write_plan(plan, document)
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.returncode == 2
    assert result.stderr == f"configuration error: not a stryker-plan output: {plan}\n"


def test_merge_refuses_a_plan_that_is_not_json(tmp_path):
    plan, shards = shards_copy(tmp_path)
    plan.write_text("{")
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.returncode == 2
    assert result.stderr == f"configuration error: not a stryker-plan output: {plan}\n"


def test_merge_accepts_a_plan_whose_files_and_shards_disagree(tmp_path):
    plan, shards = shards_copy(tmp_path)
    write_plan(
        plan,
        {
            "files": ["src/math.ts", "src/types.ts", "src/other.ts"],
            "shards": [["src/math.ts", "src/extra.ts"], ["src/text.ts"]],
        },
    )
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.stdout == (
        "merged 2 shards: 14 mutants; no mutants in src/types.ts, src/other.ts\n"
    )


def test_merge_names_a_planned_file_with_an_empty_mutant_list(tmp_path):
    plan, shards = shards_copy(tmp_path)
    one = report(shards, 1)
    one["files"]["src/text.ts"]["mutants"] = []
    write_report(shards, 1, one)
    write_plan(
        plan,
        {
            "files": ["src/math.ts", "src/text.ts"],
            "shards": [["src/math.ts"], ["src/text.ts"]],
        },
    )
    into = tmp_path / "merged.json"
    result = merge(plan, shards, into)
    assert result.stdout == "merged 2 shards: 11 mutants; no mutants in src/text.ts\n"
    assert json.loads(into.read_text())["files"]["src/text.ts"]["mutants"] == []


def test_merge_names_a_file_that_is_listed_twice_once(tmp_path):
    plan, shards = shards_copy(tmp_path)
    write_plan(
        plan,
        {
            "files": ["src/types.ts", "src/math.ts", "src/types.ts"],
            "shards": [["src/math.ts"], ["src/text.ts"], ["src/types.ts"]],
        },
    )
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.stdout == MERGE_LINE


def test_merge_does_not_normalise_paths(tmp_path):
    plan, shards = shards_copy(tmp_path)
    write_plan(
        plan,
        {
            "files": ["./src/math.ts", "src/text.ts"],
            "shards": [["./src/math.ts"], ["src/text.ts"], []],
        },
    )
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.returncode == 2
    assert result.stderr == (
        "configuration error: shard 0 report holds a file outside its shard: "
        "src/math.ts\n"
    )


def test_merge_checks_the_report_shape_before_the_shards_files(tmp_path):
    plan, shards = shards_copy(tmp_path)
    one = report(shards, 1)
    one["files"] = {"src/other.ts": {"language": 1, "source": "x", "mutants": []}}
    write_report(shards, 1, one)
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.stderr.startswith("configuration error: not a Stryker report")


def test_merge_checks_the_shape_before_the_shards_files(tmp_path):
    plan, shards = shards_copy(tmp_path)
    one = report(shards, 1)
    one["files"]["src/other.ts"] = one["files"].pop("src/text.ts")
    write_report(shards, 1, one)
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.stderr == (
        "configuration error: shard 1 report holds a file outside its shard: "
        "src/other.ts\n"
    )


def not_stryker(path):
    return f"configuration error: not a Stryker report: {path}\n"


def mutate_report(change):
    def apply(document):
        change(document)
        return document

    return apply


def first_mutant(document):
    return document["files"]["src/math.ts"]["mutants"][0]


def first_file(document):
    return document["files"]["src/math.ts"]


BAD_REPORTS = {
    "files-only": lambda d: {"files": []},
    "not-an-object": lambda d: [],
    "no-schema-version": lambda d: d.pop("schemaVersion") and d,
    "no-thresholds": lambda d: d.pop("thresholds") and d,
    "files-not-an-object": lambda d: {**d, "files": []},
    "file-not-an-object": lambda d: {**d, "files": {"src/math.ts": []}},
    "language-not-a-string": lambda d: first_file(d).update(language=1) or d,
    "no-language": lambda d: first_file(d).pop("language") and d,
    "source-not-a-string": lambda d: first_file(d).update(source=1) or d,
    "no-source": lambda d: first_file(d).pop("source") and d,
    "mutants-not-a-list": lambda d: first_file(d).update(mutants={}) or d,
    "no-mutants": lambda d: first_file(d).pop("mutants") and d,
    "mutant-not-an-object": lambda d: first_file(d).update(mutants=[1]) or d,
    "mutator-not-a-string": lambda d: first_mutant(d).update(mutatorName=1) or d,
    "no-mutator": lambda d: first_mutant(d).pop("mutatorName") and d,
    "replacement-not-a-string": lambda d: first_mutant(d).update(replacement=1) or d,
    "no-replacement": lambda d: first_mutant(d).pop("replacement") and d,
    "status-not-a-string": lambda d: first_mutant(d).update(status=1) or d,
    "no-status": lambda d: first_mutant(d).pop("status") and d,
    "no-location": lambda d: first_mutant(d).pop("location") and d,
    "location-not-an-object": lambda d: first_mutant(d).update(location=[]) or d,
    "no-start": lambda d: first_mutant(d)["location"].pop("start") and d,
    "no-end": lambda d: first_mutant(d)["location"].pop("end") and d,
    "start-not-an-object": lambda d: first_mutant(d)["location"].update(start=[]) or d,
    "end-not-an-object": lambda d: first_mutant(d)["location"].update(end=6) or d,
    "line-is-a-string": lambda d: (
        first_mutant(d)["location"]["start"].update(line="6") or d
    ),
    "line-is-a-bool": lambda d: (
        first_mutant(d)["location"]["start"].update(line=True) or d
    ),
    "column-is-a-string": lambda d: (
        first_mutant(d)["location"]["end"].update(column="6") or d
    ),
    "column-is-a-bool": lambda d: (
        first_mutant(d)["location"]["end"].update(column=False) or d
    ),
    "column-is-a-float": lambda d: (
        first_mutant(d)["location"]["end"].update(column=1.5) or d
    ),
    "end-line-missing": lambda d: first_mutant(d)["location"]["end"].pop("line") and d,
    "start-column-missing": lambda d: (
        first_mutant(d)["location"]["start"].pop("column") and d
    ),
}


@pytest.mark.parametrize("name", BAD_REPORTS)
def test_merge_refuses_a_report_that_is_not_a_stryker_report(tmp_path, name):
    plan, shards = shards_copy(tmp_path)
    write_report(shards, 0, BAD_REPORTS[name](report(shards, 0)))
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.returncode == 2
    assert result.stderr == not_stryker(shards / "0" / "mutation.json")
    assert not (tmp_path / "merged.json").exists()


def test_merge_refuses_a_report_that_is_not_json(tmp_path):
    plan, shards = shards_copy(tmp_path)
    (shards / "0" / "mutation.json").write_text("{")
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.returncode == 2
    assert result.stderr == not_stryker(shards / "0" / "mutation.json")


def test_merge_leaves_mutant_ids_and_extra_keys_alone(tmp_path):
    plan, shards = shards_copy(tmp_path)
    zero = report(shards, 0)
    zero["extra"] = 1
    for mutant in zero["files"]["src/math.ts"]["mutants"]:
        mutant["extra"] = [1]
    del zero["files"]["src/math.ts"]["mutants"][0]["id"]
    write_report(shards, 0, zero)
    into = tmp_path / "merged.json"
    assert merge(plan, shards, into).returncode == 0
    merged = json.loads(into.read_text())
    assert merged["files"]["src/math.ts"] == zero["files"]["src/math.ts"]


def test_merge_refuses_a_shard_report_that_has_the_wrong_shape_in_a_later_shard(
    tmp_path,
):
    plan, shards = shards_copy(tmp_path)
    write_report(shards, 2, {"files": []})
    result = merge(plan, shards, tmp_path / "merged.json")
    assert result.stderr == not_stryker(shards / "2" / "mutation.json")


def test_merge_reads_the_shards_folder_as_given(tmp_path, monkeypatch):
    plan, shards = shards_copy(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = merge(plan, "shards/", "merged.json")
    assert result.returncode == 0
    refused = merge(plan, "shards", "again.json")
    assert refused.returncode == 0
    (shards / "1").rename(shards / "x")
    result = merge(plan, "shards/", "third.json")
    assert result.stderr == "configuration error: shard results not found: shards/1\n"


# mutation-checks --format stryker


def test_checks_merge_the_fixture_and_judge_its_survivors(tmp_path):
    plan, shards = shards_copy(tmp_path)
    accepted = checks(plan, shards, survivors_file(tmp_path, EXPLAINED))
    assert accepted.returncode == 0
    assert accepted.stdout == MERGE_LINE + "mutation survivors accepted\n"
    assert accepted.stderr == ""
    refused = checks(plan, shards, survivors_file(tmp_path, "[]\n"))
    assert refused.returncode == 1
    assert refused.stdout == MERGE_LINE + UNEXPLAINED


def test_checks_fail_an_unexplained_timeout_in_merged_shards(tmp_path):
    plan, shards = shards_copy(tmp_path)
    zero = report(shards, 0)
    for mutants in (f["mutants"] for f in zero["files"].values()):
        killed = next((m for m in mutants if m["status"] == "Killed"), None)
        if killed is not None:
            killed["status"] = "Timeout"
            break
    write_report(shards, 0, zero)
    result = checks(plan, shards, survivors_file(tmp_path, EXPLAINED))
    assert (result.returncode, result.stdout, result.stderr) == (
        1,
        MERGE_LINE + f"unexplained timeout: {FIRST_MATH_KEY}\n",
        "",
    )


def test_checks_skip_when_no_planned_file_has_a_mutant(tmp_path):
    plan, shards = shards_copy(tmp_path)
    write_plan(plan, {"files": ["src/types.ts"], "shards": [["src/types.ts"]]})
    shutil.copy(shards / "2" / "mutation.json", shards / "0" / "mutation.json")
    result = checks(plan, shards, survivors_file(tmp_path, "[]\n"))
    assert result.returncode == 0
    assert result.stdout == (
        "merged 1 shards: 0 mutants; no mutants in src/types.ts\n"
        "mutation skipped: the planned files have no mutants\n"
    )


def test_checks_select_only_files_that_have_mutants(tmp_path):
    plan, shards = shards_copy(tmp_path)
    one = report(shards, 1)
    one["files"]["src/text.ts"]["mutants"] = []
    write_report(shards, 1, one)
    write_plan(
        plan,
        {
            "files": ["src/math.ts", "src/text.ts"],
            "shards": [["src/math.ts"], ["src/text.ts"]],
        },
    )
    result = checks(plan, shards, survivors_file(tmp_path, EXPLAINED))
    assert result.returncode == 0
    assert result.stdout == (
        "merged 2 shards: 11 mutants; no mutants in src/text.ts\n"
        "mutation survivors accepted\n"
    )


def test_checks_judge_the_jobs_before_anything_else(tmp_path):
    plan, shards = shards_copy(tmp_path)
    survivors = survivors_file(tmp_path, "[]\n")
    failed = checks(plan, shards, survivors, tests="failure", job_plan="success")
    assert (failed.returncode, failed.stdout) == (1, "tests job ended failure\n")
    private = invoke(
        "mutation-checks",
        "--format",
        "stryker",
        "--tests",
        "success",
        "--plan",
        "skipped",
        "--mutate",
        "skipped",
        "--private",
    )
    assert (private.returncode, private.stdout) == (
        0,
        "mutation skipped in a private repository\n",
    )
    skipped = invoke(
        "mutation-checks",
        "--format",
        "stryker",
        "--tests",
        "success",
        "--plan",
        "success",
        "--mutate",
        "skipped",
        "--skipped",
        "no JavaScript or TypeScript source changed",
    )
    assert (skipped.returncode, skipped.stdout) == (
        0,
        "mutation skipped: no JavaScript or TypeScript source changed\n",
    )
    shards_failed = checks(plan, shards, survivors, mutate="failure")
    assert (shards_failed.returncode, shards_failed.stdout) == (
        1,
        "mutation shards ended failure\n",
    )


def test_checks_refuse_a_plan_with_no_shards_whatever_the_shards_job_did(tmp_path):
    plan, shards = shards_copy(tmp_path)
    write_plan(plan, {"files": [], "shards": []})
    survivors = survivors_file(tmp_path, "[]\n")
    for mutate in ("success", "skipped"):
        result = checks(plan, shards, survivors, mutate=mutate)
        assert result.returncode == 2
        assert result.stdout == "configuration error: the plan has no shards\n"


def test_checks_refuse_source_config_before_anything_else(tmp_path):
    plan, shards = shards_copy(tmp_path)
    result = checks(
        plan,
        shards,
        survivors_file(tmp_path, "[]\n"),
        tests="failure",
        extra=("--source-config", "pyproject.toml"),
    )
    assert result.returncode == 2
    assert result.stdout == (
        "configuration error: --source-config applies only to mutmut results\n"
    )


def test_checks_require_their_files_unless_mutation_was_skipped(tmp_path):
    plan, shards = shards_copy(tmp_path)
    for left_out in ("--plan-file", "--shards", "--survivors-file"):
        given = {
            "--plan-file": plan,
            "--shards": shards,
            "--survivors-file": survivors_file(tmp_path, "[]\n"),
        }
        del given[left_out]
        result = invoke(
            "mutation-checks",
            "--format",
            "stryker",
            "--tests",
            "success",
            "--plan",
            "success",
            "--mutate",
            "success",
            *[item for pair in given.items() for item in pair],
        )
        assert result.returncode == 2
        assert result.stdout == (
            "configuration error: --plan-file, --shards and --survivors-file "
            "are required unless mutation was skipped\n"
        )


def test_checks_report_a_missing_shard(tmp_path):
    plan, shards = shards_copy(tmp_path)
    shutil.rmtree(shards / "1")
    result = checks(plan, shards, survivors_file(tmp_path, "[]\n"))
    assert result.returncode == 2
    assert result.stdout == (
        f"configuration error: shard results not found: {shards / '1'}\n"
    )


def test_checks_report_a_plan_that_is_not_a_plan(tmp_path):
    plan, shards = shards_copy(tmp_path)
    survivors = survivors_file(tmp_path, "[]\n")
    for document in ({"files": ["src/math.ts"]}, [], {"files": [], "shards": [1]}):
        write_plan(plan, document)
        result = checks(plan, shards, survivors)
        assert result.returncode == 2
        assert (
            result.stdout == f"configuration error: not a stryker-plan output: {plan}\n"
        )
        assert result.stderr == ""


def test_checks_check_the_plan_before_reading_the_shards_job_result(tmp_path):
    plan, shards = shards_copy(tmp_path)
    write_plan(plan, {"files": ["src/math.ts"]})
    result = checks(plan, shards, survivors_file(tmp_path, "[]\n"), mutate="failure")
    assert result.stdout == f"configuration error: not a stryker-plan output: {plan}\n"


def test_checks_report_a_missing_plan_file_as_a_configuration_error(tmp_path):
    plan, shards = shards_copy(tmp_path)
    result = checks(tmp_path / "none.json", shards, survivors_file(tmp_path, "[]\n"))
    assert result.returncode == 2
    assert result.stdout.startswith("configuration error: ")
    assert "none.json" in result.stdout


def test_checks_refuse_a_format_that_is_not_known(capsys):
    with pytest.raises(SystemExit) as raised:
        main(
            [
                "mutation-checks",
                "--format",
                "jest",
                "--tests",
                "success",
                "--plan",
                "success",
                "--mutate",
                "success",
            ]
        )
    assert raised.value.code == 2
    assert "argument --format: invalid choice: 'jest'" in capsys.readouterr().err


def test_checks_default_to_mutmut_results(tmp_path):
    result = invoke(
        "mutation-checks",
        "--tests",
        "success",
        "--plan",
        "success",
        "--mutate",
        "success",
    )
    assert result.returncode == 2
    assert result.stdout == (
        "configuration error: --plan-file, --shards, --survivors-file and "
        "--source-config are required unless mutation was skipped\n"
    )


def test_checks_accept_an_explicit_mutmut_format():
    result = invoke(
        "mutation-checks", "--format", "mutmut",
        "--tests", "failure", "--plan", "success", "--mutate", "success",
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        1, "tests job ended failure\n", "",
    )


def test_checks_mutmut_format_requires_source_config(tmp_path):
    result = invoke(
        "mutation-checks",
        "--tests", "success", "--plan", "success", "--mutate", "success",
        "--plan-file", tmp_path / "plan.json",
        "--shards", tmp_path / "shards",
        "--survivors-file", tmp_path / "survivors.yml",
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "configuration error: --plan-file, --shards, --survivors-file and --source-config are required unless mutation was skipped\n",
        "",
    )


def test_checks_keep_an_explanation_for_an_existing_unplanned_file(tmp_path, monkeypatch):
    plan, shards = shards_copy(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "other.ts").write_text("export const y = 2;\n")
    monkeypatch.chdir(tmp_path)
    kept = (
        "- mutant: src/other.ts#EqualityOperator@1:1-1:2~0000000000000000\n"
        "  reason: explained in an earlier run of another file\n"
    )
    result = checks(plan, shards, survivors_file(tmp_path, EXPLAINED + kept))
    assert (result.returncode, result.stdout, result.stderr) == (
        0, MERGE_LINE + "mutation survivors accepted\n", "",
    )


def test_merge_creates_two_missing_parent_folders(tmp_path):
    plan, shards = shards_copy(tmp_path)
    into = tmp_path / "a" / "b" / "merged.json"
    result = merge(plan, shards, into)
    assert result.returncode == 0
    assert into.is_file()
