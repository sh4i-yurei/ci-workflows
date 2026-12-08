"""Plan a JavaScript mutation run's shards, and merge the shards' Stryker reports."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ci_workflows.errors import ConfigurationError

MAX_SHARDS = 256


def mutant_key(filename: str, mutant: dict) -> str:
    """The survivors file's name for one Stryker mutant."""
    location = mutant["location"]
    start, end = location["start"], location["end"]
    replacement = hashlib.sha256(mutant["replacement"].encode()).hexdigest()[:16]
    return (
        f"{filename}#{mutant['mutatorName']}@"
        f"{start['line']}:{start['column']}-{end['line']}:{end['column']}"
        f"~{replacement}"
    )


def plan(files: list[str]) -> dict:
    seen: set[str] = set()
    for name in files:
        if "," in name:
            raise ConfigurationError(f"Stryker source path contains a comma: {name}")
        if not Path(name).is_file():
            raise ConfigurationError(f"source not found: {name}")
        if name in seen:
            raise ConfigurationError(f"file given twice: {name}")
        seen.add(name)
    if len(files) > MAX_SHARDS:
        raise ConfigurationError(
            f"{len(files)} files need {len(files)} shards, "
            f"more than the {MAX_SHARDS} jobs GitHub runs from one matrix"
        )
    return {"files": list(files), "shards": [[name] for name in files]}


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def read_plan(path: Path) -> dict:
    """Read a stryker-plan output and check its shape, not its contents."""
    error = ConfigurationError(f"not a stryker-plan output: {path}")
    try:
        data = json.loads(path.read_text())
    except ValueError as exc:
        raise error from exc
    if not (
        isinstance(data, dict)
        and _strings(data.get("files"))
        and isinstance(data.get("shards"), list)
        and all(_strings(shard) for shard in data["shards"])
    ):
        raise error
    return data


def _whole_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _position(value: object) -> bool:
    return (
        isinstance(value, dict)
        and _whole_number(value.get("line"))
        and _whole_number(value.get("column"))
    )


def _mutant(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    location = value.get("location")
    return (
        all(isinstance(value.get(name), str) for name in ("mutatorName", "replacement", "status"))
        and isinstance(location, dict)
        and _position(location.get("start"))
        and _position(location.get("end"))
    )


def _file(value: object) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("language"), str)
        and isinstance(value.get("source"), str)
        and isinstance(value.get("mutants"), list)
        and all(_mutant(mutant) for mutant in value["mutants"])
    )


def _read_report(path: Path) -> dict:
    error = ConfigurationError(f"not a Stryker report: {path}")
    try:
        data = json.loads(path.read_text())
    except ValueError as exc:
        raise error from exc
    if not (
        isinstance(data, dict)
        and "schemaVersion" in data
        and "thresholds" in data
        and isinstance(data.get("files"), dict)
        and all(_file(file) for file in data["files"].values())
    ):
        raise error
    return data


def merge(into: Path, plan_file: Path, shards: Path) -> tuple[str, list[str]]:
    if into.exists():
        raise ConfigurationError(f"merge target already exists: {into}")
    shard_plan = read_plan(plan_file)
    if not shard_plan["shards"]:
        raise ConfigurationError("the plan has no shards")
    first: dict | None = None
    merged: dict[str, dict] = {}
    seen: set[str] = set()
    for number, planned in enumerate(shard_plan["shards"]):
        folder = shards / str(number)
        if not folder.is_dir():
            raise ConfigurationError(f"shard results not found: {folder}")
        path = folder / "mutation.json"
        if not path.is_file():
            raise ConfigurationError(f"shard report not found: {path}")
        document = _read_report(path)
        first = first or document
        for name, file in document["files"].items():
            if name not in planned:
                raise ConfigurationError(
                    f"shard {number} report holds a file outside its shard: {name}"
                )
            held = merged.setdefault(name, {**file, "mutants": []})
            for mutant in file["mutants"]:
                key = mutant_key(name, mutant)
                if key in seen:
                    raise ConfigurationError(f"duplicate Stryker mutant: {key}")
                seen.add(key)
                held["mutants"].append(mutant)
    assert first is not None
    into.parent.mkdir(parents=True, exist_ok=True)
    into.write_text(
        json.dumps(
            {
                "schemaVersion": first["schemaVersion"],
                "thresholds": first["thresholds"],
                "files": merged,
            }
        )
    )
    planned_files = list(dict.fromkeys(shard_plan["files"]))
    with_mutants = [name for name in planned_files if merged.get(name, {}).get("mutants")]
    empty = [name for name in planned_files if name not in with_mutants]
    line = f"merged {len(shard_plan['shards'])} shards: {len(seen)} mutants"
    if empty:
        line += "; no mutants in " + ", ".join(empty)
    return line, with_mutants
