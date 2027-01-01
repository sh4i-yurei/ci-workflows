"""The workflow that opens updates of these shared checks in the repositories that call them."""

import base64
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml
from test_preview import ALL_PASS, TIMEOUTS, stored_run

ROOT = Path(__file__).resolve().parents[1]
CALLERS = [
    "claude-config",
    "codex-config",
    "jev-decision-layer",
    "keepbreathing-infra",
    "workflow-engine",
]


def present(name):
    path = ROOT / name
    assert path.is_file(), f"{name} is missing"
    return path


def workflow(name):
    path = present(f".github/workflows/{name}")
    return yaml.load(path.read_text(), Loader=yaml.BaseLoader)


def step(job, name):
    return next(step for step in job["steps"] if step["name"] == name)


def test_every_caller_is_updated_daily_and_by_hand():
    document = workflow("shared-updates.yml")
    assert set(document["on"]) == {"schedule", "workflow_dispatch"}
    assert len(document["on"]["schedule"]) == 1
    minute, hour, *days = document["on"]["schedule"][0]["cron"].split()
    assert (minute.isdigit(), hour.isdigit(), days) == (True, True, ["*", "*", "*"])
    job = document["jobs"]["update"]
    assert job["strategy"] == {
        "fail-fast": "false",
        "matrix": {"repository": CALLERS},
    }
    assert job["uses"] == "./.github/workflows/shared-update.yml"
    assert job["with"] == {"repository": "${{ matrix.repository }}"}
    assert job["secrets"] == "inherit"


def test_the_key_is_only_where_a_token_is_made():
    document = workflow("shared-update.yml")
    assert document["permissions"] == {"contents": "read"}
    jobs = document["jobs"]
    assert {name: job.get("environment") for name, job in jobs.items()} == {
        "fetch": "shared-ci-updates",
        "judge": None,
        "open": "shared-ci-updates",
    }
    with_key = [
        (name, step["name"])
        for name, job in jobs.items()
        for step in job["steps"]
        if "secrets." in json.dumps(step)
    ]
    assert with_key == [
        ("fetch", "Get a token that reads stored runs"),
        ("open", "Get a token for this repository only"),
    ]


def test_each_token_reaches_one_repository_with_the_rights_its_job_needs():
    jobs = workflow("shared-update.yml")["jobs"]
    rights = {}
    for job in ("fetch", "open"):
        token = next(s for s in jobs[job]["steps"] if s.get("id") == "token")
        assert token["with"]["repositories"] == "${{ inputs.repository }}"
        assert token["with"]["owner"] == "${{ github.repository_owner }}"
        rights[job] = {
            key.removeprefix("permission-"): value
            for key, value in token["with"].items()
            if key.startswith("permission-")
        }
    assert rights == {
        "fetch": {"actions": "read", "contents": "read"},
        "open": {
            "contents": "write",
            "workflows": "write",
            "pull-requests": "write",
            "statuses": "write",
        },
    }


def test_the_job_that_judges_and_the_job_that_opens_stay_apart():
    jobs = workflow("shared-update.yml")["jobs"]
    judge = json.dumps(jobs["judge"])
    assert "python -P -m ci_workflows preview" in judge
    assert "token" not in judge
    opened = json.dumps(jobs["open"])
    assert "pip install" not in opened
    assert "download-artifact" not in opened
    assert (jobs["judge"]["needs"], jobs["open"]["needs"]) == (
        "fetch",
        ["fetch", "judge"],
    )


def test_only_a_clear_no_keeps_an_update_from_opening():
    jobs = workflow("shared-update.yml")["jobs"]
    fetch = jobs["fetch"]
    assert fetch["outputs"] == {"needed": "${{ steps.needed.outputs.needed }}"}
    assert fetch["steps"][0]["with"] == {"fetch-depth": "0"}
    needed = "steps.needed.outputs.needed == 'true'"
    assert [s["name"] for s in fetch["steps"] if s.get("if") == needed] == [
        "Lay out stored runs",
        "Hand them to the judging job",
    ]
    assert jobs["judge"]["if"] == "needs.fetch.outputs.needed == 'true'"
    assert jobs["open"]["if"] == (
        "${{ !cancelled() && needs.fetch.outputs.needed != 'false' }}"
    )


def test_everything_from_outside_is_pinned():
    text = present(".github/workflows/shared-update.yml").read_text()
    names = re.findall(r"^ +uses: (\S+)", text, re.MULTILINE)
    assert names
    for name in names:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", name), name
    (image,) = re.findall(r"IMAGE: (\S+)", text)
    assert re.fullmatch(r"docker\.io/renovate/renovate@sha256:[0-9a-f]{64}", image)


def test_judging_writes_the_line_as_the_jobs_output(tmp_path):
    run = step(workflow("shared-update.yml")["jobs"]["judge"], "Judge them")["run"]
    (tmp_path / "runs").mkdir()
    (tmp_path / "stored").mkdir()
    with tarfile.open(tmp_path / "stored/runs.tgz", "w:gz") as archive:
        archive.add(tmp_path / "runs", "runs")
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", run],
        cwd=tmp_path,
        env=os.environ | {"GITHUB_OUTPUT": str(output), "PYTHONPATH": str(ROOT)},
        text=True,
        capture_output=True,
        check=False,
    )
    line = (
        "There are no stored mutation results to judge. Coverage and the other "
        "languages show only in this pull request's own CI.\n"
    )
    assert (result.returncode, result.stdout) == (0, line), result.stderr
    assert output.read_text() == "sentence=" + line


def test_opening_hands_renovate_its_settings_and_says_when_nothing_was_judged(tmp_path):
    opened = step(
        workflow("shared-update.yml")["jobs"]["open"], "Open or renew the update"
    )
    assert opened["env"]["SENTENCE"] == (
        "${{ needs.judge.outputs.sentence || "
        "'The stored mutation results could not be judged this time.' }}"
    )
    assert opened["env"]["REPOSITORY"] == (
        "${{ github.repository_owner }}/${{ inputs.repository }}"
    )
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    docker.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-c", opened["run"]],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "IMAGE": "renovate@sha256:1"},
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.splitlines() == [
        "run",
        "--rm",
        *("-e", "RENOVATE_TOKEN", "-e", "REPOSITORY", "-e", "SENTENCE"),
        *("-e", "RENOVATE_CONFIG_FILE=/settings/shared-updates.js"),
        *("-v", f"{tmp_path}/renovate:/settings:ro"),
        "renovate@sha256:1",
    ]


@pytest.fixture(scope="module")
def settings():
    program = (
        "console.log(JSON.stringify(require(process.argv[1]), "
        "(key, value) => value === undefined ? null : value))"
    )
    result = subprocess.run(
        ["node", "-e", program, str(present("renovate/shared-updates.js"))],
        env=os.environ | {"REPOSITORY": "owner/caller", "SENTENCE": "A line."},
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_renovate_only_opens_and_never_merges(settings):
    assert (settings["automerge"], settings["platformAutomerge"]) == (False, False)
    assert settings["repositories"] == ["owner/caller"]
    assert settings["requireConfig"] == "ignored"
    assert settings["onboarding"] is False
    assert settings["dependencyDashboard"] == {"enabled": False}
    assert settings["enabledManagers"] == ["custom.regex"]
    (rule,) = settings["packageRules"]
    assert rule["recreateWhen"] == "never"
    assert rule["prHeader"] == "A line."


def test_each_version_has_its_own_branch_with_one_slash(settings):
    (rule,) = settings["packageRules"]
    branch = settings["branchPrefix"] + rule["branchTopic"]
    assert branch == "agent/shared-ci-checks-{{newDigest}}"
    assert "groupName" not in rule


def test_the_reader_finds_every_pin_of_these_workflows(settings):
    (reader,) = settings["customManagers"]
    (pattern,) = reader["matchStrings"]
    pin = re.compile(pattern.replace("(?<", "(?P<"))
    old = "6c7363c6742cde2f534b80d88fab0e992641116e"
    shared = "uses: sh4i-yurei/ci-workflows/.github/workflows/"
    text = f"""
    {shared}python.yml@{old}
    {shared}tailscale.yml@{old} # main
    {shared}python-mutation.yml@{old}
    {shared}python.yml@main
    uses: someone/else/.github/workflows/python.yml@{old}
    uses: actions/checkout@{old}
    """
    assert [match["currentDigest"] for match in pin.finditer(text)] == [old] * 3
    assert reader["currentValueTemplate"] == "main"
    assert reader["managerFilePatterns"] == ["/^\\.github/workflows/ci\\.yml$/"]


class Gh:
    """A stand-in for gh that answers from files, with GitHub's own field names."""

    SCRIPT = """#!/usr/bin/env python3
import json, pathlib, subprocess, sys
root = pathlib.Path(__file__).parent / "answers"
args = sys.argv[1:]
if args[0] == "api":
    path, query = args[1].partition("?")[::2]
    source = root / path.replace("/", "_")
    if "--jq" in args:
        text = source.read_text()
        sys.exit(subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=text, text=True).returncode)
    sys.stdout.buffer.write(source.read_bytes())
else:
    assert args[:2] == ["run", "download"], args
    name = args[args.index("--name") + 1] if "--name" in args else args[args.index("--pattern") + 1]
    target = pathlib.Path(args[args.index("--dir") + 1])
    base = root / "artifacts" / args[2]
    for artifact in base.glob(name):
        where = target if "--name" in args else target / artifact.name
        for file in artifact.rglob("*"):
            if file.is_file():
                copy = where / file.relative_to(artifact)
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_bytes(file.read_bytes())
"""

    def __init__(self, folder):
        self.answers = folder / "answers"
        self.answers.mkdir(parents=True)
        self.runs = []
        program = folder / "gh"
        program.write_text(self.SCRIPT)
        program.chmod(0o755)
        self.path = folder

    def run(self, number, head="o/r", artifacts=("plan", "shard.0", "shard.1"), old=()):
        sha = f"{number:040x}"
        self.runs.append(
            {
                "id": number,
                "head_sha": sha,
                "head_repository": {"full_name": head},
                "repository": {"full_name": "o/r"},
            }
        )
        names = [f"mutation.python.{name}" for name in artifacts]
        listed = [{"name": n, "expired": n.rpartition(".")[2] in old} for n in names]
        (self.answers / f"repos_o_r_actions_runs_{number}_artifacts").write_text(
            json.dumps({"artifacts": listed})
        )
        for name in names:
            folder = self.answers / "artifacts" / str(number) / name
            shard = name.rpartition(".")[2]
            file = folder / (
                "mutation-plan.json" if shard == "plan" else f"{shard}/pkg/f.py.meta"
            )
            file.parent.mkdir(parents=True)
            file.write_text(f"{number} {shard}")
        tree = self.answers / f"tree-{number}"
        (tree / "o-r-abc").mkdir(parents=True)
        (tree / "o-r-abc/.mutation-survivors.yml").write_text(f"{number}")
        with tarfile.open(self.answers / f"repos_o_r_tarball_{sha}", "w:gz") as archive:
            archive.add(tree / "o-r-abc", "o-r-abc")
        shutil.rmtree(tree)

    def real_run(self, number, source):
        """List a run whose stored files are a laid-out run with real-shaped results."""
        self.run(number, artifacts=("plan", "shard.0"))
        base = self.answers / "artifacts" / str(number)
        shutil.rmtree(base)
        shutil.copytree(source / "shards", base / "mutation.python.shard.0")
        (base / "mutation.python.plan").mkdir()
        shutil.copy(
            source / "plan.json", base / "mutation.python.plan/mutation-plan.json"
        )
        tarball = self.answers / f"repos_o_r_tarball_{number:040x}"
        with tarfile.open(tarball, "w:gz") as archive:
            archive.add(source / "tree", "o-r-abc")

    def answer_runs(self):
        (self.answers / "repos_o_r_actions_workflows_ci.yml_runs").write_text(
            json.dumps({"workflow_runs": self.runs})
        )

    def answer_workflow(self, text):
        encoded = base64.encodebytes(text.encode()).decode()
        (self.answers / "repos_o_r_contents_.github_workflows_ci.yml").write_text(
            json.dumps({"content": encoded})
        )

    def fetch(self, folder):
        self.answer_runs()
        return subprocess.run(
            ["bash", str(present("scripts/stored-runs.sh")), "o/r", "stored"],
            cwd=folder,
            env={"PATH": f"{self.path}:{os.environ['PATH']}"},
            text=True,
            capture_output=True,
            check=False,
        )


def laid_out(folder):
    return {
        str(path.relative_to(folder)): path.read_text()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def test_the_two_newest_usable_runs_are_laid_out_for_the_preview(tmp_path):
    gh = Gh(tmp_path / "bin")
    gh.run(9, artifacts=("plan",))
    gh.run(8, head="stranger/r")
    gh.run(7)
    gh.run(6, old=("plan",))
    gh.run(5, artifacts=("plan", "shard.0"))
    gh.run(4)
    result = gh.fetch(tmp_path)
    assert result.returncode == 0, result.stderr
    assert laid_out(tmp_path / "stored") == {
        "7/plan.json": "7 plan",
        "7/shards/0/pkg/f.py.meta": "7 0",
        "7/shards/1/pkg/f.py.meta": "7 1",
        "7/tree/.mutation-survivors.yml": "7",
        "5/plan.json": "5 plan",
        "5/shards/0/pkg/f.py.meta": "5 0",
        "5/tree/.mutation-survivors.yml": "5",
    }
    assert result.stdout.splitlines()[-1] == "2 stored runs of o/r"


def test_a_repository_without_stored_results_gives_an_empty_folder(tmp_path):
    result = Gh(tmp_path / "bin").fetch(tmp_path)
    assert (result.returncode, result.stdout) == (0, "0 stored runs of o/r\n")
    assert laid_out(tmp_path / "stored") == {}


def test_a_failed_download_stops_the_job(tmp_path):
    gh = Gh(tmp_path / "bin")
    gh.run(7)
    for archive in gh.answers.glob("repos_o_r_tarball_*"):
        archive.unlink()
    assert gh.fetch(tmp_path).returncode != 0


def git(folder, *args):
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    result = subprocess.run(
        ["git", *identity, *args],
        cwd=folder,
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


@pytest.mark.parametrize(
    "changed,needed",
    [
        ("ci_workflows/checks.py", "true"),
        ("scripts/workflow-glue.sh", "true"),
        ("requirements/ci-lock.txt", "true"),
        ("pyproject.toml", "true"),
        (".github/workflows/tailscale.yml", "true"),
        (".github/workflows/powershell.yml", "false"),
        ("README.md", "false"),
        ("tests/test_rules.py", "false"),
        ("renovate/shared-updates.js", "false"),
    ],
)
def test_an_update_is_needed_only_when_the_callers_checks_change(
    tmp_path, changed, needed
):
    shared, text = shared_repository(tmp_path, changed)
    assert update_needed(Gh(tmp_path / "bin"), shared, text) == (0, f"{needed}\n")


def shared_repository(folder, changed):
    """A small copy of this repository and a caller pinned before its last change."""
    shared = folder / "shared"
    shared.mkdir()
    git(shared, "init", "-q", "-b", "main")
    (shared / "ci_workflows").mkdir()
    (shared / "ci_workflows/checks.py").write_text("old")
    git(shared, "add", ".")
    git(shared, "commit", "-qm", "old")
    old = git(shared, "rev-parse", "HEAD")
    path = shared / changed
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("new")
    git(shared, "add", ".")
    git(shared, "commit", "-qm", "new")
    uses = "    uses: sh4i-yurei/ci-workflows/.github/workflows/"
    text = f"jobs:\n{uses}python.yml@{old}\n{uses}tailscale.yml@{old} # main\n"
    return shared, text


def update_needed(gh, shared, text):
    gh.answer_workflow(text)
    result = subprocess.run(
        ["bash", str(present("scripts/update-needed.sh")), "o/r"],
        cwd=shared,
        env={"PATH": f"{gh.path}:{os.environ['PATH']}"},
        text=True,
        capture_output=True,
        check=False,
    )
    return result.returncode, result.stdout


@pytest.mark.parametrize("pin", ["main", "0" * 40])
def test_a_pin_that_cannot_be_read_gives_no_answer(tmp_path, pin):
    shared = tmp_path / "shared"
    shared.mkdir()
    git(shared, "init", "-q", "-b", "main")
    git(shared, "commit", "-q", "--allow-empty", "-m", "only")
    text = f"uses: sh4i-yurei/ci-workflows/.github/workflows/python.yml@{pin}\n"
    code, output = update_needed(Gh(tmp_path / "bin"), shared, text)
    assert (code != 0, output) == (True, "")


def run_step(job, name, folder, gh, **env):
    """Run one step of the update as the runner would, and return what it set."""
    run = step(workflow("shared-update.yml")["jobs"][job], name)["run"]
    output = folder / "output"
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", run],
        cwd=folder,
        env=os.environ
        | {
            "PATH": f"{gh.path}:{os.environ['PATH']}",
            "PYTHONPATH": str(ROOT),
            "GITHUB_OUTPUT": str(output),
        }
        | env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return output.read_text() if output.exists() else ""


def test_each_job_hands_its_result_to_the_next():
    jobs = workflow("shared-update.yml")["jobs"]
    needed = step(jobs["fetch"], "See whether the caller's checks would change")
    judged = step(jobs["judge"], "Judge them")
    assert (needed["id"], judged["id"]) == ("needed", "judge")
    assert jobs["judge"]["outputs"] == {
        "sentence": "${{ steps.judge.outputs.sentence }}"
    }
    upload = step(jobs["fetch"], "Hand them to the judging job")["with"]
    download = step(jobs["judge"], "Get the stored runs")["with"]
    assert upload["name"] == download["name"]


@pytest.mark.parametrize(
    "changed,needed", [("ci_workflows/checks.py", "true"), ("README.md", "false")]
)
def test_the_answer_is_set_as_the_steps_output(tmp_path, changed, needed):
    shared, text = shared_repository(tmp_path, changed)
    shutil.copytree(ROOT / "scripts", shared / "scripts", dirs_exist_ok=True)
    gh = Gh(tmp_path / "bin")
    gh.answer_workflow(text)
    output = run_step(
        "fetch",
        "See whether the caller's checks would change",
        shared,
        gh,
        REPOSITORY="o/r",
    )
    assert output == f"needed={needed}\n"


def test_stored_results_reach_the_judging_job_with_their_hidden_files(tmp_path):
    jobs = workflow("shared-update.yml")["jobs"]
    upload = step(jobs["fetch"], "Hand them to the judging job")["with"]
    download = step(jobs["judge"], "Get the stored runs")["with"]
    gh = Gh(tmp_path / "bin")
    gh.real_run(7, stored_run(tmp_path / "source", "7", explained=TIMEOUTS))
    gh.answer_runs()
    fetch = tmp_path / "fetch"
    shutil.copytree(ROOT / "scripts", fetch / "scripts")
    run_step("fetch", "Lay out stored runs", fetch, gh, REPOSITORY="o/r")

    sent = fetch / upload["path"]
    # An uploaded folder would leave out its hidden files, so one packed file goes.
    assert sent.is_file(), upload["path"]
    judge = tmp_path / "judge"
    received = judge / download["path"]
    received.mkdir(parents=True)
    shutil.copy(sent, received)
    output = run_step("judge", "Judge them", judge, gh)

    assert (received / "runs/7/tree/.mutation-survivors.yml").is_file()
    assert output == "sentence=" + ALL_PASS
