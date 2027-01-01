"""Say in one line what stored mutation results show under these checks."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from ci_workflows.errors import ConfigurationError

SHOWN = 10
TIMEOUT_SECONDS = 300
MUTANT = re.compile(r"([^\s,]+)__mutmut_\d+")
PLAIN_NAME = re.compile(r"[A-Za-z0-9_.-]+")
REST = "Coverage and the other languages show only in this pull request's own CI."


def _function_name(mutant: str) -> str:
    """Turn mutmut's name for a function back into the one in the source."""
    module, _, name = mutant.rpartition(".")
    if name.startswith("xǁ"):
        name = name.removeprefix("xǁ").replace("ǁ", ".")
    else:
        name = name.removeprefix("x_")
    return f"{module}.{name}"


def _failing_functions(run: Path) -> set[str] | None:
    """Return the functions the real check names, or None when it can't judge."""
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-P",
                "-m",
                "ci_workflows",
                "mutation-checks",
                "--tests=success",
                "--plan=success",
                "--mutate=success",
                f"--plan-file={run / 'plan.json'}",
                f"--shards={run / 'shards'}",
                "--survivors-file=.mutation-survivors.yml",
                "--source-config=pyproject.toml",
            ],
            cwd=run / "tree",
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 0:
        return set()
    names = {_function_name(name) for name in MUTANT.findall(result.stdout)}
    return names if result.returncode == 1 and names else None


def preview(runs: Path) -> str:
    if not runs.is_dir():
        raise ConfigurationError(f"stored runs not found: {runs}")
    verdicts = [
        _failing_functions(run.resolve())
        for run in sorted(runs.iterdir())
        if run.is_dir()
    ]
    if not verdicts:
        return f"There are no stored mutation results to judge. {REST}"
    sentences = []
    failing = sorted(set().union(*(names for names in verdicts if names)))
    if failing:
        plain = [f"`{name}`" for name in failing if PLAIN_NAME.fullmatch(name)]
        plain = plain[:SHOWN]
        if more := len(failing) - len(plain):
            plain.append(f"and {more} more")
        sentences.append(
            "These functions will need a test or an explanation the next time they "
            f"change: {', '.join(plain)}."
        )
    if None in verdicts:
        sentences.append("Some stored mutation results could not be judged.")
    if not sentences:
        sentences.append("Nothing in the stored mutation results turns red.")
    return " ".join([*sentences, REST])
