import json
from pathlib import Path
from typing import Any

import pandas as pd


def _default_dataset_path() -> Path:
    return Path(__file__).resolve().parent.parent / "dataset" / "lite.parquet"


def get_dataset_path(path: str | None = None) -> Path:
    return Path(path).expanduser().resolve() if path else _default_dataset_path()


def load_instances(path: str | Path | None = None) -> list[dict[str, Any]]:
    dataset_path = get_dataset_path(str(path) if path else None)
    suffix = dataset_path.suffix.lower()

    if suffix == ".jsonl":
        instances = []
        with dataset_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    instances.append(json.loads(line))
        return instances

    if suffix == ".json":
        with dataset_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else list(data.values())

    if suffix == ".parquet":
        return pd.read_parquet(dataset_path).to_dict(orient="records")

    raise ValueError(f"Unsupported dataset format: {dataset_path}")


def get_instance(instance_id: str, path: str | Path | None = None) -> dict[str, Any] | None:
    for item in load_instances(path):
        if normalize_instance_id(item) == instance_id:
            return item
    return None


def normalize_instance_id(item: dict[str, Any]) -> str:
    if item.get("instance_id"):
        return str(item["instance_id"])
    if item.get("org") and item.get("repo") and item.get("number") is not None:
        return f"{item['org']}__{item['repo']}-{item['number']}"
    raise KeyError("Dataset item does not contain instance_id or org/repo/number fields")


def get_repo_name(item: dict[str, Any]) -> str:
    if item.get("repo"):
        return str(item["repo"]).split("/")[-1]
    instance_id = normalize_instance_id(item)
    return instance_id.split("__", 1)[0].split("/")[-1]


def get_org_name(item: dict[str, Any]) -> str:
    if item.get("org"):
        return str(item["org"]).split("/")[-1]
    if item.get("repo") and "/" in str(item["repo"]):
        return str(item["repo"]).split("/", 1)[0]
    instance_id = normalize_instance_id(item)
    return instance_id.split("__", 1)[0].split("/")[-1]


def get_pr_number(item: dict[str, Any]) -> str | None:
    value = item.get("number") or item.get("pull_number") or item.get("pr_number")
    return str(value) if value is not None else None


def resolve_repo_path(
    item: dict[str, Any] | None,
    dataset_path: str | Path | None = None,
    explicit_repo_path: str | Path | None = None,
    test_bed: str | Path | None = None,
    project_name: str | None = None,
) -> Path:
    if explicit_repo_path:
        return Path(explicit_repo_path).expanduser().resolve()

    candidates: list[Path] = []
    if item:
        number = get_pr_number(item)
        org = get_org_name(item)
        repo = get_repo_name(item)
        instance_id = normalize_instance_id(item)

        if dataset_path:
            root = get_dataset_path(str(dataset_path)).parent
            candidates.extend(
                candidate
                for candidate in [
                    root / org / repo / str(number) if number else None,
                    root / org / repo / instance_id,
                    root / org / repo / f"{repo}-{number}" if number else None,
                    root / org / repo,
                ]
                if candidate is not None
            )

        if test_bed:
            bed = Path(test_bed).expanduser()
            candidates.extend(
                candidate
                for candidate in [
                    bed / str(number) if number else None,
                    bed / instance_id,
                    bed / f"{repo}-{number}" if number else None,
                    bed / repo,
                ]
                if candidate is not None
            )

    if test_bed and project_name:
        candidates.append(Path(test_bed).expanduser() / project_name)

    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()

    if candidates:
        return candidates[0].resolve()

    raise ValueError("Cannot resolve repository path without dataset item or REPO_PATH")


def get_base_commit(item: dict[str, Any]) -> str | None:
    base = item.get("base")
    if isinstance(base, dict) and base.get("sha"):
        return str(base["sha"])
    value = item.get("base_commit") or item.get("base_sha")
    return str(value) if value else None


def get_problem_statement(item: dict[str, Any]) -> str:
    if item.get("problem_statement"):
        return str(item["problem_statement"])

    parts = []
    title = item.get("title")
    body = item.get("body")
    if title:
        parts.append(f"Pull request title:\n{title}")
    if body:
        parts.append(f"Pull request body:\n{body}")

    issues = item.get("resolved_issues") or []
    if issues:
        issue_texts = []
        for issue in issues:
            issue_title = issue.get("title", "")
            issue_body = issue.get("body", "")
            issue_number = issue.get("number", "")
            issue_texts.append(
                f"Issue #{issue_number}: {issue_title}\n{issue_body}".strip()
            )
        parts.append("Resolved issue descriptions:\n" + "\n\n".join(issue_texts))

    return "\n\n".join(parts) if parts else "Find and fix bugs in the project."
